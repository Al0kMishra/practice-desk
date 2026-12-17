"""Signup, login, logout, current user, invite acceptance.

Self-serve signup always creates a NEW firm owned by the new user (a one-person
practice is simply a firm with one member). The only way into an existing firm is
an invite token created by that firm's owner/admin; the token is single-use,
expiring, bound to the invited email, and stored hashed.
"""
from __future__ import annotations

import re
import secrets
import time
from collections import defaultdict

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .. import db
from ..authz import CurrentUser, accessible_workspaces, current_user
from ..config import get_settings
from ..security import SESSION_COOKIE, create_session, delete_session, hash_password, token_hash, verify_password

router = APIRouter(prefix="/api", tags=["auth"])
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,}$")
_failures: dict[str, list[float]] = defaultdict(list)
_signups: dict[str, list[float]] = defaultdict(list)  # per client IP, last hour


class SignupIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=10, max_length=200)
    firm_name: str | None = Field(default=None, max_length=120)
    invite_token: str | None = Field(default=None, max_length=200)


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


class AcceptIn(BaseModel):
    token: str = Field(max_length=200)


def _set_cookie(resp: Response, token: str) -> None:
    s = get_settings()
    resp.set_cookie(SESSION_COOKIE, token, max_age=s.session_ttl_s, httponly=True, samesite="lax",
                    secure=s.cookie_secure, path="/")


def me_payload(user_id: str) -> dict:
    u = db.q1("SELECT id, email, name FROM users WHERE id=?", (user_id,))
    firms = []
    for m in db.q("SELECT f.id, f.name, m.role FROM memberships m JOIN firms f ON f.id = m.firm_id WHERE m.user_id=? ORDER BY f.name", (user_id,)):
        firms.append({"id": m["id"], "name": m["name"], "role": m["role"],
                      "workspaces": accessible_workspaces(user_id, m["id"])})
    return {"user": dict(u), "firms": firms}


def _consume_invite(c, token: str, user_id: str, email: str) -> str:
    inv = c.execute("SELECT * FROM invites WHERE token_hash=?", (token_hash(token),)).fetchone()
    if inv is None or inv["accepted_at"] is not None or inv["expires_at"] < db.now():
        raise HTTPException(400, "Invite is invalid, expired or already used.")
    if inv["email"].lower() != email.lower():
        raise HTTPException(403, "This invite was issued to a different email address.")
    t = db.now()
    existing = c.execute("SELECT role FROM memberships WHERE firm_id=? AND user_id=?", (inv["firm_id"], user_id)).fetchone()
    if existing is None:
        c.execute("INSERT INTO memberships(firm_id,user_id,role,created_at) VALUES (?,?,?,?)", (inv["firm_id"], user_id, inv["role"], t))
    if inv["workspace_id"]:
        c.execute("INSERT OR IGNORE INTO workspace_assignments(workspace_id,user_id,firm_id,assigned_by,created_at) VALUES (?,?,?,?,?)",
                  (inv["workspace_id"], user_id, inv["firm_id"], inv["created_by"], t))
    c.execute("UPDATE invites SET accepted_at=?, accepted_by=? WHERE id=?", (t, user_id, inv["id"]))
    return inv["firm_id"]


@router.post("/auth/signup")
def signup(body: SignupIn, request: Request, response: Response):
    ip = request.client.host if request.client else "-"
    now = time.time()
    _signups[ip] = [x for x in _signups[ip] if now - x < 3600]
    if len(_signups[ip]) >= get_settings().signup_per_ip_per_hour:
        raise HTTPException(429, "Too many new accounts from this network. Try again later.")
    email = body.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(400, "Enter a valid email address.")
    if db.q1("SELECT 1 FROM users WHERE email=?", (email,)):
        raise HTTPException(409, "An account with this email already exists. Sign in instead.")
    uid = db.new_id("usr")
    t = db.now()
    with db.tx() as c:
        c.execute("INSERT INTO users(id,email,name,password_hash,created_at) VALUES (?,?,?,?,?)",
                  (uid, email, body.name.strip(), hash_password(body.password), t))
        if body.invite_token:
            firm_id = _consume_invite(c, body.invite_token, uid, email)
        else:
            firm_id = db.new_id("frm")
            fname = (body.firm_name or "").strip() or f"{body.name.strip()} (solo practice)"
            c.execute("INSERT INTO firms(id,name,created_by,created_at) VALUES (?,?,?,?)", (firm_id, fname, uid, t))
            c.execute("INSERT INTO memberships(firm_id,user_id,role,created_at) VALUES (?,?,?,?)", (firm_id, uid, "owner", t))
        db.audit(uid, firm_id, "auth.signup", uid, "ok")
    _signups[ip].append(now)  # count only accounts actually created
    token, csrf = create_session(uid)
    _set_cookie(response, token)
    return {**me_payload(uid), "csrf_token": csrf}


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response):
    key = f"{request.client.host if request.client else '-'}|{body.email.lower()}"
    now = time.time()
    _failures[key] = [x for x in _failures[key] if now - x < 600]
    if len(_failures[key]) >= 8:
        raise HTTPException(429, "Too many failed sign-in attempts. Try again in a few minutes.")
    u = db.q1("SELECT id, password_hash FROM users WHERE email=?", (body.email.strip().lower(),))
    if u is None or not verify_password(body.password, u["password_hash"]):
        _failures[key].append(now)
        db.audit(None, None, "auth.login", body.email.strip().lower()[:80], "denied")
        raise HTTPException(401, "Email or password is incorrect.")
    _failures.pop(key, None)
    token, csrf = create_session(u["id"])
    _set_cookie(response, token)
    return {**me_payload(u["id"]), "csrf_token": csrf}


@router.post("/auth/logout")
def logout(response: Response, pd_session: str | None = Cookie(default=None), user: CurrentUser = Depends(current_user)):
    delete_session(pd_session)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/auth/me")
def me(user: CurrentUser = Depends(current_user)):
    return {**me_payload(user.id), "csrf_token": user.csrf_token}


@router.get("/invites/{token}")
def invite_info(token: str):
    inv = db.q1("SELECT i.email, i.role, i.expires_at, i.accepted_at, f.name AS firm_name, w.name AS workspace_name FROM invites i "
                "JOIN firms f ON f.id=i.firm_id LEFT JOIN workspaces w ON w.id=i.workspace_id WHERE i.token_hash=?", (token_hash(token),))
    if inv is None or inv["accepted_at"] or inv["expires_at"] < db.now():
        raise HTTPException(404, "Invite is invalid, expired or already used.")
    return {"email": inv["email"], "role": inv["role"], "firm_name": inv["firm_name"], "workspace_name": inv["workspace_name"]}


@router.post("/invites/accept")
def accept_invite(body: AcceptIn, user: CurrentUser = Depends(current_user)):
    with db.tx() as c:
        firm_id = _consume_invite(c, body.token, user.id, user.email)
    db.audit(user.id, firm_id, "invite.accept", firm_id, "ok")
    return me_payload(user.id)


def new_invite_token() -> str:
    return secrets.token_urlsafe(24)
