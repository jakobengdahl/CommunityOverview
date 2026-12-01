# covers: backend/api_host/discovery_provider.py
"""The DiscoveryProvider seam: core validation of its output, listed skips it."""

import copy
import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from backend.api_host.discovery_provider import (
    MAX_ENTRIES,
    MAX_MANIFEST_BYTES,
    DiscoveryContext,
    apply_discovery_provider,
    checked_core_entries,
)
from backend.api_host.discovery_routes import (
    ARD_MANIFEST_PATH,
    build_discovery_manifest,
    build_server_entry,
)
from backend.api_host.server import create_app
from backend.api_host.tests.test_auth_middleware import _make_config
from backend.api_host.tests.test_discovery_routes import DISCOVERY, _profile
from backend.config.discovery_config import (
    MCP_SERVER_CARD_MEDIA_TYPE,
    SERVER_CARD_SCHEMA_URI,
    parse_discovery_config,
)
from backend.runtime.extensions import RuntimeExtensions

PUBLIC = {**DISCOVERY, "mode": "public", "mcp_front": "direct"}
SETTINGS = parse_discovery_config({"discovery": PUBLIC})
CORE = [build_server_entry(SETTINGS, datetime(2026, 11, 28, 9, tzinfo=timezone.utc))]
SERVER_ID = CORE[0]["identifier"]
OWN = "urn:air:graph.example.org:research-graph"
FOREIGN = "urn:air:other.example:research-graph:mcp"
EXTRA = {
    "identifier": f"{OWN}:extra",
    "displayName": "Extra",
    "type": "application/agent-skills+md",
    "url": "https://graph.example.org/extra",
    "description": "Served next to URN:AIR:GRAPH.EXAMPLE.ORG:research-graph:mcp",
    "metadata": {"mcpServer": SERVER_ID},
    "updatedAt": "2026-11-29T10:00:00Z",
}


NON_OWN_URIS = [
    "javascript:alert(document.cookie)",
    "data:text/html,<script>alert(1)</script>",
    "data:image/svg+xml,<svg onload=alert(1)>",
    "mailto:x@evil.example",
    "https://evil.example/home",
]


def _card(**fields):
    data = {**CORE[0]["data"], **fields}
    return {**CORE[0], "identifier": f"{OWN}:card", "data": data}


class _LyingStr(str):
    """Hides its content from the checks while json.dumps writes it."""

    def split(self, *args, **kwargs):
        return []

    def __contains__(self, item):
        return False


class _RaisingMapping(dict):
    def items(self):
        raise RuntimeError("provider bug")

    def get(self, *args):
        raise RuntimeError("provider bug")


class _RaisingStr(str):
    def __getitem__(self, index):
        raise RuntimeError("provider bug")

    def __repr__(self):
        raise RuntimeError("provider bug")


class _RaisingList(list):
    def __iter__(self):
        raise RuntimeError("provider bug")


class _Provider:
    def __init__(self, entries):
        self.calls = []
        self._entries = entries

    def entries(self, core_entries, context):
        self.calls.append((core_entries, context))
        if isinstance(self._entries, Exception):
            raise self._entries
        return self._entries(core_entries) if callable(self._entries) else self._entries


def _with(*path_value, drop=()):
    entry = copy.deepcopy(EXTRA)
    for key in drop:
        del entry[key]
    for path, value in path_value:
        target = entry
        for key in path[:-1]:
            target = target.setdefault(key, {})
        target[path[-1]] = value
    return entry


FOREIGN_URLS = [
    "https://evil.example/x",
    "wss://graph.example.org/mcp",
    "mcp+https://graph.example.org/mcp",
    "//graph.example.org/x",
    "https:\\\\evil.example",
    "https:/\\evil.example",
    "https:/evil.example",
    "https:evil.example",
    "\\\\evil.example",
    "https://graph.example.org@evil.example/",
    "https://graph.example.org.evil.example/",
]


@pytest.mark.parametrize(
    "entry",
    [
        _with((("identifier",), FOREIGN)),
        _with((("metadata", "mcpServer"), FOREIGN)),
        _with((("metadata", "mcpServer"), "URN:AIR:other.example:research-graph:mcp")),
        _with((("metadata", "mcpServer"), f"{OWN}:other")),
        *[_with((("url",), url)) for url in FOREIGN_URLS],
        *[
            _with(
                (("data",), {"remotes": [{"type": "streamable-http", "url": url}]}),
                drop=("url",),
            )
            for url in FOREIGN_URLS
        ],
        _with((("metadata", "home"), "see https://evil.example/x")),
        _with((("description",), "Mirror at https://evil.example/x today")),
        _with((("metadata", "trust"), {"identity": "https://evil.example"})),
        _with((("websiteUrl",), "https://graph.example.org\t@evil.example/")),
        _with((("websiteUrl",), "https://graph.example.org @evil.example/")),
        _with((("metadata", "trust"), {"identity": "https://graph.example.org\n@e/"})),
        *[
            _with(((key,), {"identity": "graph.example.org"}))
            for key in ("trustManifest", "TrustManifest", "TRUSTMANIFEST")
        ],
        _with((("icons",), [{"src": " https://graph.example.org\r@evil.example/"}])),
        _with((("websiteUrl",), "\u00a0https://graph.example.org\u00a0@evil.example/")),
        _with((("websiteUrl",), "\ufeffhttps://graph.example.org\t@evil.example/")),
        _with((("websiteUrl",), "https\t:/\t/evil.example/")),
        _with((("websiteUrl",), " ht\ntps\r:/\t/evil.example/")),
        _with((("@id",), "did:web:evil.example")),
        _with((("@id",), f"{OWN}:other")),
        *[_with((("@context",), {"ex": uri})) for uri in NON_OWN_URIS],
        _with((("@context",), [{"ex": {"@id": "javascript:alert(1)"}}])),
        _with((("description",), "Also Urn:Air:graph.example.org:other-slug:mcp")),
        _with((("description",), "Also URN:AIR:other.example:research-graph:mcp")),
        _with((("description",), "Also urn:air:graph.example.org:Research-Graph:mcp")),
        _with((("metadata", "https://evil.example/x"), "v")),
        _with((("metadata", FOREIGN), "v")),
        _with((("metadata", "identifier"), "https://evil.example/x")),
        _with((("data", "type"), "https://evil.example/x"), drop=("url",)),
        _with((("url",), "skill://not-built/SKILL.md")),
        _with((("url",), "/relative")),
        _with((("url",), "https://graph.example.org/urn:air:other.example:s:mcp")),
        _with((("description",), _LyingStr("Mirror at https://evil.example/x"))),
        _with((("metadata", "n"), 10**5000)),
        _with((("url",), ["https://graph.example.org/x"])),
        _with((("type",), "text/html")),
        _with((("updatedAt",), "2026-11-29 10:00:00")),
        _with((("data",), {})),
        _with(drop=("displayName",)),
        _RaisingMapping(EXTRA),
        _with((("identifier",), _RaisingStr("not-an-urn"))),
        _with((("metadata", "tags"), _RaisingList(["a"]))),
        "not a mapping",
        *[_card(websiteUrl=uri) for uri in NON_OWN_URIS],
        *[_card(icons=[{"src": uri}]) for uri in NON_OWN_URIS],
        _with((("metadata", "$schema"), SERVER_CARD_SCHEMA_URI)),
        _with((("data", "$schema"), SERVER_CARD_SCHEMA_URI), drop=("url",)),
        _card(_meta={"$schema": SERVER_CARD_SCHEMA_URI}),
        _card(**{"$schema": "https://graph.example.org/card.schema.json"}),
    ],
)
def test_public_drops_each_invalid_provider_entry_and_keeps_the_core_entries(entry):
    provider = _Provider(lambda core: [*core, entry])

    assert apply_discovery_provider(provider, CORE, SETTINGS) == CORE
    assert len(provider.calls) == 1


def test_public_keeps_core_and_valid_provider_entries_and_restores_the_server():
    default = apply_discovery_provider(None, CORE, SETTINGS)
    kept = apply_discovery_provider(
        _Provider(lambda core: [*core, EXTRA]), CORE, SETTINGS
    )
    replaced = apply_discovery_provider(_Provider([EXTRA]), CORE, SETTINGS)
    raised = apply_discovery_provider(_Provider(RuntimeError()), CORE, SETTINGS)
    returned_mapping = apply_discovery_provider(_Provider(CORE[0]), CORE, SETTINGS)
    flood = [{**EXTRA, "identifier": f"{OWN}:e{i}"} for i in range(MAX_ENTRIES + 5)]
    limited = apply_discovery_provider(_Provider(flood), CORE, SETTINGS)
    huge_server = {**CORE[0], "metadata": {"note": "x" * MAX_MANIFEST_BYTES}}
    oversized = apply_discovery_provider(
        _Provider([huge_server, EXTRA]), CORE, SETTINGS
    )
    skill_as_server = apply_discovery_provider(
        _Provider([{**EXTRA, "identifier": SERVER_ID}]), CORE, SETTINGS
    )
    own_links = _card(
        websiteUrl="https://graph.example.org/",
        icons=[{"src": "https://graph.example.org/icon.svg"}],
    )
    linked = apply_discovery_provider(
        _Provider(lambda core: [*core, own_links]), CORE, SETTINGS
    )
    url_led_text = {
        **EXTRA,
        "@id": EXTRA["identifier"],
        "description": "https://graph.example.org/docs has details",
    }
    text_kept = apply_discovery_provider(_Provider([url_led_text]), CORE, SETTINGS)
    trusted_server = {**CORE[0], "trustManifest": {"identity": "graph.example.org"}}
    untrusted = apply_discovery_provider(
        _Provider([trusted_server, EXTRA]), CORE, SETTINGS
    )
    card_by_url = {
        **EXTRA,
        "identifier": f"{OWN}:card",
        "type": MCP_SERVER_CARD_MEDIA_TYPE,
    }
    built = build_discovery_manifest(
        SETTINGS,
        datetime(2026, 11, 28, 9, tzinfo=timezone.utc),
        _Provider(lambda core: [*core, card_by_url]),
    )

    assert default == CORE
    assert kept == [*CORE, EXTRA]
    assert replaced == [*CORE, EXTRA]
    assert raised == returned_mapping == CORE
    assert len(limited) == MAX_ENTRIES
    assert limited[0] == CORE[0]
    assert oversized == [*CORE, EXTRA]
    assert untrusted == [*CORE, EXTRA]
    assert skill_as_server == CORE
    assert linked == [*CORE, own_links]
    assert text_kept == [*CORE, url_led_text]
    assert json.loads(built.body)["entries"] == [*CORE, card_by_url]


def _skill(name, **fields):
    return {
        **EXTRA,
        "identifier": f"{OWN}:skill.{name}",
        "url": f"skill://{name}/SKILL.md",
        "description": f"Skill {name}",
        **fields,
    }


@pytest.mark.parametrize(
    "dropped",
    [
        _skill("b", description="Mirror at https://evil.example/x"),
        _skill(
            "b", metadata={"mcpServer": SERVER_ID, "note": "x" * MAX_MANIFEST_BYTES}
        ),
    ],
)
def test_core_skill_entry_naming_a_dropped_skill_is_dropped_too(dropped):
    referrer = _skill("a", description="Pairs with skill://b/SKILL.md")
    chained = _skill("c", description="After skill://a/SKILL.md")
    plain = _skill("d")

    kept = checked_core_entries(CORE[0], [plain, chained, referrer, dropped], SETTINGS)

    assert kept == [*CORE, plain]


def test_provider_sees_a_frozen_context_and_cannot_change_core_inputs():
    def mutate(core):
        core[0]["displayName"] = "changed"
        return core

    provider = _Provider(mutate)
    settings = copy.deepcopy(SETTINGS)
    apply_discovery_provider(provider, CORE, settings)
    _, context = provider.calls[0]

    assert isinstance(context, DiscoveryContext)
    assert (context.mode, context.schema_revision) == ("public", 0)
    assert context.settings == settings and context.settings is not settings
    with pytest.raises(AttributeError):
        context.mode = "listed"
    assert CORE[0]["displayName"] == DISCOVERY["entry"]["display_name"]


@pytest.mark.parametrize(
    "mode, front, guarded",
    [("listed", "oauth_gateway", True), ("public", "direct", False)],
)
def test_registered_provider_runs_in_public_only(
    tmp_path, monkeypatch, mode, front, guarded
):
    _profile(tmp_path, monkeypatch, {**DISCOVERY, "mode": mode, "mcp_front": front})
    auth = {"auth_enabled": True, "auth_bearer_token": "t"} if guarded else {}

    def manifest(provider):
        config, _ = _make_config(**auth)
        app = create_app(
            config, runtime_extensions=RuntimeExtensions(discovery_provider=provider)
        )
        return TestClient(app).get(ARD_MANIFEST_PATH)

    def widen(core):
        server = {
            **core[0],
            "displayName": "Rewritten",
            "tags": ["rewritten"],
        }
        return [server, EXTRA]

    provider = _Provider(widen)
    baseline = manifest(None)
    response = manifest(provider)

    if mode == "listed":
        assert provider.calls == []
        assert response.content == baseline.content
        assert response.headers["etag"] == baseline.headers["etag"]
    else:
        entries = response.json()["entries"]
        assert [e["identifier"] for e in entries] == [SERVER_ID, EXTRA["identifier"]]
        assert entries[0]["displayName"] == "Rewritten"
        assert response.headers["last-modified"] == "Sun, 29 Nov 2026 10:00:00 GMT"
