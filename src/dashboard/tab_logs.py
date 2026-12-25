"""Tab 8 — Logs & Traces (debug): worker status, error distribution, LLM call log."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.dashboard.dao import (
    get_error_class_distribution,
    get_recent_llm_calls,
    get_worker_heartbeat,
)

_TRACE_TRUNCATE = 120


def render_logs(db_path: str) -> None:
    # Section A — Worker status
    st.subheader("Worker status")
    hb = get_worker_heartbeat(db_path)
    if hb is None:
        st.info("No worker heartbeat recorded.")
    else:
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Worker ID", hb["worker_id"] or "—")
        c2.metric("State", hb["state"] or "—")
        c3.metric("Last beat", hb["last_beat_at"] or "—")
        c4.metric("Current job", hb["current_job_id"] or "—")

    st.divider()

    # Section B — Error class distribution
    st.subheader("Error class distribution")
    err_rows = get_error_class_distribution(db_path)
    if not err_rows:
        st.caption("No errors recorded.")
    else:
        edf = pd.DataFrame([dict(r) for r in err_rows]).set_index("error_class")
        st.bar_chart(edf["count"])
        st.dataframe(edf.reset_index(), use_container_width=True)

    st.divider()

    # Section C — LLM call log
    st.subheader("LLM call log")
    n = st.select_slider("Rows", options=[20, 50, 100], value=50)
    call_rows = get_recent_llm_calls(db_path, limit=n)
    if not call_rows:
        st.caption("No LLM calls recorded.")
    else:
        df = pd.DataFrame([dict(r) for r in call_rows])
        if "reasoning_trace" in df.columns:
            df["reasoning_trace"] = df["reasoning_trace"].fillna("").str[:_TRACE_TRUNCATE]
        st.dataframe(df, use_container_width=True)
