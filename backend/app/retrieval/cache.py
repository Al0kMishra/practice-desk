"""Repeat-query reuse: cache of the assembled, cited answer.

What is reused: retrieval + evidence assembly + answer composition for a question.
Key  = sha256(firm_id, workspace_id, normalised question, document scope,
              workspace index_generation, answerer version, LLM provider/model)
Scope: rows also store firm_id/workspace_id and lookups filter on them, so an entry
       can never be served to another workspace even on a hash collision.
Invalidation: index_generation is bumped in the same transaction that makes a
       document searchable (or removes one), so every older entry stops matching;
       those rows are purged on the next write. A changed filter (scope) or model
       changes the key. TTL (CACHE_TTL_S) and a per-workspace entry cap bound size.
Bypass: callers can send no_cache=true; the response says hit / miss / bypass.
"""
from __future__ import annotations

import hashlib
import json
import re

from .. import db
from ..config import get_settings


def normalise(question: str) -> str:
    return re.sub(r"\s+", " ", question.strip().lower()).rstrip("?.! ")


def cache_key(firm_id: str, workspace_id: str, question: str, scope_doc: str | None, generation: int, answerer: str) -> str:
    s = get_settings()
    raw = json.dumps([firm_id, workspace_id, normalise(question), scope_doc or "*", generation, answerer,
                      s.llm_provider, s.llm_model], separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def current_generation(workspace_id: str) -> int:
    r = db.q1("SELECT index_generation FROM workspaces WHERE id=?", (workspace_id,))
    return r["index_generation"] if r else -1


def get(key: str, firm_id: str, workspace_id: str) -> dict | None:
    r = db.q1("SELECT payload, created_at, hits, generation FROM query_cache WHERE cache_key=? AND firm_id=? AND workspace_id=? AND expires_at > ?",
              (key, firm_id, workspace_id, db.now()))
    if r is None:
        return None
    db.conn().execute("UPDATE query_cache SET hits = hits + 1 WHERE cache_key=?", (key,))
    payload = json.loads(r["payload"])
    payload["_cache_meta"] = {"created_at": r["created_at"], "hits": r["hits"] + 1, "generation": r["generation"]}
    return payload


def put(key: str, firm_id: str, workspace_id: str, generation: int, payload: dict) -> None:
    s = get_settings()
    t = db.now()
    with db.tx() as c:
        c.execute("DELETE FROM query_cache WHERE workspace_id=? AND (generation < ? OR expires_at <= ?)", (workspace_id, generation, t))
        c.execute("INSERT OR REPLACE INTO query_cache(cache_key,firm_id,workspace_id,generation,payload,created_at,expires_at,hits) "
                  "VALUES (?,?,?,?,?,?,?,0)", (key, firm_id, workspace_id, generation, json.dumps(payload), t, t + s.cache_ttl_s))
        c.execute("DELETE FROM query_cache WHERE workspace_id=? AND cache_key NOT IN (SELECT cache_key FROM query_cache "
                  "WHERE workspace_id=? ORDER BY created_at DESC LIMIT ?)", (workspace_id, workspace_id, s.cache_max_entries_per_workspace))


def stats(workspace_id: str) -> dict:
    r = db.q1("SELECT COUNT(*) AS n, COALESCE(SUM(hits),0) AS hits FROM query_cache WHERE workspace_id=?", (workspace_id,))
    return {"entries": r["n"], "total_hits": r["hits"]}
