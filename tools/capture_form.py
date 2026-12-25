"""capture_form.py — Form snapshot tool with PII scrubbing (PRD §5.6).

Scrubs PII from ATS form HTML and saves it to tests/fixtures/{portal}/{slug}.html.

Usage (scrub-only, primary tested path):
    python -m tools.capture_form --scrub-only <html_file> --portal P --slug S [--profile PROFILE]

Usage (live Playwright capture):
    python -m tools.capture_form <apply_url> --portal P --slug S [--profile PROFILE]
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

import yaml

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)


PORTALS = {"greenhouse", "lever", "seek_direct", "workday"}

DEFAULT_PII_PLACEHOLDERS = {
    "name": "PLACEHOLDER_NAME",
    "email": "PLACEHOLDER_EMAIL",
    "phone": "PLACEHOLDER_PHONE",
    "address": "PLACEHOLDER_ADDRESS",
}


def scrub_pii(html: str, pii_map: dict[str, str]) -> str:
    """Replace each key in pii_map with its placeholder value throughout html.

    Keys are PII values (real name, email, etc.); values are placeholders.
    Matching is case-insensitive and treats keys as literal strings (not regex).
    """
    out = html
    for value, placeholder in pii_map.items():
        if not value:
            continue
        out = re.sub(re.escape(value), placeholder, out, flags=re.IGNORECASE)
    return out


def build_pii_map(profile_path: str | None) -> dict[str, str]:
    """Extract PII from profile.yaml.identity → placeholder map.

    Returns {} if profile_path is None or no identity values present.
    """
    if profile_path is None:
        return {}
    with open(profile_path, "r", encoding="utf-8") as fh:
        profile = yaml.safe_load(fh) or {}
    identity = profile.get("identity", {}) if isinstance(profile, dict) else {}

    pii: dict[str, str] = {}
    name = identity.get("name")
    if name:
        pii[str(name)] = DEFAULT_PII_PLACEHOLDERS["name"]
    email = identity.get("email")
    if email:
        pii[str(email)] = DEFAULT_PII_PLACEHOLDERS["email"]
    phone = identity.get("phone")
    if phone:
        pii[str(phone)] = DEFAULT_PII_PLACEHOLDERS["phone"]

    address = identity.get("address", {})
    if isinstance(address, dict):
        for key in ("city", "state", "country"):
            val = address.get(key)
            if val:
                pii[str(val)] = DEFAULT_PII_PLACEHOLDERS["address"]
    elif address:
        pii[str(address)] = DEFAULT_PII_PLACEHOLDERS["address"]

    return pii


def save_fixture(
    html: str, portal: str, slug: str, fixtures_dir: str = "tests/fixtures"
) -> Path:
    """Write html to {fixtures_dir}/{portal}/{slug}.html. Creates parent dirs."""
    out_path = Path(fixtures_dir) / portal / f"{slug}.html"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    return out_path


def scrub_file(
    html_path: str,
    portal: str,
    slug: str,
    profile_path: str | None,
    fixtures_dir: str = "tests/fixtures",
) -> Path:
    """Read html_path, scrub PII, write fixture. Returns saved Path."""
    with open(html_path, "r", encoding="utf-8") as fh:
        raw = fh.read()
    pii_map = build_pii_map(profile_path)
    scrubbed = scrub_pii(raw, pii_map)
    return save_fixture(scrubbed, portal, slug, fixtures_dir=fixtures_dir)


def capture_live(
    url: str,
    portal: str,
    slug: str,
    profile_path: str | None,
    fixtures_dir: str = "tests/fixtures",
) -> Path:
    """Navigate to url with Playwright, scrub PII, save fixture.

    Raises ImportError if playwright is not installed.
    """
    try:
        import asyncio

        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise ImportError(
            "playwright is required for live capture. "
            "Install with: pip install playwright && playwright install chromium"
        ) from exc

    async def _run() -> str:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=False)
            try:
                page = await browser.new_page()
                await page.goto(url)
                return await page.content()
            finally:
                await browser.close()

    html = asyncio.run(_run())
    pii_map = build_pii_map(profile_path)
    scrubbed = scrub_pii(html, pii_map)
    return save_fixture(scrubbed, portal, slug, fixtures_dir=fixtures_dir)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools.capture_form",
        description="Capture an ATS form (live or from file), scrub PII, save as a fixture.",
    )
    parser.add_argument("url_or_file", help="HTTP(S) URL or local HTML file path.")
    parser.add_argument("--portal", required=True, choices=sorted(PORTALS),
                        help="Portal type for the fixture directory.")
    parser.add_argument("--slug", required=True,
                        help="Output fixture filename stem (no .html suffix).")
    parser.add_argument("--profile", default=None,
                        help="Path to profile.yaml for PII extraction.")
    parser.add_argument("--scrub-only", action="store_true",
                        help="Treat url_or_file as a local HTML file; skip browser.")
    parser.add_argument("--fixtures-dir", default="tests/fixtures",
                        help="Root directory for fixture output.")
    args = parser.parse_args(argv)

    is_url = args.url_or_file.startswith(("http://", "https://"))
    if args.scrub_only or not is_url:
        saved = scrub_file(
            args.url_or_file, args.portal, args.slug, args.profile, args.fixtures_dir
        )
    else:
        saved = capture_live(
            args.url_or_file, args.portal, args.slug, args.profile, args.fixtures_dir
        )
    print(f"Fixture written: {saved}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
