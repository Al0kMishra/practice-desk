"""Durable job queue in the database.

Job states:     queued -> running -> succeeded
                           running -> retry_wait -> running ...   (transient error, attempts < max)
                           running -> failed                      (permanent error or attempts exhausted)
Document states (user-facing): queued | processing | retrying | ready | failed
  with `stage` = extraction | indexing and, on failure, `failed_stage`.

Claiming is atomic (BEGIN IMMEDIATE) and fair: among runnable jobs, the one whose
firm currently has the fewest running jobs wins (ties -> oldest), and a firm can
never hold more than PER_FIRM_CONCURRENCY workers. A worker owns a job only while
its lease is fresh; expired leases (crashed worker, restart) are reclaimed and
count as an attempt, so a poison job cannot loop forever.
"""
from __future__ import annotations

import json
import time

from .. import db
from ..config import get_settings


def event(job_id: str, document_id: str, name: str, detail: str | None = None) -> None:
    db.conn().execute("INSERT INTO job_events(job_id,document_id,at,event,detail) VALUES (?,?,?,?,?)",
                      (job_id, document_id, db.now(), name, detail))


def enqueue(c, document_id: str, firm_id: str, workspace_id: str, fault_plan: dict | None = None) -> str:
    """Insert a job inside the caller's transaction (same tx as the document row)."""
    s = get_settings()
    jid = db.new_id("job")
    t = db.now()
    c.execute(
        "INSERT INTO jobs(id,document_id,firm_id,workspace_id,status,stage,attempts,max_attempts,run_after,"
        "fault_plan,created_at,updated_at) VALUES (?,?,?,?, 'queued','extraction',0,?,?,?,?,?)",
        (jid, document_id, firm_id, workspace_id, s.job_max_attempts, t, json.dumps(fault_plan) if fault_plan else None, t, t),
    )
    c.execute("INSERT INTO job_events(job_id,document_id,at,event,detail) VALUES (?,?,?,?,?)",
              (jid, document_id, t, "queued", None))
    return jid


def reap_expired_leases() -> int:
    """Jobs whose worker died mid-run go back to retry_wait (or failed when out of attempts)."""
    t = db.now()
    n = 0
    with db.tx() as c:
        rows = c.execute("SELECT id, document_id, attempts, max_attempts, stage FROM jobs "
                         "WHERE status='running' AND lease_expires_at < ?", (t,)).fetchall()
        for r in rows:
            n += 1
            if r["attempts"] >= r["max_attempts"]:
                c.execute("UPDATE jobs SET status='failed', last_error=?, lease_owner=NULL, updated_at=? WHERE id=?",
                          ("lease expired; attempts exhausted", t, r["id"]))
                c.execute("UPDATE documents SET status='failed', failed_stage=?, error_code='worker_lost', "
                          "error_message='Processing was interrupted repeatedly; retry limit reached.', updated_at=? WHERE id=?",
                          (r["stage"], t, r["document_id"]))
                event(r["id"], r["document_id"], "failed", "lease expired; attempts exhausted")
            else:
                c.execute("UPDATE jobs SET status='retry_wait', run_after=?, last_error=?, lease_owner=NULL, updated_at=? WHERE id=?",
                          (t, "lease expired (worker restart or crash)", t, r["id"]))
                c.execute("UPDATE documents SET status='retrying', updated_at=? WHERE id=?", (t, r["document_id"]))
                event(r["id"], r["document_id"], "lease_expired", "requeued after worker loss")
    return n


def claim(worker_id: str) -> dict | None:
    s = get_settings()
    t = db.now()
    with db.tx() as c:
        row = c.execute(
            """
            WITH running AS (SELECT firm_id, COUNT(*) AS n FROM jobs WHERE status='running' GROUP BY firm_id)
            SELECT j.* FROM jobs j LEFT JOIN running r ON r.firm_id = j.firm_id
            WHERE j.status IN ('queued','retry_wait') AND j.run_after <= ?
              AND COALESCE(r.n, 0) < ?
            ORDER BY COALESCE(r.n, 0) ASC, j.run_after ASC, j.created_at ASC
            LIMIT 1
            """,
            (t, s.per_firm_concurrency),
        ).fetchone()
        if row is None:
            return None
        c.execute(
            "UPDATE jobs SET status='running', attempts=attempts+1, lease_owner=?, lease_expires_at=?, updated_at=? "
            "WHERE id=? AND status IN ('queued','retry_wait')",
            (worker_id, t + s.job_lease_s, t, row["id"]),
        )
        c.execute("UPDATE documents SET status='processing', stage=?, updated_at=? WHERE id=?",
                  (row["stage"], t, row["document_id"]))
        event(row["id"], row["document_id"], "started", f"attempt {row['attempts'] + 1}/{row['max_attempts']} stage={row['stage']} worker={worker_id}")
        job = dict(row)
        job["attempts"] += 1
        return job


def heartbeat(job_id: str, worker_id: str) -> None:
    s = get_settings()
    db.conn().execute("UPDATE jobs SET lease_expires_at=? WHERE id=? AND lease_owner=? AND status='running'",
                      (db.now() + s.job_lease_s, job_id, worker_id))


def set_stage(job: dict, stage: str) -> None:
    t = db.now()
    with db.tx() as c:
        c.execute("UPDATE jobs SET stage=?, updated_at=? WHERE id=?", (stage, t, job["id"]))
        c.execute("UPDATE documents SET stage=?, updated_at=? WHERE id=?", (stage, t, job["document_id"]))
        event(job["id"], job["document_id"], f"stage:{stage}", None)
    job["stage"] = stage


def fail_or_retry(job: dict, code: str, message: str, transient: bool) -> str:
    s = get_settings()
    t = db.now()
    with db.tx() as c:
        cur = c.execute("SELECT attempts, max_attempts, stage FROM jobs WHERE id=?", (job["id"],)).fetchone()
        stage = cur["stage"]
        if transient and cur["attempts"] < cur["max_attempts"]:
            delay = s.retry_base_delay_s * (2 ** (cur["attempts"] - 1))
            c.execute("UPDATE jobs SET status='retry_wait', run_after=?, last_error=?, lease_owner=NULL, updated_at=? WHERE id=?",
                      (t + delay, f"{code}: {message}", t, job["id"]))
            c.execute("UPDATE documents SET status='retrying', error_code=?, error_message=?, updated_at=? WHERE id=?",
                      (code, f"{stage} step failed (attempt {cur['attempts']}/{cur['max_attempts']}): {message}. Retrying in {delay:.0f}s.", t, job["document_id"]))
            event(job["id"], job["document_id"], "retry_scheduled", f"stage={stage} {code}: {message}; retry in {delay:.0f}s")
            return "retry_wait"
        c.execute("UPDATE jobs SET status='failed', last_error=?, lease_owner=NULL, updated_at=? WHERE id=?",
                  (f"{code}: {message}", t, job["id"]))
        c.execute("UPDATE documents SET status='failed', failed_stage=?, error_code=?, error_message=?, updated_at=? WHERE id=?",
                  (stage, code, message, t, job["document_id"]))
        event(job["id"], job["document_id"], "failed", f"stage={stage} {code}: {message}" + ("" if transient else " (permanent, not retried)"))
        return "failed"


def manual_retry(document_id: str) -> str | None:
    """Re-run a failed document. Resumes at indexing if the extraction checkpoint exists."""
    t = db.now()
    with db.tx() as c:
        job = c.execute("SELECT * FROM jobs WHERE document_id=? ORDER BY created_at DESC LIMIT 1", (document_id,)).fetchone()
        doc = c.execute("SELECT status FROM documents WHERE id=?", (document_id,)).fetchone()
        if job is None or doc is None or doc["status"] != "failed":
            return None
        has_ckpt = c.execute("SELECT 1 FROM extractions WHERE document_id=?", (document_id,)).fetchone() is not None
        stage = "indexing" if has_ckpt else "extraction"
        c.execute("UPDATE jobs SET status='queued', stage=?, attempts=0, run_after=?, last_error=NULL, lease_owner=NULL, "
                  "fault_plan=NULL, updated_at=? WHERE id=?", (stage, t, t, job["id"]))
        c.execute("UPDATE documents SET status='queued', stage=?, failed_stage=NULL, error_code=NULL, error_message=NULL, "
                  "updated_at=? WHERE id=?", (stage, t, document_id))
        event(job["id"], document_id, "manual_retry", f"resume at {stage}")
        return job["id"]


def queue_stats() -> dict:
    rows = db.q("SELECT status, COUNT(*) AS n, MIN(created_at) AS oldest FROM jobs GROUP BY status")
    out = {r["status"]: {"count": r["n"], "oldest_age_s": round(db.now() - r["oldest"], 1)} for r in rows}
    per_firm = db.q("SELECT firm_id, COUNT(*) AS n FROM jobs WHERE status IN ('queued','retry_wait','running') GROUP BY firm_id")
    out["backlog_by_firm"] = {r["firm_id"]: r["n"] for r in per_firm}
    out["at"] = time.time()
    return out
