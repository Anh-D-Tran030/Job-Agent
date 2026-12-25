"""pytest suite for Stage 1 portal type detection."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.scout.portal_detect import PORTAL_PRIORITY, detect_portal_type_guess

_FIXTURE_PATH = Path(__file__).parent / "fixtures" / "portal_urls.jsonl"


def test_greenhouse_detection():
    assert detect_portal_type_guess("https://boards.greenhouse.io/company/jobs/123") == "greenhouse"


def test_lever_detection():
    assert detect_portal_type_guess("https://jobs.lever.co/company/abc") == "lever"


def test_workday_detection():
    assert detect_portal_type_guess("https://company.myworkdayjobs.com/en-US/jobs") == "workday"


def test_seek_detection():
    assert detect_portal_type_guess("https://www.seek.com.au/job/12345678") == "seek_direct"


def test_linkedin_detection():
    assert detect_portal_type_guess("https://www.linkedin.com/jobs/view/123") == "linkedin_easy"


def test_manual_fallback():
    assert detect_portal_type_guess("https://company.com/careers/apply") == "manual"


def test_portal_priority_ordering():
    assert PORTAL_PRIORITY["greenhouse"] > PORTAL_PRIORITY["lever"]
    assert PORTAL_PRIORITY["lever"] > PORTAL_PRIORITY["workday"]
    assert PORTAL_PRIORITY["workday"] > PORTAL_PRIORITY["seek_direct"]
    assert PORTAL_PRIORITY["seek_direct"] > PORTAL_PRIORITY["linkedin_easy"]
    assert PORTAL_PRIORITY["linkedin_easy"] > PORTAL_PRIORITY["manual"]


def test_case_insensitivity():
    assert detect_portal_type_guess("HTTPS://BOARDS.GREENHOUSE.IO/COMPANY/JOBS/999") == "greenhouse"
    assert detect_portal_type_guess("HTTPS://JOBS.LEVER.CO/COMPANY/ABC") == "lever"
    assert detect_portal_type_guess("HTTPS://WWW.SEEK.COM.AU/JOB/123") == "seek_direct"


def test_portal_urls_fixture():
    records = []
    with _FIXTURE_PATH.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                records.append(json.loads(line))

    assert len(records) > 0, "Fixture file is empty"

    correct = sum(
        1 for rec in records
        if detect_portal_type_guess(rec["url"]) == rec["expected"]
    )
    accuracy = correct / len(records)
    assert accuracy >= 0.90, (
        f"Portal detection accuracy {accuracy:.1%} < 90% on fixture "
        f"({correct}/{len(records)} correct)"
    )
