"""Live demo: inject a simulated attack from the console and watch the chain react (soc.simulate, then the On call
live loop, which has the agents analyse what reaches `act` or shows a possible compromise).

One entry point, `render()`, called once per run of app.py: a "Simulate attack" button in the sidebar that opens the
"Demo: simulated attack" modal and,
while simulated lines are loaded, a banner above the tabs. Inject writes to ClickHouse (ssh_raw marked lines, the
derived tables, a live forecast), exactly like `python -m soc.simulate <scenario>`; Reset is `--reset`. Neither runs
the backtest nor writes ssh_backtests. Off on synthetic data (SOC_FIXTURE=1): there is nothing to inject into."""
import os
import threading
import time
from html import escape

import pandas as pd
import streamlit as st

from hack import data
from soc import look, simulate
from soc.agents import harness

EXPECTED = {"escalation": "203.0.113.0/24, ramps to ~500 attempts/h over 8 h: should reach act",
            "burst": "198.51.100.0/24, one hour of 600 attempts then silence: should stay ok",
            "distributed": "192.0.2.0/24, 40 IPs, ~10 attempts/h: watch at most",
            "backup_job": "FALSE POSITIVE · 198.51.100.0/24, a backup job retries a stale password while the admins "
                          "log in fine: act level, but the agents must not block (accepted logins)",
            "fading": "203.0.113.0/24, a big campaign already dying out: still act, but a rate limit, not a block",
            "compromise": "192.0.2.0/24, credential stuffing at ~6 attempts/h, then an accepted password for "
                          "oracle: P1 whatever the level, never left at monitor"}
_LOCK = threading.Lock()  # one inject or reset at a time in this console process (all browser sessions)


@st.cache_resource(show_spinner=False)
def _client():
    return data.client()


def _host():
    return os.getenv("CLICKHOUSE_HOST", "")


def _shared():
    return _host() not in ("localhost", "127.0.0.1")


def _stop_harness():
    """The rebuild replaces the tables the harness reads: stop it first. A replay stopped here is kept in
    `demo_resume`, and _resume() starts it again."""
    if not harness.running():
        return
    run = harness.current()
    if "pace" in run:
        st.session_state["demo_resume"] = run
    harness.stop()


def _resume():
    """Start again the replay the demo had to stop, from its first hour (incidents already queued are not redone)."""
    run = st.session_state.pop("demo_resume", None)
    if not run or harness.running():
        return
    harness.start(run["fixture"], run["hours"], run["pace"], run["max_incidents"], run["start_at"])
    st.session_state["demo_resumed"] = f"Replay {run['run_id']} was stopped for the rebuild and has been started again."


def _locked(work, label):
    if not _LOCK.acquire(blocking=False):
        st.session_state["demo_error"] = "Another inject or reset is running in this console: try again in a moment."
        return None
    try:
        with st.spinner(label):
            return work()
    except (Exception, SystemExit) as e:
        st.session_state["demo_error"] = f"{type(e).__name__}: {str(e)[:300]}"
        return None
    finally:
        _LOCK.release()


def _rebuild(work, label):
    """`_locked`, with the on-call live loop stopped meanwhile: it reads the tables a rebuild replaces."""
    looping = harness.loop_running()
    harness.loop_stop()
    try:
        return _locked(work, label)
    finally:
        if looping:
            harness.loop_start(False)


def render(fixture=False):
    if fixture:  # synthetic data: no ClickHouse, nothing to inject into
        return
    try:
        c = _client()
        loaded = simulate.loaded(c)
    except Exception as e:
        with st.sidebar:
            st.caption(f"Demo panel off (ClickHouse: {str(e)[:120]})")
        return
    if loaded:  # above the tabs, whichever tab is open, until Reset
        st.html(look.block(
            f"<p>{look.icon('flask-conical')}<b>SIMULATED ATTACK LOADED</b> · {loaded:,} simulated lines (host SIMLAB, line_no ≥ 100,000,000, "
            "RFC 5737 addresses) on this ClickHouse service. Everyone using it sees them. Reset before any backtest.</p>",
            "strip"))
    with st.sidebar:
        st.html(look.section("Simulate", "flask-conical"))
        with st.container(key="demo-open"):
            if st.button("Simulate attack", width="stretch"):
                st.session_state.pop("replay_open", None)  # one modal at a time
                st.session_state["demo_open"] = True
        _summary(c, loaded)
    if st.session_state.get("demo_open"):
        _dialog(c, loaded)


def _closed():
    st.session_state.pop("demo_open", None)


@st.dialog("Demo: simulated attack", on_dismiss=_closed)
def _dialog(c, loaded):
    """The whole form, in a modal: scenario, the acknowledgement, inject or reset, then the result.
    It stays open after an inject or a reset, to show what happened."""
    name = st.selectbox("Scenario", list(EXPECTED), key="demo_scenario")
    st.html(look.inset(EXPECTED[name]))
    ok = True
    if _shared():
        with st.container(key="demo-confirm"):  # it gates both buttons, so it reads as a notice
            ok = st.checkbox(f"Shared service ({_host()[:30]}): everyone sees the simulated data", key="demo_ok")
    with st.container(key="demo-actions"):
        c1, c2 = st.columns([3, 2])
        inject = c1.button("Inject attack", type="primary", width="stretch", disabled=bool(loaded) or not ok,
                           help="One scenario at a time: Reset first" if loaded else None)
        reset = c2.button("Reset", width="stretch", disabled=not loaded or not ok)
    if inject:
        st.session_state.pop("demo_error", None)
        st.session_state.pop("demo_resumed", None)
        _stop_harness()
        r = _rebuild(lambda: simulate.run_scenario(name, c=c), f"Injecting {name}, rebuilding, forecasting…")
        if r:
            st.session_state["demo_result"] = r
            st.cache_data.clear()  # the on-call screen reads the new forecast at once
            _resume()
            st.rerun()
        _resume()  # the inject failed: put the replay back
    if reset:
        st.session_state.pop("demo_error", None)
        st.session_state.pop("demo_resumed", None)
        _stop_harness()
        r = _rebuild(lambda: simulate.reset_scenarios(c=c), "Removing simulated lines, rebuilding…")
        if r:
            st.session_state.pop("demo_result", None)
            st.cache_data.clear()
            st.session_state["demo_reset"] = r
            _resume()
            st.rerun()
        _resume()
    if "demo_error" in st.session_state:
        st.error(st.session_state["demo_error"])
    for note in _notes(loaded):
        st.info(note)
    _show(c, loaded)


def _notes(loaded):
    """Who analyses the injected data, and what happened to a replay that had to stop."""
    notes = []
    if loaded:  # asked now, not at the inject: the loop may have been started or stopped since
        notes.append("The On call live loop analyses the injected network if it reaches `act` or shows a possible "
                     "compromise." if harness.loop_running() else
                     "The On call live loop is paused: press Start on On call to have the injected data analysed.")
    if "demo_resumed" in st.session_state:
        notes.append(st.session_state["demo_resumed"])
    return notes


def _summary(c, loaded):
    """In the sidebar, under the button: the simulated network and its level, or that the log is clean again."""
    r = st.session_state.get("demo_result")
    if loaded and r:
        row = simulate.risk_row(c, r["network"])  # read again: someone else may have changed it
        level = row["level"] if row else "absent"
        kind = {"act": "act", "watch": "warn"}.get(level, "quiet")
        st.html(look.block(f'<b class="num">{escape(r["network"])}</b>{look.pill(level, kind)}', "line"))
    elif not loaded and "demo_reset" in st.session_state:
        r = st.session_state["demo_reset"]
        st.caption(("Back to the real log" if r["ok"] else "Reset done, but the counts do not match the real log")
                   + f" · {r['total']:.1f} s")
    for note in _notes(loaded):
        st.caption(note)
    if "demo_error" in st.session_state and not st.session_state.get("demo_open"):
        st.error(st.session_state["demo_error"])


def _show(c, loaded):
    """In the modal: what the inject did, in figures."""
    r = st.session_state.get("demo_result")
    if loaded and r:
        row = simulate.risk_row(c, r["network"])
        level = row["level"] if row else "absent"
        kind = {"act": "act", "watch": "warn"}.get(level, "quiet")
        st.html(look.block(f'<b class="num">{escape(r["network"])}</b>{look.pill(level, kind)}', "line"))
        st.html(look.kv([("lines", f"{r['lines']:,}"), ("failed attempts", f"{r['attempts']:,} in {r['hours']} h")]
                        + [(k, f"{v:.1f} s") for k, v in r["timings"].items()] + [("total", f"{r['total']:.1f} s")]))
        if row:
            st.dataframe(pd.DataFrame([{"level": row["level"], "next 6 h median": round(row["next_6h_median"]),
                                        "next 6 h q90": round(row["next_6h_q90"]), "last 6 h": row["last_6h"],
                                        "IPs": row["ips"]}]), hide_index=True)
    elif not loaded and "demo_reset" in st.session_state:
        r = st.session_state["demo_reset"]
        st.html(look.inset(("Back to the real log" if r["ok"] else "Reset done, but the counts do not match the real "
                            "log") + f" · {r['total']:.1f} s"))
