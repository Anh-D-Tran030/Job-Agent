"""LLM-based LinkedIn connection message drafter."""
from __future__ import annotations

from src.llm import LLMClient
from src.connections.ranker import RankedPersona, PERSONA_DESCRIPTIONS

_SYSTEM_PROMPT_TEMPLATE = (
    "You are writing a LinkedIn connection request message on behalf of a job candidate.\n"
    "Hard constraints — you MUST follow all of these:\n"
    "1. Write exactly 80–120 words (count carefully).\n"
    "2. Do not mention any skill not in this list: {skills_list}.\n"
    "3. Do not add any quantifier or metric not in the provided claims.\n"
    "4. Include at least one named entity tied to {company} "
    "(e.g. a product, team, blog post, or known initiative).\n"
    "5. End with this exact signature: {signature}\n"
    "Output only the message text. No preamble. No markdown."
)


def generate_draft(
    ranked_persona: RankedPersona,
    job: object,
    profile_data: dict,
    llm_client: LLMClient,
) -> str:
    """Generate a LinkedIn connection message draft for a ranked persona.

    Args:
        ranked_persona: The persona to generate a draft for.
        job: sqlite3.Row or dict-like with title, company, jd_text, job_id.
        profile_data: Output of profile.for_connections().
        llm_client: Configured LLMClient instance.

    Returns:
        Raw draft text (not yet verified for length or skill constraints).
    """
    job_id = job["job_id"] if hasattr(job, "__getitem__") else getattr(job, "job_id", "unknown")
    title = job["title"] or ""
    company = job["company"] or ""
    jd_snippet = (job["jd_text"] or "")[:400]

    skills: list[str] = profile_data.get("networking", {}).get("skills", [])
    # Fallback: check if skills at top level of profile_data
    if not skills:
        skills = profile_data.get("skills", [])
    signature: str = profile_data.get("signature") or profile_data.get("networking", {}).get("signature") or ""
    candidate_name: str = profile_data.get("identity", {}).get("name") or "Candidate"

    claims: list[dict] = profile_data.get("claims", [])
    top_claims_text = "; ".join(
        f"{c.get('verb', '')} {c.get('object', '')}".strip()
        for c in claims[:3]
    )

    persona_label = PERSONA_DESCRIPTIONS.get(ranked_persona.persona, ranked_persona.persona)

    system_prompt = _SYSTEM_PROMPT_TEMPLATE.format(
        skills_list=", ".join(skills) if skills else "listed in profile",
        company=company,
        signature=signature,
    )

    user_prompt = (
        f"Persona to target: {ranked_persona.persona} — {persona_label}\n"
        f"Why this persona was chosen: {ranked_persona.reason}\n\n"
        f"Job title: {title}\n"
        f"Company: {company}\n"
        f"Job description excerpt: {jd_snippet}\n\n"
        f"Candidate name: {candidate_name}\n"
        f"Top claims: {top_claims_text}\n\n"
        "Write the LinkedIn connection message now."
    )

    response = llm_client.call(
        call_site="connection_draft",
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        job_id=job_id,
    )
    return response.content
