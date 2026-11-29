"""Build src/agent_otel_monitor/data/workload.jsonl from the recorded runs of odata-order-agent.

Usage: python scripts/extract_workload.py <path to a checkout of Jwrede/odata-order-agent>

Each line is one recorded agent run (one order mail, one model) with the values the monitor
needs: route chosen by the release gate, correctness against the expected ERP state, cost,
duration and the tool calls. Nothing is invented here; the values are copied from
results/<model>.jsonl and recordings/<model>/<mail>.json of that repository.
"""

import json
import sys
from pathlib import Path

src = Path(sys.argv[1])
out = Path(__file__).resolve().parent.parent / "src" / "agent_otel_monitor" / "data" / "workload.jsonl"
rows = []
for model in ("haiku", "sonnet", "opus"):
    for line in (src / "results" / f"{model}.jsonl").read_text().splitlines():
        r = json.loads(line)
        rec = json.loads((src / "recordings" / model / f"{r['mail']}.json").read_text())
        resolved = rec["resolved_models"]
        rows.append({
            "model": model,
            "response_model": resolved[0] if len(resolved) == 1 else ",".join(resolved),
            "mail": r["mail"],
            "kind": r["kind"],
            "route": r["route"] if not r.get("error") else "error",
            "correct": r["correct"],
            "cost_usd": r["cost_usd"],
            "duration_ms": r["duration_ms"],
            "num_turns": rec["num_turns"],
            "tools": [[c["tool"], bool(c["error"])] for c in rec["tool_calls"]],
        })
out.write_text("".join(json.dumps(x, sort_keys=True) + "\n" for x in rows))
print(f"{len(rows)} runs -> {out}")
