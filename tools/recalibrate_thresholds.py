"""recalibrate_thresholds.py — Derive tailor_threshold and submit_threshold from JD calibration data.

Usage:
    python tools/recalibrate_thresholds.py --jds PATH_TO_JSONL [OPTIONS]

Options:
    --jds PATH          Path to calibration JSONL file (required)
    --test              Evaluate on held-out test split (jd-081 to jd-100)
                        instead of deriving from training split (jd-001 to jd-080)
    --model MODEL       LLM model slug for OpenRouter (default: deepseek/deepseek-chat)
    --profile PATH      Path to profile.yaml (default: DATA_DIR/profile.yaml or
                        ~/Documents/job-agent-data/profile.yaml)
    --tailor-threshold N  Tailor threshold to evaluate in --test mode
    --submit-threshold N  Submit threshold to evaluate in --test mode

Exit codes:
    0   success (report printed to stdout)
    1   error (missing file, bad config, etc.)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import warnings
from typing import Any

import yaml

# Ensure project root is on sys.path so src.profile is importable
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from src.profile import Profile, ProfileValidationError  # noqa: E402

_PROMPT_PATH = os.path.join(_PROJECT_ROOT, "prompts", "evaluator_v1.txt")
_ROUTING_PATH = os.path.join(_PROJECT_ROOT, "llm_routing.yaml")

# Training split: jd-001 through jd-080
_TRAIN_START = 1
_TRAIN_END = 80
# Test split: jd-081 through jd-100
_TEST_START = 81
_TEST_END = 100

# Cost estimates per 1K tokens (rough; update as pricing changes)
_COST_PER_1K_INPUT_USD = 0.00014   # deepseek-chat
_COST_PER_1K_OUTPUT_USD = 0.00028


def _default_profile_path() -> str:
    data_dir = os.environ.get("DATA_DIR")
    if data_dir:
        return os.path.join(data_dir, "profile.yaml")
    return os.path.expanduser("~/Documents/job-agent-data/profile.yaml")


def _parse_jd_id_num(jd_id: str) -> int | None:
    """Extract the numeric suffix from a jd_id string like 'jd-001' -> 1."""
    try:
        return int(jd_id.split("-")[-1])
    except (ValueError, IndexError):
        return None


def _load_routing_config() -> dict[str, Any]:
    if not os.path.exists(_ROUTING_PATH):
        return {"provider": {"base_url": "https://openrouter.ai/api/v1"}}
    with open(_ROUTING_PATH, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _load_jds(jds_path: str, train_mode: bool) -> list[dict[str, Any]]:
    """Load and filter the JSONL records for the appropriate split."""
    records: list[dict[str, Any]] = []
    with open(jds_path, "r", encoding="utf-8") as fh:
        for line_num, line in enumerate(fh, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                warnings.warn(f"Line {line_num}: invalid JSON — {exc}", stacklevel=2)
                continue
            jd_id = record.get("jd_id", "")
            num = _parse_jd_id_num(jd_id)
            if num is None:
                warnings.warn(f"Line {line_num}: cannot parse jd_id '{jd_id}' — skipping", stacklevel=2)
                continue
            if train_mode and _TRAIN_START <= num <= _TRAIN_END:
                records.append(record)
            elif not train_mode and _TEST_START <= num <= _TEST_END:
                records.append(record)
    return records


def _call_evaluator(
    client: Any,
    model: str,
    prompt: str,
    jd_id: str,
) -> int | None:
    """Call the LLM and return the parsed score, or None on failure."""
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=100,
            temperature=0.0,
        )
        raw_text = response.choices[0].message.content.strip()
        # Remove markdown fences if the model added them
        if raw_text.startswith("```"):
            raw_text = raw_text.split("```")[1]
            if raw_text.startswith("json"):
                raw_text = raw_text[4:]
        parsed = json.loads(raw_text)
        score = int(parsed["score"])
        if not (0 <= score <= 10):
            warnings.warn(f"{jd_id}: score {score} out of range [0,10] — clamping", stacklevel=2)
            score = max(0, min(10, score))
        return score
    except Exception as exc:  # noqa: BLE001
        warnings.warn(f"{jd_id}: LLM call or parse failed — {exc}", stacklevel=2)
        return None


def _compute_metrics(
    results: list[dict[str, Any]],
    tailor_threshold: int,
    submit_threshold: int,
) -> dict[str, float]:
    """Compute agreement, precision, recall for both thresholds."""
    scored = [r for r in results if r["llm_score"] is not None]
    n = len(scored)
    if n == 0:
        return {
            "tailor_agreement": 0.0,
            "tailor_precision": 0.0,
            "tailor_recall": 0.0,
            "submit_agreement": 0.0,
            "submit_precision": 0.0,
            "submit_recall": 0.0,
        }

    # Tailor metrics
    tailor_tp = tailor_fp = tailor_fn = tailor_tn = 0
    tailor_agree = 0
    for r in scored:
        pred = r["llm_score"] >= tailor_threshold
        actual = r["human_tailor"]
        if pred == actual:
            tailor_agree += 1
        if pred and actual:
            tailor_tp += 1
        elif pred and not actual:
            tailor_fp += 1
        elif not pred and actual:
            tailor_fn += 1
        else:
            tailor_tn += 1

    tailor_prec = tailor_tp / (tailor_tp + tailor_fp) if (tailor_tp + tailor_fp) > 0 else 0.0
    tailor_rec = tailor_tp / (tailor_tp + tailor_fn) if (tailor_tp + tailor_fn) > 0 else 0.0

    # Submit metrics
    submit_tp = submit_fp = submit_fn = submit_tn = 0
    submit_agree = 0
    for r in scored:
        pred = r["llm_score"] >= submit_threshold
        actual = r["human_submit"]
        if pred == actual:
            submit_agree += 1
        if pred and actual:
            submit_tp += 1
        elif pred and not actual:
            submit_fp += 1
        elif not pred and actual:
            submit_fn += 1
        else:
            submit_tn += 1

    submit_prec = submit_tp / (submit_tp + submit_fp) if (submit_tp + submit_fp) > 0 else 0.0
    submit_rec = submit_tp / (submit_tp + submit_fn) if (submit_tp + submit_fn) > 0 else 0.0

    return {
        "tailor_agreement": tailor_agree / n,
        "tailor_precision": tailor_prec,
        "tailor_recall": tailor_rec,
        "submit_agreement": submit_agree / n,
        "submit_precision": submit_prec,
        "submit_recall": submit_rec,
    }


def _find_best_threshold(
    results: list[dict[str, Any]],
    candidates: list[int],
    key: str,
    tie_break_lower: bool,
) -> int:
    """Return the threshold with highest agreement; break ties by lower/higher value."""
    scored = [r for r in results if r["llm_score"] is not None]
    if not scored:
        return candidates[0]

    best_thresh = candidates[0]
    best_agree = -1.0

    for t in candidates:
        agree_count = sum(
            1 for r in scored if (r["llm_score"] >= t) == r[key]
        )
        agree = agree_count / len(scored)
        if agree > best_agree:
            best_agree = agree
            best_thresh = t
        elif agree == best_agree:
            if tie_break_lower and t < best_thresh:
                best_thresh = t
            elif not tie_break_lower and t > best_thresh:
                best_thresh = t

    return best_thresh


def _print_report(
    mode: str,
    n_scored: int,
    n_skipped: int,
    tailor_threshold: int,
    submit_threshold: int,
    metrics: dict[str, float],
    estimated_cost: float,
) -> None:
    tailor_pass = metrics["tailor_agreement"] >= 0.80
    submit_pass = metrics["submit_agreement"] >= 0.90

    print("===== Threshold Calibration Report =====")
    print(f"Mode: {mode}")
    print(f"JDs scored: {n_scored} (skipped: {n_skipped})")
    print()
    print(f"tailor_threshold = {tailor_threshold}")
    print(f"  {mode.capitalize()} agreement: {metrics['tailor_agreement'] * 100:.1f}%")
    print(f"  Precision (tailor decisions): {metrics['tailor_precision'] * 100:.1f}%")
    print(f"  Recall (tailor decisions): {metrics['tailor_recall'] * 100:.1f}%")
    print()
    print(f"submit_threshold = {submit_threshold}")
    print(f"  {mode.capitalize()} agreement: {metrics['submit_agreement'] * 100:.1f}%")
    print(f"  Precision: {metrics['submit_precision'] * 100:.1f}%")
    print(f"  Recall: {metrics['submit_recall'] * 100:.1f}%")
    print()
    print("Gate 1 pass criterion:")
    print(f"  tailor_agreement >= 80%: {'PASS' if tailor_pass else 'FAIL'}")
    print(f"  submit_agreement >= 90%: {'PASS' if submit_pass else 'FAIL'}")
    print()
    print(f"Estimated cost: ${estimated_cost:.4f}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="recalibrate_thresholds.py",
        description="Derive tailor_threshold and submit_threshold from JD calibration data.",
    )
    parser.add_argument(
        "--jds",
        required=True,
        metavar="PATH",
        help="Path to calibration JSONL file (e.g. calibration/jds.jsonl)",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Evaluate on held-out test split (jd-081 to jd-100)",
    )
    parser.add_argument(
        "--model",
        default="deepseek/deepseek-chat",
        metavar="MODEL",
        help="LLM model slug for OpenRouter (default: deepseek/deepseek-chat)",
    )
    parser.add_argument(
        "--profile",
        default=None,
        metavar="PATH",
        help="Path to profile.yaml (default: DATA_DIR/profile.yaml)",
    )
    parser.add_argument(
        "--tailor-threshold",
        type=int,
        default=None,
        metavar="N",
        help="Tailor threshold for --test mode evaluation",
    )
    parser.add_argument(
        "--submit-threshold",
        type=int,
        default=None,
        metavar="N",
        help="Submit threshold for --test mode evaluation",
    )

    args = parser.parse_args(argv)

    # Validate inputs
    if not os.path.exists(args.jds):
        print(f"ERROR: JSONL file not found at {args.jds}", file=sys.stderr)
        return 1

    profile_path = args.profile or _default_profile_path()
    if not os.path.exists(profile_path):
        print(f"ERROR: profile.yaml not found at {profile_path}", file=sys.stderr)
        return 1

    # Load profile
    try:
        profile = Profile.load(profile_path)
    except ProfileValidationError as exc:
        print(f"ERROR: profile validation failed — {exc}", file=sys.stderr)
        return 1

    # Load LLM routing config
    routing = _load_routing_config()
    base_url = routing.get("provider", {}).get("base_url", "https://openrouter.ai/api/v1")

    # Load OpenAI SDK pointed at OpenRouter
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        print(
            "ERROR: OPENROUTER_API_KEY environment variable not set",
            file=sys.stderr,
        )
        return 1

    try:
        from openai import OpenAI  # noqa: PLC0415
    except ImportError:
        print("ERROR: 'openai' package not installed. Run: pip install openai", file=sys.stderr)
        return 1

    client = OpenAI(api_key=api_key, base_url=base_url)

    # Load prompt template
    if not os.path.exists(_PROMPT_PATH):
        print(f"ERROR: prompt template not found at {_PROMPT_PATH}", file=sys.stderr)
        return 1
    with open(_PROMPT_PATH, "r", encoding="utf-8") as fh:
        prompt_template = fh.read()

    # Prepare profile snapshot once
    import json as json_mod  # noqa: PLC0415
    profile_snapshot = json_mod.dumps(profile.for_evaluator(), ensure_ascii=False)

    # Load and filter JD records
    train_mode = not args.test
    jd_records = _load_jds(args.jds, train_mode=train_mode)

    if not jd_records:
        print(
            f"WARNING: no JD records found for {'training' if train_mode else 'test'} split.",
            file=sys.stderr,
        )

    # Score each JD
    results: list[dict[str, Any]] = []
    n_skipped = 0
    estimated_tokens = 0

    for record in jd_records:
        jd_id = record.get("jd_id", "?")
        jd_text = record.get("jd_text", "")

        prompt = (
            prompt_template
            .replace("{{PROFILE_SNAPSHOT}}", profile_snapshot)
            .replace("{{JD_TEXT}}", jd_text)
        )

        estimated_tokens += len(prompt) // 4  # rough token estimate

        llm_score = _call_evaluator(client, args.model, prompt, jd_id)
        if llm_score is None:
            n_skipped += 1

        results.append(
            {
                "jd_id": jd_id,
                "llm_score": llm_score,
                "human_score": record.get("human_score"),
                "human_tailor": record.get("human_tailor", False),
                "human_submit": record.get("human_submit", False),
            }
        )

        # Rate limit: 1 request per second minimum
        time.sleep(1)

    n_scored = len(results) - n_skipped
    estimated_cost = (estimated_tokens / 1000) * _COST_PER_1K_INPUT_USD

    mode_label = "test" if args.test else "training"

    if args.test:
        # Evaluate mode: use provided thresholds or fall back to defaults
        tailor_threshold = args.tailor_threshold if args.tailor_threshold is not None else 5
        submit_threshold = args.submit_threshold if args.submit_threshold is not None else 7
    else:
        # Training mode: find best thresholds
        tailor_threshold = _find_best_threshold(
            results,
            candidates=[3, 4, 5, 6],
            key="human_tailor",
            tie_break_lower=True,  # ties: prefer lower (more recall)
        )
        submit_threshold = _find_best_threshold(
            results,
            candidates=[5, 6, 7, 8],
            key="human_submit",
            tie_break_lower=False,  # ties: prefer higher (more precision)
        )

    metrics = _compute_metrics(results, tailor_threshold, submit_threshold)
    _print_report(mode_label, n_scored, n_skipped, tailor_threshold, submit_threshold, metrics, estimated_cost)

    return 0


if __name__ == "__main__":
    sys.exit(main())
