import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from agent_otel_monitor import AgentMonitor, CaseRecord, ToolCall


@pytest.fixture
def mon():
    reader = InMemoryMetricReader()
    spans = InMemorySpanExporter()
    tp = TracerProvider()
    tp.add_span_processor(SimpleSpanProcessor(spans))
    m = AgentMonitor("order-intake", "anthropic", MeterProvider(metric_readers=[reader]), tp)
    return m, reader, spans


def metrics(reader):
    out = {}
    for rm in reader.get_metrics_data().resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                out[metric.name] = metric
    return out


def rec(**kw):
    base = dict(case_id="hm-01#0", request_model="sonnet", response_model="claude-sonnet-5-5",
                route="auto_release", duration_s=7.3, cost_usd=0.02,
                tool_calls=[ToolCall("lookup_sender"), ToolCall("create_sales_order", "503")])
    base.update(kw)
    return CaseRecord(**base)


def test_metrics_names_units_and_attributes(mon):
    m, reader, _ = mon
    m.record(rec())
    m.review(mismatch=True)
    ms = metrics(reader)
    assert set(ms) == {"gen_ai.client.operation.duration", "agent.cases", "agent.cost",
                       "agent.tool.calls", "agent.reviews"}
    assert ms["gen_ai.client.operation.duration"].unit == "s"
    hist = ms["gen_ai.client.operation.duration"].data.data_points[0]
    assert hist.attributes["gen_ai.operation.name"] == "invoke_agent"
    assert hist.attributes["gen_ai.response.model"] == "claude-sonnet-5-5"
    assert 81.92 in hist.explicit_bounds and hist.sum == pytest.approx(7.3)
    cases = {p.attributes["agent.route"]: p.value for p in ms["agent.cases"].data.data_points}
    assert cases == {"auto_release": 1, "human_review": 0, "no_order": 0, "error": 0}
    tools = {(p.attributes["gen_ai.tool.name"], p.attributes["agent.tool.outcome"]): p.value
             for p in ms["agent.tool.calls"].data.data_points}
    assert tools == {("lookup_sender", "ok"): 1, ("lookup_sender", "error"): 0,
                     ("create_sales_order", "ok"): 0, ("create_sales_order", "error"): 1}
    reviews = {p.attributes["agent.review.result"]: p.value
               for p in ms["agent.reviews"].data.data_points}
    assert reviews == {"match": 0, "mismatch": 1}


def test_counters_exist_at_zero_before_the_first_event(mon):
    # increase() ignores the first sample of a series; the review series must exist at 0
    m, reader, _ = mon
    reviews = {p.attributes["agent.review.result"]: p.value
               for p in metrics(reader)["agent.reviews"].data.data_points}
    assert reviews == {"match": 0, "mismatch": 0}


def test_spans_follow_genai_conventions(mon):
    m, _, spans = mon
    m.record(rec(route="error", error="tool_error"), end_ns=10_000_000_000)
    by_name = {s.name: s for s in spans.get_finished_spans()}
    root = by_name["invoke_agent order-intake"]
    tool = by_name["execute_tool create_sales_order"]
    assert root.attributes["gen_ai.provider.name"] == "anthropic"
    assert root.attributes["agent.route"] == "error"
    assert root.status.status_code == StatusCode.ERROR
    assert root.end_time - root.start_time == int(7.3e9)
    assert tool.parent.span_id == root.context.span_id
    assert tool.attributes["error.type"] == "503"
    assert by_name["execute_tool lookup_sender"].status.status_code == StatusCode.UNSET


def test_unknown_route_is_rejected(mon):
    with pytest.raises(ValueError):
        mon[0].record(rec(route="released"))


def test_live_case_counts_crash_as_error(mon):
    m, reader, spans = mon
    with pytest.raises(RuntimeError):
        with m.case("x#1", "sonnet") as c:
            c.tool("lookup_sender")
            raise RuntimeError("model timeout")
    points = {p.attributes["agent.route"]: p.value
              for p in metrics(reader)["agent.cases"].data.data_points}
    assert points["error"] == 1 and points["auto_release"] == 0
    hist = metrics(reader)["gen_ai.client.operation.duration"].data.data_points[0]
    assert hist.attributes["error.type"] == "RuntimeError"


def test_live_case_without_route_is_an_error(mon):
    m, reader, _ = mon
    with m.case("x#2", "sonnet") as c:
        c.response_model = "claude-sonnet-5-5"
    points = {p.attributes["agent.route"]: p.value
              for p in metrics(reader)["agent.cases"].data.data_points}
    assert points["error"] == 1
