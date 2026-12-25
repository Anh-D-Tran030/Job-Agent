"""Atomic DB state-machine transitions for the Operator worker.

Every transition writes the new operator_status to DB BEFORE performing the
next external action. This ensures crash-safe resumability.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Valid operator_status values
OPERATOR_STATUSES = frozenset({
    "queued",
    "checking_session",
    "starting_browser",
    "navigating",
    "portal_asserted",
    "filling",
    "ready_for_review",
    "awaiting_review",
    "approved",
    "submitting",
    "confirming",
    "submitted",
    "rejected",
    "manual",
    "error",
    "listing_closed",
    "captcha_blocked",
    "session_expired",
    "upload_rejected",
    "submit_unknown",
    "submit_failed",
    "portal_mismatch",
    "timeout_after_partial_review",
    "browser_closed_by_human",
    "submitted_unconfirmed",
    "awaiting_session_bootstrap",
})

# States that can be safely reset to queued on worker restart
RESETTABLE_TO_QUEUED = frozenset({
    "checking_session",
    "starting_browser",
    "navigating",
    "portal_asserted",
    "filling",
})

# States that must be set to error on worker restart (human triage needed)
RESTART_TO_ERROR = frozenset({
    "ready_for_review",
    "awaiting_review",
})

# States that must be set to submit_unknown on worker restart (human reconciles)
RESTART_TO_SUBMIT_UNKNOWN = frozenset({
    "approved",
    "submitting",
    "confirming",
})


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def transition(
    job_id: str,
    new_status: str,
    db: sqlite3.Connection,
    *,
    worker_id: Optional[str] = None,
    error_class: Optional[str] = None,
    error_log: Optional[str] = None,
    screenshot_path: Optional[str] = None,
    live_url: Optional[str] = None,
    form_filled_at: Optional[str] = None,
    review_timeout_at: Optional[str] = None,
    external_application_id: Optional[str] = None,
    submission_confirmation_method: Optional[str] = None,
    submission_confirmation_evidence: Optional[str] = None,
    portal_type_confirmed: Optional[str] = None,
    **_extra: Any,
) -> None:
    """Write new operator_status to DB atomically.

    This is the ONLY function that may update operator_status.
    It must be called BEFORE any external action (browser, network, file IO).

    Args:
        job_id: Primary key of the jobs row.
        new_status: Target operator_status value.
        db: Active sqlite3 connection (WAL mode expected).
        All other kwargs: optional column updates applied in the same UPDATE.
    """
    if new_status not in OPERATOR_STATUSES:
        raise ValueError(f"Unknown operator_status: {new_status!r}")

    fields: dict[str, Any] = {"operator_status": new_status}

    if worker_id is not None:
        fields["worker_id"] = worker_id
    if error_class is not None:
        fields["error_class"] = error_class
    if error_log is not None:
        fields["error_log"] = error_log
    if screenshot_path is not None:
        fields["screenshot_path"] = screenshot_path
    if live_url is not None:
        fields["live_url"] = live_url
    if form_filled_at is not None:
        fields["form_filled_at"] = form_filled_at
    if review_timeout_at is not None:
        fields["review_timeout_at"] = review_timeout_at
    if external_application_id is not None:
        fields["external_application_id"] = external_application_id
    if submission_confirmation_method is not None:
        fields["submission_confirmation_method"] = submission_confirmation_method
    if submission_confirmation_evidence is not None:
        fields["submission_confirmation_evidence"] = submission_confirmation_evidence
    if portal_type_confirmed is not None:
        fields["portal_type_confirmed"] = portal_type_confirmed

    set_clause = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [job_id]

    db.execute(f"UPDATE jobs SET {set_clause} WHERE job_id = ?", values)
    db.commit()
    logger.debug("transition job=%s → %s", job_id, new_status)


def scan_and_resume(db: sqlite3.Connection, worker_id: str) -> dict[str, int]:
    """On worker startup, scan for rows left in intermediate states and fix them.

    Returns counts of how many rows were corrected per category.
    This must run BEFORE pulling new jobs from the queue.
    """
    counts: dict[str, int] = {
        "reset_to_queued": 0,
        "set_to_error": 0,
        "set_to_submit_unknown": 0,
    }

    # 1. Reset safe-to-retry states back to queued
    cursor = db.execute(
        "SELECT job_id FROM jobs WHERE operator_status IN ({})".format(
            ",".join("?" * len(RESETTABLE_TO_QUEUED))
        ),
        list(RESETTABLE_TO_QUEUED),
    )
    for (job_id,) in cursor.fetchall():
        db.execute(
            "UPDATE jobs SET operator_status = 'queued', worker_id = NULL WHERE job_id = ?",
            (job_id,),
        )
        counts["reset_to_queued"] += 1

    # 2. Set review-pending states to error (human must triage — never silently re-fill)
    ts = _now_utc()
    cursor = db.execute(
        "SELECT job_id FROM jobs WHERE operator_status IN ({})".format(
            ",".join("?" * len(RESTART_TO_ERROR))
        ),
        list(RESTART_TO_ERROR),
    )
    for (job_id,) in cursor.fetchall():
        db.execute(
            """UPDATE jobs
               SET operator_status = 'error',
                   error_class = 'worker_died_awaiting_review',
                   error_log = ?
               WHERE job_id = ?""",
            (f"{ts} worker restarted", job_id),
        )
        counts["set_to_error"] += 1

    # 3. Set submit-phase states to submit_unknown (human reconciles)
    cursor = db.execute(
        "SELECT job_id FROM jobs WHERE operator_status IN ({})".format(
            ",".join("?" * len(RESTART_TO_SUBMIT_UNKNOWN))
        ),
        list(RESTART_TO_SUBMIT_UNKNOWN),
    )
    for (job_id,) in cursor.fetchall():
        db.execute(
            """UPDATE jobs
               SET operator_status = 'submit_unknown',
                   error_class = 'worker_died_during_submit',
                   error_log = ?
               WHERE job_id = ?""",
            (f"{ts} worker restarted", job_id),
        )
        counts["set_to_submit_unknown"] += 1

    db.commit()
    logger.info("resumability scan: %s", counts)
    return counts


__all__ = [
    "transition",
    "scan_and_resume",
    "OPERATOR_STATUSES",
    "RESETTABLE_TO_QUEUED",
    "RESTART_TO_ERROR",
    "RESTART_TO_SUBMIT_UNKNOWN",
]
