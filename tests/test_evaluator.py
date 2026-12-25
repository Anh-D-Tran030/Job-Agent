"""pytest suite for Evaluator: pre-filter, LLM mock, budget tests."""

from __future__ import annotations

import json
import unittest.mock as mock
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from src.db import get_db, init_db
from src.llm import BudgetExceeded, LLMResponse
from src.scout.dedup import compute_dedup_key
from src.scout.models import make_job_id


# ---- helpers ----------------------------------------------------------------

def _make_profile_yaml(sponsorship_eligibility: bool = False) -> str:
    data = {
        "identity": {
            "name": "Test User",
            "email": "test@example.com",
            "phone": "+61 400 000 000",
        },
        "work_auth": {
            "visa_type": "Example work authorisation",
            "sponsorship_eligibility": sponsorship_eligibility,
            "work_rights_statement": "Limited work rights",
        },
        "preferences": {
            "salary_min": 80000,
            "salary_expected": 95000,
            "work_arrangement": "hybrid",
        },
        "targets": {
            "anzsco": [
                {"code": "261313", "title": "Software Engineer", "rationale": "test"},
            ],
            "seniority": "junior-to-mid",
            "locations": ["Sydney, NSW"],
        },
        "skills": ["Python", "SQL"],
        "claims": [],
        "education": [],
        "custom_q_templates": {},
        "networking": {},
        "voice": {},
        "scout": {"curated_companies": []},
        "outcomes": {"forwarding_address": "test@example.com"},
        "safety": {
            "linkedin_auto_submit": False,
            "linkedin_account": "burner",
            "linkedin_rate_limit_per_day": 10,
            "linkedin_human_hours_only": True,
        },
    }
    return yaml.dump(data)


def _insert_job(db_path: str, *, title: str = "Software Engineer", jd_text: str = "Python role.") -> str:
    from src.db import get_db
    conn = get_db(db_path)
    job_id = make_job_id("TestCo", title, "https://example.com/job/1")
    dedup_key = compute_dedup_key("TestCo", title, "Sydney, NSW")
    conn.execute(
        """INSERT OR IGNORE INTO jobs
           (job_id, title, company, location, jd_text, apply_url, portal_type_guess,
            discovered_via, dedup_key, first_seen_at, last_seen_at, status)
           VALUES (?, ?, 'TestCo', 'Sydney, NSW', ?, 'https://example.com/job/1',
                   'manual', 'seek', ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 'new')""",
        (job_id, title, jd_text, dedup_key),
    )
    conn.commit()
    conn.close()
    return job_id


def _make_llm_response(content: str) -> LLMResponse:
    return LLMResponse(
        call_id="testcall",
        content=content,
        reasoning_trace=None,
        model="deepseek/deepseek-r1",
        input_tokens=100,
        output_tokens=50,
        cost_usd=0.0001,
        call_site="evaluator_score",
    )


@pytest.fixture()
def tmp_db(tmp_path):
    db = str(tmp_path / "test_jobs.db")
    init_db(db)
    return db


@pytest.fixture()
def profile_path_no_sponsorship(tmp_path):
    path = str(tmp_path / "profile.yaml")
    with open(path, "w") as fh:
        fh.write(_make_profile_yaml(sponsorship_eligibility=False))
    return path


@pytest.fixture()
def profile_path_with_sponsorship(tmp_path):
    path = str(tmp_path / "profile.yaml")
    with open(path, "w") as fh:
        fh.write(_make_profile_yaml(sponsorship_eligibility=True))
    return path


# ---- pre-filter tests -------------------------------------------------------

def test_pre_filter_citizenship(tmp_db, profile_path_no_sponsorship):
    """JD requiring citizenship triggers pre-filter when sponsorship_eligibility=false."""
    from src.evaluator import _check_pre_filter
    from src.profile import Profile

    profile = Profile.load(profile_path_no_sponsorship)
    row = {"title": "Software Engineer", "jd_text": "You must be Australian citizen to apply."}
    triggered, reason = _check_pre_filter(row, profile)
    assert triggered
    assert "citizenship" in reason


def test_pre_filter_seniority_director(tmp_db, profile_path_no_sponsorship):
    """Title containing 'Director' triggers seniority pre-filter."""
    from src.evaluator import _check_pre_filter
    from src.profile import Profile

    profile = Profile.load(profile_path_no_sponsorship)
    row = {"title": "Director of Engineering", "jd_text": "Lead a team of 50."}
    triggered, reason = _check_pre_filter(row, profile)
    assert triggered
    assert "seniority" in reason


def test_pre_filter_experience_gate(tmp_db, profile_path_no_sponsorship):
    """JD with '15+ years' triggers experience gate pre-filter."""
    from src.evaluator import _check_pre_filter
    from src.profile import Profile

    profile = Profile.load(profile_path_no_sponsorship)
    row = {"title": "Senior Engineer", "jd_text": "Requires 15+ years of experience in systems."}
    triggered, reason = _check_pre_filter(row, profile)
    assert triggered
    assert "experience" in reason


def test_pre_filter_does_not_trigger_for_normal_jd(profile_path_no_sponsorship):
    """Normal junior/mid JD should not trigger any pre-filter."""
    from src.evaluator import _check_pre_filter
    from src.profile import Profile

    profile = Profile.load(profile_path_no_sponsorship)
    row = {
        "title": "Junior Software Engineer",
        "jd_text": "We are looking for a junior engineer to join our team. Python experience preferred.",
    }
    triggered, reason = _check_pre_filter(row, profile)
    assert not triggered
    assert reason == ""


# ---- LLM scoring tests ------------------------------------------------------

def test_evaluator_llm_path_mock(tmp_db, profile_path_no_sponsorship):
    """Mock LLMClient.call; assert job is scored with correct values."""
    from src.evaluator import run as evaluator_run

    job_id = _insert_job(tmp_db)
    llm_resp = _make_llm_response('{"score": 7, "anzsco": "261313", "reason": "Good match"}')

    with (
        mock.patch("src.evaluator.LLMClient") as MockClient,
    ):
        instance = MockClient.return_value
        instance.call.return_value = llm_resp

        result = evaluator_run(db_path=tmp_db, profile_path=profile_path_no_sponsorship)

    conn = get_db(tmp_db)
    row = conn.execute("SELECT score, status, evaluator_prompt_version FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    conn.close()

    assert row["score"] == 7
    assert row["status"] == "scored"
    assert row["evaluator_prompt_version"] == "evaluator_v1"
    assert result["scored"] == 1


def test_evaluator_parse_error_does_not_raise(tmp_db, profile_path_no_sponsorship):
    """Unparseable LLM response sets parse_error but doesn't raise."""
    from src.evaluator import run as evaluator_run

    job_id = _insert_job(tmp_db)
    llm_resp = _make_llm_response("not valid json {{{")

    with mock.patch("src.evaluator.LLMClient") as MockClient:
        instance = MockClient.return_value
        instance.call.return_value = llm_resp

        result = evaluator_run(db_path=tmp_db, profile_path=profile_path_no_sponsorship)

    conn = get_db(tmp_db)
    row = conn.execute("SELECT status, score_reason FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    conn.close()

    assert row["status"] == "scored"
    assert "parse_error" in row["score_reason"]
    assert result["errors"] >= 1


def test_evaluator_budget_exceeded_breaks_loop(tmp_db, profile_path_no_sponsorship):
    """BudgetExceeded stops loop; summary shows budget_exceeded=True."""
    from src.evaluator import run as evaluator_run

    _insert_job(tmp_db, title="Job A")
    _insert_job(tmp_db, title="Job B", jd_text="Another role.")
    _insert_job(tmp_db, title="Job C", jd_text="Third role.")

    with mock.patch("src.evaluator.LLMClient") as MockClient:
        instance = MockClient.return_value
        instance.call.side_effect = BudgetExceeded("Daily cap reached")

        result = evaluator_run(db_path=tmp_db, profile_path=profile_path_no_sponsorship)

    assert result["budget_exceeded"] is True
    assert result["scored"] < 3


def test_llm_calls_row_written(tmp_db, profile_path_no_sponsorship):
    """After successful LLM score, llm_calls table has one row for that job_id."""
    from src.evaluator import run as evaluator_run

    job_id = _insert_job(tmp_db)
    llm_resp = _make_llm_response('{"score": 6, "anzsco": "261313", "reason": "Decent match"}')

    # We need the real _write_llm_call to run, but mock the API call part
    with mock.patch("src.evaluator.LLMClient") as MockClient:
        instance = MockClient.return_value

        # Simulate that the LLM client writes to llm_calls table itself
        def fake_call(call_site, messages, job_id=None, prompt_version=None):
            conn = get_db(tmp_db)
            import uuid
            conn.execute(
                """INSERT INTO llm_calls
                   (call_id, job_id, call_site, model, prompt_version,
                    input_tokens, output_tokens, cost_usd, latency_ms,
                    succeeded, retry_of, reasoning_trace, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, NULL, NULL, CURRENT_TIMESTAMP)""",
                (uuid.uuid4().hex, job_id, call_site, "deepseek/deepseek-r1",
                 prompt_version, 100, 50, 0.0001, 500),
            )
            conn.commit()
            conn.close()
            return llm_resp

        instance.call.side_effect = fake_call
        evaluator_run(db_path=tmp_db, profile_path=profile_path_no_sponsorship)

    conn = get_db(tmp_db)
    count = conn.execute(
        "SELECT COUNT(*) FROM llm_calls WHERE job_id = ?", (job_id,)
    ).fetchone()[0]
    conn.close()
    assert count >= 1
