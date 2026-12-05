"""Headless test of the demo panel (soc/demo_panel.py) on a LOCAL ClickHouse with the real log loaded:
inject escalation from the console, check the banner, the `act` row and the incident in the queue, then reset.

  CLICKHOUSE_HOST=localhost CLICKHOUSE_PORT=18123 CLICKHOUSE_SECURE=0 CLICKHOUSE_PASSWORD=... \
  python checks/test_demo_panel.py

Refuses any other host: it writes ssh_raw and the derived tables. Mock agents, tracing off: no tokens.
Always ends with the database reset, even on failure."""
import os
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if os.getenv("CLICKHOUSE_HOST") not in ("localhost", "127.0.0.1"):
    sys.exit("Local ClickHouse only: set CLICKHOUSE_HOST=localhost (and PORT, SECURE=0, PASSWORD).")
os.environ.update(MISTRAL_MOCK="1", LANGFUSE_TRACING_ENABLED="false", LANGFUSE_PUBLIC_KEY="", LANGFUSE_SECRET_KEY="",
                  SOC_QUEUE_DIR=tempfile.mkdtemp())
os.environ.pop("SOC_FIXTURE", None)
from streamlit.testing.v1 import AppTest  # noqa: E402

from hack import data  # noqa: E402
from soc import simulate  # noqa: E402
from soc.agents import harness, queue  # noqa: E402

APP = str(ROOT / "app.py")
c = data.client()
latest_bt = lambda: c.query("SELECT count(), argMax(run_id, created) FROM ssh_backtests").result_rows[0]


def banner(at):
    return any("SIMULATED ATTACK LOADED" in e.proto.body for e in at.get("html"))


def button(at, label):
    return [b for b in at.button if b.label == label][0]  # sidebar and modal


assert simulate.loaded(c) == 0, "simulated lines already loaded: run `python -m soc.simulate --reset` first"
before = latest_bt()
try:
    at = AppTest.from_file(APP, default_timeout=300)
    at.session_state["view"] = "Agent replay"  # the view that offers the agents' pass
    at.run()
    assert not at.exception, at.exception
    button(at, "Simulate attack").click().run()  # the form is a modal; it stays open until dismissed
    assert not at.exception, at.exception
    assert not banner(at) and not button(at, "Inject attack").disabled and button(at, "Reset").disabled
    print("clean state, no banner: ok")

    at.selectbox(key="demo_scenario").set_value("escalation")
    t = time.perf_counter()
    button(at, "Inject attack").click().run()
    assert not at.exception, at.exception
    assert not any(e.value for e in at.error), [e.value for e in at.error]
    print(f"inject from the console: {time.perf_counter() - t:.1f} s")
    assert banner(at)
    row = simulate.risk_row(c, "203.0.113.0/24")
    print("ssh_risk:", {k: row[k] for k in ("level", "next_6h_median", "next_6h_q90", "last_6h", "origin")})
    assert row["level"] == "act", row
    assert any("203.0.113.0/24" in e.proto.body and "pill act" in e.proto.body for e in at.sidebar.get("html"))
    assert button(at, "Inject attack").disabled  # one scenario at a time
    print("banner and act row: ok")

    # the agents: one harness pass on the injected hour, then the service stops by itself
    for _ in range(90):
        if any(i["net"] == "203.0.113.0/24" for i in queue.pending()) and not harness.running():
            break
        time.sleep(2)
        at.run()
        assert not at.exception, at.exception
    inc = next(i for i in queue.pending() if i["net"] == "203.0.113.0/24")
    print("incident:", inc["priority"], inc["level"], inc["action"], inc["t"])
    assert inc["priority"] == "P2" and inc["level"] == "act" and inc["action"] in ("rate_limit", "block")
    at.run()
    assert not harness.running() and "demo_run" not in at.session_state
    print("queued for the analyst, harness stopped after its pass: ok")

    button(at, "Reset").click().run()
    assert not at.exception, at.exception
    assert not banner(at) and simulate.loaded(c) == 0
    assert any("Back to the real log" in x.value for x in at.sidebar.caption), [x.value for x in at.sidebar.caption]
    print("reset from the console, banner gone: ok")
finally:
    if harness.running():
        harness.stop()
    if simulate.loaded(c):
        print("cleanup reset:", simulate.reset_scenarios(c)["ok"])
    assert simulate.loaded(c) == 0
    assert latest_bt() == before, (latest_bt(), before)
    print("ssh_backtests unchanged:", before)
print("OK")
