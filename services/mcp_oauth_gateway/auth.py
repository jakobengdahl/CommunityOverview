"""
OAuth 2.1 Authorization Code + PKCE flow with Google as Identity Provider.

Responsibilities:
- Build the Google OIDC authorization redirect URL
- Handle the Google callback, verify the ID token, and check the allowlist
- Hold started authorizations server-side, keyed by an opaque state id
- Issue short-lived authorization codes (stored in-memory with TTL)
- Exchange authorization codes + PKCE verifiers for resource-bound gateway JWTs
- Mint the per-request core assertion that names the end user to the upstream
"""

import base64
import hashlib
import json
import logging
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

import httpx2 as httpx
import jwt
from jwt import PyJWKClient, PyJWTError

import config

logger = logging.getLogger(__name__)

# Lazily-initialised JWKS client for verifying Google ID token signatures.
# Constructed on first use (not at import) so tests can patch it and so a
# transient DNS failure at import time never crashes the service.
_google_jwks_client: Optional[PyJWKClient] = None


def _get_google_jwks_client() -> PyJWKClient:
    global _google_jwks_client
    if _google_jwks_client is None:
        _google_jwks_client = PyJWKClient(config.GOOGLE_JWKS_URL)
    return _google_jwks_client

# ---------------------------------------------------------------------------
# In-memory authorization code store
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class VerifiedIdentity:
    """A user as the identity provider verified them."""

    idp: str
    subject: str
    email: str

    @property
    def sub(self) -> str:
        # Namespaced by provider so two providers can never collide on one subject.
        return f"{self.idp}:{self.subject}"


@dataclass
class AuthCode:
    identity: VerifiedIdentity
    code_challenge: str          # Base64url-encoded SHA-256 of code_verifier
    redirect_uri: str
    client_id: str
    resource: str
    scope: str
    issued_at: float = field(default_factory=time.time)
    used: bool = False

    def is_expired(self) -> bool:
        return (time.time() - self.issued_at) > config.AUTH_CODE_TTL_SECONDS


# Map from auth_code string -> AuthCode
_code_store: Dict[str, AuthCode] = {}


def _prune_expired_codes() -> None:
    """Remove expired entries to prevent unbounded memory growth."""
    expired = [k for k, v in _code_store.items() if v.is_expired()]
    for k in expired:
        del _code_store[k]


# ---------------------------------------------------------------------------
# Server-side pending authorizations
# ---------------------------------------------------------------------------

@dataclass
class PendingAuthorization:
    """An /authorize request waiting for the identity provider's callback.

    Only its opaque id travels through the provider as ``state``, so nothing the
    callback acts on can be altered on the way.
    """

    client_id: str
    redirect_uri: str
    client_state: str
    code_challenge: str
    resource: str
    scope: str
    nonce: str
    created_at: float = field(default_factory=time.time)

    def is_expired(self) -> bool:
        return (time.time() - self.created_at) > config.PENDING_AUTHORIZATION_TTL_SECONDS


_pending_store: Dict[str, PendingAuthorization] = {}


class PendingAuthorizationsFull(Exception):
    """The pending-authorization store is at ``GATEWAY_MAX_PENDING_AUTHORIZATIONS``."""


def start_pending_authorization(pending: PendingAuthorization) -> str:
    """Store *pending* and return the opaque id to pass upstream as ``state``.

    Refuses rather than evicts when full, so a flood cannot cancel logins
    already waiting at the identity provider.
    """
    for key in [k for k, v in _pending_store.items() if v.is_expired()]:
        del _pending_store[key]
    if len(_pending_store) >= config.GATEWAY_MAX_PENDING_AUTHORIZATIONS:
        raise PendingAuthorizationsFull()
    state_id = secrets.token_urlsafe(32)
    _pending_store[state_id] = pending
    return state_id


def take_pending_authorization(state_id: str) -> Optional[PendingAuthorization]:
    """Remove and return the pending authorization for *state_id* (single use)."""
    pending = _pending_store.pop(state_id, None)
    if pending is None or pending.is_expired():
        return None
    return pending


def resolve_resource(resource: str) -> Optional[str]:
    """The MCP resource a request names, ``/mcp`` when absent; None when unknown (invalid_target)."""
    if not resource:
        return config.MCP_RESOURCE
    return resource if resource in config.MCP_RESOURCES else None


def grant_scope(requested: str) -> str:
    """Scopes granted for a requested ``scope`` string.

    Requested MCP scopes are granted as asked. A request naming none of them
    (absent, or the ``openid email profile`` the gateway used to advertise) gets
    all of them, so existing connectors keep full access.
    """
    asked = [s for s in config.MCP_SCOPES if s in requested.split()]
    return " ".join(asked or config.MCP_SCOPES)


# ---------------------------------------------------------------------------
# PKCE helpers
# ---------------------------------------------------------------------------

def compute_s256_challenge(verifier: str) -> str:
    """Return the S256 code_challenge for a given code_verifier.

    challenge = BASE64URL(SHA256(ASCII(verifier)))
    """
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


# RFC 7636 §4.1: 43-128 characters from the unreserved set.
_CODE_VERIFIER_RE = re.compile(r"[A-Za-z0-9\-._~]{43,128}")


def is_valid_code_verifier(code_verifier: str) -> bool:
    return _CODE_VERIFIER_RE.fullmatch(code_verifier) is not None


def verify_pkce(code_verifier: str, stored_challenge: str) -> bool:
    """Return True when SHA256(code_verifier) matches the stored challenge."""
    if not is_valid_code_verifier(code_verifier):
        return False
    computed = compute_s256_challenge(code_verifier)
    return computed == stored_challenge


# ---------------------------------------------------------------------------
# Google OIDC redirect
# ---------------------------------------------------------------------------

def build_google_auth_url(
    state: str,
    nonce: str,
) -> str:
    """Build the Google OIDC authorization URL that we redirect the user to."""
    params = {
        "client_id": config.GOOGLE_OAUTH_CLIENT_ID,
        "redirect_uri": config.PUBLIC_BASE_URL + "/callback",
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "access_type": "online",
        "prompt": "select_account",
    }
    query_string = "&".join(f"{k}={v}" for k, v in params.items())
    return f"{config.GOOGLE_AUTH_URL}?{query_string}"


# ---------------------------------------------------------------------------
# Google token exchange
# ---------------------------------------------------------------------------

async def exchange_google_code(
    google_code: str, expected_nonce: Optional[str] = None
) -> Optional[VerifiedIdentity]:
    """Exchange Google authorization code for an ID token.

    The ID token's signature is verified against Google's JWKS and its
    ``aud`` / ``iss`` / ``exp`` claims are enforced. When ``expected_nonce`` is
    supplied, the token's ``nonce`` claim must match it (OIDC replay defence).

    Returns the verified identity on success, or None on failure.
    """
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            config.GOOGLE_TOKEN_URL,
            data={
                "code": google_code,
                "client_id": config.GOOGLE_OAUTH_CLIENT_ID,
                "client_secret": config.GOOGLE_OAUTH_CLIENT_SECRET,
                "redirect_uri": config.PUBLIC_BASE_URL + "/callback",
                "grant_type": "authorization_code",
            },
            headers={"Accept": "application/json"},
            timeout=10,
        )

    if resp.status_code != 200:
        logger.warning("Google token exchange failed: %s %s", resp.status_code, resp.text)
        return None

    token_data = resp.json()
    id_token = token_data.get("id_token")
    if not id_token:
        logger.warning("No id_token in Google response")
        return None

    # Verify the ID token's signature against Google's published keys and
    # enforce the standard OIDC claims. This is defence-in-depth on top of the
    # TLS-protected code exchange, and (unlike the previous unverified decode)
    # gives us real aud/iss/exp guarantees.
    try:
        signing_key = _get_google_jwks_client().get_signing_key_from_jwt(id_token)
        claims = jwt.decode(
            id_token,
            signing_key.key,
            algorithms=["RS256"],
            audience=config.GOOGLE_OAUTH_CLIENT_ID,
            issuer=list(config.GOOGLE_ISSUERS),
        )
    except Exception as exc:
        logger.warning("Could not verify Google ID token: %s", exc)
        return None

    if expected_nonce is not None and claims.get("nonce") != expected_nonce:
        logger.warning("Google ID token nonce mismatch")
        return None

    email = claims.get("email")
    subject = claims.get("sub")
    if not email or not subject:
        logger.warning("No email or sub claim in Google ID token")
        return None

    email_verified = claims.get("email_verified", False)
    if not email_verified:
        logger.warning("Google email not verified for: %s", email)
        return None

    return VerifiedIdentity(idp="google", subject=str(subject), email=email.lower())


# ---------------------------------------------------------------------------
# Allowlist check
# ---------------------------------------------------------------------------

def is_user_allowed(email: str) -> bool:
    """Return True when the email is in the configured allowlist."""
    return email.lower() in config.TEST_USERS


# ---------------------------------------------------------------------------
# Authorization code issuance
# ---------------------------------------------------------------------------

def issue_auth_code(
    identity: VerifiedIdentity,
    code_challenge: str,
    redirect_uri: str,
    *,
    client_id: str,
    resource: str,
    scope: str,
) -> str:
    """Create a one-time authorization code and store it with metadata."""
    _prune_expired_codes()
    code = str(uuid.uuid4())
    _code_store[code] = AuthCode(
        identity=identity,
        code_challenge=code_challenge,
        redirect_uri=redirect_uri,
        client_id=client_id,
        resource=resource,
        scope=scope,
    )
    logger.info("Issued auth code for %s", identity.email)
    return code


# ---------------------------------------------------------------------------
# Token exchange (code + PKCE → gateway JWT)
# ---------------------------------------------------------------------------

class TokenError(Exception):
    """A token request refused with the RFC 6749 / RFC 8707 ``error`` code."""

    def __init__(self, error: str):
        super().__init__(error)
        self.error = error


def exchange_code_for_token(
    code: str,
    code_verifier: str,
    redirect_uri: str,
    *,
    client_id: str,
    resource: str = "",
) -> Tuple[str, str]:
    """Validate the code against PKCE, redirect_uri, client_id and resource; return (JWT, scope).

    Raises TokenError(``invalid_grant``) for a code that does not check out, and
    TokenError(``invalid_target``) for a ``resource`` other than the authorized one.
    """
    _prune_expired_codes()

    entry = _code_store.get(code)
    if entry is None:
        logger.warning("Auth code not found")
        raise TokenError("invalid_grant")

    if entry.used:
        logger.warning("Auth code already used for: %s", entry.identity.email)
        raise TokenError("invalid_grant")

    if entry.is_expired():
        logger.warning("Auth code expired for: %s", entry.identity.email)
        del _code_store[code]
        raise TokenError("invalid_grant")

    if not verify_pkce(code_verifier, entry.code_challenge):
        logger.warning("PKCE verification failed for: %s", entry.identity.email)
        raise TokenError("invalid_grant")

    # RFC 6749 §4.1.3: redirect_uri and client_id must match the authorization request
    if redirect_uri != entry.redirect_uri or client_id != entry.client_id:
        logger.warning("redirect_uri or client_id mismatch for: %s", entry.identity.email)
        raise TokenError("invalid_grant")

    # RFC 8707: a resource on the token request must be the one authorized.
    if resource and resource != entry.resource:
        logger.warning("resource mismatch for: %s", entry.identity.email)
        raise TokenError("invalid_target")

    # Mark as used before issuing the token (prevent replay)
    entry.used = True

    now = int(time.time())
    claims = {
        "iss": config.PUBLIC_BASE_URL,
        "sub": entry.identity.sub,
        "email": entry.identity.email,
        "idp": entry.identity.idp,
        "scope": entry.scope,
        "client_id": entry.client_id,
        "aud": entry.resource,
        "iat": now,
        "exp": now + config.ACCESS_TOKEN_TTL_SECONDS,
        "jti": str(uuid.uuid4()),
    }

    token = jwt.encode(claims, config.GW_JWT_SIGNING_KEY, algorithm=config.JWT_ALGORITHM)
    logger.info("Issued access token for %s", entry.identity.email)
    return token, entry.scope


# ---------------------------------------------------------------------------
# JWT validation (used by the proxy middleware)
# ---------------------------------------------------------------------------

def validate_token(token: str) -> Optional[Dict]:
    """Decode and verify a gateway JWT.

    Accepts an ``aud`` of either MCP resource, and of the gateway base URL that
    tokens issued before resource binding carry, so connectors already holding
    one keep working until it expires.

    Returns the claims dict on success, or None if the token is invalid or expired.
    """
    try:
        claims = jwt.decode(
            token,
            config.GW_JWT_SIGNING_KEY,
            algorithms=[config.JWT_ALGORITHM],
            audience=[*config.MCP_RESOURCES, config.PUBLIC_BASE_URL],
        )
        return claims
    except PyJWTError as exc:
        logger.debug("Token validation failed: %s", exc)
        return None


def token_email(claims: Dict) -> str:
    """The verified email a token was issued for (legacy tokens carry it as ``sub``)."""
    return str(claims.get("email") or claims.get("sub") or "")


# ---------------------------------------------------------------------------
# Core assertion (X-CommunityOverview-Gateway-Assertion)
# ---------------------------------------------------------------------------

CORE_ASSERTION_TYP = "co-gw+jwt"


def can_assert_identity(claims: Dict) -> bool:
    """True when a token names a provider identity a core assertion can carry.

    Tokens issued before identities were namespaced hold only an email as
    ``sub`` and no ``idp``; they cannot be asserted, never as the bare email.
    """
    return bool(claims.get("idp")) and str(claims.get("sub", "")).startswith(
        f"{claims.get('idp')}:"
    )


def mint_core_assertion(claims: Dict) -> str:
    """Sign a short-lived ES256 assertion of the token's user for the core instance."""
    signing_key = config.GW_SIGNING_KEYS[0]
    now = int(time.time())
    payload = {
        "iss": config.PUBLIC_BASE_URL,
        "aud": config.GATEWAY_CORE_AUDIENCE,
        "sub": claims["sub"],
        "email": claims.get("email", ""),
        "idp": claims["idp"],
        "scope": claims.get("scope") or " ".join(config.MCP_SCOPES),
        "iat": now,
        "exp": now + config.CORE_ASSERTION_TTL_SECONDS,
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(
        payload,
        signing_key.key,
        algorithm="ES256",
        headers={"typ": CORE_ASSERTION_TYP, "kid": signing_key.key_id},
    )


def public_jwks() -> Dict:
    """The public halves of GW_SIGNING_KEYS, active key first."""
    keys = []
    for signing_key in config.GW_SIGNING_KEYS:
        public = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(signing_key.key.public_key()))
        public.update({"kid": signing_key.key_id, "alg": "ES256", "use": "sig"})
        keys.append(public)
    return {"keys": keys}
