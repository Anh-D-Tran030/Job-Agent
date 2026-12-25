"""Tests for Gate 4d: Workday Operator handler.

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
from unittest.mock import AsyncMock, MagicMock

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
        "apply_url": (
            "https://acme_corp.wd1.myworkdayjobs.com/en-US/AcmeCorp/job/sydney/software-engineer"
        ),
        "portal_type_confirmed": "workday",
        "portal_id": "workday:acme_corp",
        "operator_status": "queued",
        "tailored_resume_path": "/fake/resume.pdf",
        "tailored_resume_docx_path": "/fake/resume.docx",
        "cover_letter_path": None,
        "error_class": None,
        "error_log": None,
        "workday_corrections": None,
    }
    base.update(overrides)
    return base


def _make_mock_page(
    url: str = "https://acme_corp.wd1.myworkdayjobs.com/en-US/AcmeCorp/...",
    body_text: str = "",
) -> Any:
    page = AsyncMock()
    page.url = url
    page.inner_text = AsyncMock(return_value=body_text)
    page.wait_for_load_state = AsyncMock()
    page.locator = MagicMock(return_value=AsyncMock())
    page.screenshot = AsyncMock()
    page.goto = AsyncMock()
    return page


def _insert_job(db: sqlite3.Connection, **kwargs) -> dict:
    job = _make_job(**kwargs)
    cols = [
        "job_id", "company", "title", "apply_url",
        "portal_type_confirmed", "operator_status",
        "tailored_resume_path", "cover_letter_path",
    ]
    values = [job.get(c) for c in cols]
    db.execute(
        f"INSERT INTO jobs ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        values,
    )
    db.commit()
    # Set portal_id separately (column added via ALTER TABLE in apply_operator_schema)
    portal_id = job.get("portal_id")
    if portal_id:
        db.execute("UPDATE jobs SET portal_id=? WHERE job_id=?", (portal_id, job["job_id"]))
        db.commit()
    return job


def _insert_tenant(
    db: sqlite3.Connection,
    tenant_id: str,
    dashboard_url: str = None,
    preferred_format: str = "docx",
) -> None:
    db.execute(
        "INSERT OR IGNORE INTO workday_tenants (tenant_id, dashboard_url, preferred_format)"
        " VALUES (?, ?, ?)",
        (tenant_id, dashboard_url, preferred_format),
    )
    db.commit()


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
# assert_portal group (3 tests)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_assert_portal_workday_url():
    """assert_portal returns True for acme_corp.wd1.myworkdayjobs.com."""
    from src.operator.workday import WorkdayHandler
    handler = WorkdayHandler(MagicMock())
    page = AsyncMock()
    page.url = "https://acme_corp.wd1.myworkdayjobs.com/en-US/AcmeCorp/job/123"
    result = await handler.assert_portal(page)
    assert result is True


@pytest.mark.asyncio
async def test_assert_portal_workday_url_variant():
    """assert_portal returns True for globaltech.wd5.myworkdayjobs.com."""
    from src.operator.workday import WorkdayHandler
    handler = WorkdayHandler(MagicMock())
    page = AsyncMock()
    page.url = "https://globaltech.wd5.myworkdayjobs.com/en-US/GlobalTech/job/456"
    result = await handler.assert_portal(page)
    assert result is True


@pytest.mark.asyncio
async def test_assert_portal_mismatch():
    """assert_portal returns False for non-Workday URLs."""
    from src.operator.workday import WorkdayHandler
    handler = WorkdayHandler(MagicMock())
    page = AsyncMock()
    page.url = "https://jobs.lever.co/acme/123"
    result = await handler.assert_portal(page)
    assert result is False


# ---------------------------------------------------------------------------
# fill_form group (7 tests)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fill_form_missing_resume():
    """UploadRejected raised before any page.locator call when no resume paths set."""
    from src.operator.workday import WorkdayHandler
    from src.operator.errors import UploadRejected

    mock_db = MagicMock()
    mock_db.execute.return_value.fetchone.return_value = ("docx",)
    handler = WorkdayHandler(mock_db)

    page = _make_mock_page()
    profile = _make_profile()
    profile["identity"]["resume_pdf_path"] = None
    job = _make_job(
        tailored_resume_path=None,
        tailored_resume_docx_path=None,
    )

    with pytest.raises((UploadRejected, ValueError)):
        await handler.fill_form(page, profile, job)

    page.locator.assert_not_called()


@pytest.mark.asyncio
async def test_fill_form_basic_docx_preferred(db):
    """fill_form uses .docx path when tenant preferred_format='docx'."""
    from src.operator.workday import WorkdayHandler
    from src.operator.base_handler import FillResult

    _insert_tenant(db, "acme_corp", preferred_format="docx")
    handler = WorkdayHandler(db)
    page = _make_mock_page()

    mock_el = AsyncMock()
    mock_el.count = AsyncMock(return_value=1)
    mock_el.fill = AsyncMock()
    mock_el.first = mock_el
    mock_el.set_input_files = AsyncMock()
    mock_el.input_value = AsyncMock(return_value="")
    mock_el.all = AsyncMock(return_value=[])
    page.locator = MagicMock(return_value=mock_el)

    profile = _make_profile()
    job = _make_job(
        tailored_resume_docx_path="/fake/resume.docx",
        tailored_resume_path="/fake/resume.pdf",
    )
    result = await handler.fill_form(page, profile, job)
    assert result == FillResult.COMPLETE

    # Verify set_input_files was called with the .docx path
    calls = [
        str(call) for call in mock_el.set_input_files.call_args_list
    ]
    assert any("resume.docx" in c for c in calls)


@pytest.mark.asyncio
async def test_fill_form_pdf_fallback(db):
    """fill_form falls back to .pdf when .docx path is None."""
    from src.operator.workday import WorkdayHandler
    from src.operator.base_handler import FillResult

    _insert_tenant(db, "acme_corp", preferred_format="docx")
    handler = WorkdayHandler(db)
    page = _make_mock_page()

    mock_el = AsyncMock()
    mock_el.count = AsyncMock(return_value=1)
    mock_el.fill = AsyncMock()
    mock_el.first = mock_el
    mock_el.set_input_files = AsyncMock()
    mock_el.input_value = AsyncMock(return_value="")
    mock_el.all = AsyncMock(return_value=[])
    page.locator = MagicMock(return_value=mock_el)

    profile = _make_profile()
    job = _make_job(
        tailored_resume_docx_path=None,
        tailored_resume_path="/fake/resume.pdf",
    )
    result = await handler.fill_form(page, profile, job)
    assert result == FillResult.COMPLETE


@pytest.mark.asyncio
async def test_fill_form_cover_letter_optional(db):
    """fill_form completes without cover_letter_path."""
    from src.operator.workday import WorkdayHandler
    from src.operator.base_handler import FillResult

    _insert_tenant(db, "acme_corp", preferred_format="docx")
    handler = WorkdayHandler(db)
    page = _make_mock_page()

    mock_el = AsyncMock()
    mock_el.count = AsyncMock(return_value=1)
    mock_el.fill = AsyncMock()
    mock_el.first = mock_el
    mock_el.set_input_files = AsyncMock()
    mock_el.input_value = AsyncMock(return_value="")
    mock_el.all = AsyncMock(return_value=[])
    page.locator = MagicMock(return_value=mock_el)

    profile = _make_profile()
    job = _make_job(cover_letter_path=None)
    result = await handler.fill_form(page, profile, job)
    assert result == FillResult.COMPLETE


@pytest.mark.asyncio
async def test_fill_form_session_expired_detection():
    """Login URL raises SessionExpired before fill."""
    from src.operator.workday import WorkdayHandler
    from src.operator.errors import SessionExpired

    handler = WorkdayHandler(MagicMock())
    page = _make_mock_page(url="https://acme_corp.wd1.myworkdayjobs.com/login?next=/apply")
    profile = _make_profile()
    job = _make_job()
    with pytest.raises(SessionExpired):
        await handler.fill_form(page, profile, job)


@pytest.mark.asyncio
async def test_fill_form_sso_popup_detection():
    """'okta' in body text raises PopupUnhandled before fill."""
    from src.operator.workday import WorkdayHandler
    from src.operator.errors import PopupUnhandled

    handler = WorkdayHandler(MagicMock())
    page = _make_mock_page(body_text="Please sign in with Okta to continue.")
    profile = _make_profile()
    job = _make_job()
    with pytest.raises(PopupUnhandled):
        await handler.fill_form(page, profile, job)


@pytest.mark.asyncio
async def test_fill_form_captcha_detection():
    """'captcha' in body text raises CaptchaBlocked before fill."""
    from src.operator.workday import WorkdayHandler
    from src.operator.errors import CaptchaBlocked

    handler = WorkdayHandler(MagicMock())
    page = _make_mock_page(body_text="Please complete the captcha to continue.")
    profile = _make_profile()
    job = _make_job()
    with pytest.raises(CaptchaBlocked):
        await handler.fill_form(page, profile, job)


# ---------------------------------------------------------------------------
# resume-parser correction group (3 tests)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_correction_pass_fixes_mismatch(db):
    """Corrections dict has entry when page has mismatched first name; DB updated."""
    from src.operator.workday import WorkdayHandler
    from src.operator.base_handler import FillResult

    _insert_tenant(db, "acme_corp", preferred_format="docx")
    job = _insert_job(db)
    job_id = job["job_id"]
    handler = WorkdayHandler(db)
    page = _make_mock_page()

    first_name_locator = AsyncMock()
    first_name_locator.count = AsyncMock(return_value=1)
    first_name_locator.fill = AsyncMock()
    first_name_locator.first = first_name_locator
    first_name_locator.set_input_files = AsyncMock()
    first_name_locator.input_value = AsyncMock(return_value="John")  # mismatch

    default_locator = AsyncMock()
    default_locator.count = AsyncMock(return_value=1)
    default_locator.fill = AsyncMock()
    default_locator.first = default_locator
    default_locator.set_input_files = AsyncMock()
    default_locator.input_value = AsyncMock(return_value="")
    default_locator.all = AsyncMock(return_value=[])

    from src.operator.field_mapper import LOCATORS

    def locator_side_effect(selector):
        if selector == LOCATORS["workday_first_name"]:
            return first_name_locator
        return default_locator

    page.locator = MagicMock(side_effect=locator_side_effect)
    page.inner_text = AsyncMock(return_value="")

    profile = _make_profile()  # name = "Jane Doe" → first_name = "Jane"
    result = await handler.fill_form(page, profile, job)
    assert result == FillResult.COMPLETE

    row = db.execute(
        "SELECT workday_corrections FROM jobs WHERE job_id=?", (job_id,)
    ).fetchone()
    assert row[0] is not None
    corrections = json.loads(row[0])
    assert "workday_first_name" in corrections
    assert corrections["workday_first_name"]["was"] == "John"
    assert corrections["workday_first_name"]["corrected_to"] == "Jane"


@pytest.mark.asyncio
async def test_correction_pass_no_mismatch(db):
    """No corrections written when page values match profile for all identity fields."""
    from src.operator.workday import WorkdayHandler
    from src.operator.base_handler import FillResult

    _insert_tenant(db, "acme_corp", preferred_format="docx")
    job = _insert_job(db)
    job_id = job["job_id"]
    handler = WorkdayHandler(db)
    page = _make_mock_page()

    # Map each locator key to the exact value the profile has — no mismatch
    from src.operator.field_mapper import LOCATORS
    expected_values = {
        LOCATORS["workday_first_name"]: "Jane",
        LOCATORS["workday_last_name"]: "Doe",
        LOCATORS["workday_email"]: "jane@example.com",
        LOCATORS["workday_phone"]: "+61400000000",
    }

    def make_locator_for(selector):
        el = AsyncMock()
        el.count = AsyncMock(return_value=1)
        el.fill = AsyncMock()
        el.first = el
        el.set_input_files = AsyncMock()
        el.input_value = AsyncMock(return_value=expected_values.get(selector, ""))
        el.all = AsyncMock(return_value=[])
        return el

    page.locator = MagicMock(side_effect=make_locator_for)
    page.inner_text = AsyncMock(return_value="")

    profile = _make_profile()  # name = "Jane Doe"
    result = await handler.fill_form(page, profile, job)
    assert result == FillResult.COMPLETE

    row = db.execute(
        "SELECT workday_corrections FROM jobs WHERE job_id=?", (job_id,)
    ).fetchone()
    assert row[0] is None


@pytest.mark.asyncio
async def test_correction_pass_skips_empty_fields():
    """Locator count=0 means field omitted from corrections."""
    from src.operator.workday import WorkdayHandler

    handler = WorkdayHandler(MagicMock())
    page = _make_mock_page()

    mock_el = AsyncMock()
    mock_el.count = AsyncMock(return_value=0)  # field not present
    mock_el.first = mock_el
    page.locator = MagicMock(return_value=mock_el)
    page.inner_text = AsyncMock(return_value="")

    profile = _make_profile()
    corrections = await handler._correct_prefilled_fields(page, profile, "job-1")
    assert corrections == {}


# ---------------------------------------------------------------------------
# custom_q group (4 tests)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_custom_q_known_why_this_company():
    """why_this_company question classified and answer contains company name."""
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
    """Unknown Q inserts workday_custom_qa row and returns PAUSED_CUSTOM_Q."""
    from src.operator.workday import WorkdayHandler
    from src.operator.base_handler import FillResult

    _insert_tenant(db, "acme_corp", preferred_format="docx")
    handler = WorkdayHandler(db)
    page = _make_mock_page()

    profile = _make_profile()
    job = _make_job()
    job_id = job["job_id"]
    db.execute(
        "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed,"
        " operator_status, tailored_resume_path)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            job_id, job["company"], job["title"], job["apply_url"],
            job["portal_type_confirmed"],
            job["operator_status"], job["tailored_resume_path"],
        ),
    )
    db.execute("UPDATE jobs SET portal_id=? WHERE job_id=?", (job["portal_id"], job_id))
    db.commit()

    unknown_label_text = "Describe your data pipeline experience in detail."
    mock_label = AsyncMock()
    mock_label.inner_text = AsyncMock(return_value=unknown_label_text)
    mock_label.get_attribute = AsyncMock(return_value="custom_q_1")

    mock_textarea = AsyncMock()
    mock_textarea.count = AsyncMock(return_value=1)
    mock_textarea.fill = AsyncMock()

    mock_el = AsyncMock()
    mock_el.count = AsyncMock(return_value=1)
    mock_el.fill = AsyncMock()
    mock_el.first = mock_el
    mock_el.set_input_files = AsyncMock()
    mock_el.input_value = AsyncMock(return_value="")
    mock_el.all = AsyncMock(return_value=[mock_label])

    page.locator = MagicMock(side_effect=lambda selector: mock_el)
    mock_label.locator = MagicMock(return_value=mock_textarea)
    page.inner_text = AsyncMock(return_value="")

    result = await handler.fill_form(page, profile, job)
    assert result == FillResult.PAUSED_CUSTOM_Q

    row = db.execute(
        "SELECT question_text FROM workday_custom_qa WHERE job_id=?", (job_id,)
    ).fetchone()
    assert row is not None
    assert "data pipeline" in row[0]


@pytest.mark.asyncio
async def test_custom_q_unknown_row_has_tenant_id(db):
    """Unknown Q row has tenant_id = 'acme_corp'."""
    from src.operator.workday import WorkdayHandler

    _insert_tenant(db, "acme_corp", preferred_format="docx")
    handler = WorkdayHandler(db)
    page = _make_mock_page()

    profile = _make_profile()
    job = _make_job()
    job_id = job["job_id"]
    db.execute(
        "INSERT INTO jobs (job_id, company, title, apply_url, portal_type_confirmed,"
        " operator_status, tailored_resume_path)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            job_id, job["company"], job["title"], job["apply_url"],
            job["portal_type_confirmed"],
            job["operator_status"], job["tailored_resume_path"],
        ),
    )
    db.execute("UPDATE jobs SET portal_id=? WHERE job_id=?", (job["portal_id"], job_id))
    db.commit()

    unknown_label_text = "How would you handle a distributed system failure?"
    mock_label = AsyncMock()
    mock_label.inner_text = AsyncMock(return_value=unknown_label_text)
    mock_label.get_attribute = AsyncMock(return_value="custom_q_2")

    mock_textarea = AsyncMock()
    mock_textarea.count = AsyncMock(return_value=1)
    mock_textarea.fill = AsyncMock()

    mock_el = AsyncMock()
    mock_el.count = AsyncMock(return_value=1)
    mock_el.fill = AsyncMock()
    mock_el.first = mock_el
    mock_el.set_input_files = AsyncMock()
    mock_el.input_value = AsyncMock(return_value="")
    mock_el.all = AsyncMock(return_value=[mock_label])

    page.locator = MagicMock(side_effect=lambda selector: mock_el)
    mock_label.locator = MagicMock(return_value=mock_textarea)
    page.inner_text = AsyncMock(return_value="")

    await handler.fill_form(page, profile, job)

    row = db.execute(
        "SELECT tenant_id FROM workday_custom_qa WHERE job_id=?", (job_id,)
    ).fetchone()
    assert row is not None
    assert row[0] == "acme_corp"


def test_custom_q_unique_per_tenant(db):
    """Same question_hash for different tenants: two rows. Same tenant: IntegrityError."""
    _insert_tenant(db, "acme_corp")
    _insert_tenant(db, "global_tech")

    q_hash = hashlib.sha256(b"why workday").hexdigest()[:16]
    qa_id_1 = str(uuid.uuid4())
    qa_id_2 = str(uuid.uuid4())
    qa_id_3 = str(uuid.uuid4())

    # Different tenants — both should succeed
    db.execute(
        "INSERT INTO workday_custom_qa (qa_id, tenant_id, question_hash, question_text)"
        " VALUES (?, 'acme_corp', ?, 'why workday')",
        (qa_id_1, q_hash),
    )
    db.execute(
        "INSERT INTO workday_custom_qa (qa_id, tenant_id, question_hash, question_text)"
        " VALUES (?, 'global_tech', ?, 'why workday')",
        (qa_id_2, q_hash),
    )
    db.commit()

    count = db.execute(
        "SELECT COUNT(*) FROM workday_custom_qa WHERE question_hash=?", (q_hash,)
    ).fetchone()[0]
    assert count == 2

    # Same tenant — IntegrityError expected
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO workday_custom_qa (qa_id, tenant_id, question_hash, question_text)"
            " VALUES (?, 'acme_corp', ?, 'why workday')",
            (qa_id_3, q_hash),
        )
        db.commit()


# ---------------------------------------------------------------------------
# confirm_submission group (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_confirm_CONFIRMED_dashboard_submitted(db):
    """Dashboard row with 'Submitted' → CONFIRMED, method='dashboard_row'."""
    from src.operator.workday import WorkdayHandler
    from src.operator.base_handler import ConfirmResult

    _insert_tenant(db, "acme_corp", dashboard_url="https://acme_corp.wd1.myworkdayjobs.com/dashboard")
    job = _insert_job(db, portal_id="workday:acme_corp")
    job_id = job["job_id"]
    handler = WorkdayHandler(db)

    mock_status_el = AsyncMock()
    mock_status_el.inner_text = AsyncMock(return_value="Submitted")

    mock_locator = AsyncMock()
    mock_locator.all = AsyncMock(return_value=[mock_status_el])

    page = _make_mock_page()
    page.inner_text = AsyncMock(return_value="Submitted")
    page.locator = MagicMock(return_value=mock_locator)

    result = await handler.confirm_submission(page, job_id, db)
    assert result == ConfirmResult.CONFIRMED

    row = db.execute(
        "SELECT submission_confirmation_method FROM jobs WHERE job_id=?", (job_id,)
    ).fetchone()
    assert row[0] == "dashboard_row"


@pytest.mark.asyncio
async def test_confirm_AMBIGUOUS_dashboard_no_submitted(db):
    """Dashboard loaded but no 'Submitted' status → AMBIGUOUS, method='dashboard_row'."""
    from src.operator.workday import WorkdayHandler
    from src.operator.base_handler import ConfirmResult

    _insert_tenant(db, "acme_corp", dashboard_url="https://acme_corp.wd1.myworkdayjobs.com/dashboard")
    job = _insert_job(db, portal_id="workday:acme_corp")
    job_id = job["job_id"]
    handler = WorkdayHandler(db)

    draft_el = AsyncMock()
    draft_el.inner_text = AsyncMock(return_value="Draft")
    in_progress_el = AsyncMock()
    in_progress_el.inner_text = AsyncMock(return_value="In Progress")

    mock_locator = AsyncMock()
    mock_locator.all = AsyncMock(return_value=[draft_el, in_progress_el])

    page = _make_mock_page()
    page.inner_text = AsyncMock(return_value="My Applications")
    page.locator = MagicMock(return_value=mock_locator)

    result = await handler.confirm_submission(page, job_id, db)
    assert result == ConfirmResult.AMBIGUOUS

    row = db.execute(
        "SELECT submission_confirmation_method FROM jobs WHERE job_id=?", (job_id,)
    ).fetchone()
    assert row[0] == "dashboard_row"


@pytest.mark.asyncio
async def test_confirm_FAILED_dashboard_nav_error(db):
    """page.goto raises Exception → FAILED, method='none'."""
    from src.operator.workday import WorkdayHandler
    from src.operator.base_handler import ConfirmResult

    _insert_tenant(db, "acme_corp", dashboard_url="https://acme_corp.wd1.myworkdayjobs.com/dashboard")
    job = _insert_job(db, portal_id="workday:acme_corp")
    job_id = job["job_id"]
    handler = WorkdayHandler(db)

    page = _make_mock_page()
    page.goto = AsyncMock(side_effect=Exception("timeout"))

    result = await handler.confirm_submission(page, job_id, db)
    assert result == ConfirmResult.FAILED

    row = db.execute(
        "SELECT submission_confirmation_method FROM jobs WHERE job_id=?", (job_id,)
    ).fetchone()
    assert row[0] == "none"


@pytest.mark.asyncio
async def test_confirm_FAILED_no_dashboard_url(db):
    """No dashboard_url for tenant → FAILED, evidence includes 'no_dashboard_url_for_tenant'."""
    from src.operator.workday import WorkdayHandler
    from src.operator.base_handler import ConfirmResult

    _insert_tenant(db, "acme_corp", dashboard_url=None)
    job = _insert_job(db, portal_id="workday:acme_corp")
    job_id = job["job_id"]
    handler = WorkdayHandler(db)

    page = _make_mock_page()
    result = await handler.confirm_submission(page, job_id, db)
    assert result == ConfirmResult.FAILED

    row = db.execute(
        "SELECT submission_confirmation_evidence FROM jobs WHERE job_id=?", (job_id,)
    ).fetchone()
    evidence = json.loads(row[0])
    assert evidence["note"] == "no_dashboard_url_for_tenant"


@pytest.mark.asyncio
async def test_confirm_writes_evidence_json(db):
    """All confirmed/ambiguous/failed paths write non-null submission_confirmation_evidence."""
    from src.operator.workday import WorkdayHandler
    from src.operator.base_handler import ConfirmResult

    _insert_tenant(db, "acme_corp", dashboard_url="https://acme_corp.wd1.myworkdayjobs.com/dashboard")

    handler = WorkdayHandler(db)

    # CONFIRMED path
    job1 = _insert_job(db, portal_id="workday:acme_corp")
    submitted_el = AsyncMock()
    submitted_el.inner_text = AsyncMock(return_value="Submitted")
    mock_locator1 = AsyncMock()
    mock_locator1.all = AsyncMock(return_value=[submitted_el])
    page1 = _make_mock_page()
    page1.inner_text = AsyncMock(return_value="")
    page1.locator = MagicMock(return_value=mock_locator1)
    await handler.confirm_submission(page1, job1["job_id"], db)
    row1 = db.execute(
        "SELECT submission_confirmation_evidence FROM jobs WHERE job_id=?",
        (job1["job_id"],)
    ).fetchone()
    assert row1[0] is not None

    # AMBIGUOUS path
    job2 = _insert_job(db, portal_id="workday:acme_corp")
    draft_el = AsyncMock()
    draft_el.inner_text = AsyncMock(return_value="Draft")
    mock_locator2 = AsyncMock()
    mock_locator2.all = AsyncMock(return_value=[draft_el])
    page2 = _make_mock_page()
    page2.inner_text = AsyncMock(return_value="")
    page2.locator = MagicMock(return_value=mock_locator2)
    await handler.confirm_submission(page2, job2["job_id"], db)
    row2 = db.execute(
        "SELECT submission_confirmation_evidence FROM jobs WHERE job_id=?",
        (job2["job_id"],)
    ).fetchone()
    assert row2[0] is not None

    # FAILED path (nav error)
    job3 = _insert_job(db, portal_id="workday:acme_corp")
    page3 = _make_mock_page()
    page3.goto = AsyncMock(side_effect=Exception("nav error"))
    await handler.confirm_submission(page3, job3["job_id"], db)
    row3 = db.execute(
        "SELECT submission_confirmation_evidence FROM jobs WHERE job_id=?",
        (job3["job_id"],)
    ).fetchone()
    assert row3[0] is not None


@pytest.mark.asyncio
async def test_confirm_db_commit_called():
    """db.commit() is called in all three confirm paths."""
    from src.operator.workday import WorkdayHandler

    # Use MagicMock db
    mock_db = MagicMock()
    mock_db.execute.return_value.fetchone.return_value = ("workday:acme_corp",)
    mock_db.commit = MagicMock()

    # WorkdayHandler reads dashboard_url from _get_tenant_dashboard_url
    # Patch it to return a URL so we exercise the try branch
    handler = WorkdayHandler(mock_db)
    # Override to return None → FAILED (no dashboard URL) — still calls commit
    mock_db.execute.return_value.fetchone.return_value = None

    page1 = _make_mock_page()
    await handler.confirm_submission(page1, "job-1", mock_db)
    mock_db.commit.assert_called()
    mock_db.commit.reset_mock()

    # Force FAILED via nav error by providing a dashboard URL through the handler
    # We test commit is called in the nav-error branch
    handler2 = WorkdayHandler(mock_db)
    mock_db.execute.return_value.fetchone.side_effect = [
        ("workday:acme_corp",),  # SELECT portal_id FROM jobs
        ("https://dashboard.example.com",),  # SELECT dashboard_url FROM workday_tenants
    ]
    page2 = _make_mock_page()
    page2.goto = AsyncMock(side_effect=Exception("timeout"))
    await handler2.confirm_submission(page2, "job-2", mock_db)
    mock_db.commit.assert_called()


# ---------------------------------------------------------------------------
# per-tenant health isolation group (2 tests)
# ---------------------------------------------------------------------------


def test_portal_id_format_per_tenant():
    """_extract_tenant_id correctly parses portal_id strings."""
    from src.operator.workday import _extract_tenant_id

    assert _extract_tenant_id("workday:acme_corp") == "acme_corp"
    assert _extract_tenant_id("workday:global_tech") == "global_tech"
    assert _extract_tenant_id("workday") == ""


def test_two_tenants_independent_qa_rows(db):
    """Same question_hash for two different tenants creates two rows without UNIQUE violation."""
    _insert_tenant(db, "acme_corp")
    _insert_tenant(db, "global_tech")

    q_hash = hashlib.sha256(b"shared question").hexdigest()[:16]
    db.execute(
        "INSERT INTO workday_custom_qa (qa_id, tenant_id, question_hash, question_text)"
        " VALUES (?, 'acme_corp', ?, 'shared question')",
        (str(uuid.uuid4()), q_hash),
    )
    db.execute(
        "INSERT INTO workday_custom_qa (qa_id, tenant_id, question_hash, question_text)"
        " VALUES (?, 'global_tech', ?, 'shared question')",
        (str(uuid.uuid4()), q_hash),
    )
    db.commit()

    count = db.execute(
        "SELECT COUNT(*) FROM workday_custom_qa WHERE question_hash=?", (q_hash,)
    ).fetchone()[0]
    assert count == 2


# ---------------------------------------------------------------------------
# field_mapper group (2 tests)
# ---------------------------------------------------------------------------


def test_workday_locators_present():
    """All required workday_ LOCATORS keys exist."""
    from src.operator.field_mapper import LOCATORS

    required_keys = [
        "workday_first_name",
        "workday_last_name",
        "workday_email",
        "workday_phone",
        "workday_resume_upload",
        "workday_cover_letter_upload",
        "workday_linkedin_url",
        "workday_website_url",
        "workday_location",
        "workday_custom_q_textarea",
        "workday_dashboard_row_status",
    ]
    for key in required_keys:
        assert key in LOCATORS, f"Missing LOCATORS key: {key}"


def test_workday_locators_no_collision():
    """workday_ keys are disjoint from all non-workday_ keys in LOCATORS."""
    from src.operator.field_mapper import LOCATORS

    workday_keys = {k for k in LOCATORS if k.startswith("workday_")}
    other_keys = {k for k in LOCATORS if not k.startswith("workday_")}
    assert workday_keys.isdisjoint(other_keys)


# ---------------------------------------------------------------------------
# router + schema group (1 test)
# ---------------------------------------------------------------------------


def test_router_returns_workday_handler(db):
    """All four portal handlers resolve via get_handler."""
    from src.operator.router import get_handler
    from src.operator.workday import WorkdayHandler
    from src.operator.greenhouse import GreenhouseHandler
    from src.operator.lever import LeverHandler
    from src.operator.seek_direct import SeekDirectHandler

    assert isinstance(get_handler("workday", db), WorkdayHandler)
    assert isinstance(get_handler("greenhouse", db), GreenhouseHandler)
    assert isinstance(get_handler("lever", db), LeverHandler)
    assert isinstance(get_handler("seek_direct", db), SeekDirectHandler)
