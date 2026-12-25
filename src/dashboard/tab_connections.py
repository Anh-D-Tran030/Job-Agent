"""Tab 9 — Connections: LinkedIn outreach persona drafts per job."""
from __future__ import annotations

import urllib.parse

import streamlit as st

from src.dashboard.dao import get_jobs_with_connections, get_connection_drafts

PERSONA_LABELS: dict[str, str] = {
    "hiring_manager": "Hiring Manager",
    "direct_tech_lead": "Direct Tech Lead",
    "team_member_same_role": "Team Member (same role)",
    "recent_grad_same_role": "Recent Grad (same role)",
    "inhouse_recruiter": "In-house Recruiter",
    "referral_path_alum": "Referral Path (Alumni)",
}

PERSONA_KEYWORDS: dict[str, str] = {
    "hiring_manager": "hiring manager",
    "direct_tech_lead": "tech lead",
    "team_member_same_role": "",  # filled dynamically from job title
    "recent_grad_same_role": "software engineer",
    "inhouse_recruiter": "recruiter",
    "referral_path_alum": "",  # filled dynamically from alumni_of
}


def render_connections(db_path: str) -> None:
    """Render the Connections tab in the dashboard."""
    st.subheader("LinkedIn Outreach Connections")

    # Section A: Job selector
    rows = get_jobs_with_connections(db_path)
    if not rows:
        st.info("No connection drafts generated yet.")
        return

    job_ids = [r["job_id"] for r in rows]
    rows_by_id = {r["job_id"]: r for r in rows}

    selected_job_id = st.selectbox(
        "Select job",
        options=job_ids,
        format_func=lambda jid: rows_by_id[jid]["company"] + " — " + (rows_by_id[jid]["title"] or ""),
    )

    job_row = rows_by_id[selected_job_id]
    company = job_row["company"] or ""
    title = job_row["title"] or ""
    score = job_row["score"]

    st.caption(f"Company: **{company}** | Title: {title} | Score: {score}")

    # Section B: Draft expanders
    drafts = get_connection_drafts(db_path, selected_job_id)
    if not drafts:
        st.info("No drafts for this job.")
        return

    for draft in drafts:
        persona = draft["persona"]
        label = PERSONA_LABELS.get(persona, persona)
        expander_label = f"#{draft['rank']} — {label} ({draft['word_count']} words)"

        with st.expander(expander_label):
            st.caption(draft["ranking_reason"] or "")
            st.code(draft["message_text"])

            # LinkedIn search URL (static, no API)
            keyword = PERSONA_KEYWORDS.get(persona, "")
            if persona == "team_member_same_role":
                keyword = title
            elif persona == "referral_path_alum":
                keyword = company  # fallback; alumni_of not stored in draft row

            search_url = (
                "https://www.linkedin.com/search/results/people/?keywords="
                + urllib.parse.quote(company + " " + keyword)
            )
            st.markdown(f"[Search LinkedIn]({search_url})")

            if draft["verified"]:
                st.success("Verified — all checks passed")
            else:
                st.warning(f"Violations: {draft['violation_notes']}")
