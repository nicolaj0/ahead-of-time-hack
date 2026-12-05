"""streamlit run app.py

The page is the on-call screen (soc/oncall.py): the network that needs a decision, if any. The sidebar, closed by default,
switches to the agent replay (soc/console.py) and to the Forecast lab (data -> Timestral forecast -> backtest)."""
import altair as alt
import streamlit as st
from dotenv import load_dotenv

load_dotenv()
from hack import data, forecast  # noqa: E402
from soc import console, demo_panel, look, oncall  # noqa: E402
from soc.agents import harness  # noqa: E402

st.set_page_config(page_title=oncall.TITLE, layout="wide", initial_sidebar_state="collapsed")
st.html(look.STYLE)  # the same look on every view (soc/look.py)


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
    """History as a solid line, median dashed, q10-q90 band; the hidden actuals in amber if given."""
    h = history.rename("value").rename_axis("date").reset_index()
    f = fc.rename_axis("date").reset_index()
    x = alt.X("date:T", title=None)
    y = lambda col: alt.Y(f"{col}:Q", title=None, scale=alt.Scale(zero=False))
    layers = [
        alt.Chart(f).mark_area(opacity=0.75, color=look.CHART["band"]).encode(x=x, y=y("q10"), y2="q90:Q"),
        alt.Chart(h).mark_line(color=look.CHART["seen"], strokeWidth=2).encode(x=x, y=y("value")),
        alt.Chart(f).mark_line(color=look.CHART["median"], strokeDash=[7, 4], strokeWidth=2).encode(x=x, y=y("median")),
    ]
    if actual is not None:
        a = actual.rename("actual").rename_axis("date").reset_index()
        layers.append(alt.Chart(a).mark_line(color=look.CHART["actual"], point=alt.OverlayMarkDef(color=look.CHART["actual"]))
                      .encode(x=x, y=y("actual")))
    return look.chart_theme(alt.layer(*layers), 320)


def forecast_lab():
    st.html(look.top("Forecast lab", look.pill("sample series", "quiet")))
    with st.container(key="panel-lab"):
        lst = series_list()
        if lst.empty:
            st.error("No series in ClickHouse: run `python scripts/load_sample.py`.")
            return
        name = st.selectbox("Series", lst["series"].tolist())
        horizon = st.slider("Horizon (days)", 7, 60, 14)
        model = st.radio("Timestral model", ["mistralai/Timestral-28M", "mistralai/Timestral-209M"])

    s = load(name)
    history = s.iloc[-120:]

    st.html(look.heading("Data (ClickHouse)", "Step 1"))
    st.caption(f"{s.notna().sum()} points (last 120 shown), from {s.index[0]:%Y-%m-%d} to {s.index[-1]:%Y-%m-%d}")
    seen = history.rename("value").rename_axis("date").reset_index()
    with st.container(key="panel-lab-data"):
        st.altair_chart(look.chart_theme(alt.Chart(seen).mark_line(color=look.CHART["seen"], strokeWidth=2).encode(
            x=alt.X("date:T", title=None), y=alt.Y("value:Q", title=None, scale=alt.Scale(zero=False))), 260),
            width="stretch", theme=None)

    st.html(look.heading("Backtest on data the model has never seen", "Step 2"))
    bt = run_backtest(name, horizon, model)
    with st.container(key="panel-lab-backtest"):
        st.html(look.figures([
            ("Mean error (MAE)", f"{bt['mae']:,.0f}".replace(",", " ")),
            ("vs naive model", f"{bt['gain']:+.0%}", "amber", f"Naive MAE (last week repeated): {bt['mae_naive']:,.0f}"),
            ("Relative error (MAPE)", f"{bt['mape']:.1%}"),
            ("Actuals inside the q10-q90 band", f"{bt['coverage_80']:.0%}", "", "Expected: about 80%")]))
        st.altair_chart(band_chart(s.iloc[-(60 + horizon):-horizon], bt["forecast"], bt["actual"]), width="stretch",
                        theme=None)
        st.caption("White: history · amber: actuals hidden from the model · light blue: forecast median and q10-q90 band")

    st.html(look.heading("Forecast (Timestral)", "Step 3"))
    fc = run_forecast(name, horizon, model)
    with st.container(key="panel-lab-forecast"):
        st.altair_chart(band_chart(history.iloc[-60:], fc), width="stretch", theme=None)
    with st.expander("Forecast values"):
        st.dataframe(fc.round(1))


VIEWS = ("On call", "Agent replay", "Forecast lab")
view = st.sidebar.radio("View", VIEWS, key="view")
if view == "On call":
    demo_panel.render(console.FIXTURE, replay=False)  # the screen runs its own agents: no harness pass
    st.fragment(oncall.screen, run_every=oncall.REFRESH)()
elif view == "Agent replay":
    console.sidebar()
    demo_panel.render(console.FIXTURE)  # sidebar expander + banner while simulated data is loaded; off on fixture
    was_running = harness.running()
    every = 1 if was_running else None
    st.fragment(console.header, run_every=every or 3)(was_running)  # also notices a restart by soc.serve
    triage_tab, activity_tab = st.tabs(["Triage", "Activity"], key="tab", on_change="rerun")
    with triage_tab:
        st.fragment(console.triage, run_every=every)()
    with activity_tab:
        st.fragment(console.activity, run_every=every)()
else:
    forecast_lab()
