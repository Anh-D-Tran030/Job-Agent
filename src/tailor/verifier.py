"""Deterministic atomic-claims verifier for Tailor gate. No LLM calls."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_QUANTIFIER_RE = re.compile(
    r'\b\d+\s*(years?|months?|TB|GB|users?|queries|%|x)\b',
    re.IGNORECASE,
)


@dataclass
class VerifierViolation:
    rule: str    # 'unknown_claim_id' | 'unknown_skill' | 'new_quantifier' | 'length_exceeded'
    detail: str  # human-readable explanation


@dataclass
class VerifierResult:
    violations: list[VerifierViolation] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return len(self.violations) == 0


def verify_claim_output(
    rewritten: dict,
    source_claim: dict,
    allowed_skills: list[str],
) -> VerifierResult:
    """Verify one rewritten claim against its source and the skills allowlist.

    Args:
        rewritten: LLM output item: {claim_id, rewritten_text, skills_used}
        source_claim: matching claim from profile.yaml.claims[]
        allowed_skills: profile.skills list

    Returns:
        VerifierResult with all accumulated violations.
    """
    violations: list[VerifierViolation] = []

    # Rule 1 — claim_id exists and matches source
    rewritten_id = rewritten.get("claim_id", "")
    source_id = source_claim.get("claim_id", "")
    if rewritten_id != source_id:
        violations.append(VerifierViolation(
            rule="unknown_claim_id",
            detail=f"rewritten claim_id '{rewritten_id}' does not match source claim_id '{source_id}'",
        ))

    # Rule 2 — skills_used ⊆ allowed_skills
    unknown = set(rewritten.get("skills_used", [])) - set(allowed_skills)
    if unknown:
        violations.append(VerifierViolation(
            rule="unknown_skill",
            detail=f"skills not in profile.skills: {sorted(unknown)}",
        ))

    # Rule 3 — no new numeric quantifiers vs source claim
    source_text = (
        source_claim.get("verb", "") + " "
        + source_claim.get("object", "") + " "
        + source_claim.get("context", "") + " "
        + source_claim.get("quantifier", "")
    )
    source_quantifiers = {m.group(0).lower() for m in _QUANTIFIER_RE.finditer(source_text)}
    rewritten_text = rewritten.get("rewritten_text", "")
    rewritten_quantifiers = {m.group(0).lower() for m in _QUANTIFIER_RE.finditer(rewritten_text)}
    new_quantifiers = rewritten_quantifiers - source_quantifiers
    if new_quantifiers:
        violations.append(VerifierViolation(
            rule="new_quantifier",
            detail=f"new quantifiers introduced: {sorted(new_quantifiers)}",
        ))

    # Rule 4 — length ≤ 2.5 × source canonical text
    source_canonical = source_claim.get("verb", "") + " " + source_claim.get("object", "")
    max_len = int(2.5 * max(len(source_canonical), 10))
    if len(rewritten_text) > max_len:
        violations.append(VerifierViolation(
            rule="length_exceeded",
            detail=(
                f"rewritten_text len {len(rewritten_text)} > max {max_len} "
                f"(2.5 × {len(source_canonical)})"
            ),
        ))

    return VerifierResult(violations=violations)


def verify_all_outputs(
    rewritten_list: list[dict],
    claims_by_id: dict[str, dict],
    allowed_skills: list[str],
) -> dict[str, VerifierResult]:
    """Verify all rewritten claims. Returns {claim_id: VerifierResult}."""
    results: dict[str, VerifierResult] = {}
    for rewritten in rewritten_list:
        claim_id = rewritten.get("claim_id", "")
        if claim_id not in claims_by_id:
            results[claim_id] = VerifierResult(violations=[VerifierViolation(
                rule="unknown_claim_id",
                detail=f"claim_id '{claim_id}' is not in profile claims",
            )])
            continue
        source_claim = claims_by_id[claim_id]
        results[claim_id] = verify_claim_output(rewritten, source_claim, allowed_skills)
    return results
