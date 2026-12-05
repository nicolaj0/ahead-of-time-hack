"""Demo: streamlit run app.py — ClickHouse data -> Timestral forecast -> backtest -> agent -> human validation."""
import altair as alt
import pandas as pd
import streamlit as st
from dotenv import load_dotenv

load_dotenv()
from hack import agent, data, forecast  # noqa: E402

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


with st.sidebar:
    lst = series_list()
    if lst.empty:
        st.error("No series in ClickHouse: run `python scripts/load_sample.py`.")
        st.stop()
    name = st.selectbox("Series", lst["series"].tolist())
    horizon = st.slider("Horizon (days)", 7, 60, 14)
    model = st.radio("Timestral model", ["mistralai/Timestral-28M", "mistralai/Timestral-209M"])
    context = st.text_area("Business context (read by the agent)",
                           "Municipal call center: how many agents should we schedule over the forecast period?")
    st.caption("Agent mode: " + ("MOCK (no Mistral access)" if agent.mocked() else "Mistral"))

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

st.header("4. Agent recommendation (traced in Langfuse)")
if st.button("Ask for a recommendation", type="primary"):
    st.session_state["proposal"] = agent.propose(context, s, fc, bt)
    st.session_state.pop("decision", None)

p = st.session_state.get("proposal")
if p:
    if p["mocked"]:
        st.warning("MOCK answer: Mistral is not reachable, a fixed rule stands in for the agent.")
    st.subheader(p["action"])
    st.write(f"**Why:** {p['justification']}")
    st.write(f"**Risk:** {p['risk']} · **Confidence:** {p['confidence']}")
    if "decision" not in st.session_state:
        comment = st.text_input("Comment (optional)")
        b1, b2 = st.columns(2)
        if b1.button("✅ Approve the action"):
            st.session_state["decision"] = (True, agent.record_decision(p["trace_id"], True, comment))
            st.rerun()
        if b2.button("❌ Reject"):
            st.session_state["decision"] = (False, agent.record_decision(p["trace_id"], False, comment))
            st.rerun()
    else:
        approved, logged = st.session_state["decision"]
        msg = "Action approved by a human." if approved else "Action rejected: nothing is executed."
        (st.success if approved else st.info)(msg + (" Decision recorded in Langfuse." if logged
                                                      else " (Langfuse unreachable: decision not traced.)"))
st.caption("Nothing touches the real world without the \"Approve\" click.")
