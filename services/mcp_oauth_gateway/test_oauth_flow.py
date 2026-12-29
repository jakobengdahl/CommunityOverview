# covers: services/mcp_oauth_gateway/main.py, services/mcp_oauth_gateway/proxy.py, services/mcp_oauth_gateway/auth.py, services/mcp_oauth_gateway/config.py
"""
Tests for the MCP OAuth Gateway – focus on redirect_uri handling.

Uses unittest.mock to isolate from Google OIDC and config env vars.
"""

import asyncio
import hashlib
import base64
import importlib
import json
import logging
import os
import re
import subprocess
import sys
import time
import unittest
import urllib.parse
from unittest.mock import AsyncMock, patch, MagicMock

import jwt
import pytest

# Set required env vars before importing config (it reads them at import time)
os.environ.setdefault("GOOGLE_OAUTH_CLIENT_ID", "test-client-id")
os.environ.setdefault("GOOGLE_OAUTH_CLIENT_SECRET", "test-secret")
os.environ.setdefault("GW_JWT_SIGNING_KEY", "test-jwt-key-at-least-32-chars!!")
os.environ.setdefault("TEST_USERS", "alice@example.com,bob@example.com")
os.environ.setdefault("UPSTREAM_MCP_BASE_URL", "http://localhost:9000")
os.environ.setdefault("PUBLIC_BASE_URL", "https://gateway.example.com")
os.environ.setdefault("GATEWAY_REDIRECT_URIS", "https://chatgpt.com/connector_platform_oauth_redirect,https://claude.ai/api/mcp/auth_callback,https://a/cb")
os.environ.setdefault("GATEWAY_API_KEY", "static-test-api-key")

import auth
import config
from fastapi.testclient import TestClient
from main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def _fresh_authorize_state():
    """Every test starts with an empty /authorize rate budget and pending store."""
    import main

    main._authorize_buckets.clear()
    auth._pending_store.clear()


def _issue_code(email, code_challenge, redirect_uri, client_id="", resource=None, scope=None):
    """Issue a code for *email* as a Google identity, bypassing /authorize."""
    identity = auth.VerifiedIdentity("google", "sub-" + email.split("@")[0], email)
    return auth.issue_auth_code(
        identity, code_challenge=code_challenge, redirect_uri=redirect_uri, client_id=client_id,
        resource=resource or config.MCP_RESOURCE, scope=scope or " ".join(config.MCP_SCOPES),
    )


def _exchange(code, verifier, redirect_uri, client_id="", resource=""):
    """The access token for *code*, or None when the exchange is refused."""
    try:
        token, _scope = auth.exchange_code_for_token(
            code, verifier, redirect_uri, client_id=client_id, resource=resource,
        )
    except auth.TokenError:
        return None
    return token


def _make_pkce_pair():
    """Generate a code_verifier and its S256 code_challenge."""
    verifier = "test-verifier-that-is-long-enough-for-pkce-requirements"
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


# RFC 7636 §4.1 unreserved characters, the full code_verifier alphabet.
_UNRESERVED = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)

# Non-ASCII characters a Unicode-aware pattern (re.I case folding, \d, \w)
# would accept as unreserved: KELVIN SIGN, LONG S, I WITH DOT ABOVE,
# DOTLESS I, ARABIC-INDIC DIGIT ONE, FULLWIDTH A.
_UNICODE_LOOKALIKES = ("\u212a", "\u017f", "\u0130", "\u0131", "\u0661", "\uff21")


# RSA keypair used to sign fake Google ID tokens in tests. The gateway verifies
# these against a mocked JWKS client that returns the matching public key.
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402

_GOOGLE_TEST_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _private_jwk(kid):
    from cryptography.hazmat.primitives.asymmetric import ec

    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(ec.generate_private_key(ec.SECP256R1())))
    return {**jwk, "kid": kid}


# An active and a retiring core-assertion key, as GW_SIGNING_KEYS holds them.
_SIGNING_KEYS = json.dumps([_private_jwk("active"), _private_jwk("retiring")])


def _make_google_id_token(**overrides) -> str:
    """Sign a Google-style ID token (RS256) with the test key."""
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "sub": "1234",
        "aud": config.GOOGLE_OAUTH_CLIENT_ID,
        "email": "alice@example.com",
        "email_verified": True,
        "iat": now,
        "exp": now + 3600,
    }
    claims.update(overrides)
    return jwt.encode(claims, _GOOGLE_TEST_KEY, algorithm="RS256")


def _mock_google_token_exchange(id_token: str):
    """Return a patch context that fakes Google's token endpoint + JWKS.

    The httpx client yields ``id_token``; the JWKS client returns the public
    half of ``_GOOGLE_TEST_KEY`` so signature verification succeeds.
    """
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {"id_token": id_token}
    mock_client = AsyncMock()
    mock_client.post.return_value = mock_resp
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = False

    signing_key = MagicMock()
    signing_key.key = _GOOGLE_TEST_KEY.public_key()
    jwks_client = MagicMock()
    jwks_client.get_signing_key_from_jwt.return_value = signing_key

    return mock_client, jwks_client


class TestGatewayProxyAuth(unittest.TestCase):
    """Tests for bearer auth on the proxy endpoints."""

    def test_static_api_key_allows_request_without_jwt(self):
        with patch("proxy.proxy_sse", new=AsyncMock(return_value=MagicMock(status_code=200))):
            resp = client.get("/sse", headers={"Authorization": "Bearer static-test-api-key"})
        assert resp.status_code == 200

    def test_non_matching_api_key_falls_back_to_jwt_validation(self):
        with patch("auth.validate_token", return_value={"sub": "alice@example.com"}) as mock_validate:
            with patch("proxy.proxy_sse", new=AsyncMock(return_value=MagicMock(status_code=200))):
                resp = client.get("/sse", headers={"Authorization": "Bearer wrong-key"})
        assert resp.status_code == 200
        mock_validate.assert_called_once_with("wrong-key")

    def test_invalid_non_matching_api_key_is_rejected(self):
        with patch("auth.validate_token", return_value=None) as mock_validate:
            resp = client.get("/sse", headers={"Authorization": "Bearer wrong-key"})
        assert resp.status_code == 401
        mock_validate.assert_called_once_with("wrong-key")

    def test_absent_gateway_api_key_skips_static_check(self):
        with patch.object(config, "GATEWAY_API_KEY", None):
            with patch("auth.validate_token", return_value={"sub": "alice@example.com"}) as mock_validate:
                with patch("proxy.proxy_sse", new=AsyncMock(return_value=MagicMock(status_code=200))):
                    resp = client.get("/sse", headers={"Authorization": "Bearer static-test-api-key"})
        assert resp.status_code == 200
        mock_validate.assert_called_once_with("static-test-api-key")


class TestStreamableHttpTransport(unittest.TestCase):
    """POST/GET/DELETE /mcp — Streamable HTTP transport (MCP ≥ 2025-03-26)."""

    def test_post_mcp_requires_auth(self):
        resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert resp.status_code == 401

    def test_post_mcp_is_proxied_when_authorized(self):
        with patch("proxy.proxy_streamable_http",
                   new=AsyncMock(return_value=MagicMock(status_code=200))) as proxied:
            resp = client.post(
                "/mcp",
                headers={"Authorization": "Bearer static-test-api-key"},
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            )
        assert resp.status_code == 200
        proxied.assert_awaited_once()

    def test_get_and_delete_mcp_are_proxied(self):
        for method in ("get", "delete"):
            with patch("proxy.proxy_streamable_http",
                       new=AsyncMock(return_value=MagicMock(status_code=200))) as proxied:
                resp = getattr(client, method)(
                    "/mcp", headers={"Authorization": "Bearer static-test-api-key"}
                )
            assert resp.status_code == 200, method
            proxied.assert_awaited_once()

    def test_upstream_is_asked_for_the_trailing_slash_path(self):
        """The bare mount path would 307 to /mcp/ carrying the upstream's own host."""
        import proxy as proxy_module

        captured = {}

        def fake_build_request(method, url, **kwargs):
            captured["method"] = method
            captured["url"] = url
            captured["params"] = kwargs["params"]
            return MagicMock()

        import httpx2 as httpx
        from starlette.datastructures import QueryParams

        upstream_resp = MagicMock()
        upstream_resp.headers = httpx.Headers({"content-type": "application/json"})
        upstream_resp.status_code = 200
        upstream_resp.aread = AsyncMock(return_value=b"{}")
        upstream_resp.aclose = AsyncMock()

        with patch.object(proxy_module._client, "build_request", side_effect=fake_build_request):
            with patch.object(proxy_module._client, "send",
                              new=AsyncMock(return_value=upstream_resp)):
                request = MagicMock()
                request.method = "POST"
                request.query_params = QueryParams("tools=core")
                request.headers = {}
                request.body = AsyncMock(return_value=b"{}")
                asyncio.run(proxy_module.proxy_streamable_http(request))

        assert captured["url"] == config.UPSTREAM_MCP_BASE_URL + "/mcp/"
        assert captured["params"] == [("tools", "core")]

    def test_redirect_to_the_upstream_host_is_rewritten_to_the_gateway(self):
        import httpx2 as httpx

        import proxy as proxy_module

        upstream = config.UPSTREAM_MCP_BASE_URL.rstrip("/")
        headers = httpx.Headers({"location": f"{upstream}/mcp/?session_id=abc"})
        filtered = proxy_module._response_headers(headers)
        assert filtered["location"] == (
            config.PUBLIC_BASE_URL.rstrip("/") + "/mcp/?session_id=abc"
        )

    def test_redirect_to_an_unrelated_host_is_left_alone(self):
        import httpx2 as httpx

        import proxy as proxy_module

        headers = httpx.Headers({"location": "https://example.com/elsewhere"})
        filtered = proxy_module._response_headers(headers)
        assert filtered["location"] == "https://example.com/elsewhere"

    def test_session_id_header_survives_the_response_filter(self):
        import httpx2 as httpx

        import proxy as proxy_module

        headers = httpx.Headers({
            "content-type": "application/json",
            "content-length": "12",
            "mcp-session-id": "abc-123",
        })
        filtered = proxy_module._response_headers(headers)
        assert filtered["mcp-session-id"] == "abc-123"
        assert "content-length" not in {k.lower() for k in filtered}


CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"


def _authorize(**overrides):
    _, challenge = _make_pkce_pair()
    params = {
        "client_id": "chatgpt",
        "redirect_uri": CLAUDE_CALLBACK,
        "state": "client-state",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    params.update(overrides)
    return client.get("/authorize", params=params, follow_redirects=False)


def _redirect_params(resp):
    query = urllib.parse.urlparse(resp.headers["location"]).query
    return dict(urllib.parse.parse_qsl(query))


class TestAuthorizeEndpoint(unittest.TestCase):
    """GET /authorize resolves the client and its redirect URI before going upstream."""

    def setUp(self):
        import main

        main.dcr_clients.clear()

    def test_listed_redirect_uri_goes_to_google_with_opaque_state(self):
        resp = _authorize()
        assert resp.status_code == 302
        assert resp.headers["location"].startswith(config.GOOGLE_AUTH_URL)
        state_id = _redirect_params(resp)["state"]
        pending = auth._pending_store[state_id]
        assert (pending.redirect_uri, pending.client_state) == (CLAUDE_CALLBACK, "client-state")

    def test_rejects_missing_pkce_or_client_id(self):
        assert _authorize(code_challenge="").status_code == 400
        assert _authorize(client_id="").status_code == 400

    def test_burst_from_one_ip_is_throttled_before_creating_pending_state(self):
        import main

        for _ in range(int(main.RATE_CAPACITY)):
            assert _authorize().status_code == 302
        pending = len(auth._pending_store)
        assert _authorize().status_code == 429
        assert len(auth._pending_store) == pending

    def test_full_pending_store_refuses_with_temporarily_unavailable(self):
        with patch.object(config, "GATEWAY_MAX_PENDING_AUTHORIZATIONS", 1):
            assert _authorize().status_code == 302
            resp = _authorize()
        assert resp.headers["location"].startswith(CLAUDE_CALLBACK)
        assert _redirect_params(resp)["error"] == "temporarily_unavailable"
        assert len(auth._pending_store) == 1

    def test_redirect_uri_must_match_a_listed_uri_exactly(self):
        for uri in ("https://evil.example.com/callback", CLAUDE_CALLBACK + "x",
                    CLAUDE_CALLBACK + "?a=1", CLAUDE_CALLBACK + "/", "https://claude.ai/attacker",
                    "http://claude.ai/api/mcp/auth_callback", "https://claude.ai:444/api/mcp/auth_callback",
                    "https://chatgpt.com/any/attacker/chosen/path", config.PUBLIC_BASE_URL + "/callback"):
            assert _authorize(redirect_uri=uri).status_code == 400, uri

    def test_chatgpt_pattern_is_opt_in_and_restricts_callbacks_and_registrations(self):
        import main

        callback = "https://chatgpt.com/connector/oauth/a7IT7u0lbUCB"
        assert _authorize(redirect_uri=callback).status_code == 400
        with patch.object(config, "GATEWAY_REDIRECT_URIS", [config.CHATGPT_REDIRECT_PATTERN]):
            assert _authorize(redirect_uri=callback).status_code == 302
            assert client.post("/register", json={"redirect_uris": [callback]}).status_code == 201
            main.dcr_clients["registered"] = {"redirect_uris": [callback],
                                               "client_id_expires_at": time.time() + 60}
            assert _authorize(client_id="registered", redirect_uri=callback).status_code == 302
            assert _authorize(client_id="registered", redirect_uri=callback + "x").status_code == 400
            for uri in (
                config.CHATGPT_REDIRECT_PATTERN,
                "https://chatgpt.com.evil.com/connector/oauth/abcdef",
                "https://evil.com/connector/oauth/abcdef",
                "https://chatgpt.com/connector/oauth/../abcdef",
                "https://chatgpt.com/connector/oauth/abc%2fdef",
                callback + "/extra", callback + "?x=1", callback + "#fragment",
                "HTTPS://chatgpt.com/connector/oauth/abcdef",
                "https://user@chatgpt.com/connector/oauth/abcdef",
                "https://chatgpt.com:443/connector/oauth/abcdef",
                "https://chatgpt.com/connector/oauth/abcde",
                "https://chatgpt.com/connector/oauth/" + "a" * 65,
            ):
                assert not main._redirect_uri_allowed(uri), uri
            for identifier in ("a" * 6, "a" * 64, "aB_9-x"):
                assert main._redirect_uri_allowed("https://chatgpt.com/connector/oauth/" + identifier)

    def test_loopback_matches_exactly_without_the_flag_and_on_any_port_with_it(self):
        import main

        listed = config.GATEWAY_REDIRECT_URIS + ["http://localhost/callback", "http://localhost:8765/cb"]
        with patch.object(config, "GATEWAY_REDIRECT_URIS", listed):
            assert _authorize(redirect_uri="http://localhost:8765/callback").status_code == 400
            assert _authorize(redirect_uri="http://localhost/callback").status_code == 302
            assert _authorize(redirect_uri="http://localhost:8765/cb").status_code == 302
            assert _authorize(redirect_uri="http://localhost:8766/cb").status_code == 400
            main.dcr_clients["exact"] = {"client_id": "exact", "redirect_uris": ["http://localhost/callback"],
                                         "client_id_expires_at": time.time() + 60}
            assert _authorize(client_id="exact", redirect_uri="http://localhost:8765/cb").status_code == 400
            with patch.object(config, "GATEWAY_ALLOW_LOOPBACK", True):
                assert _authorize(redirect_uri="http://localhost:53682/callback").status_code == 302
                for uri in ("http://localhost:53682/other", "http://localhost:1/x",
                            "https://localhost:53682/callback", "http://127.0.0.1:53682/callback",
                            "http://user@localhost:53682/callback", "http://localhost:5\\evil.com/callback",
                            "http://localhost:x/callback"):
                    assert _authorize(redirect_uri=uri).status_code == 400, uri
                resp = client.post("/register", json={"redirect_uris": ["http://localhost:1/x"]})
                assert resp.status_code == 400
                main.dcr_clients["cc"] = {"client_id": "cc", "redirect_uris": ["http://localhost/callback"],
                                          "client_id_expires_at": time.time() + 60}
                assert _authorize(client_id="cc", redirect_uri="http://localhost:9/callback").status_code == 302

    def test_registered_client_is_held_to_its_own_redirect_uris(self):
        import main

        main.dcr_clients["reg"] = {"client_id": "reg", "redirect_uris": ["https://a/cb"],
                                   "client_id_expires_at": time.time() + 60}
        assert _authorize(client_id="reg", redirect_uri=CLAUDE_CALLBACK).status_code == 400
        assert _authorize(client_id="reg", redirect_uri="https://a/cb").status_code == 302

    def test_unknown_client_is_refused_when_unknown_clients_are_off(self):
        with patch.object(config, "GATEWAY_ACCEPT_UNKNOWN_CLIENTS", False):
            assert _authorize(client_id="never-registered").status_code == 400

    def test_unknown_resource_redirects_invalid_target_with_iss(self):
        for resource in ("https://elsewhere.example.com/mcp", config.PUBLIC_BASE_URL + "/public/mcp"):
            resp = _authorize(resource=resource)
            assert resp.status_code == 302
            params = _redirect_params(resp)
            assert resp.headers["location"].startswith(CLAUDE_CALLBACK + "?")
            assert params["error"] == "invalid_target"
            assert params["iss"] == config.PUBLIC_BASE_URL
            assert params["state"] == "client-state"


class TestAuthorizationCodeFlow(unittest.TestCase):
    """authorize -> callback -> token, end to end with the Google exchange faked."""

    ALICE = auth.VerifiedIdentity("google", "1234", "alice@example.com")

    def _callback(self, authorize_resp, identity=ALICE, **params):
        state_id = _redirect_params(authorize_resp)["state"]
        with patch("auth.exchange_google_code", new=AsyncMock(return_value=identity)):
            return client.get("/callback", params={"code": "g", "state": state_id, **params},
                              follow_redirects=False)

    def test_success_redirect_carries_iss_and_token_is_bound_to_the_resource(self):
        verifier, _ = _make_pkce_pair()
        resp = self._callback(_authorize(resource=config.MCP_SSE_RESOURCE, scope="mcp:read"))
        params = _redirect_params(resp)
        assert params["iss"] == config.PUBLIC_BASE_URL
        assert params["state"] == "client-state"
        token_resp = client.post("/token", data={
            "grant_type": "authorization_code", "code": params["code"], "code_verifier": verifier,
            "redirect_uri": CLAUDE_CALLBACK, "client_id": "chatgpt",
            "resource": config.MCP_SSE_RESOURCE,
        })
        assert token_resp.status_code == 200, token_resp.text
        assert token_resp.headers["cache-control"] == "no-store"
        claims = auth.validate_token(token_resp.json()["access_token"])
        assert claims["aud"] == config.MCP_SSE_RESOURCE
        assert claims["sub"] == "google:1234"
        assert (claims["scope"], claims["client_id"]) == ("mcp:read", "chatgpt")

    def test_error_redirects_carry_iss_and_state(self):
        cases = (
            ({"error": "access_denied"}, self.ALICE),
            ({}, None),
            ({}, auth.VerifiedIdentity("google", "9", "mallory@example.com")),
        )
        for extra, identity in cases:
            resp = self._callback(_authorize(), identity=identity, **extra)
            assert resp.status_code == 302, extra
            params = _redirect_params(resp)
            assert params["error"] == "access_denied", (extra, identity)
            assert params["iss"] == config.PUBLIC_BASE_URL
            assert params["state"] == "client-state"
            assert "code" not in params

    def test_pending_state_is_single_use_and_unknown_state_is_refused(self):
        authorize_resp = _authorize()
        assert self._callback(authorize_resp).status_code == 302
        assert self._callback(authorize_resp).status_code == 400
        resp = client.get("/callback", params={"code": "g", "state": "forged"}, follow_redirects=False)
        assert resp.status_code == 400


class TestTokenEndpointRedirectUri(unittest.TestCase):
    """Tests for redirect_uri validation in POST /token."""

    def _issue_code(self, redirect_uri: str) -> tuple:
        """Helper: issue an auth code with a given redirect_uri and return (code, verifier)."""
        verifier, challenge = _make_pkce_pair()
        code = _issue_code(
            email="alice@example.com",
            code_challenge=challenge,
            redirect_uri=redirect_uri,
        )
        return code, verifier

    def test_matching_redirect_uri_succeeds(self):
        """Token exchange should succeed when redirect_uri matches."""
        redirect = "https://chatgpt.com/aip/plugin-abc/oauth/callback"
        code, verifier = self._issue_code(redirect)

        resp = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": redirect,
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "access_token" in body
        assert body["token_type"] == "Bearer"

    def test_mismatched_redirect_uri_fails(self):
        """Token exchange should fail when redirect_uri does not match."""
        code, verifier = self._issue_code("https://chatgpt.com/callback")

        resp = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": "https://evil.com/steal",
            },
        )
        assert resp.status_code == 400

    def test_missing_redirect_uri_fails(self):
        """Token exchange should fail when redirect_uri is omitted."""
        code, verifier = self._issue_code("https://chatgpt.com/callback")

        resp = client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                # redirect_uri intentionally omitted
            },
        )
        assert resp.status_code == 400

    def test_json_body_also_works(self):
        """Token endpoint should accept JSON bodies with redirect_uri."""
        redirect = "https://other-client.example.com/cb"
        code, verifier = self._issue_code(redirect)

        resp = client.post(
            "/token",
            json={
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": redirect,
            },
        )
        assert resp.status_code == 200
        assert "access_token" in resp.json()


class TestTokenEndpointMalformedBody(unittest.TestCase):
    """POST /token answers an unparseable body with invalid_request, not a 500."""

    def _assert_invalid_request(self, resp):
        assert resp.status_code == 400, resp.text
        assert resp.json()["error"] == "invalid_request"

    def test_malformed_json_is_invalid_request(self):
        resp = client.post(
            "/token",
            content=b'{"grant_type": "authorization_code",',
            headers={"Content-Type": "application/json"},
        )
        self._assert_invalid_request(resp)

    def test_non_utf8_json_body_is_invalid_request(self):
        resp = client.post(
            "/token",
            content=b"\xff\xfe{",
            headers={"Content-Type": "application/json"},
        )
        self._assert_invalid_request(resp)

    def test_deeply_nested_json_is_invalid_request(self):
        for payload in (b"[" * 100000 + b"]" * 100000,
                        b'{"code": ' + b"[" * 100000 + b"]" * 100000 + b"}"):
            resp = client.post(
                "/token", content=payload, headers={"Content-Type": "application/json"},
            )
            self._assert_invalid_request(resp)

    def test_non_object_json_is_invalid_request(self):
        for payload in (b"[1, 2]", b'"authorization_code"', b"42", b"null"):
            resp = client.post(
                "/token", content=payload, headers={"Content-Type": "application/json"},
            )
            self._assert_invalid_request(resp)

    def test_non_string_field_is_invalid_request(self):
        verifier, challenge = _make_pkce_pair()
        redirect = "https://chatgpt.com/callback"
        code = _issue_code(
            email="alice@example.com", code_challenge=challenge, redirect_uri=redirect,
        )
        body = {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect,
        }
        for field, bad in (("code", [code]), ("code_verifier", {"v": 1}),
                           ("redirect_uri", 7), ("grant_type", ["authorization_code"])):
            resp = client.post("/token", json={**body, field: bad})
            self._assert_invalid_request(resp)
        # The code was never consumed by the rejected requests.
        assert client.post("/token", json=body).status_code == 200

    def _issue(self):
        verifier, challenge = _make_pkce_pair()
        redirect = "https://chatgpt.com/callback"
        code = _issue_code(
            email="alice@example.com", code_challenge=challenge, redirect_uri=redirect,
        )
        return {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect,
        }

    def test_code_verifier_outside_rfc7636_is_invalid_request(self):
        body = self._issue()
        valid = body["code_verifier"]
        bad_verifiers = (
            "\u00e9" * 43,           # non-ASCII: used to raise UnicodeEncodeError -> 500
            valid + "\u00e9",
            "a" * 42,                 # one below the minimum length
            "a" * 129,                # one above the maximum length
            valid + " ",
            valid + "\n",
            valid + "+",
            valid[:-1] + "/",
        )
        for bad in bad_verifiers:
            for send in (lambda b: client.post("/token", json=b),
                         lambda b: client.post("/token", data=b)):
                resp = send({**body, "code_verifier": bad})
                self._assert_invalid_request(resp)
        assert client.post("/token", data=body).status_code == 200

    def _assert_rejected_without_consuming_code(self, bad):
        # A fresh code per probe: a validation step that ran after the code was
        # consumed would still answer 400, and only the follow-up exchange shows it.
        for send in (lambda b: client.post("/token", json=b),
                     lambda b: client.post("/token", data=b)):
            body = self._issue()
            resp = send({**body, "code_verifier": bad})
            assert resp.status_code == 400, (repr(bad), resp.text)
            assert resp.json()["error"] == "invalid_request", (repr(bad), resp.text)
            assert send(body).status_code == 200, repr(bad)

    def test_every_ascii_char_outside_unreserved_is_invalid_request(self):
        valid = self._issue()["code_verifier"]
        for c in map(chr, range(128)):
            if c in _UNRESERVED:
                continue
            with self.subTest(char=repr(c)):
                self._assert_rejected_without_consuming_code(valid[:20] + c + valid[21:])

    def test_unicode_lookalikes_of_unreserved_chars_are_invalid_request(self):
        for c in _UNICODE_LOOKALIKES:
            with self.subTest(char=repr(c)):
                self._assert_rejected_without_consuming_code(c * 43)

    def test_verifier_with_every_unreserved_char_is_accepted(self):
        verifier = _UNRESERVED
        assert len(verifier) == 66
        for encoding in ("data", "json"):
            code = _issue_code(
                "alice@example.com", auth.compute_s256_challenge(verifier), "https://app/cb",
            )
            resp = client.post("/token", **{encoding: {
                "grant_type": "authorization_code", "code": code,
                "code_verifier": verifier, "redirect_uri": "https://app/cb",
            }})
            assert resp.status_code == 200, (encoding, resp.text)

    def test_code_verifier_length_bounds_are_inclusive(self):
        for length in (43, 128):
            verifier = ("aZ09-._~" * 16)[:length]
            code = _issue_code(
                "alice@example.com", auth.compute_s256_challenge(verifier), "https://app/cb",
            )
            resp = client.post("/token", data={
                "grant_type": "authorization_code", "code": code,
                "code_verifier": verifier, "redirect_uri": "https://app/cb",
            })
            assert resp.status_code == 200, (length, resp.text)

    def test_multipart_file_part_is_invalid_request(self):
        body = self._issue()
        for field in ("grant_type", "code", "code_verifier", "redirect_uri"):
            data = {k: v for k, v in body.items() if k != field}
            resp = client.post(
                "/token", data=data,
                files={field: ("f.txt", body[field].encode(), "text/plain")},
            )
            self._assert_invalid_request(resp)
        assert client.post("/token", data=body).status_code == 200


class TestProxyResponsePassthrough(unittest.TestCase):
    """Buffered POST proxies relay upstream headers and query params faithfully."""

    def _upstream_response(self):
        import gzip

        import httpx2 as httpx

        return httpx.Response(
            200,
            headers=[
                ("content-type", "application/json"),
                ("content-encoding", "gzip"),
                ("set-cookie", "a=1; Path=/"),
                ("set-cookie", "b=2; Path=/"),
                ("mcp-session-id", "sess-1"),
            ],
            content=gzip.compress(b'{"ok": true}'),
        )

    def _post_through_gateway(self, path):
        import proxy as proxy_module

        upstream_post = AsyncMock(return_value=self._upstream_response())
        with patch.object(proxy_module._client, "post", new=upstream_post):
            resp = client.post(
                path + "?session_id=s1&tag=x&tag=y",
                headers={"Authorization": "Bearer static-test-api-key"},
                content=b"{}",
            )
        return resp, upstream_post

    def test_decoded_body_is_not_labelled_gzip_and_repeats_survive(self):
        upstream = {"/messages": "/mcp/messages", "/mcp/messages/": "/mcp/messages/",
                    "/mcp/sse/messages": "/mcp/messages/", "/mcp/sse/messages/": "/mcp/messages/",
                    "/mcp/sse": "/mcp/sse"}
        for path, upstream_path in upstream.items():
            resp, upstream_post = self._post_through_gateway(path)
            assert resp.status_code == 200, path
            assert upstream_post.await_args.args[0] == config.UPSTREAM_MCP_BASE_URL + upstream_path
            assert "content-encoding" not in resp.headers, path
            assert resp.json() == {"ok": True}, path
            assert resp.headers.get_list("set-cookie") == ["a=1; Path=/", "b=2; Path=/"], path
            assert resp.headers["mcp-session-id"] == "sess-1", path
            params = list(upstream_post.await_args.kwargs["params"])
            assert params == [("session_id", "s1"), ("tag", "x"), ("tag", "y")], path

    def test_client_accept_encoding_is_not_forwarded(self):
        """Only httpx's own Accept-Encoding may reach the upstream: a coding it
        cannot decode would otherwise arrive still encoded but unlabelled."""
        import proxy as proxy_module

        upstream_post = AsyncMock(return_value=self._upstream_response())
        with patch.object(proxy_module._client, "post", new=upstream_post):
            resp = client.post(
                "/messages",
                headers={"Authorization": "Bearer static-test-api-key",
                         "Accept-Encoding": "br, zstd"},
                content=b"{}",
            )
        assert resp.status_code == 200
        sent = {k.lower() for k in upstream_post.await_args.kwargs["headers"]}
        assert "accept-encoding" not in sent

    def test_response_filter_drops_framing_headers(self):
        import httpx2 as httpx

        import proxy as proxy_module

        headers = httpx.Headers([
            ("Transfer-Encoding", "chunked"), ("Connection", "keep-alive"),
            ("Content-Length", "3"), ("x-kept", "1"),
        ])
        filtered = proxy_module._response_headers(headers)
        assert {k.lower() for k in filtered} == {"x-kept"}

    def test_response_filter_keeps_every_repeated_header(self):
        import httpx2 as httpx

        import proxy as proxy_module

        headers = httpx.Headers([
            ("Set-Cookie", "a=1"), ("set-cookie", "b=2"), ("Content-Encoding", "br"),
        ])
        filtered = proxy_module._response_headers(headers)
        assert filtered.getlist("set-cookie") == ["a=1", "b=2"]
        assert "content-encoding" not in filtered

    def test_streaming_proxies_forward_repeated_query_params(self):
        import proxy as proxy_module

        captured = []

        def fake_build_request(method, url, **kwargs):
            captured.append(list(kwargs["params"]))
            return MagicMock()

        import httpx2 as httpx

        upstream_resp = MagicMock()
        upstream_resp.headers = httpx.Headers({"content-type": "application/json"})
        upstream_resp.status_code = 200
        upstream_resp.aread = AsyncMock(return_value=b"{}")
        upstream_resp.aclose = AsyncMock()
        with patch.object(proxy_module._client, "build_request", side_effect=fake_build_request):
            with patch.object(proxy_module._client, "send",
                              new=AsyncMock(return_value=upstream_resp)):
                resp = client.post(
                    "/mcp?tag=x&tag=y",
                    headers={"Authorization": "Bearer static-test-api-key"},
                    json={},
                )
        assert resp.status_code == 200
        assert captured == [[("tag", "x"), ("tag", "y")]]

        seen = {}

        class FakeStream:
            status_code = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def aiter_bytes(self):
                yield b"event: endpoint\ndata: /messages/?session_id=1\n\n"

        def fake_stream(method, url, **kwargs):
            seen["params"] = list(kwargs["params"])
            return FakeStream()

        with patch.object(proxy_module._client, "stream", side_effect=fake_stream):
            resp = client.get(
                "/sse?tag=x&tag=y",
                headers={"Authorization": "Bearer static-test-api-key"},
            )
        assert resp.status_code == 200
        assert seen["params"] == [("tag", "x"), ("tag", "y")]


def _asgi_request(app_, method, raw_path, headers=()):
    """Send one request straight to the ASGI app with *raw_path* as uvicorn would.

    HTTP clients normalise dot segments and backslashes before sending, so they
    cannot produce the paths a hostile client can.
    """
    messages = []
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "https", "root_path": "", "query_string": b"",
        "raw_path": raw_path, "path": urllib.parse.unquote(raw_path.decode("latin-1")),
        "headers": [(b"host", b"gateway.example.com"), *headers],
        "client": ("203.0.113.9", 4000), "server": ("gateway.example.com", 443),
    }

    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message):
        messages.append(message)

    asyncio.run(app_(scope, receive, send))
    start = messages[0]
    return start["status"], {k.decode(): v.decode() for k, v in start["headers"]}


class TestProxyPathAllowList(unittest.TestCase):
    """An authenticated request reaches only the fixed upstream MCP paths."""

    AUTH = ((b"authorization", b"Bearer static-test-api-key"),)
    TRAVERSALS = (
        b"/mcp/sse/..%2f..%2fapi%2fX", b"/mcp/sse/..%2F..%2Fapi%2FX", b"/mcp/sse/%2e%2e/%2e%2e/api/X",
        b"/mcp/sse/%2E%2e%2f%2e%2E%2fapi", b"/mcp/sse/..%5c..%5capi%5cX", b"/mcp/sse/..\\..\\api",
        b"/mcp/sse/%252e%252e%252fapi", b"/mcp/sse/../../api/X", b"/mcp/sse/messages/../../api/X",
        b"/mcp/sse/./messages", b"/mcp%2fmessages/", b"/mcp/messages/..", b"/mcp/sse/anything",
        b"/mcp/sse/messages/x",
    )

    def test_traversal_variants_are_404_and_never_reach_the_upstream(self):
        import proxy as proxy_module

        calls = {name: AsyncMock() for name in ("post", "send", "stream", "request")}
        with patch.multiple(proxy_module._client, **calls):
            for raw_path in self.TRAVERSALS:
                for method in ("POST", "GET"):
                    status, headers = _asgi_request(app, method, raw_path, self.AUTH)
                    assert status in (404, 405), (method, raw_path, status)
                    assert headers["x-content-type-options"] == "nosniff", raw_path
            # The exact request from the review, through a real HTTP client.
            resp = client.post("/mcp/sse/..%2f..%2fapi%2fX", content=b"{}",
                               headers={"Authorization": "Bearer static-test-api-key"})
            assert resp.status_code == 404
        for mock in calls.values():
            mock.assert_not_called()

    def test_encoded_query_values_still_reach_the_message_endpoint(self):
        import httpx2 as httpx

        import proxy as proxy_module

        upstream_post = AsyncMock(return_value=httpx.Response(202, content=b""))
        with patch.object(proxy_module._client, "post", new=upstream_post):
            resp = client.post("/mcp/messages/?session_id=a%2F..%2Fb", content=b"{}",
                               headers={"Authorization": "Bearer static-test-api-key"})
        assert resp.status_code == 202
        assert upstream_post.await_args.args[0] == config.UPSTREAM_MCP_BASE_URL + "/mcp/messages/"
        assert list(upstream_post.await_args.kwargs["params"]) == [("session_id", "a/../b")]

    def test_upstream_url_refuses_any_path_off_the_allow_list(self):
        import proxy as proxy_module

        for path in ("/api/graph", "/mcp/sse/../../api", "/mcp/sse/messages", "/execute_tool"):
            with self.assertRaises(ValueError):
                proxy_module._upstream_url(path)


class TestEdgeHardening(unittest.TestCase):
    """API docs are off by default, CORS is limited to configured origins, and
    every response carries the security headers."""

    def test_security_headers_on_every_kind_of_response(self):
        import httpx
        import main
        import proxy as proxy_module

        unreachable = AsyncMock(side_effect=httpx.ConnectError("upstream down"))
        with patch.object(proxy_module._client, "post", new=unreachable):
            crashed = TestClient(app, raise_server_exceptions=False).post(
                "/messages", headers={"Authorization": "Bearer static-test-api-key"}, content=b"{}")
        assert crashed.status_code == 500
        responses = (client.get("/.well-known/oauth-authorization-server"),
                     client.post("/mcp"), client.get("/no-such-route"), crashed)
        for resp in responses:
            for name, value in main.SECURITY_HEADERS.items():
                assert resp.headers[name] == value, (resp.request.url, name)
            assert resp.headers["content-security-policy"] == main.CONTENT_SECURITY_POLICY

    def test_docs_are_served_only_with_the_flag(self):
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(path).status_code == 404, path
        served = TestClient(_load_gateway_app(GATEWAY_ENABLE_API_DOCS=True))
        with patch.object(config, "GATEWAY_ENABLE_API_DOCS", True):
            assert served.get("/openapi.json").status_code == 200
            docs = served.get("/docs")
        assert docs.status_code == 200
        assert "content-security-policy" not in docs.headers

    def test_cors_answers_only_configured_origins_and_never_with_credentials(self):
        preflight = {"Access-Control-Request-Method": "POST",
                     "Access-Control-Request-Headers": "authorization"}
        resp = client.options("/mcp", headers={"Origin": "https://app.example.com", **preflight})
        assert "access-control-allow-origin" not in resp.headers
        served = TestClient(_load_gateway_app(CORS_ALLOWED_ORIGINS=["https://app.example.com"]))
        allowed = served.options("/mcp", headers={"Origin": "https://app.example.com", **preflight})
        assert allowed.status_code == 200
        assert allowed.headers["access-control-allow-origin"] == "https://app.example.com"
        assert "access-control-allow-credentials" not in allowed.headers
        other = served.options("/mcp", headers={"Origin": "https://evil.example.com", **preflight})
        assert "access-control-allow-origin" not in other.headers


# The only application routes a client may call without a gateway credential.
_PUBLIC_PATHS = frozenset({
    "/register", "/authorize", "/callback", "/token",
    "/.well-known/oauth-protected-resource", "/.well-known/oauth-authorization-server",
    "/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource/mcp/sse",
})


def _proxied_routes(served_app=app, public_paths=_PUBLIC_PATHS):
    """Every (method, path) the app serves other than the public OAuth endpoints.

    Enumerating by exclusion means a newly added route is treated as proxied,
    and so must require auth, however it reaches the upstream.
    """
    from fastapi.routing import APIRoute

    found = []
    for route in served_app.routes:
        if not isinstance(route, APIRoute) or route.path in public_paths:
            continue
        for method in sorted(route.methods - {"HEAD"}):
            found.append((method, route.path))
    return found


class TestEveryProxiedRouteRequiresAuth(unittest.TestCase):
    """No proxied route reaches the upstream without a valid gateway credential."""

    served_app = app
    public_paths = _PUBLIC_PATHS

    def test_route_enumeration_is_not_vacuous(self):
        routes = set(_proxied_routes())
        expected = {
            ("POST", "/mcp"), ("GET", "/mcp"), ("DELETE", "/mcp"),
            ("GET", "/sse"), ("GET", "/mcp/sse"), ("POST", "/mcp/sse"),
            ("GET", "/mcp/sse/"), ("POST", "/mcp/sse/messages"), ("POST", "/mcp/sse/messages/"),
            ("POST", "/messages"), ("POST", "/messages/"), ("POST", "/mcp/messages/"),
        }
        assert expected <= routes, expected - routes
        from fastapi.routing import APIRoute

        served = {r.path for r in app.routes if isinstance(r, APIRoute)}
        assert _PUBLIC_PATHS <= served, _PUBLIC_PATHS - served

    def test_unauthenticated_requests_never_reach_the_proxy(self):
        credentials = {
            "no header": {},
            "non-Bearer scheme with the static key": {"Authorization": "Basic static-test-api-key"},
            "lower-case scheme with the static key": {"Authorization": "bearer static-test-api-key"},
            "garbage bearer": {"Authorization": "Bearer not-a-token"},
        }
        proxies = ("proxy_sse", "proxy_post", "proxy_post_mcp", "proxy_streamable_http",
                   "proxy_ard_manifest")
        served = TestClient(self.served_app)
        routes = _proxied_routes(self.served_app, self.public_paths)
        assert routes
        for method, path in routes:
            for label, headers in credentials.items():
                mocks = {name: AsyncMock() for name in proxies}
                with patch.multiple("proxy", **mocks):
                    resp = served.request(method, path, headers=headers)
                assert resp.status_code == 401, (method, path, label, resp.status_code)
                for mock in mocks.values():
                    mock.assert_not_awaited()

    def test_extract_bearer_token_rejects_other_schemes(self):
        import main

        for header in ("Basic static-test-api-key", "Token static-test-api-key",
                       "bearer static-test-api-key", "static-test-api-key"):
            request = MagicMock()
            request.headers = {"Authorization": header}
            assert main._extract_bearer_token(request) is None, header


class TestEveryProxiedRoutePassthrough(unittest.TestCase):
    """Each proxied route forwards query params in order and drops Accept-Encoding."""

    QUERY = "z=1&a=2&z=3&m=4"
    PARAMS = [("z", "1"), ("a", "2"), ("z", "3"), ("m", "4")]

    def _fake_upstream(self, captured):
        import httpx2 as httpx

        import proxy as proxy_module

        def record(kwargs):
            captured.append((list(kwargs["params"]), {k.lower() for k in kwargs["headers"]}))

        async def fake_post(url, **kwargs):
            record(kwargs)
            return httpx.Response(200, json={})

        def fake_build_request(method, url, **kwargs):
            record(kwargs)
            return MagicMock()

        async def fake_send(request, stream=False):
            return httpx.Response(200, json={})

        class FakeStream:
            status_code = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def aiter_bytes(self):
                yield b"data: x\n\n"

        def fake_stream(method, url, **kwargs):
            record(kwargs)
            return FakeStream()

        return patch.multiple(
            proxy_module._client, post=fake_post, build_request=fake_build_request,
            send=fake_send, stream=fake_stream,
        )

    def test_params_and_accept_encoding_on_every_route(self):
        routes = _proxied_routes()
        assert routes
        for method, path in routes:
            captured = []
            with self._fake_upstream(captured):
                resp = client.request(
                    method, f"{path}?{self.QUERY}",
                    headers={"Authorization": "Bearer static-test-api-key",
                             "Accept-Encoding": "br, zstd"},
                    content=b"{}" if method == "POST" else None,
                )
            assert resp.status_code == 200, (method, path, resp.status_code)
            assert len(captured) == 1, (method, path)
            params, headers = captured[0]
            assert params == self.PARAMS, (method, path, params)
            assert "accept-encoding" not in headers, (method, path)


def _load_gateway_app(**config_overrides):
    """A fresh copy of the gateway app built with the given config attributes set."""
    import contextlib
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "main_app_copy", os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")
    )
    module = importlib.util.module_from_spec(spec)
    with contextlib.ExitStack() as stack:
        for name, value in config_overrides.items():
            stack.enter_context(patch.object(config, name, value))
        spec.loader.exec_module(module)
    return module.app


_ARD_APP = _load_gateway_app(ARD_DISCOVERY_PASSTHROUGH=True)


class TestArdManifestPassthroughOff(unittest.TestCase):
    def test_disabled_gateway_answers_the_path_with_404_and_never_calls_upstream(self):
        served = TestClient(_load_gateway_app(ARD_DISCOVERY_PASSTHROUGH=False))
        for method in ("GET", "HEAD", "POST"):
            with patch("proxy.proxy_ard_manifest", new=AsyncMock()) as relay:
                resp = served.request(method, "/.well-known/ard.json")
            assert resp.status_code == 404, method
            relay.assert_not_awaited()


class TestArdManifestPassthroughGuards(TestEveryProxiedRouteRequiresAuth):
    """With the pass-through on, every other proxied route still needs a token."""

    served_app = _ARD_APP
    public_paths = _PUBLIC_PATHS | {"/.well-known/ard.json"}


class TestArdManifestPassthrough(unittest.TestCase):
    """The manifest route relays only the exact path, method, If-None-Match and
    caching headers, and always answers with nosniff."""

    def setUp(self):
        self.client = TestClient(_ARD_APP)

    def _upstream(self, status=200, content=b'{"entries": []}'):
        import httpx2 as httpx

        return httpx.Response(status, headers=[
            ("content-type", "application/json"),
            ("cache-control", "public, max-age=300"),
            ("etag", '"abc"'),
            ("last-modified", "Mon, 30 Nov 2026 00:00:00 GMT"),
            ("set-cookie", "s=1"),
            ("location", "http://localhost:9000/elsewhere"),
            ("www-authenticate", "Basic"),
            ("x-upstream", "1"),
        ], content=content)

    def test_forwards_only_method_path_and_validator_and_relays_only_caching_headers(self):
        import proxy as proxy_module

        cases = (("GET", 200, b'{"entries": []}'), ("HEAD", 200, b""), ("GET", 304, b""))
        for method, status, body in cases:
            upstream = AsyncMock(return_value=self._upstream(status, body))
            with patch.object(proxy_module._client, "request", new=upstream), \
                 patch("upstream_auth.id_token_header",
                       new=AsyncMock(return_value={"authorization": "Bearer id-token"})):
                resp = self.client.request(
                    method, "/.well-known/ard.json?leak=1",
                    headers={"Authorization": "Bearer static-test-api-key",
                             "Cookie": "c=1", "If-None-Match": '"abc"', "X-Actor": "a"},
                )
            case = (method, status)
            assert resp.status_code == status, case
            assert resp.content == body, case
            args = upstream.await_args
            assert args.args == (method, "http://localhost:9000/.well-known/ard.json"), case
            assert args.kwargs["headers"] == {
                "if-none-match": '"abc"', "authorization": "Bearer id-token"}, case
            sent = {k.lower() for k in resp.headers}
            assert {"content-type", "cache-control", "etag", "last-modified"} <= sent, case
            assert not sent & {"set-cookie", "location", "www-authenticate", "x-upstream"}, case
            assert resp.headers["x-content-type-options"] == "nosniff", case
            assert resp.headers["etag"] == '"abc"', case

    def test_nosniff_is_set_even_when_upstream_fails_or_omits_it(self):
        import httpx2 as httpx

        import proxy as proxy_module

        failing = AsyncMock(side_effect=httpx.ConnectError("down"))
        bare = AsyncMock(return_value=httpx.Response(404, content=b"{}"))
        for upstream, status in ((failing, 502), (bare, 404)):
            with patch.object(proxy_module._client, "request", new=upstream):
                resp = self.client.get("/.well-known/ard.json")
            assert resp.status_code == status
            assert resp.headers["x-content-type-options"] == "nosniff"

    def test_head_relays_the_upstream_length_of_an_unencoded_body_and_never_a_zero(self):
        import gzip

        import httpx2 as httpx

        import proxy as proxy_module

        body = b'{"entries": []}'
        cases = ((body, {}, str(len(body))),
                 (gzip.compress(body), {"content-encoding": "gzip"}, None))
        for raw, extra, length in cases:
            upstream = AsyncMock(return_value=httpx.Response(200, headers={
                "content-type": "application/json", "content-length": str(len(raw)), **extra,
            }, content=raw))
            with patch.object(proxy_module._client, "request", new=upstream):
                resp = self.client.head("/.well-known/ard.json")
            assert resp.status_code == 200, extra
            assert resp.content == b"", extra
            assert resp.headers.get("content-length") == length, extra

    def test_only_get_and_head_of_the_exact_raw_path_reach_the_upstream_and_rejections_carry_nosniff(self):
        # These decode onto the route, so its own 404 must carry nosniff.
        routed_variants = ("/.well-known%2Fard.json", "/.well-known/ard%2Ejson",
                           "/.well-known/ard.json/", "/.well-known/ard.json//")
        with patch("proxy.proxy_ard_manifest", new=AsyncMock()) as relay:
            for path in routed_variants:
                resp = self.client.get(path, follow_redirects=False)
                assert resp.status_code == 404, path
                assert resp.headers["x-content-type-options"] == "nosniff", path
            for path in ("/.well-known/ARD.json", "/.well-known//ard.json"):
                assert self.client.get(path).status_code == 404, path
            for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "PROPFIND"):
                resp = self.client.request(method, "/.well-known/ard.json")
                assert resp.status_code == 405, method
                assert resp.headers["allow"] == "GET, HEAD", method
                assert resp.headers["x-content-type-options"] == "nosniff", method
        relay.assert_not_awaited()


class TestStreamableHttpRepeatedCookies(unittest.TestCase):
    """POST /mcp relays every Set-Cookie on both the JSON and the SSE branch."""

    def test_repeated_set_cookie_survives_both_branches(self):
        import httpx2 as httpx

        import proxy as proxy_module

        for content_type, body in (("application/json", b"{}"),
                                   ("text/event-stream", b"data: x\n\n")):
            upstream = httpx.Response(200, headers=[
                ("content-type", content_type),
                ("set-cookie", "a=1; Path=/"),
                ("set-cookie", "b=2; Path=/"),
            ], content=body)
            with patch.object(proxy_module._client, "build_request", return_value=MagicMock()):
                with patch.object(proxy_module._client, "send",
                                  new=AsyncMock(return_value=upstream)):
                    resp = client.post(
                        "/mcp", headers={"Authorization": "Bearer static-test-api-key"},
                        json={},
                    )
            assert resp.status_code == 200, content_type
            assert resp.headers.get_list("set-cookie") == ["a=1; Path=/", "b=2; Path=/"], (
                content_type
            )
            assert resp.content == body, content_type


class TestAuthModuleRedirectUri(unittest.TestCase):
    """Unit tests for auth.exchange_code_for_token redirect_uri check."""

    def test_exchange_with_correct_redirect_uri(self):
        verifier, challenge = _make_pkce_pair()
        redirect = "https://app.example.com/oauth/done"
        code = _issue_code("alice@example.com", challenge, redirect)

        token = _exchange(code, verifier, redirect)
        assert token is not None

    def test_exchange_with_wrong_redirect_uri(self):
        verifier, challenge = _make_pkce_pair()
        redirect = "https://app.example.com/oauth/done"
        code = _issue_code("alice@example.com", challenge, redirect)

        token = _exchange(code, verifier, "https://evil.com/steal")
        assert token is None

    def test_exchange_with_empty_redirect_uri(self):
        verifier, challenge = _make_pkce_pair()
        redirect = "https://app.example.com/oauth/done"
        code = _issue_code("alice@example.com", challenge, redirect)

        token = _exchange(code, verifier, "")
        assert token is None


class TestPkceVerifierValidation(unittest.TestCase):
    """verify_pkce rejects a non-RFC-7636 verifier instead of raising."""

    def test_non_ascii_verifier_is_rejected_without_raising(self):
        verifier, challenge = _make_pkce_pair()
        assert auth.verify_pkce(verifier, challenge) is True
        assert auth.verify_pkce("\u00e9" * 43, challenge) is False

    def test_exchange_with_non_ascii_verifier_returns_none_and_keeps_code(self):
        verifier, challenge = _make_pkce_pair()
        code = _issue_code("alice@example.com", challenge, "https://app/cb")
        assert _exchange(code, verifier + "\u00e9", "https://app/cb") is None
        assert _exchange(code, verifier, "https://app/cb") is not None

    def test_ascii_verifier_outside_rfc7636_is_rejected_even_when_challenge_matches(self):
        # The challenge is computed from the bad verifier itself, so only the
        # syntax guard in verify_pkce can reject it.
        base = "a" * 43
        for bad in ("a" * 42, "a" * 129, base[:-1] + "+", base[:-1] + "=", base[:-1] + "%"):
            with self.subTest(verifier=bad):
                challenge = auth.compute_s256_challenge(bad)
                assert auth.verify_pkce(bad, challenge) is False
                code = _issue_code("alice@example.com", challenge, "https://app/cb")
                assert _exchange(code, bad, "https://app/cb") is None
                assert not auth._code_store[code].used

    def test_unicode_lookalike_verifier_is_rejected_without_raising(self):
        _, challenge = _make_pkce_pair()
        for c in _UNICODE_LOOKALIKES:
            with self.subTest(char=repr(c)):
                assert auth.verify_pkce(c * 43, challenge) is False
                code = _issue_code("alice@example.com", challenge, "https://app/cb")
                assert _exchange(code, c * 43, "https://app/cb") is None
                assert not auth._code_store[code].used


class TestGatewayJwt(unittest.TestCase):
    """Round-trip tests for the gateway's JWT minting and verification.

    These guard the python-jose -> PyJWT migration: the gateway signs its own
    access tokens (HS256) and verifies them on every proxied request, so a
    regression here silently breaks all authenticated access.
    """

    def test_issued_token_validates_and_carries_claims(self):
        verifier, challenge = _make_pkce_pair()
        code = _issue_code("alice@example.com", challenge, "https://app/cb")
        token = _exchange(code, verifier, "https://app/cb")
        assert token is not None

        claims = auth.validate_token(token)
        assert claims is not None
        assert claims["sub"] == "google:sub-alice"
        assert claims["email"] == "alice@example.com"
        assert claims["aud"] == config.MCP_RESOURCE

    def test_validate_token_rejects_wrong_signing_key(self):
        verifier, challenge = _make_pkce_pair()
        code = _issue_code("bob@example.com", challenge, "https://app/cb")
        token = _exchange(code, verifier, "https://app/cb")

        with patch.object(config, "GW_JWT_SIGNING_KEY", "a-different-signing-key-32-chars!!"):
            assert auth.validate_token(token) is None

    def test_validate_token_rejects_expired_token(self):
        past = int(time.time()) - 10
        claims = {
            "sub": "alice@example.com",
            "aud": config.PUBLIC_BASE_URL,
            "iat": past - 60,
            "exp": past,
        }
        expired = jwt.encode(claims, config.GW_JWT_SIGNING_KEY, algorithm=config.JWT_ALGORITHM)
        assert auth.validate_token(expired) is None

    def test_validate_token_rejects_wrong_audience(self):
        now = int(time.time())
        claims = {
            "sub": "alice@example.com",
            "aud": "https://someone-else.example.com",
            "iat": now,
            "exp": now + 3600,
        }
        token = jwt.encode(claims, config.GW_JWT_SIGNING_KEY, algorithm=config.JWT_ALGORITHM)
        assert auth.validate_token(token) is None

    def test_validate_token_rejects_garbage(self):
        assert auth.validate_token("not-a-jwt") is None

    def test_exchange_google_code_verifies_signature_and_reads_email(self):
        """A validly-signed Google ID token yields the email."""
        id_token = _make_google_id_token()
        mock_client, jwks_client = _mock_google_token_exchange(id_token)

        with patch("auth.httpx.AsyncClient", return_value=mock_client):
            with patch("auth._get_google_jwks_client", return_value=jwks_client):
                identity = asyncio.run(auth.exchange_google_code("google-auth-code"))
        assert identity == auth.VerifiedIdentity("google", "1234", "alice@example.com")

    def test_exchange_google_code_rejects_unverified_email(self):
        id_token = _make_google_id_token(email_verified=False)
        mock_client, jwks_client = _mock_google_token_exchange(id_token)

        with patch("auth.httpx.AsyncClient", return_value=mock_client):
            with patch("auth._get_google_jwks_client", return_value=jwks_client):
                identity = asyncio.run(auth.exchange_google_code("google-auth-code"))
        assert identity is None

    def test_exchange_google_code_rejects_bad_signature(self):
        """A token signed with a different key must be rejected."""
        other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = int(time.time())
        id_token = jwt.encode(
            {
                "iss": "https://accounts.google.com",
                "sub": "1234",
                "aud": config.GOOGLE_OAUTH_CLIENT_ID,
                "email": "alice@example.com",
                "email_verified": True,
                "iat": now,
                "exp": now + 3600,
            },
            other_key,
            algorithm="RS256",
        )
        mock_client, jwks_client = _mock_google_token_exchange(id_token)

        with patch("auth.httpx.AsyncClient", return_value=mock_client):
            with patch("auth._get_google_jwks_client", return_value=jwks_client):
                identity = asyncio.run(auth.exchange_google_code("google-auth-code"))
        assert identity is None

    def test_exchange_google_code_rejects_wrong_audience(self):
        id_token = _make_google_id_token(aud="some-other-client")
        mock_client, jwks_client = _mock_google_token_exchange(id_token)

        with patch("auth.httpx.AsyncClient", return_value=mock_client):
            with patch("auth._get_google_jwks_client", return_value=jwks_client):
                identity = asyncio.run(auth.exchange_google_code("google-auth-code"))
        assert identity is None

    def test_exchange_google_code_enforces_nonce(self):
        id_token = _make_google_id_token(nonce="expected-nonce")
        mock_client, jwks_client = _mock_google_token_exchange(id_token)

        with patch("auth.httpx.AsyncClient", return_value=mock_client):
            with patch("auth._get_google_jwks_client", return_value=jwks_client):
                good = asyncio.run(
                    auth.exchange_google_code(
                        "google-auth-code", expected_nonce="expected-nonce"
                    )
                )
                bad = asyncio.run(
                    auth.exchange_google_code(
                        "google-auth-code", expected_nonce="different-nonce"
                    )
                )
        assert good.email == "alice@example.com"
        assert bad is None


class TestShortSigningKeyWarning(unittest.TestCase):
    """GW_JWT_SIGNING_KEY below 32 bytes is warned about at startup, never refused."""

    # Distinctive so any leak of the value (or a slice of it) is easy to spot.
    SHORT_KEY = "plumvox-quiltbex-zyg"

    # Attributes logging sets on every record; anything else came from extra=.
    # taskName is only standard from 3.12 on, where makeLogRecord already sets it.
    _STANDARD_RECORD_ATTRS = frozenset(vars(logging.makeLogRecord({}))) | {
        "message",
        "asctime",
    }

    def _warnings_for(self, key):
        """Return the WARNING records, after leak-checking every record at every level."""
        import main

        with self.assertLogs("main", level="DEBUG") as cm:
            main.logger.debug("sentinel")
            main._warn_if_short_signing_key(key)
        records = cm.records[1:]
        for record in records:
            self._assert_record_does_not_leak(record, key)
        return [r for r in records if r.levelname == "WARNING"]

    def _assert_record_does_not_leak(self, record, key):
        # Where the code under test chooses the content: the message and any extras.
        chosen = [record.getMessage(), str(record.msg), repr(record.args)]
        chosen += [
            repr(value)
            for name, value in vars(record).items()
            if name not in self._STANDARD_RECORD_ATTRS
        ]
        # Logging-owned string fields (path, thread name, ...) may hold digits but never the key.
        owned = [
            value
            for name, value in vars(record).items()
            if name in self._STANDARD_RECORD_ATTRS and isinstance(value, str)
        ]
        for text in chosen + owned:
            self._assert_key_absent(text, key)
        # The only numbers allowed are the recommended minimum (32 bytes / 256 bits).
        for text in chosen:
            assert set(re.findall(r"\d+", text)) <= {"32", "256"}, text

    # Starts the gateway, then exits 3 if startup replaced the configured key.
    _STARTUP_SCRIPT = (
        "import os, sys, config, main\n"
        "sys.exit(0 if config.GW_JWT_SIGNING_KEY == os.environ['GW_JWT_SIGNING_KEY'] else 3)\n"
    )

    # Issues and verifies one token through the production path, so PyJWT's own
    # short-key warning fires. Importing main first is what installs the filter.
    _TOKEN_SCRIPT = (
        "import main\n"
        "import auth\n"
        "import config\n"
        "import base64, hashlib, sys\n"
        "verifier = 'test-verifier-that-is-long-enough-for-pkce-requirements'\n"
        "digest = hashlib.sha256(verifier.encode('ascii')).digest()\n"
        "challenge = base64.urlsafe_b64encode(digest).rstrip(b'=').decode('ascii')\n"
        "identity = auth.VerifiedIdentity('google', '1', 'alice@example.com')\n"
        "code = auth.issue_auth_code(identity, challenge, 'https://app/cb', client_id='c',\n"
        "                            resource=config.MCP_RESOURCE, scope='mcp:read')\n"
        "token, _ = auth.exchange_code_for_token(code, verifier, 'https://app/cb', client_id='c')\n"
        "sys.exit(0 if token and auth.validate_token(token) else 4)\n"
    )
    # The same round-trip without main.py, so no filter is installed. It is the
    # control for the test above: it proves the library warning does fire here,
    # and that the assertions are about the filter rather than about a warning
    # that a PyJWT upgrade has quietly stopped emitting.
    _TOKEN_CONTROL_SCRIPT = _TOKEN_SCRIPT.replace("import main\n", "", 1)

    def _start_gateway(self, key, script=None):
        env = dict(os.environ, GW_JWT_SIGNING_KEY=key)
        result = subprocess.run(
            [sys.executable, "-c", script or self._STARTUP_SCRIPT],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            env=env,
            capture_output=True,
            timeout=60,
        )
        # Strict locale decoding would turn a raw-byte leak of a non-UTF-8 key into a
        # UnicodeDecodeError (or, under latin-1, into other characters that pass). UTF-8 with
        # surrogateescape maps an undecodable byte back to its lone surrogate under any
        # locale, so a raw-byte leak reappears as the key.
        return subprocess.CompletedProcess(
            result.args,
            result.returncode,
            result.stdout.decode("utf-8", "surrogateescape"),
            result.stderr.decode("utf-8", "surrogateescape"),
        )

    # The log format leads with asctime (`%Y-%m-%d %H:%M:%S,%f`), whose clock
    # fields can equal a key length by coincidence - a run at 14:20:03 puts a
    # bare `20` in every line. Strip it, so the digit check below reads only what
    # the gateway CHOSE to say.
    _LOG_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}\s*")

    def _chosen_text(self, output):
        return "\n".join(
            self._LOG_PREFIX.sub("", line) for line in output.splitlines()
        )

    def _assert_key_absent(self, text, key):
        assert key not in text
        for i in range(len(key) - 3):
            assert key[i : i + 4] not in text, f"part of the key leaked: {key[i:i + 4]!r}"
        assert hashlib.sha256(key.encode("utf-8", "surrogateescape")).hexdigest()[:8] not in text
        # repr()/%r escape lone surrogates and ascii() also escapes non-ASCII, so a leak may
        # appear only in escaped form.
        for escaped in {repr(key)[1:-1], ascii(key)[1:-1]} - {key}:
            assert escaped not in text, f"escaped key leaked: {escaped!r}"
            for i in range(len(escaped) - 3):
                assert escaped[i : i + 4] not in text, (
                    f"part of the escaped key leaked: {escaped[i:i + 4]!r}"
                )

    def test_short_key_logs_warning_without_the_value(self):
        records = self._warnings_for(self.SHORT_KEY)
        assert len(records) == 1
        message = records[0].getMessage()
        assert "GW_JWT_SIGNING_KEY" in message
        assert "32 bytes" in message
        self._assert_key_absent(message, self.SHORT_KEY)
        # The only numbers allowed are the recommended minimum (32 bytes / 256 bits).
        assert set(re.findall(r"\d+", message)) <= {"32", "256"}, message
        assert records[0].args == (32,)

    def test_boundary_is_32_bytes(self):
        assert len(self._warnings_for("k" * 31)) == 1
        assert self._warnings_for("k" * 32) == []
        assert self._warnings_for("k" * 64) == []

    def test_surrounding_whitespace_counts_toward_the_length(self):
        # The key is used verbatim, so padding is part of its length.
        assert self._warnings_for(" " + "k" * 30 + " ") == []

    def test_length_is_measured_in_utf8_bytes(self):
        # 16 characters but 32 bytes: long enough.
        assert self._warnings_for("\u00e9" * 16) == []
        # 16 characters, 31 bytes: too short.
        assert len(self._warnings_for("\u00e9" * 15 + "a")) == 1

    def test_gateway_rejects_non_utf8_key_without_disclosing_it(self):
        key = chr(0xDCFF) * 7
        result = self._start_gateway(key)
        assert result.returncode != 0
        output = result.stdout + result.stderr
        assert "GW_JWT_SIGNING_KEY must be valid UTF-8" in output
        self._assert_key_absent(output, key)
        assert not re.search(r"(?<!\d)7(?!\d)", self._chosen_text(output))

    def test_gateway_startup_warns_on_short_key_and_still_starts(self):
        result = self._start_gateway(self.SHORT_KEY)
        assert result.returncode == 0, result.stderr
        output = result.stdout + result.stderr
        warning_lines = [
            line for line in output.splitlines()
            if "WARNING" in line and "GW_JWT_SIGNING_KEY" in line
        ]
        assert len(warning_lines) == 1, output
        self._assert_key_absent(output, self.SHORT_KEY)
        self._assert_short_key_output(result)

    def test_gateway_startup_is_quiet_with_a_32_byte_key(self):
        result = self._start_gateway("test-jwt-key-at-least-32-chars!!")
        assert result.returncode == 0, result.stderr
        output = result.stdout + result.stderr
        assert "GW_JWT_SIGNING_KEY" not in output
        assert "WARNING" not in output, output

    def _assert_short_key_output(self, result):
        assert result.stdout == "", result.stdout
        chosen = self._chosen_text(result.stderr)
        length = len(self.SHORT_KEY.encode("utf-8", "surrogateescape"))
        assert length == 20  # The word below must track the fixture's byte length.
        for representation in (str(length), hex(length), oct(length), "twenty"):
            assert not re.search(
                rf"(?<!\d){representation}(?!\d)", chosen, re.IGNORECASE
            ), chosen
        self._assert_key_absent(result.stdout, self.SHORT_KEY)
        self._assert_key_absent(result.stderr, self.SHORT_KEY)

    def test_short_key_output_rejects_length_adjacent_to_letters(self):
        for leaked in ("20bytes", "length20", "0x14bytes", "0o24bytes", "twentybytes"):
            with self.subTest(leaked=leaked), self.assertRaises(AssertionError):
                self._assert_short_key_output(
                    subprocess.CompletedProcess([], 0, "", leaked)
                )
        self._assert_short_key_output(subprocess.CompletedProcess([], 0, "", "1200"))

    def test_issuing_a_token_with_a_short_key_never_prints_its_length(self):
        # The startup warning omits the length; PyJWT's own InsecureKeyLengthWarning
        # states it outright on each encode and decode, so without the filter in
        # main.py the first token undoes that. Run the real issue/verify path.
        result = self._start_gateway(self.SHORT_KEY, script=self._TOKEN_SCRIPT)
        assert result.returncode == 0, result.stderr
        output = result.stdout + result.stderr
        assert "InsecureKeyLengthWarning" not in output, output
        assert "bytes long" not in output, output
        length = len(self.SHORT_KEY.encode("utf-8", "surrogateescape"))
        assert f"{length} bytes" not in output, output
        # The NUMBER, not just PyJWT's phrasing for it: the guarantee is that the
        # length never reaches the logs, so an `INFO  signing key: 20 octets` line
        # has to fail here too. SHORT_KEY is 20 bytes, and the only numbers the
        # legitimate warning carries are 32 and 256, so this cannot collide with
        # it - a SHORT_KEY of length 32 or 256 would make the check vacuous.
        assert length not in (32, 256), "SHORT_KEY length collides with the warning"
        chosen = self._chosen_text(result.stderr)
        self._assert_short_key_output(result)
        assert not re.search(rf"\b{length}\b", chosen), chosen
        self._assert_key_absent(output, self.SHORT_KEY)
        # The gateway's own warning is still the one and only report.
        warning_lines = [
            line
            for line in output.splitlines()
            if "WARNING" in line and "GW_JWT_SIGNING_KEY" in line
        ]
        assert len(warning_lines) == 1, output

    def test_the_library_would_otherwise_print_the_key_length(self):
        result = self._start_gateway(self.SHORT_KEY, script=self._TOKEN_CONTROL_SCRIPT)
        assert result.returncode == 0, result.stderr
        output = result.stdout + result.stderr
        assert "InsecureKeyLengthWarning" in output, output
        length = len(self.SHORT_KEY.encode("utf-8", "surrogateescape"))
        assert f"{length} bytes long" in output, output

    def test_a_long_enough_key_issues_a_token_with_no_warning_at_all(self):
        result = self._start_gateway(
            "test-jwt-key-at-least-32-chars!!", script=self._TOKEN_SCRIPT
        )
        assert result.returncode == 0, result.stderr
        output = result.stdout + result.stderr
        assert "GW_JWT_SIGNING_KEY" not in output
        assert "WARNING" not in output, output

    def test_short_key_still_signs_and_verifies_tokens(self):
        with patch.object(config, "GW_JWT_SIGNING_KEY", self.SHORT_KEY):
            verifier, challenge = _make_pkce_pair()
            code = _issue_code("alice@example.com", challenge, "https://app/cb")
            token = _exchange(code, verifier, "https://app/cb")
            assert token is not None
            claims = auth.validate_token(token)
            assert claims is not None
            assert claims["sub"] == "google:sub-alice"
        # The short key itself signed it: it verifies under that key and no other.
        decoded = jwt.decode(
            token, self.SHORT_KEY, algorithms=["HS256"], audience=config.MCP_RESOURCE
        )
        assert decoded["sub"] == "google:sub-alice"
        assert auth.validate_token(token) is None


class TestStartupGuards(unittest.TestCase):
    """Configurations the gateway refuses to start with."""

    def _import_config(self, **env):
        base = {k: v for k, v in os.environ.items()
                if k not in ("GATEWAY_REDIRECT_URIS", "ALLOWED_REDIRECT_ORIGINS",
                             "CORS_ALLOWED_ORIGINS", "TRUSTED_PROXY_HOPS", "GATEWAY_ALLOW_LOOPBACK")}
        result = subprocess.run(
            [sys.executable, "-c", "import config"],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            env={**base, **env}, capture_output=True, timeout=60,
        )
        return result.returncode

    def test_only_an_exact_redirect_list_lets_it_start(self):
        assert self._import_config() != 0
        assert self._import_config(ALLOWED_REDIRECT_ORIGINS="https://chatgpt.com") != 0
        assert self._import_config(GATEWAY_REDIRECT_URIS=CLAUDE_CALLBACK) == 0

    def test_only_the_chatgpt_id_pattern_is_accepted_at_startup(self):
        assert self._import_config(GATEWAY_REDIRECT_URIS=config.CHATGPT_REDIRECT_PATTERN) == 0
        for uri in ("https://evil.com/connector/oauth/{id}",
                    "https://chatgpt.com.evil.com/connector/oauth/{id}",
                    "https://chatgpt.com/other/{id}"):
            assert self._import_config(GATEWAY_REDIRECT_URIS=uri) != 0

    def test_loopback_flag_without_a_listed_loopback_uri_refuses_to_start(self):
        on = {"GATEWAY_ALLOW_LOOPBACK": "true"}
        assert self._import_config(GATEWAY_REDIRECT_URIS=CLAUDE_CALLBACK, **on) != 0
        assert self._import_config(
            GATEWAY_REDIRECT_URIS=CLAUDE_CALLBACK + ",http://localhost/callback", **on) == 0

    def test_wildcard_cors_or_zero_proxy_hops_refuses_to_start(self):
        ok = {"GATEWAY_REDIRECT_URIS": CLAUDE_CALLBACK}
        assert self._import_config(**ok, CORS_ALLOWED_ORIGINS="https://app.example.com") == 0
        assert self._import_config(**ok, CORS_ALLOWED_ORIGINS="https://app.example.com,*") != 0
        assert self._import_config(**ok, TRUSTED_PROXY_HOPS="0") != 0

    def test_api_key_with_core_assertions_refuses_to_start(self):
        env = {"GATEWAY_REDIRECT_URIS": CLAUDE_CALLBACK, "GATEWAY_CORE_ASSERTION": "true",
               "GATEWAY_CORE_AUDIENCE": "https://core.example.com", "GW_SIGNING_KEYS": _SIGNING_KEYS}
        assert self._import_config(**{**env, "GATEWAY_API_KEY": ""}) == 0
        assert self._import_config(**{**env, "GATEWAY_API_KEY": "k"}) != 0


class TestAllowListRevocation(unittest.TestCase):
    """A token whose subject left TEST_USERS must be rejected on the next call."""

    def test_delisted_subject_rejected(self):
        with patch("auth.validate_token", return_value={"sub": "removed@example.com"}):
            resp = client.get(
                "/sse", headers={"Authorization": "Bearer some-valid-looking-jwt"}
            )
        assert resp.status_code == 401

    def test_allow_listed_subject_accepted(self):
        with patch("auth.validate_token", return_value={"sub": "alice@example.com"}):
            with patch(
                "proxy.proxy_sse",
                new=AsyncMock(return_value=MagicMock(status_code=200)),
            ):
                resp = client.get(
                    "/sse", headers={"Authorization": "Bearer some-valid-looking-jwt"}
                )
        assert resp.status_code == 200


class TestDcrStoreBounds(unittest.TestCase):
    """The DCR store must not grow without bound."""

    def setUp(self):
        import main

        main.dcr_clients.clear()
        main._register_buckets.clear()

    def test_expired_registration_is_pruned(self):
        import main

        main.dcr_clients["old"] = {
            "client_id": "old",
            "client_id_issued_at": 0,
            "client_id_expires_at": 1,  # already expired
        }
        resp = client.post("/register", json={"redirect_uris": ["https://a/cb"]})
        assert resp.status_code == 201
        assert "old" not in main.dcr_clients

    def test_store_stays_capped(self):
        import main

        # Each registration comes from a distinct client IP so the per-IP
        # /register rate limit does not trip during this store-cap check.
        for i in range(main.MAX_DCR_CLIENTS + 25):
            resp = client.post(
                "/register",
                json={"redirect_uris": ["https://a/cb"]},
                headers={"X-Forwarded-For": f"10.0.{i // 256}.{i % 256}"},
            )
            assert resp.status_code == 201
        assert len(main.dcr_clients) <= main.MAX_DCR_CLIENTS
        main.dcr_clients.clear()


class TestRegisterContentType(unittest.TestCase):
    """RFC 7591 registration requests must declare application/json.

    FastAPI's strict_content_type default (on since the dependency bump) rejects a
    body without the header; pinning it here makes a change in that default visible.
    """

    def setUp(self):
        import main

        main.dcr_clients.clear()
        main._register_buckets.clear()

    def test_json_content_type_registers(self):
        resp = client.post(
            "/register",
            content=json.dumps({"redirect_uris": ["https://a/cb"]}),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 201

    def test_body_without_content_type_is_rejected(self):
        resp = client.post("/register", content=json.dumps({"redirect_uris": ["https://a/cb"]}))
        assert resp.status_code == 422

    def test_json_content_type_with_charset_registers(self):
        resp = client.post(
            "/register",
            content=json.dumps({"redirect_uris": ["https://a/cb"]}),
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        assert resp.status_code == 201

    def test_non_json_content_type_is_rejected(self):
        resp = client.post(
            "/register",
            content=json.dumps({"redirect_uris": ["https://a/cb"]}),
            headers={"Content-Type": "text/plain"},
        )
        assert resp.status_code == 422


class TestRegisterRateLimit(unittest.TestCase):
    """The unauthenticated /register endpoint is rate-limited per client IP."""

    def setUp(self):
        import main

        main.dcr_clients.clear()
        main._register_buckets.clear()

    def test_burst_from_one_ip_is_eventually_throttled(self):
        import main

        headers = {"X-Forwarded-For": "203.0.113.7"}
        body = {"redirect_uris": ["https://a/cb"]}
        # The burst capacity worth of requests succeed...
        for _ in range(int(main.RATE_CAPACITY)):
            assert client.post("/register", json=body, headers=headers).status_code == 201
        # ...the next one, before the bucket refills, is throttled.
        assert client.post("/register", json=body, headers=headers).status_code == 429

    def test_separate_ips_have_independent_budgets(self):
        body = {"redirect_uris": ["https://a/cb"]}
        # Exhaust one IP's budget.
        for _ in range(50):
            client.post("/register", json=body, headers={"X-Forwarded-For": "198.51.100.1"})
        # A different IP is unaffected.
        resp = client.post(
            "/register", json=body, headers={"X-Forwarded-For": "198.51.100.2"}
        )
        assert resp.status_code == 201

    def test_rightmost_forwarded_for_entry_is_used(self):
        # A spoofed left-most entry must not create a fresh budget: keying on the
        # right-most (proxy-appended) entry means both requests share a bucket.
        body = {"redirect_uris": ["https://a/cb"]}
        for _ in range(25):  # exhaust the burst budget (capacity 20)
            client.post(
                "/register",
                json=body,
                headers={"X-Forwarded-For": "1.2.3.4, 203.0.113.9"},
            )
        # Same real client (right-most 203.0.113.9), different spoofed left-most.
        resp = client.post(
            "/register",
            json=body,
            headers={"X-Forwarded-For": "9.9.9.9, 203.0.113.9"},
        )
        assert resp.status_code == 429

    def test_client_ip_is_the_entry_the_outermost_trusted_proxy_appended(self):
        import main

        cases = (
            (1, "203.0.113.9", "203.0.113.9"),
            (1, "6.6.6.6, 203.0.113.9", "203.0.113.9"),
            (2, "203.0.113.9, 10.0.0.1", "203.0.113.9"),
            (2, "6.6.6.6, 7.7.7.7, 203.0.113.9, 10.0.0.1", "203.0.113.9"),
            (2, "203.0.113.9", "203.0.113.9"),
            (1, "", "testclient"),
        )
        for hops, forwarded, expected in cases:
            request = MagicMock()
            request.headers = {"x-forwarded-for": forwarded} if forwarded else {}
            request.client.host = "testclient"
            with patch.object(config, "TRUSTED_PROXY_HOPS", hops):
                assert main._client_ip(request) == expected, (hops, forwarded)

    def test_trusted_proxy_hops_selects_entry_from_the_right(self):
        # With two trusted hops the real client is the 2nd-from-right entry, so a
        # rotating right-most (e.g. a load-balancer IP) does not create fresh
        # budgets for the same client.
        import main

        body = {"redirect_uris": ["https://a/cb"]}
        with patch.object(config, "TRUSTED_PROXY_HOPS", 2):
            for _ in range(25):  # exhaust the budget for client 100.64.0.5
                client.post(
                    "/register",
                    json=body,
                    headers={"X-Forwarded-For": "1.1.1.1, 100.64.0.5, 10.0.0.1"},
                )
            # Same real client (2nd-from-right 100.64.0.5), different LB IP right-most.
            resp = client.post(
                "/register",
                json=body,
                headers={"X-Forwarded-For": "1.1.1.1, 100.64.0.5, 10.0.0.2"},
            )
        assert resp.status_code == 429


class TestRegisterBucketBounds(unittest.TestCase):
    """The rate-limiter's own state must not grow without bound."""

    def setUp(self):
        import main

        main._register_buckets.clear()

    def test_prune_hard_caps_the_map_under_a_fresh_flood(self):
        import main
        import time as _time

        now = _time.monotonic()
        # Simulate an active many-IP flood: every bucket is fresh (not idle), so
        # idle eviction frees nothing and the hard cap must kick in.
        for i in range(main._MAX_BUCKETS + 500):
            main._register_buckets[f"ip-{i}"] = (0.0, now)
        main._prune_buckets(main._register_buckets, now)
        assert len(main._register_buckets) < main._MAX_BUCKETS
        main._register_buckets.clear()

    def test_prune_drops_idle_buckets_first(self):
        import main
        import time as _time

        now = _time.monotonic()
        # Fill to the cap with idle entries plus a few fresh ones.
        for i in range(main._MAX_BUCKETS):
            main._register_buckets[f"idle-{i}"] = (5.0, now - main._BUCKET_IDLE_TTL - 10)
        main._register_buckets["fresh"] = (5.0, now)
        main._prune_buckets(main._register_buckets, now)
        # The fresh key survives; idle keys are reclaimed.
        assert "fresh" in main._register_buckets
        assert len(main._register_buckets) < main._MAX_BUCKETS
        main._register_buckets.clear()


class TestDiscovery(unittest.TestCase):
    """RFC 9728 / RFC 8414 metadata and the 401 challenge that points at it."""

    def test_each_metadata_document_names_its_own_resource(self):
        cases = {"/.well-known/oauth-protected-resource": config.MCP_RESOURCE,
                 "/.well-known/oauth-protected-resource/mcp": config.MCP_RESOURCE,
                 "/.well-known/oauth-protected-resource/mcp/sse": config.MCP_SSE_RESOURCE}
        for path, resource in cases.items():
            body = client.get(path).json()
            assert body["resource"] == resource, path
            assert body["authorization_servers"] == [config.PUBLIC_BASE_URL], path
            # Core does not enforce scopes yet (ADR 0017), so none are advertised.
            assert "scopes_supported" not in body, path

    def test_authorization_server_metadata_advertises_rfc9207(self):
        body = client.get("/.well-known/oauth-authorization-server").json()
        assert "scopes_supported" not in body
        assert body["authorization_response_iss_parameter_supported"] is True
        assert body["code_challenge_methods_supported"] == ["S256"]

    def test_401_on_each_route_points_to_its_own_resource_metadata(self):
        import main

        routes = _proxied_routes()
        assert routes
        for method, path in routes:
            resp = client.request(method, path)
            assert resp.status_code == 401, (method, path)
            expected = main.MCP_PRM_URL if path == "/mcp" else main.MCP_SSE_PRM_URL
            challenge = resp.headers["www-authenticate"]
            assert challenge == f'Bearer resource_metadata="{expected}"', (method, path)


class TestResourceBinding(unittest.TestCase):
    """RFC 8707 resource checks at /token and on proxied routes."""

    def _code(self, resource=None):
        verifier, challenge = _make_pkce_pair()
        code = _issue_code("alice@example.com", challenge, "https://a/cb", client_id="c",
                           resource=resource)
        return {"grant_type": "authorization_code", "code": code, "code_verifier": verifier,
                "redirect_uri": "https://a/cb", "client_id": "c"}

    def test_unknown_or_unauthorized_resource_is_invalid_target(self):
        body = self._code()
        for resource in ("https://elsewhere.example.com/mcp", config.MCP_SSE_RESOURCE):
            resp = client.post("/token", data={**body, "resource": resource})
            assert resp.json() == {"error": "invalid_target"}, resource
        assert client.post("/token", data={**body, "resource": config.MCP_RESOURCE}).status_code == 200

    def test_client_id_mismatch_is_invalid_grant_and_keeps_the_code(self):
        body = self._code()
        assert client.post("/token", data={**body, "client_id": "other"}).json() == {
            "error": "invalid_grant"}
        assert client.post("/token", data=body).status_code == 200

    def test_token_for_either_resource_works_on_both_route_families(self):
        for resource in config.MCP_RESOURCES:
            token = client.post("/token", data=self._code(resource)).json()["access_token"]
            with patch.multiple("proxy", proxy_sse=AsyncMock(return_value=MagicMock(status_code=200)),
                                proxy_streamable_http=AsyncMock(return_value=MagicMock(status_code=200))):
                for path in ("/mcp", "/mcp/sse"):
                    resp = client.get(path, headers={"Authorization": f"Bearer {token}"})
                    assert resp.status_code == 200, (resource, path)

    def test_token_issued_before_resource_binding_still_validates(self):
        now = int(time.time())
        legacy = jwt.encode({"sub": "alice@example.com", "aud": config.PUBLIC_BASE_URL,
                             "iat": now, "exp": now + 60},
                            config.GW_JWT_SIGNING_KEY, algorithm=config.JWT_ALGORITHM)
        assert auth.validate_token(legacy)["sub"] == "alice@example.com"


class TestRegistrationRedirectUris(unittest.TestCase):
    def setUp(self):
        import main

        main.dcr_clients.clear()
        main._register_buckets.clear()

    def test_unlisted_redirect_or_confidential_client_is_refused_at_registration(self):
        import main

        for body in ({"redirect_uris": ["https://a/cb", "https://evil.example.com/cb"]},
                     {"redirect_uris": ["https://a/cb"], "token_endpoint_auth_method": "client_secret_basic"}):
            assert client.post("/register", json=body).status_code == 400, body
        assert main.dcr_clients == {}


class TestCoreAssertion(unittest.TestCase):
    """X-CommunityOverview-Gateway-Assertion carries the token's user to the core."""

    HEADER = "x-communityoverview-gateway-assertion"

    def setUp(self):
        keys = config._load_signing_keys(_SIGNING_KEYS)
        self._patches = [patch.object(config, "GATEWAY_CORE_ASSERTION", True),
                         patch.object(config, "GW_SIGNING_KEYS", keys),
                         patch.object(config, "GATEWAY_CORE_AUDIENCE", "https://core.example.com")]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()

    def _forwarded_headers(self, authorization):
        import httpx2 as httpx
        import proxy as proxy_module

        upstream_post = AsyncMock(return_value=httpx.Response(200, json={}))
        with patch.object(proxy_module._client, "post", new=upstream_post), \
             patch.object(config, "GATEWAY_API_KEY", "static-test-api-key"):
            resp = client.post("/messages", content=b"{}", headers={
                "Authorization": authorization, self.HEADER: "forged"})
        return resp, upstream_post.await_args.kwargs["headers"] if upstream_post.await_args else None

    def _user_token(self):
        verifier, challenge = _make_pkce_pair()
        code = _issue_code("alice@example.com", challenge, "https://a/cb", scope="mcp:read")
        return _exchange(code, verifier, "https://a/cb")

    def test_user_request_carries_a_verifiable_assertion_and_never_the_forged_one(self):
        resp, headers = self._forwarded_headers(f"Bearer {self._user_token()}")
        assert resp.status_code == 200
        assertion = headers[self.HEADER]
        header = jwt.get_unverified_header(assertion)
        assert (header["typ"], header["kid"], header["alg"]) == ("co-gw+jwt", "active", "ES256")
        assert client.get("/.well-known/jwks.json").status_code == 404  # built with assertions off
        served = TestClient(_load_gateway_app(ARD_DISCOVERY_PASSTHROUGH=False))  # built with them on
        published = {k["kid"]: k for k in served.get("/.well-known/jwks.json").json()["keys"]}
        assert set(published) == {"active", "retiring"}
        assert all("d" not in k for k in published.values())
        claims = jwt.decode(assertion, jwt.PyJWK(published["active"]).key, algorithms=["ES256"],
                            audience="https://core.example.com", issuer=config.PUBLIC_BASE_URL)
        assert (claims["sub"], claims["email"], claims["idp"], claims["scope"]) == (
            "google:sub-alice", "alice@example.com", "google", "mcp:read")
        assert claims["exp"] - claims["iat"] == config.CORE_ASSERTION_TTL_SECONDS

    def test_api_key_request_is_forwarded_without_an_assertion(self):
        resp, headers = self._forwarded_headers("Bearer static-test-api-key")
        assert resp.status_code == 200
        assert self.HEADER not in {k.lower() for k in headers}

    def test_token_without_a_provider_identity_must_reauthorize(self):
        now = int(time.time())
        legacy = jwt.encode({"sub": "alice@example.com", "aud": config.PUBLIC_BASE_URL,
                             "iat": now, "exp": now + 60},
                            config.GW_JWT_SIGNING_KEY, algorithm=config.JWT_ALGORITHM)
        resp, headers = self._forwarded_headers(f"Bearer {legacy}")
        assert resp.status_code == 401
        assert headers is None

    def test_forged_header_is_dropped_with_assertions_off(self):
        with patch.object(config, "GATEWAY_CORE_ASSERTION", False):
            resp, headers = self._forwarded_headers(f"Bearer {self._user_token()}")
        assert resp.status_code == 200
        assert self.HEADER not in {k.lower() for k in headers}

    def test_malformed_signing_keys_are_refused(self):
        bad = ([], [_private_jwk("a")] * 3, [{**_private_jwk("a"), "crv": "P-384"}],
               [{k: v for k, v in _private_jwk("a").items() if k != "d"}],
               [_private_jwk("same"), _private_jwk("same")])
        for keys in bad:
            with self.assertRaises(RuntimeError):
                config._load_signing_keys(json.dumps(keys))
        with self.assertRaises(RuntimeError):
            config._load_signing_keys("not json")


if __name__ == "__main__":
    unittest.main()
