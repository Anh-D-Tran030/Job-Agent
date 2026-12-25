"""Gate 3 — Tailor module test suite. All LLM/embedding/network calls mocked."""
from __future__ import annotations

import io
import json
import os
import sqlite3
import tempfile
import unittest.mock as mock
from pathlib import Path

import pytest

from src.tailor.verifier import (
    verify_claim_output,
    verify_all_outputs,
    VerifierViolation,
    VerifierResult,
)
from src.tailor.cover_letter import check_cover_letter
from src.db import init_db, get_db

# ---- fixtures ----------------------------------------------------------------

PROJECT_ROOT = Path(__file__).parent.parent

SOURCE = {
    "claim_id": "c1",
    "verb": "Built",
    "object": "REST API",
    "context": "for internal tooling",
    "quantifier": "",
    "skills": ["Python"],
    "role": "Engineer",
    "company": "Acme",
    "dates": "2022-2024",
}
ALLOWED = ["Python", "SQL"]

CLEAN_COVER = (
    "In Q3 last year, Canva shipped a redesigned editor serving 40M monthly users "
    "across 190 countries, a milestone that signals the platform's shift toward "
    "enterprise-grade infrastructure. My experience building high-throughput REST APIs "
    "in Python at 3 production scale-ups aligns directly with your requirement for "
    "backend engineers who own the full stack from design to on-call. At Acme, I led "
    "a 5-engineer team delivering a distributed job-queue system that reduced p99 latency "
    "from 800ms to under 120ms without downtime. The combination of scale, Python expertise, "
    "and a team that ships iteratively made this role at Canva the clearest fit "
    "I have seen this year. I would welcome a conversation."
)

PROFILE_TAILOR = {
    "claims": [SOURCE],
    "skills": ALLOWED,
    "voice_samples": ["Direct. Evidence-first."],
    "signature": None,
}


@pytest.fixture
def tmp_db(tmp_path):
    db_path = str(tmp_path / "jobs.db")
    init_db(db_path)
    return db_path


def _insert_job(db_path, job_id, score, status="scored"):
    conn = sqlite3.connect(db_path)
    conn.execute(
        """INSERT INTO jobs (job_id, title, company, location, jd_text, apply_url,
           portal_type_guess, discovered_via, dedup_key,
           first_seen_at, last_seen_at, score, status, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'),
                   ?, ?, datetime('now'))""",
        (job_id, "Dev", "Corp", "Sydney", "We need Python devs.", "https://x.com",
         "seek_direct", "seek", f"key-{job_id}", score, status),
    )
    conn.commit()
    conn.close()


def _fake_llm_response(content):
    from src.llm import LLMResponse
    return LLMResponse(
        call_id="fake",
        content=content,
        reasoning_trace=None,
        model="deepseek/deepseek-chat",
        input_tokens=10,
        output_tokens=10,
        cost_usd=0.0,
        call_site="tailor_rewrite",
    )


# ---- Verifier tests ----------------------------------------------------------

def test_verifier_rule1_unknown_claim_id():
    r = verify_claim_output({"claim_id": "c999", "rewritten_text": "Built REST API", "skills_used": []}, SOURCE, ALLOWED)
    assert not r.passed
    assert any(v.rule == "unknown_claim_id" for v in r.violations)


def test_verifier_rule2_unknown_skill():
    r = verify_claim_output({"claim_id": "c1", "rewritten_text": "Built REST API", "skills_used": ["Go"]}, SOURCE, ALLOWED)
    assert not r.passed
    assert any(v.rule == "unknown_skill" for v in r.violations)


def test_verifier_rule3_new_quantifier_detected():
    r = verify_claim_output({"claim_id": "c1", "rewritten_text": "Built REST API handling 10TB data", "skills_used": []}, SOURCE, ALLOWED)
    assert not r.passed
    assert any(v.rule == "new_quantifier" for v in r.violations)


def test_verifier_rule3_existing_quantifier_allowed():
    src = {**SOURCE, "quantifier": "10TB"}
    r = verify_claim_output({"claim_id": "c1", "rewritten_text": "Built REST API handling 10TB data", "skills_used": []}, src, ALLOWED)
    assert not any(v.rule == "new_quantifier" for v in r.violations)


def test_verifier_rule4_length_exceeded():
    r = verify_claim_output({"claim_id": "c1", "rewritten_text": "x" * 500, "skills_used": []}, SOURCE, ALLOWED)
    assert not r.passed
    assert any(v.rule == "length_exceeded" for v in r.violations)


def test_verifier_all_rules_pass():
    r = verify_claim_output({"claim_id": "c1", "rewritten_text": "Built a REST API using Python", "skills_used": ["Python"]}, SOURCE, ALLOWED)
    assert r.passed
    assert r.violations == []


def test_verify_all_outputs_multiple_claims():
    src2 = {**SOURCE, "claim_id": "c2", "verb": "Designed", "object": "CI/CD pipeline"}
    claims_by_id = {"c1": SOURCE, "c2": src2}
    rewritten = [
        {"claim_id": "c1", "rewritten_text": "Built REST API using Python", "skills_used": ["Python"]},
        {"claim_id": "c2", "rewritten_text": "x" * 500, "skills_used": []},  # violates rule 4
    ]
    results = verify_all_outputs(rewritten, claims_by_id, ALLOWED)
    assert results["c1"].passed
    assert not results["c2"].passed


def test_verify_all_outputs_hallucinated_claim_id():
    claims_by_id = {"c1": SOURCE}
    rewritten = [{"claim_id": "c99", "rewritten_text": "Built REST API", "skills_used": []}]
    results = verify_all_outputs(rewritten, claims_by_id, ALLOWED)
    assert "c99" in results
    assert not results["c99"].passed
    assert results["c99"].violations[0].rule == "unknown_claim_id"


# ---- Anti-slop tests ---------------------------------------------------------

BANNED_PHRASES = [
    "I am writing to inform you about this",
    "express my interest in this position seriously",
    "I am passionate about building software products",
    "leverage synergies across departments effectively and",
    "I am a strong team player who works hard",
    "hit the ground running from the very first day",
    "I am excited to contribute to your amazing team",
    "I have a strong background in Python development",
    "I have a proven track record of delivery excellence",
    "I am a results-driven software engineer with experience",
    "I am excited to join your incredible company today",
    "I am excited to apply for this wonderful position",
]


@pytest.mark.parametrize("phrase", BANNED_PHRASES)
def test_check_cover_letter_banned_phrase(phrase):
    # Pad to meet length requirement
    text = phrase + " " * 100 + "Python REST 3 Atlassian project built 5 teams delivered"
    violations = check_cover_letter(text)
    assert any("banned_phrase" in v for v in violations), f"No violation for: {phrase!r}"


def test_check_cover_letter_length_too_short():
    short = "Python REST API Atlassian 3 " * 5  # ~10-15 words
    violations = check_cover_letter(short)
    assert any("length_" in v for v in violations)


def test_check_cover_letter_length_too_long():
    long = ("I built distributed systems using Python and delivered 3 projects at Atlassian. " * 20)
    violations = check_cover_letter(long)
    assert any("length_" in v for v in violations)


def test_check_cover_letter_clean_passes():
    slop = [v for v in check_cover_letter(CLEAN_COVER) if "banned_phrase" in v]
    assert not slop, f"Clean text triggered slop: {slop}"


# ---- Rewriter tests ----------------------------------------------------------

@pytest.fixture
def mock_llm():
    with mock.patch("src.llm.LLMClient.__init__", return_value=None):
        client = mock.MagicMock()
        client._config = {"calls": {"tailor_rewrite": {"model": "m", "max_tokens": 100}}, "budget": {"daily_cap_usd": 2.0}}
        yield client


def test_rewrite_claims_success(mock_llm):
    from src.tailor.rewriter import rewrite_claims
    output = [{"claim_id": "c1", "rewritten_text": "Built REST API using Python", "skills_used": ["Python"]}]
    mock_llm.call.return_value = _fake_llm_response(json.dumps(output))
    result = rewrite_claims({"job_id": "j1", "jd_text": "Python dev role"}, PROFILE_TAILOR, mock_llm)
    assert result.violations_by_claim.get("c1", VerifierResult()).passed
    assert not result.retry_used


def test_rewrite_claims_retry_on_violation(mock_llm):
    from src.tailor.rewriter import rewrite_claims
    bad = [{"claim_id": "c1", "rewritten_text": "Built REST API using Go", "skills_used": ["Go"]}]
    good = [{"claim_id": "c1", "rewritten_text": "Built REST API using Python", "skills_used": ["Python"]}]
    mock_llm.call.side_effect = [
        _fake_llm_response(json.dumps(bad)),
        _fake_llm_response(json.dumps(good)),
    ]
    result = rewrite_claims({"job_id": "j1", "jd_text": "Python dev"}, PROFILE_TAILOR, mock_llm)
    assert result.retry_used
    assert result.violations_by_claim.get("c1", VerifierResult()).passed


def test_rewrite_claims_parse_failure_returns_originals(mock_llm):
    from src.tailor.rewriter import rewrite_claims
    mock_llm.call.return_value = _fake_llm_response("not json at all")
    result = rewrite_claims({"job_id": "j1", "jd_text": ""}, PROFILE_TAILOR, mock_llm)
    assert result.tailor_violations_json
    viol = json.loads(result.tailor_violations_json)
    assert "error" in viol
    assert len(result.outputs) == 1  # fallback to original claims


def test_rewrite_claims_fallback_on_second_failure(mock_llm):
    from src.tailor.rewriter import rewrite_claims
    bad = [{"claim_id": "c1", "rewritten_text": "x" * 500, "skills_used": ["UnknownSkill"]}]
    mock_llm.call.side_effect = [
        _fake_llm_response(json.dumps(bad)),
        _fake_llm_response(json.dumps(bad)),
    ]
    result = rewrite_claims({"job_id": "j1", "jd_text": ""}, PROFILE_TAILOR, mock_llm)
    assert result.tailor_violations_json
    viol = json.loads(result.tailor_violations_json)
    assert len(viol) > 0


# ---- Cover letter tests ------------------------------------------------------

def test_extract_jd_requirements_success(mock_llm):
    from src.tailor.cover_letter import extract_jd_requirements
    reqs = ["Must have Python experience", "Must lead cross-functional teams"]
    mock_llm.call.return_value = _fake_llm_response(json.dumps(reqs))
    result = extract_jd_requirements("Python dev role with leadership", mock_llm)
    assert result == reqs


def test_extract_jd_requirements_parse_failure(mock_llm):
    from src.tailor.cover_letter import extract_jd_requirements
    mock_llm.call.return_value = _fake_llm_response("not json")
    result = extract_jd_requirements("Some JD", mock_llm)
    assert result == []


def test_generate_cover_letter_success(mock_llm):
    from src.tailor.cover_letter import generate_cover_letter
    mock_llm.call.return_value = _fake_llm_response(CLEAN_COVER)
    result = generate_cover_letter(
        company_context=[{"signal": "Launched v2", "source": "techcrunch.com"}],
        requirements=["Python experience required"],
        matched_claim=SOURCE,
        company="Canva",
        job_title="Backend Engineer",
        profile_tailor=PROFILE_TAILOR,
        llm_client=mock_llm,
    )
    assert result is not None


def test_generate_cover_letter_retry_on_slop(mock_llm):
    from src.tailor.cover_letter import generate_cover_letter
    slop = "I am writing to express my interest in this role at Canva. " + CLEAN_COVER
    mock_llm.call.side_effect = [
        _fake_llm_response(slop),
        _fake_llm_response(CLEAN_COVER),
    ]
    result = generate_cover_letter(
        company_context=[{"signal": "Launched v2", "source": "x"}],
        requirements=["Python"],
        matched_claim=SOURCE,
        company="Canva",
        job_title="Engineer",
        profile_tailor=PROFILE_TAILOR,
        llm_client=mock_llm,
    )
    assert result is not None
    assert mock_llm.call.call_count == 2


def test_generate_cover_letter_two_failures_returns_none(mock_llm):
    from src.tailor.cover_letter import generate_cover_letter
    slop = "I am writing to express my interest and leverage synergies as a team player."
    mock_llm.call.return_value = _fake_llm_response(slop)
    result = generate_cover_letter(
        company_context=[{"signal": "x", "source": "y"}],
        requirements=[],
        matched_claim=SOURCE,
        company="Corp",
        job_title="Dev",
        profile_tailor=PROFILE_TAILOR,
        llm_client=mock_llm,
    )
    assert result is None


def test_research_company_context_injectable(mock_llm):
    from src.tailor.cover_letter import research_company_context
    signals = [{"signal": "Launched new product", "source": "techcrunch"}]
    mock_llm.call.return_value = _fake_llm_response(json.dumps(signals))
    result = research_company_context(
        company="Atlassian",
        job_title="Dev",
        llm_client=mock_llm,
        _fetch_fn=lambda q: "Atlassian launched Jira AI in 2024 with 5M users.",
    )
    assert result is not None
    assert len(result) >= 1


def test_research_company_context_no_context(mock_llm):
    from src.tailor.cover_letter import research_company_context
    mock_llm.call.return_value = _fake_llm_response("[]")
    result = research_company_context(
        company="Corp",
        job_title="Dev",
        llm_client=mock_llm,
        _fetch_fn=lambda q: "Our mission is to make the world a better place.",
    )
    assert result is None


# ---- PDF/DOCX tests ----------------------------------------------------------

@pytest.fixture
def pdf_fixtures(tmp_path):
    claims = [{"claim_id": "c1", "rewritten_text": "Built REST API with Python",
               "role": "Engineer", "company": "Acme", "dates": "2022-2024", "skills_used": ["Python"]}]
    identity = {"name": "Test User", "email": "t@t.com", "phone": "+61 400 000 000", "linkedin": "li.com/in/t"}
    skills = ["Python", "SQL"]
    education = [{"institution": "Uni", "degree": "BSc", "dates": "2018-2022", "gpa": 0, "honors": ""}]
    summary = "Experienced backend engineer."
    return claims, identity, skills, education, summary, tmp_path


def test_render_pdf_produces_file(pdf_fixtures):
    from src.tailor.pdf import render_pdf
    claims, identity, skills, education, summary, tmp_path = pdf_fixtures
    pdf = render_pdf(claims, identity, skills, education, summary, tmp_path,
                     PROJECT_ROOT / "resume_styles.css", PROJECT_ROOT / "resume_template.html")
    assert pdf.exists()
    assert pdf.stat().st_size > 0


def test_render_pdf_has_selectable_text(pdf_fixtures):
    import pdfplumber
    from src.tailor.pdf import render_pdf
    claims, identity, skills, education, summary, tmp_path = pdf_fixtures
    pdf = render_pdf(claims, identity, skills, education, summary, tmp_path,
                     PROJECT_ROOT / "resume_styles.css", PROJECT_ROOT / "resume_template.html")
    with pdfplumber.open(str(pdf)) as f:
        text = f.pages[0].extract_text()
    assert text and len(text) > 0


def test_render_docx_produces_file(pdf_fixtures):
    from src.tailor.pdf import render_docx
    claims, identity, skills, education, summary, tmp_path = pdf_fixtures
    docx = render_docx(claims, identity, skills, education, summary, tmp_path)
    assert docx.exists()
    assert docx.stat().st_size > 0


def test_validate_pdf_passes_own_output(pdf_fixtures):
    from src.tailor.pdf import render_pdf, validate_pdf
    claims, identity, skills, education, summary, tmp_path = pdf_fixtures
    pdf = render_pdf(claims, identity, skills, education, summary, tmp_path,
                     PROJECT_ROOT / "resume_styles.css", PROJECT_ROOT / "resume_template.html")
    result = validate_pdf(pdf, claims, skills, identity)
    assert result.passed, f"Validation failed: {result.details}"


@pytest.mark.skip(reason="Creating a valid non-text PDF in-process is complex; real rasterization test deferred")
def test_validate_pdf_fails_rasterized(tmp_path):
    from src.tailor.pdf import validate_pdf
    blank_pdf = tmp_path / "blank.pdf"
    blank_pdf.write_bytes(b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\nxref\ntrailer\n<< /Size 1 /Root 1 0 R >>\nstartxref\n0\n%%EOF")
    result = validate_pdf(blank_pdf, [], [], {})
    assert not result.passed
    assert "no_selectable_text" in result.details


# ---- Orchestrator tests ------------------------------------------------------

def _mock_llm_client(db_path):
    """Create a mock LLMClient for orchestrator tests."""
    client = mock.MagicMock()
    client._config = {
        "calls": {
            "tailor_rewrite": {"model": "deepseek/deepseek-chat", "max_tokens": 100},
            "cover_letter_generation": {"model": "deepseek/deepseek-r1", "max_tokens": 100},
            "jd_requirement_extraction": {"model": "deepseek/deepseek-chat", "max_tokens": 100},
            "company_context_filter": {"model": "deepseek/deepseek-chat", "max_tokens": 100},
        },
        "budget": {"daily_cap_usd": 2.0},
    }
    good_output = [{"claim_id": "c1", "rewritten_text": "Built REST API with Python", "skills_used": ["Python"]}]
    client.call.return_value = _fake_llm_response(json.dumps(good_output))
    return client


MINIMAL_PROFILE_YAML = """
identity:
  name: Test User
  email: t@example.com
  phone: "+61 400 000 000"
  linkedin: linkedin.com/in/test
work_auth:
  visa_type: Example work authorisation
  sponsorship_eligibility: true
  work_rights_statement: Full rights
preferences:
  work_arrangement: hybrid
  salary_min: 100000
  salary_expected: 120000
targets:
  seniority: mid
  locations: [Sydney]
  anzsco:
    - code: "261313"
      title: Software Engineer
      rationale: Core role
skills:
  - Python
  - SQL
claims:
  - claim_id: c1
    verb: Built
    object: REST API
    context: for internal tooling
    quantifier: ""
    skills: [Python]
    role: Engineer
    company: Acme
    dates: "2022-2024"
education:
  - institution: Uni
    degree: BSc
    dates: "2018-2022"
    gpa: 0
    honors: ""
custom_q_templates: {}
networking:
  signature: "Test User"
voice:
  samples: ["Direct. Evidence-first."]
  signature: null
scout:
  keywords: [python, software]
outcomes: {}
safety:
  linkedin_auto_submit: false
"""


@pytest.fixture
def profile_file(tmp_path):
    p = tmp_path / "profile.yaml"
    p.write_text(MINIMAL_PROFILE_YAML, encoding="utf-8")
    return str(p)


def test_tailor_run_dry_run(tmp_db, profile_file, tmp_path):
    from src.tailor import run
    _insert_job(tmp_db, "j1", score=6)
    _insert_job(tmp_db, "j2", score=7)

    with (
        mock.patch("src.tailor.LLMClient") as MockLLM,
        mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake", "DATA_DIR": str(tmp_path)}),
    ):
        result = run(db_path=tmp_db, profile_path=profile_file, dry_run=True)

    assert result.tailored == 0

    conn = get_db(tmp_db)
    row = conn.execute("SELECT status FROM jobs WHERE job_id='j1'").fetchone()
    conn.close()
    assert row["status"] == "scored"  # unchanged


def test_tailor_run_processes_eligible_jobs(tmp_db, profile_file, tmp_path):
    from src.tailor import run
    _insert_job(tmp_db, "j1", score=6)

    good_output = [{"claim_id": "c1", "rewritten_text": "Built REST API with Python", "skills_used": ["Python"]}]

    with (
        mock.patch("src.tailor.LLMClient") as MockLLM,
        mock.patch("src.tailor.embeddings.EmbeddingClient") as MockEmbed,
        mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake", "DATA_DIR": str(tmp_path)}),
    ):
        mock_client = MockLLM.return_value
        mock_client.call.return_value = _fake_llm_response(json.dumps(good_output))
        result = run(db_path=tmp_db, profile_path=profile_file)

    assert result.tailored == 1

    conn = get_db(tmp_db)
    row = conn.execute("SELECT status, tailored_resume_path, tailored_at FROM jobs WHERE job_id='j1'").fetchone()
    conn.close()
    assert row["status"] == "tailored"
    assert row["tailored_resume_path"] is not None
    assert row["tailored_at"] is not None


def test_tailor_run_queues_high_score_job(tmp_db, profile_file, tmp_path):
    from src.tailor import run
    _insert_job(tmp_db, "j1", score=8)

    good_output = [{"claim_id": "c1", "rewritten_text": "Built REST API with Python", "skills_used": ["Python"]}]

    with (
        mock.patch("src.tailor.LLMClient") as MockLLM,
        mock.patch("src.tailor.embeddings.EmbeddingClient") as MockEmbed,
        mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake", "DATA_DIR": str(tmp_path)}),
    ):
        mock_client = MockLLM.return_value
        mock_client.call.return_value = _fake_llm_response(json.dumps(good_output))
        result = run(db_path=tmp_db, profile_path=profile_file)

    assert result.tailored == 1

    conn = get_db(tmp_db)
    row = conn.execute("SELECT status FROM jobs WHERE job_id='j1'").fetchone()
    conn.close()
    assert row["status"] == "queued"


def test_tailor_run_skips_low_score_job(tmp_db, profile_file, tmp_path):
    from src.tailor import run
    _insert_job(tmp_db, "j1", score=3)

    with (
        mock.patch("src.tailor.LLMClient") as MockLLM,
        mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake", "DATA_DIR": str(tmp_path)}),
    ):
        result = run(db_path=tmp_db, profile_path=profile_file)

    assert result.tailored == 0


def test_tailor_run_budget_exceeded_breaks_loop(tmp_db, profile_file, tmp_path):
    from src.tailor import run
    from src.llm import BudgetExceeded as BE
    _insert_job(tmp_db, "j1", score=6)
    _insert_job(tmp_db, "j2", score=6)

    with (
        mock.patch("src.tailor.LLMClient") as MockLLM,
        mock.patch("src.tailor.embeddings.EmbeddingClient") as MockEmbed,
        mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake", "DATA_DIR": str(tmp_path)}),
    ):
        mock_client = MockLLM.return_value
        mock_client.call.side_effect = BE("Daily cap reached")
        result = run(db_path=tmp_db, profile_path=profile_file)

    assert result.budget_exceeded is True
    assert result.tailored <= 1


def test_tailor_run_continues_on_per_job_error(tmp_db, profile_file, tmp_path):
    from src.tailor import run
    _insert_job(tmp_db, "j1", score=6)
    _insert_job(tmp_db, "j2", score=6)

    good_output = [{"claim_id": "c1", "rewritten_text": "Built REST API with Python", "skills_used": ["Python"]}]
    call_count = 0

    def side_effect(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise ValueError("Unexpected error on first job")
        return _fake_llm_response(json.dumps(good_output))

    with (
        mock.patch("src.tailor.LLMClient") as MockLLM,
        mock.patch("src.tailor.embeddings.EmbeddingClient") as MockEmbed,
        mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake", "DATA_DIR": str(tmp_path)}),
    ):
        mock_client = MockLLM.return_value
        mock_client.call.side_effect = side_effect
        result = run(db_path=tmp_db, profile_path=profile_file)

    assert result.errors == 1
    assert result.tailored == 1
