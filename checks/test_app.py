"""Headless UI test: python checks/test_app.py"""
import json
import os
import pathlib
import tempfile
import time

os.environ["MISTRAL_MOCK"] = "1"
os.environ["SOC_FIXTURE"] = "1"
os.environ.update(LANGFUSE_TRACING_ENABLED="false", LANGFUSE_PUBLIC_KEY="", LANGFUSE_SECRET_KEY="")  # send nothing
os.environ["SOC_QUEUE_DIR"] = tempfile.mkdtemp()  # never touch the real queue
os.environ.pop("SOC_FIXTURE_LIVE", None)
import streamlit as st  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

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


# On call: one network in the panel with the agents' recommendation, the others listed
at = app()
assert "waiting for a human decision" in page(at) and "Recommended by the agent" in page(at)
assert "3 high, act now" in page(at) and "SYNTHETIC DATA" in page(at) and "mock agents" in page(at)
assert len(keyed(at, "focus-")) == 2 and len(keyed(at, "approve-")) == 1 and len(keyed(at, "pick-")) == 2
first = keyed(at, "approve-")[0].key.removeprefix("approve-")
assert keyed(at, "pick-block-")[0].disabled  # a network with accepted logins is never blocked
keyed(at, "approve-")[0].click().run()
assert not at.exception, at.exception
assert recorded()[first]["approved"] and recorded()[first]["action"] == "rate_limit", recorded()
print("approve the recommendation: ok")

# Review puts another network in the panel; escalating rejects the proposal and records it as such
wanted = keyed(at, "focus-")[0].key.removeprefix("focus-")
keyed(at, "focus-")[0].click().run()
assert keyed(at, "escalate-")[0].key == f"escalate-{wanted}"
keyed(at, "escalate-")[0].click().run()
assert not at.exception, at.exception
assert recorded()[wanted]["action"] == "escalate" and not recorded()[wanted]["approved"], recorded()
assert "escalated to the SOC lead" in page(at)
print("review and escalate: ok")

# Without agents nothing is recommended, and the analyst can still decide
os.environ.update(MISTRAL_MOCK="", MISTRAL_API_KEY="")
fresh()
at = app()
assert "Nothing is recommended" in page(at) and "MISTRAL_API_KEY is not set" in page(at), page(at)[-2000:]
assert not keyed(at, "approve-") and keyed(at, "retry-") and len(keyed(at, "pick-")) == 3 and keyed(at, "escalate-")
os.environ["MISTRAL_MOCK"] = "1"
keyed(at, "retry-")[0].click().run()
assert not at.exception and keyed(at, "approve-"), at.exception
print("agents unavailable, then retried: ok")

# Calm: nothing at risk
os.environ["SOC_FIXTURE_LIVE"] = "-1"
fresh()
at = app()
assert "No network at risk in the next 6 hours" in page(at) and not keyed(at, "approve-"), page(at)[-2000:]
os.environ.pop("SOC_FIXTURE_LIVE")
fresh()
print("calm screen: ok")


# Agent replay: start the service on synthetic data, wait for one pass, approve an incident, stop it
def passed(at):
    return "results" in page(at)


def button(at, label):
    return [b for b in at.button if label in b.label][0]


at = app("Agent replay")
at.sidebar.slider[0].set_value(3)  # a short pass
at.sidebar.slider[1].set_value(0)  # no pause between hours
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

# Forecast lab
lab = app("Forecast lab")
assert "Backtest on data the model has never seen" in page(lab) and "Mean error (MAE)" in page(lab)
print("OK")
