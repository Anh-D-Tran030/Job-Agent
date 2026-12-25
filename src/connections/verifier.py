"""Deterministic 4-rule verifier for LinkedIn connection message drafts."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# Known tech skill nouns for skill-leak detection (false-positive controlled)
_SKILL_NOUNS: frozenset[str] = frozenset({
    "python", "sql", "spark", "java", "scala", "go", "golang", "rust",
    "javascript", "typescript", "react", "vue", "angular", "node",
    "kubernetes", "docker", "terraform", "ansible", "helm",
    "aws", "azure", "gcp", "kafka", "redis", "postgres", "postgresql",
    "mysql", "mongodb", "elasticsearch", "airflow", "dbt", "flink",
    "pytorch", "tensorflow", "sklearn", "pandas", "numpy", "fastapi",
    "django", "flask", "graphql", "grpc", "hadoop", "hive",
})

_SLOP_RE = re.compile(
    r"(?i)(leverage|synerg|passion(?:ate)?|results.driven|"
    r"dynamic|proven track record|fast.paced|self.starter)"
)

_CAPITALIZED_MULTI_WORD_RE = re.compile(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+\b")


@dataclass
class VerifierResult:
    verified: bool
    violations: list[str] = field(default_factory=list)


def verify_draft(
    text: str,
    company: str,
    jd_text: str,
    profile_skills: list[str],
    profile_claims: list[dict],
) -> VerifierResult:
    """Run 4 deterministic rules on a draft message.

    Args:
        text: The draft message text to verify.
        company: Company name (for named entity check).
        jd_text: Job description text (for named entity extraction).
        profile_skills: List of skills from the candidate profile.
        profile_claims: Unused in verifier (reserved for future quantifier checks).

    Returns:
        VerifierResult with verified=True only if all 4 rules pass.
    """
    violations: list[str] = []

    # Rule 1 — Length
    word_count = len(text.split())
    if not (80 <= word_count <= 120):
        violations.append("length_violation")

    # Rule 2 — Named entity
    company_tokens = {t.lower() for t in company.split() if len(t) > 2}
    text_lower = text.lower()
    company_hit = any(tok in text_lower for tok in company_tokens)

    jd_entities = set(_CAPITALIZED_MULTI_WORD_RE.findall(jd_text))
    entity_hit = company_hit or any(ent in text for ent in jd_entities)
    if not entity_hit:
        violations.append("named_entity_missing")

    # Rule 3 — Skills must be subset of profile_skills
    profile_skills_lower = [s.lower() for s in profile_skills]
    words_lower = {w.lower().rstrip(".,;:") for w in text.split()}
    for skill_noun in _SKILL_NOUNS:
        if skill_noun in words_lower:
            # Check if it's covered by any profile skill (substring match)
            covered = any(skill_noun in ps for ps in profile_skills_lower)
            if not covered:
                violations.append("skill_outside_profile")
                break

    # Rule 4 — Anti-slop
    if _SLOP_RE.search(text):
        violations.append("slop_detected")

    return VerifierResult(verified=len(violations) == 0, violations=violations)
