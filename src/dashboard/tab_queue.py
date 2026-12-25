"""Tab 2: Queue — pending/tailored jobs with approve/reject/pause actions."""
from __future__ import annotations

import os
import streamlit as st
from src.dashboard.dao import (
    get_queue_jobs,
    approve_job,
    reject_job,
    pause_job,
)

__all__ = ["render_queue"]

_PORTAL_OPTIONS = ["All", "greenhouse", "lever", "workday", "seek_direct", "manual"]
_DATAFRAME_COLUMNS = [
    "title", "company", "portal_type_confirmed", "score",
    "anzsco_code", "status", "operator_status", "tailored_at",
]


def render_queue(db_path: str) -> None:
    """Render Tab 2: Queue."""
    portal_choice = st.selectbox(
        "Filter by portal",
        options=_PORTAL_OPTIONS,
        index=0,
        key="queue_portal_filter",
    )
    portal_arg = None if portal_choice == "All" else portal_choice

    jobs = get_queue_jobs(db_path, portal=portal_arg)
    st.subheader(f"Queue ({len(jobs)} jobs)")

    if not jobs:
        st.info("Queue is empty.")
        return

    # Build list of dicts for dataframe display
    rows_for_df = []
    for row in jobs:
        row_dict = {col: row[col] for col in _DATAFRAME_COLUMNS if col in row.keys()}
        rows_for_df.append(row_dict)

    st.dataframe(rows_for_df, use_container_width=True)

    # Per-row expanders with download buttons and action buttons
    for row in jobs:
        job_id = row["job_id"]
        company = row["company"] or "Unknown"
        title = row["title"] or "Untitled"
        apply_url = row["apply_url"]
        resume_path = row["tailored_resume_path"]
        cover_path = row["cover_letter_path"]

        with st.expander(f"{company} — {title}"):
            if apply_url:
                st.markdown(f"[Apply URL]({apply_url})")

            if resume_path and isinstance(resume_path, str) and resume_path.strip() and os.path.exists(resume_path):
                with open(resume_path, "rb") as fh:
                    st.download_button(
                        label="Download Resume",
                        data=fh.read(),
                        file_name=os.path.basename(resume_path),
                        key=f"queue_resume_{job_id}",
                    )

            if cover_path and isinstance(cover_path, str) and cover_path.strip() and os.path.exists(cover_path):
                with open(cover_path, "rb") as fh:
                    st.download_button(
                        label="Download Cover Letter",
                        data=fh.read(),
                        file_name=os.path.basename(cover_path),
                        key=f"queue_cover_{job_id}",
                    )

            b_col1, b_col2, b_col3 = st.columns(3)
            if b_col1.button("Approve", key=f"queue_approve_{job_id}"):
                approve_job(db_path, job_id)
                st.rerun()
            if b_col2.button("Reject", key=f"queue_reject_{job_id}"):
                reject_job(db_path, job_id)
                st.rerun()
            if b_col3.button("Pause", key=f"queue_pause_{job_id}"):
                pause_job(db_path, job_id)
                st.rerun()
