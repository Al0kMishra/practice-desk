"""Minimal Practice Desk API client (stdlib only). Each instance is a separate
session (own cookie jar), which is how the evaluation simulates separate users."""
from __future__ import annotations

import http.cookiejar
import json
import mimetypes
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path


class ApiError(Exception):
    def __init__(self, status: int, body):
        super().__init__(f"HTTP {status}: {body}")
        self.status = status
        self.body = body


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.csrf = None
        self.me = None

    def _req(self, method: str, path: str, body=None, headers=None, raw=False):
        h = dict(headers or {})
        data = None
        if body is not None and not isinstance(body, bytes):
            data = json.dumps(body).encode()
            h["content-type"] = "application/json"
        elif isinstance(body, bytes):
            data = body
        if self.csrf and method not in ("GET", "HEAD"):
            h["x-csrf-token"] = self.csrf
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with self.opener.open(req, timeout=120) as r:
                content = r.read()
                if raw:
                    return r.status, dict(r.headers), content
                return json.loads(content) if content else None
        except urllib.error.HTTPError as e:
            txt = e.read().decode(errors="replace")
            try:
                txt = json.loads(txt)
            except Exception:
                pass
            raise ApiError(e.code, txt) from None

    def get(self, path, raw=False):
        return self._req("GET", path, raw=raw)

    def post(self, path, body=None):
        return self._req("POST", path, body if body is not None else {})

    def delete(self, path):
        return self._req("DELETE", path)

    def login(self, email: str, password: str):
        r = self.post("/api/auth/login", {"email": email, "password": password})
        self.csrf = r["csrf_token"]
        self.me = r
        return r

    def signup(self, name, email, password, firm_name=None, invite_token=None):
        r = self.post("/api/auth/signup", {"name": name, "email": email, "password": password, "firm_name": firm_name,
                                           "invite_token": invite_token})
        self.csrf = r["csrf_token"]
        self.me = r
        return r

    def workspace_id(self, name: str) -> str:
        me = self.get("/api/auth/me")
        for f in me["firms"]:
            for w in f["workspaces"]:
                if w["name"] == name:
                    return w["id"]
        raise KeyError(name)

    def upload(self, workspace_id: str, files: list[tuple[str, bytes]], simulate: str = "none"):
        boundary = uuid.uuid4().hex
        parts = []
        for name, data in files:
            ct = mimetypes.guess_type(name)[0] or "application/octet-stream"
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\nContent-Type: {ct}\r\n\r\n'.encode() + data + b"\r\n")
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="simulate"\r\n\r\n{simulate}\r\n'.encode())
        body = b"".join(parts) + f"--{boundary}--\r\n".encode()
        return self._req("POST", f"/api/workspaces/{workspace_id}/documents", body,
                         {"content-type": f"multipart/form-data; boundary={boundary}"})

    def upload_paths(self, workspace_id: str, paths: list[Path], simulate: str = "none"):
        return self.upload(workspace_id, [(Path(p).name, Path(p).read_bytes()) for p in paths], simulate)

    def ask(self, workspace_id: str, question: str, document_id: str | None = None, no_cache: bool = False):
        return self.post(f"/api/workspaces/{workspace_id}/ask", {"question": question, "document_id": document_id, "no_cache": no_cache})

    def wait_documents(self, workspace_id: str, ids: list[str], timeout: float = 300, until=("ready", "failed")) -> dict:
        t0 = time.time()
        seen_status: dict[str, list[str]] = {i: [] for i in ids}
        while time.time() - t0 < timeout:
            docs = {d["id"]: d for d in self.get(f"/api/workspaces/{workspace_id}/documents")}
            for i in ids:
                st = docs[i]["status"]
                if not seen_status[i] or seen_status[i][-1] != st:
                    seen_status[i].append(st)
            if all(docs[i]["status"] in until for i in ids):
                return {"docs": {i: docs[i] for i in ids}, "transitions": seen_status}
            time.sleep(0.3)
        raise TimeoutError(f"documents not done: {[(i, docs[i]['status']) for i in ids]}")
