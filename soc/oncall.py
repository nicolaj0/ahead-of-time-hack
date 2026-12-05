"""The on-call screen: one network to decide on, the agents' recommendation, the other responses, then why.
The figures are in soc/risk.py and the look in soc/oncall_view.py; this file draws and records. The agents run in the
live loop (soc/agents/watch.py): while it is stopped, nothing is read from ClickHouse and no agent is asked."""
import time

import pandas as pd
import streamlit as st

from hack import agent
from soc import console, look, risk
from soc import oncall_view as view
from soc.agents import harness, pipeline, queue, sources

REFRESH = harness.LOOP_INTERVAL  # seconds a read of the live forecast is shared for
TICK = 5  # seconds between two redraws of the screen: a recommendation shows soon after the loop has it
TITLE = "Ahead of Time"
RESPONSES = ("block", "rate_limit", "monitor")
NAMES = {"block": "Block", "rate_limit": "Rate limit", "monitor": "Monitor only", risk.ESCALATE: "Escalation"}
APPROVE = {"block": "Approve the block", "rate_limit": "Approve the rate limit", "monitor": "Approve monitoring"}
APPROVE_OTHER = {"block": "Approve block", "rate_limit": "Approve rate limit", "monitor": "Approve monitoring"}
VERB = {"block": "Block", "rate_limit": "Rate limit", "monitor": "Monitor"}


def source():
    return sources.Fixture() if console.FIXTURE else sources.ClickHouse()


@st.cache_resource
def _evidence():
    return {}


@st.cache_resource
def _last():
    """The last board read while the live loop ran, and its decisions: what a paused screen shows."""
    return {"snap": None, "done": {}}


@st.cache_data(ttl=REFRESH, show_spinner=False)
def snapshot():
    """One read of the board, shared by every open session; errors are not cached."""
    return risk.board(source(), _evidence())


@st.cache_data(ttl=REFRESH, show_spinner=False)
def stored(run_id):
    return {} if console.FIXTURE else queue.stored_decisions(run_id)


def decisions(run_id, live):
    """{card id: decision}: soc_decisions when it can be read, then this console's own record on top.
    While paused, soc_decisions is not read: what was last read from it is used."""
    if live:
        try:
            _last()["done"] = dict(stored(run_id))
        except Exception as e:
            st.caption(f"Decisions in ClickHouse could not be read ({str(e)[:120]}): showing this console's record only.")
            _last()["done"] = {}
    return {**_last()["done"], **queue.decisions()}


def board(live):
    """The board: read now (shared and cached) while the live loop runs, else the last one read, or None."""
    if live:
        _last()["snap"] = snapshot()
    return _last()["snap"]


def decide(c, choice, comment, incident, score=None):
    """Record the choice: Langfuse scores on the agents' trace, soc_decisions (real data only), local queue.
    `score` is the analyst's 0-10 rating of the recommendation, None when not rated.
    Nothing is executed, and an escalation sends nothing to anyone."""
    row, approved, error = risk.ticket(c, choice, incident), choice != risk.ESCALATE, None
    logged = bool(incident) and agent.record_decision(
        incident["trace_id"], choice == incident["action"], f"chose {choice}" + (f": {comment}" if comment else ""),
        name="human_agreed_with_proposal")  # not an approval: choosing another response also records a value
    score = score if incident else None  # nothing to rate without a recommendation
    if score is not None:
        logged = agent.record_score(incident["trace_id"], "recommendation_score", score, comment) and logged
    if not console.FIXTURE:
        try:
            queue.store_decision(row, approved, comment, score)
            stored.clear()
        except Exception as e:
            error = str(e)[:200]
    queue.decide(c["id"], approved, logged, comment, error, choice, score)
    done = (f"Rejected and escalated: recorded for {c['net']}."
            if choice == risk.ESCALATE else f"{NAMES[choice]} recorded for {c['net']}.")
    st.session_state["oncall_notice"] = done + (" NOT stored in ClickHouse." if error else "")


def verdict(d):
    if d.get("action") == risk.ESCALATE:
        return "escalated to the SOC lead"
    if not d["approved"]:
        return "false alarm"
    return console.LABEL.get(d.get("action"), "approved").lower()


def choose(label, c, choice, incident, key, **kw):
    if st.button(label, key=key, width="stretch", **kw):
        score = st.session_state.get(f"score-{c['id']}")
        decide(c, choice, st.session_state.get(f"note-{c['id']}", ""), incident,
               score if isinstance(score, int) else None)  # "–": left unrated
        st.rerun(scope="fragment")


def title(count):
    """The count of open risks in the browser tab, and the clock of the banner. Only numbers go in the script."""
    text = f"({int(count)}) {TITLE}" if count else TITLE
    st.html(view.script(text), unsafe_allow_javascript=True)


def announce(waiting):
    """Toast the risks that arrived, and the recommendations that became ready, since the last refresh of this session.
    New risks stay marked as new."""
    ids = {c["id"] for c in waiting}
    seen = st.session_state.get("oncall_seen")
    fresh = (st.session_state.get("oncall_fresh", set()) | (ids - seen if seen is not None else set())) & ids
    for c in waiting:
        if seen is not None and c["id"] not in seen:
            st.toast(f"New risk: {c['net']}" + (" (possible compromise)" if c["compromise"] else ""), duration="long")
    ready = {c["id"] for c in waiting if risk.stored_incident(c["id"])}
    known = st.session_state.get("oncall_ready")
    for c in waiting:
        if known is not None and c["id"] in ready - known:
            st.toast(f"Recommendation ready: {c['net']}", duration="long")
    st.session_state["oncall_ready"] = ready | (known or set())
    st.session_state["oncall_seen"], st.session_state["oncall_fresh"] = ids, fresh
    return fresh


def first_seen(card_id):
    """When this card was first shown, on this machine's clock: the log's own time says nothing about the wait."""
    return queue.oncall(card_id).get("since") or queue.oncall_put(card_id, since=time.time())["since"]


def no_answer(c, failure, live):
    """In place of the recommendation: why there is none (yet)."""
    if failure:
        st.html(view.no_recommendation(failure))
        if st.button("Retry the agents", key=f"retry-{c['id']}", disabled=not live,
                     help=None if live else "Start the live loop first"):
            queue.oncall_put(c["id"], failed=None)
            st.rerun(scope="fragment")
        return
    status = harness.loop_status()
    analysing = status.get("analysing") or {}
    if analysing.get("id") == c["id"] and "steps" in analysing:  # a loop started by older code reports no steps
        st.fragment(at_work, run_every=1)(c["id"])
        return
    if not live:
        text = "The live loop is paused, so the agents are not asked. Start it to analyse this network."
    elif held := status.get("held", {}).get(c["id"]):
        text = f"The live loop is holding this network back: {held}."
    elif status.get("error"):
        text = f"The live loop cannot read the data: {status['error']}"
    else:
        text = "Queued: the live loop analyses one network at a time, the most severe first."
    st.html(view.waiting(text))


def at_work(card_id):
    """The agents' trace on this network, redrawn every second without redrawing the screen around it."""
    analysing = harness.loop_status().get("analysing") or {}
    if analysing.get("id") != card_id:
        st.rerun()  # the agents are done, or the loop stopped: show what came of it at once
    st.html(view.agent_trace(analysing, time.time()))


def feed():
    """What the live loop is doing, or did before it was stopped."""
    st.html(look.section("Agent activity", "brain"))
    if trace := harness.loop_trace():
        st.html(view.activity(trace, harness.loop_running()))


def loop_now():
    """The live loop in the sidebar, whether or not there is anything to analyse."""
    live, status = harness.loop_running(), harness.loop_status()
    state = view.live_state(status, live)
    here = view.current_station(state, list((status.get("analysing") or {}).get("running", {})))
    came, at, move = st.session_state.get("oncall_ring", (None, None, 0))
    if here != at:
        came, at, move = at, here, move + 1
        st.session_state["oncall_ring"] = (came, at, move)
    st.html(view.loop_ring(status, live, state, came, move))


def decision(c, live):
    """The light half of the panel: the recommendation on the left, the other responses on the right."""
    left, right = st.columns([2.9, 1.2], gap="medium")
    with left:
        with st.container(key="rec"):
            incident = risk.stored_incident(c["id"])
            if incident:
                st.html(view.recommendation(c, incident, f"{VERB[incident['action']]} {c['net']}"))
                st.select_slider("Rate this recommendation (optional)", ["–", *range(11)], value="–",
                                 key=f"score-{c['id']}")
                choose(APPROVE[incident["action"]], c, incident["action"], incident, f"approve-{c['id']}",
                       type="primary")
            else:
                no_answer(c, risk.failure(c["id"]), live)
    with right:
        st.html(view.eyebrow("Or choose another response" if incident else "Choose a response"))
        others = [r for r in RESPONSES if not incident or r != incident["action"]]
        for i, choice in enumerate(others):
            off = c["no_block"] if choice == "block" else None
            with st.container(key=f"card-alt-{i}"):
                st.html(view.alternative(c, choice, NAMES[choice], pipeline.ACTIONS[choice]["side_effect"], off))
                choose(APPROVE_OTHER[choice], c, choice, incident, f"pick-{choice}-{c['id']}", disabled=bool(off))
        with st.container(key="escalate"):
            choose("Reject and escalate to the SOC lead", c, risk.ESCALATE, incident, f"escalate-{c['id']}",
                   type="tertiary")


def others_waiting(waiting, focus, fresh, more):
    """The other networks that need a decision, one line each; Review puts one in the panel."""
    for i, c in enumerate(x for x in waiting if x["id"] != focus["id"]):
        with st.container(key=f"row-new-{i}" if c["id"] in fresh else f"row-{i}"):  # new: swept once (look.py)
            text, button = st.columns([6, 1], vertical_alignment="center")
            with text:
                st.html(view.row(c, risk.stored_incident(c["id"]), c["id"] in fresh))
            if button.button("Review", key=f"focus-{c['id']}", width="stretch"):
                st.session_state["oncall_focus"] = c["id"]
                st.rerun(scope="fragment")
    if more:
        st.html(view.note(f"{risk.count(more, 'more network')} at risk not shown: decide the ones above to see them."))


def evidence(c):
    with st.expander("Evidence, firewall rules and comment for the record"):
        st.text_input("Comment for the record", key=f"note-{c['id']}", placeholder="Why (optional)")
        if c["checks"]:
            st.markdown("**Check the login by hand first.** No firewall rule undoes a login.")
            st.code("\n".join(c["checks"]), language="bash")
        st.markdown("**Firewall rules**")
        st.code("\n".join(f"# {NAMES[r]}\n{pipeline.ACTIONS[r]['rule'].format(net=c['net'])}" for r in RESPONSES),
                language="bash")
        st.markdown("**Events, last 24 h**")
        st.dataframe(pd.DataFrame(sorted(c["facts"]["event_mix"].items(), key=lambda kv: -kv[1]),
                                  columns=["kind", "count"]), hide_index=True)


def panels(c, scoreboard):
    """Why now, what stands out, how far the alert can be trusted, and the run behind the recommendation."""
    left, right = st.columns([853, 380], gap="small")
    with left:
        with st.container(key="panel-forecast"):
            st.html(view.figures(c))
            st.altair_chart(view.chart(c), width="stretch", theme=None)
            st.html(view.chart_axis(c))
        evidence(c)
    with right:
        st.html(view.stands_out(c))
        st.html(view.trust(c, scoreboard))
        run = st.empty()  # filled once the agents have answered
    return run


def sidebar():
    """Two buttons: start the live loop, or stop it."""
    with st.sidebar:
        running, run = harness.loop_running(), harness.loop_current()
        st.html(look.section("Live loop", "radar"))
        st.html(view.STYLE)  # the sidebar is drawn before the screen
        st.fragment(loop_now, run_every=1 if running else None)()
        st.fragment(feed, run_every=2 if running else None)()
        with st.container(key="oncall-run"):  # one of the two is always off: the other carries the weight
            c1, c2 = st.columns([3, 2])
            if c1.button("Start", key="loop-start", type="primary", disabled=running, width="stretch"):
                harness.loop_start(console.FIXTURE)
                st.rerun()
            if c2.button("Stop", key="loop-stop", disabled=not running, width="stretch"):
                harness.loop_stop()
                st.rerun()
        if run and not running and not run.get("stopped"):
            st.error(f"The live loop ended by itself:\n\n{harness.log_tail(3, 'oncall.log')}")


def screen(was_live):
    live = harness.loop_running()
    if live != was_live:
        st.rerun()  # full rerun: updates the buttons and the rail
    st.html(view.STYLE)
    if "oncall_notice" in st.session_state:
        st.toast(st.session_state.pop("oncall_notice"))
    try:
        snap = board(live)
    except (Exception, SystemExit) as e:
        title(0)
        st.html(view.unreadable(f"{type(e).__name__}: {str(e)[:200]}"))
        return
    if snap is None:
        title(0)
        st.html(view.calm("The live loop is paused", "Nothing has been read yet, so this is not an all-clear. "
                          "Start the loop in the sidebar to read the forecast."))
        return
    done = decisions(snap["run_id"], live)
    waiting = [c for c in snap["cards"] if c["id"] not in done]
    decided = [c for c in snap["cards"] if c["id"] in done]
    badge = [f"Forecast of {snap['at']:%Y-%m-%d %H:%M}"]
    if not live:
        badge.insert(0, "LIVE LOOP PAUSED")
    if risk.mock_asked():
        badge.insert(0, "mock agents")
    if console.FIXTURE:
        badge.insert(0, "SYNTHETIC DATA")
    fresh = announce(waiting)
    title(len(waiting))
    st.html(view.header(len(waiting) + snap["more"] if waiting else 0, len(snap["watch"]), snap["quiet"],
                        " · ".join(badge)))
    if waiting:
        focus = next((c for c in waiting if c["id"] == st.session_state.get("oncall_focus")), waiting[0])
        with st.container(key="hero"):
            st.html(view.banner(focus, first_seen(focus["id"]), focus["id"] in fresh))
            body = st.empty()  # emptied at once: another network's recommendation must not sit under this banner
        for c in waiting:
            first_seen(c["id"])
        others_waiting(waiting, focus, fresh, snap["more"])
        with body.container(key="hero-body"):
            decision(focus, live)
        run = panels(focus, snap["scoreboard"])
        if incident := risk.stored_incident(focus["id"]):
            run.html(view.this_run(incident, console.trace_url(incident["trace_id"])))
    elif decided:
        st.html(view.calm("Nothing waiting for you", f"{risk.count(len(decided), 'network')} at risk "
                          f"{'has' if len(decided) == 1 else 'have'} a decision."))
    else:
        st.html(view.calm("No network needs a decision" if snap["watch"] else "No network at risk in the next 6 hours",
                          "This page updates by itself." if live else
                          "As of the last read: the live loop is paused, so this page does not update."))
    if snap["watch"]:
        n = len(snap["watch"])
        with st.expander(f"{risk.count(n, 'network')} to watch: only the worst case is over the threshold. "
                         "No action needed now."):
            st.dataframe(pd.DataFrame(snap["watch"]), hide_index=True)
    if decided:
        with st.expander(f"Decided ({len(decided)})"):
            for c in decided:
                st.html(view.decided(c, verdict(done[c["id"]]), done[c["id"]]))
