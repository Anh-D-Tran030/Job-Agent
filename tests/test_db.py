"""pytest suite for DB schema init and WAL mode."""

from __future__ import annotations

import os

import pytest

from src.db import get_db, init_db


@pytest.fixture()
def tmp_db(tmp_path):
    return str(tmp_path / "test_jobs.db")


def test_init_db_creates_all_tables(tmp_db):
    init_db(tmp_db)
    conn = get_db(tmp_db)
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    ).fetchall()
    conn.close()
    table_names = {r[0] for r in rows}
    expected = {
        "sessions", "workday_tenants", "workday_custom_qa", "portal_health",
        "portal_health_events", "jobs", "outcomes", "llm_calls",
        "llm_quality_samples", "worker_heartbeat", "profile_changes",
        "connection_drafts",  # Gate 6: connection_drafts added to SCHEMA_DDL
    }
    assert table_names == expected, f"Unexpected tables: {table_names}"


def test_init_db_is_idempotent(tmp_db):
    init_db(tmp_db)
    init_db(tmp_db)  # second call must not raise
    conn = get_db(tmp_db)
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    conn.close()
    assert len(rows) == 12  # Gate 6: connection_drafts added


def test_wal_mode(tmp_db):
    init_db(tmp_db)
    conn = get_db(tmp_db)
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    conn.close()
    assert mode == "wal", f"Expected WAL, got {mode}"
