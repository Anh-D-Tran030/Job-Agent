"""SQLite schema DDL for jobs.db — v2 schema, 11 tables, WAL mode."""

SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS sessions (
  session_id          TEXT PRIMARY KEY,
  portal              TEXT,
  tenant_id           TEXT,
  storage_state_path  TEXT,
  status              TEXT,
  last_validated_at   TIMESTAMP,
  validated_via       TEXT,
  expires_at          TIMESTAMP,
  consecutive_fails   INTEGER DEFAULT 0,
  bootstrap_notes     TEXT
);

CREATE TABLE IF NOT EXISTS workday_tenants (
  tenant_id          TEXT PRIMARY KEY,
  selectors_json     TEXT,
  page_sequence      TEXT,
  success_count      INTEGER DEFAULT 0,
  last_success_at    TIMESTAMP,
  quirks_notes       TEXT,
  current_status     TEXT DEFAULT 'healthy'
);

CREATE TABLE IF NOT EXISTS workday_custom_qa (
  qa_id            TEXT PRIMARY KEY,
  tenant_id        TEXT REFERENCES workday_tenants(tenant_id),
  question_hash    TEXT,
  question_text    TEXT,
  classification   TEXT,
  answer_text      TEXT,
  source           TEXT,
  created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(tenant_id, question_hash)
);

CREATE TABLE IF NOT EXISTS portal_health (
  portal_id                  TEXT PRIMARY KEY,
  last_smoke_test_at         TIMESTAMP,
  last_smoke_test_result     TEXT,
  last_dom_drift_at          TIMESTAMP,
  current_status             TEXT DEFAULT 'healthy',
  weighted_failure_rate      REAL,
  consecutive_failures       INTEGER,
  attempt_window_size        INTEGER,
  last_status_transition_at  TIMESTAMP,
  drift_notes                TEXT,
  auto_submit_enabled        BOOLEAN DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS portal_health_events (
  event_id        TEXT PRIMARY KEY,
  portal          TEXT,
  tenant_id       TEXT,
  job_id          TEXT,
  event_at        TIMESTAMP,
  event_type      TEXT,
  error_class     TEXT,
  weight          REAL
);
CREATE INDEX IF NOT EXISTS idx_phe_portal_time ON portal_health_events(portal, event_at);

CREATE TABLE IF NOT EXISTS jobs (
  job_id                          TEXT PRIMARY KEY,
  title                           TEXT,
  company                         TEXT,
  location                        TEXT,
  jd_text                         TEXT,
  apply_url                       TEXT,
  portal_type_guess               TEXT,
  portal_type_confirmed           TEXT,
  session_id                      TEXT REFERENCES sessions(session_id),
  discovered_via                  TEXT,
  dedup_key                       TEXT,
  first_seen_at                   TIMESTAMP,
  last_seen_at                    TIMESTAMP,
  score                           INTEGER,
  anzsco_code                     TEXT,
  score_reason                    TEXT,
  status                          TEXT DEFAULT 'new',
  operator_status                 TEXT,
  worker_id                       TEXT,
  worker_profile_hash             TEXT,
  error_class                     TEXT,
  error_log                       TEXT,
  degraded_portal_warning         BOOLEAN DEFAULT FALSE,
  tailored_resume_path            TEXT,
  resume_docx_path                TEXT,
  cover_letter_path               TEXT,
  cover_letter_status             TEXT,
  cover_letter_rating             INTEGER,
  company_context_path            TEXT,
  connections_path                TEXT,
  workday_corrections             TEXT,
  tailor_violations               TEXT,
  pdf_validation_status           TEXT,
  pdf_validation_details          TEXT,
  profile_hash_at_tailor          TEXT,
  profile_hash_at_cover_letter    TEXT,
  profile_hash_at_connections     TEXT,
  needs_retailor                  BOOLEAN DEFAULT FALSE,
  retailor_reason                 TEXT,
  tailor_prompt_version           TEXT,
  cover_letter_prompt_version     TEXT,
  evaluator_prompt_version        TEXT,
  screenshot_path                 TEXT,
  live_url                        TEXT,
  review_timeout_at               TIMESTAMP,
  external_application_id         TEXT,
  submission_confirmation_method  TEXT,
  submission_confirmation_evidence TEXT,
  last_reconciled_at              TIMESTAMP,
  reconciliation_result           TEXT,
  first_outcome_at                TIMESTAMP,
  last_outcome_at                 TIMESTAMP,
  terminal_outcome                TEXT,
  created_at                      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  scored_at                       TIMESTAMP,
  tailored_at                     TIMESTAMP,
  form_filled_at                  TIMESTAMP,
  submitted_at                    TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_jobs_dedup ON jobs(dedup_key);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, operator_status);

CREATE TABLE IF NOT EXISTS outcomes (
  outcome_id        TEXT PRIMARY KEY,
  job_id            TEXT REFERENCES jobs(job_id),
  event_type        TEXT,
  event_at          TIMESTAMP,
  source_channel    TEXT,
  raw_evidence      TEXT,
  parsed_metadata   TEXT,
  notes             TEXT,
  created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS llm_calls (
  call_id            TEXT PRIMARY KEY,
  job_id             TEXT,
  call_site          TEXT,
  model              TEXT,
  prompt_version     TEXT,
  input_tokens       INTEGER,
  output_tokens      INTEGER,
  cost_usd           REAL,
  latency_ms         INTEGER,
  succeeded          BOOLEAN,
  retry_of           TEXT,
  reasoning_trace    TEXT,
  created_at         TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS llm_quality_samples (
  sample_id        TEXT PRIMARY KEY,
  call_id          TEXT REFERENCES llm_calls(call_id),
  sampled_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  human_rating     INTEGER,
  notes            TEXT
);

CREATE TABLE IF NOT EXISTS worker_heartbeat (
  worker_id        TEXT PRIMARY KEY,
  pid              INTEGER,
  current_job_id   TEXT,
  state            TEXT,
  last_beat_at     TIMESTAMP,
  started_at       TIMESTAMP
);

CREATE TABLE IF NOT EXISTS profile_changes (
  change_id         TEXT PRIMARY KEY,
  changed_at        TIMESTAMP,
  old_hash          TEXT,
  new_hash          TEXT,
  diff_summary      TEXT,
  classification    TEXT,
  affected_jobs     INTEGER,
  validation_passed BOOLEAN
);

CREATE TABLE IF NOT EXISTS connection_drafts (
  draft_id        TEXT PRIMARY KEY,
  job_id          TEXT REFERENCES jobs(job_id),
  persona         TEXT NOT NULL,
  rank            INTEGER NOT NULL,
  ranking_reason  TEXT,
  message_text    TEXT NOT NULL,
  word_count      INTEGER NOT NULL,
  verified        BOOLEAN DEFAULT FALSE,
  violation_notes TEXT,
  model_ranking   TEXT,
  model_draft     TEXT,
  created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_cd_job ON connection_drafts(job_id);

PRAGMA journal_mode = WAL;
"""
