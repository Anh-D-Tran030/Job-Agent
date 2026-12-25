"""Tab 1: Today — jobs added today with worker status banner and quick-action buttons."""
from __future__ import annotations

import streamlit as st
from src.dashboard.dao import (
    get_today_jobs,
    get_worker_heartbeat,
    approve_job,
    reject_job,
    pause_job,
)

__all__ = ["render_today"]

_ACTIONABLE_STATUSES = {"awaiting_review", "queued", None}


def render_today(db_path: str) -> None:
    """Render Tab 1: Today."""
    # Worker heartbeat banner
    heartbeat = get_worker_heartbeat(db_path)
    if heartbeat is None:
        st.metric(label="Worker State", value="No worker running", delta=None)
        st.error("No worker heartbeat found.")
    else:
        import datetime
        state = heartbeat["state"] or "unknown"
        last_beat = heartbeat["last_beat_at"]
        try:
            beat_dt = datetime.datetime.fromisoformat(str(last_beat))
            age_seconds = (datetime.datetime.now() - beat_dt).total_seconds()
            if age_seconds <= 120:
                color_label = "Running"
            elif age_seconds <= 600:
                color_label = "Stale (>2 min)"
            else:
                color_label = "Unresponsive"
        except (TypeError, ValueError):
            color_label = "Unknown"
            age_seconds = None

        col1, col2 = st.columns(2)
        col1.metric(label="Worker State", value=state)
        col2.metric(label="Heartbeat Status", value=color_label)
        st.caption(f"Last beat at: {last_beat}")

    # Jobs added today
    jobs = get_today_jobs(db_path)
    st.subheader(f"Jobs added today ({len(jobs)})")

    if not jobs:
        st.info("No jobs added today.")
        return

    for row in jobs:
        job_id = row["job_id"]
        company = row["company"] or "Unknown"
        title = row["title"] or "Untitled"
        portal = row["portal_type_confirmed"] or "unknown"
        op_status = row["operator_status"]
        score = row["score"]
        apply_url = row["apply_url"] if "apply_url" in row.keys() else None
        screenshot_path = row["screenshot_path"]
        live_url = row["live_url"]

        with st.expander(f"{company} — {title} ({portal})"):
            col_score, col_status = st.columns(2)
            col_score.metric(label="Score", value=score if score is not None else "N/A")
            col_status.markdown(f"**Status:** `{op_status or 'none'}`")

            if apply_url:
                st.markdown(f"[Apply URL]({apply_url})")
            if live_url:
                st.markdown(f"[Live Listing]({live_url})")

            if screenshot_path and isinstance(screenshot_path, str) and screenshot_path.strip():
                import os
                if os.path.exists(screenshot_path):
                    st.image(screenshot_path)

            if op_status in _ACTIONABLE_STATUSES:
                b_col1, b_col2, b_col3 = st.columns(3)
                if b_col1.button("Approve", key=f"today_approve_{job_id}"):
                    approve_job(db_path, job_id)
                    st.rerun()
                if b_col2.button("Reject", key=f"today_reject_{job_id}"):
                    reject_job(db_path, job_id)
                    st.rerun()
                if b_col3.button("Flag", key=f"today_flag_{job_id}"):
                    pause_job(db_path, job_id)
                    st.rerun()
