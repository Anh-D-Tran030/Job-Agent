"""SEEK direct portal handler.

Implements assert_portal, fill_form, and confirm_submission for seek.com.au.
All Playwright locator references go through field_mapper.LOCATORS — no bare
CSS/XPath strings in fill logic.

Key difference from Lever: confirm_submission is DOM-primary (not URL-primary).
CONFIRMED when DOM contains "your application has been sent".
AMBIGUOUS when URL has /apply but DOM lacks confirmation marker.
FAILED otherwise.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from src.operator.base_handler import BaseHandler, ConfirmResult, FillResult
from src.operator.custom_q import classify, answer, UnknownCustomQ
from src.operator.errors import ListingClosed, CaptchaBlocked, SessionExpired, UploadRejected
from src.operator.field_mapper import build_field_map, LOCATORS

logger = logging.getLogger(__name__)

# DOM/URL markers
SEEK_HOSTNAME = "seek.com.au"
SEEK_DOM_MARKER = '[data-automation="apply-form"]'
SEEK_APPLY_URL_MARKER = "/apply"

# Confirmation DOM markers (lowercase — compared against dom_lower)
CONFIRMED_DOM_MARKERS = (
    "your application has been sent",
    "application has been sent",
    "successfully applied",
    "application submitted",
)

# Error state markers
LOGIN_MARKERS = ("login", "signin", "sign-in")
LISTING_CLOSED_MARKERS = (
    "job is no longer available",
    "this job is no longer available",
    "position has been filled",
    "no longer accepting",
    "404",
)
CAPTCHA_MARKERS = ("captcha", "are you a human", "verify you are human")

# SEEK application reference ID: 8–12 digit number
_APP_ID_RE = re.compile(r'\b(\d{8,12})\b')


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dom_snippet(text: str, max_chars: int = 200) -> str:
    return text[:max_chars].replace("\n", " ").strip()


def _question_hash(text: str) -> str:
    return hashlib.sha256(text.lower().strip().encode()).hexdigest()[:16]


class SeekDirectHandler(BaseHandler):
    """SEEK direct handler — form filling and confirmation."""

    portal_name = "seek_direct"

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    async def assert_portal(self, page: Any) -> bool:
        """Return True if page is a SEEK direct application form.

        Primary check: DOM attribute [data-automation="apply-form"].
        Fallback: URL contains seek.com.au.
        """
        try:
            count = await page.locator(SEEK_DOM_MARKER).count()
        except Exception:
            count = 0

        if count > 0:
            return True

        url = page.url if hasattr(page, "url") else ""
        return SEEK_HOSTNAME in url

    async def fill_form(self, page: Any, profile: dict, job: dict) -> FillResult:
        """Fill all standard fields in the SEEK application form.

        Args:
            page: Playwright Page object (dependency-injected; AsyncMock in tests).
            profile: dict from Profile.for_operator()
            job: dict-like job row

        Returns:
            FillResult.COMPLETE or FillResult.PAUSED_CUSTOM_Q
        """
        job_id = job.get("job_id") or ""

        # Detect listing-closed, captcha, session-expired before filling
        await self._check_page_state(page, job_id)

        # Build and validate field map (raises ValueError if required fields missing)
        field_map = build_field_map(profile, job)

        # Fill fields in order using seek_ prefix LOCATORS
        await self._fill_if_present(page, LOCATORS["seek_first_name"], field_map.first_name)
        await self._fill_if_present(page, LOCATORS["seek_last_name"], field_map.last_name)
        await self._fill_if_present(page, LOCATORS["seek_email"], field_map.email)
        await self._fill_if_present(page, LOCATORS["seek_phone"], field_map.phone)
        await self._fill_if_present(page, LOCATORS["seek_location"], field_map.location)
        await self._fill_if_present(page, LOCATORS["seek_linkedin_url"], field_map.linkedin_url)
        await self._fill_if_present(page, LOCATORS["seek_website_url"], field_map.website_url)

        # Resume upload (required)
        await self._upload_file(
            page, LOCATORS["seek_resume_upload"], str(field_map.resume_path), required=True
        )

        # Cover letter upload (optional)
        if field_map.cover_letter_path:
            await self._upload_file(
                page, LOCATORS["seek_cover_letter_upload"],
                str(field_map.cover_letter_path), required=False,
            )

        # Custom questions
        result = await self._handle_custom_questions(page, profile, job)
        if result == FillResult.PAUSED_CUSTOM_Q:
            return FillResult.PAUSED_CUSTOM_Q

        return FillResult.COMPLETE

    async def confirm_submission(self, page: Any, job_id: str, db: sqlite3.Connection) -> ConfirmResult:
        """Check post-submit page for confirmation evidence.

        DOM-primary: check for confirmation text first, then URL fallback.
        """
        try:
            await page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass

        url = page.url if hasattr(page, "url") else ""
        try:
            dom_text = await page.inner_text("body")
        except Exception:
            dom_text = ""

        dom_lower = dom_text.lower()
        confirmed = any(m in dom_lower for m in CONFIRMED_DOM_MARKERS)

        if confirmed:
            app_id_match = _APP_ID_RE.search(dom_text)
            app_id = app_id_match.group(1) if app_id_match else None
            if app_id:
                db.execute(
                    "UPDATE jobs SET external_application_id = ? WHERE job_id = ?",
                    (app_id, job_id),
                )
            evidence = json.dumps({
                "url": url,
                "dom_snippet": _dom_snippet(dom_text),
                "seek_app_id": app_id,
            })
            db.execute(
                """UPDATE jobs
                   SET submission_confirmation_method = 'dom',
                       submission_confirmation_evidence = ?
                   WHERE job_id = ?""",
                (evidence, job_id),
            )
            db.commit()
            return ConfirmResult.CONFIRMED

        elif SEEK_APPLY_URL_MARKER in url:
            evidence = json.dumps({"url": url})
            db.execute(
                """UPDATE jobs
                   SET submission_confirmation_method = 'url_only',
                       submission_confirmation_evidence = ?
                   WHERE job_id = ?""",
                (evidence, job_id),
            )
            db.commit()
            return ConfirmResult.AMBIGUOUS

        else:
            evidence = json.dumps({"url": url, "dom_snippet": _dom_snippet(dom_text)})
            db.execute(
                """UPDATE jobs
                   SET submission_confirmation_method = 'none',
                       submission_confirmation_evidence = ?
                   WHERE job_id = ?""",
                (evidence, job_id),
            )
            db.commit()
            return ConfirmResult.FAILED

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    async def _check_page_state(self, page: Any, job_id: str) -> None:
        """Detect error states on the current page before form interaction."""
        url = page.url if hasattr(page, "url") else ""
        try:
            body = await page.inner_text("body")
        except Exception:
            body = ""

        body_lower = body.lower()
        url_lower = url.lower()

        if any(m in url_lower for m in LOGIN_MARKERS):
            raise SessionExpired(f"Login redirect detected: {url}")

        if any(m in body_lower for m in LISTING_CLOSED_MARKERS):
            raise ListingClosed(f"Listing closed marker found on {url}")

        if any(m in body_lower for m in CAPTCHA_MARKERS):
            raise CaptchaBlocked(f"CAPTCHA detected on {url}")

    async def _fill_if_present(self, page: Any, locator_str: str, value: str) -> None:
        """Fill a text field if it exists and value is non-empty."""
        if not value:
            return
        try:
            el = page.locator(locator_str).first
            count = await page.locator(locator_str).count()
            if count > 0:
                await el.fill(value)
        except Exception as exc:
            logger.debug("_fill_if_present skipped locator=%r: %s", locator_str[:60], exc)

    async def _upload_file(
        self, page: Any, locator_str: str, file_path: str, *, required: bool
    ) -> None:
        """Set a file input value. Raises UploadRejected if required and fails."""
        try:
            count = await page.locator(locator_str).count()
            if count > 0:
                await page.locator(locator_str).first.set_input_files(file_path)
            elif required:
                raise UploadRejected(f"Required file input not found: {locator_str[:60]}")
        except UploadRejected:
            raise
        except Exception as exc:
            if required:
                raise UploadRejected(f"Upload failed for {locator_str[:60]}: {exc}") from exc
            logger.debug("Optional upload skipped: %s", exc)

    async def _handle_custom_questions(self, page: Any, profile: dict, job: dict) -> FillResult:
        """Find all custom-Q textareas, classify them, and fill or pause."""
        job_id = job.get("job_id") or ""
        try:
            labels = await page.locator("label").all()
        except Exception:
            return FillResult.COMPLETE

        for label_el in labels:
            try:
                label_text = await label_el.inner_text()
                label_for = await label_el.get_attribute("for")
            except Exception:
                continue

            if not label_text:
                continue

            # Find associated textarea
            textarea = None
            if label_for:
                try:
                    textarea = page.locator(f"textarea#{label_for}")
                    count = await textarea.count()
                    if count == 0:
                        textarea = None
                except Exception:
                    textarea = None

            if textarea is None:
                try:
                    textarea = label_el.locator("~ textarea")
                    count = await textarea.count()
                    if count == 0:
                        textarea = None
                except Exception:
                    textarea = None

            if textarea is None:
                continue

            classification = classify(label_text)

            if classification != "other":
                try:
                    rendered = answer(classification, profile, job)
                    if rendered:
                        await textarea.fill(rendered)
                except UnknownCustomQ:
                    pass
                except Exception as exc:
                    logger.warning("custom_q fill error for %r: %s", label_text[:60], exc)
            else:
                # Unknown question — pause job and write to seek_direct_custom_qa
                q_hash = _question_hash(label_text)
                qa_id = str(uuid.uuid4())
                try:
                    self._db.execute(
                        """INSERT OR IGNORE INTO seek_direct_custom_qa
                           (qa_id, job_id, portal, question_hash, question_text, classification)
                           VALUES (?, ?, 'seek_direct', ?, ?, 'other')""",
                        (qa_id, job_id, q_hash, label_text.strip()),
                    )
                    self._db.commit()
                except Exception as exc:
                    logger.error("Failed to insert seek_direct_custom_qa: %s", exc)
                logger.warning("Unknown custom-Q for job=%s: %r", job_id, label_text[:60])
                return FillResult.PAUSED_CUSTOM_Q

        return FillResult.COMPLETE


__all__ = ["SeekDirectHandler", "ConfirmResult", "FillResult"]
