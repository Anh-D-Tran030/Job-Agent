"""Gate 4a operator schema extensions.

This DDL is applied separately from the core schema (src/db/schema.py) to avoid
breaking existing test_db.py assertions that expect exactly 11 tables.

Call apply_operator_schema(db) once at operator startup.
"""

from __future__ import annotations

import sqlite3

OPERATOR_DDL = """
CREATE TABLE IF NOT EXISTS greenhouse_custom_qa (
  qa_id          TEXT PRIMARY KEY,
  job_id         TEXT REFERENCES jobs(job_id),
  portal         TEXT DEFAULT 'greenhouse',
  question_hash  TEXT,
  question_text  TEXT,
  classification TEXT DEFAULT 'other',
  answer_text    TEXT,
  source         TEXT,
  created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(portal, question_hash)
);

CREATE TABLE IF NOT EXISTS lever_custom_qa (
  qa_id          TEXT PRIMARY KEY,
  job_id         TEXT REFERENCES jobs(job_id),
  portal         TEXT DEFAULT 'lever',
  question_hash  TEXT,
  question_text  TEXT,
  classification TEXT DEFAULT 'other',
  answer_text    TEXT,
  source         TEXT,
  created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(portal, question_hash)
);

CREATE TABLE IF NOT EXISTS seek_direct_custom_qa (
  qa_id          TEXT PRIMARY KEY,
  job_id         TEXT REFERENCES jobs(job_id),
  portal         TEXT DEFAULT 'seek_direct',
  question_hash  TEXT,
  question_text  TEXT,
  classification TEXT DEFAULT 'other',
  answer_text    TEXT,
  source         TEXT,
  created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(portal, question_hash)
);

CREATE TABLE IF NOT EXISTS workday_tenants (
  tenant_id          TEXT PRIMARY KEY,
  selectors_json     TEXT,
  page_sequence      TEXT,
  success_count      INTEGER DEFAULT 0,
  last_success_at    TIMESTAMP,
  quirks_notes       TEXT,
  current_status     TEXT DEFAULT 'healthy',
  dashboard_url      TEXT,
  preferred_format   TEXT DEFAULT 'docx'
);

CREATE TABLE IF NOT EXISTS workday_custom_qa (
  qa_id            TEXT PRIMARY KEY,
  job_id           TEXT REFERENCES jobs(job_id),
  tenant_id        TEXT REFERENCES workday_tenants(tenant_id),
  question_hash    TEXT,
  question_text    TEXT,
  classification   TEXT DEFAULT 'other',
  answer_text      TEXT,
  source           TEXT,
  created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(tenant_id, question_hash)
);
"""


def apply_operator_schema(db: sqlite3.Connection) -> None:
    """Apply operator-specific schema extensions to an existing jobs.db connection."""
    db.executescript(OPERATOR_DDL)
    # Add captcha_blocked_until to portal_health if not already present.
    # ALTER TABLE IF NOT EXISTS ... ADD COLUMN is not supported in older SQLite;
    # use a try/except instead.
    try:
        db.execute("ALTER TABLE portal_health ADD COLUMN captcha_blocked_until TIMESTAMP")
    except Exception:
        pass  # Column already exists
    try:
        db.execute("ALTER TABLE jobs ADD COLUMN workday_corrections TEXT")
    except Exception:
        pass  # Column already exists
    # Add workday_tenants columns that may be absent from the base schema stub
    try:
        db.execute("ALTER TABLE workday_tenants ADD COLUMN dashboard_url TEXT")
    except Exception:
        pass  # Column already exists
    try:
        db.execute("ALTER TABLE workday_tenants ADD COLUMN preferred_format TEXT DEFAULT 'docx'")
    except Exception:
        pass  # Column already exists
    # Add portal_id to jobs for per-tenant tracking (workday:{tenant_id} format)
    try:
        db.execute("ALTER TABLE jobs ADD COLUMN portal_id TEXT")
    except Exception:
        pass  # Column already exists
    # Add job_id to workday_custom_qa if absent from base schema stub
    try:
        db.execute("ALTER TABLE workday_custom_qa ADD COLUMN job_id TEXT REFERENCES jobs(job_id)")
    except Exception:
        pass  # Column already exists
    db.commit()


__all__ = ["OPERATOR_DDL", "apply_operator_schema"]
