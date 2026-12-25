"""Gate 5b tests — Portal Health and Cost & Quality DAO functions."""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from src.dashboard.dao import (
    get_llm_call_stats,
    get_llm_spend_by_call_site,
    get_llm_spend_by_day,
    get_llm_spend_by_model,
    get_portal_health_summary,
    get_portal_recent_events,
)


def _seed_db(path: str) -> str:
    """Create tables with schema matching src/db/schema.py and return path."""
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS portal_health (
          portal_id TEXT PRIMARY KEY,
          last_smoke_test_at TIMESTAMP,
          last_smoke_test_result TEXT,
          last_dom_drift_at TIMESTAMP,
          current_status TEXT DEFAULT 'healthy',
          weighted_failure_rate REAL,
          consecutive_failures INTEGER,
          attempt_window_size INTEGER,
          last_status_transition_at TIMESTAMP,
          drift_notes TEXT,
          auto_submit_enabled BOOLEAN DEFAULT FALSE
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS portal_health_events (
          event_id TEXT PRIMARY KEY,
          portal TEXT,
          tenant_id TEXT,
          job_id TEXT,
          event_at TIMESTAMP,
          event_type TEXT,
          error_class TEXT,
          weight REAL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS llm_calls (
          call_id TEXT PRIMARY KEY,
          job_id TEXT,
          call_site TEXT,
          model TEXT,
          prompt_version TEXT,
          input_tokens INTEGER,
          output_tokens INTEGER,
          cost_usd REAL,
          latency_ms INTEGER,
          succeeded BOOLEAN,
          retry_of TEXT,
          reasoning_trace TEXT,
          created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    conn.commit()
    conn.close()
    return path


# ---------------------------------------------------------------------------
# Portal Health DAO
# ---------------------------------------------------------------------------


def test_portal_health_summary_empty(tmp_path: pytest.TempPathFactory) -> None:
    db = _seed_db(str(tmp_path / "test.db"))
    assert get_portal_health_summary(db) == []


def test_portal_health_summary_rows(tmp_path: pytest.TempPathFactory) -> None:
    db = _seed_db(str(tmp_path / "test.db"))
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO portal_health (portal_id, current_status, weighted_failure_rate, consecutive_failures) VALUES (?, ?, ?, ?)",
        [("seek", "healthy", 0.1, 0), ("lever", "degraded", 0.5, 3)],
    )
    conn.commit()
    conn.close()

    rows = get_portal_health_summary(db)
    assert len(rows) == 2
    # ASC order: lever < seek alphabetically
    assert rows[0]["portal_id"] == "lever"
    assert rows[1]["portal_id"] == "seek"


def test_portal_health_summary_columns(tmp_path: pytest.TempPathFactory) -> None:
    db = _seed_db(str(tmp_path / "test.db"))
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO portal_health (portal_id, current_status) VALUES (?, ?)",
        ("greenhouse", "healthy"),
    )
    conn.commit()
    conn.close()

    rows = get_portal_health_summary(db)
    assert len(rows) == 1
    row = rows[0]
    assert "portal_id" in row.keys()
    assert "current_status" in row.keys()


def test_portal_recent_events_empty(tmp_path: pytest.TempPathFactory) -> None:
    db = _seed_db(str(tmp_path / "test.db"))
    assert get_portal_recent_events(db, "seek") == []


def test_portal_recent_events_rows(tmp_path: pytest.TempPathFactory) -> None:
    db = _seed_db(str(tmp_path / "test.db"))
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO portal_health_events (event_id, portal, event_at, event_type, weight) VALUES (?, ?, ?, ?, ?)",
        [
            ("e1", "seek", "2026-06-27T10:00:00", "success", 1.0),
            ("e2", "seek", "2026-06-28T10:00:00", "failure", 2.0),
            ("e3", "seek", "2026-06-29T10:00:00", "success", 1.0),
            ("e4", "lever", "2026-06-29T09:00:00", "failure", 2.0),
        ],
    )
    conn.commit()
    conn.close()

    rows = get_portal_recent_events(db, "seek")
    # Only seek events, ordered DESC by event_at
    assert len(rows) == 3
    assert rows[0]["event_id"] == "e3"
    assert rows[1]["event_id"] == "e2"
    assert rows[2]["event_id"] == "e1"


def test_portal_recent_events_limit(tmp_path: pytest.TempPathFactory) -> None:
    db = _seed_db(str(tmp_path / "test.db"))
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO portal_health_events (event_id, portal, event_at, event_type, weight) VALUES (?, ?, ?, ?, ?)",
        [
            ("e1", "seek", "2026-06-27T10:00:00", "success", 1.0),
            ("e2", "seek", "2026-06-28T10:00:00", "failure", 2.0),
            ("e3", "seek", "2026-06-29T10:00:00", "success", 1.0),
        ],
    )
    conn.commit()
    conn.close()

    rows = get_portal_recent_events(db, "seek", limit=2)
    assert len(rows) == 2


# ---------------------------------------------------------------------------
# LLM Cost DAO
# ---------------------------------------------------------------------------


def test_llm_spend_by_day_empty(tmp_path: pytest.TempPathFactory) -> None:
    db = _seed_db(str(tmp_path / "test.db"))
    assert get_llm_spend_by_day(db) == []


def test_llm_spend_by_day_aggregation(tmp_path: pytest.TempPathFactory) -> None:
    db = _seed_db(str(tmp_path / "test.db"))
    yesterday = datetime.now(UTC).date() - timedelta(days=1)
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO llm_calls (call_id, model, call_site, input_tokens, output_tokens, cost_usd, latency_ms, succeeded, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("c1", "gpt-4o", "tailor", 100, 50, 0.01, 500, 1, f"{yesterday}T08:00:00"),
            ("c2", "gpt-4o", "tailor", 200, 80, 0.02, 600, 1, f"{yesterday}T09:00:00"),
        ],
    )
    conn.commit()
    conn.close()

    rows = get_llm_spend_by_day(db, days=30)
    assert len(rows) == 1
    assert abs(rows[0]["total_cost_usd"] - 0.03) < 1e-6
    assert rows[0]["call_count"] == 2


def test_llm_spend_by_day_window(tmp_path: pytest.TempPathFactory) -> None:
    db = _seed_db(str(tmp_path / "test.db"))
    yesterday = datetime.now(UTC).date() - timedelta(days=1)
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO llm_calls (call_id, model, call_site, input_tokens, output_tokens, cost_usd, latency_ms, succeeded, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("c1", "gpt-4o", "tailor", 100, 50, 0.01, 500, 1, f"{yesterday}T08:00:00"),
            # Outside the 30-day window.
            ("c2", "gpt-4o", "tailor", 200, 80, 0.02, 600, 1, f"{yesterday - timedelta(days=60)}T08:00:00"),
        ],
    )
    conn.commit()
    conn.close()

    rows = get_llm_spend_by_day(db, days=30)
    assert len(rows) == 1
    assert rows[0]["call_count"] == 1


def test_llm_spend_by_model(tmp_path: pytest.TempPathFactory) -> None:
    db = _seed_db(str(tmp_path / "test.db"))
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO llm_calls (call_id, model, call_site, input_tokens, output_tokens, cost_usd, latency_ms, succeeded, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("c1", "gpt-4o", "tailor", 100, 50, 0.05, 500, 1, "2026-06-29T08:00:00"),
            ("c2", "claude-3-5", "evaluate", 200, 80, 0.02, 600, 1, "2026-06-29T09:00:00"),
        ],
    )
    conn.commit()
    conn.close()

    rows = get_llm_spend_by_model(db)
    assert len(rows) == 2
    # ordered by total_cost_usd DESC — gpt-4o (0.05) first
    assert rows[0]["model"] == "gpt-4o"
    assert rows[1]["model"] == "claude-3-5"


def test_llm_spend_by_call_site(tmp_path: pytest.TempPathFactory) -> None:
    db = _seed_db(str(tmp_path / "test.db"))
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO llm_calls (call_id, model, call_site, input_tokens, output_tokens, cost_usd, latency_ms, succeeded, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("c1", "gpt-4o", "tailor", 100, 50, 0.10, 500, 1, "2026-06-29T08:00:00"),
            ("c2", "gpt-4o", "evaluate", 200, 80, 0.03, 600, 1, "2026-06-29T09:00:00"),
        ],
    )
    conn.commit()
    conn.close()

    rows = get_llm_spend_by_call_site(db)
    assert len(rows) == 2
    # ordered by total_cost_usd DESC — tailor (0.10) first
    assert rows[0]["call_site"] == "tailor"
    assert rows[1]["call_site"] == "evaluate"


def test_llm_call_stats_empty(tmp_path: pytest.TempPathFactory) -> None:
    db = _seed_db(str(tmp_path / "test.db"))
    stats = get_llm_call_stats(db)
    assert stats is not None
    assert stats["total_calls"] == 0
    assert stats["total_cost_usd"] == 0.0


def test_llm_call_stats_values(tmp_path: pytest.TempPathFactory) -> None:
    db = _seed_db(str(tmp_path / "test.db"))
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO llm_calls (call_id, model, call_site, input_tokens, output_tokens, cost_usd, latency_ms, succeeded, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("c1", "gpt-4o", "tailor", 100, 50, 0.01, 400, 1, "2026-06-29T08:00:00"),
            ("c2", "gpt-4o", "tailor", 200, 80, 0.02, 600, 1, "2026-06-29T09:00:00"),
            ("c3", "gpt-4o", "evaluate", 150, 60, 0.03, 500, 0, "2026-06-29T10:00:00"),
        ],
    )
    conn.commit()
    conn.close()

    stats = get_llm_call_stats(db)
    assert stats is not None
    assert stats["total_calls"] == 3
    assert abs(stats["total_cost_usd"] - 0.06) < 1e-6
    # 2 of 3 succeeded → 66.666...%
    assert abs(stats["success_rate_pct"] - (200.0 / 3.0)) < 0.01
