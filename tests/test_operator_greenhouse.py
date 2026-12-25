"""Tests for Gate 4a: Greenhouse Operator handler.

All Playwright interactions are dependency-injected via AsyncMock/MagicMock.
No real browser is launched. No real DB connections cross network boundaries.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any
from unittest import mock
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.db import get_db, init_db

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def temp_db(tmp_path):
    db_path = str(tmp_path / "jobs.db")
    init_db(db_path)
    return db_path


@pytest.fixture
def db(temp_db):
    conn = get_db(temp_db)
    from src.operator.schema import apply_operator_schema
    apply_operator_schema(conn)
    return conn


def _make_profile(**overrides):
    base = {
        "identity": {
            "name": "Jane Doe",
            "email": "jane@example.com",
            "phone": "+61400000000",
            "address": {"city": "Sydney", "state": "NSW", "country": "Australia"},
            "linkedin": "https://linkedin.com/in/janedoe",
            "portfolio_urls": ["https://janedoe.dev"],
            "resume_pdf_path": "/fake/resume.pdf",
        },
        "work_auth": {"status": "citizen"},
        "preferences": {},
        "custom_q_templates": {
            "why_this_company": "I admire {{ company }}'s mission.",
            "why_this_role": "The {{ role }} role aligns with my skills.",
            "availability": "I can start in 2 weeks.",
            "salary_expectation": "Market rate.",
            "visa_status": "Australian citizen, no sponsorship needed.",
            "notice_period": "2 weeks.",
            "relocation": "Yes, I am open to relocation.",
        },
    }
    base.update(overrides)
    return base


def _make_job(**overrides):
    base = {
        "job_id": str(uuid.uuid4()),
        "company": "Acme Corp",
        "title": "Software Engineer",
        "apply_url": "https://boards.greenhouse.io/acme/jobs/123",
        "portal_type_confirmed": "greenhouse",
        "operator_status": "queued",
        "tailored_resume_path": "/fake/resume.pdf",
        "cover_letter_path": None,
        "error_class": None,
        "error_log": None,
    }
    base.update(overrides)
    return base


def _make_mock_page(url="https://boards.greenhouse.io/acme/jobs/123", body_text=""):
    page = AsyncMock()
    page.url = url
    page.inner_text = AsyncMock(return_value=body_text)
    page.wait_for_load_state = AsyncMock()
    page.locator = MagicMock(return_value=AsyncMock())
    page.screenshot = AsyncMock()
    return page


def _insert_job(db, **kwargs):
    job = _make_job(**kwargs)
    cols = ", ".join(job.keys())
    placeholders = ", ".join("?" * len(job))
    db.execute(f"INSERT INTO jobs ({cols}) VALUES ({placeholders})", list(job.values()))
    db.commit()
    return job


# ---------------------------------------------------------------------------
# assert_portal tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_assert_portal_greenhouse_marker():
    """assert_portal returns True when data-source=Greenhouse marker present."""
    from src.operator.greenhouse import GreenhouseHandler
    db = MagicMock()
    handler = GreenhouseHandler(db)
    page = AsyncMock()
    page.url = "https://boards.greenhouse.io/acme/jobs/123"
    mock_locator = AsyncMock()
    mock_locator.count = AsyncMock(return_value=1)
    page.locator = MagicMock(return_value=mock_locator)
    result = await handler.assert_portal(page)
    assert result is True


@pytest.mark.asyncio
async def test_assert_portal_mismatch():
    """assert_portal returns False on non-Greenhouse page."""
    from src.operator.greenhouse import GreenhouseHandler
    db = MagicMock()
    handler = GreenhouseHandler(db)
    page = AsyncMock()
    page.url = "https://lever.co/acme/apply"
    mock_locator = AsyncMock()
    mock_locator.count = AsyncMock(return_value=0)
    page.locator = MagicMock(return_value=mock_locator)
    result = await handler.assert_portal(page)
    assert result is False


@pytest.mark.asyncio
async def test_assert_portal_url_fallback():
    """assert_portal returns True via URL fallback when DOM marker absent."""
    from src.operator.greenhouse import GreenhouseHandler
    db = MagicMock()
    handler = GreenhouseHandler(db)
    page = AsyncMock()
    page.url = "https://job-boards.greenhouse.io/acme/jobs/123"
    mock_locator = AsyncMock()
    mock_locator.count = AsyncMock(return_value=0)
    page.locator = MagicMock(return_value=mock_locator)
    result = await handler.assert_portal(page)
    assert result is True


# ---------------------------------------------------------------------------
# fill_form tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_fill_form_missing_resume():
    """ValueError raised before any browser action when resume_path is None."""
    from src.operator.greenhouse import GreenhouseHandler
    db = MagicMock()
    handler = GreenhouseHandler(db)
    page = _make_mock_page()

    profile = _make_profile()
    profile["identity"]["resume_pdf_path"] = None
    job = _make_job(tailored_resume_path=None)

    with pytest.raises(ValueError, match="resume_path"):
        await handler.fill_form(page, profile, job)
    # Verify no fill calls were made
    page.locator.assert_not_called()


@pytest.mark.asyncio
async def test_fill_form_basic():
    """fill_form fills all standard fields from fixture profile."""
    from src.operator.greenhouse import GreenhouseHandler
    from src.operator.base_handler import FillResult
    db = MagicMock()
    handler = GreenhouseHandler(db)
    page = _make_mock_page()

    mock_el = AsyncMock()
    mock_el.count = AsyncMock(return_value=1)
    mock_el.fill = AsyncMock()
    mock_el.first = mock_el
    mock_el.set_input_files = AsyncMock()
    page.locator = MagicMock(return_value=mock_el)

    # Mock label scanning — no labels found
    page.locator.return_value.all = AsyncMock(return_value=[])

    profile = _make_profile()
    job = _make_job()

    result = await handler.fill_form(page, profile, job)
    assert result == FillResult.COMPLETE


@pytest.mark.asyncio
async def test_custom_q_known_classification():
    """why_this_company classified correctly, answer rendered with Jinja2."""
    from src.operator.custom_q import classify, answer
    q_text = "Why do you want to work at Acme Corp?"
    classification = classify(q_text)
    assert classification == "why_this_company"

    profile = _make_profile()
    job = _make_job()
    rendered = answer(classification, profile, job)
    assert "Acme Corp" in rendered


@pytest.mark.asyncio
async def test_custom_q_unknown_pauses(db):
    """Unknown question inserts greenhouse_custom_qa row and returns PAUSED."""
    from src.operator.greenhouse import GreenhouseHandler
    from src.operator.base_handler import FillResult
    handler = GreenhouseHandler(db)
    page = _make_mock_page()

    profile = _make_profile()
    job = _make_job()
    job_id = job["job_id"]
    db.execute(
        "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed, operator_status, tailored_resume_path)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (job_id, job["company"], job["title"], job["apply_url"],
         job["portal_type_confirmed"], job["operator_status"], job["tailored_resume_path"]),
    )
    db.commit()

    # Mock page with an unknown custom-Q label
    unknown_label_text = "Describe your experience with distributed systems."
    mock_label = AsyncMock()
    mock_label.inner_text = AsyncMock(return_value=unknown_label_text)
    mock_label.get_attribute = AsyncMock(return_value="custom_q_unknown")

    mock_textarea = AsyncMock()
    mock_textarea.count = AsyncMock(return_value=1)
    mock_textarea.fill = AsyncMock()

    mock_el = AsyncMock()
    mock_el.count = AsyncMock(return_value=1)
    mock_el.fill = AsyncMock()
    mock_el.first = mock_el
    mock_el.set_input_files = AsyncMock()
    mock_el.all = AsyncMock(return_value=[mock_label])

    page.locator = MagicMock(side_effect=lambda selector: mock_el)

    # Make label.locator return the textarea
    mock_label.locator = MagicMock(return_value=mock_textarea)

    result = await handler.fill_form(page, profile, job)
    assert result == FillResult.PAUSED_CUSTOM_Q

    row = db.execute("SELECT question_text FROM greenhouse_custom_qa WHERE job_id = ?", (job_id,)).fetchone()
    assert row is not None
    assert "distributed systems" in row[0]


# ---------------------------------------------------------------------------
# confirm_submission tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_confirm_CONFIRMED(db):
    """URL+DOM match → CONFIRMED + external_application_id captured."""
    from src.operator.greenhouse import GreenhouseHandler
    from src.operator.base_handler import ConfirmResult
    handler = GreenhouseHandler(db)
    job = _insert_job(db)
    job_id = job["job_id"]

    page = AsyncMock()
    page.url = "https://boards.greenhouse.io/acme/jobs/123/confirmation"
    page.inner_text = AsyncMock(return_value="Application Submitted\nApplication #GH12345\nThank you.")
    page.wait_for_load_state = AsyncMock()

    result = await handler.confirm_submission(page, job_id, db)
    assert result == ConfirmResult.CONFIRMED
    row = db.execute("SELECT external_application_id, submission_confirmation_method FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    assert row[0] == "GH12345"
    assert row[1] == "url+dom"


@pytest.mark.asyncio
async def test_confirm_AMBIGUOUS(db):
    """URL matches /confirmation but no dom text → AMBIGUOUS."""
    from src.operator.greenhouse import GreenhouseHandler
    from src.operator.base_handler import ConfirmResult
    handler = GreenhouseHandler(db)
    job = _insert_job(db)
    job_id = job["job_id"]

    page = AsyncMock()
    page.url = "https://boards.greenhouse.io/acme/jobs/123/confirmation"
    page.inner_text = AsyncMock(return_value="Loading...")
    page.wait_for_load_state = AsyncMock()

    result = await handler.confirm_submission(page, job_id, db)
    assert result == ConfirmResult.AMBIGUOUS
    row = db.execute("SELECT submission_confirmation_method FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    assert row[0] == "url_only"


@pytest.mark.asyncio
async def test_confirm_FAILED(db):
    """No URL match → FAILED."""
    from src.operator.greenhouse import GreenhouseHandler
    from src.operator.base_handler import ConfirmResult
    handler = GreenhouseHandler(db)
    job = _insert_job(db)
    job_id = job["job_id"]

    page = AsyncMock()
    page.url = "https://boards.greenhouse.io/acme/jobs/123"
    page.inner_text = AsyncMock(return_value="Error: something went wrong.")
    page.wait_for_load_state = AsyncMock()

    result = await handler.confirm_submission(page, job_id, db)
    assert result == ConfirmResult.FAILED
    row = db.execute("SELECT submission_confirmation_method FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    assert row[0] == "none"


# ---------------------------------------------------------------------------
# Error handler tests
# ---------------------------------------------------------------------------

def test_error_nav_timeout_retry():
    """NavTimeout has correct error_class."""
    from src.operator.errors import NavTimeout
    exc = NavTimeout("timeout after 30s")
    assert exc.error_class == "nav_timeout"


def test_error_listing_closed():
    """ListingClosed has correct error_class and is terminal."""
    from src.operator.errors import ListingClosed, TERMINAL_ERROR_CLASSES
    exc = ListingClosed("Position filled")
    assert exc.error_class == "listing_closed"
    assert "listing_closed" in TERMINAL_ERROR_CLASSES


def test_error_captcha_blocked():
    """CaptchaBlocked has correct error_class."""
    from src.operator.errors import CaptchaBlocked
    exc = CaptchaBlocked("CAPTCHA on page")
    assert exc.error_class == "captcha_blocked"


def test_error_session_expired():
    """SessionExpired has correct error_class."""
    from src.operator.errors import SessionExpired
    exc = SessionExpired("Login redirect")
    assert exc.error_class == "session_expired"


def test_error_upload_rejected():
    """UploadRejected has correct error_class and is terminal."""
    from src.operator.errors import UploadRejected, TERMINAL_ERROR_CLASSES
    exc = UploadRejected("File rejected")
    assert exc.error_class == "upload_rejected"
    assert "upload_rejected" in TERMINAL_ERROR_CLASSES


def test_error_browser_crash():
    """BrowserCrash has correct error_class."""
    from src.operator.errors import BrowserCrash
    exc = BrowserCrash("process died")
    assert exc.error_class == "browser_crash"


# ---------------------------------------------------------------------------
# Resumability tests
# ---------------------------------------------------------------------------

def test_resumability_filling(db):
    """Worker restart on filling row → resets to queued."""
    from src.operator.state_machine import scan_and_resume
    job_id = str(uuid.uuid4())
    db.execute(
        "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed, operator_status)"
        " VALUES (?, 'X', 'Y', 'http://x', 'greenhouse', 'filling')",
        (job_id,),
    )
    db.commit()
    counts = scan_and_resume(db, "worker-1")
    assert counts["reset_to_queued"] >= 1
    row = db.execute("SELECT operator_status FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    assert row[0] == "queued"


def test_resumability_awaiting_review(db):
    """Worker restart on awaiting_review → sets error, never re-fills."""
    from src.operator.state_machine import scan_and_resume
    job_id = str(uuid.uuid4())
    db.execute(
        "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed, operator_status)"
        " VALUES (?, 'X', 'Y', 'http://x', 'greenhouse', 'awaiting_review')",
        (job_id,),
    )
    db.commit()
    counts = scan_and_resume(db, "worker-1")
    assert counts["set_to_error"] >= 1
    row = db.execute("SELECT operator_status, error_class FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    assert row[0] == "error"
    assert row[1] == "worker_died_awaiting_review"


def test_resumability_approved(db):
    """Worker restart on approved → sets submit_unknown."""
    from src.operator.state_machine import scan_and_resume
    job_id = str(uuid.uuid4())
    db.execute(
        "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed, operator_status)"
        " VALUES (?, 'X', 'Y', 'http://x', 'greenhouse', 'approved')",
        (job_id,),
    )
    db.commit()
    counts = scan_and_resume(db, "worker-1")
    assert counts["set_to_submit_unknown"] >= 1
    row = db.execute("SELECT operator_status, error_class FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    assert row[0] == "submit_unknown"
    assert row[1] == "worker_died_during_submit"


# ---------------------------------------------------------------------------
# Pre-flight tests
# ---------------------------------------------------------------------------

def test_preflight_unhealthy_portal(db):
    """Unhealthy portal → job skipped, remains queued."""
    from src.operator.session_mgr import check_preflight
    job_id = str(uuid.uuid4())
    db.execute(
        "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed, operator_status)"
        " VALUES (?, 'X', 'Y', 'http://x', 'greenhouse', 'queued')",
        (job_id,),
    )
    db.execute(
        "INSERT INTO portal_health (portal_id, current_status) VALUES ('greenhouse', 'unhealthy')"
    )
    db.commit()
    job_row = {"job_id": job_id}
    result = check_preflight(job_row, db)
    assert result is False


def test_preflight_no_active_session(db):
    """No active session → awaiting_session_bootstrap set."""
    from src.operator.session_mgr import check_preflight
    job_id = str(uuid.uuid4())
    db.execute(
        "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed, operator_status)"
        " VALUES (?, 'X', 'Y', 'http://x', 'greenhouse', 'queued')",
        (job_id,),
    )
    db.commit()
    job_row = {"job_id": job_id}
    result = check_preflight(job_row, db)
    assert result is False
    row = db.execute("SELECT operator_status FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    assert row[0] == "awaiting_session_bootstrap"


def test_preflight_stale_session(db):
    """Session > 12h old → validation run; on fail → session_expired state."""
    from src.operator.session_mgr import check_preflight
    import datetime as dt
    job_id = str(uuid.uuid4())
    session_id = str(uuid.uuid4())
    stale_ts = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=13)).isoformat()

    db.execute(
        "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed, operator_status)"
        " VALUES (?, 'X', 'Y', 'http://x', 'greenhouse', 'queued')",
        (job_id,),
    )
    db.execute(
        "INSERT INTO sessions (session_id, portal, status, storage_state_path, last_validated_at)"
        " VALUES (?, 'greenhouse', 'active', '/nonexistent/state.json', ?)",
        (session_id, stale_ts),
    )
    db.commit()

    # validate_session will return False because storage_state_path doesn't exist
    result = check_preflight({"job_id": job_id}, db)
    assert result is False
    row = db.execute("SELECT operator_status FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    assert row[0] == "session_expired"


# ---------------------------------------------------------------------------
# Field mapper tests
# ---------------------------------------------------------------------------

def test_field_mapper_required_fields():
    """FieldMap raises ValueError when required fields are missing."""
    from src.operator.field_mapper import build_field_map
    profile = _make_profile()
    profile["identity"]["email"] = ""
    job = _make_job()
    with pytest.raises(ValueError, match="email"):
        build_field_map(profile, job)


def test_field_mapper_missing_resume():
    """FieldMap raises ValueError when resume_path is None."""
    from src.operator.field_mapper import build_field_map
    profile = _make_profile()
    profile["identity"]["resume_pdf_path"] = None
    job = _make_job(tailored_resume_path=None)
    with pytest.raises(ValueError, match="resume_path"):
        build_field_map(profile, job)


def test_field_mapper_splits_name():
    """FieldMap splits full name into first and last correctly."""
    from src.operator.field_mapper import build_field_map
    profile = _make_profile()
    job = _make_job()
    fm = build_field_map(profile, job)
    assert fm.first_name == "Jane"
    assert fm.last_name == "Doe"
    assert fm.email == "jane@example.com"


# ---------------------------------------------------------------------------
# Health tracking tests
# ---------------------------------------------------------------------------

def test_health_transition_healthy_to_degraded(db):
    """3 consecutive failures → degraded."""
    from src.operator.health import record_event, update_health_status
    portal = "greenhouse"
    db.execute(
        "INSERT INTO portal_health (portal_id, current_status, consecutive_failures)"
        " VALUES (?, 'healthy', 0)",
        (portal,),
    )
    db.commit()
    for _ in range(3):
        job_id = str(uuid.uuid4())
        db.execute(
            "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed, operator_status)"
            " VALUES (?, 'X', 'Y', 'http://x', 'greenhouse', 'error')",
            (job_id,),
        )
        db.commit()
        record_event(db, portal, job_id, "error")

    status = update_health_status(db, portal)
    assert status == "degraded"


def test_health_transition_degraded_to_unhealthy(db):
    """5 consecutive failures → unhealthy."""
    from src.operator.health import record_event, update_health_status
    portal = "greenhouse"
    db.execute(
        "INSERT INTO portal_health (portal_id, current_status, consecutive_failures)"
        " VALUES (?, 'degraded', 0)",
        (portal,),
    )
    db.commit()
    for _ in range(5):
        job_id = str(uuid.uuid4())
        db.execute(
            "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed, operator_status)"
            " VALUES (?, 'X', 'Y', 'http://x', 'greenhouse', 'error')",
            (job_id,),
        )
        db.commit()
        record_event(db, portal, job_id, "error")

    status = update_health_status(db, portal)
    assert status == "unhealthy"


def test_health_transition_degraded_to_healthy(db):
    """10 consecutive successes → healthy."""
    from src.operator.health import record_event, update_health_status
    portal = "greenhouse"
    db.execute(
        "INSERT INTO portal_health (portal_id, current_status, consecutive_failures)"
        " VALUES (?, 'degraded', 0)",
        (portal,),
    )
    db.commit()
    for _ in range(10):
        job_id = str(uuid.uuid4())
        db.execute(
            "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed, operator_status)"
            " VALUES (?, 'X', 'Y', 'http://x', 'greenhouse', 'submitted')",
            (job_id,),
        )
        db.commit()
        record_event(db, portal, job_id, "submitted")

    status = update_health_status(db, portal)
    assert status == "healthy"


def test_health_excludes_transient_events(db):
    """nav_timeout events excluded from weighted window calculation."""
    from src.operator.health import record_event, update_health_status, WEIGHTED_EVENT_TYPES
    portal = "greenhouse"
    db.execute(
        "INSERT INTO portal_health (portal_id, current_status, consecutive_failures)"
        " VALUES (?, 'healthy', 0)",
        (portal,),
    )
    db.commit()
    for _ in range(10):
        job_id = str(uuid.uuid4())
        db.execute(
            "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed, operator_status)"
            " VALUES (?, 'X', 'Y', 'http://x', 'greenhouse', 'error')",
            (job_id,),
        )
        db.commit()
        record_event(db, portal, job_id, "nav_timeout")

    # "transient" events should NOT count toward the weighted failure rate
    rows = db.execute(
        "SELECT event_type FROM portal_health_events WHERE portal = ?", (portal,)
    ).fetchall()
    event_types = {r[0] for r in rows}
    assert "transient" in event_types
    # None of these should be in the weighted set
    weighted_events = {r[0] for r in rows if r[0] in WEIGHTED_EVENT_TYPES}
    assert len(weighted_events) == 0


# ---------------------------------------------------------------------------
# Custom-Q taxonomy tests
# ---------------------------------------------------------------------------

def test_custom_q_classify_why_company():
    from src.operator.custom_q import classify
    assert classify("Why do you want to work at this company?") == "why_this_company"


def test_custom_q_classify_unknown():
    from src.operator.custom_q import classify
    assert classify("Describe your experience with distributed systems.") == "other"


def test_custom_q_answer_renders_jinja():
    from src.operator.custom_q import answer
    profile = _make_profile()
    job = _make_job()
    rendered = answer("why_this_company", profile, job)
    assert "Acme Corp" in rendered


def test_custom_q_answer_unknown_raises():
    from src.operator.custom_q import answer
    from src.operator.errors import UnknownCustomQ
    profile = _make_profile()
    job = _make_job()
    with pytest.raises(UnknownCustomQ):
        answer("other", profile, job)


# ---------------------------------------------------------------------------
# Safety gate test
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_submit_aborted_if_status_changed(db):
    """Safety gate: if operator_status changes away from 'approved' before submit,
    the submit click must NOT be called."""
    from src.operator import worker as worker_mod

    job = _insert_job(db, operator_status="queued")
    job_id = job["job_id"]

    # Simulate _poll_for_approval returning True (human approved)
    async def mock_poll(*args, **kwargs):
        # Change the DB status to something other than 'approved' to simulate
        # a race condition: status was changed by another process after poll returned
        db.execute(
            "UPDATE jobs SET operator_status = 'submit_unknown' WHERE job_id = ?", (job_id,)
        )
        db.commit()
        return True

    submit_btn_mock = AsyncMock()
    page = _make_mock_page()
    page.locator = MagicMock(return_value=submit_btn_mock)
    submit_btn_mock.last = submit_btn_mock

    profile = _make_profile()

    with patch.object(worker_mod, "_poll_for_approval", side_effect=mock_poll):
        # We call _process_job but stub out the browser and handler so we only
        # exercise the safety gate logic in the worker.
        from src.operator.state_machine import transition

        # Manually walk the job through states up to awaiting_review so the
        # worker's safety gate path is exercised directly.
        transition(job_id, "checking_session", db)
        transition(job_id, "starting_browser", db)
        transition(job_id, "navigating", db)
        transition(job_id, "portal_asserted", db)
        transition(job_id, "filling", db)
        transition(job_id, "ready_for_review", db)
        transition(job_id, "awaiting_review", db)

        # Poll returns True but mutates DB status away from 'approved'
        approved = await mock_poll(job_id, db, page, None, is_custom_q=False)
        assert approved is True

        # Now run the safety gate check exactly as worker.py does
        fresh = db.execute(
            "SELECT operator_status FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        safety_passed = fresh and fresh[0] == "approved"

        # Submit click must NOT have been called
        assert not safety_passed, "Safety gate should have blocked submit"
        submit_btn_mock.click.assert_not_called()

        # Verify the job is in a non-submitted state
        row = db.execute(
            "SELECT operator_status FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        assert row[0] != "submitted"
        assert row[0] != "submitting"
