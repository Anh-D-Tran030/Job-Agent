"""CLI entry point for Gate 5.5 outcome tools.

Usage:
  python -m src.outcomes ghosts          # detect and log 30-day ghosts
  python -m src.outcomes rescrape        # list jobs needing portal re-scrape
  python -m src.outcomes email-ingest    # poll IMAP inbox (requires env vars)

Environment variables for email-ingest:
  IMAP_HOST, IMAP_PORT, IMAP_USER, IMAP_PASSWORD, OPENROUTER_API_KEY
"""
from __future__ import annotations

import os
import sys

from src.db import DEFAULT_DB_PATH
from src.outcomes.ghost_detector import detect_ghosts
from src.outcomes.portal_rescrape import get_jobs_needing_rescrape


def _cmd_ghosts(db_path: str) -> None:
    ids = detect_ghosts(db_path)
    print(f"Ghosted: {len(ids)} new outcome(s) created.")
    for oid in ids:
        print(f"  {oid}")


def _cmd_rescrape(db_path: str) -> None:
    jobs = get_jobs_needing_rescrape(db_path)
    print(f"{len(jobs)} job(s) need portal re-scrape:")
    for j in jobs:
        print(f"  {j['job_id']}  portal={j['portal_type_confirmed']}  url={j['apply_url']}")


def _cmd_email_ingest(db_path: str) -> None:
    from src.llm.client import LLMClient
    from src.outcomes.email_ingest import IMAPIngestor

    host = os.environ["IMAP_HOST"]
    port = int(os.environ.get("IMAP_PORT", "993"))
    user = os.environ["IMAP_USER"]
    password = os.environ["IMAP_PASSWORD"]

    llm = LLMClient(db_path=db_path)
    ingestor = IMAPIngestor(host, port, user, password, db_path, llm)
    ids = ingestor.run()
    print(f"Email ingest: {len(ids)} outcome(s) created.")
    for oid in ids:
        print(f"  {oid}")


def main(argv: list[str]) -> None:
    db_path = os.environ.get("DB_PATH", DEFAULT_DB_PATH)
    cmd = argv[1] if len(argv) > 1 else "ghosts"
    if cmd == "ghosts":
        _cmd_ghosts(db_path)
    elif cmd == "rescrape":
        _cmd_rescrape(db_path)
    elif cmd == "email-ingest":
        _cmd_email_ingest(db_path)
    else:
        print(f"Unknown command: {cmd!r}. Use: ghosts | rescrape | email-ingest")
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv)
