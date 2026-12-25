"""Tab 6 — Cost & Quality."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.dashboard.dao import (
    get_llm_call_stats,
    get_llm_spend_by_call_site,
    get_llm_spend_by_day,
    get_llm_spend_by_model,
    get_pending_quality_samples,
    update_quality_rating,
)


def render_cost_quality(db_path: str) -> None:
    """Render the Cost & Quality tab."""
    stats = get_llm_call_stats(db_path)

    if stats is None or stats["total_calls"] == 0:
        st.info("No LLM call data yet.")
        return

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total calls", int(stats["total_calls"]))
    c2.metric("Total cost (USD)", f"${stats['total_cost_usd']:.4f}")
    c3.metric("Avg latency (ms)", f"{stats['avg_latency_ms']:.0f}")
    c4.metric("Success rate", f"{stats['success_rate_pct']:.1f}%")

    st.divider()

    st.subheader("Spend over time")
    days = st.slider("Days", 7, 90, 30)
    daily = get_llm_spend_by_day(db_path, days=days)
    if daily:
        ddf = pd.DataFrame([dict(r) for r in daily]).set_index("day")
        st.line_chart(ddf["total_cost_usd"])
        st.dataframe(ddf.reset_index(), use_container_width=True)
    else:
        st.caption("No spend data for selected range.")

    st.divider()

    col_model, col_site = st.columns(2)
    with col_model:
        st.subheader("By model")
        model_rows = get_llm_spend_by_model(db_path)
        if model_rows:
            st.dataframe(
                pd.DataFrame([dict(r) for r in model_rows]),
                use_container_width=True,
            )
        else:
            st.caption("No data.")
    with col_site:
        st.subheader("By call site")
        site_rows = get_llm_spend_by_call_site(db_path)
        if site_rows:
            st.dataframe(
                pd.DataFrame([dict(r) for r in site_rows]),
                use_container_width=True,
            )
        else:
            st.caption("No data.")

    st.divider()
    st.subheader("Quality samples")

    pending = get_pending_quality_samples(db_path)
    if not pending:
        st.caption("No samples awaiting rating.")
    else:
        st.caption(f"{len(pending)} sample(s) awaiting rating.")
        for row in pending:
            with st.expander(
                f"{row['call_site']} — {row['model']} ({str(row['created_at'])[:10]})"
            ):
                st.caption(f"call_id: {row['call_id']}")
                rating = st.radio(
                    "Rating (1=poor … 5=excellent)",
                    options=[1, 2, 3, 4, 5],
                    horizontal=True,
                    key=f"rating_{row['sample_id']}",
                )
                notes_val = st.text_input(
                    "Notes (optional)", key=f"notes_{row['sample_id']}"
                )
                if st.button("Submit rating", key=f"submit_{row['sample_id']}"):
                    update_quality_rating(db_path, row["sample_id"], rating, notes_val)
                    st.rerun()
