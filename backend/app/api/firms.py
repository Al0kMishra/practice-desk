"""Firm administration: client workspaces, members, invites, assignments, ops view."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..authz import CurrentUser, MANAGER_ROLES, accessible_workspaces, current_user, require_firm
from ..config import get_settings
from ..security import token_hash
from .auth import EMAIL_RE, new_invite_token

router = APIRouter(prefix="/api/firms", tags=["firms"])
INVITE_TTL_S = 7 * 24 * 3600


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class InviteIn(BaseModel):
    email: str = Field(max_length=254)
    role: str = Field(pattern="^(admin|accountant|client)$")
    workspace_id: str | None = None


class AssignIn(BaseModel):
    workspace_id: str
    user_id: str


class RenameIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


def _ws_in_firm(workspace_id: str, firm_id: str) -> None:
    if not db.q1("SELECT 1 FROM workspaces WHERE id=? AND firm_id=?", (workspace_id, firm_id)):
        raise HTTPException(403, "You do not have access to this resource.")


@router.get("/{firm_id}")
def get_firm(firm_id: str, user: CurrentUser = Depends(current_user)):
    role = require_firm(user, firm_id)
    f = db.q1("SELECT id, name, created_at FROM firms WHERE id=?", (firm_id,))
    return {**dict(f), "role": role, "workspaces": accessible_workspaces(user.id, firm_id)}


@router.patch("/{firm_id}")
def rename_firm(firm_id: str, body: RenameIn, user: CurrentUser = Depends(current_user)):
    require_firm(user, firm_id, manage=True)
    db.conn().execute("UPDATE firms SET name=? WHERE id=?", (body.name.strip(), firm_id))
    return {"ok": True}


@router.get("/{firm_id}/workspaces")
def list_workspaces(firm_id: str, user: CurrentUser = Depends(current_user)):
    require_firm(user, firm_id)
    out = []
    for w in accessible_workspaces(user.id, firm_id):
        counts = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) AS n FROM documents WHERE workspace_id=? AND firm_id=? GROUP BY status", (w["id"], firm_id))}
        assignees = [dict(r) for r in db.q("SELECT u.id, u.name, u.email, m.role FROM workspace_assignments a JOIN users u ON u.id=a.user_id "
                                           "JOIN memberships m ON m.user_id=u.id AND m.firm_id=a.firm_id WHERE a.workspace_id=? AND a.firm_id=?", (w["id"], firm_id))]
        out.append({**w, "documents": counts, "assignees": assignees})
    return out


@router.post("/{firm_id}/workspaces")
def create_workspace(firm_id: str, body: WorkspaceIn, user: CurrentUser = Depends(current_user)):
    require_firm(user, firm_id, manage=True)
    limit = get_settings().max_workspaces_per_firm
    if db.q1("SELECT COUNT(*) AS n FROM workspaces WHERE firm_id=?", (firm_id,))["n"] >= limit:
        raise HTTPException(409, f"This firm already has the maximum of {limit} client workspaces.")
    wid = db.new_id("ws")
    try:
        db.conn().execute("INSERT INTO workspaces(id,firm_id,name,created_at) VALUES (?,?,?,?)", (wid, firm_id, body.name.strip(), db.now()))
    except Exception:
        raise HTTPException(409, "A client workspace with this name already exists in your firm.")
    db.audit(user.id, firm_id, "workspace.create", wid, "ok")
    return {"id": wid, "name": body.name.strip()}


@router.get("/{firm_id}/members")
def members(firm_id: str, user: CurrentUser = Depends(current_user)):
    require_firm(user, firm_id, manage=True)
    rows = db.q("SELECT u.id, u.name, u.email, m.role FROM memberships m JOIN users u ON u.id=m.user_id WHERE m.firm_id=? ORDER BY m.role, u.name", (firm_id,))
    out = []
    for r in rows:
        ws = [dict(x) for x in db.q("SELECT w.id, w.name FROM workspace_assignments a JOIN workspaces w ON w.id=a.workspace_id "
                                    "WHERE a.user_id=? AND a.firm_id=?", (r["id"], firm_id))]
        out.append({**dict(r), "workspaces": ws})
    invites = [dict(r) for r in db.q("SELECT i.id, i.email, i.role, i.workspace_id, w.name AS workspace_name, i.created_at, i.expires_at, i.accepted_at "
                                     "FROM invites i LEFT JOIN workspaces w ON w.id=i.workspace_id WHERE i.firm_id=? ORDER BY i.created_at DESC LIMIT 50", (firm_id,))]
    return {"members": out, "invites": invites}


@router.post("/{firm_id}/invites")
def create_invite(firm_id: str, body: InviteIn, user: CurrentUser = Depends(current_user)):
    role = require_firm(user, firm_id, manage=True)
    if body.role == "admin" and role != "owner":
        raise HTTPException(403, "Only the firm owner can invite admins.")
    email = body.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(400, "Enter a valid email address.")
    if body.role == "client" and not body.workspace_id:
        raise HTTPException(400, "Client users must be invited into one client workspace.")
    if body.workspace_id:
        _ws_in_firm(body.workspace_id, firm_id)
    token = new_invite_token()
    iid = db.new_id("inv")
    t = db.now()
    db.conn().execute("INSERT INTO invites(id,firm_id,email,role,workspace_id,token_hash,created_by,created_at,expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
                      (iid, firm_id, email, body.role, body.workspace_id, token_hash(token), user.id, t, t + INVITE_TTL_S))
    db.audit(user.id, firm_id, "invite.create", iid, "ok")
    # No email delivery in the prototype: the owner copies the link (shown once).
    return {"id": iid, "token": token, "link": f"/invite/{token}", "expires_at": t + INVITE_TTL_S}


@router.post("/{firm_id}/assignments")
def assign(firm_id: str, body: AssignIn, user: CurrentUser = Depends(current_user)):
    require_firm(user, firm_id, manage=True)
    _ws_in_firm(body.workspace_id, firm_id)
    m = db.q1("SELECT role FROM memberships WHERE firm_id=? AND user_id=?", (firm_id, body.user_id))
    if m is None:
        raise HTTPException(400, "That user is not a member of this firm.")
    if m["role"] == "client":
        n = db.q1("SELECT COUNT(*) FROM workspace_assignments WHERE user_id=? AND firm_id=? AND workspace_id != ?", (body.user_id, firm_id, body.workspace_id))[0]
        if n:
            raise HTTPException(400, "A client user can belong to only one client workspace.")
    db.conn().execute("INSERT OR IGNORE INTO workspace_assignments(workspace_id,user_id,firm_id,assigned_by,created_at) VALUES (?,?,?,?,?)",
                      (body.workspace_id, body.user_id, firm_id, user.id, db.now()))
    db.audit(user.id, firm_id, "assignment.add", f"{body.workspace_id}:{body.user_id}", "ok")
    return {"ok": True}


@router.delete("/{firm_id}/assignments/{workspace_id}/{user_id}")
def unassign(firm_id: str, workspace_id: str, user_id: str, user: CurrentUser = Depends(current_user)):
    require_firm(user, firm_id, manage=True)
    _ws_in_firm(workspace_id, firm_id)
    db.conn().execute("DELETE FROM workspace_assignments WHERE workspace_id=? AND user_id=? AND firm_id=?", (workspace_id, user_id, firm_id))
    db.audit(user.id, firm_id, "assignment.remove", f"{workspace_id}:{user_id}", "ok")
    return {"ok": True}


@router.get("/{firm_id}/ops")
def ops(firm_id: str, user: CurrentUser = Depends(current_user)):
    """Backlog and latency signals. Own-firm detail + anonymous global totals."""
    role = require_firm(user, firm_id)
    if role not in MANAGER_ROLES:
        raise HTTPException(403, "You do not have access to this resource.")
    from ..jobs.queue import queue_stats
    from .workspaces import query_latency_stats
    q = queue_stats()
    own = db.q("SELECT status, COUNT(*) AS n, MIN(created_at) AS oldest FROM jobs WHERE firm_id=? GROUP BY status", (firm_id,))
    s = get_settings()
    return {
        "firm_jobs": {r["status"]: {"count": r["n"], "oldest_age_s": round(db.now() - r["oldest"], 1)} for r in own},
        "global_backlog": sum(q.get(k, {}).get("count", 0) for k in ("queued", "retry_wait", "running")),
        "global_running": q.get("running", {}).get("count", 0),
        "worker_concurrency": s.worker_concurrency,
        "per_firm_concurrency": s.per_firm_concurrency,
        "query_latency": query_latency_stats(),
    }
