"""Tests for Gate 6 — Connection-Finder module.

Groups:
  A (1-7): verifier — no DB, no LLM
  B (1-4): ranker — mock LLMClient
  C (1-2): connections DAO
  D (1-2): dashboard DAO
  E (1-2): orchestrator run()
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from unittest import mock

import pytest
import yaml

from src.db import init_db, get_db
from src.connections.verifier import verify_draft, VerifierResult
from src.connections.ranker import (
    rank_personas,
    RankedPersona,
    ConnectionRankingError,
    PERSONA_DESCRIPTIONS,
)
from src.connections import dao as connections_dao
from src.dashboard.dao import get_jobs_with_connections, get_connection_drafts
from src.llm import LLMResponse


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _seed_db(tmp_path: Path) -> str:
    db = str(tmp_path / "test.db")
    init_db(db)
    return db


def _insert_job(
    db_path: str,
    job_id: str,
    title: str = "Software Engineer",
    company: str = "Acme Corp",
    jd_text: str = "We build tools. Python and SQL required.",
    connections_path: str | None = None,
) -> None:
    conn = get_db(db_path)
    conn.execute(
        """INSERT INTO jobs (job_id, title, company, jd_text, connections_path)
           VALUES (?, ?, ?, ?, ?)""",
        (job_id, title, company, jd_text, connections_path),
    )
    conn.commit()
    conn.close()


def _make_profile_yaml(tmp_path: Path) -> str:
    data = {
        "identity": {
            "name": "Alex Smith",
            "email": "alex@example.com",
            "phone": "+61 412 345 678",
            "address": "Sydney, NSW",
            "linkedin": "https://linkedin.com/in/alexsmith",
            "github": "https://github.com/alexsmith",
            "portfolio_urls": [],
        },
        "work_auth": {"status": "citizen", "visa_type": None, "sponsorship_needed": False},
        "preferences": {
            "salary_min": 120000,
            "salary_expected": 130000,
            "work_arrangement": "hybrid",
            "locations": ["Sydney"],
        },
        "targets": {
            "roles": ["Software Engineer"],
            "seniority": "mid",
            "anzsco": [
                {"code": "261313", "title": "Software Engineer", "rationale": "Core role"}
            ],
        },
        "skills": ["python", "sql", "spark"],
        "claims": [
            {
                "claim_id": "c1",
                "verb": "built",
                "object": "data pipelines",
                "role": "Engineer",
                "company": "PrevCo",
                "dates": "2022-2024",
                "skills": ["python"],
                "quantifiers": [],
            }
        ],
        "education": [
            {"degree": "BSc Computer Science", "institution": "University of Sydney", "year": 2020}
        ],
        "custom_q_templates": {"why_this_company": "I admire your mission."},
        "networking": {
            "alumni_of": ["University of Sydney"],
            "signature": "Best, Alex Smith",
            "skills": ["python", "sql"],
        },
        "voice": {"samples": [], "signature": "Best, Alex Smith"},
        "scout": {"sources": ["linkedin"], "keywords": ["software engineer"]},
        "outcomes": {"track_ghosted_after_days": 30},
        "safety": {"block_companies": [], "linkedin_auto_submit": False},
    }
    p = tmp_path / "profile.yaml"
    p.write_text(yaml.dump(data), encoding="utf-8")
    return str(p)


def _llm_response(content: str) -> LLMResponse:
    return LLMResponse(
        call_id="test-call-id",
        content=content,
        reasoning_trace=None,
        model="deepseek/deepseek-chat",
        input_tokens=10,
        output_tokens=20,
        cost_usd=0.0,
        call_site="connection_ranking",
    )


def _valid_ranking_json() -> str:
    return json.dumps({
        "ranked_personas": [
            {"persona": "hiring_manager", "rank": 1, "reason": "Direct authority"},
            {"persona": "direct_tech_lead", "rank": 2, "reason": "Tech stack match"},
            {"persona": "inhouse_recruiter", "rank": 3, "reason": "Active hiring"},
        ]
    })


def _make_text(word_count: int, include_company: bool = True, include_slop: bool = False) -> str:
    """Build a draft text with a specific word count."""
    filler = "engineering data pipelines"
    company_ref = "Acme Corp" if include_company else "other things"
    slop_word = "leverage" if include_slop else "use"
    words = f"I would like to connect with you about the {company_ref} team. "
    words += f"I {slop_word} my experience in "
    words += " ".join(["software"] * (word_count - 15))
    words += f" to build great products and collaborate effectively with the team."
    actual = words.split()
    # Trim or pad to exactly word_count
    if len(actual) > word_count:
        actual = actual[:word_count]
    elif len(actual) < word_count:
        actual += ["work"] * (word_count - len(actual))
    return " ".join(actual)


# ---------------------------------------------------------------------------
# Group A — Verifier (no DB, no LLM)
# ---------------------------------------------------------------------------

def test_a1_verifier_length_too_short():
    """50-word text should produce length_violation."""
    text = " ".join(["word"] * 50) + " Acme Corp"
    result = verify_draft(text, "Acme", "Acme Corp builds tools", ["python"], [])
    assert "length_violation" in result.violations
    assert result.verified is False


def test_a2_verifier_length_too_long():
    """130-word text should produce length_violation."""
    text = "Acme Corp " + " ".join(["word"] * 130)
    result = verify_draft(text, "Acme", "Acme Corp builds tools", ["python"], [])
    assert "length_violation" in result.violations
    assert result.verified is False


def test_a3_verifier_length_ok():
    """95-word text with valid company reference and no bad skills should be verified=True."""
    base = "Acme Corp is a great place. I have experience in "
    filler = " ".join(["software"] * 80)
    text = (base + filler).split()[:95]
    text = " ".join(text)
    # Ensure exactly 95 words
    words = text.split()
    assert 80 <= len(words) <= 120
    result = verify_draft(text, "Acme", "Acme Corp tools", ["python"], [])
    assert result.verified is True
    assert result.violations == []


def test_a4_verifier_named_entity_missing():
    """Text with no company token or capitalized entity should get named_entity_missing."""
    # Build 95-word text with no reference to company
    text = " ".join(["the", "candidate", "has", "skills", "in", "engineering"] * 16)[:95].rsplit(" ", 1)[0]
    # Make sure word count is right
    text_words = ("the candidate has skills in engineering " * 20).split()[:95]
    text = " ".join(text_words)
    result = verify_draft(text, "SpecificCompanyXYZ", "No named entities here at all", [], [])
    assert "named_entity_missing" in result.violations


def test_a5_verifier_skill_outside_profile():
    """Text mentioning 'kubernetes' when profile_skills=['python'] should get skill_outside_profile."""
    base_words = ["I", "work", "with", "kubernetes", "at"] + ["Acme"] + ["Corp"] + ["for"] * 88
    text = " ".join(base_words[:95])
    result = verify_draft(text, "Acme", "Acme Corp things", ["python"], [])
    assert "skill_outside_profile" in result.violations


def test_a6_verifier_slop_detected():
    """Text containing 'leverage' should get slop_detected."""
    base = "I would leverage my experience at Acme Corp to build great things. "
    words = (base * 10).split()[:95]
    text = " ".join(words)
    result = verify_draft(text, "Acme", "Acme Corp tools", ["python"], [])
    assert "slop_detected" in result.violations


def test_a7_verifier_multiple_violations():
    """50-word text containing 'synergy' should have both length_violation and slop_detected."""
    text = "synergy " + " ".join(["word"] * 49)
    result = verify_draft(text, "Acme", "Acme Corp tools", ["python"], [])
    assert "length_violation" in result.violations
    assert "slop_detected" in result.violations
    assert result.verified is False


# ---------------------------------------------------------------------------
# Group B — Ranker (mock LLMClient)
# ---------------------------------------------------------------------------

def _make_job_dict(
    job_id: str = "job-001",
    title: str = "Software Engineer",
    company: str = "Acme Corp",
    jd_text: str = "We build data pipelines with Python and SQL.",
):
    return {
        "job_id": job_id,
        "title": title,
        "company": company,
        "jd_text": jd_text,
        "connections_path": None,
    }


def _make_profile_data(alumni_of: list[str] | None = None) -> dict:
    return {
        "networking": {"alumni_of": alumni_of or [], "signature": "Best, Alex", "skills": ["python"]},
        "identity": {"name": "Alex Smith", "email": "alex@example.com", "linkedin": ""},
        "claims": [],
        "signature": "Best, Alex",
    }


def test_b1_ranker_returns_top3():
    """Mock returning valid JSON should produce 3 RankedPersona objects."""
    with mock.patch("src.llm.LLMClient.call") as mock_call:
        mock_call.return_value = _llm_response(_valid_ranking_json())
        mock_client = mock.MagicMock()
        mock_client.call.return_value = _llm_response(_valid_ranking_json())

        result = rank_personas(_make_job_dict(), _make_profile_data(), mock_client)

    assert len(result) == 3
    ranks = [p.rank for p in result]
    assert sorted(ranks) == [1, 2, 3]
    assert all(isinstance(p, RankedPersona) for p in result)


def test_b2_ranker_alumni_hook():
    """Alumni_of containing 'University of Sydney' in jd_text forces referral_path_alum to rank 1."""
    job = _make_job_dict(
        jd_text="Looking for University of Sydney graduates. Python required."
    )
    profile = _make_profile_data(alumni_of=["University of Sydney"])

    mock_client = mock.MagicMock()
    mock_client.call.return_value = _llm_response(_valid_ranking_json())

    result = rank_personas(job, profile, mock_client)

    assert result[0].persona == "referral_path_alum"
    assert result[0].rank == 1


def test_b3_ranker_json_parse_error_retries():
    """First call returns non-JSON, second returns valid JSON — still returns 3 personas."""
    mock_client = mock.MagicMock()
    mock_client.call.side_effect = [
        _llm_response("not valid json {{{{"),
        _llm_response(_valid_ranking_json()),
    ]

    result = rank_personas(_make_job_dict(), _make_profile_data(), mock_client)

    assert len(result) == 3
    assert mock_client.call.call_count == 2


def test_b4_ranker_raises_on_double_failure():
    """Both calls return non-JSON — raises ConnectionRankingError."""
    mock_client = mock.MagicMock()
    mock_client.call.return_value = _llm_response("INVALID JSON !!!")

    with pytest.raises(ConnectionRankingError):
        rank_personas(_make_job_dict(), _make_profile_data(), mock_client)


# ---------------------------------------------------------------------------
# Group C — Connections DAO
# ---------------------------------------------------------------------------

def test_c1_insert_and_get_drafts(tmp_path):
    """Insert 2 drafts, get_drafts_for_job returns both ordered by rank ASC."""
    db = _seed_db(tmp_path)
    _insert_job(db, "job-c1")

    connections_dao.insert_draft(
        db_path=db,
        draft_id="d1",
        job_id="job-c1",
        persona="hiring_manager",
        rank=1,
        ranking_reason="Direct authority",
        message_text="Hello Acme Corp team. " + " ".join(["word"] * 88),
        word_count=92,
        verified=True,
        violation_notes=None,
        model_ranking="deepseek/deepseek-chat",
        model_draft="deepseek/deepseek-r1",
    )
    connections_dao.insert_draft(
        db_path=db,
        draft_id="d2",
        job_id="job-c1",
        persona="inhouse_recruiter",
        rank=2,
        ranking_reason="Active hiring",
        message_text="Hello Acme Corp recruiter. " + " ".join(["word"] * 87),
        word_count=91,
        verified=False,
        violation_notes=["length_violation"],
        model_ranking="deepseek/deepseek-chat",
        model_draft="deepseek/deepseek-r1",
    )

    drafts = connections_dao.get_drafts_for_job(db, "job-c1")
    assert len(drafts) == 2
    assert drafts[0]["rank"] == 1
    assert drafts[1]["rank"] == 2
    assert drafts[0]["persona"] == "hiring_manager"


def test_c2_get_drafts_empty(tmp_path):
    """No drafts for job_id returns empty list."""
    db = _seed_db(tmp_path)
    _insert_job(db, "job-c2")
    drafts = connections_dao.get_drafts_for_job(db, "job-c2")
    assert drafts == []


# ---------------------------------------------------------------------------
# Group D — Dashboard DAO
# ---------------------------------------------------------------------------

def test_d1_get_jobs_with_connections(tmp_path):
    """Seed 2 jobs (1 with connections_path, 1 without) — returns 1 row."""
    db = _seed_db(tmp_path)
    _insert_job(db, "job-d1a", connections_path="/data/outputs/job-d1a/connections.json")
    _insert_job(db, "job-d1b", connections_path=None)

    rows = get_jobs_with_connections(db)
    assert len(rows) == 1
    assert rows[0]["job_id"] == "job-d1a"


def test_d2_get_connection_drafts_via_dashboard_dao(tmp_path):
    """Seed connection_drafts — dashboard DAO returns correct rows."""
    db = _seed_db(tmp_path)
    _insert_job(db, "job-d2")
    connections_dao.insert_draft(
        db_path=db,
        draft_id="dd1",
        job_id="job-d2",
        persona="hiring_manager",
        rank=1,
        ranking_reason="Top choice",
        message_text="Acme Corp hiring. " + " ".join(["word"] * 88),
        word_count=92,
        verified=True,
        violation_notes=None,
        model_ranking="deepseek/deepseek-chat",
        model_draft="deepseek/deepseek-r1",
    )

    rows = get_connection_drafts(db, "job-d2")
    assert len(rows) == 1
    assert rows[0]["persona"] == "hiring_manager"
    assert rows[0]["verified"] == 1


# ---------------------------------------------------------------------------
# Group E — Orchestrator run() (mock LLM + real DB/FS)
# ---------------------------------------------------------------------------

def _mock_llm_client(ranking_json: str, draft_text: str) -> mock.MagicMock:
    """Build a mock LLMClient that returns ranking JSON then draft text per call."""
    mock_client = mock.MagicMock()
    ranking_response = _llm_response(ranking_json)
    draft_response = LLMResponse(
        call_id="draft-id",
        content=draft_text,
        reasoning_trace=None,
        model="deepseek/deepseek-r1",
        input_tokens=10,
        output_tokens=20,
        cost_usd=0.0,
        call_site="connection_draft",
    )
    # First call is ranking, subsequent calls are drafts
    mock_client.call.side_effect = [ranking_response] + [draft_response] * 10
    return mock_client


def test_e1_run_writes_connections_json(tmp_path):
    """run() with mocked LLM writes outputs/{job_id}/connections.json with 3 entries."""
    from src.connections import run as connections_run

    db = _seed_db(tmp_path)
    _insert_job(db, "job-e1")
    profile_path = _make_profile_yaml(tmp_path)
    data_dir = str(tmp_path / "data")

    draft_text = "Acme Corp is great. " + " ".join(["word"] * 88)

    mock_client = _mock_llm_client(_valid_ranking_json(), draft_text)

    with mock.patch("src.connections.LLMClient", return_value=mock_client):
        result = connections_run(
            job_id="job-e1",
            db_path=db,
            profile_path=profile_path,
            routing_config_path="llm_routing.yaml",
            data_dir=data_dir,
        )

    connections_json = tmp_path / "data" / "outputs" / "job-e1" / "connections.json"
    assert connections_json.exists(), "connections.json was not created"
    data = json.loads(connections_json.read_text())
    assert len(data) == 3


def test_e2_run_inserts_db_rows(tmp_path):
    """After run(), connection_drafts table has 3 rows for that job_id."""
    from src.connections import run as connections_run

    db = _seed_db(tmp_path)
    _insert_job(db, "job-e2")
    profile_path = _make_profile_yaml(tmp_path)
    data_dir = str(tmp_path / "data")

    draft_text = "Acme Corp is great. " + " ".join(["word"] * 88)
    mock_client = _mock_llm_client(_valid_ranking_json(), draft_text)

    with mock.patch("src.connections.LLMClient", return_value=mock_client):
        result = connections_run(
            job_id="job-e2",
            db_path=db,
            profile_path=profile_path,
            routing_config_path="llm_routing.yaml",
            data_dir=data_dir,
        )

    assert result.drafts_written == 3
    drafts = connections_dao.get_drafts_for_job(db, "job-e2")
    assert len(drafts) == 3
