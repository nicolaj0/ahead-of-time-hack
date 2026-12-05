"""The analyst's console. Order of reading: what needs me, how bad, what is proposed, the evidence, decide.
Facts come from code; the models' words are short labels, and everything longer is one click away."""
import os
import time
from html import escape

import altair as alt
import pandas as pd
import streamlit as st
from langfuse import get_client

from hack import agent
from soc import look
from soc.agents import harness, queue, sources

FIXTURE = os.getenv("SOC_FIXTURE") == "1"  # offline tests only: synthetic data instead of ClickHouse
DEMO_START = pd.Timestamp("2018-01-03 03:00")  # a stretch of the log with campaigns escalating
URGENT = ("token budget reached", "agents paused after repeated failures", "agents failed")
AGENTS = ("data", "forecast", "orchestrator", "critic", "drafter")
LABEL = {"monitor": "MONITOR", "rate_limit": "RATE LIMIT", "block": "BLOCK"}


def when(stamp):
    return stamp[5:16].replace("T", " ")


@st.cache_data(show_spinner=False)
def trace_url(trace_id):
    if not trace_id or not agent.langfuse_ok():
        return None
    try:
        return get_client().get_trace_url(trace_id=trace_id)
    except Exception:
        return None


@st.cache_data(ttl=300, show_spinner=False)
def origins():
    return (sources.Fixture() if FIXTURE else sources.ClickHouse()).ticks()


def current_run():
    """(run, state, events of that run)."""
    run, events = harness.current(), queue.events()
    if not run:
        return None, "Not started", events
    mine = bool(events) and events[0].get("run_id") == run["run_id"]
    if mine and any(e["kind"] == "run_finished" for e in events):
        state = "Finished"
    elif harness.running():
        state = "Running" if mine else "Starting"
    else:
        state = "Stopped" if run.get("stopped") or not mine else "Failed"
    return run, state, events if mine or not harness.running() else []


def last(events, kind):
    return next((e for e in reversed(events) if e["kind"] == kind), None)


def _replay_closed():
    st.session_state.pop("replay_open", None)


@st.dialog("Replay the log", on_dismiss=_replay_closed)
def replay_dialog():
    """Where the replay starts and how fast it goes. A modal: too much for the sidebar, and set once per run."""
    st.html(look.inset("The agents walk through the log hour by hour, from the hour you choose, and queue what needs a "
                       "human. Nothing is executed."))
    try:
        ticks = origins()
    except (Exception, SystemExit) as e:
        st.error(f"ClickHouse: {str(e)[:200]}")
        ticks = []
    start_at = st.selectbox("Replay from (log time)", ticks, format_func=lambda t: f"{t:%Y-%m-%d %H:00}",
                            index=ticks.index(DEMO_START) if DEMO_START in ticks else 0)
    hours = st.slider("Hours of log per pass", 1, 168, 24)
    pace = st.slider("Pause between hours (s)", 0, 10, 2)
    backlog = st.slider("Max waiting for a human", 1, 20, 2, help="The replay waits while this many incidents are open")
    with st.container(key="dialog-actions"):
        cancel, start = st.columns([1, 2])
        if cancel.button("Cancel", width="stretch"):
            _replay_closed()
            st.rerun()
        if start.button("Start", type="primary", disabled=harness.running() or not ticks, width="stretch"):
            _replay_closed()
            harness.start(FIXTURE, hours, pace, backlog, f"{start_at:%Y-%m-%d %H:%M}")
            st.rerun()


def sidebar():
    """Two buttons: set up a replay (in a modal), or stop the one that runs."""
    with st.sidebar:
        running = harness.running()
        st.html(look.section("Replay", "history"))
        with st.container(key="replay-run"):  # one of the two is always off: the other carries the weight
            c1, c2 = st.columns([3, 2])
            if c1.button("New replay", type="primary", disabled=running, width="stretch"):
                st.session_state.pop("demo_open", None)  # one modal at a time
                st.session_state["replay_open"] = True
            if c2.button("Stop", disabled=not running, width="stretch"):
                harness.stop()
                st.rerun()
    if st.session_state.get("replay_open"):
        replay_dialog()


def rail_note():
    """The foot of the sidebar, on every view."""
    model = "mock, fixed rules" if agent.mocked() else os.getenv("MISTRAL_MODEL", "mistral-large-latest")
    st.sidebar.html(look.rail_note([("brain", f"Agents: {model}"),
                                    ("info", "Nothing is ever executed: a decision is only recorded.")]))


def header(was_running):
    """One line of state, then only what is urgent."""
    if harness.running() != was_running:
        st.rerun()  # full rerun: updates the buttons and starts or stops the refresh
    run, state, events = current_run()
    tick, holds = last(events, "tick"), last(events, "holds")
    spent, budget = queue.spent_today(), int(os.getenv("SOC_TOKEN_BUDGET") or 30000)
    kind = {"Running": "", "Starting": "warn", "Failed": "warn"}.get(state, "quiet")
    live = " live" if state in ("Running", "Starting") else ""
    pills = (look.pill(state, kind + live) + look.pill(f"{len(queue.pending())} waiting", flash="replay/waiting")
             + look.pill(f"tokens {spent / 1000:.1f}k / {budget / 1000:.0f}k", "quiet"))
    badge = ("SYNTHETIC DATA (test mode) · " if FIXTURE else "") + f"log {when(tick['t']) if tick else '-'}"
    st.html(look.top("Agent replay", pills, badge, ico="history"))  # a full line: it must not wrap when the sidebar is open
    st.html(look.script(), unsafe_allow_javascript=True)  # washes the values that change between two refreshes
    skipped, watched, _ = st.columns([2, 2, 6])
    for column, title, items, total in (
            (skipped, "Not analysed", holds["items"] if holds else [], holds["total"] if holds else 0),
            (watched, "On watch", tick["watch"] if tick else [], tick["n_watch"] if tick else 0)):
        with column.popover(f"{title} ({total})", width="stretch", disabled=not total):
            st.dataframe(pd.DataFrame(items), hide_index=True)
            if total > len(items):
                st.caption(f"First {len(items)} of {total}.")
    for h in (holds["items"] if holds else []):
        if h["priority"] == "P1" and h["reason"] in URGENT:
            st.error(f"POSSIBLE COMPROMISE NOT ANALYSED: {h['net']} since {when(h.get('since', ''))} ({h['reason']}). "
                     "Check this login by hand.")
    outage = next((e for e in reversed(events) if e["kind"] in ("tick", "error") and
                   (e["kind"] == "tick" or e["id"] == (run or {}).get("run_id"))), None)
    if outage and outage["kind"] == "error":
        st.error(outage["message"])
    if spent >= budget:
        st.warning("Token budget used up: alerts are listed under Not analysed. Raise SOC_TOKEN_BUDGET to continue.")
    if run and state == "Failed":
        st.error("The harness stopped with an error.")
        st.code(harness.log_tail())


def expected(inc):
    """Median forecast of failed attempts over the next 6 h, or None without a forecast."""
    return sum(row[2] for row in inc["forecast"]) if inc["forecast"] else None


def chart(inc):
    """Past 72 h, then the forecast with its band. Log-like scale: campaigns span four orders of magnitude.
    Draw it with `theme=None`: it carries the shared chart look."""
    scale = alt.Scale(type="symlog")
    axis = alt.Axis(values=[0, 10, 100, 1000, 10000, 100000], format=",d")
    y = lambda col: alt.Y(f"{col}:Q", scale=scale, axis=axis, title="failed / h (log)")
    h = pd.DataFrame(inc["history"], columns=["date", "value"])
    layers = [alt.Chart(h).mark_line(color=look.CHART["seen"]).encode(x=alt.X("date:T", title=None), y=y("value"))]
    if inc["forecast"]:
        f = pd.DataFrame(inc["forecast"], columns=["date", "q10", "median", "q90"])
        layers += [alt.Chart(f).mark_area(opacity=0.75, color=look.CHART["band"]).encode(x="date:T", y=y("q10"), y2="q90:Q"),
                   alt.Chart(f).mark_line(color=look.CHART["median"], strokeDash=[7, 4]).encode(x="date:T", y=y("median"))]
    if inc.get("threshold"):
        pace = pd.DataFrame({"value": [inc["threshold"] / 6]})
        layers.append(alt.Chart(pace).mark_rule(color=look.CHART["threshold"], strokeDash=[6, 4]).encode(y=y("value")))
    return look.chart_theme(alt.layer(*layers), 160)


def decide(inc, approved, comment):
    """Record the analyst's decision: Langfuse score, our ClickHouse table (real data only), local queue."""
    logged = agent.record_decision(inc["trace_id"], approved, comment)
    error = None
    if inc["source"] == "clickhouse":
        try:
            queue.store_decision(inc, approved, comment)
        except Exception as e:
            error = str(e)[:200]
    queue.decide(inc["id"], approved, logged, comment, error)
    message = f"{'Approved' if approved else 'Rejected'}: {LABEL[inc['action']]} on {inc['net']}. Nothing was executed."
    if not logged:
        message += " Not recorded in Langfuse."
    if error:
        message += f" Not stored in ClickHouse: {error}"
    st.session_state["last_decision"] = message


def run_cost(usage):
    """What this incident cost, in one line."""
    cost = usage.get("cost_usd")
    cached = f", {usage['cached_calls']} from cache" if usage.get("cached_calls") else ""
    return (f"This analysis: {usage['llm_calls']} Mistral calls{cached} · "
            f"{usage['input_tokens'] + usage['output_tokens']:,} tokens · "
            + ("price not set (MISTRAL_PRICE_INPUT / MISTRAL_PRICE_OUTPUT)" if cost is None else f"${cost:.4f}"))


def detail(inc):
    level = f"{inc.get('priority', 'P2')} · {str(inc.get('level', '')).upper()}"
    st.html(look.top(inc["net"], look.pill(level, "act" if inc.get("priority") == "P1" else "warn")
                     + look.pill(when(inc["t"]), "quiet"), kind="big"))
    if inc.get("alert"):
        st.error(inc["alert"])
    critic = f"critic lowered it from {LABEL[inc['proposed']]}" if inc["downgraded"] else "critic agrees"
    st.html(look.lead(f"Proposed: {LABEL[inc['action']]}", f"{critic} · confidence {inc['confidence']}",
                      inc.get("headline", "")))
    median, threshold, facts = expected(inc), inc.get("threshold"), inc["facts"]
    st.html(look.figures([
        ("Expected, next 6 h", "no forecast" if median is None else f"{median:,.0f}", "amber",
         "Median forecast of failed attempts (Timestral)"),
        ("vs threshold", f"{median / threshold:,.0f}×" if median is not None and threshold else "-", "",
         f"Alert threshold: {threshold:,.0f} in 6 h" if threshold else None),
        ("Attacks, last 24 h", f"{facts['attacks']:,}", "dim",
         f"{facts['distinct_ips']} IPs, {facts['distinct_users_tried']} users tried"),
        ("Accepted logins", facts["accepted_logins"], "hot" if facts["accepted_logins"] else "dim")], flash=inc["id"]))
    st.altair_chart(chart(inc), width="stretch", theme=None)
    st.markdown("\n".join(f"- {r}" for r in inc.get("reasons", [])))
    st.markdown(f"**Risk** ({inc['price']} cost): {inc.get('risk', inc['side_effect'])}")
    if inc.get("checks"):
        st.code("\n".join(inc["checks"]), language="bash")
    st.code(inc["rule"], language="bash")
    st.caption(f"Effect of this rule: {inc['side_effect']}")
    note, yes, no = st.columns([4, 1, 1], vertical_alignment="bottom")
    comment = note.text_input("Comment", key=f"c-{inc['id']}", placeholder="Why (optional)", label_visibility="collapsed")
    for column, label, approved in ((yes, "Approve", True), (no, "Reject", False)):
        if column.button(label, key=f"{approved}-{inc['id']}", width="stretch",
                         type="primary" if approved else "secondary"):
            decide(inc, approved, comment)
            st.rerun()
    st.caption(run_cost(inc["usage"]))
    with st.expander("Reasoning and trace"):
        st.caption("Chart: white seen · light blue forecast median and q10-q90 band · amber hourly pace of the alert "
                   "threshold")
        st.markdown(f"**Critic:** {inc['critic_note']}")
        for line in inc.get("guardrails", []):
            st.markdown(f"**{line}**")
        st.json(facts, expanded=False)
        url = trace_url(inc["trace_id"])
        if url:
            st.markdown(f"[Open the full Langfuse trace]({url})")


def live_strip():
    """While the service runs: which agent is working on what right now, or why none is."""
    _, state, events = current_run()
    if state not in ("Running", "Starting"):
        return
    started = last(events, "incident_started")
    seen = [e for e in events if started and e.get("id") == started["id"]]
    end = next((e for e in seen if e["kind"] in ("incident", "error")), None)
    if started and not end:
        steps = {e["agent"]: e for e in seen if e["kind"] == "step"}
        # the orchestrator calls the data and forecast agents itself, so it is the one at work until it answers
        working = next((a for a in ("orchestrator", "critic", "drafter") if a not in steps), "drafter")
        since = max(e["at"] for e in [started] + [s for a, s in steps.items() if a in ("orchestrator", "critic")])
        pills = " → ".join(
            look.pill(f"{a}: done") if a in steps else look.pill(f"{a}: working", "warn live") if a == working
            else look.pill(a, "quiet") for a in AGENTS)
        said = "  ·  ".join(f"{a}: {result_of(steps[a])}" for a in AGENTS if a in steps) or "Calling the model…"
        st.html(look.block(
            f'{look.label("Agents at work", "brain")}<p><b>Agents on {escape(started["net"])}</b> · log '
            f'{escape(when(started["t"]))} · {time.time() - since:.0f} s</p><div class="steps">{pills}</div>'
            f'<p class="muted">{escape(said)}</p>', "panel"))
        return
    holds = last(events, "holds")
    reasons = set(holds.get("now", [])) if holds else set()
    why = next((r for r in ("token budget reached", "agents paused after repeated failures",
                            "waiting for human decisions") if r in reasons), "no new alert to analyse")
    if end and end["kind"] == "error":
        st.error(f"{started['net']}: {end['message']}")
    st.caption(f"Triage running, no agent at work: {why}"
               + (f" ({len(queue.pending())} waiting)" if why == "waiting for human decisions" else ""))


def triage():
    """The agents at work, then the queue on the left and the selected incident on the right."""
    live_strip()
    if "last_decision" in st.session_state:
        st.success(st.session_state["last_decision"])
    items, done = queue.incidents(), queue.decisions()
    waiting = sorted((i for i in items if i["id"] not in done),
                     key=lambda i: (i.get("priority", "P2"), -(expected(i) or 0), i["t"]))
    left, right = st.columns([2, 5], gap="medium")
    with left, st.container(key="queue"):
        if not waiting:
            st.info("Nothing is waiting for you.")
        ids = [i["id"] for i in waiting]
        if st.session_state.get("selected") not in ids:
            st.session_state["selected"] = ids[0] if ids else None
        for inc in waiting:
            median = expected(inc)
            volume = "login to check" if median is None else f"{median:,.0f} expected"
            priority = ":red-badge[P1]" if inc.get("priority") == "P1" else inc.get("priority", "P2")
            label = (f"{priority} · **{inc['net']}**  \n"
                     f"{LABEL[inc['action']]} · {volume} · {when(inc['t'])}")
            chosen = inc["id"] == st.session_state["selected"]
            if st.button(label, key=f"sel-{inc['id']}", type="primary" if chosen else "secondary", width="stretch"):
                st.session_state["selected"] = inc["id"]
                st.rerun(scope="fragment")
        decided = [i for i in items if i["id"] in done]
        if decided:
            with st.expander(f"Decided ({len(decided)})"):
                st.dataframe(pd.DataFrame([{"network": i["net"], "action": LABEL[i["action"]],
                                            "decision": "approved" if done[i["id"]]["approved"] else "rejected",
                                            "comment": done[i["id"]]["comment"]} for i in reversed(decided)]),
                             hide_index=True)
    with right:
        selected = next((i for i in waiting if i["id"] == st.session_state["selected"]), None)
        if selected:
            with st.container(key="panel-detail"):
                detail(selected)


def result_of(step):
    """One agent step as one short line."""
    o = step["output"]
    if step["agent"] == "data":
        return f"{o['attacks']:,} attacks in 24 h, {o['accepted_logins']} accepted logins"
    if step["agent"] == "forecast":
        return f"next 6 h: median {o['next_6h_median']:,.0f}, q90 {o['next_6h_q90']:,.0f}" if "next_6h_median" in o else "no forecast"
    if step["agent"] == "orchestrator":
        return f"proposes {LABEL[o['action']]}"
    if step["agent"] == "critic":
        return f"{'lowers to' if o['downgraded'] else 'keeps'} {LABEL[o['action']]}"
    return o.get("headline", "ticket written")


def activity():
    """The agent loop for whoever wants to watch it: one row per step, newest first."""
    _, _, events = current_run()
    end = last(events, "pass_finished")
    if end:
        st.html(look.heading("Did the escalations follow?", f"Pass {end['number']} results"))
        with st.container(key="panel-results"):
            st.html(look.figures([
                ("act alerts replayed", end["caught"] + end["false_alarms"]),
                ("Escalation followed", end["caught"], "amber", "At least the threshold of failed attempts in the next 6 h"),
                ("False alarms", end["false_alarms"]),
                ("Agents: action matched outcome", f"{end['matched']} / {end['scored']}" if end.get("scored") else "-", "",
                 "Our eval (Langfuse score escalation_correct), over the incidents the agents analysed in this run: rate "
                 "limit or block when the escalation followed, monitor when it did not")]))
    started = {e["id"]: e for e in events if e["kind"] == "incident_started"}
    run = harness.current() or {}
    for e in events:
        if e["kind"] == "error" and e["id"] == run.get("run_id"):
            st.error(e["message"])
    rows = []
    for e in reversed(events):
        if e["kind"] in ("step", "error") and e["id"] in started:
            s = started[e["id"]]
            rows.append({"log time": when(s["t"]), "network": s["net"], "step": e.get("agent", "error"),
                         "seconds": e.get("seconds"), "result": result_of(e) if e["kind"] == "step" else e["message"]})
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    else:
        st.caption("No agent step in this run yet.")
