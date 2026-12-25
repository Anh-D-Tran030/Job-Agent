"""Tests for Gate 5.5 — Outcome tracking module.

Groups:
  A (1-4):  classify_email — mock LLMClient
  B (1-4):  match_job_id — real DB, no LLM
  C (1-3):  write_outcome — real DB
  D (1-5):  detect_ghosts — real DB
  E (1-3):  portal_rescrape — real DB
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest import mock

import pytest

from src.db import init_db, get_db
from src.outcomes.email_ingest import classify_email, match_job_id, write_outcome
from src.outcomes.ghost_detector import detect_ghosts
from src.outcomes.portal_rescrape import get_jobs_needing_rescrape, record_rescrape_result
from src.llm import LLMResponse


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _db(tmp_path: Path) -> str:
    path = str(tmp_path / "test.db")
    init_db(path)
    return path


def _llm_resp(content: str) -> LLMResponse:
    return LLMResponse(
        call_id="x",
        content=content,
        reasoning_trace=None,
        model="deepseek/deepseek-chat",
        input_tokens=10,
        output_tokens=5,
        cost_usd=0.0,
        call_site="outcome_email_classify",
    )


def _fake_llm(content: str):
    m = mock.MagicMock()
    m.call.return_value = _llm_resp(content)
    return m


def _insert_submitted_job(
    db_path: str,
    *,
    job_id: str | None = None,
    company: str = "Acme Corp",
    title: str = "Software Engineer",
    submitted_at: str | None = None,
) -> str:
    jid = job_id or str(uuid.uuid4())
    submitted = submitted_at or datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO jobs (job_id, title, company, submitted_at) VALUES (?, ?, ?, ?)",
        (jid, title, company, submitted),
    )
    conn.commit()
    conn.close()
    return jid


def _insert_outcome(db_path: str, job_id: str, event_type: str) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO outcomes (outcome_id, job_id, event_type, event_at, source_channel, created_at) "
        "VALUES (?, ?, ?, ?, 'manual_entry', ?)",
        (str(uuid.uuid4()), job_id, event_type,
         datetime.now(timezone.utc).isoformat(),
         datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Group A — classify_email
# ---------------------------------------------------------------------------

def test_classify_email_ats_confirmation(tmp_path):
    llm = _fake_llm('{"event_type": "ats_confirmation", "company": "Acme", "role": "SWE"}')
    result = classify_email("We received your application", "Thank you for applying.", llm)
    assert result["event_type"] == "ats_confirmation"
    assert result["company"] == "Acme"
    llm.call.assert_called_once()


def test_classify_email_rejection(tmp_path):
    llm = _fake_llm('{"event_type": "auto_rejection", "company": "BigCo", "role": null}')
    result = classify_email("Update on your application", "We have moved on.", llm)
    assert result["event_type"] == "auto_rejection"
    assert result["role"] is None


def test_classify_email_invalid_event_type_returns_none(tmp_path):
    llm = _fake_llm('{"event_type": "banana", "company": "X", "role": "Y"}')
    result = classify_email("Subject", "Body", llm)
    assert result["event_type"] is None


def test_classify_email_json_parse_error_returns_none(tmp_path):
    llm = _fake_llm("This is not JSON at all")
    result = classify_email("Subject", "Body", llm)
    assert result == {"event_type": None, "company": None, "role": None}


# ---------------------------------------------------------------------------
# Group B — match_job_id
# ---------------------------------------------------------------------------

def test_match_job_id_by_company(tmp_path):
    db = _db(tmp_path)
    jid = _insert_submitted_job(db, company="Atlassian")
    result = match_job_id(db, "Atlassian", None)
    assert result == jid


def test_match_job_id_by_company_and_role(tmp_path):
    db = _db(tmp_path)
    jid1 = _insert_submitted_job(db, company="Google", title="Data Scientist")
    jid2 = _insert_submitted_job(db, company="Google", title="Software Engineer")
    result = match_job_id(db, "Google", "Software Engineer")
    assert result == jid2


def test_match_job_id_no_match_returns_none(tmp_path):
    db = _db(tmp_path)
    result = match_job_id(db, "NoSuchCompany", None)
    assert result is None


def test_match_job_id_no_company_returns_none(tmp_path):
    db = _db(tmp_path)
    _insert_submitted_job(db, company="Acme")
    result = match_job_id(db, None, "Engineer")
    assert result is None


# ---------------------------------------------------------------------------
# Group C — write_outcome
# ---------------------------------------------------------------------------

def test_write_outcome_returns_uuid(tmp_path):
    db = _db(tmp_path)
    jid = _insert_submitted_job(db)
    oid = write_outcome(db, jid, "ats_confirmation", "Subject: Confirmed")
    assert len(oid) == 36  # uuid4 string


def test_write_outcome_row_in_db(tmp_path):
    db = _db(tmp_path)
    jid = _insert_submitted_job(db)
    oid = write_outcome(db, jid, "offer", "They made an offer!", source_channel="email")
    conn = sqlite3.connect(db)
    row = conn.execute("SELECT * FROM outcomes WHERE outcome_id=?", (oid,)).fetchone()
    conn.close()
    assert row is not None
    assert row[2] == "offer"       # event_type
    assert row[4] == "email"       # source_channel


def test_write_outcome_multiple_for_same_job(tmp_path):
    db = _db(tmp_path)
    jid = _insert_submitted_job(db)
    write_outcome(db, jid, "ats_confirmation", "ack")
    write_outcome(db, jid, "recruiter_screen_invite", "call scheduled")
    conn = sqlite3.connect(db)
    count = conn.execute("SELECT COUNT(*) FROM outcomes WHERE job_id=?", (jid,)).fetchone()[0]
    conn.close()
    assert count == 2


# ---------------------------------------------------------------------------
# Group D — detect_ghosts
# ---------------------------------------------------------------------------

def test_detect_ghosts_creates_outcome_for_old_job(tmp_path):
    db = _db(tmp_path)
    old = (datetime.now(timezone.utc) - timedelta(days=35)).isoformat()
    jid = _insert_submitted_job(db, submitted_at=old)
    ids = detect_ghosts(db)
    assert len(ids) == 1
    conn = sqlite3.connect(db)
    row = conn.execute(
        "SELECT event_type FROM outcomes WHERE job_id=?", (jid,)
    ).fetchone()
    conn.close()
    assert row[0] == "ghosted_30d"


def test_detect_ghosts_skips_recent_job(tmp_path):
    db = _db(tmp_path)
    _insert_submitted_job(db)  # submitted_at = now
    ids = detect_ghosts(db)
    assert ids == []


def test_detect_ghosts_skips_job_with_callback(tmp_path):
    db = _db(tmp_path)
    old = (datetime.now(timezone.utc) - timedelta(days=35)).isoformat()
    jid = _insert_submitted_job(db, submitted_at=old)
    _insert_outcome(db, jid, "recruiter_screen_invite")
    ids = detect_ghosts(db)
    assert ids == []


def test_detect_ghosts_skips_existing_ghost(tmp_path):
    db = _db(tmp_path)
    old = (datetime.now(timezone.utc) - timedelta(days=35)).isoformat()
    jid = _insert_submitted_job(db, submitted_at=old)
    _insert_outcome(db, jid, "ghosted_30d")
    ids = detect_ghosts(db)
    assert ids == []


def test_detect_ghosts_multiple_old_jobs(tmp_path):
    db = _db(tmp_path)
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    _insert_submitted_job(db, submitted_at=old)
    _insert_submitted_job(db, submitted_at=old)
    ids = detect_ghosts(db)
    assert len(ids) == 2


# ---------------------------------------------------------------------------
# Group E — portal_rescrape
# ---------------------------------------------------------------------------

def test_get_jobs_needing_rescrape_returns_unreconciled(tmp_path):
    db = _db(tmp_path)
    jid = _insert_submitted_job(db)
    jobs = get_jobs_needing_rescrape(db)
    assert any(j["job_id"] == jid for j in jobs)


def test_get_jobs_needing_rescrape_skips_recently_reconciled(tmp_path):
    db = _db(tmp_path)
    jid = _insert_submitted_job(db)
    record_rescrape_result(db, jid, "still_pending")
    jobs = get_jobs_needing_rescrape(db, interval_days=7)
    assert not any(j["job_id"] == jid for j in jobs)


def test_record_rescrape_result_updates_row(tmp_path):
    db = _db(tmp_path)
    jid = _insert_submitted_job(db)
    record_rescrape_result(db, jid, "submitted_confirmed")
    conn = sqlite3.connect(db)
    row = conn.execute(
        "SELECT reconciliation_result, last_reconciled_at FROM jobs WHERE job_id=?", (jid,)
    ).fetchone()
    conn.close()
    assert row[0] == "submitted_confirmed"
    assert row[1] is not None
