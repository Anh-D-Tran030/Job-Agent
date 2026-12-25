"""Gate 5.5 — Outcome tracking: email ingest, ghost detection, portal re-scrape."""
from __future__ import annotations

from src.outcomes.email_ingest import classify_email, match_job_id, write_outcome, IMAPIngestor
from src.outcomes.ghost_detector import detect_ghosts
from src.outcomes.portal_rescrape import get_jobs_needing_rescrape, record_rescrape_result

__all__ = [
    "classify_email",
    "match_job_id",
    "write_outcome",
    "IMAPIngestor",
    "detect_ghosts",
    "get_jobs_needing_rescrape",
    "record_rescrape_result",
]
