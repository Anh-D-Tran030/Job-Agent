"""Evaluator: LLM-score all 'new' jobs against the candidate profile.

Run with: python -m src.evaluator [--db PATH] [--profile PATH] [--limit N]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from src.db import DEFAULT_DB_PATH, get_db, init_db
from src.llm import BudgetExceeded, LLMClient
from src.profile import Profile

logger = logging.getLogger(__name__)

DEFAULT_PROFILE_PATH = os.path.join(
    os.environ.get("DATA_DIR", os.path.expanduser("~/Documents/job-agent-data")),
    "profile.yaml",
)

_PROMPT_DIR = Path(__file__).parent.parent.parent / "prompts"

# Pre-filter regex patterns
_RE_CITIZENSHIP = re.compile(
    r"(must be|requires?|australian)\s+(citizen|citizenship|permanent\s+residen)",
    re.IGNORECASE,
)
_RE_SENIORITY = re.compile(
    r"\b(senior\s+lead|principal|staff|director|vice\s+president|vp\b|c-suite|chief|head\s+of)",
    re.IGNORECASE,
)
_RE_EXPERIENCE = re.compile(
    r"\b(10\+|12\+|15\+|20\+)\s*years?\s*(of\s+)?(experience|exp)\b",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check_pre_filter(job_row: dict, profile: Profile) -> tuple[bool, str]:
    """Return (triggered, reason_name). triggered=True means fast-reject."""
    sponsorship_eligibility = profile.work_auth.get("sponsorship_eligibility", True)

    if not sponsorship_eligibility and _RE_CITIZENSHIP.search(job_row.get("jd_text") or ""):
        return True, "citizenship_required"

    if _RE_SENIORITY.search(job_row.get("title") or ""):
        return True, "seniority_too_high"

    if _RE_EXPERIENCE.search(job_row.get("jd_text") or ""):
        return True, "experience_gate"

    return False, ""


def _load_prompt_template() -> str:
    path = _PROMPT_DIR / "evaluator_v1.txt"
    if not path.exists():
        raise FileNotFoundError(
            f"Evaluator prompt template not found at {path}. "
            "Ensure prompts/evaluator_v1.txt exists in the project root."
        )
    return path.read_text(encoding="utf-8")


def run(
    db_path: str = DEFAULT_DB_PATH,
    profile_path: str = DEFAULT_PROFILE_PATH,
    limit: int | None = None,
) -> dict:
    """Process all status='new' rows. Return summary dict."""
    init_db(db_path)
    profile = Profile.load(profile_path)
    llm_client = LLMClient(db_path=db_path)
    prompt_template = _load_prompt_template()
    profile_snapshot = json.dumps(profile.for_evaluator(), ensure_ascii=False)

    conn = get_db(db_path)
    query = "SELECT * FROM jobs WHERE status='new' ORDER BY created_at"
    if limit is not None:
        query += f" LIMIT {int(limit)}"
    rows = conn.execute(query).fetchall()
    conn.close()

    scored = 0
    pre_filtered = 0
    errors = 0
    budget_exceeded = False

    for row in rows:
        row_dict = dict(row)
        job_id = row_dict["job_id"]

        triggered, reason = _check_pre_filter(row_dict, profile)
        if triggered:
            _write_scored(
                db_path=db_path,
                job_id=job_id,
                score=1,
                anzsco_code="none",
                score_reason=f"pre-filter: {reason}",
                evaluator_prompt_version="keyword_pre_filter_v1",
            )
            pre_filtered += 1
            continue

        jd_text = (row_dict.get("jd_text") or "")[:6000]
        prompt = (
            prompt_template
            .replace("{{PROFILE_SNAPSHOT}}", profile_snapshot)
            .replace("{{JD_TEXT}}", jd_text)
        )

        try:
            response = llm_client.call(
                "evaluator_score",
                messages=[{"role": "user", "content": prompt}],
                job_id=job_id,
                prompt_version="evaluator_v1",
            )
        except BudgetExceeded as exc:
            logger.warning("Budget exceeded: %s", exc)
            budget_exceeded = True
            break
        except Exception as exc:
            logger.error("LLM call failed for job %s: %s", job_id, exc)
            errors += 1
            continue

        try:
            parsed = json.loads(response.content)
            score = int(parsed["score"])
            score = max(1, min(10, score))
            anzsco_code = str(parsed.get("anzsco", "none"))
            score_reason = str(parsed.get("reason", ""))
        except (json.JSONDecodeError, KeyError, ValueError) as exc:
            logger.warning("JSON parse error for job %s: %s", job_id, exc)
            _write_scored(
                db_path=db_path,
                job_id=job_id,
                score=None,
                anzsco_code=None,
                score_reason="parse_error",
                evaluator_prompt_version="evaluator_v1",
            )
            errors += 1
            continue

        _write_scored(
            db_path=db_path,
            job_id=job_id,
            score=score,
            anzsco_code=anzsco_code,
            score_reason=score_reason,
            evaluator_prompt_version="evaluator_v1",
        )
        scored += 1

    return {
        "scored": scored,
        "pre_filtered": pre_filtered,
        "errors": errors,
        "budget_exceeded": budget_exceeded,
    }


def _write_scored(
    *,
    db_path: str,
    job_id: str,
    score,
    anzsco_code,
    score_reason: str,
    evaluator_prompt_version: str,
) -> None:
    conn = get_db(db_path)
    try:
        conn.execute(
            """UPDATE jobs SET
               score = ?, anzsco_code = ?, score_reason = ?,
               evaluator_prompt_version = ?,
               status = 'scored', scored_at = CURRENT_TIMESTAMP
               WHERE job_id = ?""",
            (score, anzsco_code, score_reason, evaluator_prompt_version, job_id),
        )
        conn.commit()
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluator: score new jobs")
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Max jobs to score in this run (for testing)",
    )
    args = parser.parse_args()
    result = run(db_path=args.db, profile_path=args.profile, limit=args.limit)
    print(
        f"Evaluator complete: {result['scored']} scored, "
        f"{result['pre_filtered']} pre-filtered, {result['errors']} errors"
    )
    if result["budget_exceeded"]:
        print("WARNING: Daily LLM budget exceeded — some jobs were not scored.")


if __name__ == "__main__":
    main()
