"""Headless test of the demo panel (soc/demo_panel.py) on a LOCAL ClickHouse with the real log loaded:
inject a scenario from the console (escalation by default), check the banner and the network's row, then what the
On call live loop makes of it, then reset.

  CLICKHOUSE_HOST=localhost CLICKHOUSE_PORT=18123 CLICKHOUSE_SECURE=0 CLICKHOUSE_PASSWORD=... \
  python checks/test_demo_panel.py [escalation|backup_job|compromise|burst]

burst is quiet: no analysis. A replay that was running before the inject must be running again afterwards, and so
must a live loop that was running before the reset.

Refuses any other host: it writes ssh_raw and the derived tables. Mock agents, tracing off: no tokens.
Always ends with the database reset, even on failure."""
import json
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
# scenario -> network, level, priority, actions accepted for the analysis
CASES = {"escalation": ("203.0.113.0/24", "act", "P2", ("rate_limit", "block")),
         "backup_job": ("198.51.100.0/24", "act", "P1", ("rate_limit",)),  # false positive: never block
         "compromise": ("192.0.2.0/24", "ok", "P1", ("rate_limit", "block")),  # agents run below act too
         "burst": ("198.51.100.0/24", "ok", "P2", ())}
SCENARIO = sys.argv[1] if len(sys.argv) > 1 else "escalation"
NET, LEVEL, PRIORITY, ACTIONS = CASES[SCENARIO]
EXPECT_ANALYSIS = LEVEL == "act" or PRIORITY == "P1"
os.environ["SOC_TOKEN_BUDGET"] = "1000000"  # mock agents: the budget must not hold a card back
c = data.client()
latest_bt = lambda: c.query("SELECT count(), argMax(run_id, created) FROM ssh_backtests").result_rows[0]


def banner(at):
    return any("SIMULATED ATTACK LOADED" in e.proto.body for e in at.get("html"))


def captions(at):
    return " ".join(x.value for x in at.sidebar.caption)


def analyses():
    """The live loop's analyses of the injected network."""
    path = queue.DIR / "oncall.json"
    records = json.loads(path.read_text()).values() if path.exists() else []
    return [r["incident"] for r in records if r.get("incident") and r["incident"]["net"] == NET]


def settled():
    """The loop has read the injected forecast and has nothing left to analyse."""
    s = harness.loop_status()
    return s.get("forecast_at", "") >= "2018-01-07T18" and not s.get("analysing") and not s.get("held") \
        and (bool(analyses()) or not EXPECT_ANALYSIS)


def button(at, label):
    return [b for b in at.button if b.label == label][0]  # sidebar and modal


assert simulate.loaded(c) == 0, "simulated lines already loaded: run `python -m soc.simulate --reset` first"
before = latest_bt()
try:
    at = AppTest.from_file(APP, default_timeout=300)
    harness.start(False, 24, 2, 1, "2018-01-03 03:00")  # a replay the inject has to stop, then start again
    replay = harness.current()["run_id"]
    at.session_state["view"] = "Agent replay"
    at.run()
    assert not at.exception, at.exception
    button(at, "Simulate attack").click().run()  # the form is a modal; it stays open until dismissed
    assert not at.exception, at.exception
    assert not banner(at) and not button(at, "Inject attack").disabled and button(at, "Reset").disabled
    print("clean state, no banner: ok")

    at.selectbox(key="demo_scenario").set_value(SCENARIO)
    t = time.perf_counter()
    button(at, "Inject attack").click().run()
    assert not at.exception, at.exception
    assert not any(e.value for e in at.error), [e.value for e in at.error]
    print(f"inject from the console: {time.perf_counter() - t:.1f} s")
    assert banner(at)
    row = simulate.risk_row(c, NET)
    print("ssh_risk:", {k: row[k] for k in ("level", "next_6h_median", "next_6h_q90", "last_6h", "origin")})
    assert row["level"] == LEVEL, row
    pill = {"act": "pill act", "watch": "pill warn"}.get(LEVEL, "pill quiet")
    assert any(NET in e.proto.body and pill in e.proto.body for e in at.sidebar.get("html"))
    assert button(at, "Inject attack").disabled  # one scenario at a time
    print(f"banner and {LEVEL} row: ok")

    assert harness.running() and harness.current()["run_id"] != replay
    assert "started again" in at.session_state["demo_resumed"]
    assert "live loop is paused" in captions(at) and not harness.loop_running(), captions(at)
    print("replay running again, live loop left paused: ok")
    harness.stop()

    harness.loop_start(False, 2)
    for _ in range(90):
        if settled():
            break
        time.sleep(2)
    assert settled(), (harness.loop_status(), harness.log_tail(10, "oncall.log"))
    found = analyses()
    if EXPECT_ANALYSIS:
        inc = found[-1]
        print("analysis:", inc["priority"], inc["level"], inc["action"], inc["t"])
        assert inc["priority"] == PRIORITY and inc["level"] == LEVEL and inc["action"] in ACTIONS, inc
    else:
        assert not found, found
    at.run()
    assert "live loop analyses" in captions(at), captions(at)
    print("live loop on the injected data: ok")
    looping = harness.loop_current()["pid"]

    button(at, "Reset").click().run()
    assert not at.exception, at.exception
    assert not banner(at) and simulate.loaded(c) == 0
    assert "Back to the real log" in captions(at), captions(at)
    assert harness.loop_running() and harness.loop_current()["pid"] != looping
    print("reset from the console, banner gone, live loop running again: ok")
finally:
    harness.loop_stop()
    if harness.running():
        harness.stop()
    if simulate.loaded(c):
        print("cleanup reset:", simulate.reset_scenarios(c)["ok"])
    assert simulate.loaded(c) == 0
    assert latest_bt() == before, (latest_bt(), before)
    print("ssh_backtests unchanged:", before)
print("OK")
