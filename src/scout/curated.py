"""Curated company scrapers — Greenhouse JSON API and Lever JSON API."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

import requests

from .dedup import compute_dedup_key
from .models import JobListing, make_job_id
from .portal_detect import detect_portal_type_guess

logger = logging.getLogger(__name__)


class _HTMLStripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self._parts.append(data)

    def get_text(self) -> str:
        return " ".join(self._parts)


def _strip_html(html: str) -> str:
    parser = _HTMLStripper()
    parser.feed(html or "")
    return parser.get_text().strip()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _extract_greenhouse_token(careers_url: str) -> str:
    """Extract board token from a Greenhouse careers URL."""
    parsed = urlparse(careers_url)
    if "boards.greenhouse.io" in parsed.netloc:
        # Pattern: boards.greenhouse.io/{token}
        parts = [p for p in parsed.path.split("/") if p]
        if parts:
            return parts[0]
    # Fallback: last non-empty path segment
    parts = [p for p in parsed.path.split("/") if p]
    token = parts[-1] if parts else ""
    if not re.match(r"^[a-z0-9_-]+$", token, re.IGNORECASE):
        logger.warning(
            "Greenhouse token %r from %s may be incorrect (not a slug)",
            token, careers_url,
        )
    return token


def _scrape_greenhouse(company: dict[str, Any], session: requests.Session) -> list[JobListing]:
    token = _extract_greenhouse_token(company.get("careers_url", ""))
    if not token:
        logger.warning("Could not extract Greenhouse token for %s", company.get("name"))
        return []

    url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
    try:
        resp = session.get(url, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        logger.error("Greenhouse API error for %s: %s", company.get("name"), exc)
        return []

    results = []
    company_name = company.get("name", "")
    now = _now_iso()

    for job in data.get("jobs", []):
        apply_url = job.get("absolute_url", "")
        if not apply_url:
            continue
        title = job.get("title", "")
        loc = (job.get("location") or {}).get("name", "")
        jd_text = _strip_html(job.get("content", ""))

        results.append(
            JobListing(
                job_id=make_job_id(company_name, title, apply_url),
                title=title,
                company=company_name,
                location=loc,
                jd_text=jd_text,
                apply_url=apply_url,
                portal_type_guess="greenhouse",
                discovered_via=company_name,
                first_seen_at=now,
                last_seen_at=now,
                dedup_key=compute_dedup_key(company_name, title, loc),
            )
        )
    return results


def _extract_lever_slug(careers_url: str) -> str:
    """Extract company slug from a Lever careers URL."""
    parsed = urlparse(careers_url)
    if "jobs.lever.co" in parsed.netloc:
        parts = [p for p in parsed.path.split("/") if p]
        if parts:
            return parts[0]
    parts = [p for p in parsed.path.split("/") if p]
    return parts[-1] if parts else ""


def _scrape_lever(company: dict[str, Any], session: requests.Session) -> list[JobListing]:
    slug = _extract_lever_slug(company.get("careers_url", ""))
    if not slug:
        logger.warning("Could not extract Lever slug for %s", company.get("name"))
        return []

    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    try:
        resp = session.get(url, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        logger.error("Lever API error for %s: %s", company.get("name"), exc)
        return []

    results = []
    company_name = company.get("name", "")
    now = _now_iso()

    postings = data if isinstance(data, list) else data.get("postings", [])
    for posting in postings:
        apply_url = posting.get("hostedUrl", "")
        if not apply_url:
            continue
        title = posting.get("text", "")
        loc = (posting.get("categories") or {}).get("location", "")
        jd_text = posting.get("descriptionPlain", "") or _strip_html(posting.get("description", ""))

        results.append(
            JobListing(
                job_id=make_job_id(company_name, title, apply_url),
                title=title,
                company=company_name,
                location=loc,
                jd_text=jd_text,
                apply_url=apply_url,
                portal_type_guess="lever",
                discovered_via=company_name,
                first_seen_at=now,
                last_seen_at=now,
                dedup_key=compute_dedup_key(company_name, title, loc),
            )
        )
    return results


def scrape_curated(
    curated_companies: list[dict],
    _session=None,
) -> list[JobListing]:
    """Scrape all curated companies and return combined JobListing list."""
    session = _session or requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; job-agent/1.0)"})

    all_results: list[JobListing] = []

    for company in curated_companies:
        ats_type = company.get("ats_type", "")
        name = company.get("name", "<unknown>")
        try:
            if ats_type == "greenhouse":
                listings = _scrape_greenhouse(company, session)
            elif ats_type == "lever":
                listings = _scrape_lever(company, session)
            elif ats_type == "workday":
                logger.warning(
                    "Workday curated scraping requires Playwright (Gate 4) — "
                    "skipping %s. Add it to the manual queue if urgent.", name
                )
                listings = []
            else:
                logger.warning("Unknown ats_type %r for %s — skipping.", ats_type, name)
                listings = []

            all_results.extend(listings)
        except requests.RequestException as exc:
            logger.error("Request error scraping curated company %s: %s", name, exc)
        except Exception as exc:
            logger.error("Unexpected error scraping curated company %s: %s", name, exc)

        if ats_type in ("greenhouse", "lever"):
            time.sleep(0.5)

    return all_results
