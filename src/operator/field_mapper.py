"""Field mapper — binds profile data to Playwright form locators.

FieldMap is the ONLY binding between profile fields and form locator names.
No ad-hoc CSS/XPath strings may appear in fill_form bodies.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class FieldMap:
    """Maps profile data to the standard Greenhouse form field set."""

    first_name: str
    last_name: str
    email: str
    phone: str
    location: str
    linkedin_url: str
    website_url: str
    resume_path: Path
    cover_letter_path: Optional[Path]


# Named locator constants — the ONLY CSS/label strings allowed in fill_form
LOCATORS = {
    "first_name": '[name="job_application[first_name]"]',
    "last_name": '[name="job_application[last_name]"]',
    "email": '[name="job_application[email]"]',
    "phone": '[name="job_application[phone]"]',
    "resume_upload": '[name="job_application[resume]"]',
    "cover_letter_upload": '[name="job_application[cover_letter]"]',
    "linkedin_url": '[name="job_application[question_answers][][text_value]"][data-field="linkedin"],'
                   ' [aria-label="LinkedIn Profile"],'
                   ' input[id*="linkedin"]',
    "website_url": '[name="job_application[question_answers][][text_value]"][data-field="website"],'
                  ' [aria-label="Website"],'
                  ' input[id*="website"]',
    "location": 'input[name*="location"], input[placeholder*="ocation"]',
    # Custom-Q textareas are resolved at runtime via label text matching
    "custom_q_textarea": 'textarea',
    # --- Lever-specific selectors (lever_ prefix) ---
    "lever_first_name": 'input[name="name[first]"]',
    "lever_last_name": 'input[name="name[last]"]',
    "lever_email": 'input[name="email"]',
    "lever_phone": 'input[name="phone"]',
    "lever_resume_upload": 'input[type="file"][name*="resume"], input[type="file"][accept*="pdf"]',
    "lever_cover_letter_upload": 'input[type="file"][name*="cover"]',
    "lever_linkedin_url": 'input[name="urls[LinkedIn]"], input[placeholder*="LinkedIn"]',
    "lever_website_url": 'input[name="urls[Portfolio]"], input[placeholder*="portfolio"], input[placeholder*="website"]',
    "lever_location": 'input[name="location"], input[placeholder*="ocation"]',
    "lever_custom_q_textarea": 'textarea[name*="comments"], textarea[name*="custom_field"]',
    # --- SEEK direct selectors (seek_ prefix) ---
    "seek_first_name": 'input[data-automation="firstName"], input[name="firstName"]',
    "seek_last_name": 'input[data-automation="lastName"], input[name="lastName"]',
    "seek_email": 'input[data-automation="email"], input[type="email"][name*="email"]',
    "seek_phone": 'input[data-automation="phone"], input[name*="phone"]',
    "seek_resume_upload": 'input[type="file"][data-automation*="resume"], input[type="file"][name*="resume"]',
    "seek_cover_letter_upload": 'input[type="file"][data-automation*="cover"], input[type="file"][name*="cover"]',
    "seek_linkedin_url": 'input[data-automation="linkedinUrl"], input[name*="linkedin"]',
    "seek_website_url": 'input[data-automation="portfolioUrl"], input[name*="portfolio"], input[name*="website"]',
    "seek_location": 'input[data-automation="location"], input[name*="location"], input[placeholder*="ocation"]',
    "seek_custom_q_textarea": 'textarea[data-automation], textarea[name*="custom"], textarea',
    # --- Workday-specific selectors (workday_ prefix) ---
    "workday_first_name": (
        'input[data-automation-id="legalNameSection_firstName"],'
        ' input[aria-label*="First Name"],'
        ' input[id*="firstName"]'
    ),
    "workday_last_name": (
        'input[data-automation-id="legalNameSection_lastName"],'
        ' input[aria-label*="Last Name"],'
        ' input[id*="lastName"]'
    ),
    "workday_email": (
        'input[data-automation-id="email"],'
        ' input[type="email"]'
    ),
    "workday_phone": (
        'input[data-automation-id="phone-number"],'
        ' input[aria-label*="Phone"]'
    ),
    "workday_resume_upload": (
        'input[type="file"][data-automation-id*="resume"],'
        ' input[type="file"][aria-label*="resume"],'
        ' input[type="file"][aria-label*="Resume"]'
    ),
    "workday_cover_letter_upload": (
        'input[type="file"][data-automation-id*="cover"],'
        ' input[type="file"][aria-label*="Cover Letter"]'
    ),
    "workday_linkedin_url": (
        'input[data-automation-id*="linkedin"],'
        ' input[aria-label*="LinkedIn"]'
    ),
    "workday_website_url": (
        'input[data-automation-id*="website"],'
        ' input[aria-label*="Website"],'
        ' input[aria-label*="Portfolio"]'
    ),
    "workday_location": (
        'input[data-automation-id="addressSection_city"],'
        ' input[aria-label*="City"],'
        ' input[placeholder*="ocation"]'
    ),
    "workday_custom_q_textarea": (
        'textarea[data-automation-id],'
        ' textarea[aria-label]'
    ),
    "workday_dashboard_row_status": (
        '[data-automation-id="applicationStatus"],'
        ' td[aria-label*="status"],'
        ' .applicationStatus'
    ),
}


def build_field_map(profile: dict, job: dict) -> FieldMap:
    """Build a FieldMap from profile.for_operator() data and job row dict.

    Args:
        profile: dict returned by Profile.for_operator()
        job: dict-like job row from DB (must have tailored_resume_path, cover_letter_path)

    Returns:
        FieldMap with all fields populated.

    Raises:
        ValueError: if any required field (name/email/phone/resume_path) is missing or empty.
    """
    identity = profile.get("identity") or {}

    full_name = identity.get("name") or ""
    parts = full_name.strip().split(None, 1)
    first_name = parts[0] if parts else ""
    last_name = parts[1] if len(parts) > 1 else ""

    email = identity.get("email") or ""
    phone = identity.get("phone") or ""

    address = identity.get("address") or {}
    if isinstance(address, dict):
        city = address.get("city") or ""
        state = address.get("state") or ""
        country = address.get("country") or ""
        location_parts = [p for p in [city, state, country] if p]
        location = ", ".join(location_parts)
    else:
        location = str(address)

    linkedin_url = identity.get("linkedin") or ""
    portfolio_urls = identity.get("portfolio_urls") or []
    website_url = portfolio_urls[0] if portfolio_urls else (identity.get("github") or "")

    # Resume: prefer tailored (Gate 3 output), fall back to profile default
    resume_str = (
        job.get("tailored_resume_path")
        or identity.get("resume_pdf_path")
        or profile.get("resume_pdf_path")
        or ""
    )
    resume_path = Path(resume_str) if resume_str else None

    cover_letter_str = job.get("cover_letter_path") or ""
    cover_letter_path = Path(cover_letter_str) if cover_letter_str else None

    # --- Validation of required fields ---
    missing: list[str] = []
    if not first_name:
        missing.append("first_name (identity.name)")
    if not email:
        missing.append("email (identity.email)")
    if not phone:
        missing.append("phone (identity.phone)")
    if not resume_path:
        missing.append("resume_path (tailored_resume_path or identity.resume_pdf_path)")

    if missing:
        raise ValueError(f"Required profile fields missing: {', '.join(missing)}")

    return FieldMap(
        first_name=first_name,
        last_name=last_name,
        email=email,
        phone=phone,
        location=location,
        linkedin_url=linkedin_url,
        website_url=website_url,
        resume_path=resume_path,
        cover_letter_path=cover_letter_path,
    )


__all__ = ["FieldMap", "LOCATORS", "build_field_map"]
