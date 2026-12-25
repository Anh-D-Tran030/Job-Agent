"""GradConnection AU custom scraper.

NOTE: HTML selectors below are marked VERIFY_ME — GradConnection's DOM structure
must be verified against a live page before production use. The selectors are
best-effort based on common patterns for job-board listing pages.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

from .dedup import compute_dedup_key
from .models import JobListing, make_job_id
from .portal_detect import detect_portal_type_guess

logger = logging.getLogger(__name__)

_BASE_URL = "https://gradconnection.com.au"
# VERIFY_ME: confirm search URL pattern against live site
_SEARCH_URL = "https://gradconnection.com.au/search/"
_USER_AGENT = "Mozilla/5.0 (compatible; job-agent/1.0)"
_CAPTCHA_STRINGS = ("verify you are human", "captcha", "robot")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_captcha_response(resp: requests.Response) -> bool:
    if resp.status_code == 429:
        return True
    body_lower = resp.text.lower()
    return any(s in body_lower for s in _CAPTCHA_STRINGS)


def _extract_listings_from_page(soup: BeautifulSoup) -> list[dict]:
    """Extract job card data from a GradConnection search results page.

    VERIFY_ME: selectors '.job-card', '.job-title', '.company-name',
    '.job-location', 'a[href]' need verification against live DOM.
    """
    listings = []
    # VERIFY_ME: actual card class/selector for GradConnection job listings
    cards = soup.select(".job-card, [data-testid='job-card'], article.listing")
    if not cards:
        # Fallback: try common patterns  # VERIFY_ME
        cards = soup.select("div.job, li.job-listing, .search-result")

    for card in cards:
        title_el = card.select_one(".job-title, h2, h3, .title")
        company_el = card.select_one(".company-name, .employer, .company")
        location_el = card.select_one(".job-location, .location")
        link_el = card.select_one("a[href]")

        title = title_el.get_text(strip=True) if title_el else ""
        company = company_el.get_text(strip=True) if company_el else ""
        location = location_el.get_text(strip=True) if location_el else ""
        href = link_el.get("href", "") if link_el else ""

        if not href:
            continue
        if href.startswith("/"):
            href = f"{_BASE_URL}{href}"

        listings.append({
            "title": title,
            "company": company,
            "location": location,
            "detail_url": href,
        })

    return listings


def _fetch_jd_text(session: requests.Session, detail_url: str) -> str:
    """Fetch full JD text from a GradConnection job detail page.

    VERIFY_ME: selector '.job-description, .description, [data-testid="jd"]'
    """
    try:
        time.sleep(1)
        resp = session.get(detail_url, timeout=15)
        if _is_captcha_response(resp):
            logger.warning("CAPTCHA on detail page %s", detail_url)
            return ""
        soup = BeautifulSoup(resp.text, "lxml")
        # VERIFY_ME: actual JD container selector
        jd_el = soup.select_one(".job-description, .description, [data-testid='jd'], .content")
        return jd_el.get_text(separator="\n", strip=True) if jd_el else ""
    except Exception as exc:
        logger.warning("Failed to fetch JD from %s: %s", detail_url, exc)
        return ""


def scrape_gradconnection(
    keywords: list[str],
    location: str = "Sydney, NSW",
    max_results: int = 30,
    _session=None,
) -> list[JobListing]:
    """Scrape GradConnection AU for each keyword. Returns deduplicated JobListing list.

    _session: injectable requests.Session for testing.
    """
    session = _session or requests.Session()
    session.headers.update({"User-Agent": _USER_AGENT})

    seen_urls: set[str] = set()
    results: list[JobListing] = []

    for kw in keywords:
        if len(results) >= max_results:
            break
        try:
            time.sleep(1)
            # VERIFY_ME: confirm query parameter names against live GradConnection search
            resp = session.get(
                _SEARCH_URL,
                params={"q": kw, "location": location},
                timeout=15,
            )
            if _is_captcha_response(resp):
                logger.warning(
                    "GradConnection CAPTCHA/rate-limit detected on keyword %r — returning partial results",
                    kw,
                )
                break

            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")
            cards = _extract_listings_from_page(soup)

            for card in cards:
                if len(results) >= max_results:
                    break
                apply_url = card["detail_url"]
                if apply_url in seen_urls:
                    continue
                seen_urls.add(apply_url)

                jd_text = _fetch_jd_text(session, apply_url)
                title = card["title"]
                company = card["company"]
                loc = card["location"] or location
                now = _now_iso()

                results.append(
                    JobListing(
                        job_id=make_job_id(company, title, apply_url),
                        title=title,
                        company=company,
                        location=loc,
                        jd_text=jd_text,
                        apply_url=apply_url,
                        portal_type_guess=detect_portal_type_guess(apply_url),
                        discovered_via="gradconnection",
                        first_seen_at=now,
                        last_seen_at=now,
                        dedup_key=compute_dedup_key(company, title, loc),
                    )
                )

        except Exception as exc:
            logger.warning("GradConnection scrape failed for keyword %r: %s", kw, exc)

    return results
