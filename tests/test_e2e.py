"""Real OpenTelemetry Collector and Prometheus. Needs otelcol-contrib and prometheus on PATH
(or AOM_OTELCOL / AOM_PROMETHEUS) and AOM_E2E=1. Takes about 90 s."""

import json
import os

import pytest

from agent_otel_monitor.replay import evaluate, replay
from agent_otel_monitor.stack import Stack

pytestmark = pytest.mark.skipif(os.environ.get("AOM_E2E") != "1", reason="AOM_E2E=1 not set")


def test_faults_fire_their_alerts_through_collector_and_prometheus(tmp_path):
    plan = [("baseline", 1), ("erp_outage", 1), ("stall", 1), ("model_haiku", 1)]
    with Stack(tmp_path) as st:
        result = replay(st, plan, n_cases=160, onset=80, traces=True)
        names = {r["metric"]["__name__"] for r in st.query('{__name__=~"agent_.*|gen_ai_.*"}')}
        series = st.query('agent_cases_total{deployment_environment_name="erp_outage-1",'
                          'agent_route="error"}')
    rows, detections = evaluate(result, scale=60)
    fired = {(d["scenario"], d["alert"]) for d in detections}
    assert ("erp_outage", "AgentToolErrorsHigh") in fired
    assert ("erp_outage", "AgentCaseErrorsHigh") in fired
    assert ("stall", "AgentStalled") in fired
    assert ("model_haiku", "AgentModelChanged") in fired
    assert all(not r["false_alarms"] for r in rows), rows
    assert {"agent_cases_total", "agent_cost_USD_total", "agent_tool_calls_total",
            "gen_ai_client_operation_duration_seconds_bucket"} <= names
    assert series and series[0]["metric"]["gen_ai_response_model"] == "claude-sonnet-5-5"
    spans = [s for line in (tmp_path / "traces.jsonl").read_text().splitlines()
             for rs in json.loads(line)["resourceSpans"]
             for ss in rs["scopeSpans"] for s in ss["spans"]]
    names = {s["name"] for s in spans}
    assert "invoke_agent order-intake" in names
    assert "execute_tool create_sales_order" in names
