"""LLM-based persona ranker for LinkedIn outreach connections."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from src.llm import LLMClient

logger = logging.getLogger(__name__)

PERSONA_DESCRIPTIONS: dict[str, str] = {
    "hiring_manager": (
        "The person with direct hiring authority for this role. "
        "Best for senior roles or when you have strong evidence of fit."
    ),
    "direct_tech_lead": (
        "The engineering or technical lead who would be the day-to-day manager. "
        "Best when JD emphasises technical depth or specific tech stack."
    ),
    "team_member_same_role": (
        "A current employee in the same or equivalent role. "
        "Best for peer-level insight and referral potential."
    ),
    "recent_grad_same_role": (
        "A junior or recent-graduate employee in a similar role. "
        "Best when you want an approachable first contact or referral."
    ),
    "inhouse_recruiter": (
        "The internal recruiter or talent acquisition specialist for this company. "
        "Best when the application is in early stages or for companies with active TA teams."
    ),
    "referral_path_alum": (
        "A fellow alumnus of your university who works at the company. "
        "Best when alumni connection is detected — highest response rate."
    ),
}

_PERSONA_LIST = "\n".join(
    f"- {slug}: {desc}" for slug, desc in PERSONA_DESCRIPTIONS.items()
)

_SYSTEM_PROMPT = f"""You are a LinkedIn outreach strategist.
Given a job posting and candidate profile, rank the top 3 personas for outreach.

Available personas:
{_PERSONA_LIST}

Output ONLY valid JSON with this exact schema:
{{
  "ranked_personas": [
    {{"persona": "<slug>", "rank": 1, "reason": "<one sentence>"}},
    {{"persona": "<slug>", "rank": 2, "reason": "<one sentence>"}},
    {{"persona": "<slug>", "rank": 3, "reason": "<one sentence>"}}
  ]
}}
No markdown. No extra text. Just the JSON object."""


@dataclass
class RankedPersona:
    persona: str
    rank: int
    reason: str


class ConnectionRankingError(Exception):
    """Raised when persona ranking fails after retries."""

    def __init__(self, job_id: str) -> None:
        super().__init__(f"Persona ranking failed for job_id={job_id!r} after 2 attempts")
        self.job_id = job_id


def _parse_ranked_personas(content: str) -> list[RankedPersona] | None:
    """Parse LLM JSON response into RankedPersona list. Returns None on failure."""
    content = content.strip()
    if content.startswith("```"):
        lines = [l for l in content.split("\n") if not l.startswith("```")]
        content = "\n".join(lines).strip()
    try:
        data = json.loads(content)
        personas = data.get("ranked_personas", [])
        if not isinstance(personas, list) or len(personas) < 3:
            return None
        return [
            RankedPersona(
                persona=p["persona"],
                rank=p["rank"],
                reason=p["reason"],
            )
            for p in personas[:3]
        ]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


def _alumni_hook(
    ranked: list[RankedPersona],
    alumni_of: list[str],
    jd_text: str,
    company: str,
) -> list[RankedPersona]:
    """Force referral_path_alum to rank 1 if alumni connection detected."""
    haystack = (jd_text + " " + company).lower()
    for university in alumni_of:
        if university.lower() in haystack:
            # Remove referral_path_alum if already present
            filtered = [p for p in ranked if p.persona != "referral_path_alum"]
            alum = RankedPersona(
                persona="referral_path_alum",
                rank=1,
                reason=f"Alumni connection detected: {university}",
            )
            result = [alum] + filtered[:2]
            for i, p in enumerate(result):
                p.rank = i + 1
            return result
    return ranked


def rank_personas(
    job: object,
    profile_data: dict,
    llm_client: LLMClient,
) -> list[RankedPersona]:
    """Rank top 3 LinkedIn outreach personas for a job.

    Args:
        job: sqlite3.Row or dict-like with title, company, jd_text, job_id.
        profile_data: Output of profile.for_connections().
        llm_client: Configured LLMClient instance.

    Returns:
        List of 3 RankedPersona objects (rank 1 = highest priority).

    Raises:
        ConnectionRankingError: If both LLM parse attempts fail.
    """
    job_id = job["job_id"] if hasattr(job, "__getitem__") else getattr(job, "job_id", "unknown")
    title = job["title"] or ""
    company = job["company"] or ""
    jd_text = (job["jd_text"] or "")[:800]

    alumni_of: list[str] = (
        profile_data.get("networking", {}).get("alumni_of") or []
    )
    candidate_name: str = (
        profile_data.get("identity", {}).get("name") or "Candidate"
    )

    user_prompt = (
        f"Job title: {title}\n"
        f"Company: {company}\n"
        f"Job description (excerpt): {jd_text}\n\n"
        f"Candidate name: {candidate_name}\n"
        f"Candidate alumni_of: {', '.join(alumni_of) if alumni_of else 'none'}\n\n"
        "Rank the top 3 outreach personas for this candidate and job."
    )

    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]

    # First attempt
    response = llm_client.call(
        call_site="connection_ranking",
        messages=messages,
        job_id=job_id,
    )
    ranked = _parse_ranked_personas(response.content)

    if ranked is None:
        logger.warning("connection_ranking: parse failure on first attempt for job %s", job_id)
        # Retry once
        response2 = llm_client.call(
            call_site="connection_ranking",
            messages=messages,
            job_id=job_id,
        )
        ranked = _parse_ranked_personas(response2.content)

    if ranked is None:
        raise ConnectionRankingError(job_id)

    # Apply alumni hook
    ranked = _alumni_hook(ranked, alumni_of, job["jd_text"] or "", company)

    return ranked
