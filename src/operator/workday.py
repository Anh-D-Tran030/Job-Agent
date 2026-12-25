"""Workday ATS portal handler.

Implements assert_portal, fill_form, and confirm_submission for myworkdayjobs.com.
All Playwright locator references go through field_mapper.LOCATORS — no bare
CSS/XPath strings in fill logic.

Workday-specific differences from other handlers:
- Per-tenant portal_id format: 'workday:{tenant_id}'
- confirm_submission navigates to the candidate dashboard (not URL-pattern based)
- Resume format preference is per-tenant (docx preferred, pdf fallback)
- Resume-parser correction pass after upload
- SSO popup detection raises PopupUnhandled (terminal, surface to human)
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from src.operator.base_handler import BaseHandler, ConfirmResult, FillResult
from src.operator.custom_q import classify, answer, UnknownCustomQ
from src.operator.errors import (
    ListingClosed, CaptchaBlocked, SessionExpired, UploadRejected, PopupUnhandled
)
from src.operator.field_mapper import build_field_map, LOCATORS

logger = logging.getLogger(__name__)

# Portal identification
WORKDAY_HOSTNAME = "myworkdayjobs.com"

# SSO/popup markers (checked before any form interaction)
WORKDAY_SSO_MARKERS = (
    "sign in with",
    "sso login",
    "single sign-on",
    "saml",
    "okta",
    "ping identity",
)

# Error state markers
LOGIN_MARKERS = ("login", "signin", "sign-in")
LISTING_CLOSED_MARKERS = (
    "this job is no longer available",
    "position has been filled",
    "no longer accepting",
    "404",
)
CAPTCHA_MARKERS = ("captcha", "are you a human", "verify you are human")


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dom_snippet(text: str, max_chars: int = 200) -> str:
    return text[:max_chars].replace("\n", " ").strip()


def _question_hash(text: str) -> str:
    return hashlib.sha256(text.lower().strip().encode()).hexdigest()[:16]


def _extract_tenant_id(portal_id: str) -> str:
    """Extract tenant_id from 'workday:{tenant_id}' or return '' if no colon."""
    parts = portal_id.split(":", 1)
    return parts[1] if len(parts) == 2 else ""


class WorkdayHandler(BaseHandler):
    """Workday ATS handler — per-tenant form filling and dashboard confirmation."""

    portal_name = "workday"

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    async def assert_portal(self, page: Any) -> bool:
        """Return True if page is a Workday application form."""
        try:
            url = page.url
        except Exception:
            url = ""
        return WORKDAY_HOSTNAME in url

    async def fill_form(self, page: Any, profile: dict, job: dict) -> FillResult:
        """Fill all standard fields in the Workday application form.

        Args:
            page: Playwright Page object (dependency-injected; AsyncMock in tests).
            profile: dict from Profile.for_operator()
            job: dict-like job row

        Returns:
            FillResult.COMPLETE or FillResult.PAUSED_CUSTOM_Q
        """
        job_id = job.get("job_id") or ""
        portal_id = job.get("portal_id") or job.get("portal_type_confirmed") or "workday"
        tenant_id = _extract_tenant_id(str(portal_id)) if ":" in str(portal_id) else ""

        # Detect SSO popup, listing-closed, captcha, session-expired before filling
        await self._check_page_state(page, job_id)

        # Build and validate field map (raises ValueError if required fields missing)
        field_map = build_field_map(profile, job)

        # Resume format selection (docx-preferred per tenant config)
        preferred = self._get_tenant_preferred_format(tenant_id)
        if preferred == "docx":
            resume_path = (
                job.get("tailored_resume_docx_path")
                or job.get("tailored_resume_path")
                or ""
            )
        else:
            resume_path = str(field_map.resume_path) if field_map.resume_path else ""

        if not resume_path:
            raise UploadRejected(
                f"No resume path available for job {job_id} (preferred={preferred})"
            )

        # Fill standard fields using workday_ LOCATORS
        await self._fill_if_present(page, LOCATORS["workday_first_name"], field_map.first_name)
        await self._fill_if_present(page, LOCATORS["workday_last_name"], field_map.last_name)
        await self._fill_if_present(page, LOCATORS["workday_email"], field_map.email)
        await self._fill_if_present(page, LOCATORS["workday_phone"], field_map.phone)
        await self._fill_if_present(page, LOCATORS["workday_location"], field_map.location)
        await self._fill_if_present(page, LOCATORS["workday_linkedin_url"], field_map.linkedin_url)
        await self._fill_if_present(page, LOCATORS["workday_website_url"], field_map.website_url)

        # Resume upload (required)
        await self._upload_file(
            page, LOCATORS["workday_resume_upload"], resume_path, required=True
        )

        # Cover letter upload (optional)
        if field_map.cover_letter_path:
            await self._upload_file(
                page, LOCATORS["workday_cover_letter_upload"],
                str(field_map.cover_letter_path), required=False,
            )

        # Resume-parser correction pass: read back identity fields, diff, correct
        corrections = await self._correct_prefilled_fields(page, profile, job_id)
        if corrections:
            try:
                self._db.execute(
                    "UPDATE jobs SET workday_corrections=? WHERE job_id=?",
                    (json.dumps(corrections), job_id),
                )
                self._db.commit()
            except Exception as exc:
                logger.warning("Failed to write workday_corrections for job=%s: %s", job_id, exc)

        # Custom questions
        result = await self._handle_custom_questions(page, profile, job, tenant_id)
        if result == FillResult.PAUSED_CUSTOM_Q:
            return FillResult.PAUSED_CUSTOM_Q

        return FillResult.COMPLETE

    async def confirm_submission(
        self, page: Any, job_id: str, db: sqlite3.Connection
    ) -> ConfirmResult:
        """Confirm submission via candidate dashboard row status.

        Navigates to the tenant's dashboard URL and reads back applicationStatus
        elements. Returns CONFIRMED / AMBIGUOUS / FAILED. All paths write
        submission_confirmation_method + submission_confirmation_evidence.
        """
        try:
            await page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass

        # Retrieve dashboard_url for this job's tenant
        try:
            job_row = db.execute(
                "SELECT portal_id FROM jobs WHERE job_id=?", (job_id,)
            ).fetchone()
            portal_id = job_row[0] if job_row else ""
        except Exception:
            portal_id = ""

        tenant_id = _extract_tenant_id(str(portal_id))
        dashboard_url = self._get_tenant_dashboard_url(tenant_id)

        if dashboard_url:
            try:
                await page.goto(dashboard_url, timeout=20000)
                await page.wait_for_load_state("networkidle", timeout=10000)
                try:
                    dom_text = await page.inner_text("body")
                except Exception:
                    dom_text = ""

                status_els = await page.locator(
                    LOCATORS["workday_dashboard_row_status"]
                ).all()
                status_texts: list[str] = []
                for el in status_els:
                    try:
                        status_texts.append((await el.inner_text()).strip().lower())
                    except Exception:
                        pass

                if "submitted" in status_texts:
                    evidence = json.dumps({
                        "dashboard_url": dashboard_url,
                        "status": "submitted",
                        "tenant_id": tenant_id,
                    })
                    db.execute(
                        "UPDATE jobs SET submission_confirmation_method='dashboard_row',"
                        " submission_confirmation_evidence=? WHERE job_id=?",
                        (evidence, job_id),
                    )
                    db.commit()
                    return ConfirmResult.CONFIRMED
                else:
                    evidence = json.dumps({
                        "dashboard_url": dashboard_url,
                        "statuses_found": status_texts,
                        "tenant_id": tenant_id,
                    })
                    db.execute(
                        "UPDATE jobs SET submission_confirmation_method='dashboard_row',"
                        " submission_confirmation_evidence=? WHERE job_id=?",
                        (evidence, job_id),
                    )
                    db.commit()
                    return ConfirmResult.AMBIGUOUS

            except Exception as exc:
                evidence = json.dumps({
                    "dashboard_url": dashboard_url,
                    "error": str(exc)[:200],
                })
                db.execute(
                    "UPDATE jobs SET submission_confirmation_method='none',"
                    " submission_confirmation_evidence=? WHERE job_id=?",
                    (evidence, job_id),
                )
                db.commit()
                return ConfirmResult.FAILED
        else:
            # No dashboard URL configured — cannot confirm
            url = page.url if hasattr(page, "url") else ""
            evidence = json.dumps({
                "url": url,
                "note": "no_dashboard_url_for_tenant",
                "tenant_id": tenant_id,
            })
            db.execute(
                "UPDATE jobs SET submission_confirmation_method='none',"
                " submission_confirmation_evidence=? WHERE job_id=?",
                (evidence, job_id),
            )
            db.commit()
            return ConfirmResult.FAILED

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _get_tenant_preferred_format(self, tenant_id: str) -> str:
        """Read preferred_format from workday_tenants; default 'docx'."""
        try:
            row = self._db.execute(
                "SELECT preferred_format FROM workday_tenants WHERE tenant_id=?",
                (tenant_id,),
            ).fetchone()
            return row[0] if row and row[0] else "docx"
        except Exception:
            return "docx"

    def _get_tenant_dashboard_url(self, tenant_id: str) -> Optional[str]:
        """Read dashboard_url from workday_tenants; returns None if not set."""
        try:
            row = self._db.execute(
                "SELECT dashboard_url FROM workday_tenants WHERE tenant_id=?",
                (tenant_id,),
            ).fetchone()
            return row[0] if row and row[0] else None
        except Exception:
            return None

    async def _check_page_state(self, page: Any, job_id: str) -> None:
        """Detect SSO popups and other error states before form interaction."""
        url = page.url if hasattr(page, "url") else ""
        try:
            body = await page.inner_text("body")
        except Exception:
            body = ""

        body_lower = body.lower()
        url_lower = url.lower()

        # SSO popup check — Workday-specific, checked first
        if any(m in body_lower for m in WORKDAY_SSO_MARKERS):
            raise PopupUnhandled(f"SSO popup detected on {url}")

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

    async def _correct_prefilled_fields(
        self, page: Any, profile: dict, job_id: str
    ) -> dict:
        """Read back Workday-prefilled identity fields and correct mismatches."""
        corrections: dict = {}
        identity = profile.get("identity") or {}

        name = identity.get("name", "") or ""
        name_parts = name.split(None, 1)
        first_name_expected = name_parts[0] if name_parts else ""
        last_name_expected = name_parts[1] if len(name_parts) > 1 else ""

        fields_to_check = [
            ("workday_first_name", first_name_expected),
            ("workday_last_name", last_name_expected),
            ("workday_email", identity.get("email") or ""),
            ("workday_phone", identity.get("phone") or ""),
        ]

        for locator_key, expected in fields_to_check:
            if not expected:
                continue
            try:
                locator_str = LOCATORS[locator_key]
                count = await page.locator(locator_str).count()
                if count == 0:
                    continue
                current_val = await page.locator(locator_str).first.input_value()
                if current_val and current_val.strip() != expected.strip():
                    corrections[locator_key] = {
                        "was": current_val.strip(),
                        "corrected_to": expected.strip(),
                    }
                    await page.locator(locator_str).first.fill(expected)
            except Exception as exc:
                logger.debug("_correct_prefilled_fields skipped %s: %s", locator_key, exc)

        return corrections

    async def _handle_custom_questions(
        self, page: Any, profile: dict, job: dict, tenant_id: str
    ) -> FillResult:
        """Find all custom-Q textareas, classify them, and fill or pause.

        Unknown questions are written to workday_custom_qa with tenant_id.
        """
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
                # Unknown question — pause job and write to workday_custom_qa
                q_hash = _question_hash(label_text)
                qa_id = str(uuid.uuid4())
                try:
                    self._db.execute(
                        """INSERT OR IGNORE INTO workday_custom_qa
                           (qa_id, job_id, tenant_id, question_hash, question_text, classification)
                           VALUES (?, ?, ?, ?, ?, 'other')""",
                        (qa_id, job_id, tenant_id, q_hash, label_text.strip()),
                    )
                    self._db.commit()
                except Exception as exc:
                    logger.error("Failed to insert workday_custom_qa: %s", exc)
                logger.warning("Unknown custom-Q for job=%s: %r", job_id, label_text[:60])
                return FillResult.PAUSED_CUSTOM_Q

        return FillResult.COMPLETE


__all__ = ["WorkdayHandler", "ConfirmResult", "FillResult"]
