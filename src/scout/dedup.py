"""Dedup key computation and upsert logic for jobs.db."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from .models import JobListing
from .portal_detect import PORTAL_PRIORITY
from src.db import get_db

logger = logging.getLogger(__name__)

ACTIVE_STATUSES = frozenset({"new", "scored", "tailored", "queued", "awaiting_review"})
TERMINAL_STATUSES = frozenset(
    {"submitted", "rejected", "skipped", "manual", "manual_linkedin", "listing_closed"}
)


def _normalize(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower().strip())


def compute_dedup_key(company: str, title: str, location: str) -> str:
    posting_week = datetime.now(timezone.utc).strftime("%Y-W%W")
    raw = f"{_normalize(company)}|{_normalize(title)}|{location.strip().lower()}|{posting_week}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


@dataclass
class UpsertResult:
    inserted: int = 0
    updated_active: int = 0
    updated_terminal: int = 0
    skipped: int = 0


def upsert_jobs(listings: list[JobListing], db_path: str) -> UpsertResult:
    result = UpsertResult()
    conn = get_db(db_path)
    try:
        with conn:
            for listing in listings:
                row = conn.execute(
                    "SELECT job_id, status, apply_url, portal_type_guess, discovered_via "
                    "FROM jobs WHERE dedup_key = ?",
                    (listing.dedup_key,),
                ).fetchone()

                if row is None:
                    conn.execute(
                        """INSERT INTO jobs
                           (job_id, title, company, location, jd_text, apply_url,
                            portal_type_guess, discovered_via, dedup_key,
                            first_seen_at, last_seen_at, status, created_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', CURRENT_TIMESTAMP)""",
                        (
                            listing.job_id, listing.title, listing.company,
                            listing.location, listing.jd_text, listing.apply_url,
                            listing.portal_type_guess, listing.discovered_via,
                            listing.dedup_key, listing.first_seen_at, listing.last_seen_at,
                        ),
                    )
                    result.inserted += 1

                elif row["status"] in ACTIVE_STATUSES:
                    existing_priority = PORTAL_PRIORITY.get(row["portal_type_guess"] or "manual", 0)
                    new_priority = PORTAL_PRIORITY.get(listing.portal_type_guess, 0)

                    # Merge discovered_via
                    existing_via = set((row["discovered_via"] or "").split(","))
                    existing_via.discard("")
                    if listing.discovered_via not in existing_via:
                        existing_via.add(listing.discovered_via)
                    merged_via = ",".join(sorted(existing_via))

                    if new_priority > existing_priority:
                        conn.execute(
                            """UPDATE jobs SET last_seen_at = ?, apply_url = ?,
                               portal_type_guess = ?, discovered_via = ?
                               WHERE dedup_key = ?""",
                            (listing.last_seen_at, listing.apply_url,
                             listing.portal_type_guess, merged_via, listing.dedup_key),
                        )
                    else:
                        conn.execute(
                            "UPDATE jobs SET last_seen_at = ?, discovered_via = ? WHERE dedup_key = ?",
                            (listing.last_seen_at, merged_via, listing.dedup_key),
                        )
                    result.updated_active += 1

                elif row["status"] in TERMINAL_STATUSES:
                    conn.execute(
                        "UPDATE jobs SET last_seen_at = ? WHERE dedup_key = ?",
                        (listing.last_seen_at, listing.dedup_key),
                    )
                    result.updated_terminal += 1

                else:
                    logger.warning(
                        "Job %s has unrecognised status %r — updating last_seen_at only",
                        row["job_id"], row["status"],
                    )
                    conn.execute(
                        "UPDATE jobs SET last_seen_at = ? WHERE dedup_key = ?",
                        (listing.last_seen_at, listing.dedup_key),
                    )
                    result.skipped += 1
    finally:
        conn.close()

    return result
