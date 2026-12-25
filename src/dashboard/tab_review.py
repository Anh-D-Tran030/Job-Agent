"""Tab 3: Review queues — jobs awaiting human review before submit."""
from __future__ import annotations

import os
import streamlit as st
from src.dashboard.dao import (
    get_review_jobs,
    approve_job,
    reject_job,
    pause_job,
    flag_needs_retailor,
)

__all__ = ["render_review"]

_GROUP_ORDER = ["awaiting_review", "submit_unknown", "custom_q_unknown", "needs_retailor"]
_GROUP_LABELS = {
    "awaiting_review": "Awaiting Review",
    "submit_unknown": "Submit Unknown",
    "custom_q_unknown": "Custom Q Unknown",
    "needs_retailor": "Needs Re-tailor",
}


def render_review(db_path: str) -> None:
    """Render Tab 3: Review queues."""
    jobs = get_review_jobs(db_path)

    if not jobs:
        st.success("All review queues are empty.")
        return

    # Group rows by operator_status; jobs with needs_retailor=1 but other status go to needs_retailor group
    groups: dict[str, list] = {key: [] for key in _GROUP_ORDER}
    for row in jobs:
        op_status = row["operator_status"]
        needs_retailor_flag = row["needs_retailor"]

        if op_status in groups:
            groups[op_status].append(row)
        elif needs_retailor_flag == 1:
            groups["needs_retailor"].append(row)

    for group_key in _GROUP_ORDER:
        group_rows = groups[group_key]
        if not group_rows:
            continue

        st.subheader(_GROUP_LABELS[group_key])

        for row in group_rows:
            job_id = row["job_id"]
            company = row["company"] or "Unknown"
            title = row["title"] or "Untitled"
            op_status = row["operator_status"] or group_key

            with st.expander(f"{company} — {title} | {op_status}"):
                live_url = row["live_url"]
                if live_url:
                    st.markdown(f"[Live Listing]({live_url})")

                screenshot_path = row["screenshot_path"]
                if screenshot_path and isinstance(screenshot_path, str) and screenshot_path.strip():
                    if os.path.exists(screenshot_path):
                        st.image(screenshot_path)

                error_class = row["error_class"]
                error_log = row["error_log"]
                if error_class:
                    st.markdown(f"**Error class:** `{error_class}`")
                if error_log:
                    st.text_area("Error log", value=error_log, height=80, disabled=True,
                                 key=f"review_errlog_{job_id}")

                review_timeout_at = row["review_timeout_at"]
                if review_timeout_at:
                    st.caption(f"Review timeout: {review_timeout_at}")

                b_col1, b_col2, b_col3, b_col4 = st.columns(4)
                if b_col1.button("Approve", key=f"review_approve_{job_id}"):
                    approve_job(db_path, job_id)
                    st.rerun()
                if b_col2.button("Reject", key=f"review_reject_{job_id}"):
                    reject_job(db_path, job_id)
                    st.rerun()
                if b_col3.button("Flag Manual", key=f"review_manual_{job_id}"):
                    pause_job(db_path, job_id)
                    st.rerun()
                if b_col4.button("Flag Re-tailor", key=f"review_retailor_{job_id}"):
                    flag_needs_retailor(db_path, job_id)
                    st.rerun()
