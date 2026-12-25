"""Gate 5d tests — Profile and Logs & Traces tab DAO functions."""
from __future__ import annotations

import sqlite3

import pytest
import yaml


from src.dashboard.dao import (
    get_profile_changes,
    get_recent_llm_calls,
    get_error_class_distribution,
)


def _seed_db(path) -> str:
    db = str(path / "test.db")
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS profile_changes (
          change_id TEXT PRIMARY KEY, changed_at TIMESTAMP,
          old_hash TEXT, new_hash TEXT, diff_summary TEXT,
          classification TEXT, affected_jobs INTEGER,
          validation_passed BOOLEAN);
        CREATE TABLE IF NOT EXISTS llm_calls (
          call_id TEXT PRIMARY KEY, job_id TEXT, call_site TEXT,
          model TEXT, input_tokens INTEGER, output_tokens INTEGER,
          cost_usd REAL, latency_ms INTEGER, succeeded BOOLEAN,
          reasoning_trace TEXT,
          created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS jobs (
          job_id TEXT PRIMARY KEY, error_class TEXT);
        CREATE TABLE IF NOT EXISTS worker_heartbeat (
          worker_id TEXT PRIMARY KEY, pid INTEGER,
          current_job_id TEXT, state TEXT,
          last_beat_at TIMESTAMP, started_at TIMESTAMP);
    """)
    conn.commit()
    conn.close()
    return db


# ── get_profile_changes ───────────────────────────────────────────────────────

def test_profile_changes_empty(tmp_path):
    db = _seed_db(tmp_path)
    assert get_profile_changes(db) == []


def test_profile_changes_rows(tmp_path):
    db = _seed_db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO profile_changes VALUES ('c1','2026-06-01','h1','h2','added skills','additive',3,1)")
    conn.execute("INSERT INTO profile_changes VALUES ('c2','2026-06-10','h2','h3','removed skill','deleting',5,1)")
    conn.commit(); conn.close()
    rows = get_profile_changes(db)
    assert len(rows) == 2
    # newest first
    assert rows[0]["change_id"] == "c2"
    assert rows[1]["change_id"] == "c1"


def test_profile_changes_columns(tmp_path):
    db = _seed_db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO profile_changes VALUES ('c1','2026-06-01','h1','h2','d','additive',1,1)")
    conn.commit(); conn.close()
    row = get_profile_changes(db)[0]
    assert "change_id" in row.keys()
    assert "classification" in row.keys()
    assert "validation_passed" in row.keys()


def test_profile_changes_limit(tmp_path):
    db = _seed_db(tmp_path)
    conn = sqlite3.connect(db)
    for i in range(5):
        conn.execute(
            "INSERT INTO profile_changes VALUES (?,?,'h','h2','d','additive',1,1)",
            (f"c{i}", f"2026-06-0{i+1}"),
        )
    conn.commit(); conn.close()
    rows = get_profile_changes(db, limit=2)
    assert len(rows) == 2


# ── get_recent_llm_calls ──────────────────────────────────────────────────────

def test_llm_calls_empty(tmp_path):
    db = _seed_db(tmp_path)
    assert get_recent_llm_calls(db) == []


def test_llm_calls_rows(tmp_path):
    db = _seed_db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO llm_calls VALUES ('lc1',NULL,'evaluator_score','deepseek-r1',100,200,0.01,500,1,'trace A','2026-06-01T10:00:00')")
    conn.execute("INSERT INTO llm_calls VALUES ('lc2',NULL,'tailor_rewrite','deepseek-chat',80,150,0.005,300,1,'trace B','2026-06-02T10:00:00')")
    conn.execute("INSERT INTO llm_calls VALUES ('lc3',NULL,'evaluator_score','deepseek-r1',90,180,0.008,450,0,NULL,'2026-06-03T10:00:00')")
    conn.commit(); conn.close()
    rows = get_recent_llm_calls(db)
    assert len(rows) == 3
    # newest first
    assert rows[0]["call_id"] == "lc3"


def test_llm_calls_limit(tmp_path):
    db = _seed_db(tmp_path)
    conn = sqlite3.connect(db)
    for i in range(5):
        conn.execute(
            "INSERT INTO llm_calls VALUES (?,NULL,'evaluator','model',10,20,0.001,100,1,NULL,?)",
            (f"lc{i}", f"2026-06-0{i+1}T10:00:00"),
        )
    conn.commit(); conn.close()
    rows = get_recent_llm_calls(db, limit=2)
    assert len(rows) == 2


def test_llm_calls_has_reasoning_trace(tmp_path):
    db = _seed_db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO llm_calls VALUES ('lc1',NULL,'tailor','model',10,20,0.001,100,1,'my reasoning trace','2026-06-01T10:00:00')")
    conn.commit(); conn.close()
    rows = get_recent_llm_calls(db)
    assert rows[0]["reasoning_trace"] == "my reasoning trace"


# ── get_error_class_distribution ─────────────────────────────────────────────

def test_error_dist_empty(tmp_path):
    db = _seed_db(tmp_path)
    assert get_error_class_distribution(db) == []


def test_error_dist_rows(tmp_path):
    db = _seed_db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO jobs VALUES ('j1','TimeoutError')")
    conn.execute("INSERT INTO jobs VALUES ('j2','TimeoutError')")
    conn.execute("INSERT INTO jobs VALUES ('j3','AuthError')")
    conn.commit(); conn.close()
    rows = get_error_class_distribution(db)
    assert len(rows) == 2
    assert rows[0]["error_class"] == "TimeoutError"
    assert rows[0]["count"] == 2
    assert rows[1]["error_class"] == "AuthError"
    assert rows[1]["count"] == 1


def test_error_dist_excludes_null(tmp_path):
    db = _seed_db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO jobs VALUES ('j1', NULL)")
    conn.execute("INSERT INTO jobs VALUES ('j2', NULL)")
    conn.commit(); conn.close()
    assert get_error_class_distribution(db) == []


# ── YAML parse logic ──────────────────────────────────────────────────────────

def test_valid_yaml_parses(tmp_path):
    p = tmp_path / "profile.yaml"
    p.write_text("name: test\nversion: 1\n")
    content = p.read_text()
    parsed = yaml.safe_load(content)
    assert parsed["name"] == "test"
    assert parsed["version"] == 1


def test_invalid_yaml_raises():
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load("key: [unclosed")
