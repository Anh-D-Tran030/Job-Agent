"""Scout: Tier-1 job source aggregator.

Run with: python -m src.scout [--db PATH] [--profile PATH] [--dry-run]
"""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass, field

from .curated import scrape_curated
from .dedup import upsert_jobs, UpsertResult
from .gradconnection import scrape_gradconnection
from .jobspy_source import scrape_indeed, scrape_seek
from src.db import DEFAULT_DB_PATH, init_db
from src.profile import Profile

DEFAULT_PROFILE_PATH = os.path.join(
    os.environ.get("DATA_DIR", os.path.expanduser("~/Documents/job-agent-data")),
    "profile.yaml",
)


@dataclass
class ScoutResult:
    inserted: int = 0
    updated_active: int = 0
    updated_terminal: int = 0
    skipped: int = 0
    sources: dict[str, int] = field(default_factory=dict)


def run(
    db_path: str = DEFAULT_DB_PATH,
    profile_path: str = DEFAULT_PROFILE_PATH,
    dry_run: bool = False,
) -> ScoutResult:
    """Run all Tier-1 sources, dedup, and upsert to jobs.db."""
    profile = Profile.load(profile_path)

    keywords = [entry["title"] for entry in profile.targets.get("anzsco", [])]
    locations = profile.targets.get("locations", [])
    location = locations[0] if locations else "Sydney, NSW"

    seek_listings = scrape_seek(keywords, location)
    indeed_listings = scrape_indeed(keywords, location)
    grad_listings = scrape_gradconnection(keywords, location)
    curated_listings = scrape_curated(profile.scout.get("curated_companies", []))

    all_listings = seek_listings + indeed_listings + grad_listings + curated_listings

    result = ScoutResult(
        sources={
            "seek": len(seek_listings),
            "indeed": len(indeed_listings),
            "gradconnection": len(grad_listings),
            "curated": len(curated_listings),
        },
    )

    if dry_run:
        return result

    init_db(db_path)
    upsert_result = upsert_jobs(all_listings, db_path)
    result.inserted = upsert_result.inserted
    result.updated_active = upsert_result.updated_active
    result.updated_terminal = upsert_result.updated_terminal
    result.skipped = upsert_result.skipped

    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Scout: scrape Tier-1 job sources")
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Collect and dedup but do not write to DB",
    )
    args = parser.parse_args()
    result = run(db_path=args.db, profile_path=args.profile, dry_run=args.dry_run)
    print(
        f"Scout complete: {result.inserted} new, {result.updated_active} updated, "
        f"{result.skipped} skipped"
    )
    for src, count in result.sources.items():
        print(f"  {src}: {count} listings")


if __name__ == "__main__":
    main()
