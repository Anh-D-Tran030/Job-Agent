"""Stage 1 portal detection — URL substring rules only. No network calls."""

PORTAL_SUBSTRINGS: list[tuple[str, str]] = [
    ("boards.greenhouse.io", "greenhouse"),
    ("greenhouse.io", "greenhouse"),
    ("jobs.lever.co", "lever"),
    ("lever.co", "lever"),
    ("wd3.myworkdayjobs.com", "workday"),
    ("myworkdayjobs.com", "workday"),
    ("workday.com", "workday"),
    ("seek.com.au", "seek_direct"),
    ("linkedin.com/jobs", "linkedin_easy"),
    ("linkedin.com/in/", "linkedin_easy"),
]

# Higher value = more preferred apply path
PORTAL_PRIORITY: dict[str, int] = {
    "greenhouse": 5,
    "lever": 4,
    "workday": 3,
    "seek_direct": 2,
    "linkedin_easy": 1,
    "manual": 0,
}


def detect_portal_type_guess(apply_url: str) -> str:
    """Map an apply URL to a portal type using URL substring rules.

    Returns one of: greenhouse | lever | workday | seek_direct |
                    linkedin_easy | manual
    """
    url_lower = apply_url.lower()
    for substring, portal_type in PORTAL_SUBSTRINGS:
        if substring in url_lower:
            return portal_type
    return "manual"
