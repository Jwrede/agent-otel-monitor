"""Production monitoring for LLM agents with OpenTelemetry, Prometheus alert rules and a replay
measurement of how fast injected faults are detected."""

from .monitor import AgentMonitor, CaseRecord, ToolCall

__all__ = ["AgentMonitor", "CaseRecord", "ToolCall"]
__version__ = "0.1.0"
