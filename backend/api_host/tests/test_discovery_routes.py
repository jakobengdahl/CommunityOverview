# covers: backend/api_host/discovery_routes.py, backend/api_host/middleware.py
"""The ARD manifest route, its allowlist builder and the auth bypass for it."""

import asyncio
import copy
import hashlib
import inspect
import json
import os
import secrets
import itertools
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api_host import discovery_routes
from backend.api_host.discovery_routes import ARD_MANIFEST_PATH, DiscoveryManifest
from backend.api_host.server import create_app
from backend.api_host.tests.test_auth_middleware import _make_config
from backend.config import config_loader
from backend.config.discovery_config import (
    SERVER_CARD_SCHEMA_URI,
    DiscoveryConfigError,
)
from backend.core import Node
from backend.core.write_modes import WriteModes
from backend.runtime.authorization import (
    GraphAccessNarrowing,
    GraphAuthorizationDecision,
)
from backend.runtime.session_context import SESSION_ID_HEADER
from backend.skills.loader import MCPSkillsConfig, SkillsConfig
from backend.skills.mcp import (
    CoreSkillProvider,
    InProcessSkillChangePublisher,
    SkillsExtension,
    apply_catalog,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
TOKEN = "instance-token"
BEARER = {"Authorization": f"Bearer {TOKEN}"}
# 2026-11-28T09:00:00Z
MTIME = 1795856400
DISCOVERY = {
    "mode": "listed",
    "mcp_front": "oauth_gateway",
    "public_base_url": "https://graph.example.org",
    "publisher_domain": "graph.example.org",
    "entry": {
        "slug": "research-graph",
        "display_name": "Research knowledge graph",
        "description": "Knowledge graph of research actors, initiatives and resources.",
        "representative_queries": [
            "Which initiatives work on open research data?",
            "Find guidelines about data sharing",
        ],
        "tags": ["knowledge-graph"],
    },
    "cache_max_age_seconds": 120,
}
EXPECTED_ENTRY = {
    "identifier": "urn:air:graph.example.org:research-graph:mcp",
    "displayName": "Research knowledge graph",
    "type": "application/mcp-server-card+json",
    "data": {
        "$schema": SERVER_CARD_SCHEMA_URI,
        "name": "graph.example.org/research-graph",
        "version": "1.0.0",
        "title": "Research knowledge graph",
        "description": "Knowledge graph of research actors, initiatives and resources.",
        "remotes": [
            {"type": "streamable-http", "url": "https://graph.example.org/mcp"}
        ],
    },
    "description": "Knowledge graph of research actors, initiatives and resources.",
    "representativeQueries": [
        "Which initiatives work on open research data?",
        "Find guidelines about data sharing",
    ],
    "tags": ["knowledge-graph"],
    "updatedAt": "2026-11-28T09:00:00Z",
}
# Every key the core server entry may carry, at any depth.
ALLOWED_KEYS = {
    "entries",
    *EXPECTED_ENTRY,
    *EXPECTED_ENTRY["data"],
    *EXPECTED_ENTRY["data"]["remotes"][0],
}


def _profile(tmp_path, monkeypatch, discovery=None, schema=None):
    """Select a profile directory holding the given discovery and schema files."""
    profile = tmp_path / "profile"
    profile.mkdir(exist_ok=True)
    if schema is not None:
        (profile / "schema_config.json").write_text(json.dumps(schema))
    if discovery is not None:
        path = profile / "discovery_config.json"
        path.write_text(json.dumps({"discovery": discovery}), encoding="utf-8")
        os.utime(path, (MTIME, MTIME))
    monkeypatch.setenv("SCHEMA_FILE", str(profile / "schema_config.json"))


def _client(guarded, **overrides):
    auth = {"auth_enabled": True, "auth_bearer_token": TOKEN} if guarded else {}
    config, _ = _make_config(**auth, **overrides)
    return TestClient(create_app(config))


def _strings(value, keys_only=False):
    """Every mapping key and (unless ``keys_only``) string value, at any depth."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _strings(item, keys_only)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item, keys_only)
    elif isinstance(value, str) and not keys_only:
        yield value


@pytest.mark.parametrize("discovery", [None, {"mode": "off"}])
@pytest.mark.parametrize("guarded", [True, False])
def test_off_leaves_the_path_unregistered_and_guarded(
    tmp_path, monkeypatch, discovery, guarded
):
    _profile(tmp_path, monkeypatch, discovery)
    client = _client(guarded)

    anonymous = client.get(ARD_MANIFEST_PATH)
    with_auth = client.get(ARD_MANIFEST_PATH, headers=BEARER)

    assert anonymous.status_code == (401 if guarded else 404)
    assert with_auth.status_code == 404


@pytest.mark.parametrize(
    "mode, front, guarded",
    [("listed", "oauth_gateway", True), ("public", "direct", False)],
)
def test_manifest_is_the_allowlisted_server_entry_with_caching_headers(
    tmp_path, monkeypatch, mode, front, guarded
):
    _profile(tmp_path, monkeypatch, {**DISCOVERY, "mode": mode, "mcp_front": front})
    response = _client(guarded).get(ARD_MANIFEST_PATH)

    assert response.status_code == 200
    assert response.json() == {"entries": [EXPECTED_ENTRY]}
    assert response.headers["content-type"] == "application/json"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "public, max-age=120"
    assert response.headers["etag"] == (
        f'"{hashlib.sha256(response.content).hexdigest()}"'
    )
    assert response.headers["last-modified"] == "Sat, 28 Nov 2026 09:00:00 GMT"


def test_listed_manifest_leaks_nothing_from_graph_schema_or_request(
    tmp_path, monkeypatch
):
    sentinel = f"sentinel{secrets.token_hex(8)}"
    schema = json.loads((REPO_ROOT / "config/default/schema_config.json").read_text())
    schema["presentation"]["title"] = sentinel
    schema["presentation"]["prompt_prefix"] = sentinel
    for node_type in schema["schema"]["node_types"].values():
        node_type["description"] = sentinel
    _profile(tmp_path, monkeypatch, DISCOVERY, schema)
    config, graph_path = _make_config(auth_enabled=True, auth_bearer_token=TOKEN)
    nodes = [
        {"id": f"{sentinel}-actor", "type": "Actor", "name": sentinel},
        {
            "id": f"{sentinel}-skill",
            "type": "Skill",
            "name": sentinel,
            "description": sentinel,
            "metadata": {
                "content": sentinel,
                "when_to_use": sentinel,
                "discoverable": True,
            },
        },
    ]
    Path(graph_path).write_text(json.dumps({"nodes": nodes, "edges": []}))
    client = TestClient(create_app(config))
    assert client.get(f"/api/nodes/{sentinel}-actor", headers=BEARER).status_code == 200

    response = client.get(
        f"{ARD_MANIFEST_PATH}?q={sentinel}",
        headers={
            "Host": f"{sentinel}.example",
            "X-Forwarded-Host": f"{sentinel}.example",
            "X-Actor-Id": sentinel,
            "Cookie": f"{sentinel}={sentinel}",
        },
    )

    assert response.status_code == 200
    manifest = response.json()
    assert not [text for text in _strings(manifest) if sentinel in text]
    assert {text for text in _strings(manifest) if text.startswith("urn:air:")} == {
        EXPECTED_ENTRY["identifier"]
    }
    assert set(_strings(manifest, keys_only=True)) <= ALLOWED_KEYS


class _LocalGraphOnly:
    """Allows reads but hides nodes of other graphs, as a tenant-scoped hook."""

    def evaluate(self, context):
        return GraphAuthorizationDecision(
            allowed=True, graph_access=GraphAccessNarrowing(enabled=True)
        )


@pytest.mark.parametrize("mode", ["listed", "public"])
def test_public_lists_only_discoverable_anonymously_readable_valid_skills(
    tmp_path, monkeypatch, mode
):
    sentinel = f"sentinel{secrets.token_hex(8)}"
    _profile(tmp_path, monkeypatch, {**DISCOVERY, "mode": mode, "mcp_front": "direct"})
    config, graph_path = _make_config()

    def skill(name, when_to_use, **metadata):
        return {
            "id": f"{name.replace(' ', '-')}-id",
            "type": "Skill",
            "name": name,
            "metadata": {"content": "# Body", "when_to_use": when_to_use, **metadata},
        }

    nodes = [
        skill("Published skill", "Use when\n  publishing", discoverable=True),
        skill(f"{sentinel} unflagged", sentinel),
        skill(f"{sentinel} off", sentinel, discoverable=False),
        skill(f"{sentinel} string", sentinel, discoverable="true"),
        skill(
            f"{sentinel} tenant",
            sentinel,
            discoverable=True,
            origin_graph_id="tenant-b",
        ),
        skill(f"{sentinel} url", f"See https://{sentinel}.example/", discoverable=True),
        skill(
            f"{sentinel} urn", f"urn:air:{sentinel}.example:x:mcp", discoverable=True
        ),
        skill(f"{sentinel} html", f"Use <b>{sentinel}</b>", discoverable=True),
        {
            **skill(f"{sentinel} edge", sentinel, discoverable=True),
            "updated_at": "0001-01-01T00:00:00+01:00",
        },
    ]
    Path(graph_path).write_text(json.dumps({"nodes": nodes, "edges": []}))
    with patch(
        "backend.config.config_loader.get_skills_config",
        return_value=SkillsConfig(mcp=MCPSkillsConfig(enabled=True)),
    ):
        app = create_app(config, authorization_hook=_LocalGraphOnly())
    catalogue = app.state.mcp._extensions[0]

    manifest = TestClient(app).get(ARD_MANIFEST_PATH).json()

    # Every rejected node is served over MCP, so only the filters keep it out.
    assert len(catalogue.entries) == len(nodes) + 2
    assert not [text for text in _strings(manifest) if sentinel in text]
    assert manifest["entries"][0] == EXPECTED_ENTRY
    if mode == "listed":
        assert len(manifest["entries"]) == 1
        return
    own = "urn:air:graph.example.org:research-graph:skill."
    assert [e["identifier"] for e in manifest["entries"][1:]] == [
        f"{own}graph-working-method",
        f"{own}graph-semantics",
        f"{own}published-skill",
    ]
    uri = "skill://published-skill/SKILL.md"
    digest = catalogue.entries[uri]["resources"][0]["digest"]
    published = manifest["entries"][3]
    assert published.pop("updatedAt") is not None
    assert published == {
        "identifier": f"{own}published-skill",
        "displayName": "Published skill",
        "type": "application/agent-skills+md",
        "url": uri,
        "description": "Use when publishing",
        "metadata": {
            "mcpServer": EXPECTED_ENTRY["identifier"],
            "sha256": digest.removeprefix("sha256:"),
        },
    }


def _asgi(app, method, path, raw_path=b"", headers=()):
    """Send one request with exact path bytes; returns the status code."""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"testserver"), *headers],
        "client": ("127.0.0.1", 1),
        "server": ("testserver", 80),
    }
    if raw_path is not None:
        scope["raw_path"] = raw_path or path.encode()
    statuses = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            statuses.append(message["status"])

    asyncio.run(app(scope, receive, send))
    return statuses[0]


@pytest.mark.parametrize(
    "method, path, raw_path",
    [
        ("POST", ARD_MANIFEST_PATH, b""),
        ("PUT", ARD_MANIFEST_PATH, b""),
        ("GET", ARD_MANIFEST_PATH, None),
        ("GET", ARD_MANIFEST_PATH, b"/.well-known%2Fard.json"),
        ("GET", ARD_MANIFEST_PATH, b"/.well-known/ard%2Ejson"),
        ("GET", ARD_MANIFEST_PATH, b"/%2Ewell-known/ard.json"),
        ("GET", ARD_MANIFEST_PATH, b"/.well-known/./ard.json"),
        ("GET", ARD_MANIFEST_PATH, b"/x/../.well-known/ard.json"),
        ("GET", "/.well-known/ard.json/", b""),
        ("GET", "/.well-known//ard.json", b""),
        ("GET", "/.well-known/ARD.json", b""),
        ("GET", "/.WELL-KNOWN/ard.json", b""),
        ("GET", "/.well-known/ard.jsonx", b""),
        ("GET", "/.well-known/other.json", b""),
        ("GET", "/api/nodes", b""),
        ("GET", "/mcp", b""),
        ("GET", "/api/.well-known/ard.json", b""),
        # Decoded path disagrees with the exact raw bytes.
        ("GET", "/api/nodes", ARD_MANIFEST_PATH.encode()),
    ],
)
def test_bypass_admits_only_the_exact_raw_path_for_get_and_head(
    tmp_path, monkeypatch, method, path, raw_path
):
    _profile(tmp_path, monkeypatch, DISCOVERY)
    app = _client(True).app

    assert _asgi(app, method, path, raw_path) == 401
    assert _asgi(app, "GET", ARD_MANIFEST_PATH) == 200
    assert _asgi(app, "HEAD", ARD_MANIFEST_PATH) == 200


@pytest.mark.parametrize(
    "mode, front, guarded",
    [("listed", "oauth_gateway", True), ("public", "direct", False)],
)
def test_body_and_etag_do_not_depend_on_the_caller(
    tmp_path, monkeypatch, mode, front, guarded
):
    store_reads = []
    monkeypatch.setattr(
        WriteModes,
        "store_holds_unreadable_records",
        lambda self: store_reads.append(self) or True,
    )
    _profile(tmp_path, monkeypatch, {**DISCOVERY, "mode": mode, "mcp_front": front})
    client = _client(guarded)

    responses = [
        client.get(ARD_MANIFEST_PATH, headers=headers)
        for headers in (
            {},
            BEARER,
            {"Authorization": "Bearer wrong"},
            {"Host": "evil.example", "X-Forwarded-Host": "evil.example"},
            {"X-Actor-Id": "someone", "Cookie": "co_session=forged"},
            {SESSION_ID_HEADER: "some-session"},
        )
    ]

    assert {response.status_code for response in responses} == {200}
    assert store_reads == []
    assert len({response.content for response in responses}) == 1
    assert len({response.headers["etag"] for response in responses}) == 1
    assert "set-cookie" not in {
        key.lower() for response in responses for key in response.headers
    }


def test_matching_if_none_match_gets_304_and_the_build_is_reused(tmp_path, monkeypatch):
    builds = []
    build = discovery_routes.build_discovery_manifest
    monkeypatch.setattr(
        discovery_routes,
        "build_discovery_manifest",
        lambda *args: builds.append(args) or build(*args),
    )
    _profile(tmp_path, monkeypatch, DISCOVERY)
    client = _client(True)
    first = client.get(ARD_MANIFEST_PATH)
    etag = first.headers["etag"]

    head = client.head(ARD_MANIFEST_PATH)
    responses = {
        value: client.get(ARD_MANIFEST_PATH, headers={"If-None-Match": value})
        for value in (etag, f"W/{etag}", f'"other", {etag}', "*", '"other"')
    }

    assert (head.status_code, head.content, head.headers["etag"]) == (200, b"", etag)
    assert [r.status_code for r in responses.values()] == [304, 304, 304, 304, 200]
    not_modified = responses[etag]
    assert not_modified.content == b""
    assert not_modified.headers["etag"] == etag
    assert not_modified.headers["x-content-type-options"] == "nosniff"
    assert not_modified.headers["cache-control"] == "public, max-age=120"
    assert responses['"other"'].content == first.content
    assert len(builds) == 1

    # A rebuild from the same file (a restart) reproduces body and ETag.
    assert _client(True).get(ARD_MANIFEST_PATH).headers["etag"] == etag
    changed = copy.deepcopy(DISCOVERY)
    changed["entry"]["tags"] = ["other-tag"]
    _profile(tmp_path, monkeypatch, changed)
    assert _client(True).get(ARD_MANIFEST_PATH).headers["etag"] != etag


@pytest.mark.parametrize("origins", [["*"], ["https://page.example"]])
@pytest.mark.parametrize("guarded", [True, False])
def test_manifest_gets_no_cors_headers_while_other_paths_keep_them(
    tmp_path, monkeypatch, origins, guarded
):
    _profile(
        tmp_path, monkeypatch, {**DISCOVERY, "mode": "listed", "mcp_front": "direct"}
    )
    client = _client(guarded, cors_allowed_origins=origins)
    origin = {"Origin": "https://page.example"}
    preflight = {**origin, "Access-Control-Request-Method": "GET"}

    get = client.get(ARD_MANIFEST_PATH, headers=origin)
    options = client.options(ARD_MANIFEST_PATH, headers=preflight)
    other = client.options("/health", headers=preflight)

    assert get.status_code == 200
    assert options.status_code == 405
    for response in (get, options):
        assert not [
            k for k in response.headers if k.lower().startswith("access-control-")
        ]
    assert "access-control-allow-origin" in other.headers


SKILL_ID = "published-skill-id"


def _skill_node(name, node_id=SKILL_ID, **metadata):
    return {
        "id": node_id,
        "type": "Skill",
        "name": name,
        "metadata": {"content": "# Body", "when_to_use": "Use it", **metadata},
        "updated_at": "2026-11-28T10:00:00+00:00",
    }


def _app(tmp_path, monkeypatch, mode="public", nodes=(), hook=None, debounce=0.01):
    """An unguarded app in ``mode`` with the skills extension and a schema file."""
    monkeypatch.setattr(discovery_routes, "REBUILD_DEBOUNCE_SECONDS", debounce)
    schema = json.loads((REPO_ROOT / "config/default/schema_config.json").read_text())
    front = "direct" if mode == "public" else "oauth_gateway"
    _profile(
        tmp_path, monkeypatch, {**DISCOVERY, "mode": mode, "mcp_front": front}, schema
    )
    os.utime(tmp_path / "profile/schema_config.json", (MTIME + 60, MTIME + 60))
    config, graph_path = _make_config()
    Path(graph_path).write_text(json.dumps({"nodes": list(nodes), "edges": []}))
    with patch(
        "backend.config.config_loader.get_skills_config",
        return_value=SkillsConfig(mcp=MCPSkillsConfig(enabled=True)),
    ):
        return create_app(config, authorization_hook=hook)


def _settled(app):
    """The served manifest once the pending rebuild, if any, has finished."""
    cache = app.state.discovery_manifest
    worker = cache._worker
    if worker is not None:
        worker.join(10)
    return {e["identifier"]: e for e in json.loads(cache.manifest.body)["entries"]}


def _changed_schema():
    raw = config_loader.FileSchemaSource().load()
    raw["schema"]["node_types"]["Dataset"] = {"description": "Tables"}
    return raw


OWN = "urn:air:graph.example.org:research-graph:"
SERVER, METHOD, SEMANTICS, PUBLISHED = (
    f"{OWN}mcp",
    f"{OWN}skill.graph-working-method",
    f"{OWN}skill.graph-semantics",
    f"{OWN}skill.published-skill",
)


@pytest.mark.parametrize("mode", ["listed", "public"])
def test_restart_with_unchanged_sources_keeps_updated_at_and_etag(
    tmp_path, monkeypatch, mode
):
    nodes = [_skill_node("Published skill", discoverable=True)]

    def served(app):
        response = TestClient(app).get(ARD_MANIFEST_PATH)
        return (
            response.content,
            response.headers["etag"],
            response.headers["last-modified"],
        )

    app = _app(tmp_path, monkeypatch, mode, nodes)
    first = served(app)
    assert served(_app(tmp_path, monkeypatch, mode, nodes)) == first
    entries = _settled(app)
    if mode == "public":
        source = Path(inspect.getsourcefile(CoreSkillProvider)).stat().st_mtime
        assert entries[METHOD]["updatedAt"] == datetime.fromtimestamp(
            int(source), tz=timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        assert entries[SEMANTICS]["updatedAt"] == "2026-11-28T09:01:00Z"
        return
    # listed holds no schema-derived text, so a schema change never rebuilds it.
    with TestClient(app) as client:
        result = client.portal.call(app.state.schema_changes.apply, _changed_schema())
    assert result == {"accepted": True, "changed": True}
    assert served(app) == first
    assert app.state.discovery_manifest._worker is None


def test_skill_node_schema_and_catalogue_changes_move_only_their_entries(
    tmp_path, monkeypatch
):
    app = _app(
        tmp_path, monkeypatch, nodes=[_skill_node("Published skill", discoverable=True)]
    )
    storage, cache = app.state.graph_storage, app.state.discovery_manifest
    extension = app.state.mcp._extensions[0]
    events, builds = [], []
    storage.add_system_listener(events.append)
    build = cache._build
    cache._build = lambda **rebuild: builds.append(rebuild) or build(**rebuild)
    start = _settled(app)
    start_etag = cache.manifest.etag

    def stamp(event):
        return event.occurred_at.strftime("%Y-%m-%dT%H:%M:%SZ")

    # A Skill node change outside the entry rebuilds to the same bytes.
    storage.update_node(SKILL_ID, {"description": "Another description"})
    assert _settled(app) == start
    assert (len(builds), cache.manifest.etag) == (1, start_etag)

    storage.update_node(
        SKILL_ID, {"metadata": {"when_to_use": "Use it now"}}, metadata_merge=True
    )
    after_node = _settled(app)
    assert after_node[PUBLISHED]["description"] == "Use it now"
    assert after_node[PUBLISHED]["updatedAt"] == stamp(events[-1])
    assert {k: after_node[k] for k in (SERVER, METHOD, SEMANTICS)} == {
        k: start[k] for k in (SERVER, METHOD, SEMANTICS)
    }
    assert cache.manifest.etag != start_etag

    with TestClient(app) as client:
        client.portal.call(app.state.schema_changes.apply, _changed_schema())
        after_schema = _settled(app)
        assert after_schema[SEMANTICS]["metadata"] != after_node[SEMANTICS]["metadata"]
        assert after_schema[SEMANTICS]["updatedAt"] > after_node[SEMANTICS]["updatedAt"]
        assert {k: after_schema[k] for k in (SERVER, METHOD)} == {
            k: after_node[k] for k in (SERVER, METHOD)
        }
        # The schema change also refreshed the catalogue, which serves the
        # node's new revision, so its digest moved too.
        assert builds[-1]["schema_revision"] == 1

        # A new node is listed once the catalogue serves it, even when
        # publishing the resource-list change fails after the swap.
        storage.add_nodes(
            [Node(**_skill_node("Second skill", "second-id", discoverable=True))], []
        )
        assert f"{OWN}skill.second-skill" not in _settled(app)
        failing = InProcessSkillChangePublisher(app.state.mcp._subscriptions)
        failing.publish = AsyncMock(side_effect=RuntimeError("bus down"))
        with pytest.raises(RuntimeError):
            client.portal.call(
                apply_catalog,
                app.state.mcp,
                extension,
                SkillsExtension(
                    extension.providers, extension.ttl_ms, extension.cache_scope
                ),
                failing,
            )
        assert f"{OWN}skill.second-skill" in _settled(app)

        # An owner-only swap serves the same files yet can end a listing.
        updated = SkillsExtension(
            extension.providers, extension.ttl_ms, extension.cache_scope
        )
        uri = "skill://second-skill/SKILL.md"
        updated.owners = {**updated.owners, uri: (object(), updated.owners[uri][1])}
        client.portal.call(
            apply_catalog,
            app.state.mcp,
            extension,
            updated,
            InProcessSkillChangePublisher(app.state.mcp._subscriptions),
        )
    assert f"{OWN}skill.second-skill" not in _settled(app)
    response = TestClient(app).get(ARD_MANIFEST_PATH)
    assert response.headers["etag"] == (
        f'"{hashlib.sha256(response.content).hexdigest()}"'
    )


class _Narrowable:
    """Allows reads; narrowing to the local graph is switched on later."""

    def __init__(self):
        self.narrowed = False

    def evaluate(self, context):
        return GraphAuthorizationDecision(
            allowed=True, graph_access=GraphAccessNarrowing(enabled=self.narrowed)
        )


@pytest.mark.parametrize(
    "revoke",
    [
        lambda app, hook: app.state.graph_storage.update_node(
            SKILL_ID, {"metadata": {"discoverable": False}}, metadata_merge=True
        ),
        lambda app, hook: app.state.graph_storage.set_nodes_archived([SKILL_ID], True),
        lambda app, hook: app.state.graph_storage.delete_nodes([SKILL_ID], True),
        # Policy changes raise no graph event; any later rebuild applies them.
        lambda app, hook: (
            setattr(hook, "narrowed", True),
            app.state.discovery_manifest.changed(),
        ),
    ],
    ids=["undiscoverable", "archived", "deleted", "narrowed"],
)
def test_revoked_skill_leaves_the_manifest_at_the_next_rebuild(
    tmp_path, monkeypatch, revoke
):
    hook = _Narrowable()
    node = _skill_node("Published skill", discoverable=True, origin_graph_id="other")
    app = _app(tmp_path, monkeypatch, nodes=[node], hook=hook)
    assert PUBLISHED in _settled(app)

    revoke(app, hook)

    assert PUBLISHED not in _settled(app)
    assert "skill://published-skill/SKILL.md" in app.state.mcp._extensions[0].entries
    assert PUBLISHED not in TestClient(app).get(ARD_MANIFEST_PATH).text


def test_failed_rebuild_keeps_serving_the_last_manifest_and_retries_unprompted(
    tmp_path, monkeypatch
):
    sentinel = f"sentinel{secrets.token_hex(8)}"
    app = _app(
        tmp_path, monkeypatch, nodes=[_skill_node("Published skill", discoverable=True)]
    )
    cache = app.state.discovery_manifest
    served = cache.manifest
    validate = discovery_routes._validate_against_pinned_schemas
    recovered, failures = threading.Event(), []

    def flaky(manifest):
        if not recovered.is_set():
            failures.append(manifest)
            raise DiscoveryConfigError(sentinel, rule="manifest")
        validate(manifest)

    monkeypatch.setattr(discovery_routes, "_validate_against_pinned_schemas", flaky)
    with patch.object(discovery_routes, "logger") as logger:
        app.state.graph_storage.update_node(
            SKILL_ID,
            {"metadata": {"discoverable": False, "when_to_use": sentinel}},
            metadata_merge=True,
        )
        deadline = time.monotonic() + 10
        while len(failures) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)

        response = TestClient(app).get(ARD_MANIFEST_PATH)
        assert len(failures) >= 2
        assert cache.manifest is served
        assert (response.content, response.headers["etag"]) == (
            served.body,
            served.etag,
        )
        assert logger.warning.call_count >= 2
        assert sentinel not in repr(logger.warning.call_args_list)

        # No further change arrives: the pending retry alone drops the listing.
        recovered.set()
        assert PUBLISHED not in _settled(app)


def test_a_burst_of_changes_costs_bounded_rebuilds_and_requests_see_whole_builds(
    tmp_path, monkeypatch
):
    debounce = 0.2
    app = _app(
        tmp_path,
        monkeypatch,
        nodes=[_skill_node("Published skill", discoverable=True)],
        debounce=debounce,
    )
    storage, cache = app.state.graph_storage, app.state.discovery_manifest
    builds = []
    build = cache._build
    cache._build = lambda **rebuild: builds.append(rebuild) or build(**rebuild)

    began = time.monotonic()
    for index in range(50):
        storage.update_node(
            SKILL_ID, {"metadata": {"when_to_use": f"Use {index}"}}, metadata_merge=True
        )
    elapsed = time.monotonic() - began
    assert _settled(app)[PUBLISHED]["description"] == "Use 49"
    assert 1 <= len(builds) <= elapsed / debounce + 2

    # Each read of ``manifest`` returns the other build, as a swap between two
    # reads in one request would; every response must still be one build.
    body = b'{"entries":[]}'
    other = DiscoveryManifest(
        body=body,
        etag=f'"{hashlib.sha256(body).hexdigest()}"',
        last_modified="Thu, 01 Jan 2026 00:00:00 GMT",
        max_age=1,
    )

    class Swapping:
        def __init__(self, *manifests):
            self.builds = itertools.cycle(manifests)

        @property
        def manifest(self):
            return next(self.builds)

    served = FastAPI()
    discovery_routes.register_discovery_routes(served, Swapping(cache.manifest, other))
    client = TestClient(served)
    for _ in range(4):
        response = client.get(ARD_MANIFEST_PATH, headers={"If-None-Match": other.etag})
        build = other if response.status_code == 304 else cache.manifest
        assert response.headers["etag"] == build.etag
        assert response.headers["last-modified"] == build.last_modified
        assert response.content in (b"", build.body)
