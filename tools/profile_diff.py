"""profile_diff.py — Profile change classifier (PRD §5.4).

Detects edits to profile.yaml, classifies the change, writes a profile_changes
row, and flags affected jobs as needs_retailor.

Usage:
    python -m tools.profile_diff [--profile PATH] [--last PATH] [--db PATH] [--dry-run]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import yaml

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from src.db import DEFAULT_DB_PATH, get_db  # noqa: E402


_TERMINAL_STATUSES = ("submitted", "skipped", "rejected", "manual", "manual_linkedin")


def _data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR", str(Path.home() / "Documents/job-agent-data")))


def _default_profile_path() -> str:
    return str(_data_dir() / "profile.yaml")


def _default_last_path() -> str:
    return str(_data_dir() / ".profile.last.yaml")


def _compute_hash(d: dict) -> str:
    """sha256[:16] of yaml.dump(d, sort_keys=True)."""
    serialized = yaml.dump(d or {}, sort_keys=True).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()[:16]


def _claims_by_id(claims: list) -> dict[str, dict]:
    result: dict[str, dict] = {}
    if not isinstance(claims, list):
        return result
    for c in claims:
        if isinstance(c, dict) and "claim_id" in c:
            result[c["claim_id"]] = c
    return result


def _classify(old: dict, new: dict) -> tuple[str, dict]:
    """Classify a profile diff. Returns (classification, diff_summary)."""
    old = old or {}
    new = new or {}

    old_claims = _claims_by_id(old.get("claims", []))
    new_claims = _claims_by_id(new.get("claims", []))
    old_skills = set(old.get("skills", []) or [])
    new_skills = set(new.get("skills", []) or [])

    added_claims = sorted(set(new_claims) - set(old_claims))
    deleted_claims = sorted(set(old_claims) - set(new_claims))
    modified_claims = sorted(
        cid for cid in (set(old_claims) & set(new_claims))
        if old_claims[cid] != new_claims[cid]
    )
    added_skills = sorted(new_skills - old_skills)
    deleted_skills = sorted(old_skills - new_skills)

    # Top-level keys (excluding claims and skills, which are handled above)
    other_old = {k: v for k, v in old.items() if k not in ("claims", "skills")}
    other_new = {k: v for k, v in new.items() if k not in ("claims", "skills")}
    other_added = set(other_new) - set(other_old)
    other_deleted = set(other_old) - set(other_new)
    other_modified = {k for k in (set(other_old) & set(other_new)) if other_old[k] != other_new[k]}

    summary = {
        "added_claims": added_claims,
        "modified_claims": modified_claims,
        "deleted_claims": deleted_claims,
        "added_skills": added_skills,
        "deleted_skills": deleted_skills,
    }

    if deleted_claims or deleted_skills or other_deleted:
        return "deleting", summary
    if modified_claims or other_modified:
        return "modifying", summary
    if added_claims or added_skills or other_added:
        return "additive", summary
    return "cosmetic", summary


def _apply_policy(db_path: str, classification: str, diff_summary: dict) -> int:
    """Apply PRD §5.4 status-aware policy. Returns count of newly flagged jobs."""
    if classification not in ("modifying", "deleting"):
        return 0

    conn = get_db(db_path)
    try:
        cur = conn.execute(
            "UPDATE jobs SET needs_retailor = 1 "
            "WHERE status = 'tailored' AND needs_retailor = 0"
        )
        affected = cur.rowcount or 0

        placeholders = ",".join("?" * len(_TERMINAL_STATUSES))
        rows = conn.execute(
            f"SELECT job_id FROM jobs WHERE status IN ({placeholders})",
            _TERMINAL_STATUSES,
        ).fetchall()
        note = f"profile changed: {classification}"
        for row in rows:
            conn.execute(
                "INSERT INTO outcomes "
                "(outcome_id, job_id, event_type, event_at, source_channel, notes, created_at) "
                "VALUES (?, ?, 'profile_drift', datetime('now'), 'manual_entry', ?, datetime('now'))",
                (uuid.uuid4().hex, row["job_id"], note),
            )
        conn.commit()
        return affected
    finally:
        conn.close()


def _write_profile_changes(
    db_path: str,
    old_hash: str,
    new_hash: str,
    diff_summary: dict,
    classification: str,
    affected_jobs: int,
) -> str:
    change_id = uuid.uuid4().hex
    conn = get_db(db_path)
    try:
        conn.execute(
            "INSERT INTO profile_changes "
            "(change_id, changed_at, old_hash, new_hash, diff_summary, "
            " classification, affected_jobs, validation_passed) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                change_id,
                datetime.now(timezone.utc).isoformat(),
                old_hash,
                new_hash,
                json.dumps(diff_summary, sort_keys=True),
                classification,
                affected_jobs,
                1,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return change_id


def _load_yaml(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return data if isinstance(data, dict) else {}


def diff_profiles(current_path: str, last_path: str, db_path: str) -> str:
    """Compute diff, apply policy, write profile_changes row. Returns classification."""
    current = _load_yaml(current_path)
    last = _load_yaml(last_path)
    old_hash = _compute_hash(last)
    new_hash = _compute_hash(current)
    if old_hash == new_hash:
        return "cosmetic"

    classification, summary = _classify(last, current)
    affected = _apply_policy(db_path, classification, summary)
    _write_profile_changes(db_path, old_hash, new_hash, summary, classification, affected)
    return classification


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools.profile_diff",
        description="Classify profile.yaml changes and flag affected jobs.",
    )
    parser.add_argument("--profile", default=_default_profile_path(),
                        help="Path to current profile.yaml.")
    parser.add_argument("--last", default=_default_last_path(),
                        help="Path to .profile.last.yaml snapshot.")
    parser.add_argument("--db", default=DEFAULT_DB_PATH, help="Path to jobs.db.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print classification only; write nothing.")
    args = parser.parse_args(argv)

    if not os.path.exists(args.profile):
        print(f"ERROR: profile not found at {args.profile}", file=sys.stderr)
        return 2

    # Validate via tools.validate_profile.main(argv) — exit 0 means valid.
    from tools.validate_profile import main as validate_main
    rc = validate_main([args.profile])
    if rc != 0:
        print("ERROR: profile validation failed; aborting diff.", file=sys.stderr)
        return 1

    current = _load_yaml(args.profile)
    last = _load_yaml(args.last)
    old_hash = _compute_hash(last)
    new_hash = _compute_hash(current)

    if old_hash == new_hash:
        print("classification: cosmetic")
        print("affected_tailored_jobs: 0")
        print("No changes.")
        return 0

    classification, summary = _classify(last, current)

    if args.dry_run:
        print(f"classification: {classification}")
        print(f"diff_summary: {json.dumps(summary, sort_keys=True)}")
        print("dry-run: no rows written")
        return 0

    affected = _apply_policy(args.db, classification, summary)
    change_id = _write_profile_changes(
        args.db, old_hash, new_hash, summary, classification, affected
    )

    Path(args.last).parent.mkdir(parents=True, exist_ok=True)
    with open(args.last, "w", encoding="utf-8") as fh:
        yaml.safe_dump(current, fh, sort_keys=True)

    print(f"classification: {classification}")
    print(f"affected_tailored_jobs: {affected}")
    print(f"profile_changes row written: {change_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
