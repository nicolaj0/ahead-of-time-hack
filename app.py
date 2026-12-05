"""streamlit run app.py

Tabs Triage and Activity: the SOC console (soc/console.py). Tab Forecast lab: data -> Timestral forecast -> backtest."""
import altair as alt
import streamlit as st
from dotenv import load_dotenv

load_dotenv()
from hack import data, forecast  # noqa: E402
from soc import console  # noqa: E402
from soc.agents import harness  # noqa: E402

st.set_page_config(page_title="Ahead of Time", layout="wide")
st.html("<style>.block-container {padding-top: 4.2rem}</style>")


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


console.sidebar()
from soc import demo_panel  # noqa: E402  live demo: inject / reset a simulated attack (soc/demo_panel.py)
demo_panel.render(console.FIXTURE)  # sidebar expander + banner while simulated data is loaded; off on fixture
was_running = harness.running()
every = 1 if was_running else None
st.fragment(console.header, run_every=every or 3)(was_running)  # also notices a restart by soc.serve
triage_tab, activity_tab, lab_tab = st.tabs(["Triage", "Activity", "Forecast lab"], key="tab", on_change="rerun")
with triage_tab:
    st.fragment(console.triage, run_every=every)()
with activity_tab:
    st.fragment(console.activity, run_every=every)()
with lab_tab:
    if lab_tab.open:  # computed only when looked at: the backtest never slows the console down
        forecast_lab()
