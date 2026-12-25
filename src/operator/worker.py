"""Operator worker process — queue pull, state machine, heartbeat, resumability."""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL = 30  # seconds
REVIEW_POLL_INTERVAL = 2  # seconds
REVIEW_TIMEOUT_MINUTES = 15
DEFAULT_PORTAL = "greenhouse"


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _data_dir() -> str:
    return os.environ.get("DATA_DIR", os.path.expanduser("~/Documents/job-agent-data"))


def run_worker(
    db_path: Optional[str] = None,
    profile_path: Optional[str] = None,
    canary: bool = False,
    headed: bool = False,
) -> None:
    """Synchronous entry point that bootstraps asyncio and runs the worker loop."""
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_async_main(db_path=db_path, profile_path=profile_path, canary=canary, headed=headed))


async def _async_main(
    db_path: Optional[str],
    profile_path: Optional[str],
    canary: bool,
    headed: bool,
) -> None:
    from src.db import get_db, DEFAULT_DB_PATH  # noqa: PLC0415
    from src.profile import Profile  # noqa: PLC0415
    from src.operator.state_machine import scan_and_resume  # noqa: PLC0415
    from src.operator.session_mgr import check_preflight  # noqa: PLC0415
    from src.operator.router import get_handler  # noqa: PLC0415
    from src.operator.health import record_event, update_health_status  # noqa: PLC0415

    resolved_db = db_path or str(DEFAULT_DB_PATH)
    resolved_profile = profile_path or os.path.join(_data_dir(), "profile.yaml")

    db = get_db(resolved_db)
    from src.operator.schema import apply_operator_schema  # noqa: PLC0415
    apply_operator_schema(db)
    profile_obj = Profile.load(resolved_profile)
    profile = profile_obj.for_operator()

    worker_id = str(uuid.uuid4())
    logger.info("worker starting: id=%s db=%s", worker_id, resolved_db)

    # Resumability scan — fix any rows left in intermediate states
    counts = scan_and_resume(db, worker_id)
    logger.info("resumability: %s", counts)

    # Register heartbeat row
    db.execute(
        """INSERT OR REPLACE INTO worker_heartbeat
           (worker_id, pid, state, last_beat_at, started_at)
           VALUES (?, ?, 'idle', ?, ?)""",
        (worker_id, os.getpid(), _now_utc(), _now_utc()),
    )
    db.commit()

    # Start heartbeat task
    heartbeat_task = asyncio.create_task(_heartbeat_loop(db, worker_id))

    try:
        query = "SELECT * FROM jobs WHERE operator_status = 'queued' AND portal_type_confirmed = ?"
        params = [DEFAULT_PORTAL]
        if canary:
            query += " AND job_id IN (SELECT job_id FROM canary_jobs LIMIT 5)"

        while True:
            row = db.execute(query + " LIMIT 1", params).fetchone()
            if row is None:
                logger.info("worker: no queued jobs, sleeping 5s")
                await asyncio.sleep(5)
                continue

            # Build job dict from row
            desc = db.execute("SELECT * FROM jobs WHERE job_id = ?", (row[0],)).description
            job = dict(zip([d[0] for d in desc], row))

            await _process_job(job, db, profile, worker_id, headed)
            record_event(db, DEFAULT_PORTAL, job["job_id"], job.get("operator_status", "error"))
            update_health_status(db, DEFAULT_PORTAL)

    except KeyboardInterrupt:
        logger.info("worker: keyboard interrupt, shutting down")
    finally:
        heartbeat_task.cancel()
        db.execute(
            "UPDATE worker_heartbeat SET state = 'stopped', last_beat_at = ? WHERE worker_id = ?",
            (_now_utc(), worker_id),
        )
        db.commit()


async def _heartbeat_loop(db: object, worker_id: str) -> None:
    while True:
        await asyncio.sleep(HEARTBEAT_INTERVAL)
        try:
            db.execute(  # type: ignore[attr-defined]
                "UPDATE worker_heartbeat SET last_beat_at = ? WHERE worker_id = ?",
                (_now_utc(), worker_id),
            )
            db.commit()  # type: ignore[attr-defined]
        except Exception as exc:
            logger.warning("heartbeat write failed: %s", exc)


async def _process_job(job: dict, db: object, profile: dict, worker_id: str, headed: bool) -> None:
    """Run the full state machine for one job. Playwright imports are lazy."""
    from src.operator.state_machine import transition  # noqa: PLC0415
    from src.operator.session_mgr import check_preflight  # noqa: PLC0415
    from src.operator.router import get_handler  # noqa: PLC0415
    from src.operator.base_handler import FillResult, ConfirmResult  # noqa: PLC0415
    from src.operator.errors import OperatorError, CaptchaBlocked, NavTimeout  # noqa: PLC0415

    job_id = job["job_id"]
    portal = job.get("portal_type_confirmed") or DEFAULT_PORTAL

    transition(job_id, "checking_session", db, worker_id=worker_id)

    if not check_preflight(job, db):
        return

    handler = get_handler(portal, db)
    if handler is None:
        transition(job_id, "error", db, error_class="unsupported_portal")
        return

    try:
        from playwright.async_api import async_playwright  # noqa: PLC0415
        transition(job_id, "starting_browser", db)

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=not headed)
            ctx = await browser.new_context()
            page = await ctx.new_page()

            try:
                transition(job_id, "navigating", db)
                apply_url = job.get("apply_url") or ""
                try:
                    await page.goto(apply_url, timeout=30000)
                except NavTimeout:
                    logger.warning("NavTimeout on first attempt for job=%s, retrying once", job_id)
                    await page.goto(apply_url, timeout=30000)

                ok = await handler.assert_portal(page)
                if not ok:
                    transition(
                        job_id, "portal_mismatch", db,
                        error_class="portal_mismatch",
                        error_log=f"assert_portal failed: URL={page.url}",
                        portal_type_confirmed="manual",
                    )
                    return

                transition(job_id, "portal_asserted", db)
                transition(job_id, "filling", db)

                result = await handler.fill_form(page, profile, job)

                if result == FillResult.PAUSED_CUSTOM_Q:
                    transition(job_id, "awaiting_review", db, error_class="custom_q_unknown")
                    await _poll_for_approval(job_id, db, page, handler, is_custom_q=True)
                    return

                transition(job_id, "ready_for_review", db, form_filled_at=_now_utc())

                # Screenshot
                screenshot_dir = os.path.join(_data_dir(), "outputs", job_id)
                os.makedirs(screenshot_dir, exist_ok=True)
                screenshot_path = os.path.join(screenshot_dir, "pre_review.png")
                await page.screenshot(path=screenshot_path, full_page=True)

                transition(
                    job_id, "awaiting_review", db,
                    screenshot_path=screenshot_path,
                    live_url=page.url,
                    review_timeout_at=(
                        datetime.now(timezone.utc) + timedelta(minutes=REVIEW_TIMEOUT_MINUTES)
                    ).isoformat(),
                )

                approved = await _poll_for_approval(job_id, db, page, handler, is_custom_q=False)
                if not approved:
                    return

                # SAFETY GATE — read fresh from DB immediately before submit
                fresh = db.execute(  # type: ignore[attr-defined]
                    "SELECT operator_status FROM jobs WHERE job_id = ?", (job_id,)
                ).fetchone()
                if not fresh or fresh[0] != "approved":
                    logger.warning("submit aborted: status=%s (expected approved)", fresh)
                    return

                transition(job_id, "submitting", db)
                submit_btn = page.locator('[type="submit"]').last
                await submit_btn.click()

                transition(job_id, "confirming", db)
                confirm_result = await handler.confirm_submission(page, job_id, db)

                if confirm_result == ConfirmResult.CONFIRMED:
                    transition(job_id, "submitted", db)
                else:
                    transition(job_id, "submitted_unconfirmed", db)

            finally:
                await browser.close()

    except NavTimeout as exc:
        transition(job_id, "error", db, error_class="nav_timeout", error_log=str(exc))
    except CaptchaBlocked as exc:
        transition(job_id, "captcha_blocked", db, error_class="captcha_blocked", error_log=str(exc))
        db.execute(  # type: ignore[attr-defined]
            """UPDATE portal_health
               SET captcha_blocked_until = datetime('now', '+60 minutes')
               WHERE portal_id = ?""",
            (portal,),
        )
        db.commit()  # type: ignore[attr-defined]
    except OperatorError as exc:
        ec = getattr(exc, "error_class", "operator_error")
        transition(job_id, ec if ec in ("listing_closed", "session_expired", "upload_rejected",
                                        "portal_mismatch") else "error", db,
                   error_class=ec, error_log=str(exc))
    except Exception as exc:
        logger.exception("Unhandled error for job=%s: %s", job_id, exc)
        transition(job_id, "error", db, error_class="unhandled", error_log=str(exc))


async def _poll_for_approval(
    job_id: str, db: object, page: object, handler: object, *, is_custom_q: bool
) -> bool:
    """Poll DB every 2s until operator_status == 'approved' or timeout/rejection."""
    from src.operator.state_machine import transition  # noqa: PLC0415
    deadline = datetime.now(timezone.utc) + timedelta(minutes=REVIEW_TIMEOUT_MINUTES)
    while datetime.now(timezone.utc) < deadline:
        await asyncio.sleep(REVIEW_POLL_INTERVAL)
        row = db.execute(  # type: ignore[attr-defined]
            "SELECT operator_status FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        if not row:
            return False
        status = row[0]
        if status == "approved":
            return True
        if status in ("rejected", "manual"):
            return False
    # Timeout
    transition(job_id, "timeout_after_partial_review", db, error_class="review_timeout")
    return False


__all__ = ["run_worker"]

if __name__ == "__main__":
    from src.operator import main  # noqa: PLC0415
    main()
