"""Custom-Q handler — taxonomy classification and answer generation.

Unknown questions raise UnknownCustomQ so the worker can halt and prompt
human review rather than leaving a blank field.
"""

from __future__ import annotations

import re
from typing import Optional

from src.operator.errors import UnknownCustomQ

# Taxonomy: category → list of regex patterns (first match wins, case-insensitive)
TAXONOMY: dict[str, list[str]] = {
    "why_this_company": [
        r"why.*company",
        r"what.*attract.*you.*to",
        r"why.*want.*work.*here",
        r"why.*want.*work.*at",
        r"why do you want to work",
        r"why.*interest.*in.*us",
    ],
    "why_this_role": [
        r"why.*role",
        r"why.*position",
        r"what.*interest.*you.*about.*role",
        r"why.*apply.*for.*this",
    ],
    "availability": [
        r"when.*available",
        r"start date",
        r"availability",
    ],
    "salary_expectation": [
        r"salary.*expect",
        r"compensation",
        r"remuneration",
        r"pay.*expect",
    ],
    "visa_status": [
        r"visa",
        r"work.*authoris",
        r"right.*work",
        r"sponsorship",
        r"work.*permit",
        r"eligible.*work",
    ],
    "notice_period": [
        r"notice period",
        r"how.*soon.*start",
        r"weeks.*notice",
        r"notice.*required",
    ],
    "relocation": [
        r"willing.*reloc",
        r"open.*reloc",
        r"move.*for.*role",
        r"relocate",
    ],
}

# Pre-compiled patterns for performance
_COMPILED: dict[str, list[re.Pattern]] = {
    category: [re.compile(p, re.IGNORECASE) for p in patterns]
    for category, patterns in TAXONOMY.items()
}


def classify(question_text: str) -> str:
    """Classify a custom question text into a taxonomy category.

    Args:
        question_text: Raw label text of the custom question field.

    Returns:
        Taxonomy key (e.g. 'why_this_company') or 'other' if no match.
    """
    lowered = question_text.lower().strip()
    for category, patterns in _COMPILED.items():
        for pattern in patterns:
            if pattern.search(lowered):
                return category
    return "other"


def answer(
    classification: str,
    profile: dict,
    job: dict,
    *,
    jinja_env: Optional[object] = None,
) -> str:
    """Render the templated answer for a classified question.

    Args:
        classification: Result of classify(); must not be 'other'.
        profile: dict from Profile.for_operator()
        job: dict-like job row (must have 'company' and 'title')
        jinja_env: Optional pre-built Jinja2 Environment; created if None.

    Returns:
        Rendered answer string.

    Raises:
        UnknownCustomQ: if classification == 'other' (caller handles this).
        KeyError: if classification not in profile.custom_q_templates.
    """
    if classification == "other":
        raise UnknownCustomQ("(classification==other — question_text not available here)")

    custom_q_templates: dict = profile.get("custom_q_templates") or {}
    template_str = custom_q_templates.get(classification)

    if not template_str:
        # No template configured — return empty string so the caller can handle
        return ""

    # Render Jinja2 template with job context
    if jinja_env is None:
        from jinja2 import Environment  # noqa: PLC0415
        jinja_env = Environment(autoescape=False)  # plain-text answers, no HTML escaping

    template = jinja_env.from_string(template_str)
    return template.render(
        company=job.get("company") or "",
        role=job.get("title") or "",
        title=job.get("title") or "",
    )


__all__ = ["TAXONOMY", "classify", "answer", "UnknownCustomQ"]
