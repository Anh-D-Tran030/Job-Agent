import os
import sqlite3

from .schema import SCHEMA_DDL

DEFAULT_DB_PATH = os.path.join(
    os.environ.get("DATA_DIR", os.path.expanduser("~/Documents/job-agent-data")),
    "jobs.db",
)


def init_db(db_path: str = DEFAULT_DB_PATH) -> None:
    """Create jobs.db with full schema if it does not exist. Idempotent."""
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA_DDL)
    conn.close()


def get_db(db_path: str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Return an open sqlite3 connection with row_factory set to Row."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn
