"""Typed error classes for the Operator agent.

All portal-automation errors inherit from OperatorError.
Each class carries an error_class string that maps directly to the jobs.error_class column.
"""

from __future__ import annotations

import functools
import logging
from typing import Any, Callable

logger = logging.getLogger(__name__)


class OperatorError(Exception):
    """Base class for all Operator errors."""
    error_class: str = "operator_error"


class NavTimeout(OperatorError):
    """page.goto() or wait_for_load_state() exceeded timeout."""
    error_class = "nav_timeout"


class BrowserCrash(OperatorError):
    """Playwright browser process died unexpectedly."""
    error_class = "browser_crash"


class ListingClosed(OperatorError):
    """Apply URL returned 404 or 'position filled' DOM marker."""
    error_class = "listing_closed"


class CaptchaBlocked(OperatorError):
    """CAPTCHA detected; portal must be paused for 60 min."""
    error_class = "captcha_blocked"


class SessionExpired(OperatorError):
    """Login redirect detected during navigation or pre-flight."""
    error_class = "session_expired"


class UploadRejected(OperatorError):
    """File upload returned an explicit rejection from the portal."""
    error_class = "upload_rejected"


class PortalMismatch(OperatorError):
    """assert_portal() returned False — wrong ATS on this URL."""
    error_class = "portal_mismatch"


class UnknownCustomQ(OperatorError):
    """Custom question did not match any taxonomy category."""
    error_class = "custom_q_unknown"

    def __init__(self, question_text: str) -> None:
        super().__init__(question_text)
        self.question_text = question_text


class SubmitValidationFailed(OperatorError):
    """Portal returned a validation error after submit click."""
    error_class = "submit_validation_failed"


class PopupUnhandled(OperatorError):
    """Raised when an SSO or unexpected popup is detected that cannot be auto-dismissed.
    Surface to human via dashboard workday_observe_assist queue."""
    error_class = "popup_unhandled"


# Terminal errors that must NOT be retried automatically
TERMINAL_ERROR_CLASSES = frozenset({
    "listing_closed",
    "captcha_blocked",
    "session_expired",
    "upload_rejected",
    "portal_mismatch",
    "submit_validation_failed",
    "popup_unhandled",
})


def handle_errors(job_id: str, db: Any) -> Callable:
    """Decorator: catch OperatorError subclasses, write error state to DB, re-raise.

    Usage::

        @handle_errors(job_id, db)
        async def fill_form(page, profile, job):
            ...
    """
    def decorator(fn: Callable) -> Callable:
        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return await fn(*args, **kwargs)
            except OperatorError as exc:
                error_class = getattr(exc, "error_class", "operator_error")
                logger.error("OperatorError job=%s class=%s: %s", job_id, error_class, exc)
                # Caller is responsible for writing DB state; re-raise so caller can decide
                raise
        return wrapper
    return decorator


__all__ = [
    "OperatorError",
    "NavTimeout",
    "BrowserCrash",
    "ListingClosed",
    "CaptchaBlocked",
    "SessionExpired",
    "UploadRejected",
    "PortalMismatch",
    "UnknownCustomQ",
    "SubmitValidationFailed",
    "PopupUnhandled",
    "TERMINAL_ERROR_CLASSES",
    "handle_errors",
]
