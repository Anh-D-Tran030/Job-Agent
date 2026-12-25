"""Operator agent — browser-automation form-filling for ATS portals.

Entry point: python -m src.operator.worker
"""

from __future__ import annotations

import argparse
import sys


def main() -> None:
    """CLI entry point: python -m src.operator.worker is the primary invocation."""
    parser = argparse.ArgumentParser(
        prog="python -m src.operator.worker",
        description="Operator worker: fills ATS application forms and awaits human review.",
    )
    parser.add_argument("--db", default=None, help="Path to jobs.db (default: DATA_DIR/jobs.db)")
    parser.add_argument("--profile", default=None, help="Path to profile.yaml")
    parser.add_argument("--canary", action="store_true", help="Run canary mode (5 pre-seeded jobs)")
    parser.add_argument("--headed", action="store_true", help="Force headed browser (default: headless)")
    args = parser.parse_args()

    # Import lazily so Playwright is not imported at module-level
    from src.operator.worker import run_worker  # noqa: PLC0415
    run_worker(
        db_path=args.db,
        profile_path=args.profile,
        canary=args.canary,
        headed=args.headed,
    )


__all__ = ["main"]
