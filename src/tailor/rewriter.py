"""LLM-based claim rewriter for Tailor gate."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.llm import LLMClient, BudgetExceeded
from src.tailor.verifier import verify_all_outputs, VerifierResult

logger = logging.getLogger(__name__)
_PROMPT_DIR = Path(__file__).parent.parent.parent / "prompts"


@dataclass
class RewriteResult:
    outputs: list[dict]                           # enriched with role, company, dates
    violations_by_claim: dict[str, VerifierResult]
    tailor_violations_json: str                   # json.dumps of remaining violations after retries
    prompt_version: str                           # "tailor_v1"
    retry_used: bool


def _load_prompt() -> str:
    return (_PROMPT_DIR / "tailor_v1.txt").read_text(encoding="utf-8")


def _build_messages(prompt: str) -> list[dict]:
    return [{"role": "user", "content": prompt}]


def _fill_prompt(template: str, profile_tailor: dict, job_row: dict, violations_text: str = "") -> str:
    prompt = template
    prompt = prompt.replace("{{CLAIMS_JSON}}", json.dumps(profile_tailor.get("claims", []), ensure_ascii=False))
    prompt = prompt.replace("{{SKILLS_ALLOWLIST}}", json.dumps(profile_tailor.get("skills", []), ensure_ascii=False))
    prompt = prompt.replace("{{VOICE_SAMPLES}}", json.dumps(profile_tailor.get("voice_samples", []), ensure_ascii=False))
    prompt = prompt.replace("{{JD_TEXT}}", (job_row.get("jd_text") or "")[:4000])
    prompt = prompt.replace("{{VIOLATIONS}}", violations_text)
    return prompt


def _parse_llm_output(content: str) -> list[dict] | None:
    """Parse JSON array from LLM response. Returns None on failure."""
    content = content.strip()
    # Strip markdown code fences if present
    if content.startswith("```"):
        lines = content.split("\n")
        lines = [l for l in lines if not l.startswith("```")]
        content = "\n".join(lines).strip()
    try:
        parsed = json.loads(content)
        if isinstance(parsed, list):
            return parsed
        return None
    except (json.JSONDecodeError, ValueError):
        return None


def _enrich_outputs(parsed: list[dict], claims_by_id: dict[str, dict]) -> list[dict]:
    """Add role, company, dates from source claims to each output item."""
    enriched = []
    for item in parsed:
        cid = item.get("claim_id", "")
        source = claims_by_id.get(cid, {})
        enriched.append({
            **item,
            "role": source.get("role", ""),
            "company": source.get("company", ""),
            "dates": source.get("dates", ""),
        })
    return enriched


def _fallback_outputs(claims: list[dict]) -> list[dict]:
    """Return original claim text as fallback when both LLM attempts fail."""
    return [
        {
            "claim_id": c.get("claim_id", ""),
            "rewritten_text": f"{c.get('verb', '')} {c.get('object', '')}".strip(),
            "skills_used": c.get("skills", []),
            "role": c.get("role", ""),
            "company": c.get("company", ""),
            "dates": c.get("dates", ""),
        }
        for c in claims
    ]


def rewrite_claims(
    job_row: dict,
    profile_tailor: dict,
    llm_client: LLMClient,
) -> RewriteResult:
    """Rewrite profile claims to match the job description.

    Args:
        job_row: jobs table row dict (needs job_id, jd_text)
        profile_tailor: output of profile.for_tailor()
        llm_client: LLMClient instance

    Returns:
        RewriteResult with enriched outputs and violation details.
    """
    job_id = job_row.get("job_id")
    claims = profile_tailor.get("claims", [])
    claims_by_id = {c.get("claim_id", ""): c for c in claims}
    template = _load_prompt()

    # --- First attempt ---
    prompt = _fill_prompt(template, profile_tailor, job_row, violations_text="")
    try:
        response = llm_client.call(
            "tailor_rewrite",
            messages=_build_messages(prompt),
            job_id=job_id,
            prompt_version="tailor_v1",
        )
        parsed = _parse_llm_output(response.content)
    except BudgetExceeded:
        raise
    except Exception as exc:
        logger.warning("LLM call failed on first attempt: %s", exc)
        raise

    if parsed is None:
        logger.warning("tailor_rewrite: parse failure on first attempt for job %s", job_id)
        return RewriteResult(
            outputs=_fallback_outputs(claims),
            violations_by_claim={},
            tailor_violations_json=json.dumps({"error": "parse_failure"}),
            prompt_version="tailor_v1",
            retry_used=False,
        )

    # --- Verify ---
    violations_by_claim = verify_all_outputs(parsed, claims_by_id, profile_tailor.get("skills", []))
    any_violations = any(not r.passed for r in violations_by_claim.values())

    if not any_violations:
        return RewriteResult(
            outputs=_enrich_outputs(parsed, claims_by_id),
            violations_by_claim=violations_by_claim,
            tailor_violations_json=json.dumps({}),
            prompt_version="tailor_v1",
            retry_used=False,
        )

    # --- Retry with violation details ---
    violation_lines = []
    for cid, result in violations_by_claim.items():
        if not result.passed:
            rules = [f"{v.rule}: {v.detail}" for v in result.violations]
            violation_lines.append(f"{cid}: [{', '.join(rules)}]")
    violations_text = "VIOLATIONS FOUND — fix before rewriting:\n" + "\n".join(violation_lines)

    prompt_retry = _fill_prompt(template, profile_tailor, job_row, violations_text=violations_text)
    try:
        response_retry = llm_client.call(
            "tailor_rewrite",
            messages=_build_messages(prompt_retry),
            job_id=job_id,
            prompt_version="tailor_v1_retry",
        )
        parsed_retry = _parse_llm_output(response_retry.content)
    except BudgetExceeded:
        raise
    except Exception as exc:
        logger.warning("LLM call failed on retry attempt: %s", exc)
        parsed_retry = None

    if parsed_retry is None:
        logger.warning("tailor_rewrite: parse failure on retry for job %s", job_id)
        return RewriteResult(
            outputs=_fallback_outputs(claims),
            violations_by_claim=violations_by_claim,
            tailor_violations_json=json.dumps({"error": "parse_failure_on_retry"}),
            prompt_version="tailor_v1",
            retry_used=True,
        )

    violations_retry = verify_all_outputs(parsed_retry, claims_by_id, profile_tailor.get("skills", []))
    remaining = {
        cid: [{"rule": v.rule, "detail": v.detail} for v in r.violations]
        for cid, r in violations_retry.items()
        if not r.passed
    }

    if remaining:
        # Fall back to original text for violated claims, keep good rewrites
        fallback_map = {c.get("claim_id", ""): c for c in claims}
        final_outputs = []
        for item in parsed_retry:
            cid = item.get("claim_id", "")
            if cid in remaining:
                src = fallback_map.get(cid, {})
                final_outputs.append({
                    "claim_id": cid,
                    "rewritten_text": f"{src.get('verb', '')} {src.get('object', '')}".strip(),
                    "skills_used": src.get("skills", []),
                    "role": src.get("role", ""),
                    "company": src.get("company", ""),
                    "dates": src.get("dates", ""),
                })
            else:
                final_outputs.append(_enrich_outputs([item], claims_by_id)[0])
        return RewriteResult(
            outputs=final_outputs,
            violations_by_claim=violations_retry,
            tailor_violations_json=json.dumps(remaining),
            prompt_version="tailor_v1",
            retry_used=True,
        )

    return RewriteResult(
        outputs=_enrich_outputs(parsed_retry, claims_by_id),
        violations_by_claim=violations_retry,
        tailor_violations_json=json.dumps({}),
        prompt_version="tailor_v1",
        retry_used=True,
    )
