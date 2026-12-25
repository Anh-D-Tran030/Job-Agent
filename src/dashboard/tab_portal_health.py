"""Tab 5 — Portal Health."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.dashboard.dao import get_portal_health_summary, get_portal_recent_events


def render_portal_health(db_path: str) -> None:
    """Render the Portal Health tab."""
    rows = get_portal_health_summary(db_path)
    if not rows:
        st.info("No portal health data yet.")
        return

    df = pd.DataFrame(
        [dict(r) for r in rows],
        columns=[
            "portal_id", "current_status", "last_smoke_test_at",
            "last_smoke_test_result", "weighted_failure_rate",
            "consecutive_failures", "auto_submit_enabled",
            "last_status_transition_at", "drift_notes",
        ],
    )
    df = df.rename(columns={
        "portal_id": "Portal",
        "current_status": "Status",
        "last_smoke_test_at": "Last Checked",
        "last_smoke_test_result": "Smoke Test",
        "weighted_failure_rate": "Failure Rate",
        "consecutive_failures": "Consec. Failures",
        "auto_submit_enabled": "Auto-Submit",
        "last_status_transition_at": "Status Since",
        "drift_notes": "Notes",
    })

    def _highlight(row: pd.Series) -> list[str]:
        color = "#fff3cd" if row["Status"] != "healthy" else ""
        return [f"background-color: {color}"] * len(row)

    st.dataframe(df.style.apply(_highlight, axis=1), use_container_width=True)

    st.divider()
    portal_ids = [r["portal_id"] for r in rows]
    selected = st.selectbox("Drill into portal events", portal_ids)
    if selected:
        events = get_portal_recent_events(db_path, selected)
        if not events:
            st.caption("No events.")
        else:
            edf = pd.DataFrame([dict(e) for e in events])
            st.dataframe(edf, use_container_width=True)
