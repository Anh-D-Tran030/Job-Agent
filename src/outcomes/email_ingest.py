"""IMAP email ingest: fetch unseen → LLM classify → match job_id → persist outcome."""
from __future__ import annotations

import email
import imaplib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from email.message import Message
from typing import Optional

from src.llm.client import LLMClient, LLMResponse

_EVENT_TYPES = [
    "ats_confirmation",
    "recruiter_screen_invite",
    "auto_rejection",
    "human_rejection",
    "interview_scheduled",
    "interview_completed",
    "offer",
    "declined_by_me",
    "ghosted_30d",
    "application_not_found",
    "callback_other",
]

_CLASSIFY_PROMPT = (
    "You are parsing a forwarded job-application email. "
    "Extract a JSON object with exactly three keys: "
    '"event_type" (one of {event_types}), '
    '"company" (string or null), '
    '"role" (string or null). '
    "Return ONLY the JSON object with no explanation.\n\n"
    "Subject: {subject}\n\nBody:\n{body}"
)


def _extract_body(msg: Message) -> str:
    """Return plain-text body, capped at 4 000 chars."""
    parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain":
                raw = part.get_payload(decode=True)
                if raw:
                    parts.append(raw.decode("utf-8", errors="replace"))
    else:
        raw = msg.get_payload(decode=True)
        if raw:
            parts.append(raw.decode("utf-8", errors="replace"))
    return "\n".join(parts)[:4000]


def classify_email(subject: str, body: str, llm: LLMClient) -> dict:
    """LLM-classify an email into event_type + company + role."""
    prompt = _CLASSIFY_PROMPT.format(
        event_types=", ".join(_EVENT_TYPES),
        subject=subject,
        body=body[:2000],
    )
    resp: LLMResponse = llm.call(
        "outcome_email_classify",
        [{"role": "user", "content": prompt}],
    )
    try:
        data = json.loads(resp.content.strip())
        if data.get("event_type") not in _EVENT_TYPES:
            data["event_type"] = None
        return data
    except (json.JSONDecodeError, AttributeError):
        return {"event_type": None, "company": None, "role": None}


def match_job_id(
    db_path: str,
    company: Optional[str],
    role: Optional[str],
) -> Optional[str]:
    """Find the most-recent submitted job matching company (and optionally role)."""
    if not company:
        return None
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT job_id, title FROM jobs "
            "WHERE submitted_at IS NOT NULL AND lower(company) LIKE ? "
            "ORDER BY submitted_at DESC LIMIT 10",
            (f"%{company.lower()}%",),
        ).fetchall()
        if not rows:
            return None
        if role and len(rows) > 1:
            for r in rows:
                if role.lower() in (r["title"] or "").lower():
                    return r["job_id"]
        return rows[0]["job_id"]
    finally:
        conn.close()


def write_outcome(
    db_path: str,
    job_id: str,
    event_type: str,
    raw_evidence: str,
    source_channel: str = "email",
) -> str:
    """Insert outcome row; return outcome_id."""
    outcome_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO outcomes "
            "(outcome_id, job_id, event_type, event_at, source_channel, raw_evidence, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (outcome_id, job_id, event_type, now, source_channel, raw_evidence, now),
        )
        conn.commit()
    finally:
        conn.close()
    return outcome_id


class IMAPIngestor:
    """Connects to an IMAP mailbox, classifies unseen emails, persists outcomes."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        db_path: str,
        llm: LLMClient,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.db_path = db_path
        self.llm = llm

    def run(self, mailbox: str = "INBOX") -> list[str]:
        """Fetch UNSEEN emails, classify, match, persist. Returns outcome_ids created."""
        mail = imaplib.IMAP4_SSL(self.host, self.port)
        mail.login(self.username, self.password)
        mail.select(mailbox)

        _, data = mail.search(None, "UNSEEN")
        outcome_ids: list[str] = []

        for num in data[0].split():
            _, msg_data = mail.fetch(num, "(RFC822)")
            raw = msg_data[0][1]
            msg = email.message_from_bytes(raw)

            subject = msg.get("Subject", "")
            body = _extract_body(msg)

            classification = classify_email(subject, body, self.llm)
            event_type = classification.get("event_type")
            if not event_type:
                continue

            job_id = match_job_id(
                self.db_path,
                classification.get("company"),
                classification.get("role"),
            )
            if not job_id:
                continue

            oid = write_outcome(
                self.db_path,
                job_id,
                event_type,
                f"Subject: {subject}\n\n{body[:500]}",
            )
            outcome_ids.append(oid)
            mail.store(num, "+FLAGS", "\\Seen")

        mail.close()
        mail.logout()
        return outcome_ids
