# covers: backend/api_host/gateway_assertion.py, backend/api_host/middleware.py
"""Core trust of the MCP OAuth gateway's user assertion (ADR 0017)."""

import base64
import json
import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from backend.api_host.config import AppConfig
from backend.api_host.gateway_assertion import (
    GATEWAY_ASSERTION_HEADER,
    GATEWAY_IDENTITY_SCOPE_KEY,
    GatewayAssertionStripMiddleware,
    GatewayConfigurationError,
    build_gateway_verifier,
)
from backend.api_host.middleware import ActorHeaderMiddleware, add_auth_middleware
from backend.runtime.request_context import (
    ACTOR_ID_HEADER,
    ACTOR_NAME_HEADER,
    AUTH_SOURCE_HEADER,
)

ISSUER = "https://gateway.example.com"
AUDIENCE = "https://core.example.com"
CORE_AUTH = dict(auth_enabled=True, auth_password="secret")
KEY = ec.generate_private_key(ec.SECP256R1())
OTHER_KEY = ec.generate_private_key(ec.SECP256R1())


@pytest.fixture
def jwks_path(tmp_path):
    public = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(KEY.public_key()))
    path = tmp_path / "jwks.json"
    path.write_text(json.dumps({"keys": [{**public, "kid": "k1"}]}))
    return str(path)


def _assertion(key=KEY, kid="k1", alg="ES256", typ="co-gw+jwt", lifetime=60, **claims):
    now = int(time.time())
    payload = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "google:1234",
        "email": "alice@example.org",
        "idp": "google",
        "scope": "mcp:read mcp:write",
        "iat": now,
        "exp": now + lifetime,
        "jti": str(uuid.uuid4()),
        **claims,
    }
    if alg == "HS256":
        key = "a-shared-secret-of-at-least-32-bytes!"
    return jwt.encode(payload, key, algorithm=alg, headers={"typ": typ, "kid": kid})


def _config(jwks_path=None, **overrides):
    gateway = (
        {
            "mcp_gateway_issuer": ISSUER,
            "mcp_gateway_audience": AUDIENCE,
            "mcp_gateway_jwks": jwks_path,
        }
        if jwks_path
        else {}
    )
    defaults = dict(
        auth_enabled=False,
        auth_username="admin",
        auth_password=None,
        auth_bearer_token=None,
    )
    return AppConfig(**{**defaults, **gateway, **overrides})


def _client(config):
    """An app layered like create_app: strip outermost, then auth, then actor headers."""
    app = FastAPI()

    @app.api_route("/mcp/echo", methods=["GET", "POST"])
    @app.post("/execute_tool")
    @app.get("/api/open")
    async def echo(request: Request):
        return {
            "actor": request.headers.get(ACTOR_ID_HEADER),
            "name": request.headers.get(ACTOR_NAME_HEADER),
            "source": request.headers.get(AUTH_SOURCE_HEADER),
            "assertion_header": request.headers.get(GATEWAY_ASSERTION_HEADER),
            "identity": request.scope.get(GATEWAY_IDENTITY_SCOPE_KEY),
            "body": (await request.body()).decode() or None,
        }

    verifier = build_gateway_verifier(config)
    app.add_middleware(ActorHeaderMiddleware)
    add_auth_middleware(app, config, gateway_verifier=verifier)
    app.add_middleware(GatewayAssertionStripMiddleware, capture=verifier is not None)
    return TestClient(app)


def _basic(user="admin", password="secret"):
    creds = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {creds}"}


@pytest.mark.parametrize(
    "claims,name",
    [({}, "alice@example.org"), ({"name": "Alice Example"}, "Alice Example")],
)
def test_valid_assertion_sets_the_actor_and_ignores_client_actor_headers(
    jwks_path, claims, name
):
    """The actor and its display name (the name claim, else the email) come
    from the assertion, never from client actor headers."""
    client = _client(_config(jwks_path))
    resp = client.get(
        "/mcp/echo",
        headers={
            GATEWAY_ASSERTION_HEADER: _assertion(**claims),
            ACTOR_ID_HEADER: "mallory",
            ACTOR_NAME_HEADER: "Mallory",
            AUTH_SOURCE_HEADER: "basic",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert (body["actor"], body["source"]) == ("google:1234", "gateway")
    assert body["name"] == name
    assert body["assertion_header"] is None
    assert body["identity"] == {
        "sub": "google:1234",
        "email": "alice@example.org",
        "idp": "google",
        "scope": "mcp:read mcp:write",
        **claims,
    }


@pytest.mark.parametrize(
    "make_assertion",
    [
        lambda: _assertion(lifetime=-60),
        lambda: _assertion(aud="https://other-core.example.com"),
        lambda: _assertion(iss="https://other-gateway.example.com"),
        lambda: _assertion(alg="HS256"),
        lambda: _assertion(kid="unknown"),
        lambda: _assertion(key=OTHER_KEY),
        lambda: _assertion(typ="at+jwt"),
        lambda: _assertion(lifetime=61),
        lambda: _assertion(iat=int(time.time()) + 90),
        lambda: "not-a-jwt",
    ],
)
@pytest.mark.parametrize("required", [False, True])
def test_failing_assertion_is_401_never_anonymous_or_core_credentials(
    jwks_path, make_assertion, required
):
    # Built at run time: time-relative claims must not age between collection and run.
    config = _config(jwks_path, mcp_gateway_required=required, **CORE_AUTH)
    resp = _client(config).get(
        "/mcp/echo", headers={GATEWAY_ASSERTION_HEADER: make_assertion(), **_basic()}
    )
    assert resp.status_code == 401


def test_gateway_only_core_verifies_mcp_and_leaves_other_routes_open(jwks_path):
    client = _client(_config(jwks_path))
    forged = {GATEWAY_ASSERTION_HEADER: "x"}
    assert client.get("/mcp/echo", headers=forged).status_code == 401
    open_route = client.get("/api/open", headers=forged)
    assert open_route.status_code == 200
    assert set(open_route.json().values()) == {None}


def test_without_verification_the_header_never_reaches_the_app():
    resp = _client(_config()).get(
        "/mcp/echo", headers={GATEWAY_ASSERTION_HEADER: _assertion()}
    )
    assert resp.status_code == 200
    assert set(resp.json().values()) == {None}


def test_required_gateway_refuses_assertionless_mcp_but_core_routes_keep_credentials(
    jwks_path,
):
    client = _client(
        _config(
            jwks_path,
            mcp_gateway_required=True,
            auth_enabled=True,
            auth_password="secret",
            auth_bearer_token="core-token",
        )
    )
    for headers in ({}, _basic(), {"Authorization": "Bearer core-token"}):
        assert client.get("/mcp/echo", headers=headers).status_code == 401
    writes = {**_basic(), "X-Requested-With": "test"}
    assert client.post("/execute_tool", headers=writes).status_code == 200
    assert client.post("/execute_tool").status_code == 401


def _tool_call(name, **message):
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": {}},
        **message,
    }


ANONYMOUS_D1 = dict(
    CORE_AUTH, auth_bearer_token="core-token", mcp_gateway_anonymous_with_core_auth=True
)


@pytest.mark.parametrize("core_auth", [False, True])
def test_mixed_gateway_lets_assertionless_mcp_through_as_anonymous(
    jwks_path, core_auth
):
    client = _client(_config(jwks_path, **(ANONYMOUS_D1 if core_auth else {})))
    resp = client.get("/mcp/echo")
    assert resp.status_code == 200
    assert resp.json()["actor"] is None
    read = json.dumps(_tool_call("search_graph"))
    resp = client.post("/mcp/echo", content=read)
    assert resp.status_code == 200
    assert resp.json()["body"] == read
    if core_auth:
        resp = client.get("/mcp/echo", headers=_basic())
        assert (resp.json()["actor"], resp.json()["source"]) == ("admin", "basic")
        assert client.get("/api/open").status_code == 401
    else:
        # Without core auth no Authorization value is checked on /mcp.
        bearer = {"Authorization": "Bearer cloud-run-id-token"}
        assert client.get("/mcp/echo", headers=bearer).status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        _tool_call("add_nodes"),
        _tool_call("read_node_attachment"),
        [_tool_call("search_graph"), _tool_call("delete_nodes")],
        '{"jsonrpc": "2.0", "id": 1, "method": "tools/call", '
        '"params": {"name": "search_graph", "name": "add_nodes"}}',
        ["not a message"],
        "not json",
        "",
    ],
)
def test_anonymous_mcp_beside_core_auth_is_read_only(jwks_path, body):
    client = _client(_config(jwks_path, **ANONYMOUS_D1))
    content = body if isinstance(body, str) else json.dumps(body)
    resp = client.post("/mcp/echo", content=content)
    assert resp.status_code == 401
    # A core credential still reaches every tool.
    headers = {"Authorization": "Bearer core-token"}
    assert client.post("/mcp/echo", content=content, headers=headers).status_code == 200


@pytest.mark.parametrize(
    "authorization",
    [
        "Bearer cloud-run-id-token",
        "Basic " + base64.b64encode(b"admin:wrong").decode(),
        "Digest abc",
    ],
)
def test_wrong_core_credential_is_401_never_anonymous(jwks_path, authorization):
    client = _client(_config(jwks_path, **ANONYMOUS_D1))
    headers = {"Authorization": authorization}
    assert client.get("/mcp/echo", headers=headers).status_code == 401
    read = json.dumps(_tool_call("search_graph"))
    assert client.post("/mcp/echo", content=read, headers=headers).status_code == 401


def test_mixed_gateway_keeps_core_auth_401_by_default(jwks_path, monkeypatch):
    monkeypatch.delenv("MCP_GATEWAY_ANONYMOUS_WITH_CORE_AUTH", raising=False)
    client = _client(_config(jwks_path, **CORE_AUTH))
    for headers in ({}, {"Authorization": "Bearer cloud-run-id-token"}):
        assert client.get("/mcp/echo", headers=headers).status_code == 401
        assert client.post("/mcp/echo", headers=headers).status_code == 401
    assert client.get("/mcp/echo", headers=_basic()).status_code == 200


@pytest.mark.parametrize(
    "env",
    [
        {"MCP_GATEWAY_ISSUER": ISSUER},
        {"MCP_GATEWAY_ISSUER": ISSUER, "MCP_GATEWAY_AUDIENCE": AUDIENCE},
        {"MCP_GATEWAY_REQUIRED": "yes"},
        {"MCP_GATEWAY_REQUIRED": "true"},
        {"MCP_GATEWAY_ANONYMOUS_WITH_CORE_AUTH": "1"},
        {
            "MCP_GATEWAY_ISSUER": ISSUER,
            "MCP_GATEWAY_AUDIENCE": AUDIENCE,
            "MCP_GATEWAY_JWKS": "/unread.json",
            "MCP_GATEWAY_REQUIRED": "true",
            "MCP_AUTH_ENABLED": "false",
        },
    ],
)
def test_inconsistent_gateway_settings_are_refused_at_boot(monkeypatch, env):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match="MCP_GATEWAY"):
        AppConfig.from_env()


@pytest.mark.parametrize(
    "content", [None, "not json", '{"keys": []}', '{"keys": [{"kty": "RSA"}]}']
)
def test_missing_or_malformed_jwks_is_refused_at_boot(tmp_path, content):
    path = tmp_path / "jwks.json"
    if content is not None:
        path.write_text(content)
    with pytest.raises(GatewayConfigurationError):
        build_gateway_verifier(_config(str(path)))


def _attachment_boot(config, tmp_path):
    from backend.api_host.server import create_app

    graph = tmp_path / "graph.json"
    graph.write_text('{"nodes": [], "edges": []}')
    config.graph_file = str(graph)
    config.sessions_dir = str(tmp_path / "sessions")
    return create_app(config)


def test_create_app_strips_the_header_outermost_and_boots_attachments_behind_a_required_gateway(
    jwks_path, tmp_path
):
    app = _attachment_boot(
        _config(jwks_path, mcp_gateway_required=True, mcp_attachment_tools="read"),
        tmp_path,
    )
    assert app.user_middleware[0].cls is GatewayAssertionStripMiddleware
    assert app.user_middleware[0].kwargs == {"capture": True}


@pytest.mark.parametrize(
    "gateway,overrides",
    [
        # MCP_AUTH_ENABLED=false never counts, with or without a gateway.
        (False, dict(CORE_AUTH, mcp_auth_enabled=False)),
        (True, dict(CORE_AUTH, mcp_auth_enabled=False)),
        # Mixed gateway where anonymous callers reach /mcp.
        (True, {}),
        (True, dict(CORE_AUTH, mcp_gateway_anonymous_with_core_auth=True)),
    ],
)
def test_attachment_tools_refused_where_anonymous_callers_reach_mcp(
    jwks_path, tmp_path, gateway, overrides
):
    config = _config(
        jwks_path if gateway else None, mcp_attachment_tools="read", **overrides
    )
    with pytest.raises(ValueError, match="authenticated MCP paths"):
        _attachment_boot(config, tmp_path)
