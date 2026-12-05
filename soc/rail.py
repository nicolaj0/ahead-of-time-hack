"""The status block of the sidebar: what is going on right now, on every view, without opening the view.
Read-only: it shows the on-call board, the live loop, the replay service, the agent at work, the queue and today's tokens. The
figures come from where each view already reads them (soc/oncall.py, soc/console.py, soc/agents/queue.py)."""
import os

import streamlit as st

from soc import console, look, oncall
from soc.agents import harness, queue

REFRESH = 3  # seconds


def working():
    """(agent, network) of the harness's analysis in progress, or None."""
    _, state, events = console.current_run()
    started = console.last(events, "incident_started")
    if state not in ("Running", "Starting") or not started:
        return None
    seen = [e for e in events if e.get("id") == started["id"]]
    if any(e["kind"] in ("incident", "error") for e in seen):
        return None
    steps = {e["agent"] for e in seen if e["kind"] == "step"}
    # the orchestrator calls the data and forecast agents itself, so it is the one at work until it answers
    return next((a for a in ("orchestrator", "critic", "drafter") if a not in steps), "drafter"), started["net"]


def rows():
    """Each row: (led, label, value, hint). led: "act" (red), "live" (amber, moving), "on", "off"."""
    out = []
    looping, loop = harness.loop_running(), harness.loop_current()
    try:  # the on-call board: one cached read, shared with the on-call screen; the last one while paused
        snap = oncall.board(looping)
        if snap is None:
            out.append(("off", "On-call board", "not read", "Start the live loop to read it"))
        else:
            done = {**queue.decisions(), **oncall._last()["done"]}
            if looping and not console.FIXTURE:
                done.update(oncall.stored(snap["run_id"]))
            waiting = sum(c["id"] not in done for c in snap["cards"]) + snap["more"]
            out.append(("act" if waiting else "off", "To decide", f"{waiting:,}", "Networks at risk waiting for a human"))
            out.append(("on" if snap["watch"] else "off", "To watch", f"{len(snap['watch']):,}",
                        "Only the worst case is over the threshold"))
    except (Exception, SystemExit) as e:
        out.append(("act", "On-call board", "unreadable", f"{type(e).__name__}: {str(e)[:120]}"))
    failed = bool(loop) and not looping and not loop.get("stopped")
    out.append(("live" if looping else "act" if failed else "off", "Live loop",
                "running" if looping else "failed" if failed else "paused",
                "The loop that reads the forecast and has the agents analyse what is new"))
    analysing = harness.loop_status().get("analysing")  # one at a time
    at_work = working()
    _, state, _ = console.current_run()
    live = state in ("Running", "Starting")
    out.append(("live" if live else "off", "Replay", state.lower(), "The service that replays the log hour by hour"))
    if at_work:
        out.append(("live", "Agent", f"{at_work[0]} · {at_work[1]}", "The agent at work in the replay, and its network"))
    elif analysing:
        agent = list(analysing.get("running") or {})[-1:]
        out.append(("live", "Agent", " · ".join(["on call", *agent, analysing["net"]]),
                    "The agent at work in the live loop, and its network"))
    else:
        out.append(("off", "Agent", "idle", "No agent is working"))
    pending = len(queue.pending())
    out.append(("on" if pending else "off", "Replay queue", f"{pending:,} waiting", "Incidents of the replay waiting for a human"))
    return out


def status():
    """The block itself. A fragment, so it keeps up while the page under it stands still."""
    spent, budget = queue.spent_today(), int(os.getenv("SOC_TOKEN_BUDGET") or 30000)
    st.html(look.status("Status", rows(), ("Tokens today", spent, budget)))


def render():
    with st.sidebar:
        st.fragment(status, run_every=REFRESH)()
