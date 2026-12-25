"""Streamlit entry point for the Job Application Agent Dashboard."""
from __future__ import annotations

import os

import streamlit as st

from src.dashboard.tab_today import render_today
from src.dashboard.tab_queue import render_queue
from src.dashboard.tab_review import render_review
from src.dashboard.tab_portal_health import render_portal_health
from src.dashboard.tab_cost_quality import render_cost_quality
from src.dashboard.tab_outcomes import render_outcomes
from src.dashboard.tab_profile import render_profile
from src.dashboard.tab_logs import render_logs
from src.dashboard.tab_connections import render_connections
from src.db import DEFAULT_DB_PATH

st.set_page_config(
    page_title="Job Agent Dashboard",
    page_icon="briefcase",
    layout="wide",
)

DB_PATH = os.environ.get("JOB_AGENT_DB", DEFAULT_DB_PATH)
PROFILE_PATH = os.environ.get(
    "JOB_AGENT_PROFILE",
    os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "profile.yaml"),
)

st.title("Job Application Agent")

tab1, tab2, tab3, tab4, tab5, tab6, tab7, tab8, tab9 = st.tabs(
    ["Today", "Queue", "Review", "Outcomes",
     "Portal Health", "Cost & Quality", "Profile", "Logs & Traces", "Connections"]
)

with tab1:
    render_today(DB_PATH)

with tab2:
    render_queue(DB_PATH)

with tab3:
    render_review(DB_PATH)

with tab4:
    render_outcomes(DB_PATH)

with tab5:
    render_portal_health(DB_PATH)

with tab6:
    render_cost_quality(DB_PATH)

with tab7:
    render_profile(DB_PATH, PROFILE_PATH)

with tab8:
    render_logs(DB_PATH)

with tab9:
    render_connections(DB_PATH)
