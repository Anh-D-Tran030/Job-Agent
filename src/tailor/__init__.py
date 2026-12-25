"""Tailor: resume rewriting, cover letter generation, and PDF/DOCX export.

Run with: python -m src.tailor [--db PATH] [--profile PATH] [--limit N] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import yaml

from src.db import DEFAULT_DB_PATH, get_db, init_db
from src.llm import LLMClient, BudgetExceeded
from src.profile import Profile

logger = logging.getLogger(__name__)

DEFAULT_PROFILE_PATH = os.path.join(
    os.environ.get("DATA_DIR", os.path.expanduser("~/Documents/job-agent-data")),
    "profile.yaml",
)
DATA_DIR = os.environ.get("DATA_DIR", os.path.expanduser("~/Documents/job-agent-data"))
CSS_PATH = Path(__file__).parent.parent.parent / "resume_styles.css"
TEMPLATE_PATH = Path(__file__).parent.parent.parent / "resume_template.html"


@dataclass
class TailorResult:
    tailored: int
    cover_letters: int
    cover_letters_skipped: int
    errors: int
    budget_exceeded: bool


def run(
    db_path: str = DEFAULT_DB_PATH,
    profile_path: str = DEFAULT_PROFILE_PATH,
    limit: int | None = None,
    dry_run: bool = False,
) -> TailorResult:
    """Run the Tailor pipeline on eligible jobs.

    Args:
        db_path: path to jobs.db
        profile_path: path to profile.yaml
        limit: max jobs to process (None = all eligible)
        dry_run: if True, no file writes or DB writes

    Returns:
        TailorResult with counts.
    """
    from src.tailor.rewriter import rewrite_claims
    from src.tailor.cover_letter import (
        research_company_context,
        extract_jd_requirements,
        generate_cover_letter,
    )
    from src.tailor.pdf import render_pdf, render_docx, validate_pdf, write_preview_text
    from src.tailor.embeddings import EmbeddingClient

    init_db(db_path)

    # Load thresholds from llm_routing.yaml
    routing_path = Path(__file__).parent.parent.parent / "llm_routing.yaml"
    with open(str(routing_path), "r", encoding="utf-8") as fh:
        routing_cfg = yaml.safe_load(fh)
    thresholds = routing_cfg.get("thresholds", {})
    tailor_threshold = thresholds.get("tailor_threshold", 5)
    submit_threshold = thresholds.get("submit_threshold", 7)

    profile = Profile.load(profile_path)

    conn = get_db(db_path)
    query = (
        "SELECT * FROM jobs WHERE status='scored' AND score >= ? "
        "ORDER BY score DESC, created_at"
    )
    params: list = [tailor_threshold]
    if limit is not None:
        query += " LIMIT ?"
        params.append(limit)
    rows = conn.execute(query, params).fetchall()
    conn.close()

    if dry_run:
        return TailorResult(
            tailored=0,
            cover_letters=0,
            cover_letters_skipped=0,
            errors=0,
            budget_exceeded=False,
        )

    llm_client = LLMClient(routing_config_path=str(routing_path), db_path=db_path)

    tailored = 0
    cover_letters = 0
    cover_letters_skipped = 0
    errors = 0
    budget_exceeded = False

    output_base = Path(DATA_DIR) / "outputs"
    profile_tailor = profile.for_tailor()

    for row in rows:
        job_id = row["job_id"]
        try:
            output_dir = output_base / job_id
            output_dir.mkdir(parents=True, exist_ok=True)

            job_row = dict(row)

            # Claim rewriting
            rewrite_result = rewrite_claims(job_row, profile_tailor, llm_client)

            # PDF + DOCX
            pdf_path = render_pdf(
                claims_output=rewrite_result.outputs,
                profile_identity=profile.identity,
                profile_skills=profile.skills,
                profile_education=profile.education,
                voice_summary=(profile.voice.get("samples") or [""])[0],
                output_dir=output_dir,
                css_path=CSS_PATH,
                template_path=TEMPLATE_PATH,
            )
            docx_path = render_docx(
                claims_output=rewrite_result.outputs,
                profile_identity=profile.identity,
                profile_skills=profile.skills,
                profile_education=profile.education,
                voice_summary=(profile.voice.get("samples") or [""])[0],
                output_dir=output_dir,
            )

            # PDF validation
            val_result = validate_pdf(pdf_path, rewrite_result.outputs, profile.skills, profile.identity)
            if not val_result.passed:
                logger.warning("PDF validation failures for job %s: %s", job_id, val_result.details)

            # Write preview text
            write_preview_text(pdf_path, output_dir)

            # Cover letter
            cover_letter_path_str: str | None = None
            cover_letter_status = "skipped_no_context"

            try:
                context = research_company_context(
                    company=row["company"] or "",
                    job_title=row["title"] or "",
                    llm_client=llm_client,
                    _fetch_fn=None,
                )
            except NotImplementedError:
                context = None

            if context is None:
                cover_letters_skipped += 1
                cover_letter_status = "skipped_no_context"
            else:
                requirements = extract_jd_requirements(row["jd_text"] or "", llm_client)
                try:
                    embedding_client = EmbeddingClient()
                    matched_claim = embedding_client.find_best_claim(requirements, profile.claims)
                except EnvironmentError:
                    matched_claim = profile.claims[0] if profile.claims else {}

                if matched_claim:
                    letter_text = generate_cover_letter(
                        company_context=context,
                        requirements=requirements,
                        matched_claim=matched_claim,
                        company=row["company"] or "",
                        job_title=row["title"] or "",
                        profile_tailor=profile_tailor,
                        llm_client=llm_client,
                    )
                    if letter_text:
                        cl_path = output_dir / "cover_letter.txt"
                        cl_path.write_text(letter_text, encoding="utf-8")
                        cover_letter_path_str = str(cl_path)
                        cover_letter_status = "generated"
                        cover_letters += 1
                    else:
                        cover_letter_status = "slop_rejected"
                        cover_letters_skipped += 1
                else:
                    cover_letter_status = "skipped_no_context"
                    cover_letters_skipped += 1

            # DB update
            new_status = "queued" if (row["score"] or 0) >= submit_threshold else "tailored"
            conn = get_db(db_path)
            try:
                with conn:
                    conn.execute(
                        """UPDATE jobs SET
                           tailored_resume_path = ?,
                           resume_docx_path = ?,
                           cover_letter_path = ?,
                           cover_letter_status = ?,
                           company_context_path = NULL,
                           pdf_validation_status = ?,
                           pdf_validation_details = ?,
                           tailor_violations = ?,
                           tailor_prompt_version = 'tailor_v1',
                           cover_letter_prompt_version = 'cover_letter_v1',
                           profile_hash_at_tailor = ?,
                           profile_hash_at_cover_letter = ?,
                           status = ?,
                           tailored_at = CURRENT_TIMESTAMP
                           WHERE job_id = ?""",
                        (
                            str(pdf_path),
                            str(docx_path),
                            cover_letter_path_str,
                            cover_letter_status,
                            "passed" if val_result.passed else "failed",
                            json.dumps(val_result.details),
                            rewrite_result.tailor_violations_json,
                            profile.hash,
                            profile.hash,
                            new_status,
                            job_id,
                        ),
                    )
            finally:
                conn.close()

            tailored += 1

        except BudgetExceeded:
            logger.warning("Daily LLM budget exceeded after %d jobs tailored", tailored)
            budget_exceeded = True
            break
        except Exception as exc:
            logger.error("Error tailoring job %s: %s", job_id, exc, exc_info=True)
            errors += 1
            continue

    return TailorResult(
        tailored=tailored,
        cover_letters=cover_letters,
        cover_letters_skipped=cover_letters_skipped,
        errors=errors,
        budget_exceeded=budget_exceeded,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Tailor: rewrite resumes and generate cover letters")
    parser.add_argument("--db", default=DEFAULT_DB_PATH, help="Path to jobs.db")
    parser.add_argument("--profile", default=DEFAULT_PROFILE_PATH, help="Path to profile.yaml")
    parser.add_argument("--limit", type=int, default=None, help="Max jobs to process")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report eligible jobs without writing any files")
    args = parser.parse_args()
    result = run(
        db_path=args.db,
        profile_path=args.profile,
        limit=args.limit,
        dry_run=args.dry_run,
    )
    print(
        f"Tailor complete: {result.tailored} tailored, "
        f"{result.cover_letters} cover letters, "
        f"{result.cover_letters_skipped} skipped (no context), "
        f"{result.errors} errors"
    )
    if result.budget_exceeded:
        print("WARNING: Daily LLM budget exceeded — some jobs were not tailored.")


if __name__ == "__main__":
    main()
