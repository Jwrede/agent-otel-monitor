import itertools

import pytest

from agent_otel_monitor.workload import EXPECTED_MODEL, SCENARIOS, load_runs, stream


def take(scenario, seed=1, n=400, onset=200):
    return list(stream(scenario, seed, n, onset))


def test_workload_has_recorded_runs_for_three_models():
    runs = load_runs()
    assert {k: len(v) for k, v in runs.items()} == {"haiku": 35, "sonnet": 35, "opus": 35}
    assert {r["response_model"] for r in runs["sonnet"]} == {EXPECTED_MODEL}
    # recorded quality: every run correct, Sonnet auto-releases 8 of 35
    assert all(r["correct"] for rs in runs.values() for r in rs)
    assert sum(r["route"] == "auto_release" for r in runs["sonnet"]) == 8


def test_same_cases_before_onset_in_every_scenario():
    base = [c.record.case_id for c in take("baseline")[:200]]
    for sc in SCENARIOS:
        assert [c.record.case_id for c in take(sc)[:200]] == base, sc


def test_baseline_has_no_faults():
    cases = take("baseline", n=2000, onset=0)
    assert not any(c.faulty or c.wrong_release or c.mismatch for c in cases)


def test_model_switch_uses_recorded_runs():
    after = take("model_haiku")[200:]
    assert {c.record.response_model for c in after} == {"claude-haiku-5-5"}
    shift = take("behavior_shift")[200:]
    assert {(c.record.request_model, c.record.response_model) for c in shift} == \
        {("sonnet", EXPECTED_MODEL)}
    haiku = {r["mail"]: r["cost_usd"] for r in load_runs()["haiku"]}
    assert all(c.record.cost_usd == haiku[c.record.case_id.split("#")[0]] for c in shift)


def test_erp_outage_fails_create_sales_order():
    after = take("erp_outage")[200:]
    errored = [c for c in after if c.record.route == "error"]
    assert errored, "orders must fail"
    for c in errored:
        assert c.record.tool_calls[-1].name == "create_sales_order"
        assert c.record.tool_calls[-1].error == "503"
    assert all(c.record.route == "no_order" for c in after
               if all(t.name != "create_sales_order" for t in c.record.tool_calls))


def test_silent_wrong_only_hits_auto_released_cases():
    after = take("silent_wrong", n=4000, onset=0)
    wrong = [c for c in after if c.wrong_release]
    assert wrong and all(c.record.route == "auto_release" for c in wrong)
    released = sum(c.record.route == "auto_release" for c in after)
    assert 0.25 < len(wrong) / released < 0.35
    assert all(c.reviewed for c in after if c.mismatch)


def test_stall_yields_no_cases():
    after = take("stall")[200:]
    assert after and all(c is None for c in after)


def test_erp_slow_adds_latency():
    base, slow = take("baseline")[200:], take("erp_slow")[200:]
    for b, s in itertools.islice(zip(base, slow), 20):
        assert s.record.duration_s - b.record.duration_s == pytest.approx(25.0)


def test_review_share_per_scenario():
    def share(sc):
        cs = [c for c in take(sc, n=6000, onset=0) if c.record.route == "auto_release"]
        return sum(c.reviewed for c in cs) / len(cs)
    assert 0.07 < share("silent_wrong") < 0.13
    assert 0.25 < share("silent_wrong_review30") < 0.35
