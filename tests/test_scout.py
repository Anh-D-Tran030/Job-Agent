"""pytest suite for Scout: dedup, upsert, and scraper mock tests."""

from __future__ import annotations

import hashlib
import unittest.mock as mock
from datetime import datetime, timezone
from typing import Any

import pytest
import yaml

from src.db import get_db, init_db
from src.scout.dedup import (
    ACTIVE_STATUSES,
    TERMINAL_STATUSES,
    UpsertResult,
    compute_dedup_key,
    upsert_jobs,
)
from src.scout.models import JobListing, make_job_id
from src.scout.portal_detect import detect_portal_type_guess


# ---- helpers ----------------------------------------------------------------

def _make_profile_yaml(**overrides) -> str:
    data = {
        "identity": {
            "name": "Test User",
            "email": "test@example.com",
            "phone": "+61 400 000 000",
        },
        "work_auth": {
            "visa_type": "Example work authorisation",
            "sponsorship_eligibility": False,
            "work_rights_statement": "Limited work rights",
        },
        "preferences": {
            "salary_min": 80000,
            "salary_expected": 95000,
            "work_arrangement": "hybrid",
        },
        "targets": {
            "anzsco": [
                {"code": "261313", "title": "Software Engineer", "rationale": "test"},
            ],
            "seniority": "junior-to-mid",
            "locations": ["Sydney, NSW"],
        },
        "skills": ["Python", "SQL"],
        "claims": [],
        "education": [],
        "custom_q_templates": {},
        "networking": {},
        "voice": {},
        "scout": {"curated_companies": []},
        "outcomes": {"forwarding_address": "test@example.com"},
        "safety": {
            "linkedin_auto_submit": False,
            "linkedin_account": "burner",
            "linkedin_rate_limit_per_day": 10,
            "linkedin_human_hours_only": True,
        },
    }
    data.update(overrides)
    return yaml.dump(data)


def _stub_listing(
    company: str = "ACME Corp",
    title: str = "Software Engineer",
    apply_url: str = "https://boards.greenhouse.io/acme/jobs/1",
    discovered_via: str = "seek",
    portal_type_guess: str | None = None,
) -> JobListing:
    if portal_type_guess is None:
        portal_type_guess = detect_portal_type_guess(apply_url)
    now = datetime.now(timezone.utc).isoformat()
    dedup_key = compute_dedup_key(company, title, "Sydney, NSW")
    return JobListing(
        job_id=make_job_id(company, title, apply_url),
        title=title,
        company=company,
        location="Sydney, NSW",
        jd_text="Job description here.",
        apply_url=apply_url,
        portal_type_guess=portal_type_guess,
        discovered_via=discovered_via,
        first_seen_at=now,
        last_seen_at=now,
        dedup_key=dedup_key,
    )


@pytest.fixture()
def tmp_db(tmp_path):
    db = str(tmp_path / "test_jobs.db")
    init_db(db)
    return db


# ---- dedup key tests --------------------------------------------------------

def test_compute_dedup_key_stable():
    k1 = compute_dedup_key("Acme Corp", "Software Engineer", "Sydney, NSW")
    k2 = compute_dedup_key("Acme Corp", "Software Engineer", "Sydney, NSW")
    assert k1 == k2


def test_compute_dedup_key_different_weeks():
    # Patch datetime.now so that two different weeks produce different keys.
    # Task 1 (Gate 3) replaced datetime.utcnow() with datetime.now(timezone.utc).
    with mock.patch("src.scout.dedup.datetime") as mock_dt:
        mock_dt.now.return_value = datetime(2026, 1, 5, tzinfo=timezone.utc)
        k1 = compute_dedup_key("Acme Corp", "Software Engineer", "Sydney, NSW")
        mock_dt.now.return_value = datetime(2026, 1, 19, tzinfo=timezone.utc)
        k2 = compute_dedup_key("Acme Corp", "Software Engineer", "Sydney, NSW")
    assert k1 != k2


# ---- upsert tests -----------------------------------------------------------

def test_upsert_new_job(tmp_db):
    listing = _stub_listing()
    result = upsert_jobs([listing], tmp_db)
    assert result.inserted == 1
    conn = get_db(tmp_db)
    count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    conn.close()
    assert count == 1


def test_upsert_idempotent_active(tmp_db):
    listing = _stub_listing()
    r1 = upsert_jobs([listing], tmp_db)
    assert r1.inserted == 1
    r2 = upsert_jobs([listing], tmp_db)
    assert r2.updated_active == 1
    conn = get_db(tmp_db)
    count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    conn.close()
    assert count == 1


def test_upsert_terminal_status(tmp_db):
    listing = _stub_listing()
    upsert_jobs([listing], tmp_db)
    # Manually set status to terminal
    conn = get_db(tmp_db)
    conn.execute("UPDATE jobs SET status = 'submitted' WHERE dedup_key = ?", (listing.dedup_key,))
    conn.commit()
    conn.close()

    result = upsert_jobs([listing], tmp_db)
    assert result.updated_terminal == 1

    conn = get_db(tmp_db)
    row = conn.execute("SELECT status FROM jobs WHERE dedup_key = ?", (listing.dedup_key,)).fetchone()
    conn.close()
    assert row["status"] == "submitted"


def test_upsert_portal_priority_upgrade(tmp_db):
    manual_listing = _stub_listing(
        apply_url="https://acmecorp.com/careers/apply",
        portal_type_guess="manual",
    )
    upsert_jobs([manual_listing], tmp_db)

    greenhouse_listing = _stub_listing(
        apply_url="https://boards.greenhouse.io/acmecorp/jobs/99",
        portal_type_guess="greenhouse",
    )
    upsert_jobs([greenhouse_listing], tmp_db)

    conn = get_db(tmp_db)
    row = conn.execute(
        "SELECT apply_url, portal_type_guess FROM jobs WHERE dedup_key = ?",
        (manual_listing.dedup_key,),
    ).fetchone()
    conn.close()
    assert row["portal_type_guess"] == "greenhouse"
    assert "greenhouse.io" in row["apply_url"]


def test_upsert_portal_priority_no_downgrade(tmp_db):
    gh_listing = _stub_listing(
        apply_url="https://boards.greenhouse.io/acmecorp/jobs/99",
        portal_type_guess="greenhouse",
    )
    upsert_jobs([gh_listing], tmp_db)

    lever_listing = _stub_listing(
        apply_url="https://jobs.lever.co/acmecorp/abc123",
        portal_type_guess="lever",
    )
    upsert_jobs([lever_listing], tmp_db)

    conn = get_db(tmp_db)
    row = conn.execute(
        "SELECT portal_type_guess FROM jobs WHERE dedup_key = ?",
        (gh_listing.dedup_key,),
    ).fetchone()
    conn.close()
    assert row["portal_type_guess"] == "greenhouse"


def test_upsert_discovered_via_merge(tmp_db):
    seek_listing = _stub_listing(discovered_via="seek")
    upsert_jobs([seek_listing], tmp_db)

    indeed_listing = _stub_listing(discovered_via="indeed")
    upsert_jobs([indeed_listing], tmp_db)

    conn = get_db(tmp_db)
    row = conn.execute(
        "SELECT discovered_via FROM jobs WHERE dedup_key = ?",
        (seek_listing.dedup_key,),
    ).fetchone()
    conn.close()
    via = set(row["discovered_via"].split(","))
    assert "seek" in via
    assert "indeed" in via


# ---- scraper mock tests -----------------------------------------------------

def _make_jobspy_df(rows: list[dict]):
    """Build a minimal pandas-like DataFrame for mocking jobspy."""
    import pandas as pd
    return pd.DataFrame(rows)


def test_scrape_seek_mock():
    """Mock the requests.Session.get to return a SEEK-like JSON response."""
    from src.scout.jobspy_source import scrape_seek

    mock_response = mock.MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "data": [
            {
                "id": "12345678",
                "title": "Python Developer",
                "advertiser": {"description": "TechCo"},
                "location": "Sydney NSW",
                "teaser": "Exciting Python role",
                "jobUrl": "https://www.seek.com.au/job/12345678",
            }
        ]
    }
    mock_response.raise_for_status = mock.MagicMock()

    mock_session = mock.MagicMock()
    mock_session.get.return_value = mock_response
    mock_session.headers = {}

    listings = scrape_seek(["Python Developer"], "Sydney, NSW", _session=mock_session)
    assert len(listings) >= 1
    assert listings[0].portal_type_guess == "seek_direct"
    assert listings[0].discovered_via == "seek"


def test_scrape_indeed_mock():
    """Mock jobspy.scrape_jobs to return a small DataFrame."""
    from src.scout.jobspy_source import scrape_indeed
    import pandas as pd

    mock_df = pd.DataFrame([{
        "title": "Data Analyst",
        "company": "FinCo",
        "location": "Sydney, NSW",
        "description": "SQL and Python role",
        "job_url": "https://au.indeed.com/viewjob?jk=abc123",
    }])

    with mock.patch("src.scout.jobspy_source._jobspy_scrape_jobs", return_value=mock_df):
        listings = scrape_indeed(["Data Analyst"], "Sydney, NSW")

    assert len(listings) >= 1
    assert listings[0].discovered_via == "indeed"
    assert listings[0].title == "Data Analyst"


def test_scrape_gradconnection_mock():
    """Mock requests.Session.get for GradConnection HTML."""
    from src.scout.gradconnection import scrape_gradconnection

    html_content = """
    <html><body>
      <div class="job-card">
        <h3 class="job-title">Graduate Software Engineer</h3>
        <span class="company-name">StartupAU</span>
        <span class="job-location">Sydney, NSW</span>
        <a href="/graduate-jobs/startupau/123">Apply</a>
      </div>
    </body></html>
    """

    mock_response = mock.MagicMock()
    mock_response.status_code = 200
    mock_response.text = html_content
    mock_response.raise_for_status = mock.MagicMock()

    # Detail page response
    detail_response = mock.MagicMock()
    detail_response.status_code = 200
    detail_response.text = "<html><body><div class='job-description'>Great role</div></body></html>"
    detail_response.raise_for_status = mock.MagicMock()

    mock_session = mock.MagicMock()
    mock_session.get.side_effect = [mock_response, detail_response]
    mock_session.headers = {}

    with mock.patch("src.scout.gradconnection.time.sleep"):
        listings = scrape_gradconnection(
            ["Data Analyst"], "Sydney, NSW", _session=mock_session
        )
    # Returns ≥0 listings without raising
    assert isinstance(listings, list)


def test_scrape_curated_greenhouse_mock():
    """Mock requests.Session.get to return a Greenhouse API JSON response."""
    from src.scout.curated import scrape_curated

    mock_response = mock.MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "jobs": [
            {
                "id": 1234567,
                "title": "Software Engineer",
                "location": {"name": "Sydney, NSW"},
                "content": "<p>Exciting role at Atlassian</p>",
                "absolute_url": "https://boards.greenhouse.io/atlassian/jobs/1234567",
            }
        ]
    }
    mock_response.raise_for_status = mock.MagicMock()

    mock_session = mock.MagicMock()
    mock_session.get.return_value = mock_response
    mock_session.headers = {}

    companies = [
        {"name": "Atlassian", "careers_url": "https://boards.greenhouse.io/atlassian", "ats_type": "greenhouse"}
    ]

    with mock.patch("src.scout.curated.time.sleep"):
        listings = scrape_curated(companies, _session=mock_session)

    assert len(listings) >= 1
    assert listings[0].portal_type_guess == "greenhouse"
    assert listings[0].company == "Atlassian"


def test_scrape_curated_lever_mock():
    """Mock requests.Session.get to return a Lever API JSON response."""
    from src.scout.curated import scrape_curated

    mock_response = mock.MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = [
        {
            "id": "abc123",
            "text": "Backend Engineer",
            "categories": {"location": "Melbourne, VIC"},
            "descriptionPlain": "We need a backend engineer.",
            "hostedUrl": "https://jobs.lever.co/canva/abc123",
        }
    ]
    mock_response.raise_for_status = mock.MagicMock()

    mock_session = mock.MagicMock()
    mock_session.get.return_value = mock_response
    mock_session.headers = {}

    companies = [
        {"name": "Canva", "careers_url": "https://jobs.lever.co/canva", "ats_type": "lever"}
    ]

    with mock.patch("src.scout.curated.time.sleep"):
        listings = scrape_curated(companies, _session=mock_session)

    assert len(listings) >= 1
    assert listings[0].portal_type_guess == "lever"
    assert listings[0].company == "Canva"


def test_scrape_curated_workday_skipped():
    """Workday curated company returns zero listings, no exception."""
    from src.scout.curated import scrape_curated

    mock_session = mock.MagicMock()
    mock_session.headers = {}

    companies = [
        {"name": "Commonwealth Bank", "careers_url": "https://cba.myworkdayjobs.com", "ats_type": "workday"}
    ]

    with mock.patch("src.scout.curated.time.sleep"):
        listings = scrape_curated(companies, _session=mock_session)

    assert listings == []
    mock_session.get.assert_not_called()


def test_scout_run_dry_run(tmp_db, tmp_path):
    """dry_run=True must not write any rows to jobs.db."""
    from src.scout import run as scout_run

    profile_path = str(tmp_path / "profile.yaml")
    with open(profile_path, "w") as fh:
        fh.write(_make_profile_yaml())

    stub = _stub_listing()

    with (
        mock.patch("src.scout.scrape_seek", return_value=[stub]),
        mock.patch("src.scout.scrape_indeed", return_value=[]),
        mock.patch("src.scout.scrape_gradconnection", return_value=[]),
        mock.patch("src.scout.scrape_curated", return_value=[]),
    ):
        result = scout_run(db_path=tmp_db, profile_path=profile_path, dry_run=True)

    conn = get_db(tmp_db)
    count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    conn.close()
    assert count == 0
    assert result.sources["seek"] == 1
