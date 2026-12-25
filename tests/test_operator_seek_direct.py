"""Tests for Gate 4c: SEEK direct Operator handler.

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
# Shared helpers
# ---------------------------------------------------------------------------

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
        "apply_url": "https://www.seek.com.au/job/12345678/apply",
        "portal_type_confirmed": "seek_direct",
        "operator_status": "queued",
        "tailored_resume_path": "/fake/resume.pdf",
        "cover_letter_path": None,
        "error_class": None,
        "error_log": None,
    }
    base.update(overrides)
    return base


def _make_mock_page(url="https://www.seek.com.au/job/12345678/apply", body_text=""):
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
# Fixtures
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


# ---------------------------------------------------------------------------
# assert_portal group
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_assert_portal_seek_dom_marker():
    """assert_portal returns True when data-automation=apply-form marker present."""
    from src.operator.seek_direct import SeekDirectHandler
    handler = SeekDirectHandler(MagicMock())
    page = AsyncMock()
    page.url = "https://www.seek.com.au/job/12345678/apply"
    mock_locator = AsyncMock()
    mock_locator.count = AsyncMock(return_value=1)
    page.locator = MagicMock(return_value=mock_locator)
    result = await handler.assert_portal(page)
    assert result is True


@pytest.mark.asyncio
async def test_assert_portal_seek_url_fallback():
    """assert_portal returns True via URL fallback when DOM marker absent."""
    from src.operator.seek_direct import SeekDirectHandler
    handler = SeekDirectHandler(MagicMock())
    page = AsyncMock()
    page.url = "https://www.seek.com.au/job/12345678/apply"
    mock_locator = AsyncMock()
    mock_locator.count = AsyncMock(return_value=0)
    page.locator = MagicMock(return_value=mock_locator)
    result = await handler.assert_portal(page)
    assert result is True


@pytest.mark.asyncio
async def test_assert_portal_mismatch():
    """assert_portal returns False on non-SEEK page."""
    from src.operator.seek_direct import SeekDirectHandler
    handler = SeekDirectHandler(MagicMock())
    page = AsyncMock()
    page.url = "https://boards.greenhouse.io/acme/jobs/999"
    mock_locator = AsyncMock()
    mock_locator.count = AsyncMock(return_value=0)
    page.locator = MagicMock(return_value=mock_locator)
    result = await handler.assert_portal(page)
    assert result is False


# ---------------------------------------------------------------------------
# fill_form group
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_fill_form_missing_resume():
    """ValueError raised before any browser action when resume_path is None."""
    from src.operator.seek_direct import SeekDirectHandler
    handler = SeekDirectHandler(MagicMock())
    page = _make_mock_page()
    profile = _make_profile()
    profile["identity"]["resume_pdf_path"] = None
    job = _make_job(tailored_resume_path=None)
    with pytest.raises(ValueError, match="resume_path"):
        await handler.fill_form(page, profile, job)
    page.locator.assert_not_called()


@pytest.mark.asyncio
async def test_fill_form_basic():
    """fill_form fills all standard fields from fixture profile, returns COMPLETE."""
    from src.operator.seek_direct import SeekDirectHandler
    from src.operator.base_handler import FillResult
    handler = SeekDirectHandler(MagicMock())
    page = _make_mock_page()

    mock_el = AsyncMock()
    mock_el.count = AsyncMock(return_value=1)
    mock_el.fill = AsyncMock()
    mock_el.first = mock_el
    mock_el.set_input_files = AsyncMock()
    page.locator = MagicMock(return_value=mock_el)
    page.locator.return_value.all = AsyncMock(return_value=[])

    profile = _make_profile()
    job = _make_job()
    result = await handler.fill_form(page, profile, job)
    assert result == FillResult.COMPLETE


@pytest.mark.asyncio
async def test_fill_form_cover_letter_optional():
    """fill_form completes without cover_letter_path set."""
    from src.operator.seek_direct import SeekDirectHandler
    from src.operator.base_handler import FillResult
    handler = SeekDirectHandler(MagicMock())
    page = _make_mock_page()

    mock_el = AsyncMock()
    mock_el.count = AsyncMock(return_value=1)
    mock_el.fill = AsyncMock()
    mock_el.first = mock_el
    mock_el.set_input_files = AsyncMock()
    page.locator = MagicMock(return_value=mock_el)
    page.locator.return_value.all = AsyncMock(return_value=[])

    profile = _make_profile()
    job = _make_job(cover_letter_path=None)
    result = await handler.fill_form(page, profile, job)
    assert result == FillResult.COMPLETE


@pytest.mark.asyncio
async def test_fill_form_session_expired_detection():
    """Login URL in page.url raises SessionExpired before fill."""
    from src.operator.seek_direct import SeekDirectHandler
    from src.operator.errors import SessionExpired
    handler = SeekDirectHandler(MagicMock())
    page = _make_mock_page(url="https://www.seek.com.au/login?redirect=/job/12345678/apply")
    profile = _make_profile()
    job = _make_job()
    with pytest.raises(SessionExpired):
        await handler.fill_form(page, profile, job)


@pytest.mark.asyncio
async def test_fill_form_listing_closed_detection():
    """Listing-closed marker in body raises ListingClosed before fill."""
    from src.operator.seek_direct import SeekDirectHandler
    from src.operator.errors import ListingClosed
    handler = SeekDirectHandler(MagicMock())
    page = _make_mock_page(body_text="This job is no longer available.")
    profile = _make_profile()
    job = _make_job()
    with pytest.raises(ListingClosed):
        await handler.fill_form(page, profile, job)


@pytest.mark.asyncio
async def test_fill_form_captcha_detection():
    """CAPTCHA marker in body raises CaptchaBlocked before fill."""
    from src.operator.seek_direct import SeekDirectHandler
    from src.operator.errors import CaptchaBlocked
    handler = SeekDirectHandler(MagicMock())
    page = _make_mock_page(body_text="Please complete the captcha to continue.")
    profile = _make_profile()
    job = _make_job()
    with pytest.raises(CaptchaBlocked):
        await handler.fill_form(page, profile, job)


# ---------------------------------------------------------------------------
# custom_q group
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_custom_q_known_why_this_company():
    """Why-this-company question is classified and Jinja2 rendered answer contains company name."""
    from src.operator.custom_q import classify, answer
    q_text = "Why do you want to work at Acme Corp?"
    classification = classify(q_text)
    assert classification == "why_this_company"
    profile = _make_profile()
    job = _make_job()
    rendered = answer(classification, profile, job)
    assert "Acme Corp" in rendered


@pytest.mark.asyncio
async def test_custom_q_known_visa_status():
    """Visa status question is classified and answer rendered."""
    from src.operator.custom_q import classify, answer
    q_text = "Do you require visa sponsorship?"
    classification = classify(q_text)
    assert classification == "visa_status"
    profile = _make_profile()
    job = _make_job()
    rendered = answer(classification, profile, job)
    assert rendered != ""


@pytest.mark.asyncio
async def test_custom_q_unknown_pauses(db):
    """Unknown question inserts seek_direct_custom_qa row and returns PAUSED_CUSTOM_Q."""
    from src.operator.seek_direct import SeekDirectHandler
    from src.operator.base_handler import FillResult
    handler = SeekDirectHandler(db)
    page = _make_mock_page()

    profile = _make_profile()
    job = _make_job()
    job_id = job["job_id"]
    db.execute(
        "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed,"
        " operator_status, tailored_resume_path)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (job_id, job["company"], job["title"], job["apply_url"],
         job["portal_type_confirmed"], job["operator_status"], job["tailored_resume_path"]),
    )
    db.commit()

    unknown_label_text = "Describe your approach to distributed systems architecture."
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
    mock_label.locator = MagicMock(return_value=mock_textarea)

    result = await handler.fill_form(page, profile, job)
    assert result == FillResult.PAUSED_CUSTOM_Q

    row = db.execute(
        "SELECT question_text FROM seek_direct_custom_qa WHERE job_id = ?", (job_id,)
    ).fetchone()
    assert row is not None
    assert "distributed systems" in row[0]


@pytest.mark.asyncio
async def test_custom_q_unknown_row_has_portal_seek_direct(db):
    """Unknown Q row inserted into seek_direct_custom_qa has portal='seek_direct'."""
    from src.operator.seek_direct import SeekDirectHandler
    from src.operator.base_handler import FillResult
    handler = SeekDirectHandler(db)
    page = _make_mock_page()

    profile = _make_profile()
    job = _make_job()
    job_id = job["job_id"]
    db.execute(
        "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed,"
        " operator_status, tailored_resume_path)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (job_id, job["company"], job["title"], job["apply_url"],
         job["portal_type_confirmed"], job["operator_status"], job["tailored_resume_path"]),
    )
    db.commit()

    unknown_label_text = "Explain your interest in this role from a systems perspective."
    mock_label = AsyncMock()
    mock_label.inner_text = AsyncMock(return_value=unknown_label_text)
    mock_label.get_attribute = AsyncMock(return_value="systems_q")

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
    mock_label.locator = MagicMock(return_value=mock_textarea)

    await handler.fill_form(page, profile, job)

    row = db.execute(
        "SELECT portal FROM seek_direct_custom_qa WHERE job_id = ?", (job_id,)
    ).fetchone()
    assert row is not None
    assert row[0] == "seek_direct"


# ---------------------------------------------------------------------------
# confirm_submission group
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_confirm_CONFIRMED_dom_marker(db):
    """DOM has confirmation text → CONFIRMED, method='dom'."""
    from src.operator.seek_direct import SeekDirectHandler
    from src.operator.base_handler import ConfirmResult
    handler = SeekDirectHandler(db)
    job = _insert_job(db)
    job_id = job["job_id"]

    page = AsyncMock()
    page.url = "https://www.seek.com.au/job/12345678/apply"
    page.inner_text = AsyncMock(return_value="Your application has been sent to Acme Corp.")
    page.wait_for_load_state = AsyncMock()

    result = await handler.confirm_submission(page, job_id, db)
    assert result == ConfirmResult.CONFIRMED

    row = db.execute(
        "SELECT submission_confirmation_method FROM jobs WHERE job_id = ?", (job_id,)
    ).fetchone()
    assert row[0] == "dom"


@pytest.mark.asyncio
async def test_confirm_AMBIGUOUS_apply_url_no_dom(db):
    """URL has /apply but DOM lacks confirmation text → AMBIGUOUS, method='url_only'."""
    from src.operator.seek_direct import SeekDirectHandler
    from src.operator.base_handler import ConfirmResult
    handler = SeekDirectHandler(db)
    job = _insert_job(db)
    job_id = job["job_id"]

    page = AsyncMock()
    page.url = "https://www.seek.com.au/job/12345678/apply"
    page.inner_text = AsyncMock(return_value="Loading...")
    page.wait_for_load_state = AsyncMock()

    result = await handler.confirm_submission(page, job_id, db)
    assert result == ConfirmResult.AMBIGUOUS

    row = db.execute(
        "SELECT submission_confirmation_method FROM jobs WHERE job_id = ?", (job_id,)
    ).fetchone()
    assert row[0] == "url_only"


@pytest.mark.asyncio
async def test_confirm_FAILED_no_match(db):
    """URL without /apply and no DOM marker → FAILED, method='none'."""
    from src.operator.seek_direct import SeekDirectHandler
    from src.operator.base_handler import ConfirmResult
    handler = SeekDirectHandler(db)
    job = _insert_job(db)
    job_id = job["job_id"]

    page = AsyncMock()
    page.url = "https://www.seek.com.au/job/12345678"
    page.inner_text = AsyncMock(return_value="Error: something went wrong.")
    page.wait_for_load_state = AsyncMock()

    result = await handler.confirm_submission(page, job_id, db)
    assert result == ConfirmResult.FAILED

    row = db.execute(
        "SELECT submission_confirmation_method FROM jobs WHERE job_id = ?", (job_id,)
    ).fetchone()
    assert row[0] == "none"


@pytest.mark.asyncio
async def test_confirm_writes_evidence_json(db):
    """All three confirm paths write non-null submission_confirmation_evidence."""
    from src.operator.seek_direct import SeekDirectHandler
    from src.operator.base_handler import ConfirmResult
    handler = SeekDirectHandler(db)

    # CONFIRMED path
    job1 = _insert_job(db)
    page1 = AsyncMock()
    page1.url = "https://www.seek.com.au/job/12345678/apply"
    page1.inner_text = AsyncMock(return_value="Your application has been sent.")
    page1.wait_for_load_state = AsyncMock()
    await handler.confirm_submission(page1, job1["job_id"], db)
    row1 = db.execute(
        "SELECT submission_confirmation_evidence FROM jobs WHERE job_id = ?", (job1["job_id"],)
    ).fetchone()
    assert row1[0] is not None

    # AMBIGUOUS path
    job2 = _insert_job(db)
    page2 = AsyncMock()
    page2.url = "https://www.seek.com.au/job/23456789/apply"
    page2.inner_text = AsyncMock(return_value="Loading...")
    page2.wait_for_load_state = AsyncMock()
    await handler.confirm_submission(page2, job2["job_id"], db)
    row2 = db.execute(
        "SELECT submission_confirmation_evidence FROM jobs WHERE job_id = ?", (job2["job_id"],)
    ).fetchone()
    assert row2[0] is not None

    # FAILED path
    job3 = _insert_job(db)
    page3 = AsyncMock()
    page3.url = "https://www.seek.com.au/job/34567890"
    page3.inner_text = AsyncMock(return_value="Error page.")
    page3.wait_for_load_state = AsyncMock()
    await handler.confirm_submission(page3, job3["job_id"], db)
    row3 = db.execute(
        "SELECT submission_confirmation_evidence FROM jobs WHERE job_id = ?", (job3["job_id"],)
    ).fetchone()
    assert row3[0] is not None


@pytest.mark.asyncio
async def test_confirm_db_commit_called():
    """db.commit() is called in all three confirm paths."""
    from src.operator.seek_direct import SeekDirectHandler

    mock_db = MagicMock()
    mock_db.execute = MagicMock()
    mock_db.commit = MagicMock()

    handler = SeekDirectHandler(mock_db)

    # CONFIRMED
    page = AsyncMock()
    page.url = "https://www.seek.com.au/job/12345678/apply"
    page.inner_text = AsyncMock(return_value="Your application has been sent.")
    page.wait_for_load_state = AsyncMock()
    await handler.confirm_submission(page, "job-1", mock_db)
    mock_db.commit.assert_called()

    mock_db.commit.reset_mock()

    # AMBIGUOUS
    page2 = AsyncMock()
    page2.url = "https://www.seek.com.au/job/23456789/apply"
    page2.inner_text = AsyncMock(return_value="Loading...")
    page2.wait_for_load_state = AsyncMock()
    await handler.confirm_submission(page2, "job-2", mock_db)
    mock_db.commit.assert_called()

    mock_db.commit.reset_mock()

    # FAILED
    page3 = AsyncMock()
    page3.url = "https://www.seek.com.au/job/34567890"
    page3.inner_text = AsyncMock(return_value="Error.")
    page3.wait_for_load_state = AsyncMock()
    await handler.confirm_submission(page3, "job-3", mock_db)
    mock_db.commit.assert_called()


@pytest.mark.asyncio
async def test_confirm_extracts_seek_app_id(db):
    """CONFIRMED path extracts 8-12 digit SEEK app ID and writes to external_application_id."""
    from src.operator.seek_direct import SeekDirectHandler
    from src.operator.base_handler import ConfirmResult
    handler = SeekDirectHandler(db)
    job = _insert_job(db)
    job_id = job["job_id"]

    page = AsyncMock()
    page.url = "https://www.seek.com.au/job/12345678/apply"
    page.inner_text = AsyncMock(
        return_value="Your application has been sent. Your SEEK application reference is 987654321"
    )
    page.wait_for_load_state = AsyncMock()

    result = await handler.confirm_submission(page, job_id, db)
    assert result == ConfirmResult.CONFIRMED

    row = db.execute(
        "SELECT external_application_id FROM jobs WHERE job_id = ?", (job_id,)
    ).fetchone()
    assert row[0] == "987654321"


# ---------------------------------------------------------------------------
# field_mapper group
# ---------------------------------------------------------------------------

def test_seek_locators_present():
    """All seek_ keys exist in LOCATORS."""
    from src.operator.field_mapper import LOCATORS
    required_keys = [
        "seek_first_name", "seek_last_name", "seek_email", "seek_phone",
        "seek_resume_upload", "seek_cover_letter_upload", "seek_linkedin_url",
        "seek_website_url", "seek_location", "seek_custom_q_textarea",
    ]
    for key in required_keys:
        assert key in LOCATORS, f"Missing LOCATORS key: {key}"


def test_seek_locators_no_collision():
    """seek_ keys are disjoint from all non-seek_ keys in LOCATORS."""
    from src.operator.field_mapper import LOCATORS
    seek_keys = {k for k in LOCATORS if k.startswith("seek_")}
    non_seek_keys = {k for k in LOCATORS if not k.startswith("seek_")}
    assert seek_keys.isdisjoint(non_seek_keys)


# ---------------------------------------------------------------------------
# router group
# ---------------------------------------------------------------------------

def test_router_returns_seek_direct_handler(db):
    """get_handler('seek_direct', db) returns a SeekDirectHandler instance."""
    from src.operator.router import get_handler
    from src.operator.seek_direct import SeekDirectHandler
    handler = get_handler("seek_direct", db)
    assert handler is not None
    assert isinstance(handler, SeekDirectHandler)


def test_router_greenhouse_unaffected(db):
    """get_handler('greenhouse', db) still returns GreenhouseHandler."""
    from src.operator.router import get_handler
    from src.operator.greenhouse import GreenhouseHandler
    handler = get_handler("greenhouse", db)
    assert handler is not None
    assert isinstance(handler, GreenhouseHandler)


def test_router_lever_unaffected(db):
    """get_handler('lever', db) still returns LeverHandler."""
    from src.operator.router import get_handler
    from src.operator.lever import LeverHandler
    handler = get_handler("lever", db)
    assert handler is not None
    assert isinstance(handler, LeverHandler)


# ---------------------------------------------------------------------------
# schema group
# ---------------------------------------------------------------------------

def test_seek_direct_custom_qa_table_created(db):
    """apply_operator_schema creates seek_direct_custom_qa table."""
    tables = db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='seek_direct_custom_qa'"
    ).fetchone()
    assert tables is not None


def test_seek_direct_custom_qa_insert_and_unique(db):
    """Inserting duplicate (portal, question_hash) raises IntegrityError."""
    q_hash = hashlib.sha256(b"test question").hexdigest()[:16]
    qa_id_1 = str(uuid.uuid4())
    qa_id_2 = str(uuid.uuid4())

    db.execute(
        "INSERT INTO seek_direct_custom_qa (qa_id, portal, question_hash, question_text)"
        " VALUES (?, 'seek_direct', ?, 'test question')",
        (qa_id_1, q_hash),
    )
    db.commit()

    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO seek_direct_custom_qa (qa_id, portal, question_hash, question_text)"
            " VALUES (?, 'seek_direct', ?, 'test question')",
            (qa_id_2, q_hash),
        )
        db.commit()
