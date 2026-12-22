"""
MCP OAuth Gateway – FastAPI entry point.

This service sits in front of a CommunityOverview MCP instance and enforces
OAuth 2.1 Authorization Code + PKCE before forwarding traffic upstream.

Endpoints
---------
GET  /.well-known/oauth-protected-resource{,/mcp,/mcp/sse} – Protected resource metadata (RFC 9728)
GET  /.well-known/oauth-authorization-server  – OAuth metadata (RFC 8414)
GET  /.well-known/jwks.json                  – Core assertion public keys (only with
                                                GATEWAY_CORE_ASSERTION)
POST /register                                – Dynamic Client Registration (RFC 7591)
GET  /authorize                               – Start the OAuth flow
GET  /callback                               – Google OIDC callback
POST /token                                  – Exchange auth code for JWT
POST|GET|DELETE /mcp                         – Proxy: MCP Streamable HTTP (auth required)
GET  /sse                                    – Proxy: SSE stream (auth required)
GET  /mcp/sse{,/}                            – Proxy: MCP SSE stream (auth required)
POST /mcp/sse                                – Proxy: MCP POST (auth required)
POST /mcp/sse/messages{,/}                   – Proxy: MCP message POST (auth required)
POST /messages                               – Proxy: MCP POST (auth required)
POST /mcp/messages/                          – Proxy: MCP message POST (auth required)
GET  /.well-known/ard.json                   – Proxy: ARD discovery manifest (no auth; only
                                                with ARD_DISCOVERY_PASSTHROUGH)
"""

import hmac
import logging
import os
import re
import time
import urllib.parse
import uuid
import warnings

import jwt.warnings
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from starlette.datastructures import MutableHeaders
from starlette.routing import Route

import auth
import config
import proxy

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)

# RFC 7518 §3.2: an HS256 key must be at least as long as the 256-bit hash output.
MIN_JWT_SIGNING_KEY_BYTES = 32


def _warn_if_short_signing_key(key: str) -> None:
    """Log a warning when the JWT signing key is below the HS256 recommendation.

    Warning only: a short key is still used as-is. The message never includes
    the key, any part of it, or its exact length.
    """
    if len(key.encode("utf-8")) < MIN_JWT_SIGNING_KEY_BYTES:
        logger.warning(
            "GW_JWT_SIGNING_KEY is shorter than the recommended minimum of %d bytes "
            "(256 bits) for HS256. Rotate it to a longer random secret.",
            MIN_JWT_SIGNING_KEY_BYTES,
        )


_warn_if_short_signing_key(config.GW_JWT_SIGNING_KEY)

# PyJWT raises InsecureKeyLengthWarning on every encode and decode with an HMAC
# key below the same 32 bytes, and its message states the key's EXACT length. The
# warning above reports the condition without that length on purpose, so leaving
# the library's version enabled would publish it anyway on the first token
# issued. Silencing it changes nothing else: it carries no enforcement, and the
# short key is used as-is either way, warned about once at startup.
warnings.filterwarnings(
    "ignore", category=jwt.warnings.InsecureKeyLengthWarning
)

_DOCS_PATHS = ("/docs", "/docs/oauth2-redirect", "/redoc")

app = FastAPI(
    title="MCP OAuth Gateway",
    version="1.0.0",
    docs_url="/docs" if config.GATEWAY_ENABLE_API_DOCS else None,
    redoc_url="/redoc" if config.GATEWAY_ENABLE_API_DOCS else None,
    openapi_url="/openapi.json" if config.GATEWAY_ENABLE_API_DOCS else None,
)

SECURITY_HEADERS = {
    "strict-transport-security": "max-age=31536000",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
}
# The gateway serves no HTML of its own. The docs pages, when enabled, load
# Swagger/ReDoc from a CDN with inline script, so they are served without a CSP.
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)


def _is_unsafe_path(scope) -> bool:
    """True for a request path that is percent-encoded, has a backslash or a dot segment.

    No route the gateway serves needs any of these, and each is a way to make the
    decoded path the router matches differ from the one an upstream resolves.
    """
    raw = scope.get("raw_path") or scope.get("path", "").encode("utf-8", "surrogateescape")
    if b"%" in raw or b"\\" in raw:
        return True
    return any(segment in (b".", b"..") for segment in raw.split(b"/"))


class EdgeHardeningMiddleware:
    """Refuse unsafe request paths with 404 and set security headers on every response."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        with_csp = not (config.GATEWAY_ENABLE_API_DOCS and scope.get("path") in _DOCS_PATHS)

        started = False

        async def send_with_headers(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
                if with_csp:
                    headers["content-security-policy"] = CONTENT_SECURITY_POLICY
            await send(message)

        if _is_unsafe_path(scope):
            logger.warning("Refused request with an unsafe path")
            response = JSONResponse({"detail": "Not Found"}, status_code=404)
            await response(scope, receive, send_with_headers)
            return
        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:
            # Starlette's ServerErrorMiddleware always sits outside user
            # middleware, so its own 500 would lack the headers. Answer here
            # and re-raise so it still logs the error (it sends nothing once
            # a response has started).
            if not started:
                response = JSONResponse({"detail": "Internal Server Error"}, status_code=500)
                await response(scope, receive, send_with_headers)
            raise


# Browser-based MCP clients need CORS; Claude, ChatGPT and Claude Code call the
# gateway server-side and do not. Only configured origins are allowed, never
# with credentials: the gateway authenticates with a bearer header, not cookies.
if config.CORS_ALLOWED_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.CORS_ALLOWED_ORIGINS,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Accept", "Mcp-Session-Id",
                       "Mcp-Protocol-Version", "Last-Event-ID"],
        expose_headers=["Mcp-Session-Id", "WWW-Authenticate"],
    )
# Added last so it is the outermost user middleware: CORS preflights, the
# router's own errors and unhandled exceptions carry the headers too, and an
# unsafe path never reaches routing.
app.add_middleware(EdgeHardeningMiddleware)

# In-memory Dynamic Client Registration store (RFC 7591)
# Keyed by client_id → registration dict
dcr_clients: dict[str, dict] = {}

# Bounds on the DCR store so the unauthenticated /register endpoint cannot grow
# it without limit (memory-growth DoS). Registrations expire after the TTL, and
# the oldest are evicted once the cap is reached.
MAX_DCR_CLIENTS = 1000
DCR_CLIENT_TTL_SECONDS = 30 * 24 * 3600  # 30 days

# Per-client-IP token-bucket rate limits on the unauthenticated /register and
# /authorize endpoints so they cannot be flooded (the store caps bound memory;
# these bound request rate). Legitimate MCP clients register and authorize a
# handful of times per connection, so a generous budget never affects them.
RATE_CAPACITY = 20.0  # burst
RATE_REFILL_PER_SEC = 0.2  # ~12 requests/min sustained
_BUCKET_IDLE_TTL = 3600.0  # drop an IP's bucket after 1 h of silence
# Hard ceiling on each bucket map so the limiter's own state cannot be grown
# without bound by a many-IP (distributed) flood, where idle eviction alone
# frees nothing because every bucket is fresh. Mirrors the dcr_clients cap.
_MAX_BUCKETS = 20_000

_register_buckets: dict[str, tuple[float, float]] = {}  # ip -> (tokens, last_ts)
_authorize_buckets: dict[str, tuple[float, float]] = {}  # ip -> (tokens, last_ts)


def _client_ip(request: Request) -> str:
    """Best-effort client IP for rate limiting.

    The real client IP is read as the ``TRUSTED_PROXY_HOPS``-th entry from the
    right of ``X-Forwarded-For`` — the address the outermost trusted proxy
    recorded. Client-supplied entries sit further left and are ignored, so the
    key cannot be spoofed to mint a fresh budget. Falls back to the socket peer
    for direct/local execution where no ``X-Forwarded-For`` header is present.
    """
    forwarded = request.headers.get("x-forwarded-for", "")
    parts = [p.strip() for p in forwarded.split(",") if p.strip()]
    if parts:
        hops = max(1, config.TRUSTED_PROXY_HOPS)
        return parts[max(0, len(parts) - hops)]
    return request.client.host if request.client else "unknown"


def _prune_buckets(buckets: dict[str, tuple[float, float]], now: float) -> None:
    """Bound a bucket map: drop idle keys, then hard-evict oldest if still over."""
    if len(buckets) < _MAX_BUCKETS:
        return
    cutoff = now - _BUCKET_IDLE_TTL
    for stale in [ip for ip, (_, ts) in buckets.items() if ts < cutoff]:
        del buckets[stale]
    if len(buckets) >= _MAX_BUCKETS:
        # Active many-IP flood: nothing is idle, so evict oldest-seen first.
        overflow = len(buckets) - _MAX_BUCKETS + 1
        for ip, _entry in sorted(buckets.items(), key=lambda kv: kv[1][1])[:overflow]:
            del buckets[ip]


def _check_rate(
    buckets: dict[str, tuple[float, float]], request: Request, detail: str
) -> None:
    """Consume one token for the caller's IP, raising 429 when the budget is spent."""
    now = time.monotonic()
    _prune_buckets(buckets, now)

    ip = _client_ip(request)
    tokens, last = buckets.get(ip, (RATE_CAPACITY, now))
    tokens = min(RATE_CAPACITY, tokens + (now - last) * RATE_REFILL_PER_SEC)
    if tokens < 1.0:
        buckets[ip] = (tokens, now)
        raise HTTPException(status_code=429, detail=detail)
    buckets[ip] = (tokens - 1.0, now)


def _prune_dcr_clients() -> None:
    """Drop expired registrations and enforce the size cap (oldest-first)."""
    now = int(time.time())
    expired = [
        cid
        for cid, reg in dcr_clients.items()
        if now >= reg.get("client_id_expires_at", 0)
    ]
    for cid in expired:
        del dcr_clients[cid]

    if len(dcr_clients) >= MAX_DCR_CLIENTS:
        # Evict the oldest registrations until we are back under the cap.
        ordered = sorted(
            dcr_clients.items(), key=lambda kv: kv[1].get("client_id_issued_at", 0)
        )
        for cid, _reg in ordered[: len(dcr_clients) - MAX_DCR_CLIENTS + 1]:
            del dcr_clients[cid]


def _without_port(redirect_uri: str) -> str:
    parsed = urllib.parse.urlparse(redirect_uri)
    host = parsed.hostname or ""
    netloc = f"[{host}]" if ":" in host else host
    return urllib.parse.urlunparse(parsed._replace(netloc=netloc))


def _redirect_uri_matches(redirect_uri: str, registered: list[str]) -> bool:
    """Exact match, except that with ``GATEWAY_ALLOW_LOOPBACK`` a loopback URI
    matches on any port (RFC 8252 §7.3).

    Scheme, host, path and query must still match exactly. A loopback URI
    carrying userinfo, a backslash or a non-numeric port never matches: browsers
    read ``\\`` as ``/``, so ``localhost:5\\evil.com`` would change the path.
    """
    if redirect_uri in registered:
        return True
    if not config.GATEWAY_ALLOW_LOOPBACK:
        return False
    if not config.is_loopback_uri(redirect_uri) or "\\" in redirect_uri:
        return False
    parsed = urllib.parse.urlparse(redirect_uri)
    if parsed.username is not None:
        return False
    try:
        parsed.port
    except ValueError:
        return False
    bare = _without_port(redirect_uri)
    return any(config.is_loopback_uri(r) and _without_port(r) == bare for r in registered)


def _redirect_uri_allowed(redirect_uri: str) -> bool:
    """Return True when the operator lets the gateway send an auth code to *redirect_uri*.

    Entries match exactly, except the opt-in ChatGPT connector pattern and
    loopback ports when ``GATEWAY_ALLOW_LOOPBACK`` is enabled.
    """
    if not redirect_uri:
        return False
    entries = config.GATEWAY_REDIRECT_URIS
    if config.CHATGPT_REDIRECT_PATTERN in entries and re.fullmatch(
        r"https://chatgpt\.com/connector/oauth/[A-Za-z0-9_-]{6,64}", redirect_uri
    ):
        return True
    return _redirect_uri_matches(
        redirect_uri, [entry for entry in entries if entry != config.CHATGPT_REDIRECT_PATTERN]
    )


def _client_redirect_uri_allowed(client_id: str, redirect_uri: str) -> bool:
    """Resolve *client_id* and check *redirect_uri* against it and the operator list.

    A registered client is held to its own redirect_uris. An unknown client_id
    is refused unless ``GATEWAY_ACCEPT_UNKNOWN_CLIENTS`` is on.
    """
    if not _redirect_uri_allowed(redirect_uri):
        return False
    registration = dcr_clients.get(client_id)
    if registration is not None and int(time.time()) < registration["client_id_expires_at"]:
        return _redirect_uri_matches(redirect_uri, registration["redirect_uris"])
    return config.GATEWAY_ACCEPT_UNKNOWN_CLIENTS


def _authorization_redirect(redirect_uri: str, **params: str) -> RedirectResponse:
    """Redirect to the client, adding *params* and the RFC 9207 ``iss`` to its query."""
    parsed = urllib.parse.urlparse(redirect_uri)
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    query += [(k, v) for k, v in params.items() if v]
    query.append(("iss", config.PUBLIC_BASE_URL))
    destination = urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(query)))
    return RedirectResponse(url=destination, status_code=302)


# ---------------------------------------------------------------------------
# Dynamic Client Registration (RFC 7591)
# ---------------------------------------------------------------------------

class ClientRegistrationRequest(BaseModel):
    client_name: str | None = None
    redirect_uris: list[str]
    grant_types: list[str] = ["authorization_code"]
    token_endpoint_auth_method: str = "none"


@app.post("/register")
async def register_client(
    request: Request, body: ClientRegistrationRequest
) -> JSONResponse:
    """Register a new OAuth client dynamically (RFC 7591).

    No client_secret is issued – PKCE (S256) is the security mechanism.
    """
    _check_rate(_register_buckets, request, "registration rate limit exceeded")

    if not body.redirect_uris:
        raise HTTPException(status_code=400, detail="redirect_uris is required and must not be empty")
    # RFC 7591 §3.2.2: refused here, not first at /authorize, so a registration
    # can never name a redirect target the operator has not listed.
    if not all(_redirect_uri_allowed(uri) for uri in body.redirect_uris):
        return JSONResponse(
            {"error": "invalid_redirect_uri",
             "error_description": "redirect_uris must all be on the gateway's redirect list"},
            status_code=400,
        )
    if body.token_endpoint_auth_method != "none":
        return JSONResponse(
            {"error": "invalid_client_metadata",
             "error_description": "only public clients (token_endpoint_auth_method none) are registered"},
            status_code=400,
        )

    _prune_dcr_clients()

    client_id = str(uuid.uuid4())
    issued_at = int(time.time())

    registration = {
        "client_id": client_id,
        "client_id_issued_at": issued_at,
        "client_id_expires_at": issued_at + DCR_CLIENT_TTL_SECONDS,
        "redirect_uris": body.redirect_uris,
        "grant_types": body.grant_types,
        "token_endpoint_auth_method": body.token_endpoint_auth_method,
    }
    if body.client_name is not None:
        registration["client_name"] = body.client_name

    dcr_clients[client_id] = registration
    logger.info("Registered new DCR client %s (name=%s)", client_id, body.client_name)

    return JSONResponse(registration, status_code=201)


# ---------------------------------------------------------------------------
# OAuth metadata discovery
# ---------------------------------------------------------------------------

PRM_PATH = "/.well-known/oauth-protected-resource"
MCP_PRM_URL = config.PUBLIC_BASE_URL + PRM_PATH + "/mcp"
MCP_SSE_PRM_URL = config.PUBLIC_BASE_URL + PRM_PATH + "/mcp/sse"


def _protected_resource_metadata(resource: str) -> dict:
    return {
        "resource": resource,
        "authorization_servers": [config.PUBLIC_BASE_URL],
        "bearer_methods_supported": ["header"],
    }


@app.get(PRM_PATH)
@app.get(PRM_PATH + "/mcp")
async def oauth_protected_resource():
    """RFC 9728 metadata for the Streamable HTTP resource (path-inserted and root form)."""
    return _protected_resource_metadata(config.MCP_RESOURCE)


@app.get(PRM_PATH + "/mcp/sse")
async def oauth_protected_resource_sse():
    """RFC 9728 metadata for the legacy SSE resource, for connectors configured with /mcp/sse."""
    return _protected_resource_metadata(config.MCP_SSE_RESOURCE)


@app.get("/.well-known/oauth-authorization-server")
async def oauth_metadata() -> JSONResponse:
    """Return OAuth 2.0 Authorization Server Metadata (RFC 8414)."""
    return JSONResponse(
        {
            "issuer": config.PUBLIC_BASE_URL,
            "authorization_endpoint": config.PUBLIC_BASE_URL + "/authorize",
            "token_endpoint": config.PUBLIC_BASE_URL + "/token",
            "registration_endpoint": config.PUBLIC_BASE_URL + "/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            # RFC 9207: every authorization response carries iss, which lets
            # ChatGPT use its stable callback URL.
            "authorization_response_iss_parameter_supported": True,
        }
    )


# Published only while the gateway signs core assertions, so a deployment
# without signing keys keeps answering this path with 404.
if config.GATEWAY_CORE_ASSERTION:

    @app.get("/.well-known/jwks.json")
    async def jwks() -> JSONResponse:
        """Public keys the core verifies X-CommunityOverview-Gateway-Assertion with."""
        return JSONResponse(auth.public_jwks())


# ---------------------------------------------------------------------------
# OAuth authorize endpoint
# ---------------------------------------------------------------------------

@app.get("/authorize")
async def authorize(
    request: Request,
    client_id: str = "",
    redirect_uri: str = "",
    state: str = "",
    code_challenge: str = "",
    code_challenge_method: str = "",
    resource: str = "",
    scope: str = "",
) -> RedirectResponse:
    """Begin the OAuth 2.1 Authorization Code + PKCE flow.

    Errors before the client and redirect_uri check out are answered here and
    never redirected; later ones go back to the client with ``iss``.
    """
    _check_rate(_authorize_buckets, request, "authorization rate limit exceeded")

    # PKCE is mandatory
    if not code_challenge:
        raise HTTPException(status_code=400, detail="code_challenge is required")
    if code_challenge_method.upper() != "S256":
        raise HTTPException(
            status_code=400,
            detail="Only code_challenge_method=S256 is supported",
        )
    if not client_id:
        raise HTTPException(status_code=400, detail="client_id is required")

    # Reject redirect targets the gateway is not allowed to send codes to.
    if not _client_redirect_uri_allowed(client_id, redirect_uri):
        raise HTTPException(status_code=400, detail="redirect_uri not permitted for this client")

    granted_resource = auth.resolve_resource(resource)
    if granted_resource is None:
        return _authorization_redirect(
            redirect_uri, error="invalid_target", state=state,
            error_description="resource is not served by this gateway",
        )

    # A fresh nonce binds this authorization request to the returned ID token
    # (OIDC replay defence). Everything else stays server-side; only the
    # pending request's opaque id travels through Google as state.
    nonce = str(uuid.uuid4())
    try:
        state_id = auth.start_pending_authorization(
            auth.PendingAuthorization(
                client_id=client_id,
                redirect_uri=redirect_uri,
                client_state=state,
                code_challenge=code_challenge,
                resource=granted_resource,
                scope=auth.grant_scope(scope),
                nonce=nonce,
            )
        )
    except auth.PendingAuthorizationsFull:
        logger.warning("Pending authorization store full; refusing /authorize")
        return _authorization_redirect(
            redirect_uri, error="temporarily_unavailable", state=state,
            error_description="too many authorizations in progress, try again later",
        )

    google_url = auth.build_google_auth_url(state=state_id, nonce=nonce)

    logger.info("Redirecting to Google for authorization (client %s)", client_id[:40])
    return RedirectResponse(url=google_url, status_code=302)


# ---------------------------------------------------------------------------
# Google OIDC callback
# ---------------------------------------------------------------------------

@app.get("/callback")
async def callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
) -> RedirectResponse:
    """Handle the Google OIDC callback.

    1. Takes the pending authorization the state names (single use).
    2. Exchanges the Google code for a verified identity.
    3. Checks the email against the allowlist.
    4. Redirects to the client's redirect_uri with a gateway code, or an error.
    """
    pending = auth.take_pending_authorization(state) if state else None
    if pending is None:
        raise HTTPException(status_code=400, detail="Unknown or expired authorization request")

    def fail(oauth_error: str, description: str) -> RedirectResponse:
        return _authorization_redirect(
            pending.redirect_uri, error=oauth_error, error_description=description,
            state=pending.client_state,
        )

    if error:
        logger.warning("Google returned an error: %s", error)
        return fail("access_denied", "the identity provider did not authenticate the user")
    if not code:
        return fail("invalid_request", "missing code from the identity provider")

    identity = await auth.exchange_google_code(code, expected_nonce=pending.nonce)
    if identity is None:
        return fail("access_denied", "the identity provider did not verify the user")

    if not auth.is_user_allowed(identity.email):
        logger.warning("Access denied for %s (not in allowlist)", identity.email)
        return fail("access_denied", "the user is not authorized to use this service")

    auth_code = auth.issue_auth_code(
        identity,
        code_challenge=pending.code_challenge,
        redirect_uri=pending.redirect_uri,
        client_id=pending.client_id,
        resource=pending.resource,
        scope=pending.scope,
    )

    logger.info("Callback complete for %s – redirecting to client", identity.email)
    return _authorization_redirect(pending.redirect_uri, code=auth_code, state=pending.client_state)


# ---------------------------------------------------------------------------
# Token endpoint
# ---------------------------------------------------------------------------

def _invalid_request(description: str) -> JSONResponse:
    """RFC 6749 §5.2 error response for a token request that cannot be parsed."""
    return JSONResponse(
        {"error": "invalid_request", "error_description": description},
        status_code=400,
    )


@app.post("/token")
async def token(request: Request) -> JSONResponse:
    """Exchange an authorization code + PKCE verifier for a gateway JWT.

    Accepts application/x-www-form-urlencoded or application/json bodies.
    """
    content_type = request.headers.get("content-type", "")

    if "application/json" in content_type:
        try:
            body = await request.json()
        except (ValueError, RecursionError):
            return _invalid_request("request body is not valid JSON")
        if not isinstance(body, dict):
            return _invalid_request("request body must be a JSON object")
    else:
        # Default: form-encoded
        form = await request.form()
        body = dict(form)

    # A JSON body can carry any type; a non-string code would reach the
    # code-store lookup as an unhashable key and surface as a 500.
    fields = ("grant_type", "code", "code_verifier", "redirect_uri", "client_id", "resource")
    if any(not isinstance(body.get(f, ""), str) for f in fields):
        return _invalid_request(
            "grant_type, code, code_verifier, redirect_uri, client_id and resource must be strings"
        )

    grant_type = body.get("grant_type", "")
    code = body.get("code", "")
    code_verifier = body.get("code_verifier", "")
    redirect_uri = body.get("redirect_uri", "")
    client_id = body.get("client_id", "")
    resource = body.get("resource", "")

    if grant_type != "authorization_code":
        raise HTTPException(status_code=400, detail="grant_type must be authorization_code")
    if not code:
        raise HTTPException(status_code=400, detail="code is required")
    if not code_verifier:
        raise HTTPException(status_code=400, detail="code_verifier is required")
    if not auth.is_valid_code_verifier(code_verifier):
        return _invalid_request("code_verifier must be 43-128 characters of [A-Za-z0-9-._~]")
    if not redirect_uri:
        raise HTTPException(status_code=400, detail="redirect_uri is required")

    if resource and auth.resolve_resource(resource) is None:
        return JSONResponse({"error": "invalid_target"}, status_code=400)

    try:
        access_token, scope = auth.exchange_code_for_token(
            code=code, code_verifier=code_verifier, redirect_uri=redirect_uri,
            client_id=client_id, resource=resource,
        )
    except auth.TokenError as exc:
        return JSONResponse({"error": exc.error}, status_code=400)

    return JSONResponse(
        {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": config.ACCESS_TOKEN_TTL_SECONDS,
            "scope": scope,
        },
        headers={"Cache-Control": "no-store"},  # RFC 6749 §5.1
    )


# ---------------------------------------------------------------------------
# MCP proxy endpoints (require a valid Bearer token)
# ---------------------------------------------------------------------------

def _extract_bearer_token(request: Request) -> str | None:
    """Return the Bearer token from the Authorization header, or None."""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[len("Bearer "):]
    return None


def _matches_static_api_key(token: str | None) -> bool:
    """Return True when the bearer token matches the configured static API key."""
    if config.GATEWAY_API_KEY is None or token is None:
        return False

    expected = config.GATEWAY_API_KEY.encode("utf-8")
    provided = token.encode("utf-8")
    return len(expected) == len(provided) and hmac.compare_digest(provided, expected)


def _unauthorized(detail: str, resource_metadata: str) -> HTTPException:
    """401 whose challenge points the client at the metadata of the resource it called."""
    challenge = f'Bearer resource_metadata="{resource_metadata}"'
    return HTTPException(
        status_code=401, detail=detail, headers={"WWW-Authenticate": challenge}
    )


def _require_valid_token(request: Request, resource_metadata: str) -> dict:
    """Validate the Bearer token and return claims/identity, or raise 401.

    The claims are also left on ``request.state`` for the proxy, which mints the
    core assertion from them.
    """
    token = _extract_bearer_token(request)
    if token is None:
        raise _unauthorized("Missing Bearer token", resource_metadata)

    if _matches_static_api_key(token):
        claims = {"sub": "static-api-key", "auth_type": "api_key"}
        request.state.gateway_claims = claims
        return claims

    claims = auth.validate_token(token)
    if claims is None:
        raise _unauthorized("Invalid or expired token", resource_metadata)

    # Re-check the allow-list on every request so removing a user from
    # TEST_USERS revokes their access immediately, even though the gateway's
    # access tokens are long-lived and otherwise non-revocable.
    email = auth.token_email(claims)
    if not auth.is_user_allowed(email):
        logger.warning("Token subject %s is no longer allow-listed", email)
        raise _unauthorized("User is no longer authorized", resource_metadata)

    # A token from before identities were namespaced names no provider subject,
    # so it cannot be asserted to the core; re-authorizing issues one that can.
    if config.GATEWAY_CORE_ASSERTION and not auth.can_assert_identity(claims):
        raise _unauthorized("Token predates user assertions; re-authorize", resource_metadata)

    request.state.gateway_claims = claims
    return claims


# POST|GET|DELETE /mcp – Streamable HTTP transport (MCP spec ≥ 2025-03-26).
# ChatGPT custom connectors and current Claude clients use this transport; the
# legacy /mcp/sse routes below stay for older clients.
@app.post("/mcp")
async def mcp_streamable_post(request: Request):
    """Proxy POST /mcp to the upstream Streamable HTTP endpoint (auth required)."""
    claims = _require_valid_token(request, MCP_PRM_URL)
    logger.info("MCP streamable POST from sub=%s", claims.get("sub"))
    return await proxy.proxy_streamable_http(request)


@app.get("/mcp")
async def mcp_streamable_get(request: Request):
    """Proxy GET /mcp (server-initiated SSE channel) to the upstream (auth required)."""
    claims = _require_valid_token(request, MCP_PRM_URL)
    logger.info("MCP streamable GET from sub=%s", claims.get("sub"))
    return await proxy.proxy_streamable_http(request)


@app.delete("/mcp")
async def mcp_streamable_delete(request: Request):
    """Proxy DELETE /mcp (session termination) to the upstream (auth required)."""
    claims = _require_valid_token(request, MCP_PRM_URL)
    logger.info("MCP streamable DELETE from sub=%s", claims.get("sub"))
    return await proxy.proxy_streamable_http(request)


# GET /sse – legacy SSE proxy
@app.get("/sse")
async def sse_proxy(request: Request):
    """Proxy SSE stream to the upstream MCP service (auth required)."""
    claims = _require_valid_token(request, MCP_SSE_PRM_URL)
    logger.info("SSE proxy request from sub=%s", claims.get("sub"))
    return await proxy.proxy_sse(request)


# GET /mcp/sse – SSE proxy (MCP path)
@app.get("/mcp/sse")
async def mcp_sse_get(request: Request):
    """Proxy GET /mcp/sse to upstream SSE stream (auth required)."""
    claims = _require_valid_token(request, MCP_SSE_PRM_URL)
    logger.info("MCP SSE GET from sub=%s", claims.get("sub"))
    return await proxy.proxy_sse(request)


# GET /mcp/sse/ – a connector configured with a trailing slash
@app.get("/mcp/sse/")
async def mcp_sse_slash_get(request: Request):
    """Proxy GET /mcp/sse/ to upstream SSE stream (auth required)."""
    claims = _require_valid_token(request, MCP_SSE_PRM_URL)
    logger.info("MCP SSE GET from sub=%s", claims.get("sub"))
    return await proxy.proxy_sse(request)


# POST /mcp/sse – forward POST to the upstream SSE path
@app.post("/mcp/sse")
async def mcp_sse_post(request: Request):
    """Proxy POST /mcp/sse to upstream (auth required)."""
    claims = _require_valid_token(request, MCP_SSE_PRM_URL)
    logger.info("MCP SSE POST from sub=%s", claims.get("sub"))
    return await proxy.proxy_post_mcp(request, proxy.UPSTREAM_SSE_PATH)


# POST /mcp/sse/messages{,/} – clients that resolve the message endpoint against
# the SSE URL. Forwarded to the upstream's message endpoint; no other sub-path
# of /mcp/sse is served.
@app.post("/mcp/sse/messages")
@app.post("/mcp/sse/messages/")
async def mcp_sse_messages_post(request: Request):
    """Proxy POST /mcp/sse/messages to the upstream message endpoint (auth required)."""
    claims = _require_valid_token(request, MCP_SSE_PRM_URL)
    logger.info("MCP SSE messages POST from sub=%s", claims.get("sub"))
    return await proxy.proxy_post_mcp(request, proxy.UPSTREAM_MESSAGES_PATH)


# POST /messages and /messages/ – the upstream SSE app sends endpoint URLs
# like /messages/?session_id=xxx which urljoin resolves against the root.
# Both with and without trailing slash to avoid 307 redirect issues.
@app.post("/messages")
@app.post("/messages/")
async def messages_proxy(request: Request):
    """Proxy MCP POST messages to the upstream service (auth required)."""
    claims = _require_valid_token(request, MCP_SSE_PRM_URL)
    logger.info("POST /messages from sub=%s", claims.get("sub"))
    return await proxy.proxy_post(request)


@app.post("/mcp/messages/")
async def mcp_messages_proxy(request: Request):
    """Proxy MCP message POSTs (with session_id query param) to the upstream (auth required).

    The SSE endpoint event directs clients to POST here. This route ensures
    those requests are authenticated and forwarded rather than returning 404.
    """
    claims = _require_valid_token(request, MCP_SSE_PRM_URL)
    logger.info("MCP messages POST proxy request from sub=%s session=%s",
                claims.get("sub"), request.query_params.get("session_id"))
    return await proxy.proxy_post_mcp(request, proxy.UPSTREAM_MESSAGES_PATH)


async def ard_manifest(request: Request):
    """Relay the upstream's ARD discovery manifest without a gateway token.

    Routing matches the percent-decoded path, so ``/.well-known%2Fard.json``
    would reach this handler too; only the exact undecoded path is forwarded,
    matching the upstream's own bypass.
    """
    nosniff = {"X-Content-Type-Options": "nosniff"}
    if request.scope.get("raw_path") != proxy.ARD_MANIFEST_PATH.encode("ascii"):
        return JSONResponse({"detail": "Not Found"}, status_code=404, headers=nosniff)
    if request.method not in ("GET", "HEAD"):
        return JSONResponse({"detail": "Method Not Allowed"}, status_code=405,
                            headers={"Allow": "GET, HEAD", **nosniff})
    return await proxy.proxy_ard_manifest(request)


class _ArdManifestEndpoint:
    """ASGI endpoint so the route matches every method: the router's own 405
    would lack nosniff, which the spec requires on every response from it."""

    async def __call__(self, scope, receive, send):
        response = await ard_manifest(Request(scope, receive))
        await response(scope, receive, send)


# Registered only when enabled, so a gateway in front of an instance without
# discovery keeps answering this path, and every method on it, as before.
if config.ARD_DISCOVERY_PASSTHROUGH:
    _ard_route = Route(proxy.ARD_MANIFEST_PATH, _ArdManifestEndpoint())
    # Also match trailing slashes: unmatched, the router's slash redirect would
    # answer them with a 307 that lacks nosniff instead of the handler's 404.
    _ard_route.path_regex = re.compile("^" + re.escape(proxy.ARD_MANIFEST_PATH) + "/*$")
    app.router.routes.append(_ard_route)


# ---------------------------------------------------------------------------
# Local / direct execution
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", 8080))
    # Mirrors the Dockerfile CMD; every proxied route still requires a gateway token.
    uvicorn.run(app, host="0.0.0.0", port=port)  # nosec B104
