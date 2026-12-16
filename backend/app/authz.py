"""Server-side access checks. Every tenant-scoped route goes through one of these.

Model:
  firm (tenant) --< membership(role) >-- user
  firm --< workspace (client) --< assignment >-- user

  owner/admin : every workspace of their firm; manage members, invites, workspaces
  accountant  : only workspaces they are assigned to
  client      : only the workspace(s) they are assigned to; upload + chat + view

A failed check never reveals whether the resource exists: unknown ids and ids in
another firm produce the same 403 "no access" response.
"""
from __future__ import annotations

import hmac

from dataclasses import dataclass

from fastapi import Cookie, Depends, HTTPException, Request

from . import db
from .security import SESSION_COOKIE, lookup_session

MANAGER_ROLES = {"owner", "admin"}
NO_ACCESS = "You do not have access to this resource."


@dataclass
class CurrentUser:
    id: str
    email: str
    name: str
    csrf_token: str


@dataclass
class WorkspaceCtx:
    user: CurrentUser
    firm_id: str
    workspace_id: str
    workspace_name: str
    firm_name: str
    role: str
    index_generation: int


def current_user(request: Request, pd_session: str | None = Cookie(default=None)) -> CurrentUser:
    s = lookup_session(pd_session)
    if s is None:
        raise HTTPException(status_code=401, detail="Not signed in.")
    user = CurrentUser(id=s["user_id"], email=s["email"], name=s["name"], csrf_token=s["csrf_token"])
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        sent = request.headers.get("x-csrf-token", "")
        if not sent or not hmac.compare_digest(sent, user.csrf_token):
            raise HTTPException(status_code=403, detail="Missing or invalid CSRF token.")
    return user


def _deny(user_id: str | None, firm_id: str | None, action: str, target: str) -> HTTPException:
    db.audit(user_id, firm_id, action, target, "denied")
    return HTTPException(status_code=403, detail=NO_ACCESS)


def firm_role(user_id: str, firm_id: str) -> str | None:
    r = db.q1("SELECT role FROM memberships WHERE firm_id=? AND user_id=?", (firm_id, user_id))
    return r["role"] if r else None


def require_firm(user: CurrentUser, firm_id: str, manage: bool = False) -> str:
    role = firm_role(user.id, firm_id)
    if role is None or (manage and role not in MANAGER_ROLES):
        raise _deny(user.id, firm_id, "firm.access" + (".manage" if manage else ""), firm_id)
    return role


def require_workspace(user: CurrentUser, workspace_id: str) -> WorkspaceCtx:
    ws = db.q1(
        "SELECT w.id, w.firm_id, w.name, w.index_generation, f.name AS firm_name FROM workspaces w "
        "JOIN firms f ON f.id = w.firm_id WHERE w.id = ?",
        (workspace_id,),
    )
    if ws is None:
        raise _deny(user.id, None, "workspace.access", workspace_id)
    role = firm_role(user.id, ws["firm_id"])
    if role is None:
        raise _deny(user.id, ws["firm_id"], "workspace.access.cross_firm", workspace_id)
    if role not in MANAGER_ROLES:
        assigned = db.q1(
            "SELECT 1 FROM workspace_assignments WHERE workspace_id=? AND user_id=? AND firm_id=?",
            (workspace_id, user.id, ws["firm_id"]),
        )
        if assigned is None:
            raise _deny(user.id, ws["firm_id"], "workspace.access.unassigned", workspace_id)
    return WorkspaceCtx(
        user=user,
        firm_id=ws["firm_id"],
        workspace_id=ws["id"],
        workspace_name=ws["name"],
        firm_name=ws["firm_name"],
        role=role,
        index_generation=ws["index_generation"],
    )


def require_document(user: CurrentUser, document_id: str) -> tuple[WorkspaceCtx, dict]:
    d = db.row_dict(db.q1("SELECT * FROM documents WHERE id = ?", (document_id,)))
    if d is None:
        raise _deny(user.id, None, "document.access", document_id)
    ctx = require_workspace(user, d["workspace_id"])
    if d["firm_id"] != ctx.firm_id:  # defence in depth: denormalised firm must agree
        raise _deny(user.id, ctx.firm_id, "document.access.firm_mismatch", document_id)
    return ctx, d


def accessible_workspaces(user_id: str, firm_id: str) -> list[dict]:
    role = firm_role(user_id, firm_id)
    if role is None:
        return []
    if role in MANAGER_ROLES:
        rows = db.q("SELECT id, name, created_at FROM workspaces WHERE firm_id=? ORDER BY name", (firm_id,))
    else:
        rows = db.q(
            "SELECT w.id, w.name, w.created_at FROM workspaces w JOIN workspace_assignments a "
            "ON a.workspace_id = w.id AND a.user_id = ? WHERE w.firm_id = ? ORDER BY w.name",
            (user_id, firm_id),
        )
    return [dict(r) for r in rows]


def workspace_dep(workspace_id: str, user: CurrentUser = Depends(current_user)) -> WorkspaceCtx:
    return require_workspace(user, workspace_id)
