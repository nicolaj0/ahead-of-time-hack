"""The on-call screen: one network to decide on, the agents' recommendation, the other responses, then why.
The figures are in soc/risk.py and the look in soc/oncall_view.py; this file runs the agents, draws and records."""
import os
import threading
import time

import pandas as pd
import streamlit as st

from hack import agent
from soc import console, observability, risk
from soc import oncall_view as view
from soc.agents import pipeline, queue, sources

REFRESH = 15  # seconds between two reads of the live forecast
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
def _agents():
    """Shared by every open session: one analysis at a time, and the failures, which are not retried by themselves."""
    return {"lock": threading.Lock(), "failed": {}}


@st.cache_data(ttl=REFRESH, show_spinner=False)
def snapshot():
    """One read of the board, shared by every open session; errors are not cached."""
    return risk.board(source(), _evidence())


@st.cache_data(ttl=REFRESH, show_spinner=False)
def stored(run_id):
    return {} if console.FIXTURE else queue.stored_decisions(run_id)


def decisions(run_id):
    """{card id: decision}: soc_decisions when it can be read, then this console's own record on top."""
    try:
        out = dict(stored(run_id))
    except Exception as e:
        st.caption(f"Decisions in ClickHouse could not be read ({str(e)[:120]}): showing this console's record only.")
        out = {}
    return {**out, **queue.decisions()}


def mock_asked():
    """Mock agents only when asked for by name: a missing key is a failure here, not a silent stand-in."""
    return os.getenv("MISTRAL_MOCK") == "1"


def stored_incident(card_id):
    """The agents' analysis kept for this card, unless it was made in the other mode (mock or Mistral)."""
    incident = queue.oncall(card_id).get("incident")
    return incident if incident and incident["mocked"] == mock_asked() else None


def analysis(c, candidate):
    """(incident, None) or (None, why the agents could not run). Asked once per card, then read from disk."""
    state, key = _agents(), c["id"]
    if (incident := stored_incident(key)) or key in state["failed"]:
        return incident, state["failed"].get(key)
    with st.spinner("The agents are reading the activity and the forecast…"), state["lock"]:
        incident = stored_incident(key)
        if not incident and key not in state["failed"]:
            before = observability.TOKENS
            try:
                if agent.mocked() and not mock_asked():
                    raise RuntimeError("MISTRAL_API_KEY is not set")
                incident = risk.analyse(source(), candidate, pd.Timestamp(c["t"]))
                queue.oncall_put(key, incident=incident)  # before any Streamlit call: a rerun must not lose it
            except Exception as e:
                state["failed"][key] = f"{type(e).__name__}: {str(e)[:200]}"
            finally:
                if used := observability.TOKENS - before:
                    queue.add_spend(used)  # failed analyses spend tokens too
    return incident, state["failed"].get(key)


def decide(c, choice, comment, incident):
    """Record the choice: Langfuse score on the agents' trace, soc_decisions (real data only), local queue.
    Nothing is executed, and an escalation sends nothing to anyone."""
    row, approved, error = risk.ticket(c, choice, incident), choice != risk.ESCALATE, None
    logged = bool(incident) and agent.record_decision(
        incident["trace_id"], choice == incident["action"], f"chose {choice}" + (f": {comment}" if comment else ""),
        name="human_agreed_with_proposal")  # not an approval: choosing another response also records a value
    if not console.FIXTURE:
        try:
            queue.store_decision(row, approved, comment)
            stored.clear()
        except Exception as e:
            error = str(e)[:200]
    queue.decide(c["id"], approved, logged, comment, error, choice)
    done = (f"Rejected and escalated: recorded for {c['net']}. Nothing was sent to anyone."
            if choice == risk.ESCALATE else f"{NAMES[choice]} recorded for {c['net']}. Nothing was executed.")
    st.session_state["oncall_notice"] = done + (" NOT stored in ClickHouse." if error else "")


def verdict(d):
    if d.get("action") == risk.ESCALATE:
        return "escalated to the SOC lead"
    if not d["approved"]:
        return "false alarm"
    return console.LABEL.get(d.get("action"), "approved").lower()


def choose(label, c, choice, incident, key, **kw):
    if st.button(label, key=key, width="stretch", **kw):
        decide(c, choice, st.session_state.get(f"note-{c['id']}", ""), incident)
        st.rerun(scope="fragment")


def title(count):
    """The count of open risks in the browser tab, and the clock of the banner. Only numbers go in the script."""
    text = f"({int(count)}) {TITLE}" if count else TITLE
    st.html(view.script(text), unsafe_allow_javascript=True)


def announce(waiting):
    """Toast the risks that arrived since the last refresh of this session, and keep them marked as new."""
    ids = {c["id"] for c in waiting}
    seen = st.session_state.get("oncall_seen")
    fresh = (st.session_state.get("oncall_fresh", set()) | (ids - seen if seen is not None else set())) & ids
    for c in waiting:
        if seen is not None and c["id"] not in seen:
            st.toast(f"New risk: {c['net']}" + (" (possible compromise)" if c["compromise"] else ""), duration="long")
    st.session_state["oncall_seen"], st.session_state["oncall_fresh"] = ids, fresh
    return fresh


def first_seen(card_id):
    """When this card was first shown, on this machine's clock: the log's own time says nothing about the wait."""
    return queue.oncall(card_id).get("since") or queue.oncall_put(card_id, since=time.time())["since"]


def decision(c, candidate):
    """The light half of the panel: the recommendation on the left, the other responses on the right."""
    left, right = st.columns([2.9, 1.2], gap="medium")
    with left:
        with st.container(key="rec"):
            incident, failure = analysis(c, candidate)
            if incident:
                st.html(view.recommendation(c, incident, f"{VERB[incident['action']]} {c['net']}"))
                choose(APPROVE[incident["action"]], c, incident["action"], incident, f"approve-{c['id']}",
                       type="primary")
            else:
                st.html(view.no_recommendation(failure))
                if st.button("Retry the agents", key=f"retry-{c['id']}"):
                    _agents()["failed"].pop(c["id"], None)
                    st.rerun(scope="fragment")
        st.html(view.nothing_runs())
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
                st.html(view.row(c, stored_incident(c["id"]), c["id"] in fresh))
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


def screen():
    st.html(view.STYLE)
    if "oncall_notice" in st.session_state:
        st.toast(st.session_state.pop("oncall_notice"))
    try:
        snap = snapshot()
    except (Exception, SystemExit) as e:
        title(0)
        st.html(view.unreadable(f"{type(e).__name__}: {str(e)[:200]}"))
        return
    done = decisions(snap["run_id"])
    waiting = [c for c in snap["cards"] if c["id"] not in done]
    decided = [c for c in snap["cards"] if c["id"] in done]
    badge = [f"Forecast of {snap['at']:%Y-%m-%d %H:%M}"]
    if mock_asked():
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
        def decide_here():
            with body.container(key="hero-body"):
                decision(focus, snap["candidates"][focus["id"]])

        pending = not stored_incident(focus["id"]) and focus["id"] not in _agents()["failed"]
        if not pending:
            decide_here()
        run = panels(focus, snap["scoreboard"])
        if pending:
            decide_here()  # after the panels, so the evidence shows while the agents work
        if incident := stored_incident(focus["id"]):
            run.html(view.this_run(incident, console.trace_url(incident["trace_id"])))
    elif decided:
        st.html(view.calm("Nothing waiting for you", f"{risk.count(len(decided), 'network')} at risk "
                          f"{'has' if len(decided) == 1 else 'have'} a decision."))
    else:
        st.html(view.calm("No network needs a decision" if snap["watch"] else "No network at risk in the next 6 hours",
                          "This page updates by itself."))
    if snap["watch"]:
        n = len(snap["watch"])
        with st.expander(f"{risk.count(n, 'network')} to watch: only the worst case is over the threshold. "
                         "No action needed now."):
            st.dataframe(pd.DataFrame(snap["watch"]), hide_index=True)
    if decided:
        with st.expander(f"Decided ({len(decided)})"):
            for c in decided:
                st.html(view.decided(c, verdict(done[c["id"]]), done[c["id"]]))
    st.html(view.limits())
