"""Profile loader, validator, and data projections for the Job Application Agent.

Usage:
    from src.profile import Profile, ProfileValidationError

    profile = Profile.load("path/to/profile.yaml")
    evaluator_data = profile.for_evaluator()
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

import yaml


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

VALID_WORK_ARRANGEMENTS = {"remote", "hybrid", "onsite"}

_PHONE_RE = re.compile(r"^\+61 4\d{2} \d{3} \d{3}$")
_EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")


class ProfileValidationError(Exception):
    """Raised when a profile fails one or more validation checks.

    Attributes:
        violations: list of human-readable violation messages (one per rule).
    """

    def __init__(self, violations: list[str]) -> None:
        self.violations = violations
        super().__init__("\n".join(violations))


class Profile:
    """Parsed and validated candidate profile.

    Instantiate via Profile.load(path) — do not call __init__ directly.
    """

    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

        # Convenience accessors for frequently referenced sub-dicts
        self.identity: dict[str, Any] = data.get("identity", {})
        self.work_auth: dict[str, Any] = data.get("work_auth", {})
        self.preferences: dict[str, Any] = data.get("preferences", {})
        self.targets: dict[str, Any] = data.get("targets", {})
        self.skills: list[str] = data.get("skills", [])
        self.claims: list[dict[str, Any]] = data.get("claims", [])
        self.education: list[dict[str, Any]] = data.get("education", [])
        self.custom_q_templates: dict[str, Any] = data.get("custom_q_templates", {})
        self.networking: dict[str, Any] = data.get("networking", {})
        self.voice: dict[str, Any] = data.get("voice", {})
        self.scout: dict[str, Any] = data.get("scout", {})
        self.outcomes: dict[str, Any] = data.get("outcomes", {})
        self.safety: dict[str, Any] = data.get("safety", {})

        # Computed hash (set after validation in load())
        self.hash: str = ""

    @classmethod
    def load(cls, path: str) -> "Profile":
        """Load a profile YAML file, validate it, and return a Profile instance.

        Args:
            path: Filesystem path to the profile YAML file.

        Raises:
            FileNotFoundError: if the file does not exist (caller handles this).
            yaml.YAMLError: if the file is not valid YAML.
            ProfileValidationError: if the profile fails any validation rule.
        """
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()

        data: dict[str, Any] = yaml.safe_load(raw)
        if not isinstance(data, dict):
            raise ProfileValidationError(["Profile YAML must be a mapping at the top level."])

        profile = cls(data)
        profile.validate()

        # Compute canonical hash after validation passes
        canonical_bytes = yaml.dump(data, sort_keys=True, allow_unicode=True).encode("utf-8")
        profile.hash = hashlib.sha256(canonical_bytes).hexdigest()[:16]

        return profile

    def validate(self) -> None:
        """Run all 11 validation rules.

        Raises:
            ProfileValidationError: with all discovered violations collected.
        """
        violations: list[str] = []

        # V1 — Required top-level keys
        for key in REQUIRED_TOP_LEVEL_KEYS:
            if key not in self._data:
                violations.append(f"V1: missing required top-level key '{key}'")

        # Stop here if V1 fails — subsequent checks dereference these keys
        if violations:
            raise ProfileValidationError(violations)

        # V2 — identity.phone format
        phone = self.identity.get("phone", "")
        if not isinstance(phone, str) or not _PHONE_RE.match(phone):
            violations.append(
                f"V2: identity.phone '{phone}' does not match required format +61 4XX XXX XXX"
            )

        # V3 — identity.email format
        email = self.identity.get("email", "")
        if not isinstance(email, str) or not _EMAIL_RE.match(email):
            violations.append(
                f"V3: identity.email '{email}' does not match required email format"
            )

        # V4 — claim.skills[] ⊆ profile.skills
        profile_skills_set = set(self.skills) if isinstance(self.skills, list) else set()
        if isinstance(self.claims, list):
            for claim in self.claims:
                if not isinstance(claim, dict):
                    continue
                claim_id = claim.get("claim_id", "<unknown>")
                claim_skills = claim.get("skills", [])
                if not isinstance(claim_skills, list):
                    continue
                unknown = set(claim_skills) - profile_skills_set
                if unknown:
                    violations.append(
                        f"V4: claim '{claim_id}' references skills not in profile.skills: "
                        f"{sorted(unknown)}"
                    )

        # V5 — claim_id must be unique
        if isinstance(self.claims, list):
            seen_ids: dict[str, int] = {}
            for idx, claim in enumerate(self.claims):
                if not isinstance(claim, dict):
                    continue
                cid = claim.get("claim_id")
                if cid is None:
                    violations.append(f"V5: claim at index {idx} is missing 'claim_id'")
                    continue
                if cid in seen_ids:
                    violations.append(
                        f"V5: duplicate claim_id '{cid}' at indices {seen_ids[cid]} and {idx}"
                    )
                else:
                    seen_ids[cid] = idx

        # V6 — version consistency within file (duplicate claim_id already caught by V5;
        #       if no duplicates exist, version is trivially consistent within this file)
        #       This check is a no-op beyond V5 for Gate 1; cross-file monotone is Gate 3.

        # V7 — targets.anzsco is a non-empty list with required keys
        anzsco = self.targets.get("anzsco")
        if not isinstance(anzsco, list) or len(anzsco) == 0:
            violations.append("V7: targets.anzsco must be a non-empty list")
        else:
            for i, entry in enumerate(anzsco):
                if not isinstance(entry, dict):
                    violations.append(f"V7: targets.anzsco[{i}] must be a mapping")
                    continue
                for required_key in ("code", "title", "rationale"):
                    if required_key not in entry:
                        violations.append(
                            f"V7: targets.anzsco[{i}] missing required key '{required_key}'"
                        )

        # V8 — skills is a non-empty list of strings
        skills = self.skills
        if not isinstance(skills, list) or len(skills) == 0:
            violations.append("V8: skills must be a non-empty list")
        else:
            for i, skill in enumerate(skills):
                if not isinstance(skill, str):
                    violations.append(f"V8: skills[{i}] must be a string, got {type(skill).__name__}")

        # V9 — safety.linkedin_auto_submit must be a boolean
        auto_submit = self.safety.get("linkedin_auto_submit")
        if not isinstance(auto_submit, bool):
            violations.append(
                f"V9: safety.linkedin_auto_submit must be a boolean, got "
                f"{type(auto_submit).__name__} value '{auto_submit}'"
            )

        # V10 — preferences.work_arrangement must be one of the valid enum values
        arrangement = self.preferences.get("work_arrangement")
        if arrangement not in VALID_WORK_ARRANGEMENTS:
            violations.append(
                f"V10: preferences.work_arrangement '{arrangement}' must be one of: "
                f"{sorted(VALID_WORK_ARRANGEMENTS)}"
            )

        # V11 — salary_min and salary_expected must be positive integers
        for field in ("salary_min", "salary_expected"):
            value = self.preferences.get(field)
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                violations.append(
                    f"V11: preferences.{field} must be a positive integer (> 0), got '{value}'"
                )

        if violations:
            raise ProfileValidationError(violations)

    # ---- Projection methods ----

    def for_evaluator(self) -> dict[str, Any]:
        """Return only the fields the Evaluator agent needs for JD scoring."""
        return {
            "skills": self.skills,
            "anzsco_targets": self.targets.get("anzsco", []),
            "visa_type": self.work_auth.get("visa_type"),
            "sponsorship_eligibility": self.work_auth.get("sponsorship_eligibility"),
            "work_rights_statement": self.work_auth.get("work_rights_statement"),
            "seniority": self.targets.get("seniority"),
            "locations": self.targets.get("locations", []),
            "salary_min": self.preferences.get("salary_min"),
            "work_arrangement": self.preferences.get("work_arrangement"),
        }

    def for_tailor(self) -> dict[str, Any]:
        """Return only the fields the Tailor agent needs for resume rewriting."""
        return {
            "claims": self.claims,
            "skills": self.skills,
            "voice_samples": self.voice.get("samples", []),
            "signature": self.voice.get("signature"),
        }

    def for_operator(self) -> dict[str, Any]:
        """Return only the fields the Operator agent needs for form-filling."""
        return {
            "identity": self.identity,
            "work_auth": self.work_auth,
            "preferences": self.preferences,
            "custom_q_templates": self.custom_q_templates,
        }

    def for_connections(self) -> dict[str, Any]:
        """Return only the fields the Connection-Finder agent needs for outreach."""
        return {
            "networking": self.networking,
            "identity": {
                "name": self.identity.get("name"),
                "email": self.identity.get("email"),
                "linkedin": self.identity.get("linkedin"),
            },
            "claims": self.claims,
            "signature": self.networking.get("signature"),
        }
