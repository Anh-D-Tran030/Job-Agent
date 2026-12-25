"""Abstract base handler for ATS portal automation.

All portal-specific handlers (Greenhouse, Lever, etc.) must subclass BaseHandler
and implement: assert_portal, fill_form, confirm_submission.
"""

from __future__ import annotations

import enum
from abc import ABC, abstractmethod
from typing import Any


class ConfirmResult(enum.Enum):
    """Result of confirm_submission()."""
    CONFIRMED = "confirmed"
    AMBIGUOUS = "ambiguous"
    FAILED = "failed"


class FillResult(enum.Enum):
    """Result of fill_form()."""
    COMPLETE = "complete"
    PAUSED_CUSTOM_Q = "paused_custom_q"
    ERROR = "error"


class BaseHandler(ABC):
    """Abstract base for all portal handlers.

    Subclasses receive a Playwright Page object via dependency injection.
    No Playwright imports at this level — keep this module import-clean.
    """

    portal_name: str = "unknown"

    @abstractmethod
    async def assert_portal(self, page: Any) -> bool:
        """Verify the current page is the expected portal.

        Returns True if DOM markers confirm the correct ATS.
        Returns False if the page is unexpected.
        On False: set portal_mismatch state in DB and abort — do NOT fill.
        """

    @abstractmethod
    async def fill_form(self, page: Any, profile: dict, job: dict) -> FillResult:
        """Fill all form fields using the FieldMap binding.

        Must NOT reach any submit button. Stops at awaiting_review state.
        Returns FillResult.PAUSED_CUSTOM_Q if an unknown custom-Q was encountered.
        """

    @abstractmethod
    async def confirm_submission(self, page: Any, job_id: str, db: Any) -> ConfirmResult:
        """Called immediately after submit click to check result.

        Returns CONFIRMED, AMBIGUOUS, or FAILED based on URL+DOM evidence.
        """


__all__ = ["BaseHandler", "ConfirmResult", "FillResult"]
