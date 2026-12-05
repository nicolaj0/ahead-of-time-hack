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
from soc import observability  # noqa: E402
from soc.agents import context, pipeline, queue, sources  # noqa: E402


def service(*args, spent=None):
    """Run the harness as a service on the fixture with mock agents until its first pass ends."""
    d = pathlib.Path(tempfile.mkdtemp())
    if spent is not None:
        (d / "spend.json").write_text(json.dumps({"since": time.time(), "tokens": spent}))
    env = dict(os.environ, MISTRAL_MOCK="1", SOC_QUEUE_DIR=str(d))
    p = subprocess.Popen([sys.executable, "-m", "soc.agents.run", "--fixture", "--loop", *args], cwd=ROOT, env=env,
                         stdout=subprocess.DEVNULL)
    try:
        for _ in range(150):
            time.sleep(1)
            if (d / "events.jsonl").exists() and '"pass_finished"' in (d / "events.jsonl").read_text():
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
incidents, holds, events = service("--hours", "3", "--token-budget", "30000", spent=25000)
assert {i["net"] for i in incidents} == {sources.Fixture.WITH_LOGINS, sources.Fixture.LOW_AND_SLOW}, incidents
assert all(i["priority"] == "P1" and i["action"] == "rate_limit" for i in incidents)
assert all(i["alert"].startswith("CHECK THIS LOGIN FIRST") for i in incidents)
assert not next(i for i in incidents if i["net"] == sources.Fixture.LOW_AND_SLOW)["forecast"]  # no series, still seen
assert any(h["net"] == sources.Fixture.ESCALATING and h["reason"] == "token budget reached" for h in holds)
done = next(e for e in events if e["kind"] == "pass_finished")
assert done["caught"] > 0 and done["false_alarms"] == 0, done
print("priorities and reserve: ok")

# With no tokens left nothing is analysed, and the analyst is told
incidents, holds, _ = service("--hours", "2", "--token-budget", "30000", spent=30000)
assert not incidents and any(h["priority"] == "P1" and h["reason"] == "token budget reached" for h in holds)
print("exhausted budget is visible: ok")

# Alert levels are B's rule; guardrails hold whatever the models say
assert [sources.level_of(m, q, 100) for m, q in ((100, 300), (99, 100), (10, 99))] == ["act", "watch", "ok"]
assert pipeline.guard("block", None, {"accepted_logins": 2}, "P2")[0] == "rate_limit"
assert pipeline.guard("rate_limit", "monitor", {"accepted_logins": 1}, "P1")[0] == "rate_limit"
assert pipeline.guard("rate_limit", "block", {"accepted_logins": 0}, "P2")[0] == "rate_limit"  # never escalates
assert pipeline.guard("block", "monitor", {"accepted_logins": 0}, "P2")[0] == "monitor"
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
queue.decide("a", False, True, "shared university network")
n = len(FakeMistral.sent)
incident(small, t + pd.Timedelta(hours=1))
prompts = json.dumps(FakeMistral.sent[n:])
assert "shared university network" in prompts and "analyst: rejected" in prompts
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
