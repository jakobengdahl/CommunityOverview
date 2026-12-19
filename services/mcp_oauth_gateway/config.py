"""
Configuration module for the MCP OAuth Gateway.

All configuration is read from environment variables at startup.
"""

import json
import os
from typing import List, Optional

import jwt


def _required(name: str) -> str:
    """Read a required environment variable or raise a clear error."""
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable '{name}' is not set")
    return value


def _optional(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


# Google OAuth 2.0 credentials
GOOGLE_OAUTH_CLIENT_ID: str = _required("GOOGLE_OAUTH_CLIENT_ID")
GOOGLE_OAUTH_CLIENT_SECRET: str = _required("GOOGLE_OAUTH_CLIENT_SECRET")

# Key used to sign gateway-issued JWTs (HMAC-SHA256)
GW_JWT_SIGNING_KEY: str = _required("GW_JWT_SIGNING_KEY")
try:
    GW_JWT_SIGNING_KEY.encode("utf-8")
except UnicodeEncodeError:
    raise RuntimeError("GW_JWT_SIGNING_KEY must be valid UTF-8") from None

# Optional static bearer token for non-OAuth clients. When absent, gateway remains OAuth-only.
GATEWAY_API_KEY: Optional[str] = _optional("GATEWAY_API_KEY") or None

# Comma-separated list of allowed user email addresses
_raw_test_users: str = _required("TEST_USERS")
TEST_USERS: List[str] = [e.strip().lower() for e in _raw_test_users.split(",") if e.strip()]

# URL of the upstream CommunityOverview service (no trailing slash)
UPSTREAM_MCP_BASE_URL: str = _required("UPSTREAM_MCP_BASE_URL").rstrip("/")

# Present a Google ID token for the gateway's own service account when calling
# the upstream, so the upstream's Cloud Run service can require
# roles/run.invoker instead of allowing allUsers.
#
# Off by default, and deliberately so: this must be deployable before the
# invoker binding exists. Turning it on against a still-open upstream is
# harmless — the call succeeds either way — so the binding and this flag can be
# sequenced in whichever order is convenient. What must NOT happen is the
# reverse: closing the upstream while the gateway still calls it anonymously
# takes MCP down.
UPSTREAM_USE_ID_TOKEN: bool = _optional("UPSTREAM_USE_ID_TOKEN", "false").lower() in (
    "1",
    "true",
    "yes",
)

# Serve GET/HEAD /.well-known/ard.json without a gateway token by forwarding it
# to the upstream's ARD discovery manifest. Off by default: turn it on only when
# the upstream runs discovery in mode "listed", so a gateway in front of an
# instance without discovery keeps answering that path with its own 404.
ARD_DISCOVERY_PASSTHROUGH: bool = _optional("ARD_DISCOVERY_PASSTHROUGH", "false").lower() in (
    "1",
    "true",
    "yes",
)

# Audience the upstream ID token is minted for. Cloud Run expects the receiving
# service's URL. Defaults to the upstream URL, which is what it is in every
# current deployment; overridable for the case where the upstream is reached
# through a different hostname than the one it validates.
UPSTREAM_ID_TOKEN_AUDIENCE: str = (
    _optional("UPSTREAM_ID_TOKEN_AUDIENCE", "") or UPSTREAM_MCP_BASE_URL
).rstrip("/")

# Public base URL of this gateway (no trailing slash)
PUBLIC_BASE_URL: str = _required("PUBLIC_BASE_URL").rstrip("/")

# TCP port the server listens on
PORT: int = int(_optional("PORT", "8080"))

# Number of trusted reverse-proxy hops in front of /register and /authorize,
# used to pick the real client IP from X-Forwarded-For for rate limiting. 1
# (default) suits a direct Cloud Run *.run.app ingress, where the real client
# is the right-most XFF entry. Behind an additional Google external HTTPS load
# balancer set 2 (the LB appends the client IP, then Cloud Run appends the
# LB/GFE IP). The key is read as the Nth entry from the right, so
# client-supplied entries further left are ignored and cannot be spoofed to
# mint a fresh rate-limit budget.
TRUSTED_PROXY_HOPS: int = int(_optional("TRUSTED_PROXY_HOPS", "1"))

# Comma-separated list of allowed CORS origins (default: wildcard).
# When set to specific origins, credentials are allowed; when wildcard, credentials are disabled.
_raw_cors_origins: str = _optional("CORS_ALLOWED_ORIGINS", "*")
CORS_ALLOWED_ORIGINS: List[str] = [o.strip() for o in _raw_cors_origins.split(",") if o.strip()]

# Google OIDC endpoints (public, no secrets)
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")

def _flag(name: str, default: str = "false") -> bool:
    return _optional(name, default).strip().lower() in ("1", "true", "yes")


def _csv(name: str) -> List[str]:
    return [v.strip() for v in _optional(name, "").split(",") if v.strip()]


# Exact redirect URIs the gateway may send authorization codes to, for example
# "https://claude.ai/api/mcp/auth_callback,https://chatgpt.com/connector_platform_oauth_redirect".
# Compared character for character; a DCR client's own redirect_uris must be a
# subset of this list.
GATEWAY_REDIRECT_URIS: List[str] = _csv("GATEWAY_REDIRECT_URIS")

# Deprecated fallback, read only while GATEWAY_REDIRECT_URIS is unset: a list of
# scheme://host[:port] prefixes matched on origin rather than on the exact URI.
ALLOWED_REDIRECT_ORIGINS: List[str] = (
    []
    if GATEWAY_REDIRECT_URIS
    else [o.rstrip("/") for o in _csv("ALLOWED_REDIRECT_ORIGINS")]
)

# The gateway used to accept any redirect URI when no list was set. That
# fallback is gone: with no list at all it refuses to start rather than hand
# authorization codes to any URL a link names.
if not GATEWAY_REDIRECT_URIS and not ALLOWED_REDIRECT_ORIGINS:
    raise RuntimeError(
        "Set GATEWAY_REDIRECT_URIS (exact redirect URIs) or the deprecated "
        "ALLOWED_REDIRECT_ORIGINS; the gateway no longer accepts any redirect URI"
    )

# RFC 8252 loopback redirect URIs (localhost / 127.0.0.1 / ::1, any port), used
# by Claude Code and local tooling. Explicit setting wins; otherwise they stay
# allowed on the deprecated origin list, as they always were, and are off once
# the operator moves to the exact GATEWAY_REDIRECT_URIS list.
GATEWAY_ALLOW_LOOPBACK: bool = _flag(
    "GATEWAY_ALLOW_LOOPBACK", "false" if GATEWAY_REDIRECT_URIS else "true"
)

# Whether /authorize accepts a client_id the gateway has no registration for,
# checking redirect_uri against the operator list alone. On by default because
# DCR registrations live in process memory until the shared store lands, so a
# restart forgets every registered client and connectors would otherwise fail
# to re-authorize. A registered client is always held to its own redirect_uris.
GATEWAY_ACCEPT_UNKNOWN_CLIENTS: bool = _flag("GATEWAY_ACCEPT_UNKNOWN_CLIENTS", "true")

# The MCP resources this gateway protects (RFC 8707 / RFC 9728). Claude requires
# the protected-resource metadata to name the exact URL a connector was
# configured with, so both the Streamable HTTP and the legacy SSE URL are
# resources, and a token for either is accepted on every proxied route.
MCP_RESOURCE: str = PUBLIC_BASE_URL + "/mcp"
MCP_SSE_RESOURCE: str = PUBLIC_BASE_URL + "/mcp/sse"
MCP_RESOURCES = (MCP_RESOURCE, MCP_SSE_RESOURCE)

# Scopes a token can carry. The core does not enforce them yet (ADR 0017), so
# the gateway does not advertise them in metadata or 401 challenges; a token's
# scope claim is informational. Until per-user caps exist every allow-listed
# user may hold all of them.
MCP_SCOPES = ("mcp:read", "mcp:write", "mcp:attachments")

# How long a started authorization may wait for the identity provider's callback.
PENDING_AUTHORIZATION_TTL_SECONDS: int = 600

# Cap on authorizations waiting for that callback, so the unauthenticated
# /authorize endpoint cannot grow the store without bound. When full, /authorize
# answers temporarily_unavailable until entries complete or expire.
GATEWAY_MAX_PENDING_AUTHORIZATIONS: int = int(
    _optional("GATEWAY_MAX_PENDING_AUTHORIZATIONS", "5000")
)

# Core assertion (X-CommunityOverview-Gateway-Assertion): a short-lived ES256
# JWT naming the end user, minted per proxied request so the upstream core can
# verify who is calling. Off by default; existing deployments are unchanged.
GATEWAY_CORE_ASSERTION: bool = _flag("GATEWAY_CORE_ASSERTION")
GATEWAY_CORE_AUDIENCE: str = _optional("GATEWAY_CORE_AUDIENCE", "").strip()
CORE_ASSERTION_TTL_SECONDS: int = 60


def _load_signing_keys(raw: str) -> list:
    """Parse GW_SIGNING_KEYS: a JSON list of private EC P-256 JWKs, each with a kid.

    The first key signs; a second, retiring key is only published in the JWKS
    so verifiers holding tokens it signed keep working through a rotation.
    """
    try:
        entries = json.loads(raw)
    except ValueError:
        raise RuntimeError("GW_SIGNING_KEYS must be a JSON list of JWKs") from None
    if not isinstance(entries, list) or not 1 <= len(entries) <= 2:
        raise RuntimeError("GW_SIGNING_KEYS must list an active key and at most one retiring key")
    keys = []
    for entry in entries:
        if not (
            isinstance(entry, dict)
            and entry.get("kty") == "EC"
            and entry.get("crv") == "P-256"
            and entry.get("d")
            and isinstance(entry.get("kid"), str)
            and entry["kid"]
        ):
            raise RuntimeError("Each GW_SIGNING_KEYS entry must be a private EC P-256 JWK with a kid")
        try:
            keys.append(jwt.PyJWK(entry, algorithm="ES256"))
        except jwt.PyJWTError:
            raise RuntimeError("GW_SIGNING_KEYS holds a JWK that cannot be loaded") from None
    if len({k.key_id for k in keys}) != len(keys):
        raise RuntimeError("GW_SIGNING_KEYS kids must be distinct")
    return keys


# Loaded only when assertions are on, so existing deployments need no new secret.
GW_SIGNING_KEYS: list = (
    _load_signing_keys(_required("GW_SIGNING_KEYS")) if GATEWAY_CORE_ASSERTION else []
)

if GATEWAY_CORE_ASSERTION and not GATEWAY_CORE_AUDIENCE:
    raise RuntimeError("GATEWAY_CORE_ASSERTION=true requires GATEWAY_CORE_AUDIENCE")

# A GATEWAY_API_KEY request names no user, so it never gets an assertion, and a
# core that requires one would answer every such request 401. Refuse the
# combination at startup instead of shipping a key that silently stops working.
if GATEWAY_CORE_ASSERTION and GATEWAY_API_KEY:
    raise RuntimeError(
        "GATEWAY_API_KEY cannot be combined with GATEWAY_CORE_ASSERTION=true: "
        "API-key requests carry no user identity for the core"
    )

# Authorization code TTL in seconds
AUTH_CODE_TTL_SECONDS: int = 300  # 5 minutes

# Access token TTL in seconds (60 days – lets SSE clients reconnect with the
# same token after a Cloud Run scale-to-zero event without re-running OAuth)
ACCESS_TOKEN_TTL_SECONDS: int = 60 * 24 * 3600  # 60 days

# JWT algorithm
JWT_ALGORITHM = "HS256"
