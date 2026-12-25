"""Portal re-scrape: identify submitted jobs needing a status check and record results.

Actual headed-browser scraping is not implemented here — it requires an active
Playwright session and ATS-specific selectors. This module provides the query
layer (which jobs need re-scraping) and the persistence layer (recording results).
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Optional

# Portals where re-scraping is feasible (have operator handlers with session support)
RESCRAPE_SUPPORTED_PORTALS = {"greenhouse", "lever", "seek_direct", "workday"}


def get_jobs_needing_rescrape(db_path: str, *, interval_days: int = 7) -> list[dict]:
    """Return submitted jobs without terminal outcome not re-scraped within interval_days."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"""
            SELECT j.job_id, j.portal_type_confirmed, j.apply_url,
                   j.external_application_id, j.last_reconciled_at
            FROM jobs j
            WHERE j.submitted_at IS NOT NULL
              AND j.terminal_outcome IS NULL
              AND (
                j.last_reconciled_at IS NULL
                OR datetime(j.last_reconciled_at, '+{interval_days} days') < datetime('now')
              )
            ORDER BY j.submitted_at ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def record_rescrape_result(
    db_path: str,
    job_id: str,
    result: Optional[str],
) -> None:
    """Stamp last_reconciled_at and store reconciliation_result for a job."""
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE jobs SET last_reconciled_at=?, reconciliation_result=? WHERE job_id=?",
            (now, result, job_id),
        )
        conn.commit()
    finally:
        conn.close()
