"""pytest suite for Profile validation rules (V1–V11) and projection methods.

Run with: pytest tests/test_profile.py -v
"""

from __future__ import annotations

import copy

import pytest
import yaml

from src.profile import Profile, ProfileValidationError


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def valid_profile_dict() -> dict:
    """A complete, valid profile dict that satisfies all 11 validation rules."""
    return {
        "identity": {
            "name": "Test User",
            "email": "testuser@example.com",
            "phone": "+61 412 345 678",
            "address": "Sydney, NSW",
            "linkedin": "https://linkedin.com/in/testuser",
            "github": "https://github.com/testuser",
            "portfolio_urls": ["https://testuser.dev"],
        },
        "work_auth": {
            "visa_type": "Example work authorisation",
            "expiry": "2026-12-31",
            "sponsorship_eligibility": False,
            "work_rights_statement": "Full work rights, no sponsorship required",
        },
        "preferences": {
            "salary_min": 80000,
            "salary_expected": 95000,
            "notice_period": "2 weeks",
            "willing_to_relocate": False,
            "work_arrangement": "hybrid",
        },
        "targets": {
            "anzsco": [
                {
                    "code": "261313",
                    "title": "Software Engineer",
                    "rationale": "High volume",
                },
                {
                    "code": "224115",
                    "title": "Data Scientist",
                    "rationale": "Close to degree",
                },
            ],
            "seniority": "junior-to-mid",
            "locations": ["Sydney, NSW", "Remote AU"],
        },
        "skills": ["Python", "SQL", "Machine Learning", "Git", "Data Analysis"],
        "claims": [
            {
                "claim_id": "claim-001",
                "version": 1,
                "role": "Software Engineer",
                "company": "Example Corp",
                "dates": {"start": "2023-01", "end": "2024-06"},
                "verb": "Built",
                "object": "a data pipeline",
                "skills": ["Python", "SQL"],
                "quantifier": "reduced latency by 40%",
                "context": "for the analytics team",
            }
        ],
        "education": [
            {
                "institution": "University of Example",
                "degree": "Bachelor of AI",
                "gpa": None,
                "honors": None,
                "dates": {"start": "2021-02", "end": "2025-11"},
            }
        ],
        "custom_q_templates": {
            "availability": "Immediately available",
            "salary_expectation": "Targeting $95000",
        },
        "networking": {
            "alumni_of": [],
            "prior_employers": ["Example Corp"],
            "tone_preferences": "professional, direct",
            "signature": "Best,\nTest User",
        },
        "voice": {
            "samples": ["This is a writing sample paragraph."],
            "signature": "Best,\nTest User",
        },
        "scout": {
            "curated_companies": [
                {
                    "name": "Atlassian",
                    "careers_url": "https://www.atlassian.com/company/careers",
                    "ats_type": "greenhouse",
                }
            ]
        },
        "outcomes": {
            "forwarding_address": "testuser-jobs@example.com",
        },
        "safety": {
            "linkedin_account": "burner",
            "linkedin_auto_submit": False,
            "linkedin_rate_limit_per_day": 10,
            "linkedin_human_hours_only": True,
        },
    }


@pytest.fixture()
def valid_profile_yaml_file(tmp_path, valid_profile_dict):
    """Write valid_profile_dict to a temp YAML file and return the path."""
    profile_path = tmp_path / "profile.yaml"
    profile_path.write_text(
        yaml.dump(valid_profile_dict, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return str(profile_path)


# ---------------------------------------------------------------------------
# Helper: build a Profile instance directly from a dict (no file I/O)
# ---------------------------------------------------------------------------


def _profile_from_dict(data: dict) -> Profile:
    """Construct and validate a Profile from a dict (bypasses file load)."""
    p = Profile(data)
    p.validate()
    return p


# ---------------------------------------------------------------------------
# Validation tests — V1–V11
# ---------------------------------------------------------------------------


REQUIRED_TOP_LEVEL_KEYS = [
    "identity",
    "work_auth",
    "preferences",
    "targets",
    "skills",
    "claims",
    "education",
    "custom_q_templates",
    "networking",
    "voice",
    "scout",
    "outcomes",
    "safety",
]


@pytest.mark.parametrize("missing_key", REQUIRED_TOP_LEVEL_KEYS)
def test_validate_V1_missing_top_level_key(valid_profile_dict, missing_key):
    """V1: removing any required top-level key must raise ProfileValidationError
    with the key name in the message."""
    data = copy.deepcopy(valid_profile_dict)
    del data[missing_key]
    with pytest.raises(ProfileValidationError) as exc_info:
        _profile_from_dict(data)
    assert missing_key in str(exc_info.value)


@pytest.mark.parametrize(
    "phone, should_raise",
    [
        ("+61400000000", True),   # no spaces
        ("0400 000 000", True),   # missing +61
        ("+44 400 000 000", True),  # wrong country code
        ("+61 412 345 678", False),  # valid
    ],
)
def test_validate_V2_phone_format(valid_profile_dict, phone, should_raise):
    """V2: identity.phone must match +61 4XX XXX XXX."""
    data = copy.deepcopy(valid_profile_dict)
    data["identity"]["phone"] = phone
    if should_raise:
        with pytest.raises(ProfileValidationError) as exc_info:
            _profile_from_dict(data)
        assert "V2" in str(exc_info.value)
    else:
        _profile_from_dict(data)  # must not raise


@pytest.mark.parametrize(
    "email, should_raise",
    [
        ("notanemail", True),
        ("a@", True),
        ("@b.com", True),
        ("user@example.com", False),
    ],
)
def test_validate_V3_email_format(valid_profile_dict, email, should_raise):
    """V3: identity.email must match the simplified RFC 5322 regex."""
    data = copy.deepcopy(valid_profile_dict)
    data["identity"]["email"] = email
    if should_raise:
        with pytest.raises(ProfileValidationError) as exc_info:
            _profile_from_dict(data)
        assert "V3" in str(exc_info.value)
    else:
        _profile_from_dict(data)


def test_validate_V4_claim_skills_subset(valid_profile_dict):
    """V4: a claim referencing a skill not in profile.skills must raise,
    mentioning the claim_id and the unknown skill name."""
    data = copy.deepcopy(valid_profile_dict)
    data["claims"][0]["skills"] = ["Python", "FakeSkill"]
    with pytest.raises(ProfileValidationError) as exc_info:
        _profile_from_dict(data)
    msg = str(exc_info.value)
    assert "claim-001" in msg
    assert "FakeSkill" in msg


def test_validate_V5_duplicate_claim_id(valid_profile_dict):
    """V5: two claims with the same claim_id must raise ProfileValidationError."""
    data = copy.deepcopy(valid_profile_dict)
    duplicate = copy.deepcopy(data["claims"][0])
    duplicate["version"] = 2
    data["claims"].append(duplicate)
    with pytest.raises(ProfileValidationError) as exc_info:
        _profile_from_dict(data)
    assert "V5" in str(exc_info.value)
    assert "claim-001" in str(exc_info.value)


def test_validate_V6_version_consistency(valid_profile_dict):
    """V6: two claims with the same claim_id and different versions are caught
    by V5 (duplicate claim_id). This test confirms V5 fires first."""
    data = copy.deepcopy(valid_profile_dict)
    duplicate = copy.deepcopy(data["claims"][0])
    duplicate["version"] = 99  # different version
    data["claims"].append(duplicate)  # same claim_id
    with pytest.raises(ProfileValidationError) as exc_info:
        _profile_from_dict(data)
    # V5 catches the duplicate before V6 would be needed
    assert "V5" in str(exc_info.value)


def test_validate_V7_anzsco_targets_empty_list(valid_profile_dict):
    """V7: targets.anzsco as an empty list must raise."""
    data = copy.deepcopy(valid_profile_dict)
    data["targets"]["anzsco"] = []
    with pytest.raises(ProfileValidationError) as exc_info:
        _profile_from_dict(data)
    assert "V7" in str(exc_info.value)


def test_validate_V7_anzsco_missing_required_key(valid_profile_dict):
    """V7: an ANZSCO entry missing 'code' must raise."""
    data = copy.deepcopy(valid_profile_dict)
    data["targets"]["anzsco"] = [{"title": "Software Engineer", "rationale": "test"}]
    with pytest.raises(ProfileValidationError) as exc_info:
        _profile_from_dict(data)
    assert "V7" in str(exc_info.value)


def test_validate_V8_skills_nonempty(valid_profile_dict):
    """V8: empty skills list must raise."""
    data = copy.deepcopy(valid_profile_dict)
    data["skills"] = []
    with pytest.raises(ProfileValidationError) as exc_info:
        _profile_from_dict(data)
    assert "V8" in str(exc_info.value)


def test_validate_V9_linkedin_auto_submit_type(valid_profile_dict):
    """V9: safety.linkedin_auto_submit = string 'false' (not bool) must raise."""
    data = copy.deepcopy(valid_profile_dict)
    data["safety"]["linkedin_auto_submit"] = "false"  # string, not bool
    with pytest.raises(ProfileValidationError) as exc_info:
        _profile_from_dict(data)
    assert "V9" in str(exc_info.value)


@pytest.mark.parametrize(
    "arrangement, should_raise",
    [
        ("gig", True),
        ("freelance", True),
        ("hybrid", False),
        ("remote", False),
        ("onsite", False),
    ],
)
def test_validate_V10_work_arrangement_enum(valid_profile_dict, arrangement, should_raise):
    """V10: preferences.work_arrangement must be one of remote|hybrid|onsite."""
    data = copy.deepcopy(valid_profile_dict)
    data["preferences"]["work_arrangement"] = arrangement
    if should_raise:
        with pytest.raises(ProfileValidationError) as exc_info:
            _profile_from_dict(data)
        assert "V10" in str(exc_info.value)
    else:
        _profile_from_dict(data)


@pytest.mark.parametrize("salary_min", [0, -1, -100])
def test_validate_V11_salary_positive(valid_profile_dict, salary_min):
    """V11: salary_min <= 0 must raise ProfileValidationError."""
    data = copy.deepcopy(valid_profile_dict)
    data["preferences"]["salary_min"] = salary_min
    with pytest.raises(ProfileValidationError) as exc_info:
        _profile_from_dict(data)
    assert "V11" in str(exc_info.value)


def test_validate_V11_salary_expected_positive(valid_profile_dict):
    """V11: salary_expected <= 0 must raise ProfileValidationError."""
    data = copy.deepcopy(valid_profile_dict)
    data["preferences"]["salary_expected"] = 0
    with pytest.raises(ProfileValidationError) as exc_info:
        _profile_from_dict(data)
    assert "V11" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Load tests
# ---------------------------------------------------------------------------


def test_profile_load_valid(valid_profile_yaml_file):
    """Profile.load() on a valid YAML file must succeed and set a 16-char hex hash."""
    profile = Profile.load(valid_profile_yaml_file)
    assert isinstance(profile.hash, str)
    assert len(profile.hash) == 16
    assert all(c in "0123456789abcdef" for c in profile.hash)


def test_profile_load_invalid_yaml(tmp_path):
    """Profile.load() on a syntactically broken YAML file must raise an error."""
    broken = tmp_path / "profile_broken.yaml"
    broken.write_text(
        "identity:\n  name: OK\n  bad: [\n",  # unclosed bracket
        encoding="utf-8",
    )
    with pytest.raises(Exception):  # YAMLError or ProfileValidationError
        Profile.load(str(broken))


# ---------------------------------------------------------------------------
# Projection tests
# ---------------------------------------------------------------------------


def test_for_evaluator_keys(valid_profile_yaml_file):
    """for_evaluator() must return exactly the 9 expected keys."""
    profile = Profile.load(valid_profile_yaml_file)
    result = profile.for_evaluator()
    expected_keys = {
        "skills",
        "anzsco_targets",
        "visa_type",
        "sponsorship_eligibility",
        "work_rights_statement",
        "seniority",
        "locations",
        "salary_min",
        "work_arrangement",
    }
    assert set(result.keys()) == expected_keys


def test_for_tailor_keys(valid_profile_yaml_file):
    """for_tailor() must contain claims, skills, voice_samples, signature
    and must NOT contain identity or work_auth."""
    profile = Profile.load(valid_profile_yaml_file)
    result = profile.for_tailor()
    assert "claims" in result
    assert "skills" in result
    assert "voice_samples" in result
    assert "signature" in result
    assert "identity" not in result
    assert "work_auth" not in result


def test_for_operator_keys(valid_profile_yaml_file):
    """for_operator() must contain identity, work_auth, preferences, custom_q_templates
    and must NOT contain claims or voice keys."""
    profile = Profile.load(valid_profile_yaml_file)
    result = profile.for_operator()
    assert "identity" in result
    assert "work_auth" in result
    assert "preferences" in result
    assert "custom_q_templates" in result
    assert "claims" not in result
    assert "voice" not in result
    assert "voice_samples" not in result


def test_for_connections_keys(valid_profile_yaml_file):
    """for_connections() must contain networking, identity (sub-dict with name/email/linkedin),
    claims, and signature."""
    profile = Profile.load(valid_profile_yaml_file)
    result = profile.for_connections()
    assert "networking" in result
    assert "claims" in result
    assert "signature" in result
    assert "identity" in result
    identity_sub = result["identity"]
    assert "name" in identity_sub
    assert "email" in identity_sub
    assert "linkedin" in identity_sub
    # Must not leak phone or address into connections projection
    assert "phone" not in identity_sub
    assert "address" not in identity_sub
