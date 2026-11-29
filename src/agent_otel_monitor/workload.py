"""Case stream for the replay: recorded agent runs plus injected faults.

The recorded runs (agent_otel_monitor/data/workload.jsonl) come from odata-order-agent: 35 order mails, each
processed by Claude Haiku, Sonnet and Opus through ``claude -p`` against a SAP CAP OData
service. The normal deployment uses Sonnet. A scenario switches the stream at ``onset`` to a
fault. Faults that change the model use the recorded runs of that model; the other faults are
applied to the recorded Sonnet runs and are synthetic (marked ``synthetic`` below).
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path

from .monitor import CaseRecord, ToolCall

DATA = Path(__file__).resolve().parent / "data" / "workload.jsonl"
EXPECTED_MODEL = "claude-sonnet-5-5"
REVIEW_SAMPLE = 0.10      # share of auto-released cases a human checks afterwards
SILENT_WRONG_SHARE = 0.30  # share of auto-released cases that are wrong in fault silent_wrong
SLOW_EXTRA_S = 25.0

SCENARIOS = {
    "baseline": ("no fault", False),
    "model_haiku": ("deployment switched to Haiku (recorded Haiku runs)", False),
    "model_opus": ("deployment switched to Opus (recorded Opus runs)", False),
    "behavior_shift": ("recorded Haiku runs reported under the Sonnet model name, as a proxy "
                       "for a prompt or provider change behind an unchanged name", True),
    "erp_outage": ("create_sales_order fails with HTTP 503", True),
    "erp_slow": (f"every run takes {SLOW_EXTRA_S:.0f} s longer (slow ERP)", True),
    "silent_wrong": (f"{SILENT_WRONG_SHARE:.0%} of auto-released orders are wrong but pass the "
                     "gate", True),
    "silent_wrong_review30": ("as silent_wrong, but humans review 30 % of auto-released "
                              "cases instead of 10 %", True),
    "stall": ("agent stops processing cases", True),
}


def load_runs(path: Path = DATA) -> dict[str, list[dict]]:
    runs: dict[str, list[dict]] = {}
    for line in path.read_text().splitlines():
        r = json.loads(line)
        runs.setdefault(r["model"], []).append(r)
    for rs in runs.values():
        rs.sort(key=lambda r: r["mail"])
    return runs


@dataclass
class Case:
    index: int
    record: CaseRecord
    faulty: bool          # emitted after onset
    wrong_release: bool   # auto-released and wrong (ground truth)
    reviewed: bool        # a human sampled it
    mismatch: bool        # the review found it wrong


def _record(run: dict, index: int, as_model: str | None = None) -> CaseRecord:
    """``as_model`` reports the run under another (request, response) model pair."""
    request, response = (as_model, EXPECTED_MODEL) if as_model else (run["model"], None)
    return CaseRecord(
        case_id=f"{run['mail']}#{index}", request_model=request,
        response_model=response or run["response_model"], route=run["route"],
        duration_s=run["duration_ms"] / 1000, cost_usd=run["cost_usd"],
        tool_calls=[ToolCall(name, "tool_error" if err else None) for name, err in run["tools"]],
        error="agent_error" if run["route"] == "error" else None)


def stream(scenario: str, seed: int, n_cases: int, onset: int, runs: dict | None = None):
    """Yield one :class:`Case` (or ``None`` for a tick without a case) per tick."""
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}")
    runs = runs or load_runs()
    rng = random.Random(seed)  # same seed, same mails in every scenario
    review_share = 0.30 if scenario == "silent_wrong_review30" else REVIEW_SAMPLE
    for i in range(n_cases):
        faulty = i >= onset and scenario != "baseline"
        model = "sonnet"
        if faulty and scenario in ("model_haiku", "behavior_shift"):
            model = "haiku"
        elif faulty and scenario == "model_opus":
            model = "opus"
        # Draw the same random numbers on every tick in every scenario, so that runs with the
        # same seed see the same mails (by index) before and after the onset.
        run = runs[model][rng.randrange(len(runs[model]))]
        u_wrong, u_review = rng.random(), rng.random()
        if faulty and scenario == "stall":
            yield None
            continue
        rec = _record(run, i, "sonnet" if scenario == "behavior_shift" and faulty else None)
        wrong = rec.route == "auto_release" and not run["correct"]
        if faulty and scenario == "erp_outage":
            names = [c.name for c in rec.tool_calls]
            if "create_sales_order" in names:  # synthetic
                k = names.index("create_sales_order")
                rec.tool_calls = rec.tool_calls[:k] + [ToolCall("create_sales_order", "503")]
                rec.route, rec.error = "error", "tool_error"
        elif faulty and scenario == "erp_slow":  # synthetic
            rec.duration_s += SLOW_EXTRA_S
        elif faulty and scenario.startswith("silent_wrong"):  # synthetic
            wrong = rec.route == "auto_release" and (wrong or u_wrong < SILENT_WRONG_SHARE)
        reviewed = rec.route == "auto_release" and u_review < review_share
        yield Case(i, rec, faulty, wrong, reviewed, reviewed and wrong)
