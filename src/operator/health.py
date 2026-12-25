"""Portal health tracking — sliding-window failure rate and status transitions.

Health status is written atomically to the portal_health table before returning
to the caller. auto_submit_enabled is never set to TRUE in this gate.
"""

from __future__ import annotations

import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

# Event types that count toward the weighted failure-rate window
WEIGHTED_EVENT_TYPES = frozenset({"success", "handler_failure", "submit_unknown", "validation_post_submit"})

# Event types excluded from the weighted window (transient / external factors)
EXCLUDED_EVENT_TYPES = frozenset({"listing_gone", "captcha", "session", "upload_rejected", "transient"})

# Maps operator_status / error_class to event_type for portal_health_events
OPERATOR_STATUS_TO_EVENT: dict[str, str] = {
    "submitted": "success",
    "submit_failed": "handler_failure",
    "submit_unknown": "submit_unknown",
    "portal_mismatch": "handler_failure",
    "captcha_blocked": "captcha",
    "session_expired": "session",
    "listing_closed": "listing_gone",
    "upload_rejected": "upload_rejected",
    "nav_timeout": "transient",
    "browser_crash": "transient",
    "error": "handler_failure",
}

WINDOW_SIZE = 20
DEGRADE_RATE = 0.20
UNHEALTHY_RATE = 0.40
DEGRADE_CONSEC = 3
UNHEALTHY_CONSEC = 5
RECOVER_CONSEC = 10


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def record_event(
    db: sqlite3.Connection,
    portal: str,
    job_id: str,
    operator_status: str,
    error_class: Optional[str] = None,
    weight: float = 1.0,
) -> None:
    """Insert a portal_health_events row for a completed job attempt."""
    event_type = OPERATOR_STATUS_TO_EVENT.get(operator_status)
    if event_type is None and error_class:
        event_type = OPERATOR_STATUS_TO_EVENT.get(error_class)
    if event_type is None:
        event_type = "handler_failure"

    event_id = str(uuid.uuid4())
    db.execute(
        """INSERT INTO portal_health_events
           (event_id, portal, job_id, event_at, event_type, error_class, weight)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (event_id, portal, job_id, _now_utc(), event_type, error_class, weight),
    )
    db.commit()
    logger.debug("portal_health_event portal=%s type=%s", portal, event_type)


def _compute_metrics(db: sqlite3.Connection, portal: str) -> tuple[float, int]:
    """Compute weighted_failure_rate and consecutive_failures for the portal.

    Returns:
        (weighted_failure_rate, consecutive_failures)
    """
    # Sliding window: last WINDOW_SIZE events in weighted set
    rows = db.execute(
        """SELECT event_type, weight FROM portal_health_events
           WHERE portal = ? AND event_type IN ({})
           ORDER BY event_at DESC
           LIMIT ?""".format(",".join("?" * len(WEIGHTED_EVENT_TYPES))),
        [portal] + list(WEIGHTED_EVENT_TYPES) + [WINDOW_SIZE],
    ).fetchall()

    total_weight = sum(r[1] for r in rows)
    if total_weight == 0 or len(rows) < 1:
        weighted_failure_rate = 0.0
    else:
        failure_weight = sum(r[1] for r in rows if r[0] != "success")
        weighted_failure_rate = failure_weight / total_weight

    # Consecutive failures: all recent events (not just weighted set), from newest
    all_recent = db.execute(
        """SELECT event_type FROM portal_health_events
           WHERE portal = ?
           ORDER BY event_at DESC
           LIMIT 20""",
        (portal,),
    ).fetchall()

    consecutive_failures = 0
    for (etype,) in all_recent:
        if etype == "success":
            break
        consecutive_failures += 1

    return weighted_failure_rate, consecutive_failures


def update_health_status(db: sqlite3.Connection, portal: str) -> str:
    """Recompute and write the portal's health status after a new event.

    Returns the new current_status string.
    """
    rate, consec = _compute_metrics(db, portal)

    # Fetch current status
    row = db.execute(
        "SELECT current_status FROM portal_health WHERE portal_id = ?", (portal,)
    ).fetchone()
    current = row[0] if row else "healthy"

    # Determine new status via transition rules
    new_status = current

    if current == "healthy":
        sample_count = db.execute(
            "SELECT COUNT(*) FROM portal_health_events WHERE portal = ? AND event_type IN ({})".format(
                ",".join("?" * len(WEIGHTED_EVENT_TYPES))
            ),
            [portal] + list(WEIGHTED_EVENT_TYPES),
        ).fetchone()[0]
        if (rate >= DEGRADE_RATE and sample_count >= 10) or consec >= DEGRADE_CONSEC:
            new_status = "degraded"

    elif current == "degraded":
        if rate >= UNHEALTHY_RATE or consec >= UNHEALTHY_CONSEC:
            new_status = "unhealthy"
        else:
            # Check for 10 consecutive successes since last degrade event
            recent = db.execute(
                """SELECT event_type FROM portal_health_events
                   WHERE portal = ?
                   ORDER BY event_at DESC
                   LIMIT ?""",
                (portal, RECOVER_CONSEC),
            ).fetchall()
            if (
                len(recent) >= RECOVER_CONSEC
                and all(r[0] == "success" for r in recent)
            ):
                new_status = "healthy"

    # unhealthy → degraded requires human-initiated canary (out of Gate 4a scope)

    ts = _now_utc()
    if row is None:
        db.execute(
            """INSERT INTO portal_health
               (portal_id, current_status, weighted_failure_rate, consecutive_failures,
                last_status_transition_at, auto_submit_enabled)
               VALUES (?, ?, ?, ?, ?, FALSE)""",
            (portal, new_status, rate, consec, ts if new_status != current else None),
        )
    else:
        db.execute(
            """UPDATE portal_health
               SET current_status = ?,
                   weighted_failure_rate = ?,
                   consecutive_failures = ?,
                   last_status_transition_at = CASE WHEN current_status != ? THEN ? ELSE last_status_transition_at END
               WHERE portal_id = ?""",
            (new_status, rate, consec, new_status, ts, portal),
        )
    db.commit()

    if new_status != current:
        logger.warning("portal_health transition portal=%s %s → %s", portal, current, new_status)

    return new_status


__all__ = [
    "record_event",
    "update_health_status",
    "OPERATOR_STATUS_TO_EVENT",
    "WEIGHTED_EVENT_TYPES",
    "WINDOW_SIZE",
]
