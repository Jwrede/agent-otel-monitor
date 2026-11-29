import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from agent_otel_monitor import rules

ROOT = Path(__file__).resolve().parent.parent
PROMTOOL = shutil.which("promtool")


def test_committed_rules_match_generator():
    assert (ROOT / "deploy/rules/agent-alerts.yml").read_text() == rules.dump("production")


def test_compressed_profile_divides_windows():
    prod = {r["alert"]: r for r in rules.build("production")["groups"][0]["rules"]}
    fast = {r["alert"]: r for r in rules.build("compressed", 60)["groups"][0]["rules"]}
    assert "[1h]" in prod["AgentCostPerCaseHigh"]["expr"]
    assert "[1m]" in fast["AgentCostPerCaseHigh"]["expr"]
    assert prod["AgentSlow"]["for"] == "10m" and fast["AgentSlow"]["for"] == "10s"
    assert "[24h]" in prod["AgentReviewMismatch"]["expr"]
    assert "[24m]" in fast["AgentReviewMismatch"]["expr"]
    # thresholds do not scale
    assert "> 30.0" in fast["AgentSlow"]["expr"]


def test_every_rule_groups_by_deployment():
    for r in rules.build()["groups"][0]["rules"]:
        assert "deployment_environment_name" in r["expr"], r["alert"]


@pytest.mark.skipif(not PROMTOOL, reason="promtool not on PATH")
def test_promtool_check_and_unit_tests(tmp_path):
    fast = tmp_path / "fast.yml"
    fast.write_text(rules.dump("compressed"))
    for f in (ROOT / "deploy/rules/agent-alerts.yml", fast):
        subprocess.run([PROMTOOL, "check", "rules", str(f)], check=True, capture_output=True)
    out = subprocess.run([PROMTOOL, "test", "rules", "tests/promtool/agent-alerts.test.yml"],
                         cwd=ROOT, capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr


def test_rules_file_is_valid_yaml():
    doc = yaml.safe_load((ROOT / "deploy/rules/agent-alerts.yml").read_text())
    assert len(doc["groups"][0]["rules"]) == 8


def test_packaged_collector_config_matches_deploy():
    from agent_otel_monitor import stack
    assert stack.COLLECTOR_CONFIG.read_text() == (ROOT / "deploy/otelcol.yaml").read_text()
