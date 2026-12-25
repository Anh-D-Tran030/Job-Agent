"""Orchestrator — chains Scout → Evaluate → Tailor → Operator queue.

Usage:
    python main.py --all [--dry-run] [--db PATH] [--profile PATH] [--limit N]
    python main.py --scout [--dry-run]
    python main.py --evaluate [--limit N]
    python main.py --tailor [--dry-run] [--limit N]
    python main.py --operator

Import style (affects test patching):
    from src import scout as _scout_mod   → patch 'main._scout_mod.run'
    from src import evaluator as _eval_mod → patch 'main._eval_mod.run'
    from src import tailor as _tailor_mod  → patch 'main._tailor_mod.run'
    from src.operator import worker as _worker_mod → patch 'main._worker_mod.run_worker'
"""

from __future__ import annotations

import argparse
import logging
import os
import sqlite3
import sys

from src import scout as _scout_mod
from src import evaluator as _eval_mod
from src import tailor as _tailor_mod
from src.operator import worker as _worker_mod
from src.db import init_db

logger = logging.getLogger(__name__)

DATA_DIR = os.environ.get("DATA_DIR", os.path.expanduser("~/Documents/job-agent-data"))


def _resolve_db(args: argparse.Namespace) -> str:
    return args.db or os.path.join(DATA_DIR, "jobs.db")


def _resolve_profile(args: argparse.Namespace) -> str:
    return args.profile or os.path.join(DATA_DIR, "profile.yaml")


def _run_scout(args: argparse.Namespace) -> None:
    db_path = _resolve_db(args)
    profile_path = _resolve_profile(args)
    result = _scout_mod.run(db_path=db_path, profile_path=profile_path, dry_run=args.dry_run)
    print(
        f"[Scout] inserted={result.inserted} "
        f"updated_active={result.updated_active} "
        f"skipped={result.skipped}"
    )


def _run_evaluate(args: argparse.Namespace) -> None:
    db_path = _resolve_db(args)
    profile_path = _resolve_profile(args)
    # Evaluator has no dry_run flag — skip in dry-run mode to avoid live LLM calls
    if args.dry_run:
        print("[Evaluate] skipped (dry-run mode — Evaluator has no safe no-op path)")
        return
    kwargs: dict = {"db_path": db_path, "profile_path": profile_path}
    if args.limit is not None:
        kwargs["limit"] = args.limit
    result = _eval_mod.run(**kwargs)
    scored = result.get("scored", 0) if isinstance(result, dict) else getattr(result, "scored", 0)
    errors = result.get("errors", 0) if isinstance(result, dict) else getattr(result, "errors", 0)
    print(f"[Evaluate] scored={scored} errors={errors}")


def _run_tailor(args: argparse.Namespace) -> None:
    db_path = _resolve_db(args)
    profile_path = _resolve_profile(args)
    kwargs: dict = {
        "db_path": db_path,
        "profile_path": profile_path,
        "dry_run": args.dry_run,
    }
    if args.limit is not None:
        kwargs["limit"] = args.limit
    result = _tailor_mod.run(**kwargs)
    print(
        f"[Tailor] tailored={result.tailored} "
        f"cover_letters={result.cover_letters} "
        f"errors={result.errors}"
    )
    # Report how many jobs reached operator queue
    if not args.dry_run:
        try:
            con = sqlite3.connect(db_path)
            (queued,) = con.execute("SELECT COUNT(*) FROM jobs WHERE status='queued'").fetchone()
            con.close()
            print(f"[Tailor] jobs queued for Operator: {queued}")
        except Exception:
            pass


def _run_operator(args: argparse.Namespace) -> None:
    db_path = _resolve_db(args)
    profile_path = _resolve_profile(args)
    print("[Operator] starting worker (blocking — review jobs in browser)…")
    _worker_mod.run_worker(db_path=db_path, profile_path=profile_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="Job Application Pipeline — Scout → Evaluate → Tailor → Operator",
    )
    parser.add_argument("--db", default=None, help="Path to jobs.db")
    parser.add_argument("--profile", default=None, help="Path to profile.yaml")
    parser.add_argument(
        "--all",
        dest="run_all",
        action="store_true",
        help="Run Scout → Evaluate → Tailor in sequence",
    )
    parser.add_argument("--scout", action="store_true", help="Run Scout stage only")
    parser.add_argument("--evaluate", action="store_true", help="Run Evaluator stage only")
    parser.add_argument("--tailor", action="store_true", help="Run Tailor stage only")
    parser.add_argument(
        "--operator",
        action="store_true",
        help="Hand off to Operator worker (blocking, review mode)",
    )
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="No mutations — each stage receives dry_run=True",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="Max rows per run for Evaluate and Tailor",
    )
    parser.add_argument(
        "--log-level",
        dest="log_level",
        default="INFO",
        help="Python logging level (default: INFO)",
    )

    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s — %(message)s",
    )

    # Require at least one stage flag
    if not any([args.run_all, args.scout, args.evaluate, args.tailor, args.operator]):
        parser.print_help()
        return 1

    # Initialise DB (idempotent)
    db_path = _resolve_db(args)
    init_db(db_path)

    if args.run_all:
        _run_scout(args)
        _run_evaluate(args)
        _run_tailor(args)
        return 0

    if args.scout:
        _run_scout(args)
    if args.evaluate:
        _run_evaluate(args)
    if args.tailor:
        _run_tailor(args)
    if args.operator:
        _run_operator(args)

    return 0


if __name__ == "__main__":
    sys.exit(main())
