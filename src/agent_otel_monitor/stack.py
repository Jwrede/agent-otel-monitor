"""Start a local OpenTelemetry Collector and Prometheus for the replay and the end-to-end test."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import rules

# Copy of deploy/otelcol.yaml shipped with the package (tests check that both are equal).
COLLECTOR_CONFIG = Path(__file__).resolve().parent / "data" / "otelcol.yaml"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _binary(env: str, name: str) -> str:
    path = os.environ.get(env) or shutil.which(name)
    if not path:
        raise RuntimeError(f"{name} not found: put it on PATH or set {env}")
    return path


def get_json(url: str, timeout: float = 5.0):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


class Stack:
    """Collector (OTLP/HTTP in, remote write out) and Prometheus with the compressed rules."""

    def __init__(self, workdir: Path, scale: int = 60):
        self.workdir = Path(workdir)
        self.scale = scale
        self.otlp_port = _free_port()
        self.prom_port = _free_port()
        self.procs: list[subprocess.Popen] = []
        self.trace_file = self.workdir / "traces.jsonl"

    @property
    def otlp_endpoint(self) -> str:
        return f"http://127.0.0.1:{self.otlp_port}"

    @property
    def prom_url(self) -> str:
        return f"http://127.0.0.1:{self.prom_port}"

    def start(self) -> "Stack":
        self.workdir.mkdir(parents=True, exist_ok=True)
        (self.workdir / "agent-alerts.yml").write_text(rules.dump("compressed", self.scale))
        (self.workdir / "prometheus.yml").write_text(
            "global:\n  evaluation_interval: 1s\nrule_files:\n  - agent-alerts.yml\n")
        log = open(self.workdir / "prometheus.log", "w")
        self.procs.append(subprocess.Popen(
            [_binary("AOM_PROMETHEUS", "prometheus"),
             f"--config.file={self.workdir / 'prometheus.yml'}",
             f"--storage.tsdb.path={self.workdir / 'tsdb'}",
             f"--web.listen-address=127.0.0.1:{self.prom_port}",
             "--web.enable-remote-write-receiver"], stdout=log, stderr=log))
        env = dict(os.environ,
                   AOM_OTLP_ENDPOINT=f"127.0.0.1:{self.otlp_port}",
                   AOM_PROM_WRITE_URL=f"{self.prom_url}/api/v1/write",
                   AOM_TRACE_FILE=str(self.trace_file))
        log = open(self.workdir / "otelcol.log", "w")
        self.procs.append(subprocess.Popen(
            [_binary("AOM_OTELCOL", "otelcol-contrib"), f"--config={COLLECTOR_CONFIG}"],
            env=env, stdout=log, stderr=log))
        self._wait_ready()
        return self

    def _wait_ready(self, timeout: float = 60.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for p in self.procs:
                if p.poll() is not None:
                    raise RuntimeError(f"{p.args[0]} exited, see logs in {self.workdir}")
            try:
                get_json(f"{self.prom_url}/api/v1/status/buildinfo", 2)
                with socket.create_connection(("127.0.0.1", self.otlp_port), 1):
                    return
            except OSError:
                time.sleep(0.5)
        raise RuntimeError("stack did not become ready")

    def alerts(self) -> list[dict]:
        return get_json(f"{self.prom_url}/api/v1/alerts")["data"]["alerts"]

    def query(self, expr: str) -> list[dict]:
        q = urllib.parse.urlencode({"query": expr})
        return get_json(f"{self.prom_url}/api/v1/query?{q}")["data"]["result"]

    def stop(self) -> None:
        for p in self.procs:
            p.terminate()
        for p in self.procs:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
