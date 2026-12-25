"""Tab 7 — Profile: read-only render of profile.yaml + change audit log."""
from __future__ import annotations

import streamlit as st
import yaml

from src.dashboard.dao import get_profile_changes


def render_profile(db_path: str, profile_path: str) -> None:
    # Section A — Profile file
    st.subheader("profile.yaml")
    try:
        with open(profile_path, encoding="utf-8") as fh:
            raw = fh.read()
    except FileNotFoundError:
        st.warning(f"profile.yaml not found at `{profile_path}`.")
        raw = None
    except OSError as exc:
        st.error(f"Could not read profile.yaml: {exc}")
        raw = None

    if raw is not None:
        try:
            yaml.safe_load(raw)
            st.success("profile.yaml — valid YAML")
        except yaml.YAMLError as exc:
            st.error(f"profile.yaml parse error: {exc}")
        st.code(raw, language="yaml")

    st.divider()

    # Section B — Change audit log
    st.subheader("Change audit log")
    rows = get_profile_changes(db_path)
    if not rows:
        st.caption("No profile changes recorded.")
    else:
        import pandas as pd
        st.dataframe(
            pd.DataFrame([dict(r) for r in rows]),
            use_container_width=True,
        )
