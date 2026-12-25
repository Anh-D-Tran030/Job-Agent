"""Session manager — pre-flight checks, session validation, and bootstrap.

bootstrap_session() is invoked via tools/bootstrap_session.py, not pytest.
check_preflight() and validate_session() are used by the worker.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

GREENHOUSE_LOGIN_URL = "https://boards.greenhouse.io"
GREENHOUSE_DASHBOARD_URL = "https://boards.greenhouse.io"
SESSION_MAX_AGE_HOURS = 12

# Login page markers — if any appear, session is expired
LOGIN_MARKERS = ("login", "signin", "sign-in")
LOGIN_DOM_TEXT = "Sign in"


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR", Path.home() / "Documents" / "job-agent-data"))


def check_preflight(job_row: dict, db: sqlite3.Connection) -> bool:
    """Run pre-flight checks before processing a job.

    Steps:
    1. Check portal_health — skip if unhealthy.
    2. Find active session — set awaiting_session_bootstrap if none.
    3. If session stale (>12h), run lightweight validation.

    Args:
        job_row: dict with at least job_id; portal assumed 'greenhouse'.
        db: Active sqlite3 connection.

    Returns:
        True if all checks pass, False if job should be skipped.
    """
    portal = "greenhouse"
    job_id = job_row["job_id"]

    # Step 1: portal health
    health_row = db.execute(
        "SELECT current_status, captcha_blocked_until FROM portal_health WHERE portal_id = ?", (portal,)
    ).fetchone()
    if health_row and health_row[0] == "unhealthy":
        logger.warning("preflight: portal=%s is unhealthy, skipping job=%s", portal, job_id)
        return False
    if health_row and health_row[1]:
        try:
            blocked_until_str = health_row[1]
            if blocked_until_str.endswith("Z"):
                blocked_until_str = blocked_until_str[:-1] + "+00:00"
            blocked_until = datetime.fromisoformat(blocked_until_str)
            if blocked_until.tzinfo is None:
                blocked_until = blocked_until.replace(tzinfo=timezone.utc)
            if _now_utc() < blocked_until:
                logger.warning(
                    "preflight: portal=%s captcha-blocked until %s, skipping job=%s",
                    portal, health_row[1], job_id,
                )
                return False
        except ValueError:
            pass

    # Step 2: active session
    session_row = db.execute(
        """SELECT session_id, storage_state_path, last_validated_at
           FROM sessions
           WHERE portal = ? AND status = 'active'
           ORDER BY last_validated_at DESC
           LIMIT 1""",
        (portal,),
    ).fetchone()

    if session_row is None:
        logger.warning("preflight: no active session for portal=%s, job=%s", portal, job_id)
        db.execute(
            "UPDATE jobs SET operator_status = 'awaiting_session_bootstrap' WHERE job_id = ?",
            (job_id,),
        )
        db.commit()
        return False

    session_id, storage_state_path, last_validated_str = session_row

    # Step 3: check staleness
    if last_validated_str:
        try:
            if last_validated_str.endswith("Z"):
                last_validated_str = last_validated_str[:-1] + "+00:00"
            last_validated = datetime.fromisoformat(last_validated_str)
            if last_validated.tzinfo is None:
                last_validated = last_validated.replace(tzinfo=timezone.utc)
        except ValueError:
            last_validated = _now_utc() - timedelta(hours=SESSION_MAX_AGE_HOURS + 1)
    else:
        last_validated = _now_utc() - timedelta(hours=SESSION_MAX_AGE_HOURS + 1)

    age_hours = (_now_utc() - last_validated).total_seconds() / 3600
    if age_hours > SESSION_MAX_AGE_HOURS:
        logger.info("preflight: session stale (%.1fh), validating", age_hours)
        valid = validate_session({"session_id": session_id, "storage_state_path": storage_state_path})
        if valid:
            db.execute(
                "UPDATE sessions SET last_validated_at = ?, validated_via = 'preflight_nav' WHERE session_id = ?",
                (_now_utc().isoformat(), session_id),
            )
            db.commit()
        else:
            db.execute("UPDATE sessions SET status = 'expired' WHERE session_id = ?", (session_id,))
            db.execute(
                "UPDATE jobs SET operator_status = 'session_expired' WHERE job_id = ?", (job_id,)
            )
            db.commit()
            return False

    return True


def validate_session(session_row: dict) -> bool:
    """Lightweight headless check that session is still logged in.

    Args:
        session_row: dict with storage_state_path.

    Returns:
        True if session appears valid, False if login redirect detected.
    """
    storage_state_path = session_row.get("storage_state_path") or ""
    if not storage_state_path or not Path(storage_state_path).exists():
        logger.warning("validate_session: storage_state not found at %s", storage_state_path)
        return False

    try:
        from playwright.sync_api import sync_playwright  # noqa: PLC0415
        headed = os.environ.get("OPERATOR_HEADED", "0") == "1"
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=not headed)
            ctx = browser.new_context(storage_state=storage_state_path)
            page = ctx.new_page()
            page.goto(GREENHOUSE_DASHBOARD_URL, timeout=15000)
            page.wait_for_load_state("networkidle", timeout=10000)
            final_url = page.url.lower()
            body_text = page.inner_text("body")
            browser.close()
        for marker in LOGIN_MARKERS:
            if marker in final_url:
                return False
        if LOGIN_DOM_TEXT in body_text:
            return False
        return True
    except Exception as exc:
        logger.error("validate_session error: %s", exc)
        return False


def bootstrap_session(portal: str = "greenhouse", headed: bool = True) -> None:
    """Launch headed Chromium, wait for human login, capture storage_state.

    This is called by tools/bootstrap_session.py — NOT by pytest.

    Args:
        portal: Portal name (default 'greenhouse').
        headed: Launch headed browser (always True for bootstrap).
    """
    from playwright.sync_api import sync_playwright  # noqa: PLC0415
    from src.db import get_db, DEFAULT_DB_PATH  # noqa: PLC0415

    data_dir = _data_dir()
    sessions_dir = data_dir / "secrets" / "portal_sessions" / portal
    sessions_dir.mkdir(parents=True, exist_ok=True)
    state_path = sessions_dir / "default.json"

    print(f"Launching Chromium for {portal} bootstrap…")
    print(f"→ Please log in manually. Waiting up to 5 minutes.")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False)
        ctx = browser.new_context()
        page = ctx.new_page()
        page.goto(GREENHOUSE_LOGIN_URL, timeout=30000)

        # Poll until URL and DOM no longer show login markers
        deadline = _now_utc() + timedelta(minutes=5)
        logged_in = False
        while _now_utc() < deadline:
            page.wait_for_timeout(2000)
            current_url = page.url.lower()
            if not any(m in current_url for m in LOGIN_MARKERS):
                try:
                    body = page.inner_text("body")
                    if LOGIN_DOM_TEXT not in body:
                        logged_in = True
                        break
                except Exception:
                    pass

        if not logged_in:
            browser.close()
            print("Bootstrap timed out — no session saved.")
            raise SystemExit(1)

        # Capture storage_state
        storage = ctx.storage_state()
        state_path.write_text(json.dumps(storage, indent=2))
        state_path.chmod(0o600)
        browser.close()

    print(f"Session saved to {state_path}")

    # Write sessions row
    db_path = os.environ.get("JOBS_DB", str(DEFAULT_DB_PATH))
    db = get_db(db_path)
    session_id = str(uuid.uuid4())
    ts = _now_utc().isoformat()
    db.execute(
        """INSERT OR REPLACE INTO sessions
           (session_id, portal, status, storage_state_path, last_validated_at, validated_via)
           VALUES (?, ?, 'active', ?, ?, 'bootstrap')""",
        (session_id, portal, str(state_path), ts),
    )
    db.commit()
    print(f"Session row inserted: {session_id}")


__all__ = ["check_preflight", "validate_session", "bootstrap_session"]
