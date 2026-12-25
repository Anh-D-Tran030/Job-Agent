"""Connection-Finder orchestrator — ranks personas and generates LinkedIn drafts."""
from __future__ import annotations

import argparse
import json
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from src.db import DEFAULT_DB_PATH, get_db, init_db
from src.profile import Profile
from src.llm import LLMClient
from src.connections import dao
from src.connections.ranker import rank_personas, RankedPersona
from src.connections.drafter import generate_draft
from src.connections.verifier import verify_draft

DEFAULT_PROFILE_PATH = os.path.join(
    os.environ.get("DATA_DIR", os.path.expanduser("~/Documents/job-agent-data")),
    "profile.yaml",
)

DATA_DIR = os.environ.get("DATA_DIR", str(Path.home() / "Documents/job-agent-data"))


@dataclass
class ConnectionsResult:
    job_id: str
    drafts_written: int
    violations: list[str] = field(default_factory=list)


def run(
    job_id: str,
    db_path: str = DEFAULT_DB_PATH,
    profile_path: str = DEFAULT_PROFILE_PATH,
    routing_config_path: str = "llm_routing.yaml",
    data_dir: str = DATA_DIR,
) -> ConnectionsResult:
    """Orchestrate persona ranking and draft generation for a job.

    Args:
        job_id: The job_id to generate connection drafts for.
        db_path: Path to jobs.db.
        profile_path: Path to profile.yaml.
        routing_config_path: Path to llm_routing.yaml.
        data_dir: Base data directory for output files.

    Returns:
        ConnectionsResult summary.

    Raises:
        ValueError: If the job_id is not found in the database.
    """
    # Step 1: Load job
    conn = get_db(db_path)
    try:
        job = conn.execute(
            "SELECT job_id, title, company, jd_text, connections_path FROM jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
    finally:
        conn.close()

    if job is None:
        raise ValueError(f"Job not found: {job_id!r}")

    # Step 2: Load profile
    profile = Profile.load(profile_path)
    profile_data = profile.for_connections()

    # Step 3: Instantiate LLM client
    llm_client = LLMClient(routing_config_path=routing_config_path, db_path=db_path)

    # Step 4: Rank personas
    ranked_personas: list[RankedPersona] = rank_personas(job, profile_data, llm_client)

    # Step 5: Write connections.json and update jobs.connections_path
    output_dir = Path(data_dir) / "outputs" / job_id
    output_dir.mkdir(parents=True, exist_ok=True)

    connections_json_path = output_dir / "connections.json"
    ranking_summary = [
        {"persona": p.persona, "rank": p.rank, "reason": p.reason}
        for p in ranked_personas
    ]
    connections_json_path.write_text(
        json.dumps(ranking_summary, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    conn = get_db(db_path)
    try:
        conn.execute(
            "UPDATE jobs SET connections_path = ? WHERE job_id = ?",
            (str(connections_json_path), job_id),
        )
        conn.commit()
    finally:
        conn.close()

    # Step 6: Generate drafts
    drafts_dir = output_dir / "connection_drafts"
    drafts_dir.mkdir(parents=True, exist_ok=True)

    skills: list[str] = profile_data.get("networking", {}).get("skills", [])
    if not skills:
        skills = profile_data.get("skills", [])
    claims: list[dict] = profile_data.get("claims", [])

    # Determine model names from config
    import yaml
    with open(routing_config_path, "r", encoding="utf-8") as fh:
        routing_config = yaml.safe_load(fh)
    model_ranking = routing_config["calls"]["connection_ranking"]["model"]
    model_draft = routing_config["calls"]["connection_draft"]["model"]

    drafts_written = 0
    all_violations: list[str] = []

    for ranked_persona in ranked_personas:
        # 6a: Generate draft
        draft_text = generate_draft(ranked_persona, job, profile_data, llm_client)

        # 6b: Verify
        verifier_result = verify_draft(
            text=draft_text,
            company=job["company"] or "",
            jd_text=job["jd_text"] or "",
            profile_skills=skills,
            profile_claims=claims,
        )

        # 6c: Write .txt file
        draft_file = drafts_dir / f"{ranked_persona.persona}.txt"
        draft_file.write_text(draft_text, encoding="utf-8")

        # 6d: Insert into DB
        draft_id = uuid.uuid4().hex
        dao.insert_draft(
            db_path=db_path,
            draft_id=draft_id,
            job_id=job_id,
            persona=ranked_persona.persona,
            rank=ranked_persona.rank,
            ranking_reason=ranked_persona.reason,
            message_text=draft_text,
            word_count=len(draft_text.split()),
            verified=verifier_result.verified,
            violation_notes=verifier_result.violations if not verifier_result.verified else None,
            model_ranking=model_ranking,
            model_draft=model_draft,
        )

        drafts_written += 1
        if not verifier_result.verified:
            all_violations.extend(verifier_result.violations)

    return ConnectionsResult(
        job_id=job_id,
        drafts_written=drafts_written,
        violations=all_violations,
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Connection-Finder: rank personas and generate LinkedIn outreach drafts"
    )
    parser.add_argument("--job-id", required=True, help="Job ID to generate connection drafts for")
    parser.add_argument("--db", default=DEFAULT_DB_PATH, help="Path to jobs.db")
    parser.add_argument("--profile", default=DEFAULT_PROFILE_PATH, help="Path to profile.yaml")
    parser.add_argument("--routing", default="llm_routing.yaml", help="Path to llm_routing.yaml")
    parser.add_argument(
        "--data-dir",
        default=DATA_DIR,
        help="Base data directory for output files",
    )
    args = parser.parse_args()

    result = run(
        job_id=args.job_id,
        db_path=args.db,
        profile_path=args.profile,
        routing_config_path=args.routing,
        data_dir=args.data_dir,
    )
    print(
        f"Connections complete: job_id={result.job_id}, "
        f"drafts_written={result.drafts_written}, "
        f"violations={result.violations}"
    )
