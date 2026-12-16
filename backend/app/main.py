"""FastAPI application factory: API routes, security headers, SPA static files."""
from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import db
from .api import auth, firms, workspaces
from .config import get_settings

log = logging.getLogger("app")
FRONTEND_DIST = Path(os.environ.get("FRONTEND_DIST", Path(__file__).resolve().parents[2] / "frontend" / "dist"))

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
                               "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def create_app() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    app = FastAPI(title="Practice Desk API", version="1.0.0", docs_url="/api/docs", openapi_url="/api/openapi.json")
    state: dict = {}

    @app.middleware("http")
    async def headers(request: Request, call_next):
        resp = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            resp.headers.setdefault(k, v)
        if request.url.path.startswith("/api/") and "cache-control" not in resp.headers:
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("unhandled error on %s", request.url.path)
        return JSONResponse({"detail": "Internal error. The request was not completed."}, status_code=500)

    app.include_router(auth.router)
    app.include_router(firms.router)
    app.include_router(workspaces.router)

    @app.get("/api/health")
    def health():
        s = get_settings()
        from .jobs.queue import queue_stats
        from .retrieval import llm
        from .extraction.sources import _rapid_engine
        return {"ok": True, "ocr_primary": shutil.which("tesseract") is not None,
                "ocr_secondary": bool(s.secondary_ocr and _rapid_engine() is not None),
                "llm_enabled": llm.enabled(), "embedded_worker": s.embedded_worker,
                "queue": {k: v for k, v in queue_stats().items() if k != "backlog_by_firm"}}

    @app.on_event("startup")
    def startup():
        s = get_settings()
        db.init_db()
        if s.seed_demo:
            from .seed import seed
            try:
                log.info("seed: %s", seed())
            except Exception:
                log.exception("demo seeding failed")
        if s.embedded_worker:
            from .jobs.worker import WorkerPool
            state["pool"] = WorkerPool().start()
            log.info("embedded worker pool started (%s threads)", state["pool"].n)

    @app.on_event("shutdown")
    def shutdown():
        if "pool" in state:
            state["pool"].shutdown()

    if FRONTEND_DIST.is_dir():
        assets = FRONTEND_DIST / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            if path.startswith("api/"):
                raise StarletteHTTPException(404)
            f = (FRONTEND_DIST / path).resolve()
            if path and f.is_file() and FRONTEND_DIST.resolve() in f.parents:
                return FileResponse(f)
            return FileResponse(FRONTEND_DIST / "index.html", headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
