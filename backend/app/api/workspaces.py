"""Client-workspace routes: documents, uploads, extraction, evidence images, Q&A,
chat history, search and export. Every route resolves the workspace (or the
document's workspace) through authz before touching data, and every query is
filtered by firm_id AND workspace_id."""
from __future__ import annotations

import collections
import hashlib
import io
import json
import re
import statistics
import time
import unicodedata

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from PIL import Image
from pydantic import BaseModel, Field

from .. import db, storage
from ..authz import CurrentUser, MANAGER_ROLES, WorkspaceCtx, current_user, require_document, workspace_dep
from ..config import get_settings
from ..jobs import queue
from ..retrieval import cache, llm
from ..retrieval.answer import ANSWERER_VERSION, answer_question
from ..retrieval.search import search

router = APIRouter(prefix="/api", tags=["workspaces"])
_latencies: collections.deque = collections.deque(maxlen=500)

FAULTS = {
    "none": None,
    "extraction_transient": {"stage": "extraction", "point": "start", "times": 1},
    "indexing_transient": {"stage": "indexing", "point": "start", "times": 1},
    "indexing_partial_transient": {"stage": "indexing", "point": "after_partial_write", "times": 1},
    "indexing_always": {"stage": "indexing", "point": "start", "times": 99},
}


def query_latency_stats() -> dict:
    vals = sorted(x[1] for x in _latencies)
    if not vals:
        return {"count": 0}
    def pct(p):
        return round(vals[min(len(vals) - 1, int(p * len(vals)))] * 1000, 1)
    return {"count": len(vals), "p50_ms": pct(0.5), "p95_ms": pct(0.95), "max_ms": round(vals[-1] * 1000, 1),
            "cache_hit_ratio": round(sum(1 for x in _latencies if x[2] == "hit") / len(_latencies), 3)}


def sniff(data: bytes) -> tuple[str, str] | None:
    if data[:5] == b"%PDF-":
        return "pdf", "application/pdf"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image", "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image", "image/jpeg"
    return None


def clean_filename(name: str | None) -> str:
    name = (name or "upload").replace("\\", "/").split("/")[-1]
    name = unicodedata.normalize("NFKC", name)
    name = re.sub(r"[\x00-\x1f\x7f<>\"`]", "", name).strip() or "upload"
    return name[:200]


def doc_public(d: dict) -> dict:
    keys = ("id", "filename", "kind", "content_type", "sha256", "size_bytes", "page_count", "status", "stage", "failed_stage",
            "error_code", "error_message", "doc_type", "title", "created_at", "updated_at", "ready_at", "workspace_id")
    out = {k: d.get(k) for k in keys}
    j = db.q1("SELECT attempts, max_attempts, status, run_after FROM jobs WHERE document_id=? ORDER BY created_at DESC LIMIT 1", (d["id"],))
    if j:
        out["job"] = {"attempts": j["attempts"], "max_attempts": j["max_attempts"], "status": j["status"],
                      "next_retry_in_s": max(0, round(j["run_after"] - db.now(), 1)) if j["status"] == "retry_wait" else None}
    return out


def ingest(firm_id: str, workspace_id: str, user_id: str, filename: str | None, data: bytes, simulate: str = "none") -> dict:
    """Validate, dedupe and enqueue one file. Returns an upload result record."""
    s = get_settings()
    name = clean_filename(filename)
    if len(data) == 0:
        return {"filename": name, "status": "rejected", "reason": "File is empty."}
    if len(data) > s.max_file_bytes:
        return {"filename": name, "status": "rejected", "reason": f"File exceeds {s.max_file_bytes // (1024 * 1024)} MB."}
    kind_ct = sniff(data)
    if kind_ct is None:
        return {"filename": name, "status": "rejected", "reason": "Unsupported file type. Upload PDF, PNG or JPEG."}
    kind, ct = kind_ct
    if kind == "image":
        try:
            Image.MAX_IMAGE_PIXELS = s.max_image_pixels
            with Image.open(io.BytesIO(data)) as im:
                if im.width * im.height > s.max_image_pixels:
                    raise ValueError("too many pixels")
                im.verify()
        except Exception:
            return {"filename": name, "status": "rejected", "reason": "Image is unreadable or larger than the pixel limit."}
    sha = hashlib.sha256(data).hexdigest()
    t = db.now()
    with db.tx() as c:
        dup = c.execute("SELECT id, filename, status FROM documents WHERE workspace_id=? AND firm_id=? AND sha256=?",
                        (workspace_id, firm_id, sha)).fetchone()
        if dup:
            return {"filename": name, "status": "duplicate", "document_id": dup["id"],
                    "reason": f"Identical bytes already uploaded as “{dup['filename']}” ({dup['status']}). No new record created."}
        used = c.execute("SELECT COUNT(*) FROM documents WHERE workspace_id=? AND kind=?", (workspace_id, kind)).fetchone()[0]
        cap = s.max_pdfs_per_workspace if kind == "pdf" else s.max_images_per_workspace
        if used >= cap:
            return {"filename": name, "status": "rejected", "reason": f"Workspace limit reached ({cap} {kind.upper()} files)."}
        storage.put_blob(firm_id, workspace_id, sha, data)
        did = db.new_id("doc")
        c.execute("INSERT INTO documents(id,firm_id,workspace_id,filename,kind,content_type,sha256,size_bytes,status,stage,uploaded_by,created_at,updated_at) "
                  "VALUES (?,?,?,?,?,?,?,?, 'queued','extraction',?,?,?)",
                  (did, firm_id, workspace_id, name, kind, ct, sha, len(data), user_id, t, t))
        jid = queue.enqueue(c, did, firm_id, workspace_id, FAULTS.get(simulate))
    return {"filename": name, "status": "accepted", "document_id": did, "job_id": jid, "sha256": sha}


# ------------------------------------------------------------------ workspace + documents

@router.get("/workspaces/{workspace_id}")
def workspace_info(ctx: WorkspaceCtx = Depends(workspace_dep)):
    s = get_settings()
    counts = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) AS n FROM documents WHERE workspace_id=? AND firm_id=? GROUP BY status", (ctx.workspace_id, ctx.firm_id))}
    pdfs = db.q1("SELECT COUNT(*) FROM documents WHERE workspace_id=? AND firm_id=? AND kind='pdf'", (ctx.workspace_id, ctx.firm_id))[0]
    imgs = db.q1("SELECT COUNT(*) FROM documents WHERE workspace_id=? AND firm_id=? AND kind='image'", (ctx.workspace_id, ctx.firm_id))[0]
    return {"id": ctx.workspace_id, "name": ctx.workspace_name, "firm_id": ctx.firm_id, "firm_name": ctx.firm_name,
            "role": ctx.role, "index_generation": cache.current_generation(ctx.workspace_id), "documents": counts,
            "limits": {"max_pdfs": s.max_pdfs_per_workspace, "pdfs_used": pdfs, "max_images": s.max_images_per_workspace,
                       "images_used": imgs, "max_file_mb": s.max_file_bytes // (1024 * 1024), "max_files_per_batch": s.max_files_per_batch,
                       "max_pdf_pages": s.max_pdf_pages, "accepted_types": ["application/pdf", "image/png", "image/jpeg"]},
            "demo_faults": s.demo_faults and ctx.role != "client", "llm_enabled": llm.enabled(),
            "cache": cache.stats(ctx.workspace_id)}


@router.get("/workspaces/{workspace_id}/documents")
def list_documents(ctx: WorkspaceCtx = Depends(workspace_dep)):
    rows = db.q("SELECT * FROM documents WHERE workspace_id=? AND firm_id=? ORDER BY created_at DESC", (ctx.workspace_id, ctx.firm_id))
    return [doc_public(dict(r)) for r in rows]


@router.post("/workspaces/{workspace_id}/documents", status_code=202)
async def upload(files: list[UploadFile] = File(...), simulate: str = Form("none"), ctx: WorkspaceCtx = Depends(workspace_dep)):
    s = get_settings()
    if len(files) > s.max_files_per_batch:
        raise HTTPException(400, f"At most {s.max_files_per_batch} files per batch.")
    if simulate not in FAULTS or (simulate != "none" and (not s.demo_faults or ctx.role == "client")):
        raise HTTPException(400, "Fault simulation is not available.")
    results = []
    for f in files:
        data = await f.read(s.max_file_bytes + 1)
        results.append(ingest(ctx.firm_id, ctx.workspace_id, ctx.user.id, f.filename, data, simulate))
    db.audit(ctx.user.id, ctx.firm_id, "documents.upload", ctx.workspace_id, f"{sum(r['status'] == 'accepted' for r in results)} accepted")
    return {"results": results}


@router.get("/documents/{document_id}")
def get_document(document_id: str, user: CurrentUser = Depends(current_user)):
    ctx, d = require_document(user, document_id)
    pages = [dict(r) for r in db.q("SELECT page_no, width, height FROM pages WHERE document_id=? ORDER BY page_no", (document_id,))]
    return {**doc_public(d), "firm_name": ctx.firm_name, "workspace_name": ctx.workspace_name, "pages": pages}


@router.get("/documents/{document_id}/events")
def document_events(document_id: str, user: CurrentUser = Depends(current_user)):
    require_document(user, document_id)
    return [dict(r) for r in db.q("SELECT at, event, detail FROM job_events WHERE document_id=? ORDER BY id", (document_id,))]


@router.get("/documents/{document_id}/extraction")
def get_extraction(document_id: str, download: bool = False, user: CurrentUser = Depends(current_user)):
    ctx, d = require_document(user, document_id)
    r = db.q1("SELECT result_json, pipeline_version, created_at FROM extractions WHERE document_id=? AND workspace_id=? AND firm_id=?",
              (document_id, ctx.workspace_id, ctx.firm_id))
    if r is None:
        raise HTTPException(404, "Extraction is not available yet." if d["status"] != "failed" else "Extraction failed; see the document error.")
    body = r["result_json"]
    headers = {"Content-Disposition": f'attachment; filename="{d["id"]}_extraction.json"'} if download else {}
    return Response(content=body, media_type="application/json", headers=headers)


@router.get("/documents/{document_id}/pages/{page_no}/image")
def page_image(document_id: str, page_no: int, user: CurrentUser = Depends(current_user)):
    require_document(user, document_id)
    r = db.q1("SELECT image_path FROM pages WHERE document_id=? AND page_no=?", (document_id, page_no))
    if r is None:
        raise HTTPException(404, "Page not available.")
    return FileResponse(storage.render_path(document_id, page_no), media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=300"})


@router.get("/documents/{document_id}/original")
def original(document_id: str, user: CurrentUser = Depends(current_user)):
    ctx, d = require_document(user, document_id)
    data = storage.read_blob(d["firm_id"], d["workspace_id"], d["sha256"])
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", d["filename"])
    return Response(content=data, media_type=d["content_type"],
                    headers={"Content-Disposition": f'attachment; filename="{safe}"', "X-Content-Type-Options": "nosniff",
                             "Content-Security-Policy": "sandbox"})


@router.post("/documents/{document_id}/retry")
def retry(document_id: str, user: CurrentUser = Depends(current_user)):
    ctx, d = require_document(user, document_id)
    if ctx.role == "client":
        raise HTTPException(403, "You do not have access to this resource.")
    jid = queue.manual_retry(document_id)
    if jid is None:
        raise HTTPException(409, "Only failed documents can be retried.")
    return {"ok": True, "job_id": jid}


@router.delete("/documents/{document_id}")
def delete_document(document_id: str, user: CurrentUser = Depends(current_user)):
    ctx, d = require_document(user, document_id)
    if ctx.role not in MANAGER_ROLES and ctx.role != "accountant":
        raise HTTPException(403, "You do not have access to this resource.")
    with db.tx() as c:
        c.execute("DELETE FROM documents WHERE id=? AND workspace_id=? AND firm_id=?", (document_id, ctx.workspace_id, ctx.firm_id))
        c.execute("UPDATE workspaces SET index_generation = index_generation + 1 WHERE id=?", (ctx.workspace_id,))
    storage.delete_document_files(document_id)
    others = db.q1("SELECT 1 FROM documents WHERE sha256=? AND workspace_id=?", (d["sha256"], ctx.workspace_id))
    if not others:
        try:
            storage.blob_path(d["firm_id"], d["workspace_id"], d["sha256"]).unlink(missing_ok=True)
        except Exception:
            pass
    db.audit(user.id, ctx.firm_id, "document.delete", document_id, "ok")
    return {"ok": True}


@router.get("/workspaces/{workspace_id}/export.json")
def export_workspace(ctx: WorkspaceCtx = Depends(workspace_dep)):
    rows = db.q("SELECT d.id, d.filename, d.doc_type, d.status, e.result_json FROM documents d LEFT JOIN extractions e ON e.document_id=d.id "
                "WHERE d.workspace_id=? AND d.firm_id=? ORDER BY d.created_at", (ctx.workspace_id, ctx.firm_id))
    docs = []
    for r in rows:
        res = json.loads(r["result_json"]) if r["result_json"] else None
        docs.append({"document_id": r["id"], "filename": r["filename"], "status": r["status"], "doc_type": r["doc_type"],
                     "invoice": res.get("invoice") if res else None, "parties": res.get("parties") if res else None,
                     "key_values": res.get("key_values") if res else None, "tables": res.get("tables") if res else None,
                     "sections": res.get("sections") if res else None, "page_count": res.get("page_count") if res else None,
                     "pipeline_version": res.get("pipeline_version") if res else None,
                     "warnings": res.get("warnings") if res else None, "flags": res.get("flags") if res else None})
    payload = {"firm": ctx.firm_name, "workspace": ctx.workspace_name, "exported_at": db.now(), "documents": docs}
    return JSONResponse(payload, headers={"Content-Disposition": f'attachment; filename="workspace_{ctx.workspace_id}_export.json"'})


# ------------------------------------------------------------------ search + ask

class AskIn(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    document_id: str | None = None
    no_cache: bool = False


@router.get("/workspaces/{workspace_id}/search")
def raw_search(q: str = Query(min_length=2, max_length=500), document_id: str | None = None, ctx: WorkspaceCtx = Depends(workspace_dep)):
    if document_id:
        _check_doc_in_ws(document_id, ctx)
    evs, info = search(q, ctx.workspace_id, ctx.firm_id, [document_id] if document_id else None, limit=10)
    return {"query_terms": info.get("terms"), "results": [e.to_dict() for e in evs]}


def _check_doc_in_ws(document_id: str, ctx: WorkspaceCtx) -> None:
    if not db.q1("SELECT 1 FROM documents WHERE id=? AND workspace_id=? AND firm_id=?", (document_id, ctx.workspace_id, ctx.firm_id)):
        raise HTTPException(403, "You do not have access to this resource.")


@router.post("/workspaces/{workspace_id}/ask")
def ask(body: AskIn, ctx: WorkspaceCtx = Depends(workspace_dep)):
    t0 = time.perf_counter()
    if body.document_id:
        _check_doc_in_ws(body.document_id, ctx)
    gen = cache.current_generation(ctx.workspace_id)
    answerer = ANSWERER_VERSION + ("+llm" if llm.enabled() else "")
    key = cache.cache_key(ctx.firm_id, ctx.workspace_id, body.question, body.document_id, gen, answerer)
    pending = db.q1("SELECT COUNT(*) FROM documents WHERE workspace_id=? AND firm_id=? AND status IN ('queued','processing','retrying')",
                    (ctx.workspace_id, ctx.firm_id))[0]
    cached = None if body.no_cache else cache.get(key, ctx.firm_id, ctx.workspace_id)
    if cached:
        meta = cached.pop("_cache_meta")
        result = cached
        cache_info = {"status": "hit", "key": key[:16], "generation": meta["generation"], "age_s": round(db.now() - meta["created_at"], 1),
                      "hits": meta["hits"], "ttl_s": get_settings().cache_ttl_s}
    else:
        result = answer_question(body.question, ctx.workspace_id, ctx.firm_id, body.document_id)
        result["searched_documents"] = db.q1("SELECT COUNT(*) FROM documents WHERE workspace_id=? AND firm_id=? AND status='ready'" +
                                             (" AND id=?" if body.document_id else ""),
                                             (ctx.workspace_id, ctx.firm_id, *( [body.document_id] if body.document_id else []))) [0]
        if llm.enabled() and result["citations"]:
            text, note = llm.rewrite(body.question, result["answer"], result["citations"])
            result["llm_note"] = note
            if text:
                result["extractive_answer"] = result["answer"]
                result["answer"] = text
                result["mode"] = "llm"
        # Only cache when nothing changed while computing (generation still current).
        if cache.current_generation(ctx.workspace_id) == gen:
            cache.put(key, ctx.firm_id, ctx.workspace_id, gen, result)
        cache_info = {"status": "bypass" if body.no_cache else "miss", "key": key[:16], "generation": gen,
                      "ttl_s": get_settings().cache_ttl_s}
    elapsed = time.perf_counter() - t0
    _latencies.append((time.time(), elapsed, cache_info["status"]))
    response = {**result, "cache": cache_info, "elapsed_ms": round(elapsed * 1000, 1),
                "index": {"generation": gen, "documents_still_processing": pending,
                          "note": (f"{pending} document(s) are still processing and are not searched yet." if pending else None)},
                "scope": {"firm": ctx.firm_name, "workspace": ctx.workspace_name, "document_id": body.document_id}}
    t = db.now()
    with db.tx() as c:
        c.execute("INSERT INTO chat_messages(id,firm_id,workspace_id,user_id,role,content,payload,created_at) VALUES (?,?,?,?,?,?,?,?)",
                  (db.new_id("msg"), ctx.firm_id, ctx.workspace_id, ctx.user.id, "user", body.question,
                   json.dumps({"document_id": body.document_id}), t))
        c.execute("INSERT INTO chat_messages(id,firm_id,workspace_id,user_id,role,content,payload,created_at) VALUES (?,?,?,?,?,?,?,?)",
                  (db.new_id("msg"), ctx.firm_id, ctx.workspace_id, ctx.user.id, "assistant", response["answer"], json.dumps(response), t + 0.001))
    return response


@router.get("/workspaces/{workspace_id}/chat")
def chat_history(ctx: WorkspaceCtx = Depends(workspace_dep)):
    rows = db.q("SELECT role, content, payload, created_at FROM chat_messages WHERE workspace_id=? AND firm_id=? AND user_id=? "
                "ORDER BY created_at DESC LIMIT 60", (ctx.workspace_id, ctx.firm_id, ctx.user.id))
    return [{"role": r["role"], "content": r["content"], "payload": json.loads(r["payload"] or "null"), "created_at": r["created_at"]}
            for r in reversed(rows)]


@router.delete("/workspaces/{workspace_id}/chat")
def clear_chat(ctx: WorkspaceCtx = Depends(workspace_dep)):
    db.conn().execute("DELETE FROM chat_messages WHERE workspace_id=? AND firm_id=? AND user_id=?", (ctx.workspace_id, ctx.firm_id, ctx.user.id))
    return {"ok": True}
