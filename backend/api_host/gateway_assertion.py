"""Verification of the MCP OAuth gateway's per-request user assertion.

The gateway validates a user's access token, then sends the upstream core a
short-lived ES256 JWT naming that user in ``X-CommunityOverview-Gateway-Assertion``
(spec: docs/specs/mcp-oauth-gateway-connector-auth.md §6, ADR 0017). Core
verifies it against the gateway's published keys and takes the asserted
subject as the request's actor, so no client-settable header is ever trusted.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Optional

import httpx
import jwt
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

GATEWAY_ASSERTION_HEADER = "x-communityoverview-gateway-assertion"
_HEADER_BYTES = GATEWAY_ASSERTION_HEADER.encode("latin-1")
ASSERTION_TYP = "co-gw+jwt"
# Scope key holding the raw assertion the strip middleware read off the request.
GATEWAY_ASSERTION_SCOPE_KEY = "communityoverview.gateway_assertion"
# Scope key holding the verified identity: sub, email, idp, scope and, when
# the assertion carries it, name.
GATEWAY_IDENTITY_SCOPE_KEY = "communityoverview.gateway_identity"

# The gateway mints 60 s assertions; with the skew, a captured one is usable
# until at most 90 s past its iat (threat model, mcp-server.md).
MAX_LIFETIME_SECONDS = 60
CLOCK_SKEW_SECONDS = 30
# A kid the cache does not know triggers at most one JWKS refetch per interval,
# so a stream of forged kids cannot turn into a stream of fetches.
JWKS_REFRESH_INTERVAL_SECONDS = 60
_JWKS_FETCH_TIMEOUT_SECONDS = 5
_JWKS_MAX_BYTES = 64 * 1024


class GatewayConfigurationError(ValueError):
    """The gateway verification settings or the JWKS they name are unusable."""


class UnknownKeyId(Exception):
    """The assertion names a kid the cached JWKS does not hold."""


def _read_jwks(source: str) -> dict[str, Any]:
    """Load ``{kid: public key}`` from a file path or an HTTPS URL."""
    try:
        if source.startswith("https://"):
            response = httpx.get(
                source, timeout=_JWKS_FETCH_TIMEOUT_SECONDS, follow_redirects=False
            )
            response.raise_for_status()
            if len(response.content) > _JWKS_MAX_BYTES:
                raise GatewayConfigurationError("MCP_GATEWAY_JWKS is too large")
            document = response.json()
        elif "://" in source:
            raise GatewayConfigurationError(
                "MCP_GATEWAY_JWKS must be a file path or an https:// URL"
            )
        else:
            document = json.loads(Path(source).read_text(encoding="utf-8"))
        keys: dict[str, Any] = {}
        for entry in document["keys"]:
            if entry.get("kty") != "EC" or entry.get("crv") != "P-256" or "d" in entry:
                continue
            kid = entry.get("kid")
            if isinstance(kid, str) and kid:
                keys[kid] = jwt.PyJWK(entry, algorithm="ES256").key
    except GatewayConfigurationError:
        raise
    except (OSError, ValueError, KeyError, TypeError, httpx.HTTPError, jwt.PyJWTError):
        raise GatewayConfigurationError(
            "MCP_GATEWAY_JWKS could not be loaded as a JWKS"
        ) from None
    if not keys:
        raise GatewayConfigurationError("MCP_GATEWAY_JWKS holds no EC P-256 public key")
    return keys


class GatewayAssertionVerifier:
    """Verifies assertions from one gateway issuer for one core audience."""

    def __init__(
        self,
        issuer: str,
        audience: str,
        jwks_source: str,
    ):
        self.issuer = issuer
        self.audience = audience
        self._source = jwks_source
        self._lock = threading.Lock()
        # Loaded at construction so a missing or malformed JWKS fails the boot.
        self._keys = _read_jwks(jwks_source)
        self._refreshed_at = time.monotonic()

    def verify(self, token: str) -> Optional[dict[str, str]]:
        """The asserted identity, or None when the assertion does not verify.

        Raises UnknownKeyId for an unknown kid, so the caller can refresh the
        keys (off the event loop) and try once more.
        """
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            return None
        if header.get("alg") != "ES256" or header.get("typ") != ASSERTION_TYP:
            return None
        key = self._keys.get(header.get("kid"))
        if key is None:
            raise UnknownKeyId()
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=["ES256"],
                audience=self.audience,
                issuer=self.issuer,
                leeway=CLOCK_SKEW_SECONDS,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError:
            return None
        if not isinstance(claims["iat"], int) or not isinstance(claims["exp"], int):
            return None
        if claims["exp"] - claims["iat"] > MAX_LIFETIME_SECONDS:
            return None
        sub = claims["sub"]
        if not isinstance(sub, str) or not sub:
            return None
        identity = {
            "sub": sub,
            "email": str(claims.get("email") or ""),
            "idp": str(claims.get("idp") or ""),
            "scope": str(claims.get("scope") or ""),
        }
        if claims.get("name"):
            identity["name"] = str(claims["name"])
        return identity

    def refresh(self) -> bool:
        """Refetch a URL JWKS if the refresh interval allows; True when reloaded."""
        if not self._source.startswith("https://"):
            return False
        with self._lock:
            now = time.monotonic()
            if now - self._refreshed_at < JWKS_REFRESH_INTERVAL_SECONDS:
                return False
            self._refreshed_at = now
            try:
                self._keys = _read_jwks(self._source)
            except GatewayConfigurationError:
                logger.warning("Gateway JWKS refresh failed; keeping the cached keys")
                return False
            return True


def build_gateway_verifier(config) -> Optional[GatewayAssertionVerifier]:
    """The verifier for ``config``, or None when gateway verification is not configured."""
    if not config.gateway_verification_configured:
        return None
    return GatewayAssertionVerifier(
        config.mcp_gateway_issuer, config.mcp_gateway_audience, config.mcp_gateway_jwks
    )


class GatewayAssertionStripMiddleware:
    """Remove the assertion header from every request, outermost.

    With ``capture`` (gateway verification configured) the value is moved into
    the scope for the auth middleware to verify; without it the header is
    dropped unread. Either way nothing further in can see a client-sent copy.
    """

    def __init__(self, app: ASGIApp, capture: bool):
        self.app = app
        self._capture = capture

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] in ("http", "websocket"):
            headers = list(scope.get("headers") or [])
            values = [v for k, v in headers if k.lower() == _HEADER_BYTES]
            if values:
                scope["headers"] = [h for h in headers if h[0].lower() != _HEADER_BYTES]
            scope.pop(GATEWAY_ASSERTION_SCOPE_KEY, None)
            if values and self._capture:
                # More than one copy is ambiguous; an empty value never verifies.
                scope[GATEWAY_ASSERTION_SCOPE_KEY] = (
                    values[0].decode("latin-1") if len(values) == 1 else ""
                )
        await self.app(scope, receive, send)
