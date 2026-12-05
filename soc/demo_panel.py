"""Live demo: inject a simulated attack from the console and watch the chain react (soc.simulate, then the agents).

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
from soc.agents import harness, queue

EXPECTED = {"escalation": "203.0.113.0/24, ramps to ~500 attempts/h over 8 h: should reach act",
            "burst": "198.51.100.0/24, one hour of 600 attempts then silence: should stay ok",
            "distributed": "192.0.2.0/24, 40 IPs, ~10 attempts/h: watch at most",
            "backup_job": "FALSE POSITIVE · 198.51.100.0/24, a backup job retries a stale password while the admins "
                          "log in fine: act level, but the agents must not block (accepted logins)",
            "fading": "203.0.113.0/24, a big campaign already dying out: still act, but a rate limit, not a block",
            "compromise": "192.0.2.0/24, credential stuffing at ~6 attempts/h, then an accepted password for "
                          "oracle: P1 whatever the level, never left at monitor"}
AGENTS = {"run": "Run the agents on it", "force": "Run the agents even if it stays quiet",
          "none": "Only load the data"}
AGENTS_HELP = ["One pass on the injected hour: an incident for `act` or a possible compromise",
               "The same pass, and the simulated network gets a recommendation at `ok` or `watch` too",
               "No agent pass. A running On call live loop still analyses an `act` network by itself"]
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
    `demo_resume`, and _resume() starts it again; the demo's own pass is not."""
    if not harness.running():
        return
    run = harness.current()
    if run["run_id"] != st.session_state.get("demo_run") and "pace" in run:
        st.session_state["demo_resume"] = run
    harness.stop()


def _resume():
    """Start again the replay the demo had to stop, from its first hour (incidents already queued are not redone)."""
    run = st.session_state.pop("demo_resume", None)
    if not run or harness.running():
        return
    harness.start(run["fixture"], run["hours"], run["pace"], run["max_incidents"], run["start_at"])
    st.session_state["demo_resumed"] = f"Replay {run['run_id']} was stopped for the rebuild and has been started again."


def _send_to_agents(origin, network, force=False):
    """One harness pass on the new live origin only; _follow() stops the service when that pass is over."""
    _stop_harness()
    harness.start(False, 1, 0, len(queue.pending()) + 3, f"{pd.Timestamp(origin):%Y-%m-%d %H:%M}",
                  fresh_net=network, force_net=network if force else None)
    st.session_state["demo_run"] = harness.current()["run_id"]
    st.session_state["demo_net"] = network
    st.session_state["demo_agents_note"] = f"Agents: one pass on {network}, run {st.session_state['demo_run']}…"


def outcome(events, network):
    """What the demo pass did about the simulated network, in one sentence."""
    done = next((e for e in reversed(events) if e["kind"] == "incident" and e["net"] == network), None)
    if done:
        return f"Agents: {done['action'].replace('_', ' ')} proposed for {network}, waiting in Agent replay."
    error = next((e for e in reversed(events) if e["kind"] == "error"), None)
    if error:
        return f"Agents: no incident for {network}: {error['message']}"
    held = next((h for e in reversed(events) if e["kind"] == "holds" for h in e["items"] if h["net"] == network), None)
    if held:
        return f"Agents: no incident for {network}: {held['reason']}."
    if any(e["kind"] == "pass_finished" for e in events):
        return (f"Agents: no incident for {network}: below `act` and no accepted login. To get a recommendation "
                f"anyway, Reset and choose “{AGENTS['force']}”.")
    return f"Agents: the pass on {network} did not finish: see the log in Agent replay, Activity."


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


@st.fragment(run_every=2)
def _follow():
    """While the demo pass runs: stop the service once its pass is over (one pass is the demo; Start resumes)."""
    run_id = st.session_state.get("demo_run")
    if not run_id:
        return
    events = queue.events()
    mine = bool(events) and events[0].get("run_id") == run_id
    if (mine and any(e["kind"] == "pass_finished" for e in events)) or not harness.running():
        if not mine and "Another harness" in harness.log_tail(3):  # queue.lock(): e.g. soc.serve already runs one
            st.session_state["demo_note"] = ("A harness this console did not start (soc.serve?) holds the queue: "
                                             "it picks up the injected hour at the end of its current pass.")
        st.session_state["demo_agents_note"] = outcome(events if mine else [], st.session_state["demo_net"])
        _stop_harness()
        del st.session_state["demo_run"]
        _resume()
        st.rerun()
    st.caption("Agents running on the injected hour…")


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
        if st.session_state.get("demo_run"):
            _follow()
    if st.session_state.get("demo_open"):
        _dialog(c, loaded)


def _closed():
    st.session_state.pop("demo_open", None)


@st.dialog("Demo: simulated attack", on_dismiss=_closed)
def _dialog(c, loaded):
    """The whole form, in a modal: scenario, what follows, the acknowledgement, inject or reset, then the result.
    It stays open after an inject or a reset, to show what happened."""
    name = st.selectbox("Scenario", list(EXPECTED), key="demo_scenario")
    st.html(look.inset(EXPECTED[name]))
    mode = st.radio("Agents", list(AGENTS), format_func=AGENTS.get, captions=AGENTS_HELP, key="demo_agents_mode")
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
        st.session_state.pop("demo_note", None)
        st.session_state.pop("demo_agents_note", None)
        st.session_state.pop("demo_resumed", None)
        _stop_harness()
        r = _rebuild(lambda: simulate.run_scenario(name, c=c), f"Injecting {name}, rebuilding, forecasting…")
        if r:
            st.session_state["demo_result"] = r
            st.cache_data.clear()  # the on-call screen reads the new forecast at once
            if mode == "none":
                st.session_state["demo_agents_note"] = "Agents: no pass asked for, only the data was loaded."
                _resume()
            else:
                _send_to_agents(r["origin"], r["network"], mode == "force")
            st.rerun()
        _resume()  # the inject failed: put the replay back
    if reset:
        st.session_state.pop("demo_error", None)
        st.session_state.pop("demo_note", None)
        st.session_state.pop("demo_agents_note", None)
        st.session_state.pop("demo_resumed", None)
        _stop_harness()
        st.session_state.pop("demo_run", None)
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
    if "demo_note" in st.session_state:
        st.info(st.session_state["demo_note"])
    for note in _notes():
        st.info(note)
    _show(c, loaded)


def _notes():
    """What the agents did with the last inject, and what happened to a replay that had to stop."""
    return [st.session_state[k] for k in ("demo_agents_note", "demo_resumed") if k in st.session_state]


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
    for note in _notes():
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
