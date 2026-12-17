#!/usr/bin/env python3
"""End-to-end check of every API operation (31) plus the web pages, against a running Practice Desk.

    python3 scripts/check_endpoints.py --base https://your-site.example

Python standard library only (runs on a bare VM). It works in a NEW, clearly named firm it creates
itself ("Endpoint check <run id>"), never in the demo firms, and deletes the documents it uploaded at
the end. It signs up 3 accounts, so on a deployment with the default limit of 5 sign-ups per IP per
hour it can run once per hour from the same machine. Exit code 0 only if every check passes.
"""
from __future__ import annotations

import argparse
import secrets
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from pd_client import ApiError, Client  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []
COVERED: set[str] = set()


def check(ok: bool, op: str, detail: str = "") -> bool:
    RESULTS.append((ok, op, detail))
    if op.split(" ")[0] in ("GET", "POST", "PATCH", "DELETE"):
        COVERED.add(op)
    print(f"[{'PASS' if ok else 'FAIL'}] {op}{'  ' + detail if detail else ''}", flush=True)
    return ok


def status_of(fn) -> int:
    try:
        fn()
        return 200
    except ApiError as e:
        return e.status


def raw(c: Client, method: str, path: str, body=None):
    """(status, headers, bytes) without raising."""
    try:
        if method == "GET":
            return c.get(path, raw=True)
        return c._req(method, path, body, raw=True)
    except ApiError as e:
        return e.status, {}, b""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", required=True, help="site URL, e.g. https://practicedesk.example")
    ap.add_argument("--timeout", type=float, default=300, help="seconds to wait for document processing")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    run = time.strftime("%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    pw = secrets.token_urlsafe(16)
    email = lambda who: f"check-{who}-{run}@example.test"  # noqa: E731
    fixture = ROOT / "fixtures" / "04_OCR_And_Recovery" / "01_text_invoice.pdf"

    # ---------- public pages and unauthenticated access
    anon = Client(base)
    st, h, body = raw(anon, "GET", "/api/health")
    import json
    health = json.loads(body or b"{}")
    check(st == 200 and health.get("ok") is True, "GET /api/health",
          f"ok={health.get('ok')} ocr_primary={health.get('ocr_primary')} ocr_secondary={health.get('ocr_secondary')}")
    for page in ("/", "/login", "/signup", "/w/x/documents", "/documents/x"):
        st, h, body = raw(anon, "GET", page)
        hl = {k.lower(): v for k, v in h.items()}
        check(st == 200 and b"<div id=\"root\"" in body and "content-security-policy" in hl and hl.get("x-frame-options") == "DENY",
              f"PAGE {page}", f"status={st} html={b'<div id=\"root\"' in body} csp={'content-security-policy' in hl}")
    st, h, body = raw(anon, "GET", "/api/openapi.json")
    spec_ops = {f"{m.upper()} {p}" for p, ms in json.loads(body or b"{}").get("paths", {}).items() for m in ms}
    check(st == 200 and len(spec_ops) >= 25, "SCHEMA /api/openapi.json", f"{len(spec_ops)} API operations listed")
    check(status_of(lambda: anon.get("/api/auth/me")) == 401, "SECURITY anonymous /api/auth/me is 401")
    check(status_of(lambda: anon.get("/api/workspaces/ws_doesnotexist")) in (401, 403), "SECURITY anonymous workspace read is refused")

    # ---------- owner A: sign up, firm, workspace
    a = Client(base)
    me = a.signup("Endpoint Check Owner", email("owner"), pw, firm_name=f"Endpoint check {run}")
    firm = me["firms"][0]["id"]
    check(me["firms"][0]["role"] == "owner" and len(me["firms"]) == 1, "POST /api/auth/signup", "new user owns exactly one new firm")
    check(a.get("/api/auth/me")["user"]["email"] == email("owner"), "GET /api/auth/me")
    check(a.get(f"/api/firms/{firm}")["name"] == f"Endpoint check {run}", "GET /api/firms/{firm_id}")
    a._req("PATCH", f"/api/firms/{firm}", {"name": f"Endpoint check {run} (renamed)"})
    check(a.get(f"/api/firms/{firm}")["name"].endswith("(renamed)"), "PATCH /api/firms/{firm_id}", "rename applied")
    ws = a.post(f"/api/firms/{firm}/workspaces", {"name": "Check Client"})["id"]
    check(bool(ws), "POST /api/firms/{firm_id}/workspaces")
    check(any(w["id"] == ws for w in a.get(f"/api/firms/{firm}/workspaces")), "GET /api/firms/{firm_id}/workspaces")
    check(a.get(f"/api/workspaces/{ws}")["id"] == ws, "GET /api/workspaces/{workspace_id}")

    # ---------- upload, processing, document views
    res = a.upload_paths(ws, [fixture])["results"]
    doc = res[0].get("document_id")
    check(res[0].get("status") == "accepted" and bool(doc), "POST /api/workspaces/{workspace_id}/documents", "upload accepted (202)")
    bad = a.upload(ws, [("broken.pdf", b"%PDF-1.4\n% deliberately broken\n")])["results"][0].get("document_id")
    done = a.wait_documents(ws, [doc, bad], timeout=args.timeout)["docs"]
    check(done[doc]["status"] == "ready", "PROCESS text invoice reaches Ready", f"status={done[doc]['status']}")
    check(done[bad]["status"] == "failed", "PROCESS broken PDF fails cleanly", f"status={done[bad]['status']}")
    check(any(d["id"] == doc for d in a.get(f"/api/workspaces/{ws}/documents")), "GET /api/workspaces/{workspace_id}/documents")
    d = a.get(f"/api/documents/{doc}")
    check(d["status"] == "ready" and d.get("pages"), "GET /api/documents/{document_id}")
    ex = a.get(f"/api/documents/{doc}/extraction")
    items = (ex.get("invoice") or {}).get("line_items") or []
    rec = ((ex.get("invoice") or {}).get("reconciliation") or {}).get("status")
    check(len(items) == 3 and rec == "match", "GET /api/documents/{document_id}/extraction", f"line_items={len(items)} reconciliation={rec}")
    st, h, body = raw(a, "GET", f"/api/documents/{doc}/pages/1/image")
    hl = {k.lower(): v for k, v in h.items()}
    check(st == 200 and hl.get("content-type", "").startswith("image/") and len(body) > 1000,
          "GET /api/documents/{document_id}/pages/{page_no}/image", f"{hl.get('content-type')} {len(body)} bytes")
    st, h, body = raw(a, "GET", f"/api/documents/{doc}/original")
    hl = {k.lower(): v for k, v in h.items()}
    check(st == 200 and body.startswith(b"%PDF") and "attachment" in hl.get("content-disposition", "")
          and "sandbox" in hl.get("content-security-policy", ""),
          "GET /api/documents/{document_id}/original", "served as a sandboxed attachment")
    check(any(e["event"] == "ready" for e in a.get(f"/api/documents/{doc}/events")), "GET /api/documents/{document_id}/events")
    check(status_of(lambda: a.post(f"/api/documents/{doc}/retry")) == 409, "POST /api/documents/{document_id}/retry",
          "Ready document refused (409)")
    rr = a.post(f"/api/documents/{bad}/retry")
    check(bool(rr.get("job_id")), "POST /api/documents/{document_id}/retry (failed doc)", "re-queued")

    # ---------- search, ask, cache, chat, export
    n = len(a.get(f"/api/workspaces/{ws}/search?q=invoice")["results"])
    check(n > 0, "GET /api/workspaces/{workspace_id}/search", f"hits={n}")
    q = "What is the invoice total?"
    a1 = a.ask(ws, q)
    check(a1.get("cache", {}).get("status") in ("miss", "bypass") and bool(a1.get("answer")),
          "POST /api/workspaces/{workspace_id}/ask", f"status={a1.get('status')} citations={len(a1.get('citations', []))}")
    a2 = a.ask(ws, q)
    check(a2.get("cache", {}).get("status") == "hit" and a2.get("answer") == a1.get("answer"), "CACHE repeat question is a hit")
    nf = a.ask(ws, "What is the late payment interest rate for the Antarctic office?")
    check(nf.get("status") == "not_found", "ANSWER unsupported question is Not found", f"status={nf.get('status')}")
    chat = a.get(f"/api/workspaces/{ws}/chat")
    check(len(chat) >= 2 and chat[0]["role"] == "user", "GET /api/workspaces/{workspace_id}/chat", f"messages={len(chat)}")
    a.delete(f"/api/workspaces/{ws}/chat")
    chat = a.get(f"/api/workspaces/{ws}/chat")
    check(len(chat) == 0, "DELETE /api/workspaces/{workspace_id}/chat")
    st, h, body = raw(a, "GET", f"/api/workspaces/{ws}/export.json")
    exp = json.loads(body or b"{}")
    check(st == 200 and any(x.get("document_id") == doc and x.get("invoice") for x in exp.get("documents", [])),
          "GET /api/workspaces/{workspace_id}/export.json")
    check(any(m["email"] == email("owner") and m["role"] == "owner" for m in a.get(f"/api/firms/{firm}/members")["members"]),
          "GET /api/firms/{firm_id}/members")
    ops = a.get(f"/api/firms/{firm}/ops")
    check("firm_jobs" in ops and "query_latency" in ops, "GET /api/firms/{firm_id}/ops")

    # ---------- invite B (accountant on the workspace), assignments
    inv = a.post(f"/api/firms/{firm}/invites", {"email": email("accountant"), "role": "accountant", "workspace_id": ws})
    check(bool(inv.get("token")), "POST /api/firms/{firm_id}/invites")
    info = Client(base).get(f"/api/invites/{inv['token']}")
    check(info.get("email") == email("accountant") and info.get("role") == "accountant", "GET /api/invites/{token}")
    b = Client(base)
    b.signup("Endpoint Check Accountant", email("accountant"), pw, firm_name=f"Check B {run}")
    b.me = b.post("/api/invites/accept", {"token": inv["token"]})
    check(any(f["id"] == firm for f in b.me["firms"]), "POST /api/invites/accept", "accountant joined the firm")
    check(b.get(f"/api/workspaces/{ws}")["id"] == ws, "ACCESS assigned accountant can open the workspace")
    uid_b = b.get("/api/auth/me")["user"]["id"]
    a.delete(f"/api/firms/{firm}/assignments/{ws}/{uid_b}")
    check(status_of(lambda: b.get(f"/api/workspaces/{ws}")) == 403, "DELETE /api/firms/{firm_id}/assignments/{workspace_id}/{user_id}",
          "unassigned accountant is refused (403)")
    a.post(f"/api/firms/{firm}/assignments", {"workspace_id": ws, "user_id": uid_b})
    check(b.get(f"/api/workspaces/{ws}")["id"] == ws, "POST /api/firms/{firm_id}/assignments", "re-assigned accountant can open it")
    check(status_of(lambda: b.post(f"/api/firms/{firm}/workspaces", {"name": "Not allowed"})) == 403,
          "SECURITY accountant cannot create workspaces")

    # ---------- another firm C: everything refused; CSRF enforced
    c = Client(base)
    c.signup("Endpoint Check Outsider", email("outsider"), pw, firm_name=f"Check C {run}")
    refused = [status_of(lambda p=p: c.get(p)) for p in (
        f"/api/workspaces/{ws}", f"/api/workspaces/{ws}/documents", f"/api/documents/{doc}", f"/api/documents/{doc}/extraction",
        f"/api/documents/{doc}/original", f"/api/documents/{doc}/pages/1/image", f"/api/workspaces/{ws}/export.json",
        f"/api/workspaces/{ws}/search?q=invoice", f"/api/firms/{firm}/members", f"/api/firms/{firm}")]
    check(all(s == 403 for s in refused), "SECURITY other firm is refused everywhere", f"statuses={sorted(set(refused))}")
    check(status_of(lambda: c.ask(ws, "What is the invoice total?")) == 403, "SECURITY other firm cannot ask in the workspace")
    saved, a.csrf = a.csrf, None
    check(status_of(lambda: a.post(f"/api/workspaces/{ws}/ask", {"question": "total?"})) == 403, "SECURITY write without CSRF token is refused")
    a.csrf = saved
    check(status_of(lambda: Client(base).login(email("owner"), "wrong-password-123")) == 401, "POST /api/auth/login", "wrong password is 401")
    a2c = Client(base)
    a2c.login(email("owner"), pw)
    check(a2c.get("/api/auth/me")["user"]["email"] == email("owner"), "POST /api/auth/login (correct password)")

    # ---------- clean up and log out
    a.delete(f"/api/documents/{doc}")
    a.delete(f"/api/documents/{bad}")
    check(status_of(lambda: a.get(f"/api/documents/{doc}")) in (403, 404), "DELETE /api/documents/{document_id}", "deleted document is gone")
    a.post("/api/auth/logout")
    check(status_of(lambda: a.get("/api/auth/me")) == 401, "POST /api/auth/logout", "session ended")

    exercised = {o.split("  ")[0].replace(" (failed doc)", "").replace(" (correct password)", "") for o in COVERED}
    missing = sorted(spec_ops - exercised)
    failed = [r for r in RESULTS if not r[0]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed; "
          f"{len(spec_ops & exercised)}/{len(spec_ops)} API operations exercised"
          + (f"; NOT exercised: {missing}" if missing else "")
          + f" (test firm: 'Endpoint check {run} (renamed)')")
    return 0 if not failed and not missing else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ApiError as e:
        print(f"[FAIL] unexpected API error: {e}", flush=True)
        sys.exit(1)
