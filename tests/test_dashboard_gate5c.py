"""Gate 5c tests — Outcomes tab DAO functions."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.dashboard.dao import (
    get_conversion_by_anzsco,
    get_conversion_by_portal,
    get_conversion_by_score_band,
    get_conversion_by_source,
    get_funnel_counts,
    get_ghost_rate,
    get_submittable_jobs,
    get_time_to_first_response,
    log_outcome,
)


def _seed_db(path) -> str:
    db = str(path / "test.db")
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS jobs (
          job_id TEXT PRIMARY KEY,
          title TEXT,
          company TEXT,
          score INTEGER,
          anzsco_code TEXT,
          portal_type_confirmed TEXT,
          submitted_at TIMESTAMP,
          tailored_at TIMESTAMP,
          created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS outcomes (
          outcome_id TEXT PRIMARY KEY,
          job_id TEXT,
          event_type TEXT,
          event_at TIMESTAMP,
          source_channel TEXT,
          notes TEXT,
          created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    conn.commit()
    conn.close()
    return db


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()

def _days_ago(n: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=n)).isoformat()


# ── Funnel ────────────────────────────────────────────────────────────────────

def test_funnel_empty(tmp_path):
    db = _seed_db(tmp_path)
    f = get_funnel_counts(db)
    assert f["scouted"] == 0
    assert f["offer"] == 0


def test_funnel_scouted_scored(tmp_path):
    db = _seed_db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO jobs VALUES ('j1','T','C',8,'224115','greenhouse',NULL,NULL,NULL)")
    conn.execute("INSERT INTO jobs VALUES ('j2','T','C',4,'224114','lever',NULL,NULL,NULL)")
    conn.execute("INSERT INTO jobs VALUES ('j3','T','C',7,'261313','seek_direct',NULL,NULL,NULL)")
    conn.commit(); conn.close()
    f = get_funnel_counts(db)
    assert f["scouted"] == 3
    assert f["scored"] == 2


def test_funnel_submitted_callback(tmp_path):
    db = _seed_db(tmp_path)
    now = _now()
    conn = sqlite3.connect(db)
    conn.execute(f"INSERT INTO jobs VALUES ('j1','T','C',7,'224115','greenhouse','{now}','{now}',NULL)")
    conn.execute(f"INSERT INTO jobs VALUES ('j2','T','C',8,'261313','lever','{now}','{now}',NULL)")
    conn.execute("INSERT INTO outcomes VALUES ('o1','j1','recruiter_screen_invite','2026-06-01','email',NULL,NULL)")
    conn.commit(); conn.close()
    f = get_funnel_counts(db)
    assert f["submitted"] == 2
    assert f["callback"] == 1


# ── Ghost rate ────────────────────────────────────────────────────────────────

def test_ghost_rate_empty(tmp_path):
    db = _seed_db(tmp_path)
    g = get_ghost_rate(db)
    assert g["submitted_count"] == 0
    assert g["ghost_count"] == 0


def test_ghost_rate_explicit_ghosted(tmp_path):
    db = _seed_db(tmp_path)
    now = _now()
    conn = sqlite3.connect(db)
    conn.execute(f"INSERT INTO jobs VALUES ('j1','T','C',7,'224115','greenhouse','{now}',NULL,NULL)")
    conn.execute("INSERT INTO outcomes VALUES ('o1','j1','ghosted_30d','2026-06-20','manual_entry',NULL,NULL)")
    conn.commit(); conn.close()
    g = get_ghost_rate(db)
    assert g["ghost_count"] == 1


def test_ghost_rate_implicit_30d(tmp_path):
    db = _seed_db(tmp_path)
    old = _days_ago(35)
    conn = sqlite3.connect(db)
    conn.execute(f"INSERT INTO jobs VALUES ('j1','T','C',7,'224115','greenhouse','{old}',NULL,NULL)")
    conn.commit(); conn.close()
    g = get_ghost_rate(db)
    assert g["ghost_count"] == 1


def test_ghost_rate_not_ghosted(tmp_path):
    db = _seed_db(tmp_path)
    old = _days_ago(35)
    conn = sqlite3.connect(db)
    conn.execute(f"INSERT INTO jobs VALUES ('j1','T','C',7,'224115','greenhouse','{old}',NULL,NULL)")
    conn.execute("INSERT INTO outcomes VALUES ('o1','j1','recruiter_screen_invite','2026-06-20','email',NULL,NULL)")
    conn.commit(); conn.close()
    g = get_ghost_rate(db)
    assert g["ghost_count"] == 0


# ── Time to first response ────────────────────────────────────────────────────

def test_ttr_empty(tmp_path):
    db = _seed_db(tmp_path)
    r = get_time_to_first_response(db)
    assert r["median_days"] is None
    assert r["p90_days"] is None
    assert r["sample_size"] == 0


def test_ttr_values(tmp_path):
    db = _seed_db(tmp_path)
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    conn = sqlite3.connect(db)
    # 3 jobs: 1-day, 5-day, 10-day response
    for i, (jid, days) in enumerate([("j1", 1), ("j2", 5), ("j3", 10)]):
        sub = base.isoformat()
        resp = (base + timedelta(days=days)).isoformat()
        conn.execute(f"INSERT INTO jobs VALUES ('{jid}','T','C',7,'224115','greenhouse','{sub}',NULL,NULL)")
        conn.execute(f"INSERT INTO outcomes VALUES ('o{i}','{jid}','recruiter_screen_invite','{resp}','email',NULL,NULL)")
    conn.commit(); conn.close()
    r = get_time_to_first_response(db)
    assert r["sample_size"] == 3
    assert r["median_days"] == 5.0   # middle of [1, 5, 10]
    assert r["p90_days"] == 10.0     # int(3 * 0.9) = 2 → index 2 → 10


# ── Conversion breakdowns ─────────────────────────────────────────────────────

def test_conversion_by_anzsco(tmp_path):
    db = _seed_db(tmp_path)
    now = _now()
    conn = sqlite3.connect(db)
    conn.execute(f"INSERT INTO jobs VALUES ('j1','T','C',7,'224115','greenhouse','{now}',NULL,NULL)")
    conn.execute(f"INSERT INTO jobs VALUES ('j2','T','C',8,'261313','lever','{now}',NULL,NULL)")
    conn.execute("INSERT INTO outcomes VALUES ('o1','j1','recruiter_screen_invite','2026-06-20','email',NULL,NULL)")
    conn.commit(); conn.close()
    rows = get_conversion_by_anzsco(db)
    assert len(rows) == 2
    # row with callback should have callback_count=1
    cb_row = next(r for r in rows if r["group_label"] == "224115")
    assert cb_row["callback_count"] == 1
    no_cb_row = next(r for r in rows if r["group_label"] == "261313")
    assert no_cb_row["callback_count"] == 0


def test_conversion_by_portal(tmp_path):
    db = _seed_db(tmp_path)
    now = _now()
    conn = sqlite3.connect(db)
    conn.execute(f"INSERT INTO jobs VALUES ('j1','T','C',7,'224115','greenhouse','{now}',NULL,NULL)")
    conn.execute(f"INSERT INTO jobs VALUES ('j2','T','C',8,'261313','lever','{now}',NULL,NULL)")
    conn.commit(); conn.close()
    rows = get_conversion_by_portal(db)
    assert len(rows) == 2
    portals = {r["group_label"] for r in rows}
    assert "greenhouse" in portals and "lever" in portals


def test_conversion_by_score_band(tmp_path):
    db = _seed_db(tmp_path)
    now = _now()
    conn = sqlite3.connect(db)
    conn.execute(f"INSERT INTO jobs VALUES ('j1','T','C',4,'224115','greenhouse','{now}',NULL,NULL)")
    conn.execute(f"INSERT INTO jobs VALUES ('j2','T','C',7,'261313','lever','{now}',NULL,NULL)")
    conn.execute(f"INSERT INTO jobs VALUES ('j3','T','C',9,'224114','seek_direct','{now}',NULL,NULL)")
    conn.commit(); conn.close()
    rows = get_conversion_by_score_band(db)
    bands = {r["group_label"] for r in rows}
    assert "1-5" in bands
    assert "6-7" in bands
    assert "8-10" in bands


def test_conversion_by_source(tmp_path):
    db = _seed_db(tmp_path)
    now = _now()
    conn = sqlite3.connect(db)
    conn.execute(f"INSERT INTO jobs VALUES ('j1','T','C',7,'224115','greenhouse','{now}',NULL,NULL)")
    conn.execute(f"INSERT INTO jobs VALUES ('j2','T','C',8,'261313','lever','{now}',NULL,NULL)")
    conn.execute("INSERT INTO outcomes VALUES ('o1','j1','recruiter_screen_invite','2026-06-20','email',NULL,NULL)")
    conn.execute("INSERT INTO outcomes VALUES ('o2','j2','auto_rejection','2026-06-21','ats_dashboard',NULL,NULL)")
    conn.commit(); conn.close()
    rows = get_conversion_by_source(db)
    assert len(rows) == 2
    channels = {r["group_label"] for r in rows}
    assert "email" in channels and "ats_dashboard" in channels


# ── Submittable jobs & log_outcome ────────────────────────────────────────────

def test_submittable_jobs_excludes_with_outcomes(tmp_path):
    db = _seed_db(tmp_path)
    now = _now()
    conn = sqlite3.connect(db)
    conn.execute(f"INSERT INTO jobs VALUES ('j1','T','C',7,'224115','greenhouse','{now}',NULL,NULL)")
    conn.execute(f"INSERT INTO jobs VALUES ('j2','T','C',8,'261313','lever','{now}',NULL,NULL)")
    conn.execute("INSERT INTO outcomes VALUES ('o1','j1','ats_confirmation','2026-06-20','ats_dashboard',NULL,NULL)")
    conn.commit(); conn.close()
    rows = get_submittable_jobs(db)
    assert len(rows) == 1
    assert rows[0]["job_id"] == "j2"


def test_log_outcome_inserts_row(tmp_path):
    db = _seed_db(tmp_path)
    now = _now()
    conn = sqlite3.connect(db)
    conn.execute(f"INSERT INTO jobs VALUES ('j1','T','C',7,'224115','greenhouse','{now}',NULL,NULL)")
    conn.commit(); conn.close()
    log_outcome(db, "j1", "recruiter_screen_invite", "Great call")
    conn = sqlite3.connect(db)
    row = conn.execute("SELECT * FROM outcomes WHERE job_id = 'j1'").fetchone()
    conn.close()
    assert row is not None
    assert row[2] == "recruiter_screen_invite"   # event_type
    assert row[4] == "manual_entry"              # source_channel
    assert row[5] == "Great call"                # notes
