"""Auth and CORS middleware wiring for the api_host application."""

import base64
import html
import json
import logging
import re
import secrets
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.config.config_loader import get_branding
from backend.federation.publish import FEDERATION_GRAPH_PATH
from backend.runtime.extensions import RuntimeExtensions, bind_runtime_extensions
from backend.runtime.request_context import (
    ACTOR_ID_HEADER,
    ACTOR_NAME_HEADER,
    ACTOR_TYPE_HEADER,
    AUTH_SOURCE_HEADER,
    clean_display_name,
)

from .config import AppConfig
from .diagnostics import PUBLIC_READINESS_PATH, PUBLIC_STARTUP_DIAGNOSTICS_PATH
from .discovery_routes import ARD_MANIFEST_PATH
from .gateway_assertion import (
    GATEWAY_ASSERTION_SCOPE_KEY,
    GATEWAY_IDENTITY_SCOPE_KEY,
    GatewayAssertionVerifier,
    UnknownKeyId,
)
from .session_auth import request_has_valid_session
from .tool_routes import SAFE_TOOLS


class RuntimeExtensionsMiddleware:
    """Keep the selected runtime bound through requests and streamed responses."""

    def __init__(self, app: ASGIApp, runtime_extensions: RuntimeExtensions):
        self.app = app
        self.runtime_extensions = runtime_extensions

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        with bind_runtime_extensions(self.runtime_extensions):
            await self.app(scope, receive, send)


logger = logging.getLogger(__name__)

_ACTOR_HEADERS = tuple(
    name.encode("latin-1")
    for name in (
        ACTOR_ID_HEADER,
        ACTOR_TYPE_HEADER,
        AUTH_SOURCE_HEADER,
        ACTOR_NAME_HEADER,
    )
)
# Scope key the auth middleware fills with the identity it authenticated.
AUTHENTICATED_ACTOR_SCOPE_KEY = "communityoverview.authenticated_actor"
AUTHENTICATED_PRINCIPAL_SCOPE_KEY = "communityoverview.authenticated_principal"


class ActorHeaderMiddleware:
    """Make the request actor headers carry the authenticated identity only.

    Inbound actor headers are kept only with ``trust_front_layer_actor``, set
    when a front layer overwrites them on every request; even then an inbound
    name is dropped unless the front layer also set the actor id. Must sit inside the
    auth middleware, which records the identity in the scope.
    """

    def __init__(self, app: ASGIApp, trust_front_layer_actor: bool = False):
        self.app = app
        self._trust_front_layer_actor = trust_front_layer_actor

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] in ("http", "websocket"):
            headers = list(scope.get("headers") or [])
            if not self._trust_front_layer_actor:
                headers = [h for h in headers if h[0].lower() not in _ACTOR_HEADERS]
            present = {name.lower() for name, _ in headers}
            identity = scope.get(AUTHENTICATED_ACTOR_SCOPE_KEY) or {}
            if _ACTOR_HEADERS[0] in present:
                # A front layer's actor keeps its own name, or none: the
                # authenticated identity's name is someone else's.
                present.add(_ACTOR_HEADERS[3])
            elif _ACTOR_HEADERS[3] in present:
                # A name without a front-layer actor id came from the client.
                headers = [h for h in headers if h[0].lower() != _ACTOR_HEADERS[3]]
                present.discard(_ACTOR_HEADERS[3])
            for name, value in zip(
                _ACTOR_HEADERS,
                (
                    identity.get("actor_id"),
                    "user",
                    identity.get("auth_source"),
                    clean_display_name(identity.get("display_name")),
                ),
            ):
                if identity.get("actor_id") and value and name not in present:
                    # request_context decodes header bytes as UTF-8.
                    headers.append((name, value.encode("utf-8")))
            scope["headers"] = headers
        await self.app(scope, receive, send)


# Sign-in page shown to browsers on an unauthenticated navigation. It carries a
# real credential form that POSTs to /auth/login and sets a session cookie, so
# the login flow works identically in every browser. No 401 sends
# WWW-Authenticate (see _unauthorized): that header would make the browser pop
# the native Basic dialog instead of rendering this form, and that dialog cannot
# drive the cookie login. __NEXT__ / __ERROR__ / __TITLE__ / __BRAND__ and the
# example-graph placeholders are substituted per request in a single pass.
_SIGNIN_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>__TITLE__</title>
  <link rel="icon" href="/favicon.svg" />
  <style>
    :root { color-scheme: dark; --page: #0b2422; --panel: #123230;
      --text: #ecf7f1; --muted: #b3cfc5; --border: #35635c;
      --input: #0e2a28; --accent: #ff6d8b; --accent-text: #2c0611; }
    * { box-sizing: border-box; }
    html, body { margin: 0; min-height: 100%; font-family: Arial, sans-serif;
      background: var(--page); color: var(--text); }
    body { min-height: 100vh; display: flex; }
    .example-graph { width: 50%; background: var(--page) __DARK_GRAPH__ center / cover no-repeat; }
    .auth-card { width: 50%; min-height: 100vh; display: flex; flex-direction: column;
      justify-content: center; padding: 48px clamp(32px, 8vw, 150px);
      background: var(--panel); border-radius: 40px 0 0 40px; }
    .auth-brand { display: flex; align-items: center; gap: 10px; margin: 0 0 20px;
      font-size: 1.1rem; font-weight: 600; }
    .auth-brand img { height: 32px; }
    .auth-card h1 { margin: 0 0 12px; font-size: 2.8rem; }
    .auth-card p { margin: 0 0 28px; color: var(--muted); line-height: 1.5; }
    .auth-form { display: flex; flex-direction: column; gap: 20px; }
    .auth-form label { display: flex; flex-direction: column; gap: 8px; font-weight: 600; }
    .auth-form input { min-height: 44px; padding: 10px 12px; border: 1px solid var(--border);
      border-radius: 12px; background: var(--input); color: var(--text); font: inherit; }
    .auth-form input:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
    .auth-form button { align-self: flex-start; min-height: 44px; padding: 10px 28px;
      border: 0; border-radius: 999px; background: var(--accent); color: var(--accent-text);
      font: inherit; font-weight: 700; cursor: pointer; }
    .auth-form button:focus-visible { outline: 2px solid var(--text); outline-offset: 3px; }
    .auth-card .auth-error { color: #ff8a8a; }
    @media (prefers-color-scheme: light) {
      :root { color-scheme: light; --page: #f3f8f5; --panel: #ffffff; --text: #123230;
        --muted: #365b54; --border: #6b8c83; --input: #f3f8f5; }
      .example-graph { background-image: __LIGHT_GRAPH__; }
      .auth-card .auth-error { color: #a21d32; }
    }
    @media (max-width: 700px) {
      .example-graph { display: none; }
      .auth-card { width: 100%; border-radius: 0; }
    }
  </style>
</head>
<body>
  <div class="example-graph" aria-hidden="true"></div>
  <main class="auth-card">
    __BRAND__
    <h1>Sign in required</h1>
    <p>This instance is protected. Enter your credentials to sign in.</p>
    __ERROR__
    <form class="auth-form" method="post" action="/auth/login">
      <input type="hidden" name="next" value="__NEXT__" />
      <label>Username
        <input type="text" name="username" autocomplete="username" autofocus />
      </label>
      <label>Password
        <input type="password" name="password" autocomplete="current-password" />
      </label>
      <button type="submit">Sign in</button>
    </form>
  </main>
</body>
</html>
"""


@lru_cache(maxsize=2)
def _signin_graph(theme: str) -> str:
    """Use the build's local illustration when available; the form stands alone."""
    packaged = Path(__file__).parent / "signin_assets" / f"{theme}.svg"
    local = (
        Path(__file__).resolve().parents[2]
        / "frontend/web/dist/signin"
        / f"{theme}.svg"
    )
    for path in (packaged, local):
        try:
            encoded = base64.b64encode(path.read_bytes()).decode("ascii")
            return f'url("data:image/svg+xml;base64,{encoded}")'
        except OSError:
            continue
    return "none"


def branding_markup(title: str) -> tuple:
    """The page title and brand block for the installation's name and logo.

    Without either configured, the title is ``title`` alone and the block empty.
    """
    branding = get_branding()
    name = html.escape(branding.get("name", ""))
    logo = (
        f'<img src="{branding["logo_url"]}" alt="" />' if "logo_url" in branding else ""
    )
    block = f'<div class="auth-brand">{logo}<span>{name}</span></div>'
    return (
        f"{title} · {name}" if name else title,
        block if name or logo else "",
    )


def render_signin_page(next_path: str = "/web/", error: str = "") -> str:
    """Render the sign-in page with a safe redirect target and optional error."""
    error_block = f'<p class="auth-error">{html.escape(error)}</p>' if error else ""
    title, brand = branding_markup("Sign in required")
    replacements = {
        "__NEXT__": html.escape(next_path, quote=True),
        "__ERROR__": error_block,
        "__TITLE__": title,
        "__BRAND__": brand,
        "__DARK_GRAPH__": _signin_graph("dark"),
        "__LIGHT_GRAPH__": _signin_graph("light"),
    }
    return re.sub(
        r"__NEXT__|__ERROR__|__TITLE__|__BRAND__|__DARK_GRAPH__|__LIGHT_GRAPH__",
        lambda match: replacements[match.group()],
        _SIGNIN_TEMPLATE,
    )


def _client_accepts_html(request: Request) -> bool:
    """True for a top-level browser navigation, which sends ``Accept: text/html``.

    API / fetch / MCP clients send ``Accept: */*`` or ``application/json`` and
    must keep receiving the JSON error body they parse; only browsers get the
    HTML sign-in page.
    """
    return "text/html" in request.headers.get("Accept", "")


def _requested_target(request: Request) -> str:
    """The path (with query) the user was trying to reach, for post-login return."""
    target = request.url.path
    if request.url.query:
        target = f"{target}?{request.url.query}"
    return target


def _unauthorized(request: Request, detail: str) -> Response:
    """Build a 401, negotiated by Accept, without ever sending WWW-Authenticate.

    Browser navigations (Accept: text/html) get the HTML sign-in form; everything
    else (API / fetch / MCP / curl, and browser subresources like the favicon,
    which send Accept: image/*) gets the JSON body. Neither carries a
    WWW-Authenticate header: it would make Chromium pop the native Basic dialog —
    on the main page OR on a subresource such as the favicon — and that dialog
    cannot drive the form/cookie login (it just hangs). Authentication now runs
    through /auth/login + the session cookie for humans, and programmatic clients
    send Authorization proactively, so the challenge header is unnecessary.
    """
    if _client_accepts_html(request):
        return HTMLResponse(
            content=render_signin_page(next_path=_requested_target(request)),
            status_code=401,
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(status_code=401, content={"detail": detail})


def compute_auth_active(config: AppConfig) -> bool:
    """Canonical condition for whether the auth middleware guards any endpoint.

    True when a password (Basic) or bearer token is configured together with an
    activation flag (auth_enabled or mcp_basic_auth). Used both to install the
    middleware and to gate unauthenticated tool execution.
    """
    return bool(
        (config.auth_password and (config.auth_enabled or config.mcp_basic_auth))
        or (config.auth_bearer_token and (config.auth_enabled or config.mcp_basic_auth))
    )


def _is_mcp_path(path: str) -> bool:
    return path == "/mcp" or path.startswith("/mcp/")


def _reject_duplicate_keys(pairs: list) -> dict:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate JSON key")
    return dict(pairs)


def _calls_only_read_tools(body: bytes) -> bool:
    """Whether a JSON-RPC body calls no tool outside ``SAFE_TOOLS``.

    Anything this cannot parse unambiguously (invalid JSON, duplicate keys a
    different parser might resolve otherwise, a non-object message) is False.
    """
    try:
        payload = json.loads(body, object_pairs_hook=_reject_duplicate_keys)
    except ValueError:
        return False
    messages = payload if isinstance(payload, list) else [payload]
    for message in messages:
        if not isinstance(message, dict):
            return False
        if message.get("method") == "tools/call":
            params = message.get("params")
            name = params.get("name") if isinstance(params, dict) else None
            if name not in SAFE_TOOLS:
                return False
    return True


async def _verify_gateway_assertion(
    verifier: GatewayAssertionVerifier, token: str
) -> dict | None:
    try:
        return verifier.verify(token)
    except UnknownKeyId:
        pass
    # A key rotation shows up as an unknown kid; refetch (rate-limited, off
    # the event loop) and try once more.
    if await run_in_threadpool(verifier.refresh):
        try:
            return verifier.verify(token)
        except UnknownKeyId:
            return None
    return None


def add_auth_middleware(
    app: FastAPI,
    config: AppConfig,
    *,
    discovery_mode: str = "off",
    gateway_verifier: GatewayAssertionVerifier | None = None,
) -> None:
    """Install the HTTP auth middleware when auth is active or gateway assertions are verified.

    Supports two schemes on all guarded endpoints:
      - Basic <base64(user:pass)>  — for browsers and MCP clients that support Basic
      - Bearer <token>             — for MCP clients / API consumers (AUTH_BEARER_TOKEN)

    Two activation modes:
      1. auth_enabled=True: auth on ALL endpoints (except /health, /info, etc.)
      2. mcp_basic_auth=True: auth ONLY on /mcp and /execute_tool endpoints

    ``discovery_mode`` is the validated ``discovery.mode``, fixed at app
    construction; anything but ``off`` lets exactly the ARD manifest through.

    With ``gateway_verifier``, ``/mcp`` and ``/mcp/*`` are decided first by the
    MCP OAuth gateway's user assertion (ADR 0017): a verified one authenticates
    as its subject, a failing one is 401, and a missing one is 401 with
    ``MCP_GATEWAY_REQUIRED=true``, otherwise anonymous on a core without its
    own auth and, where core auth is active, subject to core's credentials.
    There, only with ``MCP_GATEWAY_ANONYMOUS_WITH_CORE_AUTH=true`` does a call
    with no credential at all continue as anonymous, and then read-only: a
    ``tools/call`` outside ``SAFE_TOOLS`` (every write and attachment tool) is
    401. A wrong credential is 401 either way. Every other path keeps exactly
    the handling it has without the gateway.
    """
    core_auth_active = compute_auth_active(config)
    if not core_auth_active and gateway_verifier is None:
        return
    discovery_bypass = discovery_mode != "off"
    ard_manifest_raw_path = ARD_MANIFEST_PATH.encode("ascii")

    shared_stream_path = re.compile(
        rf"{re.escape(config.api_prefix)}/sessions/[^/]+/stream"
    )

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        # The ARD manifest, matched on the undecoded raw path so no encoded,
        # case, slash or dot-segment variant of it is let through; the decoded
        # path must agree, so a root_path cannot shift it. No raw_path, no
        # bypass.
        if (
            discovery_bypass
            and request.method in {"GET", "HEAD"}
            and request.scope.get("raw_path") == ard_manifest_raw_path
            and request.url.path == ARD_MANIFEST_PATH
        ):
            return await call_next(request)

        if request.method == "OPTIONS":
            return await call_next(request)

        anonymous_fallback = False
        if gateway_verifier is not None and _is_mcp_path(request.url.path):
            assertion = request.scope.get(GATEWAY_ASSERTION_SCOPE_KEY)
            if assertion is not None:
                identity = await _verify_gateway_assertion(gateway_verifier, assertion)
                if identity is None:
                    # Never a fall-through to anonymous or core credentials.
                    return _unauthorized(request, "Invalid gateway assertion")
                request.scope[GATEWAY_IDENTITY_SCOPE_KEY] = identity
                request.scope[AUTHENTICATED_PRINCIPAL_SCOPE_KEY] = {
                    "kind": "user",
                    "id": identity["sub"],
                }
                request.scope[AUTHENTICATED_ACTOR_SCOPE_KEY] = {
                    "actor_id": identity["sub"],
                    "auth_source": "gateway",
                    "display_name": identity.get("name")
                    or identity.get("email")
                    or identity["sub"],
                }
                return await call_next(request)
            if config.mcp_gateway_required:
                return _unauthorized(request, "Gateway assertion required")
            if not core_auth_active:
                return await call_next(request)
            # Core credentials still authenticate as today; with the D1
            # opt-in, a call with none at all continues as read-only anonymous
            # instead of 401. A non-matching credential stays a 401.
            anonymous_fallback = config.mcp_gateway_anonymous_with_core_auth

        # Without core auth only the gateway rules above apply.
        if not core_auth_active:
            return await call_next(request)

        # Public routes — always bypass auth
        if request.url.path in [
            "/health",
            PUBLIC_READINESS_PATH,
            "/readyz",
            "/healthz/deep",
            "/healthz/storage",
            "/healthz/secrets",
            "/info",
            PUBLIC_STARTUP_DIAGNOSTICS_PATH,
            "/auth/login",
            "/auth/logout",
            "/logged-out",
            # Favicons are non-sensitive and are fetched as subresources by the
            # sign-in / logged-out pages (and automatically as /favicon.ico).
            # Guarding them would 401 a browser subresource — the surest way to
            # trigger the native Basic dialog on an otherwise unauthenticated page.
            "/favicon.ico",
            "/favicon.svg",
            "/favicon.png",
            "/graph-icon.svg",
            # The configured name and icons, shown on the sign-in page and
            # read by the browser without credentials.
            "/branding/logo",
            "/branding/favicon",
            "/web/manifest.webmanifest",
        ]:
            return await call_next(request)

        # The federation read route checks its own federation keys, which are
        # valid nowhere else; it exists only while publishing is on.
        if (
            request.method in {"GET", "HEAD"}
            and request.url.path == FEDERATION_GRAPH_PATH
            and getattr(request.app.state, "federation_route_active", False)
        ):
            return await call_next(request)

        # This endpoint authenticates its own per-function bearer credential.
        if request.method == "POST" and re.fullmatch(
            rf"{re.escape(config.api_prefix)}/functions/[a-z0-9-]+/webhook",
            request.url.path,
        ):
            return await call_next(request)

        # Visualization session endpoints are secured by the session ID itself
        # (CSPRNG, 100M-combination address space).  The browser's EventSource
        # cannot send Authorization headers, so these routes must bypass auth.
        if request.url.path.startswith("/sessions/"):
            return await call_next(request)

        # The shared-session SSE stream (/api/sessions/{id}/stream) is likewise
        # opened by an EventSource that cannot send Authorization headers. It is
        # protected by the unguessable session id — the same rationale as the
        # legacy bypass above (design §3.9, alternative A). Only the stream is
        # bypassed; the CRUD/ops endpoints are reached by fetch and stay guarded.
        if shared_stream_path.fullmatch(request.url.path):
            return await call_next(request)

        # MCP_AUTH_ENABLED=false: MCP endpoints bypass auth regardless of auth_enabled
        # or mcp_basic_auth — this takes precedence over both.
        # Unset (None) → MCP follows auth_enabled (backwards compatible).
        if config.mcp_auth_enabled is False:
            path = request.url.path
            if (
                path == "/mcp"
                or path.startswith("/mcp/")
                or path == "/execute_tool"
                or path.startswith("/execute_tool/")
            ):
                return await call_next(request)

        # In MCP-only mode, only require auth for MCP and execute_tool paths
        if config.mcp_basic_auth and not config.auth_enabled:
            path = request.url.path
            if not (
                path == "/mcp"
                or path.startswith("/mcp/")
                or path == "/execute_tool"
                or path.startswith("/execute_tool/")
            ):
                return await call_next(request)

        # Explicit valid bearer credentials are independent of ambient cookies
        # and must not be subjected to the browser session write guard.
        auth_header = request.headers.get("Authorization")
        scheme, _, credentials = (auth_header or "").partition(" ")
        bearer_authenticated = False
        if scheme.lower() == "bearer" and config.auth_bearer_token:
            try:
                bearer_authenticated = secrets.compare_digest(
                    credentials.strip(), config.auth_bearer_token
                )
            except TypeError:
                # Non-ASCII credentials are invalid; retain session fallback.
                pass
        if bearer_authenticated:
            request.scope[AUTHENTICATED_PRINCIPAL_SCOPE_KEY] = {
                "kind": "bearer",
                "id": "instance-token",
            }
            return await call_next(request)

        # A valid signed session cookie (issued by POST /auth/login after a
        # successful form login) authenticates the request without the native
        # Basic dialog — the browser-independent path, used by Edge.
        if request_has_valid_session(request, config):
            # SameSite cookies also accompany requests from sibling origins.
            # Guard every unsafe route, including multipart/raw-body handlers.
            # Non-browser clients may omit both browser-controlled headers.
            origin = request.headers.get("origin")
            fetch_site = request.headers.get("sec-fetch-site")
            if (
                request.method not in {"GET", "HEAD", "OPTIONS"}
                and not request.headers.get("x-requested-with", "").strip()
                and (
                    (
                        origin is not None
                        and origin != f"{request.url.scheme}://{request.url.netloc}"
                    )
                    or (
                        fetch_site is not None
                        and fetch_site not in {"same-origin", "none"}
                    )
                )
            ):
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": "Session-auth writes require a same-origin request or X-Requested-With"
                    },
                )
            request.scope[AUTHENTICATED_PRINCIPAL_SCOPE_KEY] = {
                "kind": "user",
                "id": config.auth_username,
            }
            # The cookie is only minted for the configured Basic user.
            request.scope[AUTHENTICATED_ACTOR_SCOPE_KEY] = {
                "actor_id": config.auth_username,
                "auth_source": "session",
                "display_name": config.auth_username,
            }
            return await call_next(request)

        if not auth_header:
            if anonymous_fallback:
                # Decision D1: anonymous callers get read access only.
                if request.method == "POST" and not _calls_only_read_tools(
                    await request.body()
                ):
                    return _unauthorized(request, "Authentication required")
                return await call_next(request)
            return _unauthorized(request, "Authentication required")

        try:
            scheme, credentials = auth_header.split(" ", 1)

            if scheme.lower() == "bearer":
                token = config.auth_bearer_token or ""
                if not token or not secrets.compare_digest(credentials.strip(), token):
                    raise ValueError("invalid bearer token")

            elif scheme.lower() == "basic":
                if not config.auth_username or not config.auth_password:
                    raise ValueError("basic auth not configured")
                decoded = base64.b64decode(credentials).decode("utf-8")
                username, _, password = decoded.partition(":")
                # compare_digest rejects non-ASCII str; compare UTF-8 bytes.
                ok_user = secrets.compare_digest(
                    username.encode(), config.auth_username.encode()
                )
                ok_pass = secrets.compare_digest(
                    password.encode(), config.auth_password.encode()
                )
                if not (ok_user and ok_pass):
                    raise ValueError("invalid basic credentials")
                request.scope[AUTHENTICATED_PRINCIPAL_SCOPE_KEY] = {
                    "kind": "user",
                    "id": username,
                }
                request.scope[AUTHENTICATED_ACTOR_SCOPE_KEY] = {
                    "actor_id": username,
                    "auth_source": "basic",
                    "display_name": username,
                }
                # Browsers may attach cached Basic credentials to cross-site
                # forms. Require fetch metadata or a header forms cannot set.
                if (
                    request.method not in {"GET", "HEAD", "OPTIONS"}
                    and request.headers.get("sec-fetch-site")
                    not in {"same-origin", "none"}
                    and not request.headers.get("x-requested-with", "").strip()
                ):
                    return JSONResponse(
                        status_code=403,
                        content={
                            "detail": "Basic-auth writes require same-origin fetch metadata or X-Requested-With"
                        },
                    )

            else:
                raise ValueError(f"unsupported scheme: {scheme}")

        except Exception:
            return _unauthorized(request, "Invalid credentials")

        return await call_next(request)


class _CORSExceptPath:
    """CORS on every path but ``exempt_path``, which gets no CORS headers.

    The exempt path goes straight to the inner app, so a preflight there is
    not answered here and meets the auth middleware like any other request.
    """

    def __init__(self, app: ASGIApp, exempt_path: str | None, **cors_options):
        self.app = app
        self.exempt_path = exempt_path
        self.cors = CORSMiddleware(app, **cors_options)

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] == "http" and scope.get("path") == self.exempt_path:
            await self.app(scope, receive, send)
        else:
            await self.cors(scope, receive, send)


def add_cors_middleware(
    app: FastAPI, config: AppConfig, *, exempt_path: str | None = None
) -> None:
    """Add CORS middleware to allow external clients (like the ChatGPT MCP connector).

    Credentials cannot be allowed when wildcard origins are used, for security.
    ``exempt_path`` (the ARD manifest when discovery is on) gets no CORS.
    """
    cors_origins = config.cors_allowed_origins
    allow_credentials = "*" not in cors_origins

    app.add_middleware(
        _CORSExceptPath,
        exempt_path=exempt_path,
        allow_origins=cors_origins,
        allow_credentials=allow_credentials,
        allow_methods=["*"],  # Allow all methods (GET, POST, OPTIONS, etc.)
        allow_headers=["*"],  # Allow all headers
    )
