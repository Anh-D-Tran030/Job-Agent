"""JobListing dataclass and helpers."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class JobListing:
    job_id: str
    title: str
    company: str
    location: str
    jd_text: str
    apply_url: str
    portal_type_guess: str
    discovered_via: str
    first_seen_at: str
    last_seen_at: str
    dedup_key: str


def make_job_id(company: str, title: str, apply_url: str) -> str:
    raw = f"{company.lower().strip()}|{title.lower().strip()}|{apply_url.strip()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]
