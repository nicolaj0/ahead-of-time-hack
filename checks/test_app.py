"""Headless UI test: python checks/test_app.py"""
import os
import pathlib
import tempfile
import time

os.environ.setdefault("MISTRAL_MOCK", "1")
os.environ["SOC_FIXTURE"] = "1"
os.environ.update(LANGFUSE_TRACING_ENABLED="false", LANGFUSE_PUBLIC_KEY="", LANGFUSE_SECRET_KEY="")  # send nothing
os.environ["SOC_QUEUE_DIR"] = tempfile.mkdtemp()  # never touch the real queue
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(pathlib.Path(__file__).resolve().parents[1] / "app.py")


def passed(at):
    return any("results" in s.value for s in at.subheader)


def button(at, label):
    return [b for b in at.button if label in b.label][0]


# SOC console: start the service on synthetic data, wait for one pass, approve an incident, stop it
at = AppTest.from_file(APP, default_timeout=300).run()
assert not at.exception, at.exception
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
print("detail:", [(m.label, m.value) for m in at.metric])
print("subheaders:", [s.value for s in at.subheader])
assert passed(at), [c.value for c in at.code]
assert any("Agents on" in m.value for m in at.markdown) or any("Triage running" in c.value for c in at.caption)
button(at, "Approve").click().run()
assert not at.exception, at.exception
print("decision:", [s.value for s in at.success])
assert at.success

button(at, "Stop").click().run()
assert not at.exception, at.exception
assert any("badge[Stopped]" in m.value for m in at.markdown)

# Forecast lab
lab = AppTest.from_file(APP, default_timeout=300)
lab.session_state["tab"] = "Forecast lab"
lab.run()
assert not lab.exception, lab.exception
print("sections:", [h.value for h in lab.header])
print("metrics:", [(m.label, m.value) for m in lab.metric if "MAE" in m.label])
assert any("Backtest" in h.value for h in lab.header)
print("OK")
