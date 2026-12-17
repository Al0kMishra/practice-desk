"""Test harness: an isolated data dir per test session, and a synchronous job runner."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="pd-test-")
os.environ.update({
    "DATA_DIR": _TMP, "SEED_DEMO": "0", "EMBEDDED_WORKER": "0", "RETRY_BASE_DELAY_S": "0", "DEMO_FAULTS": "1",
    "COOKIE_SECURE": "0", "LLM_PROVIDER": "none", "JOB_LEASE_S": "300", "SIGNUP_PER_IP_PER_HOUR": "100000",
})

from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.config import reset_settings  # noqa: E402

reset_settings()
from app.main import create_app  # noqa: E402
from app.jobs import queue  # noqa: E402
from app.jobs.worker import process  # noqa: E402

_app = create_app()


class Api:
    """A logged-in browser session (cookie + CSRF header)."""

    def __init__(self):
        self.c = TestClient(_app)
        self.csrf = None
        self.me = None

    def _h(self):
        return {"X-CSRF-Token": self.csrf} if self.csrf else {}

    def signup(self, email, firm_name=None, name="Test User", password="correct-horse-battery", invite_token=None):
        r = self.c.post("/api/auth/signup", json={"name": name, "email": email, "password": password,
                                                  "firm_name": firm_name, "invite_token": invite_token})
        assert r.status_code == 200, r.text
        self.me = r.json()
        self.csrf = self.me["csrf_token"]
        return self.me

    def get(self, path, **kw):
        return self.c.get(path, **kw)

    def post(self, path, json=None, **kw):
        return self.c.post(path, json=json or {}, headers=self._h(), **kw)

    def delete(self, path):
        return self.c.delete(path, headers=self._h())

    def upload(self, ws, files, simulate="none"):
        r = self.c.post(f"/api/workspaces/{ws}/documents", files=[("files", f) for f in files],
                        data={"simulate": simulate}, headers=self._h())
        assert r.status_code == 202, r.text
        return r.json()["results"]

    def ask(self, ws, question, document_id=None, no_cache=False):
        r = self.post(f"/api/workspaces/{ws}/ask", {"question": question, "document_id": document_id, "no_cache": no_cache})
        assert r.status_code == 200, r.text
        return r.json()

    @property
    def firm_id(self):
        return self.me["firms"][0]["id"]

    def new_workspace(self, name):
        r = self.post(f"/api/firms/{self.firm_id}/workspaces", {"name": name})
        assert r.status_code == 200, r.text
        return r.json()["id"]


def drain(max_jobs: int = 200) -> list[str]:
    """Run queued jobs synchronously until none is claimable (retry delay is 0 in tests)."""
    outcomes = []
    for _ in range(max_jobs):
        job = queue.claim("test-worker")
        if job is None:
            break
        outcomes.append(process(job, "test-worker"))
    return outcomes


_counter = [0]


def unique_email(prefix="user"):
    _counter[0] += 1
    return f"{prefix}{_counter[0]}@example.test"


@pytest.fixture
def owner():
    a = Api()
    a.signup(unique_email("owner"), firm_name=f"Firm {_counter[0]}")
    return a


@pytest.fixture
def fixtures_dir():
    return ROOT.parent / "fixtures"
