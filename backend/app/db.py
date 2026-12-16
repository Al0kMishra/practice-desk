"""SQLite persistence (WAL mode) and schema.

SQLite is the prototype's single durable store: metadata, job queue, extracted
output, the FTS5 search index and the query cache. WAL lets the API read while the
worker writes, which is what keeps already-indexed documents searchable during a
new upload. The HLD explains the production split (Postgres + object storage +
a search tier); every query here is scoped by firm_id/workspace_id so the
mapping is direct.
"""
from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from .config import get_settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  csrf_token TEXT NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS firms (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  created_by TEXT NOT NULL,
  created_at REAL NOT NULL
);
-- role: owner | admin | accountant | client
CREATE TABLE IF NOT EXISTS memberships (
  firm_id TEXT NOT NULL REFERENCES firms(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  role TEXT NOT NULL CHECK (role IN ('owner','admin','accountant','client')),
  created_at REAL NOT NULL,
  PRIMARY KEY (firm_id, user_id)
);
CREATE TABLE IF NOT EXISTS workspaces (
  id TEXT PRIMARY KEY,
  firm_id TEXT NOT NULL REFERENCES firms(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  index_generation INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  UNIQUE (firm_id, name)
);
CREATE TABLE IF NOT EXISTS workspace_assignments (
  workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  firm_id TEXT NOT NULL,
  assigned_by TEXT NOT NULL,
  created_at REAL NOT NULL,
  PRIMARY KEY (workspace_id, user_id)
);
CREATE TABLE IF NOT EXISTS invites (
  id TEXT PRIMARY KEY,
  firm_id TEXT NOT NULL REFERENCES firms(id) ON DELETE CASCADE,
  email TEXT NOT NULL,
  role TEXT NOT NULL,
  workspace_id TEXT,
  token_hash TEXT NOT NULL UNIQUE,
  created_by TEXT NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  accepted_at REAL,
  accepted_by TEXT
);
-- status: queued | processing | ready | failed ; stage: extraction | indexing
CREATE TABLE IF NOT EXISTS documents (
  id TEXT PRIMARY KEY,
  firm_id TEXT NOT NULL REFERENCES firms(id) ON DELETE CASCADE,
  workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  filename TEXT NOT NULL,
  kind TEXT NOT NULL,              -- pdf | image
  content_type TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  page_count INTEGER,
  status TEXT NOT NULL,
  stage TEXT,
  failed_stage TEXT,
  error_code TEXT,
  error_message TEXT,
  doc_type TEXT,
  title TEXT,
  uploaded_by TEXT NOT NULL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  ready_at REAL,
  UNIQUE (workspace_id, sha256)
);
CREATE INDEX IF NOT EXISTS ix_documents_ws ON documents(workspace_id, status);
-- status: queued | running | retry_wait | succeeded | failed
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  firm_id TEXT NOT NULL,
  workspace_id TEXT NOT NULL,
  status TEXT NOT NULL,
  stage TEXT NOT NULL DEFAULT 'extraction',
  attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL,
  run_after REAL NOT NULL,
  lease_owner TEXT,
  lease_expires_at REAL,
  last_error TEXT,
  fault_plan TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_jobs_claim ON jobs(status, run_after);
CREATE TABLE IF NOT EXISTS job_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT NOT NULL,
  document_id TEXT NOT NULL,
  at REAL NOT NULL,
  event TEXT NOT NULL,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS ix_job_events_doc ON job_events(document_id, id);
-- Stage checkpoint: extraction output, keyed by document. Rewritten atomically on retry.
CREATE TABLE IF NOT EXISTS extractions (
  document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
  firm_id TEXT NOT NULL,
  workspace_id TEXT NOT NULL,
  pipeline_version TEXT NOT NULL,
  result_json TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pages (
  document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  page_no INTEGER NOT NULL,
  width REAL NOT NULL,
  height REAL NOT NULL,
  image_path TEXT NOT NULL,
  PRIMARY KEY (document_id, page_no)
);
-- Searchable evidence units (clause / paragraph / table row / key-value block / fact).
CREATE TABLE IF NOT EXISTS chunks (
  rowid INTEGER PRIMARY KEY AUTOINCREMENT,
  id TEXT NOT NULL UNIQUE,
  document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  firm_id TEXT NOT NULL,
  workspace_id TEXT NOT NULL,
  page_no INTEGER NOT NULL,
  kind TEXT NOT NULL,
  section TEXT,
  text TEXT NOT NULL,
  context TEXT,
  bbox TEXT,
  meta TEXT,
  ordinal INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_chunks_doc ON chunks(document_id);
CREATE INDEX IF NOT EXISTS ix_chunks_ws ON chunks(workspace_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
  text, section, content='chunks', content_rowid='rowid', tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
  INSERT INTO chunks_fts(rowid, text, section) VALUES (new.rowid, new.text, coalesce(new.section,''));
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
  INSERT INTO chunks_fts(chunks_fts, rowid, text, section) VALUES ('delete', old.rowid, old.text, coalesce(old.section,''));
END;
CREATE TABLE IF NOT EXISTS chat_messages (
  id TEXT PRIMARY KEY,
  firm_id TEXT NOT NULL,
  workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  payload TEXT,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_chat_ws_user ON chat_messages(workspace_id, user_id, created_at);
CREATE TABLE IF NOT EXISTS query_cache (
  cache_key TEXT PRIMARY KEY,
  firm_id TEXT NOT NULL,
  workspace_id TEXT NOT NULL,
  generation INTEGER NOT NULL,
  payload TEXT NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  hits INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_cache_ws ON query_cache(workspace_id, created_at);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at REAL NOT NULL,
  user_id TEXT,
  firm_id TEXT,
  action TEXT NOT NULL,
  target TEXT,
  outcome TEXT NOT NULL
);
"""

_local = threading.local()
_init_lock = threading.Lock()
_initialised_paths: set[str] = set()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def now() -> float:
    return time.time()


def _connect() -> sqlite3.Connection:
    s = get_settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(s.db_path, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db() -> None:
    s = get_settings()
    with _init_lock:
        key = str(s.db_path)
        conn = _connect()
        conn.executescript(SCHEMA)
        conn.close()
        _initialised_paths.add(key)


def conn() -> sqlite3.Connection:
    """Per-thread connection (sqlite3 connections are not shared across threads)."""
    s = get_settings()
    key = str(s.db_path)
    c = getattr(_local, "conns", {}).get(key)
    if c is None:
        if key not in _initialised_paths:
            init_db()
        c = _connect()
        if not hasattr(_local, "conns"):
            _local.conns = {}
        _local.conns[key] = c
    return c


def close_thread_connections() -> None:
    for c in getattr(_local, "conns", {}).values():
        try:
            c.close()
        except Exception:
            pass
    _local.conns = {}


@contextmanager
def tx(immediate: bool = True) -> Iterator[sqlite3.Connection]:
    """A write transaction. BEGIN IMMEDIATE takes the write lock up front so that
    claim-and-update sequences (job leasing, dedupe insert) are atomic."""
    c = conn()
    c.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield c
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise


def q(sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
    return conn().execute(sql, params).fetchall()


def q1(sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
    return conn().execute(sql, params).fetchone()


def row_dict(r: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(r) if r is not None else None


def audit(user_id: str | None, firm_id: str | None, action: str, target: str | None, outcome: str) -> None:
    conn().execute(
        "INSERT INTO audit_log(at,user_id,firm_id,action,target,outcome) VALUES (?,?,?,?,?,?)",
        (now(), user_id, firm_id, action, target, outcome),
    )
