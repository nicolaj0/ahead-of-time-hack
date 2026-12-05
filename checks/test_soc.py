"""Offline test of the SOC agents: python checks/test_soc.py
Synthetic data, mock agents or a fake Mistral client, tracing off: no keys, no tokens, nothing sent anywhere."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["LANGFUSE_TRACING_ENABLED"] = "false"
os.environ.update(MISTRAL_API_KEY="fake", MISTRAL_MODEL="mistral-large-4", SOC_CACHE="0",
                  SOC_QUEUE_DIR=tempfile.mkdtemp())
os.environ.pop("MISTRAL_MOCK", None)
os.environ.pop("MISTRAL_REASONING_EFFORT", None)

import pandas as pd  # noqa: E402
from mistralai.client.models import AssistantMessage  # noqa: E402

import mistralai.client as mistral_sdk  # noqa: E402
from soc import observability, risk  # noqa: E402
from soc.agents import context, pipeline, queue, sources  # noqa: E402


def service(*args, spent=None, passes=1, decide=False):
    """Run the harness as a service on the fixture with mock agents until its first pass ends."""
    d = pathlib.Path(tempfile.mkdtemp())
    if spent is not None:
        (d / "spend.json").write_text(json.dumps({"since": time.time(), "tokens": spent}))
    env = dict(os.environ, MISTRAL_MOCK="1", SOC_QUEUE_DIR=str(d))
    p = subprocess.Popen([sys.executable, "-m", "soc.agents.run", "--fixture", "--loop", *args], cwd=ROOT, env=env,
                         stdout=subprocess.DEVNULL)
    try:
        for _ in range(150):
            time.sleep(0.2)
            log = (d / "events.jsonl").read_text() if (d / "events.jsonl").exists() else ""
            if decide and '"pass_finished"' in log and not (d / "decisions.json").exists():
                ids = [i["id"] for i in json.loads((d / "queue.json").read_text())]
                (d / "decisions.json").write_text(json.dumps({i: {"approved": False, "comment": ""} for i in ids}))
            if log.count('"pass_finished"') >= passes:
                break
        else:
            raise AssertionError("no pass finished in time")
    finally:
        p.terminate()
        p.wait()
    events = [json.loads(line) for line in (d / "events.jsonl").read_text().splitlines()]
    incidents = json.loads((d / "queue.json").read_text()) if (d / "queue.json").exists() else []
    return incidents, [h for e in events if e["kind"] == "holds" for h in e["items"]], events


class FakeMistral:
    """Stands in for the Mistral client: records requests, answers a fixed proposal."""
    sent, finish = [], "stop"

    def __init__(self, **_):
        self.chat = self

    def complete(self, **kw):
        FakeMistral.sent.append(json.loads(json.dumps(kw)))
        if kw.get("tool_choice") == "any":
            calls = [{"id": f"c{n}", "type": "function", "function": {"name": t["function"]["name"], "arguments": "{}"}}
                     for n, t in enumerate(kw["tools"])]
            message = {"role": "assistant", "content": "", "tool_calls": calls}
        else:
            message = {"role": "assistant", "content": json.dumps(
                {"action": "rate_limit", "reasons": ["r " * 200] * 5, "note": "n " * 200, "headline": "h " * 200,
                 "risk": "k " * 200})}
        choice = types.SimpleNamespace(message=AssistantMessage.model_validate(message), finish_reason=FakeMistral.finish)
        return types.SimpleNamespace(usage=types.SimpleNamespace(prompt_tokens=10, completion_tokens=5), choices=[choice])


mistral_sdk.Mistral = FakeMistral


def incident(src, t, net=sources.Fixture.WITH_LOGINS):
    candidate = next(c for c in src.candidates(t) if c["net"] == net)
    return pipeline.run_incident(src, {**candidate, "priority": "P1"}, t, case_file=queue.case_file(net, t.isoformat()))


def sizes(calls):
    return [len(json.dumps(c["messages"])) // 4 for c in calls]


# Possible compromises are analysed even with only the reserved tokens left; the rest is listed, not hidden
incidents, holds, events = service("--hours", "3", "--token-budget", "30000", spent=19000)
assert {i["net"] for i in incidents} == {sources.Fixture.WITH_LOGINS, sources.Fixture.LOW_AND_SLOW}, incidents
assert all(i["priority"] == "P1" and i["action"] == "rate_limit" for i in incidents)
assert all(i["alert"].startswith("CHECK THIS LOGIN FIRST") and i["checks"] for i in incidents)
assert not next(i for i in incidents if i["net"] == sources.Fixture.LOW_AND_SLOW)["forecast"]  # no series, still seen
assert any(h["net"] == sources.Fixture.ESCALATING and h["reason"] == "token budget reached" for h in holds)
done = next(e for e in events if e["kind"] == "pass_finished")
assert done["caught"] > 0 and done["false_alarms"] == 0, done
judged = [i for i in incidents if i["escalation_happened"] is not None]  # the eval: action against what followed
assert judged and all(i["correct"] == pipeline.matches_outcome(i["action"], i["escalation_happened"]) for i in judged)
assert all(i["correct"] is None for i in incidents if i["escalation_happened"] is None)
assert (done["scored"], done["matched"]) == (len(judged), sum(i["correct"] for i in judged)), done
print("priorities, reserve and eval: ok")

# A P1 only starts if a whole incident still fits in the budget
incidents, holds, _ = service("--hours", "2", "--token-budget", "30000", spent=21000)
assert not incidents, incidents

# What could not be analysed stays listed after its signal is gone (the login of tick 1 expires after 6 h)
incidents, _, events = service("--hours", "12", "--token-budget", "30000", spent=30000)
final = [e for e in events if e["kind"] == "holds"][-1]
assert not incidents and any(h["net"] == sources.Fixture.WITH_LOGINS and h["priority"] == "P1" for h in final["items"])
print("exhausted budget stays visible: ok")

# Replaying the window again does not reopen what the analyst already decided
incidents, _, events = service("--hours", "3", passes=3, decide=True)
first = next(e for e in events if e["kind"] == "pass_finished")["opened"]
assert len(incidents) == first > 0 and [e for e in events if e["kind"] == "pass_finished"][-1]["opened"] == first
print("no reopening on replay: ok")

# A second harness on the same queue is refused
queue.DIR = pathlib.Path(tempfile.mkdtemp())
held = queue.lock()
other = subprocess.run([sys.executable, "-m", "soc.agents.run", "--fixture", "--hours", "1"], cwd=ROOT, text=True,
                       capture_output=True, env=dict(os.environ, MISTRAL_MOCK="1", SOC_QUEUE_DIR=str(queue.DIR)))
assert held and other.returncode != 0 and "Another harness" in other.stderr, other.stderr
held.close()
queue.DIR = pathlib.Path(tempfile.mkdtemp())
print("one harness at a time: ok")

# The on-call board: figures per card, quiet networks counted, pace only when it rises, the agents with no fallback
assert risk.pace(pd.Series([1, 1, 3, 3])) == 3 and risk.pace(pd.Series([3, 3, 3, 3])) is None
assert risk.pace(pd.Series([0, 0, 3, 3])) is None
src = sources.Fixture()
board = risk.board(src)
assert [c["net"] for c in board["cards"]][:2] == [src.WITH_LOGINS, src.LOW_AND_SLOW] and board["quiet"] == 1, board
card = next(c for c in board["cards"] if c["net"] == src.ESCALATING)
assert card["median"] > card["threshold"] and not card["no_block"] and card["known_logins"] == 0
low = next(c for c in board["cards"] if c["net"] == src.LOW_AND_SLOW)
assert low["median"] is None and low["last_6h"] > 0 and low["no_block"] and low["checks"]
found = risk.analyse(src, board["candidates"][low["id"]], pd.Timestamp(low["t"]))
assert found["action"] == "rate_limit" and found["priority"] == "P1" and found["seconds"] >= 0
row = risk.ticket(low, risk.ESCALATE, found)
assert (row["action"], row["proposed"], row["priority"]) == ("escalate", "rate_limit", "P1")
assert risk.ticket(card, "monitor")["proposed"] == ""  # decided without the agents
parse, pipeline._parse = pipeline._parse, lambda message: {"action": "reboot"}
try:
    risk.analyse(src, board["candidates"][card["id"]], pd.Timestamp(card["t"]))
    raise AssertionError("an answer outside the closed list was recommended")
except RuntimeError:
    pass
pipeline._parse = parse
queue.oncall_put("a", since=1.0)
queue.oncall_put("a", incident=found)
assert queue.oncall("a")["since"] == 1.0 and queue.oncall("a")["incident"]["net"] == src.LOW_AND_SLOW
mock, os.environ["MISTRAL_MOCK"] = os.environ.get("MISTRAL_MOCK", ""), "1" if found["mocked"] else ""
assert risk.stored_incident("a")["net"] == src.LOW_AND_SLOW and risk.failure("a") is None
os.environ["MISTRAL_MOCK"] = "" if found["mocked"] else "1"
assert risk.stored_incident("a") is None  # made in the other mode
os.environ["MISTRAL_MOCK"] = mock
queue.oncall_put("b", failed="RuntimeError: no")
assert risk.failure("b") == "RuntimeError: no"
queue.oncall_put("b", failed=None)
assert risk.failure("b") is None
queue.DIR = pathlib.Path(tempfile.mkdtemp())
print("on-call board: ok")

# The live loop's trace: what it read, which agent began and finished what, and idle reads counted, not repeated
from soc.agents import watch  # noqa: E402

mock, os.environ["MISTRAL_MOCK"] = os.environ.get("MISTRAL_MOCK", ""), "1"
queue.DIR = pathlib.Path(tempfile.mkdtemp())
loop, seen = watch.Loop(True), []
publish = loop.publish
loop.publish = lambda: (publish(), seen.append(json.loads((queue.DIR / "oncall_loop.json").read_text())))
assert loop.tick()
kinds = [e["kind"] for e in loop.trace]
assert kinds[:2] == ["read", "start"] and kinds[-1] == "done", kinds
assert {e["agent"] for e in loop.trace if e["kind"] == "step"} == set(pipeline.AGENTS)
assert [e["agent"] for e in loop.trace if e["kind"] == "begin"][0] == "orchestrator"
assert any(list((s["analysing"] or {}).get("running", {})) == ["orchestrator", "data"] for s in seen)
assert seen[-1]["analysing"] is None
while loop.tick():
    pass
assert not loop.tick()
assert loop.trace[-1]["kind"] == "read" and loop.trace[-1]["count"] >= 2, loop.trace[-1]
assert len(loop.trace) <= watch.TRACE
os.environ["MISTRAL_MOCK"] = mock
queue.DIR = pathlib.Path(tempfile.mkdtemp())
print("live loop trace: ok")

# Alert levels are B's rule; guardrails hold whatever the models say
assert [sources.level_of(m, q, 100) for m, q in ((100, 300), (99, 100), (10, 99))] == ["act", "watch", "ok"]
assert pipeline.guard("block", None, {"accepted_logins": 2}, "P2")[0] == "rate_limit"
assert pipeline.guard("rate_limit", "monitor", {"accepted_logins": 1}, "P1")[0] == "rate_limit"
assert pipeline.guard("rate_limit", "block", {"accepted_logins": 0}, "P2")[0] == "rate_limit"  # never escalates
assert pipeline.guard("block", "monitor", {"accepted_logins": 0}, "P2")[0] == "monitor"
assert pipeline.matches_outcome("rate_limit", True) and pipeline.matches_outcome("monitor", False)
assert not pipeline.matches_outcome("block", False) and not pipeline.matches_outcome("monitor", True)
print("levels and guardrails: ok")

# Context budget: trims only what is not evidence, and refuses to hide evidence
big = {"activity": {"accepted_logins": 3, "users": [f"u{i}" for i in range(1000)], "banner": "x\x00" * 5000}}
out, size, trimmed = context.fit(big, 750)
assert size <= 750 and out["activity"]["accepted_logins"] == 3 and "\x00" not in out["activity"]["banner"]
assert trimmed == ["activity.banner", "activity.users"]
try:
    context.fit({"case_file": ["y" * 10000]}, 400)
    raise AssertionError("protected evidence was trimmed")
except context.ContextOverflow:
    pass
print("context budget: ok")

# What the analyst and the agents get for one network is bounded, whatever the size of the log
large = sources.Fixture(days=60, extra=2000)
assert len(large.history(sources.Fixture.ESCALATING, large.ticks()[0])) == sources.HISTORY_HOURS
print("bounded read: ok")

# Whatever the model writes, what reaches the screen is short
long = incident(sources.Fixture(), sources.Fixture().ticks()[0])
assert len(long["reasons"]) == 3 and max(map(len, long["reasons"])) <= 90
assert len(long["critic_note"]) <= 120 and len(long["headline"]) <= 80 and len(long["risk"]) <= 120
print("short ticket: ok")

# The analyst's earlier decision reaches the next prompt for the same network
small = sources.Fixture()
t = small.ticks()[0]
first = incident(small, t)
queue.add({**first, "id": "a"})
queue.decide("a", False, True, "shared university network", score=3)
n = len(FakeMistral.sent)
incident(small, t + pd.Timedelta(hours=1))
prompts = json.dumps(FakeMistral.sent[n:])
assert "shared university network" in prompts and "analyst: rejected, scored 3/10" in prompts
print("case file: ok")

# Context per call does not depend on how many networks exist; every call carries its reply cap and low effort
queue.DIR = pathlib.Path(tempfile.mkdtemp())
n = len(FakeMistral.sent)
incident(small, t)
a = sizes(FakeMistral.sent[n:])
n = len(FakeMistral.sent)
incident(large, large.ticks()[0])
b = sizes(FakeMistral.sent[n:])
assert len(a) == 4 and all(abs(x - y) < 60 for x, y in zip(a, b)), (a, b)
assert all(c["max_tokens"] == 6000 and c["reasoning_effort"] == "low" for c in FakeMistral.sent)
print("constant context:", a, "ok")

# A cut-off reply is an error, and the same request is not paid for twice; a good reply is cached
os.environ.update(SOC_CACHE="1", SOC_CACHE_DIR=tempfile.mkdtemp())
FakeMistral.finish, n = "length", len(FakeMistral.sent)
for _ in range(2):
    try:
        observability.chat([{"role": "user", "content": "x"}], max_tokens=6000)
        raise AssertionError("cut-off reply accepted")
    except RuntimeError:
        pass
assert len(FakeMistral.sent) - n == 1
FakeMistral.finish, n = "stop", len(FakeMistral.sent)
observability.chat([{"role": "user", "content": "y"}])
observability.chat([{"role": "user", "content": "y"}])
assert len(FakeMistral.sent) - n == 1
print("cut-off and cache: ok")
print("OK")
