"""Tab 4 — Outcomes: funnel, conversion breakdowns, response time, ghost rate, manual entry."""
from __future__ import annotations

import streamlit as st

from src.dashboard.dao import (
    get_conversion_by_anzsco,
    get_conversion_by_portal,
    get_conversion_by_score_band,
    get_conversion_by_source,
    get_funnel_counts,
    get_ghost_rate,
    get_submittable_jobs,
    get_time_to_first_response,
    log_outcome,
)


_CALLBACK_EVENTS = (
    "recruiter_screen_invite",
    "interview_scheduled",
    "interview_completed",
    "callback_other",
)

_EVENT_TYPES = [
    "ats_confirmation",
    "recruiter_screen_invite",
    "auto_rejection",
    "human_rejection",
    "interview_scheduled",
    "interview_completed",
    "offer",
    "declined_by_me",
    "ghosted_30d",
    "application_not_found",
    "callback_other",
]


def render_outcomes(db_path: str) -> None:
    # Section A — Funnel
    st.subheader("Application funnel")
    funnel = get_funnel_counts(db_path)
    stages = [
        ("Scouted", "scouted"),
        ("Scored ≥6", "scored"),
        ("Tailored", "tailored"),
        ("Submitted", "submitted"),
        ("ATS confirmed", "ats_confirmed"),
        ("Callback", "callback"),
        ("Interview", "interview"),
        ("Offer", "offer"),
    ]
    cols = st.columns(len(stages))
    for col, (label, key) in zip(cols, stages):
        col.metric(label, int(funnel[key]))

    st.divider()

    # Section B — Conversion breakdowns
    st.subheader("Conversion breakdowns")
    breakdowns = [
        ("By ANZSCO code", get_conversion_by_anzsco),
        ("By portal", get_conversion_by_portal),
        ("By score band", get_conversion_by_score_band),
        ("By source channel", get_conversion_by_source),
    ]
    for title, fn in breakdowns:
        with st.expander(title):
            rows = fn(db_path)
            if not rows:
                st.caption("No data yet.")
            else:
                import pandas as pd
                st.dataframe(
                    pd.DataFrame([dict(r) for r in rows]),
                    use_container_width=True,
                )

    st.divider()

    # Section C — Response time & ghost rate
    st.subheader("Response time & ghost rate")
    ttr = get_time_to_first_response(db_path)
    ghost = get_ghost_rate(db_path)
    ghost_pct = (
        round(100.0 * ghost["ghost_count"] / ghost["submitted_count"], 1)
        if ghost["submitted_count"] else 0.0
    )
    c1, c2, c3 = st.columns(3)
    c1.metric(
        "Median response (days)",
        f"{ttr['median_days']}" if ttr["median_days"] is not None else "—",
    )
    c2.metric(
        "p90 response (days)",
        f"{ttr['p90_days']}" if ttr["p90_days"] is not None else "—",
    )
    c3.metric(
        "Ghost rate",
        f"{ghost_pct}%",
        help=f"{ghost['ghost_count']} of {ghost['submitted_count']} submitted",
    )

    st.divider()

    # Section D — Manual outcome entry
    st.subheader("Log an outcome")
    jobs_for_entry = get_submittable_jobs(db_path)
    if not jobs_for_entry:
        st.info("No submitted jobs without outcomes.")
        return

    options = {
        f"{r['job_id']} — {r['company']} ({r['title']})": r["job_id"]
        for r in jobs_for_entry
    }
    with st.form("log_outcome_form"):
        selected_label = st.selectbox("Job", list(options.keys()))
        selected_event = st.selectbox("Event type", _EVENT_TYPES)
        notes_text = st.text_area("Notes (optional)", height=80)
        submitted = st.form_submit_button("Log outcome")
    if submitted:
        log_outcome(db_path, options[selected_label], selected_event, notes_text)
        st.success("Outcome logged.")
        st.rerun()
