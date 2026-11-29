"""Prometheus alert rules for an LLM agent, generated for a time profile.

The production profile assumes one case every 30 s (120 cases per hour, one order desk). The
``compressed`` profile divides every window and ``for`` duration by ``scale`` so that the
replay can run hours of traffic in minutes; thresholds stay the same.

Every expression groups by (service_name, deployment_environment_name), so each deployment
alerts on its own. Ratios require a minimum number of cases in the window, so that a new
deployment or a quiet night does not alert on three cases.
"""

from __future__ import annotations

from dataclasses import dataclass

import yaml

BY = "service_name, deployment_environment_name"


@dataclass(frozen=True)
class Thresholds:
    expected_model: str = "claude-sonnet-5-5"
    min_auto_release_share: float = 0.10   # baseline Sonnet: 8 of 35 mails (22.9 %)
    max_cost_per_case_usd: float = 0.025   # baseline Sonnet: 0.0142 USD per mail
    max_tool_error_share: float = 0.10     # baseline Sonnet: 4 of 103 recorded calls fail (ERP refusals)
    max_error_case_share: float = 0.05
    max_p95_duration_s: float = 30.0       # baseline Sonnet: slowest recorded run 12.5 s
    min_cases_for_ratio: int = 20


def _dur(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def build(profile: str = "production", scale: int = 60, t: Thresholds = Thresholds()) -> dict:
    if profile not in ("production", "compressed"):
        raise ValueError(profile)
    k = 1 if profile == "production" else scale

    def w(seconds: float) -> str:
        return _dur(seconds / k)

    cases = f"sum by ({BY}) (increase(agent_cases_total[{{win}}]))"

    def enough(win: str) -> str:
        return f"{cases.format(win=win)} >= {t.min_cases_for_ratio}"

    h1, m30, m15 = w(3600), w(1800), w(900)
    rules = [
        {
            "alert": "AgentModelChanged",
            "expr": (f"sum by ({BY}, gen_ai_response_model) (increase(agent_cases_total"
                     f"{{gen_ai_response_model!=\"{t.expected_model}\"}}[{m15}])) > 0"),
            "labels": {"severity": "warning"},
            "annotations": {"summary": "Agent answers come from {{ $labels.gen_ai_response_model }}"
                            f", expected {t.expected_model}"},
        },
        {
            "alert": "AgentAutoReleaseShareLow",
            "expr": (f"(sum by ({BY}) (increase(agent_cases_total{{agent_route=\"auto_release\"}}[{h1}]))"
                     f" or {cases.format(win=h1)} * 0)"
                     f" / {cases.format(win=h1)} < {t.min_auto_release_share}"
                     f" and {enough(h1)}"),
            "for": w(600),
            "labels": {"severity": "warning"},
            "annotations": {"summary": "Share of cases released without a human fell to "
                            "{{ $value | humanizePercentage }} (human review queue grows)"},
        },
        {
            "alert": "AgentCostPerCaseHigh",
            "expr": (f"sum by ({BY}) (increase(agent_cost_USD_total[{h1}]))"
                     f" / {cases.format(win=h1)} > {t.max_cost_per_case_usd}"
                     f" and {enough(h1)}"),
            "for": w(600),
            "labels": {"severity": "warning"},
            "annotations": {"summary": "Cost per case is {{ $value | printf \"%.4f\" }} USD"},
        },
        {
            "alert": "AgentToolErrorsHigh",
            "expr": (f"sum by ({BY}) (increase(agent_tool_calls_total{{agent_tool_outcome=\"error\"}}[{m15}]))"
                     f" / sum by ({BY}) (increase(agent_tool_calls_total[{m15}]))"
                     f" > {t.max_tool_error_share} and {enough(m15)}"),
            "for": w(300),
            "labels": {"severity": "critical"},
            "annotations": {"summary": "{{ $value | humanizePercentage }} of tool calls fail"},
        },
        {
            "alert": "AgentCaseErrorsHigh",
            "expr": (f"sum by ({BY}) (increase(agent_cases_total{{agent_route=\"error\"}}[{m15}]))"
                     f" / {cases.format(win=m15)} > {t.max_error_case_share}"
                     f" and {enough(m15)}"),
            "for": w(300),
            "labels": {"severity": "critical"},
            "annotations": {"summary": "{{ $value | humanizePercentage }} of agent runs end in an error"},
        },
        {
            "alert": "AgentSlow",
            "expr": (f"histogram_quantile(0.95, sum by ({BY}, le) (increase("
                     f"gen_ai_client_operation_duration_seconds_bucket{{gen_ai_operation_name=\"invoke_agent\"}}[{m30}])))"
                     f" > {t.max_p95_duration_s} and {enough(m30)}"),
            "for": w(600),
            "labels": {"severity": "warning"},
            "annotations": {"summary": "p95 duration of agent runs is {{ $value | humanizeDuration }}"},
        },
        {
            "alert": "AgentReviewMismatch",
            "expr": (f"sum by ({BY}) (increase(agent_reviews_total{{agent_review_result=\"mismatch\"}}"
                     f"[{w(86400)}])) > 0"),
            "labels": {"severity": "critical"},
            "annotations": {"summary": "A human review found a wrong auto-released case"},
        },
        {
            "alert": "AgentStalled",
            "expr": (f"sum by ({BY}) (increase(agent_cases_total[{h1}])) >= {t.min_cases_for_ratio}"
                     f" unless sum by ({BY}) (increase(agent_cases_total[{m15}])) > 0"),
            "for": w(300),
            "labels": {"severity": "critical"},
            "annotations": {"summary": "No finished case for 15 minutes after normal traffic"},
        },
    ]
    return {"groups": [{"name": f"agent-{profile}", "rules": rules}]}


def dump(profile: str = "production", scale: int = 60) -> str:
    head = (f"# Generated by `agent-otel-monitor rules --profile {profile}`"
            + (f" (scale {scale})" if profile == "compressed" else "") + ". Do not edit.\n")
    return head + yaml.safe_dump(build(profile, scale), sort_keys=False, width=200)
