# Job Application Agent

A single-user tool that finds roles, drafts tailored applications and waits for my review before submitting.

**Status:** in development.

## Overview

The pipeline finds open roles, scores them against a profile, tailors application documents and queues them for operator-assisted submission. The pipeline runs as: Scout → Evaluator → Tailor → Operator → Dashboard. Review mode is on by default; no form is submitted without human approval. All PII (profile, resume, session cookies) lives outside the repo in an encrypted DATA_DIR volume.

## Architecture

```
Scout ──► Evaluator ──► Tailor ──► Operator ──► Confirm (human)
                                       │
                               Connection-Finder (Gate 6, independent)
                                       │
                               Streamlit Dashboard (8 tabs)
                                       │
                               Outcomes tracking (email ingest, ghost detection)
```

| Module | Responsibility |
|--------|---------------|
| src/scout/ | Tier-1 job scraping (SEEK, Indeed, GradConnection, curated) |
| src/evaluator/ | LLM score against profile, threshold gate |
| src/tailor/ | Resume rewrite, cover letter, PDF/DOCX export |
| src/operator/ | Per-portal ATS handlers, review mode, state machine |
| src/connections/ | LinkedIn connection persona ranking + draft |
| src/outcomes/ | Email ingest, ghost detection, portal re-scrape |
| src/dashboard/ | Streamlit 8-tab UI + DAO layer |
| src/llm/ | OpenRouter client, cost tracking, quality sampling |
| src/profile/ | profile.yaml loader, validator, diff classifier |

## Setup

**Prerequisites:** Python 3.12+, Docker (optional), encrypted DATA_DIR volume.

1. Clone repo.
2. Create DATA_DIR on an encrypted volume:
   ```bash
   mkdir -p ~/Documents/job-agent-data/secrets
   ```
3. Set `OPENROUTER_API_KEY` and `OPENAI_API_KEY` in your shell environment. Keep the keys outside the repository.
4. Copy `profile.example.yaml` to `DATA_DIR/profile.yaml` and fill in personal data.
5. Install dependencies:
   ```bash
   pip install -r requirements.txt && playwright install chromium
   ```
6. Validate your profile:
   ```bash
   python -m tools.validate_profile $DATA_DIR/profile.yaml
   ```
7. Bootstrap portal sessions (repeat for each portal you use):
   ```bash
   python -m tools.bootstrap_session greenhouse
   python -m tools.bootstrap_session lever
   ```

## Running

**Local (no Docker):**
```bash
export DATA_DIR=~/Documents/job-agent-data
python main.py --all --db $DATA_DIR/jobs.db --profile $DATA_DIR/profile.yaml
streamlit run src/dashboard/app.py
# When ready for operator review:
python main.py --operator
```

**Docker:**
```bash
export DATA_DIR=~/Documents/job-agent-data
docker compose up -d dashboard
docker compose run --rm -e OPENROUTER_API_KEY -e OPENAI_API_KEY app
```

**Individual stages:**
```bash
python main.py --scout    # scrape new jobs
python main.py --evaluate # score unscored jobs
python main.py --tailor   # tailor approved jobs
python main.py --operator # run operator worker (headed browser, review mode)
```

**Dry-run (no mutations):**
```bash
python main.py --all --dry-run --db /tmp/test.db --profile $DATA_DIR/profile.yaml
```

## Portal Coverage

| Portal | ATS Type | Handler | Status | Notes |
|--------|----------|---------|--------|-------|
| SEEK | seek_direct | src/operator/seek_direct.py | Verified (Gate 4c) | |
| Greenhouse | greenhouse | src/operator/greenhouse.py | Verified (Gate 4a) | |
| Lever | lever | src/operator/lever.py | Verified (Gate 4b) | |
| Workday | workday | src/operator/workday.py | Verified (Gate 4d) | Per-tenant memory |
| LinkedIn | — | None | Discovery only | status=manual_linkedin; no auto-apply |

## Development

**Running tests:**
```bash
pytest tests/ -v
```

**Adding a portal:**
1. Subclass `BaseHandler` in `src/operator/{portal}.py`
2. Add to `router.py` dispatch table
3. Add HTML fixtures to `tests/fixtures/{portal}/`
4. Create `tests/test_operator_{portal}.py`

**Profile changes:**
```bash
python -m tools.profile_diff --profile $DATA_DIR/profile.yaml
```

## Security Notes

- **PII isolation:** `profile.yaml`, `jobs.db`, `outputs/`, `secrets/` live in `DATA_DIR` — never in the repo. Enforced by `.gitignore` and `.dockerignore`. The Docker image mounts DATA_DIR as `/data` at runtime; nothing sensitive is `COPY`'d into the image.
- **Auto-submit disabled by default.** Enabling requires 5 consecutive CONFIRMED canaries per portal (`auto_submit_enabled` column, defaults `FALSE`).
- **LinkedIn: discovery only.** No auto-connect, no auto-message, no auto-apply. A `linkedin.py` handler does not exist; LinkedIn jobs route to `status=manual_linkedin`.
- **Session files** (`portal_sessions/`) are `chmod 600`; stored in `DATA_DIR/secrets/`.
- **Test fixtures:** `tools/capture_form.py` scrubs PII before writing to `tests/fixtures/`.
- **Double-submit prevention:** any ambiguous post-submit state routes to `status=submit_unknown` and requires human reconciliation — never auto-retry.
