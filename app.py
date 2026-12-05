"""streamlit run app.py

The page is the on-call screen (soc/oncall.py): the network that needs a decision, if any. The sidebar, always open,
switches to the agent replay (soc/console.py), and holds the controls of the open view."""
import streamlit as st
from dotenv import load_dotenv

load_dotenv()
from soc import console, demo_panel, look, oncall, rail  # noqa: E402
from soc.agents import harness  # noqa: E402

st.set_page_config(page_title=oncall.TITLE, layout="wide", initial_sidebar_state="expanded")
st.html(look.STYLE)  # the same look on every view (soc/look.py)


VIEWS = ("On call", "Agent replay")
st.sidebar.html(look.brand(oncall.TITLE, "SOC on-call console"))
view = st.sidebar.radio("View", VIEWS, key="view", label_visibility="collapsed")
rail.render()  # what is going on, whichever view is open
if view == "On call":
    demo_panel.render(console.FIXTURE, replay=False)  # the screen runs its own agents: no harness pass
    st.fragment(oncall.screen, run_every=oncall.REFRESH)()
else:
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
console.rail_note()
