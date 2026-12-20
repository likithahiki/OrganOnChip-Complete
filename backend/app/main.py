"""FastAPI application entry point.

Run:  uvicorn app.main:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import html
import logging
import mimetypes
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

# Windows can map .js to text/plain in the registry; browsers then refuse to run the
# dashboard's module scripts and show a blank page. Register the correct types explicitly.
for _ext, _type in {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
                    ".svg": "image/svg+xml", ".woff2": "font/woff2", ".woff": "font/woff",
                    ".json": "application/json", ".map": "application/json"}.items():
    mimetypes.add_type(_type, _ext)

NOT_BUILT_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Dashboard not built</title>
<style>body{{font-family:Segoe UI,system-ui,sans-serif;max-width:720px;margin:60px auto;padding:0 20px;color:#1B1C1A;background:#FAF9F5}}
code,pre{{background:#EFEEEA;padding:2px 6px;border-radius:4px}}pre{{padding:12px}}a{{color:#0F5238}}</style></head><body>
<h1>Backend is running, but the dashboard has not been built</h1>
<p>Expected <code>{dist}</code>.</p>
<p>Easiest: close this backend and double-click <code>start.cmd</code> in the project folder. It builds the dashboard automatically.</p>
<p>Or build it by hand (a normal Command Prompt or PowerShell window), then reload this page:</p>
<pre>cd frontend
npm.cmd install
npm.cmd run build</pre>
<p>The API itself works: <a href="/docs">/docs</a> · <a href="/health">/health</a> · <a href="/ready">/ready</a></p>
</body></html>"""

from app import __version__
from app.api.auth_routes import auth_api
from app.api.deps import AuthFailure, authenticate_request, get_auth_service, is_public
from app.api.event_log_routes import event_log_api
from app.api.ml_routes import ml
from app.api.routes import api, router
from app.api.simulation_routes import simulation_api
from app.config.settings import Settings, get_settings
from app.container import Container
from app.logging_setup import configure_logging, correlation_id

log = logging.getLogger("ooc.main")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        container = Container(settings)
        container.startup()
        app.state.container = container
        log.info("backend ready", extra={"component": "main"})
        try:
            yield
        finally:
            container.shutdown()

    app = FastAPI(title="Organ-on-Chip System API", version=__version__, lifespan=lifespan,
                  description="Sensor-driven, AI-assisted microfluidic monitoring and control prototype. "
                              "Simulated data are always labelled. Not a medical or clinically validated device.")
    # Session gate for /api/v1 (Requirements 1.8, 3.5, 3.6, 6.2, 6.3). Registered first so it
    # sits inside CORS and the correlation-id middleware: its 401/403 replies still carry
    # CORS and X-Request-ID headers, and CORS preflights never reach it.
    @app.middleware("http")
    async def session_gate(request: Request, call_next):
        path = request.url.path
        if (path == "/api/v1" or path.startswith("/api/v1/")) and request.method != "OPTIONS" \
                and not is_public(request.method, path):
            try:
                request.state.principal = await run_in_threadpool(
                    authenticate_request, request, request.app.state.container)
            except AuthFailure as exc:
                headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else None
                return JSONResponse({"detail": exc.detail}, status_code=exc.status, headers=headers)
        return await call_next(request)

    origins = settings.cors_origin_list
    # Cookies cross-origin (Vite dev server) need credentials; never combined with "*".
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials="*" not in origins,
                       allow_methods=["*"], allow_headers=["*"])

    @app.middleware("http")
    async def correlation(request: Request, call_next):
        cid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        token = correlation_id.set(cid[:64])
        try:
            response = await call_next(request)
        except Exception:
            log.exception("unhandled error", extra={"component": "api"})
            response = JSONResponse({"detail": "internal server error", "request_id": cid}, status_code=500)
        finally:
            correlation_id.reset(token)
        response.headers["X-Request-ID"] = cid
        return response

    app.include_router(router)
    app.include_router(auth_api)
    app.include_router(api)
    # After `api` so the public GET /simulation/scenario matches before /simulation/{sim_id}.
    app.include_router(simulation_api)
    app.include_router(event_log_api)
    app.include_router(ml)

    dist = Path(settings.frontend_dist)

    # Registered unconditionally and checked per request, so building the dashboard while the
    # backend is already running works without a restart.
    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path == "api" or path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        index = dist / "index.html"
        if not index.is_file():
            return HTMLResponse(NOT_BUILT_PAGE.format(dist=html.escape(str(dist))), status_code=503)
        if path:
            root = dist.resolve()
            candidate = (dist / path).resolve()
            if candidate.is_file() and root in candidate.parents:
                cache = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
                return FileResponse(candidate, headers={"Cache-Control": cache})
            if path.startswith("assets/"):
                return JSONResponse({"detail": "Not Found"}, status_code=404)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
