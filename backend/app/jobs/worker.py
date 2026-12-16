"""Background worker: claims jobs and runs the two stages.

  extraction : read blob -> extract_document -> checkpoint (extractions row + page renders)
  indexing   : build chunks -> stage chunks (batches, not visible) -> publish atomically
               (document.status='ready' + workspace.index_generation += 1 in ONE tx)

Idempotency: every stage starts by deleting what a previous attempt of the same
document may have written (extraction row, page rows, staged chunks), so a retry
after a partial write can never duplicate output. Search only reads chunks of
documents whose status is 'ready', so staged chunks are invisible until publish.

Run standalone:   python -m app.jobs.worker
Or embedded in the API process with EMBEDDED_WORKER=1 (dev / single-container demo).
"""
from __future__ import annotations

import json
import logging
import os
import signal
import socket
import threading
import time
import traceback

from .. import db
from ..config import get_settings
from ..extraction.pipeline import PIPELINE_VERSION, extract_document
from ..extraction.sources import ExtractionError
from ..retrieval.chunker import build_chunks
from .. import storage
from . import queue

log = logging.getLogger("worker")
CHUNK_BATCH = 40


class TransientFault(Exception):
    """Injected transient failure used by the recovery demo (DEMO_FAULTS=1)."""


def _maybe_fault(job: dict, stage: str, point: str) -> None:
    plan = json.loads(job.get("fault_plan") or "null")
    if not plan or plan.get("stage") != stage or plan.get("point", "start") != point:
        return
    if plan.get("failed", 0) < plan.get("times", 1):
        plan["failed"] = plan.get("failed", 0) + 1
        db.conn().execute("UPDATE jobs SET fault_plan=? WHERE id=?", (json.dumps(plan), job["id"]))
        job["fault_plan"] = json.dumps(plan)
        raise TransientFault(f"simulated transient {stage} failure ({plan['failed']}/{plan.get('times', 1)})")


def run_extraction(job: dict) -> None:
    doc = db.row_dict(db.q1("SELECT * FROM documents WHERE id=?", (job["document_id"],)))
    _maybe_fault(job, "extraction", "start")
    data = storage.read_blob(doc["firm_id"], doc["workspace_id"], doc["sha256"])
    result, images = extract_document(data, doc["kind"], doc["id"], doc["filename"])
    renders = storage.save_renders(doc["id"], images)
    t = db.now()
    with db.tx() as c:
        # replace any checkpoint from an earlier attempt
        c.execute("DELETE FROM extractions WHERE document_id=?", (doc["id"],))
        c.execute("DELETE FROM pages WHERE document_id=?", (doc["id"],))
        c.execute("INSERT INTO extractions(document_id,firm_id,workspace_id,pipeline_version,result_json,created_at) "
                  "VALUES (?,?,?,?,?,?)", (doc["id"], doc["firm_id"], doc["workspace_id"], PIPELINE_VERSION,
                                          json.dumps(result), t))
        for page_no, path, w, h in renders:
            c.execute("INSERT INTO pages(document_id,page_no,width,height,image_path) VALUES (?,?,?,?,?)",
                      (doc["id"], page_no, w, h, str(path)))
        c.execute("UPDATE documents SET page_count=?, doc_type=?, title=?, updated_at=? WHERE id=?",
                  (result["page_count"], result["doc_type"], result.get("title"), t, doc["id"]))
        queue.event(job["id"], doc["id"], "extracted",
                    f"{result['page_count']} page(s), type={result['doc_type']}, sources="
                    + ",".join(p["source"] for p in result["pages"]) + f", {len(result['flags'])} flag(s), "
                    f"{result['processing']['seconds']}s")


def run_indexing(job: dict) -> None:
    doc = db.row_dict(db.q1("SELECT * FROM documents WHERE id=?", (job["document_id"],)))
    ex = db.q1("SELECT result_json FROM extractions WHERE document_id=?", (doc["id"],))
    if ex is None:
        raise ExtractionError("checkpoint_missing", "Extraction output missing; re-running extraction.", transient=True)
    result = json.loads(ex["result_json"])
    chunks = build_chunks(result)
    c = db.conn()
    # Stage: clear anything a previous attempt staged, then write in batches.
    c.execute("DELETE FROM chunks WHERE document_id=?", (doc["id"],))
    for start in range(0, len(chunks), CHUNK_BATCH):
        batch = chunks[start:start + CHUNK_BATCH]
        with db.tx() as tc:
            for ch in batch:
                tc.execute(
                    "INSERT INTO chunks(id,document_id,firm_id,workspace_id,page_no,kind,section,text,context,bbox,meta,ordinal) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (db.new_id("chk"), doc["id"], doc["firm_id"], doc["workspace_id"], ch["page"], ch["kind"],
                     ch.get("section"), ch["text"], ch.get("context"), json.dumps(ch.get("bbox")),
                     json.dumps(ch.get("meta")), ch["ordinal"]))
        if start == 0:
            _maybe_fault(job, "indexing", "after_partial_write")
    _maybe_fault(job, "indexing", "start")
    # Publish atomically.
    t = db.now()
    with db.tx() as tc:
        n = tc.execute("SELECT COUNT(*) FROM chunks WHERE document_id=?", (doc["id"],)).fetchone()[0]
        tc.execute("UPDATE documents SET status='ready', stage=NULL, failed_stage=NULL, error_code=NULL, error_message=NULL, "
                   "ready_at=?, updated_at=? WHERE id=?", (t, t, doc["id"]))
        tc.execute("UPDATE workspaces SET index_generation = index_generation + 1 WHERE id=?", (doc["workspace_id"],))
        tc.execute("UPDATE jobs SET status='succeeded', lease_owner=NULL, updated_at=? WHERE id=?", (t, job["id"]))
        queue.event(job["id"], doc["id"], "ready", f"{n} evidence unit(s) published; workspace index generation bumped")


def process(job: dict, worker_id: str) -> str:
    stop = threading.Event()

    def beat():
        while not stop.wait(15):
            try:
                queue.heartbeat(job["id"], worker_id)
            except Exception:
                pass
            finally:
                db.close_thread_connections()

    hb = threading.Thread(target=beat, daemon=True)
    hb.start()
    try:
        if job["stage"] == "extraction":
            run_extraction(job)
            queue.set_stage(job, "indexing")
        run_indexing(job)
        return "succeeded"
    except ExtractionError as e:
        log.warning("job %s %s failed: %s", job["id"], job["stage"], e.message)
        return queue.fail_or_retry(job, e.code, e.message, e.transient)
    except TransientFault as e:
        return queue.fail_or_retry(job, "transient_fault", str(e), True)
    except Exception as e:  # unknown errors are treated as transient but bounded by max attempts
        log.error("job %s crashed: %s", job["id"], traceback.format_exc())
        return queue.fail_or_retry(job, "internal_error", f"{e.__class__.__name__}: {str(e)[:200]}", True)
    finally:
        stop.set()


class WorkerPool:
    def __init__(self, concurrency: int | None = None):
        s = get_settings()
        self.n = concurrency or s.worker_concurrency
        self.stop = threading.Event()
        self.threads: list[threading.Thread] = []
        self.base = f"{socket.gethostname()}:{os.getpid()}"

    def _loop(self, idx: int) -> None:
        wid = f"{self.base}:{idx}"
        last_reap = 0.0
        while not self.stop.is_set():
            try:
                if time.time() - last_reap > 10:
                    queue.reap_expired_leases()
                    last_reap = time.time()
                job = queue.claim(wid)
                if job is None:
                    self.stop.wait(0.5)
                    continue
                process(job, wid)
            except Exception:
                log.error("worker loop error: %s", traceback.format_exc())
                self.stop.wait(1.0)

    def start(self) -> "WorkerPool":
        for i in range(self.n):
            t = threading.Thread(target=self._loop, args=(i,), daemon=True, name=f"worker-{i}")
            t.start()
            self.threads.append(t)
        return self

    def shutdown(self, timeout: float = 5) -> None:
        self.stop.set()
        for t in self.threads:
            t.join(timeout)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    db.init_db()
    pool = WorkerPool().start()
    log.info("worker pool started with %s thread(s)", pool.n)
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    signal.signal(signal.SIGINT, lambda *_: done.set())
    done.wait()
    pool.shutdown()


if __name__ == "__main__":
    main()
