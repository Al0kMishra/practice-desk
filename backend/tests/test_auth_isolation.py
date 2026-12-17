"""Tenancy and access control: every check is made on the server."""
from conftest import Api, drain, unique_email
from docgen import invoice_pdf, make_invoice_spec


def _ready_doc(owner: Api, ws: str, seed: int = 101) -> str:
    res = owner.upload(ws, [("inv.pdf", invoice_pdf(make_invoice_spec(seed)), "application/pdf")])
    drain()
    return res[0]["document_id"]


def test_signup_creates_private_firm_and_grants_nothing_else(owner):
    ws = owner.new_workspace("Acme Client")
    stranger = Api()
    me = stranger.signup(unique_email("stranger"), firm_name="Other Practice")
    assert len(me["firms"]) == 1 and me["firms"][0]["role"] == "owner"
    assert me["firms"][0]["id"] != owner.firm_id
    assert all(w["id"] != ws for f in me["firms"] for w in f["workspaces"])


def test_cross_firm_access_is_denied_everywhere(owner):
    ws = owner.new_workspace("Client A")
    doc = _ready_doc(owner, ws)
    other = Api()
    other.signup(unique_email("other"), firm_name="Firm B")
    paths = [f"/api/workspaces/{ws}", f"/api/workspaces/{ws}/documents", f"/api/documents/{doc}",
             f"/api/documents/{doc}/extraction", f"/api/documents/{doc}/pages/1/image", f"/api/documents/{doc}/original",
             f"/api/documents/{doc}/events", f"/api/workspaces/{ws}/export.json", f"/api/workspaces/{ws}/search?q=invoice",
             f"/api/firms/{owner.firm_id}/members", f"/api/firms/{owner.firm_id}/workspaces"]
    for p in paths:
        assert other.get(p).status_code == 403, p
    assert other.post(f"/api/workspaces/{ws}/ask", {"question": "Who is the seller?"}).status_code == 403
    assert other.post(f"/api/documents/{doc}/retry").status_code == 403
    assert other.delete(f"/api/documents/{doc}").status_code == 403
    r = other.c.post(f"/api/workspaces/{ws}/documents", files=[("files", ("x.pdf", b"%PDF-1.4", "application/pdf"))],
                     headers={"X-CSRF-Token": other.csrf})
    assert r.status_code == 403
    # Unknown ids look the same as foreign ids (no existence oracle).
    assert other.get("/api/documents/doc_00000000000000000000000000000000").status_code == 403
    assert other.get(f"/api/documents/{doc}").json() == other.get("/api/documents/doc_00000000000000000000000000000000").json()


def test_accountant_sees_only_assigned_clients_and_client_user_one_workspace(owner):
    ws1 = owner.new_workspace("Assigned Co")
    ws2 = owner.new_workspace("Unassigned Co")
    email = unique_email("acct")
    inv = owner.post(f"/api/firms/{owner.firm_id}/invites", {"email": email, "role": "accountant"}).json()
    acct = Api()
    acct.signup(email, invite_token=inv["token"])
    assert acct.firm_id == owner.firm_id and acct.me["firms"][0]["role"] == "accountant"
    assert acct.get(f"/api/workspaces/{ws1}").status_code == 403  # nothing assigned yet
    uid = acct.me["user"]["id"]
    assert owner.post(f"/api/firms/{owner.firm_id}/assignments", {"workspace_id": ws1, "user_id": uid}).status_code == 200
    assert acct.get(f"/api/workspaces/{ws1}").status_code == 200
    assert acct.get(f"/api/workspaces/{ws2}").status_code == 403
    assert acct.get(f"/api/firms/{owner.firm_id}/members").status_code == 403  # not a manager
    assert acct.post(f"/api/firms/{owner.firm_id}/workspaces", {"name": "Nope"}).status_code == 403
    # Unassigning revokes access immediately.
    owner.delete(f"/api/firms/{owner.firm_id}/assignments/{ws1}/{uid}")
    assert acct.get(f"/api/workspaces/{ws1}").status_code == 403

    cemail = unique_email("client")
    cinv = owner.post(f"/api/firms/{owner.firm_id}/invites", {"email": cemail, "role": "client", "workspace_id": ws2}).json()
    client = Api()
    client.signup(cemail, invite_token=cinv["token"])
    assert client.get(f"/api/workspaces/{ws2}").status_code == 200
    assert client.get(f"/api/workspaces/{ws1}").status_code == 403
    uid_c = client.me["user"]["id"]
    r = owner.post(f"/api/firms/{owner.firm_id}/assignments", {"workspace_id": ws1, "user_id": uid_c})
    assert r.status_code == 400  # a client user belongs to exactly one client workspace


def test_invites_are_single_use_and_bound_to_email(owner):
    email = unique_email("inv")
    tok = owner.post(f"/api/firms/{owner.firm_id}/invites", {"email": email, "role": "accountant"}).json()["token"]
    wrong = Api()
    r = wrong.c.post("/api/auth/signup", json={"name": "X", "email": unique_email("wrong"), "password": "correct-horse-battery",
                                               "invite_token": tok})
    assert r.status_code in (400, 403)
    ok = Api()
    ok.signup(email, invite_token=tok)
    again = Api()
    r = again.c.post("/api/auth/signup", json={"name": "Y", "email": unique_email("again"), "password": "correct-horse-battery",
                                               "invite_token": tok})
    assert r.status_code in (400, 403, 404)


def test_csrf_and_session_required(owner):
    ws = owner.new_workspace("CSRF Co")
    r = owner.c.post(f"/api/workspaces/{ws}/ask", json={"question": "hi there"})  # no CSRF header
    assert r.status_code == 403
    anon = Api()
    assert anon.get(f"/api/workspaces/{ws}").status_code == 401


def test_login_rate_limit_and_generic_error(owner):
    email = owner.me["user"]["email"]
    a = Api()
    codes = [a.c.post("/api/auth/login", json={"email": email, "password": "wrong-password-x"}).status_code for _ in range(9)]
    assert codes[0] == 401 and codes[-1] == 429
    unknown = a.c.post("/api/auth/login", json={"email": unique_email("nobody"), "password": "wrong-password-x"})
    assert unknown.status_code == 401 and "email or password" in unknown.json()["detail"].lower()


def test_untrusted_upload_handling(owner):
    ws = owner.new_workspace("Upload Safety Co")
    res = owner.upload(ws, [
        ("../../etc/passwd.pdf", b"#!/bin/sh\necho pwned", "application/pdf"),  # wrong magic bytes
        ("evil<script>.png", b"\x89PNG\r\n\x1a\nnot-really-a-png", "image/png"),
        ("empty.pdf", b"", "application/pdf"),
    ])
    assert [r["status"] for r in res] == ["rejected", "rejected", "rejected"]
    assert "/" not in res[0]["filename"] and "<" not in res[1]["filename"]


def _with_env(monkeypatch, **env):
    from app.config import reset_settings
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    reset_settings()


def test_open_signup_is_rate_limited_per_client_ip(monkeypatch):
    from app.api import auth
    from app.config import reset_settings
    _with_env(monkeypatch, SIGNUP_PER_IP_PER_HOUR=2)
    auth._signups.clear()
    try:
        Api().signup(unique_email("burst"))
        Api().signup(unique_email("burst"))
        third = Api().c.post("/api/auth/signup", json={"name": "X", "email": unique_email("burst"),
                                                        "password": "correct-horse-battery"})
        assert third.status_code == 429
        # Failed attempts (e.g. a duplicate email) do not use up the allowance.
        auth._signups.clear()
        email = unique_email("dup")
        Api().signup(email)
        dup = Api().c.post("/api/auth/signup", json={"name": "X", "email": email, "password": "correct-horse-battery"})
        assert dup.status_code == 409
        Api().signup(unique_email("after-dup"))
    finally:
        monkeypatch.undo()
        reset_settings()
        auth._signups.clear()


def test_new_firm_can_work_but_workspace_count_is_capped(owner, monkeypatch):
    from app.config import reset_settings
    _with_env(monkeypatch, MAX_WORKSPACES_PER_FIRM=2)
    try:
        ws = owner.new_workspace("First Client")
        owner.new_workspace("Second Client")
        r = owner.post(f"/api/firms/{owner.firm_id}/workspaces", {"name": "Third Client"})
        assert r.status_code == 409 and "maximum" in r.json()["detail"]
        # The new self-serve firm can do real work in its own workspace.
        doc = _ready_doc(owner, ws, seed=202)
        assert owner.get(f"/api/documents/{doc}").json()["status"] == "ready"
    finally:
        monkeypatch.undo()
        reset_settings()
