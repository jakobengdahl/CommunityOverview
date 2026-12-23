"""System and operability endpoints for the api_host application.

Favicon/redirect helpers, liveness/readiness/startup diagnostics, the root
redirect, logout handling, and the API info endpoint.
"""

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict

from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi import Path as FastAPIPath

from backend.config.config_loader import (
    get_branding,
    get_branding_asset,
    get_presentation,
)
from backend.config.theme import ASSET_MEDIA_TYPES

from .middleware import render_signin_page
from .session_auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    credentials_valid,
    is_safe_next_path,
    mint_session_cookie,
    request_has_valid_session,
)

from backend.llm.llm_providers import get_llm_availability
from backend.observability.health_probes import (
    check_deep,
    check_secret_store,
    check_storage,
)

from .config import AppConfig
from .diagnostics import PUBLIC_READINESS_PATH, PUBLIC_STARTUP_DIAGNOSTICS_PATH

logger = logging.getLogger(__name__)


# Standalone logged-out page HTML (shared between /logged-out and the
# 401 response in Basic Auth mode).
LOGGED_OUT_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Logged out</title>
  <link rel="icon" href="/favicon.svg" />
  <style>
    :root { color-scheme: dark; }
    html, body {
      margin: 0;
      padding: 0;
      height: 100%;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
        Helvetica, Arial, sans-serif;
      background: #121212;
      color: #eaeaea;
    }
    body {
      display: flex;
      align-items: center;
      justify-content: center;
    }
    .logged-out-card {
      background: rgba(26, 26, 26, 0.95);
      border: 1px solid #333;
      border-radius: 12px;
      box-shadow: 0 8px 32px rgba(0, 0, 0, 0.5);
      padding: 32px 40px;
      max-width: 420px;
      text-align: center;
    }
    .logged-out-card h1 {
      margin: 0 0 12px 0;
      font-size: 1.4rem;
      font-weight: 600;
      color: #fff;
    }
    .logged-out-card p {
      margin: 0 0 20px 0;
      color: #bbb;
      font-size: 0.95rem;
      line-height: 1.5;
    }
    .logged-out-card a {
      display: inline-block;
      padding: 10px 18px;
      background: #646cff;
      color: #fff;
      text-decoration: none;
      border-radius: 8px;
      font-size: 0.9rem;
      font-weight: 500;
      transition: background 0.15s;
    }
    .logged-out-card a:hover {
      background: #535bf2;
    }
  </style>
</head>
<body>
  <div class="logged-out-card">
    <h1>You have been logged out</h1>
    <p>Your session has ended. You can return to the application using the link below.</p>
    <a href="/">Back to start</a>
  </div>
</body>
</html>
"""


def register_system_routes(
    app: FastAPI,
    config: AppConfig,
    graph_storage,
    chat_service,
    federation_summary: Dict[str, Any],
    federation_manager,
) -> None:
    """Register favicon/redirect, health/readiness, root, logout and info routes."""

    # Serve favicon/graph-icon from web static path to prevent 404 noise
    _favicon_path = Path(config.web_static_path) / "graph-icon.svg"
    _manifest_path = Path(config.web_static_path) / "manifest.webmanifest"

    def _branding_file(kind: str) -> Response:
        """The configured logo or favicon, served so it cannot run as a page."""
        path = get_branding_asset(kind)
        if not path:
            return Response(status_code=404)
        return FileResponse(
            path,
            media_type=ASSET_MEDIA_TYPES[path.rsplit(".", 1)[-1]],
            headers={
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/graph-icon.svg")
    @app.get("/favicon.svg")
    @app.get("/favicon.ico")
    @app.get("/favicon.png")
    async def favicon():
        if get_branding_asset("favicon"):
            return _branding_file("favicon")
        if _favicon_path.exists():
            return FileResponse(str(_favicon_path), media_type="image/svg+xml")
        return JSONResponse(status_code=204, content=None)

    @app.get("/branding/logo")
    async def branding_logo():
        return _branding_file("logo")

    @app.get("/branding/favicon")
    async def branding_favicon():
        return _branding_file("favicon")

    # The built index.html links the manifest relative to /web/ (vite base
    # './'), so the branded copy must answer there, ahead of the static mount.
    @app.get("/web/manifest.webmanifest")
    async def web_manifest():
        """The web app manifest under the installation's name; icons live under /web."""
        try:
            manifest = json.loads(_manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return Response(status_code=404)
        name = get_branding().get("name")
        if name:
            manifest["name"] = manifest["short_name"] = name
        surface = get_presentation()["theme"].get("surface_app")
        if surface:
            manifest["background_color"] = manifest["theme_color"] = surface
        for icon in manifest.get("icons", []):
            icon["src"] = "/web/" + icon["src"].lstrip("/")
        return JSONResponse(manifest, media_type="application/manifest+json")

    @app.get("/collect/{short_name}")
    @app.get("/collect/{short_name}/")
    async def collect_redirect(
        short_name: str = FastAPIPath(
            ..., pattern=r"^[a-z0-9][a-z0-9-]{0,98}[a-z0-9]$|^[a-z0-9]$"
        ),
    ) -> RedirectResponse:
        """Redirect collect kiosk URL to the web app in collect mode."""
        from urllib.parse import quote

        return RedirectResponse(
            url=f"/web/?collect={quote(short_name, safe='')}", status_code=302
        )

    @app.get("/collect")
    async def collect_root_redirect() -> RedirectResponse:
        """Redirect bare collect URL to web app."""
        return RedirectResponse(url="/web/", status_code=302)

    @app.get("/health")
    async def health_check() -> Dict[str, Any]:
        """Liveness endpoint that confirms the host process is serving requests."""
        return {
            "status": "healthy",
            "kind": "liveness",
            "graph_nodes": len(graph_storage.nodes),
            "graph_edges": len(graph_storage.edges),
            "readiness_endpoint": PUBLIC_READINESS_PATH,
        }

    @app.get(PUBLIC_READINESS_PATH)
    async def readiness_check() -> Dict[str, Any]:
        """Readiness endpoint with safe startup and dependency diagnostics."""
        return {
            "status": app.state.startup_diagnostics["status"],
            "kind": "readiness",
            "checks": app.state.startup_diagnostics["checks"],
            "warnings": app.state.startup_diagnostics["warnings"],
            "startup_diagnostics_endpoint": PUBLIC_STARTUP_DIAGNOSTICS_PATH,
        }

    @app.get(PUBLIC_STARTUP_DIAGNOSTICS_PATH)
    async def startup_diagnostics() -> Dict[str, Any]:
        """Structured startup diagnostics safe for public operability introspection."""
        return app.state.startup_diagnostics

    @app.get("/readyz")
    async def readyz() -> Dict[str, Any]:
        """Alias of /ready — matches the hc-02 contract's endpoint_pattern."""
        return await readiness_check()

    _HEALTHZ_CACHE_SECONDS = 5.0

    async def _cached_probe(cache: Dict[str, Any], compute: Any) -> Dict[str, Any]:
        """Re-run `compute` at most once per `_HEALTHZ_CACHE_SECONDS`.

        The /healthz/* probes are unauthenticated by design (hc-02/03/07/13
        contract) but do real work — a graph scan, a storage round-trip, a
        Secret Manager call. Without this, a request loop against any of them
        turns cheap probing into repeated expensive/billed backend calls.

        `compute` runs via asyncio.to_thread: check_secret_store makes a real
        synchronous network call to Secret Manager, and running that directly
        on the event loop would stall every other request this process is
        serving for as long as that call takes.
        """
        now = time.monotonic()
        if now - cache["checked_at"] >= _HEALTHZ_CACHE_SECONDS:
            cache["result"] = await asyncio.to_thread(compute)
            cache["checked_at"] = now
        return cache["result"]

    _healthz_deep_cache: Dict[str, Any] = {"result": None, "checked_at": 0.0}
    _healthz_storage_cache: Dict[str, Any] = {"result": None, "checked_at": 0.0}
    _healthz_secrets_cache: Dict[str, Any] = {"result": None, "checked_at": 0.0}

    @app.get("/healthz/deep")
    async def healthz_deep() -> JSONResponse:
        """hc-03: live end-to-end smoke check (config, graph storage, LLM key)."""
        result = await _cached_probe(
            _healthz_deep_cache,
            lambda: check_deep(
                config=config,
                graph_storage=graph_storage,
                federation_summary=federation_summary,
                federation_manager=federation_manager,
                agent_registry=app.state.agent_registry,
            ),
        )
        status_code = 200 if result["status"] == "ok" else 503
        return JSONResponse(status_code=status_code, content=result)

    @app.get("/healthz/storage")
    async def healthz_storage() -> JSONResponse:
        """hc-07: real write+read+delete probe against the graph storage backend."""
        result = await _cached_probe(
            _healthz_storage_cache, lambda: check_storage(graph_storage)
        )
        status_code = 200 if result["status"] == "ok" else 503
        return JSONResponse(status_code=status_code, content=result)

    @app.get("/healthz/secrets")
    async def healthz_secrets() -> JSONResponse:
        """hc-13: confirms Secret Manager is reachable for the configured secret."""
        result = await _cached_probe(
            _healthz_secrets_cache,
            lambda: check_secret_store(
                os.environ.get("SECRET_STORE_HEALTH_CHECK_SECRET_ID")
            ),
        )
        status_code = 200 if result["status"] in {"ok", "skipped"} else 503
        return JSONResponse(status_code=status_code, content=result)

    @app.get("/")
    async def root(request: Request) -> RedirectResponse:
        """Redirect root to the web application, preserving any query string.

        Deep links like ``/?session=<id>`` rely on the query surviving this
        redirect: dropping it makes the SPA mint its own session instead of
        joining the linked one.
        """
        query = request.url.query
        target = f"/web/?{query}" if query else "/web/"
        return RedirectResponse(url=target, status_code=302)

    # Logout endpoint - cloud-agnostic.
    # If LOGOUT_REDIRECT_URL is set, redirect there (e.g. an IAP / OAuth
    # proxy sign-out URL). Otherwise, choose a sensible default:
    #   - mcp_basic_auth mode (IAP): clear IAP cookie via GCP endpoint
    #   - auth_enabled mode (Basic Auth): return 401 to clear browser cache
    #   - no auth: simple redirect to local logged-out page
    # This endpoint is exempt from auth middleware so it never loops.
    logout_redirect_url_env = os.environ.get("LOGOUT_REDIRECT_URL")

    @app.get("/auth/login")
    async def auth_login_page(next_path: str = Query("/web/", alias="next")):
        """The sign-in form, for a user who opts in from an unguarded page."""
        target = next_path if is_safe_next_path(next_path) else "/web/"
        return HTMLResponse(
            content=render_signin_page(next_path=target),
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/auth/login")
    async def auth_login(
        request: Request,
        username: str = Form(""),
        password: str = Form(""),
        next_path: str = Form("/web/", alias="next"),
    ):
        """Validate credentials and set a signed session cookie.

        This is the browser-independent login path: it does not rely on the
        native HTTP Basic dialog, which some browsers never surface.
        """
        target = next_path if is_safe_next_path(next_path) else "/web/"
        if not credentials_valid(config, username, password):
            return HTMLResponse(
                content=render_signin_page(
                    next_path=target, error="Invalid username or password."
                ),
                status_code=401,
                headers={"Cache-Control": "no-store"},
            )
        token = mint_session_cookie(config)
        if token is None:
            return HTMLResponse(
                content=render_signin_page(
                    next_path=target,
                    error="Login is unavailable on this instance.",
                ),
                status_code=500,
                headers={"Cache-Control": "no-store"},
            )
        # Only mark the cookie Secure when the request actually arrived over
        # HTTPS (directly or via the ingress' X-Forwarded-Proto), so it still
        # works for local HTTP development.
        forwarded_proto = (
            request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
        )
        secure = request.url.scheme == "https" or forwarded_proto == "https"
        response = RedirectResponse(url=target, status_code=303)
        response.set_cookie(
            SESSION_COOKIE_NAME,
            token,
            max_age=SESSION_TTL_SECONDS,
            httponly=True,
            secure=secure,
            samesite="lax",
            path="/",
        )
        return response

    def _clear_session_cookie(response, request: Request) -> None:
        """Expire the session cookie, matching the attributes it was set with.

        The cookie is set Secure over HTTPS; a deletion cookie must carry the
        same path/secure/samesite so the browser reliably drops it.
        """
        forwarded_proto = (
            request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
        )
        secure = request.url.scheme == "https" or forwarded_proto == "https"
        response.delete_cookie(
            SESSION_COOKIE_NAME,
            path="/",
            secure=secure,
            httponly=True,
            samesite="lax",
        )

    @app.get("/auth/logout")
    async def logout(request: Request):
        """Log the user out, clearing auth state appropriately."""
        if logout_redirect_url_env:
            response = RedirectResponse(url=logout_redirect_url_env, status_code=302)
            _clear_session_cookie(response, request)
            return response

        if config.mcp_basic_auth and not config.auth_enabled:
            # Behind GCP IAP – the only way to clear the IAP session cookie
            # is via the GCP-provided endpoint.
            response = RedirectResponse(
                url="/_gcp_iap/clear_login_cookie", status_code=302
            )
            _clear_session_cookie(response, request)
            return response

        # Session-cookie users: clearing the cookie is a real logout, so avoid
        # the Basic-credential flush below — that 401 would otherwise re-open the
        # native credential dialog the user just logged out of.
        if request_has_valid_session(request, config):
            response = RedirectResponse(url="/logged-out", status_code=302)
            _clear_session_cookie(response, request)
            return response

        if config.auth_enabled:
            # Basic Auth – the browser caches credentials and resends them
            # automatically. Returning 401 forces the browser to drop its
            # cached credentials. The response body is the logged-out page
            # so the user sees it after dismissing the browser auth dialog
            # (or immediately in programmatic clients).
            response = HTMLResponse(
                content=LOGGED_OUT_HTML,
                status_code=401,
                headers={
                    "WWW-Authenticate": 'Basic realm="Logged out"',
                    "Cache-Control": "no-store",
                },
            )
            _clear_session_cookie(response, request)
            return response

        response = RedirectResponse(url="/logged-out", status_code=302)
        _clear_session_cookie(response, request)
        return response

    # Fallback logged-out page, used when no external auth layer is present.
    # Must not require auth — this page is where users land after logout.
    @app.get("/logged-out")
    async def logged_out():
        """Simple standalone page shown after logout."""
        return HTMLResponse(
            content=LOGGED_OUT_HTML, headers={"Cache-Control": "no-store"}
        )

    @app.get("/info")
    async def info() -> Dict[str, Any]:
        """API information endpoint."""
        llm = get_llm_availability()
        return {
            "name": "Community Knowledge Graph",
            "version": "1.0.0",
            "config_profile": config.config_profile,
            "endpoints": {
                "api": config.api_prefix,
                "ui": "/ui",
                "mcp": "/mcp",
                "web": "/web",
                "widget": "/widget",
                "health": "/health",
                "ready": PUBLIC_READINESS_PATH,
                "startup_diagnostics": PUBLIC_STARTUP_DIAGNOSTICS_PATH,
            },
            "graph_stats": {
                "nodes": len(graph_storage.nodes),
                "edges": len(graph_storage.edges),
            },
            "llm_provider": chat_service.provider_type,
            "llm_available": llm["available"],
            "operability": {
                "startup_status": app.state.startup_diagnostics["status"],
                "warnings": app.state.startup_diagnostics["warnings"],
                "capabilities": app.state.startup_diagnostics["capabilities"],
                "config_context": app.state.startup_diagnostics["config_context"],
            },
            "federation": {
                **federation_summary,
                "runtime": federation_manager.get_status(),
            },
        }
