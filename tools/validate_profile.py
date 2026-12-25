"""validate_profile.py — CLI tool for validating a candidate profile YAML.

Usage:
    python tools/validate_profile.py [path/to/profile.yaml]

Exit codes:
    0 — profile is valid
    1 — profile failed validation (one or more rule violations)
    2 — file not found at the given path

This tool is suitable as a pre-commit hook or a standalone CI check.
It never modifies any files.
"""

import os
import sys

import yaml

# Ensure the project root is on sys.path so src.profile is importable
# when running as: python tools/validate_profile.py from the project root.
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from src.profile import Profile, ProfileValidationError  # noqa: E402


def _default_profile_path() -> str:
    """Return the default profile.yaml path from DATA_DIR env var or the fallback."""
    data_dir = os.environ.get("DATA_DIR")
    if data_dir:
        return os.path.join(data_dir, "profile.yaml")
    return os.path.expanduser("~/Documents/job-agent-data/profile.yaml")


def main(argv: list[str] | None = None) -> int:
    """Run the profile validator and return an exit code.

    Args:
        argv: argument list (defaults to sys.argv[1:]).

    Returns:
        0 on success, 1 on validation failure, 2 on file not found.
    """
    if argv is None:
        argv = sys.argv[1:]

    # Simple --help / -h support
    if argv and argv[0] in ("-h", "--help"):
        print(
            "Usage: python tools/validate_profile.py [path/to/profile.yaml]\n"
            "\n"
            "Validates a profile.yaml file against all schema rules.\n"
            "\n"
            "Arguments:\n"
            "  path   Path to profile.yaml (default: DATA_DIR/profile.yaml or\n"
            "         ~/Documents/job-agent-data/profile.yaml)\n"
            "\n"
            "Exit codes:\n"
            "  0  profile is valid\n"
            "  1  validation failed — rule violations printed to stderr\n"
            "  2  file not found at the given path"
        )
        return 0

    profile_path = argv[0] if argv else _default_profile_path()

    if not os.path.exists(profile_path):
        print(
            f"ERROR: profile.yaml not found at {profile_path}",
            file=sys.stderr,
        )
        return 2

    try:
        profile = Profile.load(profile_path)
    except ProfileValidationError as exc:
        for violation in exc.violations:
            print(violation, file=sys.stderr)
        print("VALIDATION FAILED — profile not updated", file=sys.stderr)
        return 1
    except yaml.YAMLError as exc:
        print(f"ERROR: could not parse YAML: {exc}", file=sys.stderr)
        print("VALIDATION FAILED — profile not updated", file=sys.stderr)
        return 1

    print(f"profile.yaml valid — hash: {profile.hash}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
