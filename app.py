"""
AI Meal Planner entry point. Run with: streamlit run app.py

Renders the settings sidebar (shared by every page, so the settings carry
over when switching pages) and the top navigation bar, then the chosen page:
  app_pages/planner.py     build, price and cook meal plans
  app_pages/validation.py  compare the planner with planning without it
"""
import streamlit as st

from src.app_common import init_state, render_sidebar

st.set_page_config(page_title="AI Meal Planner", page_icon="🥗", layout="wide")

init_state()  # load saved ratings/penalties and default settings once per session
# The sidebar is drawn here, not in the pages, so its values persist across pages.
st.session_state["settings"] = render_sidebar()

# Top navigation bar; page.run() executes the chosen page's script.
page = st.navigation(
    [
        st.Page("app_pages/planner.py", title="Meal planner", icon=":material/restaurant:",
                default=True),
        st.Page("app_pages/validation.py", title="Validation", icon=":material/fact_check:"),
    ],
    position="top",
)
page.run()
