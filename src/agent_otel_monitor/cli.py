"""agent-otel-monitor: rules, measure, demo."""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
from pathlib import Path

from . import rules
from .replay import EXPECTED_ALERTS, evaluate, replay, write_jsonl
from .stack import Stack
from .workload import SCENARIOS


def summarize(rows, detections, args) -> dict:
    prod_h_per_case = args.tick * args.scale / 3600
    out = {"scale": args.scale, "tick_replay_s": args.tick, "cases_per_run": args.cases,
           "onset_case": args.onset, "seeds": args.seeds, "scenarios": {}}
    baseline_cases = sum(r["cases"] for r in rows if r["scenario"] == "baseline") + \
        sum(min(r["cases"], args.onset) for r in rows if r["scenario"] != "baseline")
    out["false_alarms"] = sorted(a for r in rows for a in r["false_alarms"])
    out["fault_free_production_hours"] = round(baseline_cases * prod_h_per_case, 1)
    for sc in SCENARIOS:
        rs = [r for r in rows if r["scenario"] == sc]
        if not rs:
            continue
        entry = {"description": SCENARIOS[sc][0], "synthetic": SCENARIOS[sc][1], "runs": len(rs)}
        if sc != "baseline":
            delays = [r["first_expected_delay_production_min"] for r in rs
                      if r["first_expected_delay_production_min"] is not None]
            entry["detected"] = f"{len(delays)}/{len(rs)}"
            entry["first_alert_delay_production_min"] = _stats(delays)
            entry["cases_before_detection"] = _stats([r["cases_before_detection"] for r in rs
                                                      if r["detected"]])
            entry["wrong_releases_before_detection"] = sum(
                r["wrong_releases_before_detection"] for r in rs)
            per_alert = {}
            for alert in sorted({d["alert"] for d in detections if d["scenario"] == sc}):
                ds = [d["delay_production_min"] for d in detections
                      if d["scenario"] == sc and d["alert"] == alert]
                per_alert[alert] = {"fired_in": f"{len(ds)}/{len(rs)}", "delay_production_min":
                                    _stats(ds), "expected": alert in EXPECTED_ALERTS[sc]}
            entry["alerts"] = per_alert
        out["scenarios"][sc] = entry
    return out


def _stats(xs):
    if not xs:
        return None
    return {"median": statistics.median(xs), "min": min(xs), "max": max(xs)}


def cmd_rules(args):
    sys.stdout.write(rules.dump(args.profile, args.scale))


def cmd_measure(args):
    scenarios = args.scenario or list(SCENARIOS)
    plan = [(sc, seed) for sc in scenarios for seed in range(1, args.seeds + 1)]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.workdir) as wd, Stack(Path(wd), args.scale) as st:
        print(f"{len(plan)} runs x {args.cases} cases, fault at case {args.onset}, "
              f"about {args.cases * args.tick / 60:.1f} min", file=sys.stderr)
        result = replay(st, plan, args.cases, args.onset, args.tick,
                        progress=lambda t: print(f"  tick {t}", file=sys.stderr))
        print(f"max emission lag {result['max_lag_s']} s", file=sys.stderr)
        if result["watcher"].errors:
            print(f"warning: {result['watcher'].errors} failed alert polls", file=sys.stderr)
    rows, detections = evaluate(result, args.scale)
    write_jsonl(out / "runs.jsonl", rows)
    write_jsonl(out / "detections.jsonl", detections)
    write_jsonl(out / "alert_log.jsonl", [
        {**e, "t_rel_s": round(e["t"] - result["t0"], 3)} for e in result["watcher"].log])
    summary = summarize(rows, detections, args)
    summary["max_emission_lag_replay_s"] = result["max_lag_s"]
    summary["failed_alert_polls"] = result["watcher"].errors
    (out / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(json.dumps(summary, indent=1))


def cmd_demo(args):
    """One deployment, one fault, traces on: print alerts as they fire."""
    with tempfile.TemporaryDirectory(dir=args.workdir) as wd, Stack(Path(wd), args.scale) as st:
        print(f"Collector OTLP {st.otlp_endpoint}, Prometheus {st.prom_url}", file=sys.stderr)
        result = replay(st, [(args.scenario, 1)], args.cases, args.onset, args.tick,
                        traces=True)
        rows, detections = evaluate(result, args.scale)
        spans = sum(line.count('"spanId"') for line in st.trace_file.read_text().splitlines())
    print(f"scenario {args.scenario}: {SCENARIOS[args.scenario][0]}")
    print(f"{rows[0]['cases']} cases, fault from case {args.onset}, {spans} spans exported")
    for d in detections:
        print(f"  {d['alert']:<26} fired {d['cases_after_onset']:>4} cases after the fault "
              f"(= {d['delay_production_min']} min at 120 cases/h)")
    if rows[0]["false_alarms"]:
        print(f"  false alarms before the fault: {', '.join(rows[0]['false_alarms'])}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="agent-otel-monitor", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("rules", help="print Prometheus alert rules")
    r.add_argument("--profile", choices=["production", "compressed"], default="production")
    r.add_argument("--scale", type=int, default=60)
    r.set_defaults(func=cmd_rules)
    for name, func in (("measure", cmd_measure), ("demo", cmd_demo)):
        m = sub.add_parser(name)
        m.add_argument("--scale", type=int, default=60)
        m.add_argument("--tick", type=float, default=0.5, help="replay seconds per case")
        m.add_argument("--workdir", default=None, help="directory for Prometheus data")
        m.set_defaults(func=func)
    m = sub.choices["measure"]
    m.add_argument("--seeds", type=int, default=5)
    m.add_argument("--cases", type=int, default=960)
    m.add_argument("--onset", type=int, default=480)
    m.add_argument("--scenario", action="append", choices=list(SCENARIOS))
    m.add_argument("--out", default="results")
    d = sub.choices["demo"]
    d.add_argument("--scenario", choices=list(SCENARIOS), default="erp_outage")
    d.add_argument("--cases", type=int, default=240)
    d.add_argument("--onset", type=int, default=120)
    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
