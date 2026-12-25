"""Auto-create ghosted_30d outcomes for submitted jobs with no callback after 30 days."""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone

_CALLBACK_EVENTS = (
    "recruiter_screen_invite",
    "interview_scheduled",
    "interview_completed",
    "callback_other",
    "offer",
    "ghosted_30d",
)


def detect_ghosts(db_path: str) -> list[str]:
    """Insert ghosted_30d outcomes for eligible jobs. Returns list of new outcome_ids."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        placeholders = ",".join(f"'{e}'" for e in _CALLBACK_EVENTS)
        jobs = conn.execute(
            f"""
            SELECT j.job_id
            FROM jobs j
            WHERE j.submitted_at IS NOT NULL
              AND datetime(j.submitted_at, '+30 days') < datetime('now')
              AND NOT EXISTS (
                SELECT 1 FROM outcomes o
                WHERE o.job_id = j.job_id
                  AND o.event_type IN ({placeholders})
              )
            """
        ).fetchall()

        outcome_ids: list[str] = []
        now = datetime.now(timezone.utc).isoformat()
        for job in jobs:
            oid = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO outcomes "
                "(outcome_id, job_id, event_type, event_at, source_channel, created_at) "
                "VALUES (?, ?, 'ghosted_30d', ?, 'manual_entry', ?)",
                (oid, job["job_id"], now, now),
            )
            outcome_ids.append(oid)

        conn.commit()
        return outcome_ids
    finally:
        conn.close()
