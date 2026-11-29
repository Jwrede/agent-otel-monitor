"""OpenTelemetry instrumentation for an LLM agent that handles business cases.

One agent run handles one case (a mail, an invoice, a ticket). The monitor emits

- a span ``invoke_agent <agent>`` per case and a child span ``execute_tool <tool>`` per tool
  call, with attributes from the OpenTelemetry GenAI semantic conventions;
- the GenAI metric ``gen_ai.client.operation.duration`` per case;
- business metrics that the semantic conventions do not cover: cases by route
  (``agent.cases``), cost (``agent.cost``), tool calls by outcome (``agent.tool.calls``) and the
  result of sampled human reviews of automatically released cases (``agent.reviews``).

The route is the decision that matters in operation: ``auto_release`` (passed the release gate,
no human looked at it), ``human_review``, ``no_order`` (nothing to book) or ``error``.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass, field

from opentelemetry import trace
from opentelemetry.metrics import MeterProvider
from opentelemetry.trace import SpanKind, Status, StatusCode, TracerProvider

ROUTES = ("auto_release", "human_review", "no_order", "error")

# Advisory bucket boundaries of gen_ai.client.operation.duration in the semantic conventions.
DURATION_BUCKETS = [0.01, 0.02, 0.04, 0.08, 0.16, 0.32, 0.64, 1.28, 2.56, 5.12, 10.24, 20.48,
                    40.96, 81.92]


@dataclass
class ToolCall:
    name: str
    error: str | None = None  # error.type, None if the call succeeded


@dataclass
class CaseRecord:
    """Everything the monitor needs to know about one finished agent run."""

    case_id: str
    request_model: str
    response_model: str
    route: str
    duration_s: float
    cost_usd: float
    tool_calls: list[ToolCall] = field(default_factory=list)
    error: str | None = None


class AgentMonitor:
    def __init__(self, agent_name: str, provider_name: str,
                 meter_provider: MeterProvider, tracer_provider: TracerProvider | None = None):
        self.agent_name = agent_name
        self.provider_name = provider_name
        meter = meter_provider.get_meter("agent_otel_monitor")
        self._tracer = tracer_provider.get_tracer("agent_otel_monitor") if tracer_provider else None
        self._duration = meter.create_histogram(
            "gen_ai.client.operation.duration", unit="s",
            description="Duration of one agent run (invoke_agent)",
            explicit_bucket_boundaries_advisory=DURATION_BUCKETS)
        self._cases = meter.create_counter(
            "agent.cases", unit="{case}", description="Finished agent runs by route")
        self._cost = meter.create_counter(
            "agent.cost", unit="USD", description="Model cost of agent runs")
        self._tools = meter.create_counter(
            "agent.tool.calls", unit="{call}", description="Tool calls by tool and outcome")
        self._reviews = meter.create_counter(
            "agent.reviews", unit="{review}",
            description="Sampled human reviews of auto-released cases by result")
        # Prometheus increase() and rate() do not count the first sample of a series. A counter
        # whose series appears with its first event (value 1) therefore hides that event. All
        # label combinations known in advance start at 0.
        for result in ("match", "mismatch"):
            self._reviews.add(0, {"gen_ai.agent.name": agent_name, "agent.review.result": result})
        self._seen: set[tuple] = set()

    def _base_attrs(self, rec: CaseRecord) -> dict:
        return {
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": self.agent_name,
            "gen_ai.provider.name": self.provider_name,
            "gen_ai.request.model": rec.request_model,
            "gen_ai.response.model": rec.response_model,
        }

    def record(self, rec: CaseRecord, end_ns: int | None = None) -> None:
        """Emit metrics and spans for a finished run.

        ``end_ns`` lets a replay place the span at a recorded duration; a live agent uses
        :meth:`case`, which measures the duration itself.
        """
        if rec.route not in ROUTES:
            raise ValueError(f"unknown route {rec.route!r}")
        attrs = self._base_attrs(rec)
        metric_attrs = dict(attrs)
        if rec.error:
            metric_attrs["error.type"] = rec.error
        key = (rec.request_model, rec.response_model)
        if key not in self._seen:  # first run of this model pair: every route starts at 0
            self._seen.add(key)
            for route in ROUTES:
                self._cases.add(0, {**attrs, "agent.route": route})
        self._duration.record(rec.duration_s, metric_attrs)
        self._cases.add(1, {**attrs, "agent.route": rec.route})
        self._cost.add(rec.cost_usd, attrs)
        for call in rec.tool_calls:
            tool = {"gen_ai.agent.name": self.agent_name, "gen_ai.tool.name": call.name}
            if call.name not in self._seen:
                self._seen.add(call.name)
                for outcome in ("ok", "error"):
                    self._tools.add(0, {**tool, "agent.tool.outcome": outcome})
            self._tools.add(1, {**tool, "agent.tool.outcome": "error" if call.error else "ok"})
        if self._tracer is not None:
            self._spans(rec, attrs, end_ns or time.time_ns())

    def _spans(self, rec: CaseRecord, attrs: dict, end_ns: int) -> None:
        start_ns = end_ns - int(rec.duration_s * 1e9)
        span = self._tracer.start_span(
            f"invoke_agent {self.agent_name}", kind=SpanKind.INTERNAL, start_time=start_ns,
            attributes={**attrs, "agent.case.id": rec.case_id, "agent.route": rec.route,
                        "agent.cost.usd": rec.cost_usd})
        ctx = trace.set_span_in_context(span)
        n = max(len(rec.tool_calls), 1)
        step = (end_ns - start_ns) // (n + 1)
        for i, call in enumerate(rec.tool_calls):
            t0 = start_ns + i * step
            child = self._tracer.start_span(
                f"execute_tool {call.name}", context=ctx, kind=SpanKind.INTERNAL, start_time=t0,
                attributes={"gen_ai.operation.name": "execute_tool",
                            "gen_ai.tool.name": call.name, "gen_ai.agent.name": self.agent_name})
            if call.error:
                child.set_attribute("error.type", call.error)
                child.set_status(Status(StatusCode.ERROR))
            child.end(end_time=t0 + step)
        if rec.error:
            span.set_attribute("error.type", rec.error)
            span.set_status(Status(StatusCode.ERROR))
        span.end(end_time=end_ns)

    def review(self, mismatch: bool) -> None:
        """Result of a human reviewing an auto-released case after the fact."""
        self._reviews.add(1, {"gen_ai.agent.name": self.agent_name,
                              "agent.review.result": "mismatch" if mismatch else "match"})

    @contextmanager
    def case(self, case_id: str, request_model: str):
        """Wrap a live agent run; the caller fills in the returned :class:`LiveCase`."""
        live = LiveCase(case_id=case_id, request_model=request_model)
        t0 = time.monotonic()
        try:
            yield live
        except Exception as exc:  # the run crashed: count it, then re-raise
            live.route = "error"
            live.error = type(exc).__qualname__
            raise
        finally:
            self.record(CaseRecord(
                case_id=case_id, request_model=request_model,
                response_model=live.response_model or request_model,
                route=live.route or "error", duration_s=time.monotonic() - t0,
                cost_usd=live.cost_usd, tool_calls=live.tool_calls,
                error=live.error or (None if live.route else "no_route")))


@dataclass
class LiveCase:
    case_id: str
    request_model: str
    response_model: str | None = None
    route: str | None = None
    cost_usd: float = 0.0
    error: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)

    def tool(self, name: str, error: str | None = None) -> None:
        self.tool_calls.append(ToolCall(name, error))
