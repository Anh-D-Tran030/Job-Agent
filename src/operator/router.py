"""Operator router — dispatches jobs to their portal handler by portal_type_confirmed."""

from __future__ import annotations

import logging
import sqlite3
from typing import Optional

logger = logging.getLogger(__name__)


def get_handler(portal_type: str, db: sqlite3.Connection) -> Optional[object]:
    """Return the appropriate handler instance for a portal type.

    Args:
        portal_type: Value of jobs.portal_type_confirmed (e.g. 'greenhouse').
        db: Active sqlite3 connection passed to the handler.

    Returns:
        Handler instance or None if portal type is unsupported in this gate.
    """
    if portal_type == "greenhouse":
        from src.operator.greenhouse import GreenhouseHandler  # noqa: PLC0415
        return GreenhouseHandler(db)

    if portal_type == "lever":
        from src.operator.lever import LeverHandler  # noqa: PLC0415
        return LeverHandler(db)

    if portal_type == "seek_direct":
        from src.operator.seek_direct import SeekDirectHandler  # noqa: PLC0415
        return SeekDirectHandler(db)

    if portal_type == "workday":
        from src.operator.workday import WorkdayHandler  # noqa: PLC0415
        return WorkdayHandler(db)

    logger.warning("router: unsupported portal_type=%r — no handler available", portal_type)
    return None


__all__ = ["get_handler"]
