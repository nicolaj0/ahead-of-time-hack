"""streamlit run app.py

Tab 1, SOC console: run the harness, watch the agent loop, approve or reject incidents.
Tab 2, Forecast lab: ClickHouse data -> Timestral forecast -> backtest."""
import os

import altair as alt
import pandas as pd
import streamlit as st
from dotenv import load_dotenv

load_dotenv()
from langfuse import get_client  # noqa: E402

from hack import agent, data, forecast  # noqa: E402
from soc.agents import harness, queue  # noqa: E402

st.set_page_config(page_title="Ahead of Time", layout="wide")
st.title("Ahead of Time")


@st.cache_data(ttl=300)
def series_list():
    return data.list_series()


@st.cache_data(ttl=300)
def load(name):
    return data.get_series(name)


@st.cache_data
def run_backtest(name, horizon, model):
    return forecast.backtest(load(name), horizon, name=model)


@st.cache_data
def run_forecast(name, horizon, model):
    return forecast.forecast(load(name), horizon, name=model)


def band_chart(history, fc, actual=None):
    """History as a solid line, median dashed, q10-q90 band; the hidden actuals in red if given."""
    h = history.rename("value").rename_axis("date").reset_index()
    f = fc.rename_axis("date").reset_index()
    y = lambda col: alt.Y(f"{col}:Q", title=None, scale=alt.Scale(zero=False))
    layers = [
        alt.Chart(h).mark_line(color="#4c78a8").encode(x=alt.X("date:T", title=None), y=y("value")),
        alt.Chart(f).mark_area(opacity=0.25, color="#f58518").encode(x="date:T", y=y("q10"), y2="q90:Q"),
        alt.Chart(f).mark_line(color="#f58518", strokeDash=[4, 3]).encode(x="date:T", y=y("median")),
    ]
    if actual is not None:
        a = actual.rename("actual").rename_axis("date").reset_index()
        layers.append(alt.Chart(a).mark_line(color="#e45756", point=True).encode(x="date:T", y=y("actual")))
    return alt.layer(*layers).properties(height=320)


@st.cache_data(show_spinner=False)
def trace_url(trace_id):
    if not trace_id or not agent.langfuse_ok():
        return None
    try:
        return get_client().get_trace_url(trace_id=trace_id)
    except Exception:
        return None


def harness_sidebar():
    with st.sidebar:
        st.header("Harness")
        source = st.radio("Data source", ["ClickHouse", "fixture (synthetic)"])
        start_at = st.text_input("Replay from (log time, optional)", placeholder="2018-01-03 03:00").strip()
        hours = st.slider("Hours of log per pass", 1, 168, 24)
        pace = st.slider("Pause between hours (seconds)", 0, 10, 2)
        cap = st.slider("Max incidents waiting for a human", 1, 20, 2)
        st.caption("Agents: " + ("MOCK (no Mistral access)" if agent.mocked() else os.getenv("MISTRAL_MODEL", "mistral-large-latest")))
        st.caption(f"Token budget: {int(os.getenv('SOC_TOKEN_BUDGET') or 30000):,} per 24 h")
        st.caption("The service loops until stopped. Incidents and decisions are kept.")
        running = harness.running()
        if st.button("▶ Start service", type="primary", disabled=running):
            harness.start(source.startswith("fixture"), hours, pace, cap, start_at or None)
            st.rerun()
        if st.button("■ Stop", disabled=not running):
            harness.stop()
            st.rerun()


def show_status(events, running):
    run = harness.current()
    if not run:
        st.info("No run yet. Set the harness on the left and press Start.")
        return
    mine = bool(events) and events[0].get("run_id") == run["run_id"]
    ticks = [e for e in events if e["kind"] == "tick"] if mine else []
    done = [e for e in events if e["kind"] == "incident"] if mine else []
    finished = mine and any(e["kind"] == "run_finished" for e in events)
    state = ("Finished" if finished else "Starting (loading data)" if running and not mine else
             "Running" if running else "Stopped" if run.get("stopped") else "Failed")
    last = ticks[-1] if ticks else None
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Service", state.split(" ")[0], help=f"{state} · {run['run_id']}")
    c2.metric("Log time", last["t"][5:16].replace("T", " ") if last else "-",
              help=f"Pass {last['number']}, hour {last['k']}/{last['total']}" if last else None)
    c3.metric("Waiting for you", len(queue.pending()), help=f"{len(done)} incidents opened recently")
    c4.metric("Tokens (24 h)", f"{queue.spent_today():,}", help=f"Budget: {last['budget']:,}" if last else None)
    holds = next((e for e in reversed(events) if e["kind"] == "holds"), None) if mine else None
    if holds:
        urgent = [h for h in holds["items"] if h["priority"] == "P1"
                  and h["reason"] in ("token budget reached", "agents paused after repeated failures", "agents failed")]
        for h in urgent:
            st.error(f"POSSIBLE COMPROMISE NOT ANALYSED: {h['net']} ({h['reason']}). Check this login by hand.")
        if holds["total"]:
            with st.expander(f"Not analysed this hour ({holds['total']})", expanded=bool(urgent)):
                st.dataframe(pd.DataFrame(holds["items"]), hide_index=True)
                if holds["total"] > len(holds["items"]):
                    st.caption(f"First {len(holds['items'])} shown, highest priority first.")
    if last and last["n_watch"]:
        with st.expander(f"On watch this hour, no action proposed ({last['n_watch']})"):
            st.dataframe(pd.DataFrame(last["watch"]), hide_index=True)
    if state == "Failed":
        st.error("The harness stopped with an error:")
        st.code(harness.log_tail())


def step_line(e):
    o = e["output"]
    if e["agent"] == "data":
        text = f"{o['attacks']} attacks in 24 h, {o['distinct_users_tried']} users tried, {o['accepted_logins']} accepted logins"
    elif e["agent"] == "forecast":
        text = (f"next 6 h: median {o['next_6h_median']:.0f}, q90 {o['next_6h_q90']:.0f} (threshold "
                f"{o['threshold_6h']:.0f}); last 6 h: {o['attacks_last_6h']}" if o.get("available", True) else o["note"])
    elif e["agent"] == "orchestrator":
        text = f"proposes {o['action']} ({o.get('confidence', '?')}): {o.get('justification', '')}"
    elif e["agent"] == "critic":
        text = f"{'downgrades to' if o['downgraded'] else 'keeps'} {o['action']}: {o['note']}"
    else:
        text = o["title"]
    return f"{e['agent']:<12} {e['seconds']:>5}s  {text}"


def show_loop(events, running):
    st.subheader("Agent loop")
    ticks = [e for e in events if e["kind"] == "tick"]
    if not ticks:
        st.caption("Nothing yet.")
        return
    started = {}
    for e in events:
        if e["kind"] == "incident_started":
            started.setdefault(e["t"], []).append(e)
    by_id = {}
    for e in events:
        if e["kind"] in ("step", "incident", "error"):
            by_id.setdefault(e["id"], []).append(e)
    for tick in reversed(ticks[-8:]):
        st.markdown(f"**{tick['t'][5:16].replace('T', ' ')}** · {tick['n_flagged']} for the agents "
                    f"{', '.join(tick['flagged'])} · {tick['n_watch']} on watch")
        for inc in started.get(tick["t"], []):
            seen = by_id.get(inc["id"], [])
            end = next((e for e in seen if e["kind"] in ("incident", "error")), None)
            if end is None:
                label = f"⏳ {inc['net']}: agents working" if running else f"⛔ {inc['net']}: interrupted"
            elif end["kind"] == "error":
                label = f"⚠️ {inc['net']}: {end['message']}"
            else:
                label = f"🙋 {inc['net']}: {end['action']}, sent to a human"
            with st.expander(label, expanded=end is None):
                for e in seen:
                    if e["kind"] == "step":
                        st.text(step_line(e))
                if end is None and running:
                    st.caption("Next agent is working...")


def show_results(events):
    end = next((e for e in reversed(events) if e["kind"] == "pass_finished"), None)
    if not end:
        return
    st.subheader(f"Pass {end['number']} results: did the escalations follow?")
    c1, c2, c3 = st.columns(3)
    c1.metric("`act` alerts replayed", end["caught"] + end["false_alarms"])
    c2.metric("Escalation followed", end["caught"], help="At least the threshold of failed attempts in the next 6 h")
    c3.metric("False alarms", end["false_alarms"])
    if events[0].get("source") == "fixture":
        st.caption("SYNTHETIC data: these figures say nothing about real performance.")
    else:
        st.caption("Comparison with the persistence baseline: table `ssh_backtests`, see soc/README.md.")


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


def show_queue():
    st.subheader("Incident queue (agents propose, a human decides)")
    items, done = queue.incidents(), queue.decisions()
    if not items:
        st.info("No incident yet.")
    else:
        st.caption(f"{len(items)} incidents, {sum(i['id'] not in done for i in items)} waiting for a decision.")
    for inc in sorted(items, key=lambda i: (i["id"] in done, i.get("priority", "P2"), i["t"])):
        with st.container(border=True):
            st.subheader(f"{inc.get('priority', 'P2')} · {inc['action']} · {inc['net']} · {inc['t'][5:16].replace('T', ' ')}")
            if inc["source"] == "fixture":
                st.warning("SYNTHETIC data (fixture).")
            if inc["mocked"]:
                st.warning("MOCK answer: Mistral is not used, fixed rules stand in for the agents.")
            if inc["facts"]["accepted_logins"]:
                st.error(f"{inc['facts']['accepted_logins']} accepted logins from this network: check them first.")
            st.write(f"**{inc['title']}**")
            st.text(inc["summary"])
            h = pd.Series({pd.Timestamp(d): v for d, v in inc["history"]})
            if inc["forecast"]:
                f = pd.DataFrame([r[1:] for r in inc["forecast"]], columns=["q10", "median", "q90"],
                                 index=pd.to_datetime([r[0] for r in inc["forecast"]]))
                st.altair_chart(band_chart(h, f), width="stretch")
            else:
                st.caption("Failed attempts per hour (no forecast for this network)")
                st.line_chart(h, height=200)
            st.write(f"**Price:** {inc['price']} ({inc['side_effect']}) · **Confidence:** {inc['confidence']}")
            st.text(f"Why: {inc['justification']}\nCritic (proposed {inc['proposed']}): {inc['critic_note']}")
            st.code(inc["rule"], language="bash")
            url = trace_url(inc["trace_id"])
            if url:
                st.markdown(f"[Open the Langfuse trace]({url})")
            d = done.get(inc["id"])
            if d is None:
                comment = st.text_input("Comment (optional)", key=f"c-{inc['id']}")
                b1, b2 = st.columns(2)
                for col, label, ok in ((b1, "✅ Approve", True), (b2, "❌ Reject", False)):
                    if col.button(label, key=f"{ok}-{inc['id']}"):
                        decide(inc, ok, comment)
                        st.rerun()
            else:
                msg = "Approved by a human." if d["approved"] else "Rejected: nothing is executed."
                (st.success if d["approved"] else st.info)(
                    msg + (" Decision recorded in Langfuse." if d["logged"] else " (Langfuse unreachable: not traced.)"))
                if d.get("store_error"):
                    st.warning(f"Not stored in ClickHouse (soc_decisions): {d['store_error']}")
    st.caption("Nothing is executed, even after approval: the rule is shown for the operator.")


harness_sidebar()
was_running = harness.running()


@st.fragment(run_every=2 if was_running else None)
def live():
    running = harness.running()
    if running != was_running:
        st.rerun()  # full rerun: updates the buttons and stops the refresh
    events = queue.events()
    show_status(events, running)
    left, right = st.columns([2, 3])
    with left:
        show_loop(events, running)
    with right:
        show_queue()
    show_results(events)


def forecast_lab():
    with st.container(border=True):
        lst = series_list()
        if lst.empty:
            st.error("No series in ClickHouse: run `python scripts/load_sample.py`.")
            return
        name = st.selectbox("Series", lst["series"].tolist())
        horizon = st.slider("Horizon (days)", 7, 60, 14)
        model = st.radio("Timestral model", ["mistralai/Timestral-28M", "mistralai/Timestral-209M"])

    s = load(name)
    history = s.iloc[-120:]

    st.header("1. Data (ClickHouse)")
    st.caption(f"{s.notna().sum()} points (last 120 shown), from {s.index[0]:%Y-%m-%d} to {s.index[-1]:%Y-%m-%d}")
    st.line_chart(history)

    st.header("2. Backtest on data the model has never seen")
    bt = run_backtest(name, horizon, model)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Mean error (MAE)", f"{bt['mae']:,.0f}".replace(",", " "))
    c2.metric("vs naive model", f"{bt['gain']:+.0%}", help=f"Naive MAE (last week repeated): {bt['mae_naive']:,.0f}")
    c3.metric("Relative error (MAPE)", f"{bt['mape']:.1%}")
    c4.metric("Actuals inside the q10-q90 band", f"{bt['coverage_80']:.0%}", help="Expected: about 80%")
    st.caption("Blue: history · red: actuals hidden from the model · orange: forecast median and q10-q90 band")
    st.altair_chart(band_chart(s.iloc[-(60 + horizon):-horizon], bt["forecast"], bt["actual"]), width="stretch")

    st.header("3. Forecast (Timestral)")
    fc = run_forecast(name, horizon, model)
    st.altair_chart(band_chart(history.iloc[-60:], fc), width="stretch")
    with st.expander("Forecast values"):
        st.dataframe(fc.round(1))


console_tab, lab_tab = st.tabs(["SOC console", "Forecast lab"], key="tab", on_change="rerun")
with console_tab:
    live()
with lab_tab:
    if lab_tab.open:  # computed only when looked at: the backtest never slows the console down
        forecast_lab()
