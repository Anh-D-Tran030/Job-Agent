"""Dashboard DAO layer — ALL SQL lives here. No SQL is allowed in any other dashboard file."""
from __future__ import annotations

import sqlite3
import uuid
from typing import Optional

__all__ = [
    "get_today_jobs",
    "get_queue_jobs",
    "get_review_jobs",
    "get_job",
    "get_worker_heartbeat",
    "approve_job",
    "reject_job",
    "pause_job",
    "flag_needs_retailor",
    "get_portal_health_summary",
    "get_portal_recent_events",
    "get_llm_spend_by_day",
    "get_llm_spend_by_model",
    "get_llm_spend_by_call_site",
    "get_llm_call_stats",
    "get_funnel_counts",
    "get_ghost_rate",
    "get_time_to_first_response",
    "get_conversion_by_anzsco",
    "get_conversion_by_portal",
    "get_conversion_by_score_band",
    "get_conversion_by_source",
    "get_submittable_jobs",
    "log_outcome",
    "get_profile_changes",
    "get_recent_llm_calls",
    "get_error_class_distribution",
    "get_jobs_with_connections",
    "get_connection_drafts",
    "get_pending_quality_samples",
    "update_quality_rating",
]


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def get_today_jobs(db_path: str) -> list[sqlite3.Row]:
    """Jobs where date(created_at) = date('now', 'localtime'), ordered by created_at DESC."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT job_id, title, company, portal_type_confirmed, score, status,
                   operator_status, screenshot_path, live_url, review_timeout_at,
                   created_at
            FROM jobs
            WHERE date(created_at) = date('now', 'localtime')
            ORDER BY created_at DESC
            """
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_queue_jobs(
    db_path: str,
    *,
    portal: Optional[str] = None,
    status_filter: Optional[str] = None,
) -> list[sqlite3.Row]:
    """Jobs in the work queue (operator_status='queued' or status='tailored' with no operator_status).

    Optional portal and status_filter parameters narrow results.
    """
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT job_id, title, company, location, portal_type_confirmed, score,
                   anzsco_code, status, operator_status, tailored_resume_path,
                   cover_letter_path, apply_url, created_at, tailored_at
            FROM jobs
            WHERE (operator_status = 'queued' OR (status = 'tailored' AND operator_status IS NULL))
              AND (portal_type_confirmed = :portal OR :portal IS NULL)
            ORDER BY score DESC, created_at ASC
            """,
            {"portal": portal},
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_review_jobs(db_path: str) -> list[sqlite3.Row]:
    """Jobs in any human-review queue: awaiting_review, submit_unknown, custom_q_unknown, needs_retailor."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT job_id, title, company, portal_type_confirmed, score,
                   operator_status, error_class, error_log, screenshot_path,
                   live_url, review_timeout_at, needs_retailor, form_filled_at
            FROM jobs
            WHERE operator_status IN
                  ('awaiting_review', 'submit_unknown', 'custom_q_unknown', 'needs_retailor')
               OR needs_retailor = 1
            ORDER BY review_timeout_at ASC NULLS LAST, created_at DESC
            """
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_job(db_path: str, job_id: str) -> Optional[sqlite3.Row]:
    """Fetch a single job row by job_id. Returns None if not found."""
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return row
    finally:
        conn.close()


def get_worker_heartbeat(db_path: str) -> Optional[sqlite3.Row]:
    """Most-recent worker heartbeat row."""
    conn = _connect(db_path)
    try:
        row = conn.execute(
            """
            SELECT worker_id, pid, current_job_id, state, last_beat_at
            FROM worker_heartbeat
            ORDER BY last_beat_at DESC LIMIT 1
            """
        ).fetchone()
        return row
    finally:
        conn.close()


def approve_job(db_path: str, job_id: str) -> None:
    """Flip operator_status to 'approved'. No other fields changed."""
    conn = _connect(db_path)
    try:
        conn.execute(
            "UPDATE jobs SET operator_status = 'approved' WHERE job_id = ?",
            (job_id,),
        )
        conn.commit()
    finally:
        conn.close()


def reject_job(db_path: str, job_id: str) -> None:
    """Flip operator_status to 'rejected'. No other fields changed."""
    conn = _connect(db_path)
    try:
        conn.execute(
            "UPDATE jobs SET operator_status = 'rejected' WHERE job_id = ?",
            (job_id,),
        )
        conn.commit()
    finally:
        conn.close()


def pause_job(db_path: str, job_id: str) -> None:
    """Flip operator_status to 'manual'. No other fields changed."""
    conn = _connect(db_path)
    try:
        conn.execute(
            "UPDATE jobs SET operator_status = 'manual' WHERE job_id = ?",
            (job_id,),
        )
        conn.commit()
    finally:
        conn.close()


def flag_needs_retailor(db_path: str, job_id: str) -> None:
    """Set needs_retailor = 1 and operator_status = 'needs_retailor'."""
    conn = _connect(db_path)
    try:
        conn.execute(
            "UPDATE jobs SET needs_retailor = 1, operator_status = 'needs_retailor' WHERE job_id = ?",
            (job_id,),
        )
        conn.commit()
    finally:
        conn.close()


def get_portal_health_summary(db_path: str) -> list[sqlite3.Row]:
    """All rows from portal_health, ordered by portal_id ASC."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT portal_id, current_status, last_smoke_test_at, last_smoke_test_result,
                   weighted_failure_rate, consecutive_failures, auto_submit_enabled,
                   last_status_transition_at, drift_notes
            FROM portal_health
            ORDER BY portal_id ASC
            """
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_portal_recent_events(
    db_path: str, portal_id: str, *, limit: int = 20
) -> list[sqlite3.Row]:
    """Most-recent portal_health_events rows for a given portal."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT event_id, event_at, event_type, error_class, weight
            FROM portal_health_events
            WHERE portal = ?
            ORDER BY event_at DESC
            LIMIT ?
            """,
            (portal_id, limit),
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_llm_spend_by_day(db_path: str, *, days: int = 30) -> list[sqlite3.Row]:
    """Daily aggregated spend for the last N days."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT date(created_at) AS day,
                   COUNT(*)         AS call_count,
                   SUM(input_tokens + output_tokens) AS total_tokens,
                   SUM(cost_usd)    AS total_cost_usd
            FROM llm_calls
            WHERE created_at >= date('now', '-' || ? || ' days')
            GROUP BY day
            ORDER BY day ASC
            """,
            (days,),
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_llm_spend_by_model(db_path: str) -> list[sqlite3.Row]:
    """Per-model totals across all time."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT model,
                   COUNT(*)         AS call_count,
                   SUM(input_tokens)  AS total_input_tokens,
                   SUM(output_tokens) AS total_output_tokens,
                   SUM(cost_usd)    AS total_cost_usd,
                   AVG(latency_ms)  AS avg_latency_ms,
                   SUM(CASE WHEN succeeded = 0 THEN 1 ELSE 0 END) AS fail_count
            FROM llm_calls
            GROUP BY model
            ORDER BY total_cost_usd DESC
            """
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_llm_spend_by_call_site(db_path: str) -> list[sqlite3.Row]:
    """Per call_site (pipeline gate) totals across all time."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT call_site,
                   COUNT(*)         AS call_count,
                   SUM(input_tokens + output_tokens) AS total_tokens,
                   SUM(cost_usd)    AS total_cost_usd,
                   AVG(latency_ms)  AS avg_latency_ms
            FROM llm_calls
            GROUP BY call_site
            ORDER BY total_cost_usd DESC
            """
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_llm_call_stats(db_path: str) -> Optional[sqlite3.Row]:
    """Single-row summary: total calls, total cost, avg latency, success rate."""
    conn = _connect(db_path)
    try:
        row = conn.execute(
            """
            SELECT COUNT(*)                                           AS total_calls,
                   COALESCE(SUM(cost_usd), 0.0)                       AS total_cost_usd,
                   COALESCE(AVG(latency_ms), 0.0)                     AS avg_latency_ms,
                   COALESCE(
                     100.0 * SUM(CASE WHEN succeeded = 1 THEN 1 ELSE 0 END) / COUNT(*),
                     0.0
                   )                                                  AS success_rate_pct
            FROM llm_calls
            """
        ).fetchone()
        return row
    finally:
        conn.close()


def get_funnel_counts(db_path: str) -> sqlite3.Row:
    """Single-row funnel: scouted → scored → tailored → submitted → ats_confirmed → callback → interview → offer."""
    conn = _connect(db_path)
    try:
        row = conn.execute(
            """
            SELECT
              (SELECT COUNT(*) FROM jobs)                                        AS scouted,
              (SELECT COUNT(*) FROM jobs WHERE score >= 6)                       AS scored,
              (SELECT COUNT(*) FROM jobs WHERE tailored_at IS NOT NULL)          AS tailored,
              (SELECT COUNT(*) FROM jobs WHERE submitted_at IS NOT NULL)         AS submitted,
              (SELECT COUNT(DISTINCT job_id) FROM outcomes
               WHERE event_type = 'ats_confirmation')                           AS ats_confirmed,
              (SELECT COUNT(DISTINCT job_id) FROM outcomes
               WHERE event_type IN (
                 'recruiter_screen_invite','interview_scheduled',
                 'interview_completed','callback_other'))                        AS callback,
              (SELECT COUNT(DISTINCT job_id) FROM outcomes
               WHERE event_type IN ('interview_scheduled','interview_completed')) AS interview,
              (SELECT COUNT(DISTINCT job_id) FROM outcomes
               WHERE event_type = 'offer')                                      AS offer
            """
        ).fetchone()
        return row
    finally:
        conn.close()


def get_ghost_rate(db_path: str) -> sqlite3.Row:
    """submitted_count and ghost_count (explicit ghosted_30d OR >30d with no callback)."""
    conn = _connect(db_path)
    try:
        row = conn.execute(
            """
            SELECT
              (SELECT COUNT(DISTINCT job_id)
               FROM jobs
               WHERE submitted_at IS NOT NULL)                                   AS submitted_count,
              (SELECT COUNT(DISTINCT j.job_id)
               FROM jobs j
               WHERE j.submitted_at IS NOT NULL
                 AND (
                   EXISTS (
                     SELECT 1 FROM outcomes o
                     WHERE o.job_id = j.job_id AND o.event_type = 'ghosted_30d')
                   OR (
                     datetime(j.submitted_at, '+30 days') < datetime('now')
                     AND NOT EXISTS (
                       SELECT 1 FROM outcomes o
                       WHERE o.job_id = j.job_id
                         AND o.event_type IN (
                           'recruiter_screen_invite','interview_scheduled',
                           'interview_completed','callback_other','offer'))
                   )
                 )
              )                                                                   AS ghost_count
            """
        ).fetchone()
        return row
    finally:
        conn.close()


def get_time_to_first_response(db_path: str) -> dict:
    """Median and p90 days from submitted_at to first non-ats_confirmation outcome."""
    from datetime import datetime

    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT j.submitted_at,
                   MIN(o.event_at) AS first_response_at
            FROM jobs j
            JOIN outcomes o ON o.job_id = j.job_id
              AND o.event_type != 'ats_confirmation'
            WHERE j.submitted_at IS NOT NULL
            GROUP BY j.job_id, j.submitted_at
            """
        ).fetchall()
    finally:
        conn.close()

    deltas = []
    for row in rows:
        try:
            sub = datetime.fromisoformat(row["submitted_at"])
            resp = datetime.fromisoformat(row["first_response_at"])
            deltas.append((resp - sub).total_seconds() / 86400)
        except (TypeError, ValueError):
            continue

    deltas.sort()
    n = len(deltas)
    if n == 0:
        return {"median_days": None, "p90_days": None, "sample_size": 0}
    median = deltas[n // 2]
    p90 = deltas[int(n * 0.9)]
    return {"median_days": round(median, 1), "p90_days": round(p90, 1), "sample_size": n}


def get_conversion_by_anzsco(db_path: str) -> list[sqlite3.Row]:
    """Submitted count, callback count, conversion rate % grouped by anzsco_code."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT
              j.anzsco_code                               AS group_label,
              COUNT(DISTINCT j.job_id)                    AS submitted_count,
              COUNT(DISTINCT o.job_id)                    AS callback_count,
              ROUND(
                100.0 * COUNT(DISTINCT o.job_id)
                       / COUNT(DISTINCT j.job_id), 1)     AS conversion_rate_pct
            FROM jobs j
            LEFT JOIN outcomes o
              ON o.job_id = j.job_id
             AND o.event_type IN (
                   'recruiter_screen_invite','interview_scheduled',
                   'interview_completed','callback_other')
            WHERE j.submitted_at IS NOT NULL
            GROUP BY j.anzsco_code
            ORDER BY submitted_count DESC
            """
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_conversion_by_portal(db_path: str) -> list[sqlite3.Row]:
    """Submitted count, callback count, conversion rate % grouped by portal_type_confirmed."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT
              j.portal_type_confirmed                     AS group_label,
              COUNT(DISTINCT j.job_id)                    AS submitted_count,
              COUNT(DISTINCT o.job_id)                    AS callback_count,
              ROUND(
                100.0 * COUNT(DISTINCT o.job_id)
                       / COUNT(DISTINCT j.job_id), 1)     AS conversion_rate_pct
            FROM jobs j
            LEFT JOIN outcomes o
              ON o.job_id = j.job_id
             AND o.event_type IN (
                   'recruiter_screen_invite','interview_scheduled',
                   'interview_completed','callback_other')
            WHERE j.submitted_at IS NOT NULL
            GROUP BY j.portal_type_confirmed
            ORDER BY submitted_count DESC
            """
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_conversion_by_score_band(db_path: str) -> list[sqlite3.Row]:
    """Submitted count, callback count, conversion rate % grouped by score band (1-5/6-7/8-10/unscored)."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT
              CASE
                WHEN j.score BETWEEN 1 AND 5  THEN '1-5'
                WHEN j.score BETWEEN 6 AND 7  THEN '6-7'
                WHEN j.score BETWEEN 8 AND 10 THEN '8-10'
                ELSE 'unscored'
              END                                         AS group_label,
              COUNT(DISTINCT j.job_id)                    AS submitted_count,
              COUNT(DISTINCT o.job_id)                    AS callback_count,
              ROUND(
                100.0 * COUNT(DISTINCT o.job_id)
                       / COUNT(DISTINCT j.job_id), 1)     AS conversion_rate_pct
            FROM jobs j
            LEFT JOIN outcomes o
              ON o.job_id = j.job_id
             AND o.event_type IN (
                   'recruiter_screen_invite','interview_scheduled',
                   'interview_completed','callback_other')
            WHERE j.submitted_at IS NOT NULL
            GROUP BY group_label
            ORDER BY MIN(j.score) ASC
            """
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_conversion_by_source(db_path: str) -> list[sqlite3.Row]:
    """Submitted job count and callback count grouped by outcome source_channel."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT
              o.source_channel                            AS group_label,
              COUNT(DISTINCT o.job_id)                    AS submitted_count,
              COUNT(DISTINCT CASE
                WHEN o.event_type IN (
                  'recruiter_screen_invite','interview_scheduled',
                  'interview_completed','callback_other')
                THEN o.job_id END)                        AS callback_count,
              ROUND(
                100.0 * COUNT(DISTINCT CASE
                  WHEN o.event_type IN (
                    'recruiter_screen_invite','interview_scheduled',
                    'interview_completed','callback_other')
                  THEN o.job_id END)
                / COUNT(DISTINCT o.job_id), 1)            AS conversion_rate_pct
            FROM outcomes o
            JOIN jobs j ON j.job_id = o.job_id AND j.submitted_at IS NOT NULL
            GROUP BY o.source_channel
            ORDER BY submitted_count DESC
            """
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_submittable_jobs(db_path: str) -> list[sqlite3.Row]:
    """Submitted jobs with no outcomes yet — for the manual entry form."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT j.job_id, j.title, j.company, j.submitted_at
            FROM jobs j
            WHERE j.submitted_at IS NOT NULL
              AND NOT EXISTS (
                SELECT 1 FROM outcomes o WHERE o.job_id = j.job_id)
            ORDER BY j.submitted_at DESC
            """
        ).fetchall()
        return rows
    finally:
        conn.close()


def log_outcome(db_path: str, job_id: str, event_type: str, notes: str) -> None:
    """Insert a manual outcome row. source_channel is always 'manual_entry'."""
    conn = _connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO outcomes
              (outcome_id, job_id, event_type, event_at, source_channel, notes)
            VALUES (?, ?, ?, datetime('now'), 'manual_entry', ?)
            """,
            (str(uuid.uuid4()), job_id, event_type, notes),
        )
        conn.commit()
    finally:
        conn.close()


def get_profile_changes(db_path: str, *, limit: int = 50) -> list[sqlite3.Row]:
    """All profile_changes rows, newest first."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT change_id, changed_at, old_hash, new_hash,
                   diff_summary, classification, affected_jobs, validation_passed
            FROM profile_changes
            ORDER BY changed_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_recent_llm_calls(db_path: str, *, limit: int = 100) -> list[sqlite3.Row]:
    """Most-recent LLM call rows including reasoning_trace."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT call_id, job_id, call_site, model,
                   input_tokens, output_tokens, cost_usd,
                   latency_ms, succeeded, reasoning_trace, created_at
            FROM llm_calls
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_error_class_distribution(db_path: str) -> list[sqlite3.Row]:
    """Count of each error_class across all jobs, ordered by count DESC."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT error_class, COUNT(*) AS count
            FROM jobs
            WHERE error_class IS NOT NULL
            GROUP BY error_class
            ORDER BY count DESC
            """
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_jobs_with_connections(db_path: str) -> list[sqlite3.Row]:
    """Jobs where connections_path IS NOT NULL, ordered by created_at DESC."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT job_id, title, company, score, connections_path, created_at
            FROM jobs
            WHERE connections_path IS NOT NULL
            ORDER BY created_at DESC
            """
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_connection_drafts(db_path: str, job_id: str) -> list[sqlite3.Row]:
    """All connection_drafts rows for a job, ordered by rank ASC."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT draft_id, persona, rank, ranking_reason, message_text, word_count,
                   verified, violation_notes, model_ranking, model_draft, created_at
            FROM connection_drafts
            WHERE job_id = ?
            ORDER BY rank ASC
            """,
            (job_id,),
        ).fetchall()
        return rows
    finally:
        conn.close()


def get_pending_quality_samples(
    db_path: str, *, limit: int = 50
) -> list[sqlite3.Row]:
    """Quality samples awaiting human rating (human_rating IS NULL), newest first."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT lqs.sample_id, lqs.call_id, lqs.sampled_at,
                   lc.call_site, lc.model, lc.created_at
            FROM llm_quality_samples lqs
            JOIN llm_calls lc ON lc.call_id = lqs.call_id
            WHERE lqs.human_rating IS NULL
            ORDER BY lqs.sampled_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return rows
    finally:
        conn.close()


def update_quality_rating(
    db_path: str, sample_id: str, rating: int, notes: str = ""
) -> None:
    """Set human_rating and notes on a quality sample. rating must be 1–5."""
    if not (1 <= rating <= 5):
        raise ValueError(f"rating must be 1–5, got {rating}")
    conn = _connect(db_path)
    try:
        conn.execute(
            "UPDATE llm_quality_samples SET human_rating = ?, notes = ? "
            "WHERE sample_id = ?",
            (rating, notes, sample_id),
        )
        conn.commit()
    finally:
        conn.close()
