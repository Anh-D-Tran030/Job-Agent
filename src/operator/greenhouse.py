"""Greenhouse ATS portal handler.

Implements assert_portal, fill_form, and confirm_submission for greenhouse.io.
All Playwright locator references go through field_mapper.LOCATORS — no bare
CSS/XPath strings in fill logic.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from src.operator.base_handler import BaseHandler, ConfirmResult, FillResult
from src.operator.custom_q import classify, answer, UnknownCustomQ
from src.operator.errors import NavTimeout, ListingClosed, CaptchaBlocked, SessionExpired, UploadRejected
from src.operator.field_mapper import build_field_map, LOCATORS

logger = logging.getLogger(__name__)

# DOM markers indicating we are on a Greenhouse application form
GREENHOUSE_DOM_MARKER = '[data-source="Greenhouse"]'
GREENHOUSE_HOSTNAME = "greenhouse.io"

# Confirmation page markers
CONFIRMATION_URL_MARKER = "/confirmation"
CONFIRMATION_DOM_MARKERS = ("Application Submitted", "application has been submitted")

# Login redirect markers (session expired detection)
LOGIN_MARKERS = ("login", "signin", "sign-in")
LOGIN_DOM_TEXT = "Sign in"

# Listing closed markers
LISTING_CLOSED_MARKERS = ("position has been filled", "no longer accepting", "job is closed", "404")

# CAPTCHA markers
CAPTCHA_MARKERS = ("captcha", "are you a human", "verify you are human")

# Reference ID extraction pattern — requires # separator to avoid matching "Application Submitted"
REF_ID_PATTERN = re.compile(r"(?:Application|Reference)\s*#\s*(\w{4,})", re.IGNORECASE)


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dom_snippet(text: str, max_chars: int = 200) -> str:
    return text[:max_chars].replace("\n", " ").strip()


def _question_hash(text: str) -> str:
    return hashlib.sha256(text.lower().strip().encode()).hexdigest()[:16]


class GreenhouseHandler(BaseHandler):
    """Greenhouse ATS handler — form filling and confirmation."""

    portal_name = "greenhouse"

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    async def assert_portal(self, page: Any) -> bool:
        """Return True if page is a Greenhouse application form.

        Primary check: DOM attribute [data-source="Greenhouse"].
        Fallback: URL contains greenhouse.io.
        """
        try:
            count = await page.locator(GREENHOUSE_DOM_MARKER).count()
        except Exception:
            count = 0

        if count > 0:
            return True

        # Fallback: URL check
        url = page.url if hasattr(page, "url") else ""
        return GREENHOUSE_HOSTNAME in url

    async def fill_form(self, page: Any, profile: dict, job: dict) -> FillResult:
        """Fill all standard fields in the Greenhouse application form.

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

        # --- 1. Name fields ---
        await self._fill_if_present(page, LOCATORS["first_name"], field_map.first_name)
        await self._fill_if_present(page, LOCATORS["last_name"], field_map.last_name)

        # --- 2. Email ---
        await self._fill_if_present(page, LOCATORS["email"], field_map.email)

        # --- 3. Phone ---
        await self._fill_if_present(page, LOCATORS["phone"], field_map.phone)

        # --- 4. Location ---
        await self._fill_if_present(page, LOCATORS["location"], field_map.location)

        # --- 5. LinkedIn URL ---
        await self._fill_if_present(page, LOCATORS["linkedin_url"], field_map.linkedin_url)

        # --- 5. Website URL ---
        await self._fill_if_present(page, LOCATORS["website_url"], field_map.website_url)

        # --- 6. Resume upload ---
        await self._upload_file(page, LOCATORS["resume_upload"], str(field_map.resume_path), required=True)

        # --- 7. Cover letter upload (optional) ---
        if field_map.cover_letter_path:
            await self._upload_file(
                page, LOCATORS["cover_letter_upload"], str(field_map.cover_letter_path), required=False
            )

        # --- 8. Custom questions ---
        result = await self._handle_custom_questions(page, profile, job)
        if result == FillResult.PAUSED_CUSTOM_Q:
            return FillResult.PAUSED_CUSTOM_Q

        return FillResult.COMPLETE

    async def confirm_submission(self, page: Any, job_id: str, db: sqlite3.Connection) -> ConfirmResult:
        """Check post-submit page for confirmation evidence.

        Must be called immediately after the worker clicks the submit button.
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

        if CONFIRMATION_URL_MARKER in url:
            dom_lower = dom_text.lower()
            confirmed = any(m.lower() in dom_lower for m in CONFIRMATION_DOM_MARKERS)
            if confirmed:
                ref_id = self._extract_ref_id(dom_text)
                evidence = json.dumps({
                    "url": url,
                    "dom_snippet": _dom_snippet(dom_text),
                })
                db.execute(
                    """UPDATE jobs
                       SET external_application_id = ?,
                           submission_confirmation_method = 'url+dom',
                           submission_confirmation_evidence = ?
                       WHERE job_id = ?""",
                    (ref_id, evidence, job_id),
                )
                db.commit()
                return ConfirmResult.CONFIRMED
            else:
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

        # Login redirect → session expired
        if any(m in url_lower for m in LOGIN_MARKERS) or LOGIN_DOM_TEXT in body:
            raise SessionExpired(f"Login redirect detected: {url}")

        # Listing closed
        if any(m in body_lower for m in LISTING_CLOSED_MARKERS):
            raise ListingClosed(f"Listing closed marker found on {url}")

        # CAPTCHA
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
            # Find all label+textarea pairs on the page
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
                # Unknown question — pause job and write to greenhouse_custom_qa
                q_hash = _question_hash(label_text)
                qa_id = str(uuid.uuid4())
                try:
                    self._db.execute(
                        """INSERT OR IGNORE INTO greenhouse_custom_qa
                           (qa_id, job_id, portal, question_hash, question_text, classification)
                           VALUES (?, ?, 'greenhouse', ?, ?, 'other')""",
                        (qa_id, job_id, q_hash, label_text.strip()),
                    )
                    self._db.commit()
                except Exception as exc:
                    logger.error("Failed to insert greenhouse_custom_qa: %s", exc)
                logger.warning("Unknown custom-Q for job=%s: %r", job_id, label_text[:60])
                return FillResult.PAUSED_CUSTOM_Q

        return FillResult.COMPLETE

    @staticmethod
    def _extract_ref_id(dom_text: str) -> Optional[str]:
        match = REF_ID_PATTERN.search(dom_text)
        return match.group(1) if match else None


__all__ = ["GreenhouseHandler", "ConfirmResult", "FillResult"]
