"""Print the results table of the README from results/summary.json and results/runs.jsonl."""

import json
from pathlib import Path

root = Path(__file__).resolve().parent.parent
s = json.loads((root / "results/summary.json").read_text())
runs = [json.loads(line) for line in (root / "results/runs.jsonl").read_text().splitlines()]


def rng(x):
    if not x:
        return "n/a"
    return f"{x['median']:.0f} ({x['min']:.0f} to {x['max']:.0f})"


print("| Fault | Recorded or synthetic | Detected | First expected alert | Minutes to first alert, median (min to max) | Cases after the fault until then, median | Wrong auto-releases before detection (all runs) |")
print("|---|---|---|---|---|---|---|")
for sc, e in s["scenarios"].items():
    if sc == "baseline":
        continue
    rs = [r for r in runs if r["scenario"] == sc]
    first = {}
    for alert, a in e["alerts"].items():
        if a["expected"] and a["delay_production_min"]:
            first[alert] = a["delay_production_min"]["median"]
    name = min(first, key=first.get) if first else "none"
    errors = sum(r["error_cases_before_detection"] or 0 for r in rs)
    cases = (f"{e['cases_before_detection']['median']:.0f}" if e["cases_before_detection"]
             else "n/a")
    if sc == "stall":
        cases = "0 (no cases)"
    kind = {"behavior_shift": "recorded runs, relabeled"}.get(
        sc, "synthetic" if e["synthetic"] else "recorded runs")
    print(f"| `{sc}`: {e['description']} | {kind} "
          f"| {e['detected']} | {name} | {rng(e['first_alert_delay_production_min'])} "
          f"| {cases} | {e['wrong_releases_before_detection']} |")
print()
print(f"False alarms in {s['fault_free_production_hours']} fault-free hours: "
      f"{len(s['false_alarms'])}")
print()
print("| Fault | Alert | Fired in | Minutes, median (min to max) | Expected |")
print("|---|---|---|---|---|")
for sc, e in s["scenarios"].items():
    for alert, a in (e.get("alerts") or {}).items():
        print(f"| `{sc}` | {alert} | {a['fired_in']} | {rng(a['delay_production_min'])} "
              f"| {'yes' if a['expected'] else 'no'} |")
