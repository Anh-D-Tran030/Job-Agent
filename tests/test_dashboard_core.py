"""DAO test suite for Gate 5a — Dashboard core.

Tests cover src/dashboard/dao.py only (no Streamlit rendering).
All tests use tmp_path SQLite databases.
"""
from __future__ import annotations

import sqlite3
import uuid

import pytest

from src.db import init_db
from src.operator.schema import apply_operator_schema
from src.dashboard.dao import (
    get_today_jobs,
    get_queue_jobs,
    get_review_jobs,
    get_job,
    get_worker_heartbeat,
    approve_job,
    reject_job,
    pause_job,
    flag_needs_retailor,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _insert_job(db_path: str, **kwargs) -> str:
    """Insert a minimal job row. Accepts keyword overrides for any column.

    Returns the job_id used.
    """
    conn = sqlite3.connect(db_path)
    job_id = kwargs.pop("job_id", str(uuid.uuid4()))
    defaults: dict = {
        "title": "Software Engineer",
        "company": "Test Corp",
        "portal_type_confirmed": "greenhouse",
        "score": 7,
        "status": "tailored",
        "operator_status": "queued",
        "created_at": "now",
    }
    defaults.update(kwargs)

    # Replace "now" sentinel with localtime SQL expression inline
    created_at_val = defaults.pop("created_at")
    cols = ["job_id"] + list(defaults.keys()) + ["created_at"]

    if created_at_val == "now":
        created_at_sql = "strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime')"
    else:
        created_at_sql = "?"

    placeholders = ["?"] * (len(cols) - 1) + [created_at_sql]
    values = [job_id] + list(defaults.values())
    if created_at_val != "now":
        values.append(created_at_val)

    sql = (
        f"INSERT INTO jobs ({', '.join(cols)}) "
        f"VALUES ({', '.join(placeholders)})"
    )
    conn.execute(sql, values)
    conn.commit()
    conn.close()
    return job_id


def _insert_heartbeat(db_path: str, state: str = "running") -> None:
    """Insert a worker_heartbeat row."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        INSERT INTO worker_heartbeat (worker_id, pid, state, last_beat_at)
        VALUES (?, ?, ?, strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'))
        """,
        (str(uuid.uuid4()), 12345, state),
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def temp_db(tmp_path):
    db_path = str(tmp_path / "jobs.db")
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    apply_operator_schema(conn)
    conn.close()
    yield db_path


# ---------------------------------------------------------------------------
# get_today_jobs — 3 tests
# ---------------------------------------------------------------------------

def test_get_today_jobs_returns_today_rows(temp_db):
    _insert_job(temp_db)  # created_at = now (localtime)
    rows = get_today_jobs(temp_db)
    assert len(rows) == 1


def test_get_today_jobs_excludes_old_rows(temp_db):
    _insert_job(temp_db, created_at="2020-01-01 00:00:00")
    rows = get_today_jobs(temp_db)
    assert rows == []


def test_get_today_jobs_returns_row_with_expected_columns(temp_db):
    _insert_job(temp_db)
    row = get_today_jobs(temp_db)[0]
    assert "job_id" in row.keys()
    assert "title" in row.keys()
    assert "company" in row.keys()
    assert "operator_status" in row.keys()


# ---------------------------------------------------------------------------
# get_queue_jobs — 3 tests
# ---------------------------------------------------------------------------

def test_get_queue_jobs_returns_queued_rows(temp_db):
    _insert_job(temp_db, operator_status="queued")
    rows = get_queue_jobs(temp_db)
    assert len(rows) >= 1


def test_get_queue_jobs_portal_filter(temp_db):
    _insert_job(temp_db, portal_type_confirmed="greenhouse", operator_status="queued")
    _insert_job(temp_db, portal_type_confirmed="lever", operator_status="queued")
    rows = get_queue_jobs(temp_db, portal="greenhouse")
    assert len(rows) == 1
    assert rows[0]["portal_type_confirmed"] == "greenhouse"


def test_get_queue_jobs_excludes_submitted(temp_db):
    _insert_job(temp_db, status="submitted", operator_status="submitted")
    rows = get_queue_jobs(temp_db)
    assert rows == []


# ---------------------------------------------------------------------------
# get_review_jobs — 3 tests
# ---------------------------------------------------------------------------

def test_get_review_jobs_includes_awaiting_review(temp_db):
    _insert_job(temp_db, operator_status="awaiting_review")
    rows = get_review_jobs(temp_db)
    assert len(rows) == 1


def test_get_review_jobs_includes_submit_unknown(temp_db):
    _insert_job(temp_db, operator_status="submit_unknown")
    rows = get_review_jobs(temp_db)
    assert len(rows) == 1


def test_get_review_jobs_excludes_queued(temp_db):
    _insert_job(temp_db, operator_status="queued")
    rows = get_review_jobs(temp_db)
    assert rows == []


# ---------------------------------------------------------------------------
# get_job — 1 test
# ---------------------------------------------------------------------------

def test_get_job_returns_none_for_missing(temp_db):
    result = get_job(temp_db, "nonexistent-id")
    assert result is None


# ---------------------------------------------------------------------------
# Write functions — 5 tests
# ---------------------------------------------------------------------------

def test_approve_job_flips_operator_status(temp_db):
    job_id = _insert_job(temp_db, operator_status="awaiting_review")
    approve_job(temp_db, job_id)
    row = get_job(temp_db, job_id)
    assert row["operator_status"] == "approved"


def test_reject_job_flips_operator_status(temp_db):
    job_id = _insert_job(temp_db, operator_status="awaiting_review")
    reject_job(temp_db, job_id)
    row = get_job(temp_db, job_id)
    assert row["operator_status"] == "rejected"


def test_pause_job_flips_operator_status(temp_db):
    job_id = _insert_job(temp_db, operator_status="queued")
    pause_job(temp_db, job_id)
    row = get_job(temp_db, job_id)
    assert row["operator_status"] == "manual"


def test_flag_needs_retailor_sets_both_columns(temp_db):
    job_id = _insert_job(temp_db, operator_status="queued")
    flag_needs_retailor(temp_db, job_id)
    row = get_job(temp_db, job_id)
    assert row["needs_retailor"] == 1
    assert row["operator_status"] == "needs_retailor"


def test_write_on_missing_job_does_not_raise(temp_db):
    """0 rows affected is silently OK per dao_contract."""
    approve_job(temp_db, "nonexistent-id")  # must not raise


# ---------------------------------------------------------------------------
# Bonus: get_worker_heartbeat — 2 tests
# ---------------------------------------------------------------------------

def test_get_worker_heartbeat_returns_none_when_empty(temp_db):
    result = get_worker_heartbeat(temp_db)
    assert result is None


def test_get_worker_heartbeat_returns_row_when_present(temp_db):
    _insert_heartbeat(temp_db, state="running")
    row = get_worker_heartbeat(temp_db)
    assert row is not None
    assert row["state"] == "running"
    assert "worker_id" in row.keys()
    assert "last_beat_at" in row.keys()
