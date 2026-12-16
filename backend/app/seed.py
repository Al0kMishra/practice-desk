"""Demo seeding: two independent firms, client workspaces, assignments, fixture uploads.

Idempotent: does nothing if the demo owner already exists. Passwords come from
DEMO_PASSWORD; when it is unset a random password is generated and written to
DATA_DIR/demo_credentials.txt (never committed, never logged in full).

Firm A  Northstar Accounting LLP
  owner      asha@northstar.demo        all workspaces
  accountant ravi@northstar.demo        Juniper Transit, Meridian Venue Works
  accountant meena@northstar.demo       Cedar Fulfilment only (unassigned to Juniper -> denial demo)
  client     accounts@juniper.demo      Juniper Transit only (client user)
Firm B  Harbor Ledger Partners
  owner      ben@harbor.demo            OCR & Recovery Lab
"""
from __future__ import annotations

import logging
import secrets
from pathlib import Path

from . import db
from .config import get_settings
from .security import hash_password

log = logging.getLogger("seed")

FIRMS = [
    {
        "name": "Northstar Accounting LLP",
        "users": [("asha@northstar.demo", "Asha Rao", "owner"), ("ravi@northstar.demo", "Ravi Menon", "accountant"),
                  ("meena@northstar.demo", "Meena Iyer", "accountant"), ("accounts@juniper.demo", "Juniper Accounts Desk", "client")],
        "workspaces": {
            "Juniper Transit": {"folder": "01_Juniper_Transit", "assign": ["ravi@northstar.demo", "accounts@juniper.demo"]},
            "Meridian Venue Works": {"folder": "02_Meridian_Venue_Works", "assign": ["ravi@northstar.demo"]},
            "Cedar Fulfilment": {"folder": "03_Cedar_Fulfilment", "assign": ["meena@northstar.demo"]},
        },
    },
    {
        "name": "Harbor Ledger Partners",
        "users": [("ben@harbor.demo", "Ben Okafor", "owner")],
        "workspaces": {
            "OCR & Recovery Lab": {"folder": "04_OCR_And_Recovery", "files": ["01_text_invoice.pdf", "03_scanned_invoice.png"], "assign": []},
        },
    },
]


def demo_password() -> str:
    s = get_settings()
    if s.demo_password:
        return s.demo_password
    f = s.data_dir / "demo_credentials.txt"
    if f.exists():
        return f.read_text().split("password=")[-1].strip()
    pw = secrets.token_urlsafe(12)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("All demo users share this password (generated; set DEMO_PASSWORD to choose one)\npassword=" + pw + "\n")
    log.warning("DEMO_PASSWORD not set: generated one and wrote it to %s", f)
    return pw


def seed(upload_fixtures: bool = True) -> dict:
    from .api.workspaces import ingest
    s = get_settings()
    db.init_db()
    if db.q1("SELECT 1 FROM users WHERE email=?", ("asha@northstar.demo",)):
        return {"seeded": False}
    pw_hash = hash_password(demo_password())
    t = db.now()
    created = {}
    for firm in FIRMS:
        fid = db.new_id("frm")
        users = {}
        with db.tx() as c:
            owner_email = next(u[0] for u in firm["users"] if u[2] == "owner")
            for email, name, role in firm["users"]:
                uid = db.new_id("usr")
                users[email] = uid
                c.execute("INSERT INTO users(id,email,name,password_hash,created_at) VALUES (?,?,?,?,?)", (uid, email, name, pw_hash, t))
            c.execute("INSERT INTO firms(id,name,created_by,created_at) VALUES (?,?,?,?)", (fid, firm["name"], users[owner_email], t))
            for email, name, role in firm["users"]:
                c.execute("INSERT INTO memberships(firm_id,user_id,role,created_at) VALUES (?,?,?,?)", (fid, users[email], role, t))
            wss = {}
            for wname, spec in firm["workspaces"].items():
                wid = db.new_id("ws")
                wss[wname] = wid
                c.execute("INSERT INTO workspaces(id,firm_id,name,created_at) VALUES (?,?,?,?)", (wid, fid, wname, t))
                for email in spec["assign"]:
                    c.execute("INSERT INTO workspace_assignments(workspace_id,user_id,firm_id,assigned_by,created_at) VALUES (?,?,?,?,?)",
                              (wid, users[email], fid, users[owner_email], t))
        created[firm["name"]] = {"firm_id": fid, "workspaces": wss}
        if upload_fixtures:
            for wname, spec in firm["workspaces"].items():
                folder = s.fixtures_dir / spec["folder"]
                if not folder.is_dir():
                    log.warning("fixtures folder %s not found; skipping uploads", folder)
                    continue
                names = spec.get("files") or sorted(p.name for p in folder.iterdir() if p.suffix.lower() in (".pdf", ".png", ".jpg", ".jpeg"))
                for n in names:
                    p = Path(folder) / n
                    r = ingest(fid, wss[wname], users[owner_email], p.name, p.read_bytes())
                    log.info("seed upload %s/%s: %s", wname, n, r["status"])
    return {"seeded": True, "firms": created}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(seed())
