"""Replay case streams through the real Collector and Prometheus and record when alerts fire.

Each run is one deployment (``deployment.environment.name`` = run id) with its own OTel
providers. All runs share one clock: one case per run every ``tick_s`` seconds. With the
default ``tick_s`` of 0.5 and ``scale`` 60, one tick stands for 30 s of production traffic
(120 cases per hour) and the rules run with windows divided by 60.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .monitor import AgentMonitor
from .providers import otlp_providers, shutdown
from .stack import Stack
from .workload import load_runs, stream

EXPECTED_ALERTS = {
    "baseline": [],
    "model_haiku": ["AgentModelChanged", "AgentAutoReleaseShareLow"],
    "model_opus": ["AgentModelChanged", "AgentCostPerCaseHigh"],
    "behavior_shift": ["AgentAutoReleaseShareLow"],
    "erp_outage": ["AgentToolErrorsHigh", "AgentCaseErrorsHigh"],
    "erp_slow": ["AgentSlow"],
    "silent_wrong": ["AgentReviewMismatch"],
    "silent_wrong_review30": ["AgentReviewMismatch"],
    "stall": ["AgentStalled"],
}


@dataclass
class Run:
    run_id: str
    scenario: str
    seed: int
    cases: object = None
    monitor: AgentMonitor = None
    providers: tuple = ()
    emitted: list = field(default_factory=list)  # (tick, Case or None)


class AlertWatcher(threading.Thread):
    """Poll Prometheus and keep the first time each (run, alert) was seen pending/firing."""

    def __init__(self, stack: Stack, interval: float = 0.5):
        super().__init__(daemon=True)
        self.stack, self.interval = stack, interval
        self.first: dict[tuple[str, str, str], float] = {}
        self.log: list[dict] = []
        self.errors = 0
        self._stop_evt = threading.Event()

    def run(self):
        while not self._stop_evt.is_set():
            now = time.time()
            try:
                alerts = self.stack.alerts()
            except OSError:
                self.errors += 1
                alerts = []
            for a in alerts:
                key = (a["labels"].get("deployment_environment_name", ""),
                       a["labels"]["alertname"], a["state"])
                if key not in self.first:
                    self.first[key] = now
                    self.log.append({"t": round(now, 3), "run": key[0], "alert": key[1],
                                     "state": key[2]})
            self._stop_evt.wait(self.interval)

    def stop(self):
        self._stop_evt.set()
        self.join(5)


def replay(stack: Stack, plan: list[tuple[str, int]], n_cases: int, onset: int,
           tick_s: float = 0.5, traces: bool = False, settle_s: float = 5.0,
           progress=None) -> dict:
    data = load_runs()
    runs = []
    for scenario, seed in plan:
        run_id = f"{scenario}-{seed}"
        meters, tracer = otlp_providers(stack.otlp_endpoint, "order-intake-agent", run_id,
                                        export_interval_s=1.0, traces=traces)
        runs.append(Run(run_id, scenario, seed, stream(scenario, seed, n_cases, onset, data),
                        AgentMonitor("order-intake", "anthropic", meters, tracer),
                        (meters, tracer)))
    watcher = AlertWatcher(stack)
    watcher.start()
    t0 = time.time()
    tick_times = []  # wall time at which each tick was actually emitted
    for tick in range(n_cases):
        target = t0 + tick * tick_s
        delay = target - time.time()
        if delay > 0:
            time.sleep(delay)
        now_ns = time.time_ns()
        tick_times.append(now_ns / 1e9)
        for run in runs:
            case = next(run.cases)
            run.emitted.append((tick, case))
            if case is None:
                continue
            run.monitor.record(case.record, end_ns=now_ns)
            if case.reviewed:
                run.monitor.review(case.mismatch)
        if progress and tick % 100 == 0:
            progress(tick)
    time.sleep(settle_s)
    watcher.stop()
    for run in runs:
        shutdown(*run.providers)
    lag = max(t - (t0 + i * tick_s) for i, t in enumerate(tick_times))
    return {"t0": t0, "tick_s": tick_s, "onset": onset, "n_cases": n_cases, "runs": runs,
            "watcher": watcher, "tick_times": tick_times, "max_lag_s": round(lag, 3)}


def evaluate(result: dict, scale: int) -> tuple[list[dict], list[dict]]:
    """Per run: detection delay of each alert after onset, false alarms before it."""
    t0, tick_s, onset = result["t0"], result["tick_s"], result["onset"]
    times = result["tick_times"]
    onset_t = times[onset]
    first = result["watcher"].first
    rows, detections = [], []
    for run in result["runs"]:
        fired = {alert: t for (rid, alert, state), t in first.items()
                 if rid == run.run_id and state == "firing"}
        false_alarms = sorted(a for a, t in fired.items()
                              if t < onset_t or run.scenario == "baseline")
        after = {a: t for a, t in fired.items() if t >= onset_t and run.scenario != "baseline"}
        for alert, t in sorted(after.items(), key=lambda x: x[1]):
            delay = t - onset_t
            detections.append({
                "run": run.run_id, "scenario": run.scenario, "seed": run.seed, "alert": alert,
                "expected": alert in EXPECTED_ALERTS[run.scenario],
                "delay_replay_s": round(delay, 2),
                "delay_production_min": round(delay * scale / 60, 1),
                "cases_after_onset": sum(1 for t in times[onset:] if t <= onset_t + delay),
            })
        expected = EXPECTED_ALERTS[run.scenario]
        detect_t = min((after[a] for a in expected if a in after), default=None)
        faulty = [c for tick, c in run.emitted
                  if tick >= onset and (detect_t is None or times[tick] < detect_t)]
        rows.append({
            "run": run.run_id, "scenario": run.scenario, "seed": run.seed,
            "cases": sum(1 for _, c in run.emitted if c is not None),
            "false_alarms": false_alarms,
            "detected": detect_t is not None if expected else None,
            "first_expected_delay_production_min": (
                round((detect_t - onset_t) * scale / 60, 1) if detect_t else None),
            "cases_before_detection": len(faulty) if expected else None,
            "wrong_releases_before_detection": sum(
                1 for c in faulty if c is not None and c.wrong_release) if expected else None,
            "error_cases_before_detection": sum(
                1 for c in faulty if c is not None and c.record.route == "error")
            if expected else None,
            "auto_released": sum(1 for _, c in run.emitted
                                 if c is not None and c.record.route == "auto_release"),
            "reviews": sum(1 for _, c in run.emitted if c is not None and c.reviewed),
        })
    return rows, detections


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
