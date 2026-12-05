"""Headless UI test: python checks/test_app.py"""
import atexit
import json
import os
import pathlib
import sys
import tempfile
import time

os.environ["MISTRAL_MOCK"] = "1"
os.environ["SOC_FIXTURE"] = "1"
os.environ.update(LANGFUSE_TRACING_ENABLED="false", LANGFUSE_PUBLIC_KEY="", LANGFUSE_SECRET_KEY="")  # send nothing
os.environ["SOC_QUEUE_DIR"] = tempfile.mkdtemp()  # never touch the real queue
os.environ.pop("SOC_FIXTURE_LIVE", None)
import streamlit as st  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from soc.agents import harness, queue  # noqa: E402

atexit.register(harness.loop_stop)  # a failed check must not leave the loop running
APP = str(pathlib.Path(__file__).resolve().parents[1] / "app.py")


def app(view=None):
    at = AppTest.from_file(APP, default_timeout=300)
    if view:
        at.session_state["view"] = view
    at.run()
    assert not at.exception, at.exception
    return at


def page(at):
    """The text of every HTML block on the page."""
    return " ".join(e.proto.body for e in at.get("html"))


def keyed(at, prefix):
    return [b for b in at.button if (b.key or "").startswith(prefix)]


def recorded():
    return json.loads((pathlib.Path(os.environ["SOC_QUEUE_DIR"]) / "decisions.json").read_text())


def fresh():
    st.cache_data.clear()
    st.cache_resource.clear()


def loop(at, which):
    next(b for b in at.button if b.key == f"loop-{which}").click().run()
    assert not at.exception, at.exception
    return at


def until(at, ok):
    """Run the page again until the live loop has done its part."""
    for _ in range(90):
        if ok(at):
            return at
        time.sleep(1)
        at.run()
        assert not at.exception, at.exception
    raise AssertionError(page(at)[-2000:] + harness.log_tail(20, "oncall.log"))


def analysed(n):
    path = pathlib.Path(os.environ["SOC_QUEUE_DIR"]) / "oncall.json"
    return lambda at: path.exists() and sum(bool(r.get("incident")) for r in json.loads(path.read_text()).values()) >= n


# On call, live loop stopped: nothing is read and nothing is analysed
at = app()
assert "The live loop is paused" in page(at) and "not an all-clear" in page(at) and not keyed(at, "approve-")
assert not (pathlib.Path(os.environ["SOC_QUEUE_DIR"]) / "oncall.json").exists()
print("paused, nothing read: ok")

# Started: the loop analyses every network at risk, not only the one on screen
loop(at, "start")
assert harness.loop_running()
until(at, analysed(3))
until(at, lambda at: keyed(at, "approve-"))
print("live loop analyses every card: ok")

# On call: one network in the panel with the agents' recommendation, the others listed
assert "waiting for a human decision" in page(at) and "Recommended by the agent" in page(at)
assert "3 high, act now" in page(at) and "SYNTHETIC DATA" in page(at) and "mock agents" in page(at)
assert len(keyed(at, "focus-")) == 2 and len(keyed(at, "approve-")) == 1 and len(keyed(at, "pick-")) == 2
first = keyed(at, "approve-")[0].key.removeprefix("approve-")
assert keyed(at, "pick-block-")[0].disabled  # a network with accepted logins is never blocked
[p for p in at.button_group if p.key == f"score-{first}"][0].set_value(7).run()
keyed(at, "approve-")[0].click().run()
assert not at.exception, at.exception
assert recorded()[first]["score"] == 7, recorded()
assert "recommendation scored 7/10" in page(at)
assert recorded()[first]["approved"] and recorded()[first]["action"] == "rate_limit", recorded()
print("approve the recommendation: ok")

# Review puts another network in the panel; escalating rejects the proposal and records it as such
wanted = keyed(at, "focus-")[0].key.removeprefix("focus-")
keyed(at, "focus-")[0].click().run()
assert keyed(at, "escalate-")[0].key == f"escalate-{wanted}"
keyed(at, "escalate-")[0].click().run()
assert not at.exception, at.exception
assert recorded()[wanted]["score"] is None, recorded()  # not rated: nothing made up
assert recorded()[wanted]["action"] == "escalate" and not recorded()[wanted]["approved"], recorded()
assert "escalated to the SOC lead" in page(at)
print("review and escalate: ok")

# Stopped: the last board stays, marked as paused
loop(at, "stop")
assert not harness.loop_running() and "LIVE LOOP PAUSED" in page(at) and keyed(at, "approve-"), page(at)[-2000:]
print("stopped, board frozen: ok")


def restart():
    """A new queue and a new loop, which takes its environment from this process."""
    harness.loop_stop()
    queue.DIR = pathlib.Path(tempfile.mkdtemp())
    os.environ["SOC_QUEUE_DIR"] = str(queue.DIR)
    fresh()
    return loop(app(), "start")


# Without agents nothing is recommended, and the analyst can still decide
os.environ.update(MISTRAL_MOCK="", MISTRAL_API_KEY="")
at = until(restart(), lambda at: "MISTRAL_API_KEY is not set" in page(at))
assert "Nothing is recommended" in page(at) and "MISTRAL_API_KEY is not set" in page(at), page(at)[-2000:]
assert not [p for p in at.button_group if p.key.startswith("score-")]  # nothing to rate
assert not keyed(at, "approve-") and keyed(at, "retry-") and len(keyed(at, "pick-")) == 3 and keyed(at, "escalate-")
loop(at, "stop")
assert keyed(at, "retry-")[0].disabled  # nobody to ask while the loop is stopped
os.environ["MISTRAL_MOCK"] = "1"
loop(at, "start")
until(at, lambda at: keyed(at, "retry-") and not keyed(at, "retry-")[0].disabled)
keyed(at, "retry-")[0].click().run()
until(at, lambda at: keyed(at, "approve-"))
print("agents unavailable, then retried: ok")

# Calm: nothing at risk
os.environ["SOC_FIXTURE_LIVE"] = "-1"
at = restart()
assert "No network at risk in the next 6 hours" in page(at) and not keyed(at, "approve-"), page(at)[-2000:]
harness.loop_stop()
os.environ.pop("SOC_FIXTURE_LIVE")
fresh()
print("calm screen: ok")


# Agent replay: start the service on synthetic data, wait for one pass, approve an incident, stop it
def passed(at):
    return "results" in page(at)


def button(at, label):
    return [b for b in at.button if label in b.label][0]


at = app("Agent replay")
button(at, "New replay").click().run()  # the set-up is a modal
at.slider[0].set_value(3)  # a short pass
at.slider[1].set_value(0)  # no pause between hours
button(at, "Start").click().run()
assert not at.exception, at.exception
for _ in range(120):
    if passed(at):
        break
    time.sleep(2)
    at.run()
    assert not at.exception, at.exception
assert passed(at), [c.value for c in at.code]
assert "Expected, next 6 h" in page(at) and "Did the escalations follow?" in page(at)
assert "Agents on" in page(at) or any("Triage running" in c.value for c in at.caption)
button(at, "Approve").click().run()
assert not at.exception, at.exception
print("decision:", [s.value for s in at.success])
assert at.success

button(at, "Stop").click().run()
assert not at.exception, at.exception
assert ">Stopped</span>" in page(at)
print("OK")
