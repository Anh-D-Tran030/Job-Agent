"""Tests for Gate 7 operational tools: profile_diff, capture_form, quality sampling."""
from __future__ import annotations

import sqlite3
import uuid
from unittest.mock import patch

import pytest

from src.db import init_db
from src.dashboard.dao import get_pending_quality_samples, update_quality_rating
from tools.capture_form import build_pii_map, save_fixture, scrub_file, scrub_pii
from tools.profile_diff import _classify, diff_profiles


# ---------- Helpers ----------

def _seed_db_with_llm_call(tmp_path) -> tuple[str, str]:
    db_path = str(tmp_path / "test.db")
    init_db(db_path)
    call_id = uuid.uuid4().hex
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO llm_calls (call_id, call_site, model, input_tokens, output_tokens,"
        " cost_usd, latency_ms, succeeded, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,datetime('now'))",
        (call_id, "tailor_rewrite", "deepseek/deepseek-chat", 100, 50, 0.001, 200, 1),
    )
    conn.commit()
    conn.close()
    return db_path, call_id


def _insert_quality_sample(db_path: str, call_id: str) -> str:
    sample_id = uuid.uuid4().hex
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO llm_quality_samples (sample_id, call_id) VALUES (?, ?)",
        (sample_id, call_id),
    )
    conn.commit()
    conn.close()
    return sample_id


# ---------- Group A — scrub_pii ----------

def test_scrub_pii_replaces_name():
    html = "<p>Hello Jane Doe, please fill this form.</p>"
    result = scrub_pii(html, {"Jane Doe": "PLACEHOLDER_NAME"})
    assert "Jane Doe" not in result
    assert "PLACEHOLDER_NAME" in result


def test_scrub_pii_case_insensitive():
    html = "<input value='jane doe' />"
    result = scrub_pii(html, {"Jane Doe": "PLACEHOLDER_NAME"})
    assert "jane doe" not in result.lower()
    assert "PLACEHOLDER_NAME" in result


def test_scrub_pii_empty_map():
    html = "<p>Jane Doe</p>"
    assert scrub_pii(html, {}) == html


def test_scrub_pii_multiple_tokens():
    pii_map = {
        "Jane Doe": "PLACEHOLDER_NAME",
        "jane@example.com": "PLACEHOLDER_EMAIL",
    }
    html = "Jane Doe, jane@example.com"
    result = scrub_pii(html, pii_map)
    assert "Jane Doe" not in result
    assert "jane@example.com" not in result
    assert "PLACEHOLDER_NAME" in result
    assert "PLACEHOLDER_EMAIL" in result


# ---------- Group B — save_fixture and scrub_file ----------

def test_save_fixture_creates_file(tmp_path):
    html = "<html><body>test</body></html>"
    saved = save_fixture(html, "seek_direct", "test_form", fixtures_dir=str(tmp_path))
    assert saved.exists()
    assert saved.read_text() == html


def test_save_fixture_creates_dirs(tmp_path):
    saved = save_fixture("x", "greenhouse", "apply", fixtures_dir=str(tmp_path))
    assert saved.parent.exists()
    assert saved.parent.name == "greenhouse"


def test_scrub_file_end_to_end(tmp_path):
    html_file = tmp_path / "raw.html"
    html_file.write_text("<form>Jane Doe jane@example.com</form>")
    with patch(
        "tools.capture_form.build_pii_map",
        return_value={"Jane Doe": "PH_NAME", "jane@example.com": "PH_EMAIL"},
    ):
        saved = scrub_file(
            str(html_file), "greenhouse", "apply", None, str(tmp_path)
        )
    content = saved.read_text()
    assert "Jane Doe" not in content
    assert "PH_NAME" in content
    assert "PH_EMAIL" in content


def test_build_pii_map_from_profile(tmp_path):
    import yaml as _yaml
    profile_path = tmp_path / "profile.yaml"
    profile_path.write_text(_yaml.safe_dump({
        "identity": {
            "name": "Alex Example",
            "email": "alex@example.com",
            "phone": "+61 400 000 000",
            "address": {"city": "Sydney", "state": "NSW", "country": "AU"},
        }
    }))
    pii = build_pii_map(str(profile_path))
    assert pii["Alex Example"] == "PLACEHOLDER_NAME"
    assert pii["alex@example.com"] == "PLACEHOLDER_EMAIL"
    assert pii["+61 400 000 000"] == "PLACEHOLDER_PHONE"
    assert pii["Sydney"] == "PLACEHOLDER_ADDRESS"


def test_build_pii_map_none_returns_empty():
    assert build_pii_map(None) == {}


# ---------- Group C — profile_diff classify ----------

def test_classify_additive():
    old = {"skills": ["python"], "claims": [{"claim_id": "c1", "verb": "built"}]}
    new = {"skills": ["python", "sql"], "claims": [{"claim_id": "c1", "verb": "built"}]}
    classification, summary = _classify(old, new)
    assert classification == "additive"
    assert "sql" in summary["added_skills"]


def test_classify_modifying():
    old = {"skills": ["python"], "claims": [{"claim_id": "c1", "verb": "built"}]}
    new = {"skills": ["python"], "claims": [{"claim_id": "c1", "verb": "developed"}]}
    classification, summary = _classify(old, new)
    assert classification == "modifying"
    assert "c1" in summary["modified_claims"]


def test_classify_deleting():
    old = {"skills": ["python", "sql"], "claims": [{"claim_id": "c1", "verb": "built"}]}
    new = {"skills": ["python"], "claims": [{"claim_id": "c1", "verb": "built"}]}
    classification, summary = _classify(old, new)
    assert classification == "deleting"
    assert "sql" in summary["deleted_skills"]


def test_classify_cosmetic_hash_match(tmp_path):
    import yaml as _yaml
    profile_data = {"skills": ["python"], "claims": [{"claim_id": "c1", "verb": "built"}]}
    cur = tmp_path / "current.yaml"
    last = tmp_path / "last.yaml"
    cur.write_text(_yaml.safe_dump(profile_data, sort_keys=True))
    last.write_text(_yaml.safe_dump(profile_data, sort_keys=True))
    db_path = str(tmp_path / "test.db")
    init_db(db_path)

    result = diff_profiles(str(cur), str(last), db_path)
    assert result == "cosmetic"

    # No row written
    conn = sqlite3.connect(db_path)
    n = conn.execute("SELECT COUNT(*) FROM profile_changes").fetchone()[0]
    conn.close()
    assert n == 0


def test_diff_profiles_modifying_flags_tailored_jobs(tmp_path):
    import yaml as _yaml
    db_path = str(tmp_path / "test.db")
    init_db(db_path)
    # Seed a tailored job
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO jobs (job_id, status, needs_retailor, created_at) "
        "VALUES (?, 'tailored', 0, datetime('now'))",
        ("job-1",),
    )
    conn.commit()
    conn.close()

    last = tmp_path / "last.yaml"
    cur = tmp_path / "current.yaml"
    last.write_text(_yaml.safe_dump(
        {"skills": ["python"], "claims": [{"claim_id": "c1", "verb": "built"}]}
    ))
    cur.write_text(_yaml.safe_dump(
        {"skills": ["python"], "claims": [{"claim_id": "c1", "verb": "developed"}]}
    ))

    result = diff_profiles(str(cur), str(last), db_path)
    assert result == "modifying"

    conn = sqlite3.connect(db_path)
    flagged = conn.execute(
        "SELECT needs_retailor FROM jobs WHERE job_id = 'job-1'"
    ).fetchone()[0]
    n_rows = conn.execute("SELECT COUNT(*) FROM profile_changes").fetchone()[0]
    conn.close()
    assert flagged == 1
    assert n_rows == 1


# ---------- Group D — LLM quality sampling DAO ----------

def test_get_pending_quality_samples_empty(tmp_path):
    db_path = str(tmp_path / "test.db")
    init_db(db_path)
    assert get_pending_quality_samples(db_path) == []


def test_get_pending_quality_samples_returns_unrated(tmp_path):
    db_path, call_id = _seed_db_with_llm_call(tmp_path)
    _insert_quality_sample(db_path, call_id)
    rows = get_pending_quality_samples(db_path)
    assert len(rows) == 1
    assert rows[0]["call_site"] == "tailor_rewrite"
    assert rows[0]["call_id"] == call_id


def test_update_quality_rating_success(tmp_path):
    db_path, call_id = _seed_db_with_llm_call(tmp_path)
    sample_id = _insert_quality_sample(db_path, call_id)
    update_quality_rating(db_path, sample_id, 4, "good")
    conn = sqlite3.connect(db_path)
    rating, notes = conn.execute(
        "SELECT human_rating, notes FROM llm_quality_samples WHERE sample_id = ?",
        (sample_id,),
    ).fetchone()
    conn.close()
    assert rating == 4
    assert notes == "good"


def test_update_quality_rating_invalid(tmp_path):
    db_path = str(tmp_path / "test.db")
    init_db(db_path)
    with pytest.raises(ValueError):
        update_quality_rating(db_path, "x", 6)
    with pytest.raises(ValueError):
        update_quality_rating(db_path, "x", 0)


def test_update_quality_rating_rated_excluded_from_pending(tmp_path):
    db_path, call_id = _seed_db_with_llm_call(tmp_path)
    sample_id = _insert_quality_sample(db_path, call_id)
    assert len(get_pending_quality_samples(db_path)) == 1
    update_quality_rating(db_path, sample_id, 3, "")
    assert get_pending_quality_samples(db_path) == []
