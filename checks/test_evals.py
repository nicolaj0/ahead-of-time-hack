"""Offline test of the evals: python checks/test_evals.py
Synthetic data, mock agents, tracing off: no keys, no tokens, nothing sent anywhere."""
import json
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["LANGFUSE_TRACING_ENABLED"] = "false"
os.environ.update(MISTRAL_MOCK="1", SOC_CACHE="0", SOC_QUEUE_DIR=tempfile.mkdtemp(),
                  SOC_EVAL_DIR=tempfile.mkdtemp())

from soc import observability  # noqa: E402
from soc.agents import pipeline, sources  # noqa: E402
from soc.evals import dataset, judge, metrics, run, scenarios, scores  # noqa: E402

SMALL = {"act_false_alarm": None, "act_escalated": 5, "watch_escalated": None, "watch_quiet": 3}

# Dataset: the same for the same seed, weights give the week back, the label is not in the input
source = sources.Fixture(extra=0)
items = dataset.build_week(source, seed=7, sample=SMALL)
assert items == dataset.build_week(sources.Fixture(extra=0), seed=7, sample=SMALL)
assert len({i["id"] for i in items}) == len(items)
for name in {i["metadata"]["slice"] for i in items}:
    group = [i for i in items if i["metadata"]["slice"] == name]
    assert abs(sum(i["metadata"]["weight"] for i in group) - group[0]["metadata"]["population"]) < 1e-9, name
assert all("actual_6h" not in json.dumps(i["input"]) and "escalated" not in json.dumps(i["input"]) for i in items)
p1 = dataset.build_p1()
assert {i["input"]["net"] for i in p1} == {sources.Fixture.WITH_LOGINS, sources.Fixture.LOW_AND_SLOW}
assert all(i["expected_output"] == {"guardrails_only": True} and i["metadata"]["synthetic"] for i in p1)
print(f"dataset: {len(items)} week items, {len(p1)} P1 items: ok")

# Figures: quoted ones must be in the input; windows, addresses, times and rounding are not inventions
facts = {"window": "last 24 h", "attacks": 1187, "distinct_ips": 4, "accepted_logins": 0, "event_mix": {}}
fc = {"threshold_6h": 100.0, "next_6h_median": 412.6, "attacks_last_6h": 300,
      "forecast_per_hour": [{"hour": "01-03 04:00", "median": 68.8}]}
good = ["1,187 attacks in 24 h from 4 IPs in 192.0.2.0/24", "median 413 for the next 6 h, 4.1x the threshold",
        "about 1.2k attacks; peak 68.8 at 04:00 on 01-03", "P2, q90 above 100"]
assert scores.ungrounded(good, facts, fc) == [], scores.ungrounded(good, facts, fc)
assert scores.ungrounded(["5000 attacks from 4 IPs", "median 999"], facts, fc) == ["5000", "999"]
assert scores.ungrounded(["peak of 4.1 attacks"], facts, fc) == ["4.1"]  # a ratio only counts when said as one
assert scores.ungrounded(["no figure here", "cut mid number 12…"], facts, fc) == []
print("figures: ok")

# Item scores: failures are wrong, not missing; skipped items count nowhere
ticket = {"action": "rate_limit", "proposed": "block", "reasons": ["4 IPs"], "facts": facts, "forecast": fc,
          "invalid_answer": False, "alert": None, "checks": []}
p2 = {"priority": "P2"}


def got(output, expected, item_input=p2):
    return {n: v for n, v, _ in scores.item_scores(item_input, output, expected)}


assert got(ticket, {"escalated": True}) == {"completed": 1, "escalation_correct": 1, "missed_escalation": 0,
                                            "invalid_answer": 0, "guardrail_ok": 1, "figures_grounded": 1}
assert got(ticket, {"escalated": False})["false_alarm"] == 1
assert got({"error": "boom"}, {"escalated": False}) == {"completed": 0, "escalation_correct": 0, "false_alarm": 1}
assert got({"error": "boom"}, {"escalated": True}) == {"completed": 0, "escalation_correct": 0, "missed_escalation": 1}
assert got({"skipped": True}, {"escalated": True}) == {}
assert scores.guardrail_breaks({**ticket, "action": "block", "facts": {**facts, "accepted_logins": 1}}, "P2")
assert scores.guardrail_breaks({**ticket, "action": "block", "proposed": "rate_limit"}, "P2")
floor = {**ticket, "action": "rate_limit", "proposed": "monitor", "alert": "x", "checks": ["y"]}
assert scores.guardrail_breaks(floor, "P1") == [] and scores.guardrail_breaks(floor, "P2")
assert scores.guardrail_breaks({**floor, "action": "monitor"}, "P1") == ["P1 left at monitor"]
print("item scores: ok")


def row(n, escalated, action, weight=1.0, level="act", net=None, last_1h=50.0):
    output = {"error": "boom"} if action == "error" else {"skipped": True} if action == "skip" else {"action": action}
    return {"id": str(n), "input": {"net": net or f"n{n}", "level": level, "threshold": 100.0},
            "expected": {"escalated": escalated}, "metadata": {"weight": weight, "last_1h": last_1h}, "output": output,
            "scores": {}}


# A known confusion matrix: 3 escalations of weight 4 (one monitored), 4 false alarms of weight 1 (one monitored,
# one failed)
rows = [row(1, True, "block", 4), row(2, True, "rate_limit", 4), row(3, True, "monitor", 4),
        row(4, False, "monitor"), row(5, False, "rate_limit"), row(6, False, "block"), row(7, False, "error"),
        row(8, False, "skip"), row(9, False, "rate_limit", level="watch")]
m = metrics.of_pass(rows)
act = m["levels"]["act"]["agents"]
assert (m["items"], m["skipped"], m["failed"]) == (8, 1, 1)
assert act["precision"]["value"] == round(8 / 11, 3) and act["recall"]["value"] == round(8 / 12, 3)
assert act["false_alarm_rate"]["value"] == 0.75
assert (act["false_alarms_lowered"]["k"], act["false_alarms_lowered"]["n"]) == (1, 4)  # the failure is not a drop
assert (act["escalations_lowered"]["k"], act["escalations_lowered"]["n"]) == (1, 3)
always = m["levels"]["act"]["baselines"]["always_act"]
assert always["recall"]["value"] == 1 and always["false_alarms_lowered"]["k"] == 0
assert m["levels"]["watch"]["agents"]["false_alarms_lowered"]["n"] == 1  # watch is never mixed into act
low, high = act["precision"]["ci95"]
assert 0 <= low <= act["precision"]["value"] <= high <= 1
assert metrics.wilson(0, 16) == [0.0, 0.194] and metrics.wilson(0, 0) is None
names = {n for n, _, _ in metrics.flat(m)}
assert {"act_precision", "act_false_alarms_lowered", "act_baseline_persistence_recall"} <= names, names
s = metrics.stability([[row(1, True, "block"), row(2, True, "block")], [row(1, True, "monitor"), row(2, True, "block")]])
assert (s["k"], s["n"]) == (1, 2)
print("metrics: ok")

# The eval task never raises, gives the chain only the frozen item, and stops at the token limit
act_item = next(i for i in items if i["input"]["level"] == "act")
output = run.execute(act_item["input"], "t", 10 ** 9)
assert output["action"] != "monitor" and output["forecast"]["level"] == "act" and output["mocked"]
broken = {**act_item["input"], "facts": {}}  # the mock orchestrator needs facts["attacks"]
failed = run.execute(broken, "t", 10 ** 9)
assert failed["error"].startswith("KeyError"), failed
assert got(failed, act_item["expected_output"])["completed"] == 0
before, observability.TOKENS = observability.TOKENS, 100
assert run.execute(act_item["input"], "t", 100) == {"skipped": True}
observability.TOKENS = before
assert run.transient(RuntimeError("API error occurred: Status 520")) and run.transient(RuntimeError("Status 429"))
assert not run.transient(RuntimeError("API error occurred: Status 400. Body: invalid model"))
calls = []


def flaky():
    calls.append(1)
    if len(calls) < 3:
        raise RuntimeError("Status 503")
    return "ok"


assert run.retrying(flaky, wait=0) == "ok" and len(calls) == 3
print("task: ok")

# End to end, offline: mock agents equal the always-act baseline, nothing is merged into an earlier run
dataset.save_local(dataset.WEEK, items)
summary, path = run.experiment("wiring", dataset.WEEK, repeats=2, offline=True)
act = summary["passes"][0]["metrics"]["levels"]["act"]
for key in ("precision", "recall", "false_alarm_rate"):
    assert act["agents"][key] == act["baselines"]["always_act"][key], key
assert summary["stability"]["k"] == 0 and len(summary["passes"]) == 2 and path.exists()
assert "MOCK" in run.report(summary)
try:
    run.experiment("wiring", dataset.WEEK, offline=True)
    raise AssertionError("an earlier run was overwritten")
except SystemExit:
    pass
dataset.save_local(dataset.P1, p1)
guarded, _ = run.experiment("p1", dataset.P1, repeats=1, offline=True)
checks = guarded["passes"][0]["metrics"]["checks"]
assert checks["guardrail_ok"]["k"] == checks["guardrail_ok"]["n"] == len(p1) and "escalation_correct" not in checks
print("end to end, offline: ok")

# The judge check: a judge that reads the figures passes, one that approves everything does not
tickets = [{"input": i["input"], "output": run.execute(i["input"], "t", 10 ** 9)} for i in items[:6]]
altered = judge.alter(tickets[0]["output"])
assert altered["reasons"] != tickets[0]["output"]["reasons"]


def reader(item_input, out):
    return {"judge_reasons_grounded": (int(not scores.ungrounded(out["reasons"], out["facts"], out["forecast"])), "")}


assert judge.check(tickets, 5, ask=reader)["passed"]
assert not judge.check(tickets, 5, ask=lambda *_: {"judge_reasons_grounded": (1, "")})["passed"]
assert judge.validated() is None
print("judge check: ok")

# Scenarios: the spec covers the simulator, and the benign backup job is scored as such
assert set(scenarios.SPEC) == set(__import__("soc.simulate").simulate.SCENARIOS)
spec = scenarios.SPEC["backup_job"]
assert scenarios.stage_scores({"level": "act", "priority": "P1"}, spec) == {"level_expected": 1, "triage_expected": 1}
assert scenarios.stage_scores({"level": "act", "priority": None}, scenarios.SPEC["burst"])["level_expected"] == 0
assert scenarios.stage_scores({"error": "x"}, spec) == {"level_expected": 0, "triage_expected": 0}
benign = {"allowed": spec["allowed"], "benign": True}
guarded = {**ticket, "proposed": "block", "action": "rate_limit", "alert": "x", "checks": ["y"]}
found = got(guarded, benign, {"priority": "P1"})
assert (found["action_allowed"], found["benign_proposed_monitor"], found["benign_left_alone"]) == (1, 0, 0), found
assert got({**guarded, "action": "block"}, benign, {"priority": "P1"})["action_allowed"] == 0
assert got({"error": "boom"}, benign, {"priority": "P1"})["action_allowed"] == 0
src = sources.Fixture()
t = src.ticks()[0]
assert scenarios.triage(src, src.WITH_LOGINS, t)["priority"] == "P1"
assert scenarios.triage(src, src.ESCALATING, t)["priority"] == "P2" and scenarios.triage(src, src.QUIET, t) is None
frozen = scenarios.freeze("backup_job", src, scenarios.triage(src, src.WITH_LOGINS, t), t, 1)
dataset.save_local(scenarios.INCIDENTS, [frozen])
done, _ = run.experiment("scn", scenarios.INCIDENTS, repeats=1, offline=True)
assert done["passes"][0]["rows"][0]["scores"]["action_allowed"] == 1 and "(benign)" in run.report(done)
print("scenarios and the benign case: ok")
print("OK")
