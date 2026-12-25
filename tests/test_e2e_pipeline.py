"""Gate 8 — End-to-end pipeline integration tests.

All external I/O (Scout scraping, Evaluator LLM, Tailor LLM+PDF) is patched.
No live network calls. No live LLMs.

Import style in main.py:
    from src import scout as _scout_mod    → patch 'main._scout_mod.run'
    from src import evaluator as _eval_mod → patch 'main._eval_mod.run'
    from src import tailor as _tailor_mod  → patch 'main._tailor_mod.run'
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
import yaml

import main as main_module
from main import main, _resolve_db, _resolve_profile
from src.db import init_db
from src.operator.schema import apply_operator_schema


# ---------------------------------------------------------------------------
# Result stubs (mirror real dataclasses)
# ---------------------------------------------------------------------------

@dataclass
class _ScoutResult:
    inserted: int = 0
    updated_active: int = 0
    updated_terminal: int = 0
    skipped: int = 0
    sources: dict = field(default_factory=dict)


@dataclass
class _TailorResult:
    tailored: int = 0
    cover_letters: int = 0
    cover_letters_skipped: int = 0
    errors: int = 0
    budget_exceeded: bool = False


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def e2e_db_path(tmp_path):
    """Create a temp jobs.db with full schema applied."""
    db_path = str(tmp_path / "jobs.db")
    init_db(db_path)
    con = sqlite3.connect(db_path)
    apply_operator_schema(con)
    con.close()
    return db_path


@pytest.fixture
def e2e_profile_path(tmp_path):
    """Write a minimal valid profile.yaml and return path string."""
    profile = {
        "identity": {
            "name": "Test User",
            "email": "test@example.com",
            "phone": "+61400000000",
        },
        "skills": ["python"],
        "claims": [],
        "targets": {
            "anzsco": [{"code": "261313", "title": "SE"}],
            "locations": ["Sydney, NSW"],
        },
        "scout": {"curated_companies": []},
    }
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.dump(profile))
    return str(path)


@pytest.fixture
def seed_20_jobs(e2e_db_path):
    """Insert 20 synthetic job rows (status='new', varied portal_type_guess)."""
    portal_types = (
        ["greenhouse"] * 5
        + ["lever"] * 5
        + ["workday"] * 5
        + ["seek_direct"] * 5
    )
    con = sqlite3.connect(e2e_db_path)
    for i, ptype in enumerate(portal_types):
        con.execute(
            """
            INSERT INTO jobs (
                job_id, title, company, jd_text, apply_url,
                status, portal_type_guess
            ) VALUES (?, ?, ?, ?, ?, 'new', ?)
            """,
            (
                uuid4().hex,
                f"Test Job {i}",
                f"Co {i}",
                f"Python developer role {i}",
                f"https://example.com/{i}",
                ptype,
            ),
        )
    con.commit()
    con.close()
    return e2e_db_path


@pytest.fixture
def mock_scout_run():
    """Patch src.scout.run (via main._scout_mod.run) to return stub result."""
    with patch("main._scout_mod.run", return_value=_ScoutResult(inserted=20)) as m:
        yield m


@pytest.fixture
def mock_evaluator_run(seed_20_jobs):
    """Patch src.evaluator.run to score rows without LLM calls.

    Scores: first 10 rows get 8, next 5 get 5, last 5 get 3.
    status='scored' for score >= 5; status='skipped' for score < 5.
    Returns dict like the real Evaluator.
    """
    db_path = seed_20_jobs

    def _fake_eval(db_path=db_path, profile_path=None, limit=None):
        con = sqlite3.connect(db_path)
        rows = con.execute(
            "SELECT job_id FROM jobs WHERE status='new' ORDER BY rowid"
        ).fetchall()
        job_ids = [r[0] for r in rows]
        scored = 0
        skipped = 0
        for idx, job_id in enumerate(job_ids):
            if idx < 10:
                score = 8
            elif idx < 15:
                score = 5
            else:
                score = 3
            new_status = "scored" if score >= 5 else "skipped"
            con.execute(
                """
                UPDATE jobs
                SET score=?, status=?, anzsco_code='261313', score_reason='mock'
                WHERE job_id=?
                """,
                (score, new_status, job_id),
            )
            if score >= 5:
                scored += 1
            else:
                skipped += 1
        con.commit()
        con.close()
        return {"scored": scored, "pre_filtered": 0, "errors": 0, "budget_exceeded": False}

    with patch("main._eval_mod.run", side_effect=_fake_eval) as m:
        yield m


@pytest.fixture
def mock_tailor_run(seed_20_jobs):
    """Patch src.tailor.run to set status without LLM/PDF calls.

    Reads thresholds from llm_routing.yaml (same as real Tailor).
    """
    db_path = seed_20_jobs

    def _fake_tailor(db_path=db_path, profile_path=None, limit=None, dry_run=False):
        if dry_run:
            return _TailorResult()
        import yaml as _yaml
        import os as _os
        routing_path = _os.path.join(
            _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
            "llm_routing.yaml",
        )
        with open(routing_path) as fh:
            routing = _yaml.safe_load(fh)
        tailor_threshold = routing.get("thresholds", {}).get("tailor_threshold", 5)
        submit_threshold = routing.get("thresholds", {}).get("submit_threshold", 7)

        con = sqlite3.connect(db_path)
        rows = con.execute(
            "SELECT job_id, score FROM jobs WHERE status='scored' AND score >= ?",
            (tailor_threshold,),
        ).fetchall()
        tailored = 0
        for job_id, score in rows:
            new_status = "queued" if score >= submit_threshold else "tailored"
            con.execute(
                """
                UPDATE jobs
                SET status=?,
                    tailored_resume_path='/tmp/mock_resume_' || job_id || '.pdf',
                    cover_letter_path='/tmp/mock_cl_' || job_id || '.txt'
                WHERE job_id=?
                """,
                (new_status, job_id),
            )
            tailored += 1
        con.commit()
        con.close()
        return _TailorResult(tailored=tailored, cover_letters=tailored)

    with patch("main._tailor_mod.run", side_effect=_fake_tailor) as m:
        yield m


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _count(db_path: str, where: str) -> int:
    con = sqlite3.connect(db_path)
    (n,) = con.execute(f"SELECT COUNT(*) FROM jobs WHERE {where}").fetchone()
    con.close()
    return n


# ---------------------------------------------------------------------------
# T01–T05 — Scout & Evaluate stage basics
# ---------------------------------------------------------------------------

def test_T01_scout_stage_populates_jobs(e2e_db_path, e2e_profile_path, mock_scout_run):
    rc = main(["--scout", "--db", e2e_db_path, "--profile", e2e_profile_path])
    assert rc == 0


def test_T02_evaluate_stage_scores_all_new_rows(seed_20_jobs, e2e_profile_path, mock_evaluator_run):
    db = seed_20_jobs
    main(["--evaluate", "--db", db, "--profile", e2e_profile_path])
    assert _count(db, "status='new'") == 0


def test_T03_evaluate_stage_skips_correct_count(seed_20_jobs, e2e_profile_path, mock_evaluator_run):
    db = seed_20_jobs
    main(["--evaluate", "--db", db, "--profile", e2e_profile_path])
    assert _count(db, "status='skipped'") == 5


def test_T04_evaluate_stage_scored_correct_count(seed_20_jobs, e2e_profile_path, mock_evaluator_run):
    db = seed_20_jobs
    main(["--evaluate", "--db", db, "--profile", e2e_profile_path])
    assert _count(db, "status='scored'") == 15


def test_T05_evaluator_not_called_twice_for_same_job(seed_20_jobs, e2e_profile_path, mock_evaluator_run):
    db = seed_20_jobs
    main(["--evaluate", "--db", db, "--profile", e2e_profile_path])
    # Second run: no 'new' rows remain; mock_evaluator_run processes 0 rows
    main(["--evaluate", "--db", db, "--profile", e2e_profile_path])
    assert _count(db, "status='new'") == 0
    assert mock_evaluator_run.call_count == 2  # called twice, but second finds no rows


# ---------------------------------------------------------------------------
# T06–T11 — Tailor stage
# ---------------------------------------------------------------------------

def test_T06_tailor_stage_only_processes_scored_rows(seed_20_jobs, e2e_profile_path, mock_evaluator_run, mock_tailor_run):
    db = seed_20_jobs
    main(["--evaluate", "--db", db, "--profile", e2e_profile_path])
    main(["--tailor", "--db", db, "--profile", e2e_profile_path])
    # skipped rows must stay skipped
    assert _count(db, "status='skipped'") == 5


def test_T07_tailor_stage_sets_tailored_status(seed_20_jobs, e2e_profile_path, mock_evaluator_run, mock_tailor_run):
    db = seed_20_jobs
    main(["--evaluate", "--db", db, "--profile", e2e_profile_path])
    main(["--tailor", "--db", db, "--profile", e2e_profile_path])
    assert _count(db, "status IN ('tailored', 'queued')") == 15


def test_T08_tailor_sets_resume_path_on_tailored_rows(seed_20_jobs, e2e_profile_path, mock_evaluator_run, mock_tailor_run):
    db = seed_20_jobs
    main(["--evaluate", "--db", db, "--profile", e2e_profile_path])
    main(["--tailor", "--db", db, "--profile", e2e_profile_path])
    con = sqlite3.connect(db)
    rows = con.execute(
        "SELECT tailored_resume_path FROM jobs WHERE status IN ('tailored', 'queued')"
    ).fetchall()
    con.close()
    assert all(r[0] is not None for r in rows), "Some tailored rows missing resume path"


def test_T09_tailor_skips_rows_below_threshold(seed_20_jobs, e2e_profile_path, mock_evaluator_run, mock_tailor_run):
    db = seed_20_jobs
    main(["--evaluate", "--db", db, "--profile", e2e_profile_path])
    main(["--tailor", "--db", db, "--profile", e2e_profile_path])
    con = sqlite3.connect(db)
    rows = con.execute(
        "SELECT tailored_resume_path FROM jobs WHERE score=3"
    ).fetchall()
    con.close()
    assert all(r[0] is None for r in rows), "Skipped-score rows should have NULL resume path"


def test_T10_operator_queue_count_matches_submit_threshold(seed_20_jobs, e2e_profile_path, mock_evaluator_run, mock_tailor_run):
    db = seed_20_jobs
    main(["--evaluate", "--db", db, "--profile", e2e_profile_path])
    main(["--tailor", "--db", db, "--profile", e2e_profile_path])
    # score=8 rows (first 10): score >= submit_threshold=7 → status='queued'
    assert _count(db, "status='queued'") == 10


def test_T11_tailored_not_queued_below_submit_threshold(seed_20_jobs, e2e_profile_path, mock_evaluator_run, mock_tailor_run):
    db = seed_20_jobs
    main(["--evaluate", "--db", db, "--profile", e2e_profile_path])
    main(["--tailor", "--db", db, "--profile", e2e_profile_path])
    # score=5 rows (next 5): score >= tailor_threshold=5 but < submit_threshold=7 → 'tailored'
    con = sqlite3.connect(db)
    rows = con.execute("SELECT status FROM jobs WHERE score=5").fetchall()
    con.close()
    assert all(r[0] == "tailored" for r in rows)


# ---------------------------------------------------------------------------
# T12–T15 — --all and --dry-run flags
# ---------------------------------------------------------------------------

def test_T12_all_flag_runs_scout_then_evaluate_then_tailor(
    seed_20_jobs, e2e_profile_path, mock_scout_run, mock_evaluator_run, mock_tailor_run
):
    db = seed_20_jobs
    call_order = []
    mock_scout_run.side_effect = lambda **kw: (call_order.append("scout"), _ScoutResult(inserted=20))[1]
    mock_evaluator_run.side_effect = lambda **kw: (
        call_order.append("evaluate"),
        {"scored": 15, "pre_filtered": 0, "errors": 0, "budget_exceeded": False},
    )[1]
    mock_tailor_run.side_effect = lambda **kw: (call_order.append("tailor"), _TailorResult())[1]

    rc = main(["--all", "--db", db, "--profile", e2e_profile_path])
    assert rc == 0
    assert call_order == ["scout", "evaluate", "tailor"]


def test_T13_all_flag_exits_zero(seed_20_jobs, e2e_profile_path, mock_scout_run, mock_evaluator_run, mock_tailor_run):
    db = seed_20_jobs
    rc = main(["--all", "--db", db, "--profile", e2e_profile_path])
    assert rc == 0


def test_T14_dry_run_prevents_db_mutations(e2e_db_path, e2e_profile_path):
    """With dry-run, evaluator is skipped; DB must be unchanged."""
    # Seed 5 rows manually
    con = sqlite3.connect(e2e_db_path)
    for i in range(5):
        con.execute(
            "INSERT INTO jobs (job_id, title, company, jd_text, apply_url, status, portal_type_guess) "
            "VALUES (?, ?, ?, ?, ?, 'new', 'greenhouse')",
            (uuid4().hex, f"J{i}", f"C{i}", f"jd {i}", f"https://x.com/{i}"),
        )
    con.commit()
    con.close()

    with patch("main._eval_mod.run") as mock_eval:
        rc = main(["--evaluate", "--dry-run", "--db", e2e_db_path, "--profile", e2e_profile_path])
    assert rc == 0
    mock_eval.assert_not_called()
    assert _count(e2e_db_path, "status='new'") == 5


def test_T15_dry_run_exits_zero(seed_20_jobs, e2e_profile_path, mock_scout_run, mock_tailor_run):
    db = seed_20_jobs
    rc = main(["--all", "--dry-run", "--db", db, "--profile", e2e_profile_path])
    assert rc == 0


# ---------------------------------------------------------------------------
# T16–T22 — Edge cases
# ---------------------------------------------------------------------------

def test_T16_no_flag_exits_nonzero(e2e_db_path, e2e_profile_path):
    rc = main(["--db", e2e_db_path, "--profile", e2e_profile_path])
    assert rc != 0


def test_T17_portal_type_not_modified_by_evaluate(seed_20_jobs, e2e_profile_path, mock_evaluator_run):
    db = seed_20_jobs
    main(["--evaluate", "--db", db, "--profile", e2e_profile_path])
    con = sqlite3.connect(db)
    rows = con.execute("SELECT portal_type_confirmed FROM jobs").fetchall()
    con.close()
    assert all(r[0] is None for r in rows)


def test_T18_portal_type_not_modified_by_tailor(seed_20_jobs, e2e_profile_path, mock_evaluator_run, mock_tailor_run):
    db = seed_20_jobs
    main(["--evaluate", "--db", db, "--profile", e2e_profile_path])
    main(["--tailor", "--db", db, "--profile", e2e_profile_path])
    con = sqlite3.connect(db)
    rows = con.execute("SELECT portal_type_confirmed FROM jobs").fetchall()
    con.close()
    assert all(r[0] is None for r in rows)


def test_T19_after_all_run_no_rows_with_status_new(seed_20_jobs, e2e_profile_path, mock_scout_run, mock_evaluator_run, mock_tailor_run):
    db = seed_20_jobs
    main(["--all", "--db", db, "--profile", e2e_profile_path])
    assert _count(db, "status='new'") == 0


def test_T20_after_all_run_total_row_count_unchanged(seed_20_jobs, e2e_profile_path, mock_scout_run, mock_evaluator_run, mock_tailor_run):
    db = seed_20_jobs
    main(["--all", "--db", db, "--profile", e2e_profile_path])
    assert _count(db, "1=1") == 20


def test_T21_scout_flag_calls_scout_run_exactly_once(e2e_db_path, e2e_profile_path, mock_scout_run):
    main(["--scout", "--db", e2e_db_path, "--profile", e2e_profile_path])
    assert mock_scout_run.call_count == 1


def test_T22_tailor_skips_skipped_status_rows(e2e_db_path, e2e_profile_path):
    """Pre-seed 5 rows with status='skipped'; tailor must leave them untouched."""
    con = sqlite3.connect(e2e_db_path)
    for i in range(5):
        con.execute(
            "INSERT INTO jobs (job_id, title, company, jd_text, apply_url, status, score, portal_type_guess) "
            "VALUES (?, ?, ?, ?, ?, 'skipped', 3, 'greenhouse')",
            (uuid4().hex, f"J{i}", f"C{i}", f"jd {i}", f"https://x.com/{i}"),
        )
    con.commit()
    con.close()

    with patch("main._tailor_mod.run") as mock_t:
        mock_t.return_value = _TailorResult()
        main(["--tailor", "--db", e2e_db_path, "--profile", e2e_profile_path])

    # status should be unchanged: Tailor queries status='scored' only
    assert _count(e2e_db_path, "status='skipped'") == 5
