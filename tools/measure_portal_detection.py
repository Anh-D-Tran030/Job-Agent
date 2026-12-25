"""Portal detection accuracy measurement tool.

Usage:
    python tools/measure_portal_detection.py --urls PATH_TO_JSONL

Gate 2 target: misdetect rate < 10% on 50 manually-confirmed URLs.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Allow running from project root without installing the package
_PROJECT_ROOT = Path(__file__).parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Measure Stage 1 portal detection accuracy against a JSONL fixture."
    )
    parser.add_argument("--urls", required=True, help="Path to portal_urls.jsonl fixture")
    args = parser.parse_args()

    fixture_path = Path(args.urls)
    if not fixture_path.exists():
        print(f"ERROR: fixture file not found: {fixture_path}", file=sys.stderr)
        sys.exit(1)

    # Import here so the tool fails clearly if the package is missing
    from src.scout.portal_detect import detect_portal_type_guess

    records = []
    with fixture_path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            records.append(json.loads(line))

    total = len(records)
    if total == 0:
        print("ERROR: no records in fixture file.", file=sys.stderr)
        sys.exit(1)

    correct = 0
    misdetections = []

    for rec in records:
        url = rec["url"]
        expected = rec["expected"]
        got = detect_portal_type_guess(url)
        if got == expected:
            correct += 1
        else:
            misdetections.append({"url": url, "expected": expected, "got": got})

    misdetected = total - correct
    accuracy = correct / total * 100
    misdetect_rate = misdetected / total * 100
    pass_gate = misdetect_rate < 10.0

    print("===== Portal Detection Accuracy Report =====")
    print(f"Total URLs:   {total}")
    print(f"Correct:      {correct}")
    print(f"Misdetected:  {misdetected}")
    print(f"Accuracy:     {accuracy:.1f}%")

    if misdetections:
        print("\nMisdetections:")
        for m in misdetections:
            print(f"  URL:      {m['url']}")
            print(f"  Expected: {m['expected']}")
            print(f"  Got:      {m['got']}")
            print("  ---")

    print(f"\nGate 2 target: misdetect rate < 10% on 50 manually-confirmed URLs.")
    status = "PASS" if pass_gate else "FAIL"
    print(f"Current result: {status} ({misdetect_rate:.1f}% {'<' if pass_gate else '>='} 10%)")


if __name__ == "__main__":
    main()
