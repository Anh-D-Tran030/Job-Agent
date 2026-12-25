"""Cover letter pipeline for Tailor gate.

Production note: research_company_context() raises NotImplementedError when
_fetch_fn=None. The CLI entry point (src/tailor/__init__.py) must supply a
real _fetch_fn if web research is desired. In Gate 3 tests, _fetch_fn is
always injected. Real MCP/DuckDuckGo integration is deferred to Gate 5.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Callable

from src.llm import LLMClient

logger = logging.getLogger(__name__)
_PROMPT_DIR = Path(__file__).parent.parent.parent / "prompts"

_BANNED_PATTERNS = [
    re.compile(r"\bI am writing to\b", re.IGNORECASE),
    re.compile(r"\bexpress my interest\b", re.IGNORECASE),
    re.compile(r"\bpassionate about\b", re.IGNORECASE),
    re.compile(r"\bleverage\b", re.IGNORECASE),
    re.compile(r"\bsynergi", re.IGNORECASE),
    re.compile(r"\bteam player\b", re.IGNORECASE),
    re.compile(r"\bhit the ground running\b", re.IGNORECASE),
    re.compile(r"\bexcited to contribute\b", re.IGNORECASE),
    re.compile(r"\bstrong background in\b", re.IGNORECASE),
    re.compile(r"\bproven track record\b", re.IGNORECASE),
    re.compile(r"\bresults.driven\b", re.IGNORECASE),
    re.compile(r"\bexcited to (join|apply|be part of)\b", re.IGNORECASE),
]

_STOP_WORDS = frozenset({"I", "The", "A", "An", "In", "Of", "To", "And", "Or", "For", "With", "At", "By"})
_SPECIFICITY_RE = re.compile(r'\b[A-Z][a-zA-Z0-9+#.]*\b|\b\d+\b')


def check_cover_letter(text: str) -> list[str]:
    """Run anti-slop checks on cover letter text.

    Returns list of violation strings (empty list = pass).
    """
    violations: list[str] = []

    # Banned phrase checks
    for pat in _BANNED_PATTERNS:
        if pat.search(text):
            violations.append(f"banned_phrase: {pat.pattern!r}")

    # Length check (word count)
    words = text.split()
    wc = len(words)
    if wc < 80 or wc > 200:
        violations.append(f"length_{wc}_words")

    # Specificity check
    matches = _SPECIFICITY_RE.findall(text)
    specific = [m for m in matches if m not in _STOP_WORDS]
    if len(specific) < 1:
        violations.append("insufficient_specificity")

    return violations


def research_company_context(
    company: str,
    job_title: str,
    llm_client: LLMClient,
    _fetch_fn: Callable[[str], str] | None = None,
) -> list[dict] | None:
    """Research company context for cover letter personalization.

    Args:
        company: company name
        job_title: job title being applied for
        llm_client: LLMClient instance
        _fetch_fn: injectable fetch function (query: str) -> str (raw search results).
                   When None, raises NotImplementedError (production requires MCP at CLI layer).

    Returns:
        List of {"signal": str, "source": str} dicts (2-3 items), or None if no context.
    """
    if _fetch_fn is None:
        raise NotImplementedError(
            "Production web research requires MCP tool call at runtime. "
            "Supply a _fetch_fn to enable research in this environment."
        )

    query = f"{company} {job_title} news product launch 2024 2025"
    raw_text = _fetch_fn(query)

    if not raw_text or not raw_text.strip():
        return None

    # Filter via LLM to keep only recent, specific signals
    filter_prompt = (
        f"Given the following raw research text about {company}, extract 2-3 specific, "
        f"recent signals (from the last 12 months) that would be useful to mention in a "
        f"cover letter for a {job_title} role. Reject generic mission statements. "
        f"Return ONLY a JSON array of objects: "
        f'[{{"signal": "...", "source": "..."}}]. '
        f"Return an empty array [] if no specific signals are found.\n\n"
        f"RAW TEXT:\n{raw_text[:2000]}"
    )

    try:
        response = llm_client.call(
            "company_context_filter",
            messages=[{"role": "user", "content": filter_prompt}],
        )
        content = response.content.strip()
        if content.startswith("```"):
            lines = content.split("\n")
            lines = [l for l in lines if not l.startswith("```")]
            content = "\n".join(lines).strip()
        signals = json.loads(content)
        if not isinstance(signals, list) or len(signals) == 0:
            return None
        return signals[:3]
    except (json.JSONDecodeError, Exception) as exc:
        logger.warning("company_context_filter failed: %s", exc)
        return None


def extract_jd_requirements(jd_text: str, llm_client: LLMClient) -> list[str]:
    """Extract top requirements from a job description.

    Returns list of up to 5 requirement strings, or [] on failure.
    """
    template = (_PROMPT_DIR / "jd_requirements_v1.txt").read_text(encoding="utf-8")
    prompt = template.replace("{{JD_TEXT}}", jd_text[:3000])

    try:
        response = llm_client.call(
            "jd_requirement_extraction",
            messages=[{"role": "user", "content": prompt}],
        )
        content = response.content.strip()
        if content.startswith("```"):
            lines = content.split("\n")
            lines = [l for l in lines if not l.startswith("```")]
            content = "\n".join(lines).strip()
        requirements = json.loads(content)
        if isinstance(requirements, list):
            return requirements[:5]
        return []
    except (json.JSONDecodeError, Exception) as exc:
        logger.warning("jd_requirement_extraction parse failure: %s", exc)
        return []


def generate_cover_letter(
    company_context: list[dict],
    requirements: list[str],
    matched_claim: dict,
    company: str,
    job_title: str,
    profile_tailor: dict,
    llm_client: LLMClient,
) -> str | None:
    """Generate and validate a cover letter.

    Returns the cover letter string on success, or None if both attempts fail anti-slop checks.
    """
    template = (_PROMPT_DIR / "cover_letter_v1.txt").read_text(encoding="utf-8")

    def _fill(violations_text: str) -> str:
        prompt = template
        prompt = prompt.replace("{{COMPANY_CONTEXT}}", json.dumps(company_context, ensure_ascii=False))
        prompt = prompt.replace("{{JD_REQUIREMENTS}}", json.dumps(requirements, ensure_ascii=False))
        claim_excerpt = {
            k: matched_claim.get(k, "")
            for k in ("claim_id", "verb", "object", "context", "quantifier")
        }
        prompt = prompt.replace("{{MATCHED_CLAIM}}", json.dumps(claim_excerpt, ensure_ascii=False))
        prompt = prompt.replace("{{COMPANY_NAME}}", company)
        prompt = prompt.replace("{{ROLE_TITLE}}", job_title)
        prompt = prompt.replace("{{VOICE_SAMPLES}}", json.dumps(profile_tailor.get("voice_samples", []), ensure_ascii=False))
        prompt = prompt.replace("{{SIGNATURE}}", profile_tailor.get("signature") or "")
        prompt = prompt.replace("{{VIOLATIONS}}", violations_text)
        return prompt

    # First attempt
    prompt1 = _fill(violations_text="")
    try:
        resp1 = llm_client.call(
            "cover_letter_generation",
            messages=[{"role": "user", "content": prompt1}],
            prompt_version="cover_letter_v1",
        )
        text1 = resp1.content.strip()
    except Exception as exc:
        logger.warning("cover_letter_generation first attempt failed: %s", exc)
        return None

    violations1 = check_cover_letter(text1)
    if not violations1:
        return text1

    # Retry with violations
    violations_text = "VIOLATIONS FOUND — fix each before returning:\n" + "\n".join(violations1)
    prompt2 = _fill(violations_text=violations_text)
    try:
        resp2 = llm_client.call(
            "cover_letter_generation",
            messages=[{"role": "user", "content": prompt2}],
            prompt_version="cover_letter_v1_retry",
        )
        text2 = resp2.content.strip()
    except Exception as exc:
        logger.warning("cover_letter_generation retry failed: %s", exc)
        return None

    violations2 = check_cover_letter(text2)
    if not violations2:
        return text2

    logger.warning("cover_letter_generation: both attempts failed anti-slop checks")
    return None
