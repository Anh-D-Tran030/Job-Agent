"""Connections DAO — all SQL for connection_drafts table lives here."""
from __future__ import annotations

import json
import sqlite3
from typing import Optional


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def insert_draft(
    db_path: str,
    draft_id: str,
    job_id: str,
    persona: str,
    rank: int,
    ranking_reason: Optional[str],
    message_text: str,
    word_count: int,
    verified: bool,
    violation_notes: Optional[list],
    model_ranking: Optional[str],
    model_draft: Optional[str],
) -> None:
    """INSERT OR REPLACE a connection_drafts row."""
    violation_json = json.dumps(violation_notes) if violation_notes is not None else None
    conn = _connect(db_path)
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO connection_drafts
              (draft_id, job_id, persona, rank, ranking_reason, message_text,
               word_count, verified, violation_notes, model_ranking, model_draft)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                draft_id, job_id, persona, rank, ranking_reason, message_text,
                word_count, int(verified), violation_json, model_ranking, model_draft,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def get_drafts_for_job(db_path: str, job_id: str) -> list[sqlite3.Row]:
    """SELECT all connection_drafts rows for a job, ordered by rank ASC."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT draft_id, job_id, persona, rank, ranking_reason, message_text,
                   word_count, verified, violation_notes, model_ranking, model_draft,
                   created_at
            FROM connection_drafts
            WHERE job_id = ?
            ORDER BY rank ASC
            """,
            (job_id,),
        ).fetchall()
        return rows
    finally:
        conn.close()
