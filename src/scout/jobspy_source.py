"""SEEK AU and Indeed AU job scrapers.

ADR-1: python-jobspy 1.1.82 does not include a SEEK scraper (only LinkedIn,
Indeed, ZipRecruiter, Glassdoor, Google). scrape_seek() therefore uses a
direct SEEK JSON API call instead of jobspy. scrape_indeed() uses jobspy.
See .agent-context/status.md ADR-1 for details.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from .dedup import compute_dedup_key
from .models import JobListing, make_job_id
from .portal_detect import detect_portal_type_guess

logger = logging.getLogger(__name__)

try:
    from jobspy import scrape_jobs as _jobspy_scrape_jobs
except ImportError:
    _jobspy_scrape_jobs = None  # type: ignore[assignment]

_SEEK_SEARCH_URL = "https://www.seek.com.au/api/chalice-search/v4/search"
_SEEK_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; job-agent/1.0)",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.seek.com.au/",
}
# FIXME: verify SEEK API response shape with a live GET before production use
# The field names below are based on public SEEK API inspection — mark as VERIFY_ME


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _seek_row_to_listing(job: dict[str, Any], location: str) -> JobListing | None:
    """Convert a SEEK API job dict to a JobListing. Returns None if URL missing."""
    apply_url = job.get("jobUrl") or job.get("job_url") or ""
    if not apply_url:
        # Construct from job ID if present  # VERIFY_ME: actual field name
        job_id_seek = job.get("id") or job.get("jobId")
        if job_id_seek:
            apply_url = f"https://www.seek.com.au/job/{job_id_seek}"
        else:
            return None

    # Ensure it's a full URL
    if apply_url.startswith("/"):
        apply_url = f"https://www.seek.com.au{apply_url}"

    title = job.get("title", "")
    company = (job.get("advertiser") or {}).get("description", "") or job.get("company", "")
    loc = job.get("location", "") or location
    jd_text = job.get("teaser", "") or job.get("description", "")
    now = _now_iso()

    return JobListing(
        job_id=make_job_id(company, title, apply_url),
        title=title,
        company=company,
        location=loc,
        jd_text=jd_text,
        apply_url=apply_url,
        portal_type_guess=detect_portal_type_guess(apply_url),
        discovered_via="seek",
        first_seen_at=now,
        last_seen_at=now,
        dedup_key=compute_dedup_key(company, title, loc),
    )


def scrape_seek(
    keywords: list[str],
    location: str = "Sydney, NSW",
    max_results: int = 50,
    _session=None,
) -> list[JobListing]:
    """Scrape SEEK AU for each keyword. Returns deduplicated JobListing list.

    Note: uses direct SEEK JSON API (ADR-1 — jobspy 1.1.82 dropped SEEK support).
    _session: injectable requests.Session for testing.
    """
    import requests

    session = _session or requests.Session()
    session.headers.update(_SEEK_HEADERS)

    seen_urls: set[str] = set()
    results: list[JobListing] = []

    for kw in keywords:
        if len(results) >= max_results:
            break
        try:
            resp = session.get(
                _SEEK_SEARCH_URL,
                params={
                    "siteKey": "AU-Main",
                    "where": location,
                    "keywords": kw,
                    "pageSize": min(max_results - len(results), 22),
                    "page": 1,
                },
                timeout=15,
            )
            if resp.status_code == 429:
                logger.warning("SEEK rate-limited (429) on keyword %r", kw)
                continue
            resp.raise_for_status()
            data = resp.json()
            jobs = data.get("data", []) or data.get("jobs", []) or []
            for job in jobs:
                listing = _seek_row_to_listing(job, location)
                if listing and listing.apply_url not in seen_urls:
                    seen_urls.add(listing.apply_url)
                    results.append(listing)
        except Exception as exc:
            logger.warning("SEEK scrape failed for keyword %r: %s", kw, exc)

    return results


def _jobspy_row_to_listing(row: Any, source: str) -> JobListing | None:
    """Convert a jobspy DataFrame row to a JobListing."""
    apply_url = str(row.get("job_url") or "").strip()
    if not apply_url:
        return None

    title = str(row.get("title") or "")
    company = str(row.get("company") or "")
    location = str(row.get("location") or "")
    jd_text = str(row.get("description") or "")
    now = _now_iso()

    return JobListing(
        job_id=make_job_id(company, title, apply_url),
        title=title,
        company=company,
        location=location,
        jd_text=jd_text,
        apply_url=apply_url,
        portal_type_guess=detect_portal_type_guess(apply_url),
        discovered_via=source,
        first_seen_at=now,
        last_seen_at=now,
        dedup_key=compute_dedup_key(company, title, location),
    )


def scrape_indeed(
    keywords: list[str],
    location: str = "Sydney, NSW",
    max_results: int = 50,
) -> list[JobListing]:
    """Scrape Indeed AU for each keyword. Returns deduplicated JobListing list."""
    if _jobspy_scrape_jobs is None:
        raise ImportError(
            "python-jobspy not installed — run: pip install python-jobspy"
        )

    seen_urls: set[str] = set()
    results: list[JobListing] = []

    for kw in keywords:
        if len(results) >= max_results:
            break
        try:
            df = _jobspy_scrape_jobs(
                site_name=["indeed"],
                search_term=kw,
                location=location,
                results_wanted=min(max_results - len(results), 50),
                country_indeed="Australia",
            )
            for _, row in df.iterrows():
                listing = _jobspy_row_to_listing(row, "indeed")
                if listing and listing.apply_url not in seen_urls:
                    seen_urls.add(listing.apply_url)
                    results.append(listing)
        except Exception as exc:
            logger.warning("Indeed scrape failed for keyword %r: %s", kw, exc)

    return results
