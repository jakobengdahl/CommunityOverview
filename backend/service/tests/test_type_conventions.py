"""Tests for the per-type conventions digest."""

from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import FastAPI

from backend.core import Edge, Node
from backend.runtime.authorization import (
    GraphAccessNarrowing,
    GraphAuthorizationDecision,
)
from backend.service import (
    GraphService,
    create_rest_router,
    register_mcp_tools,
    type_conventions,
)

HIDDEN = {"origin_graph_id": "graph-hidden", "is_federated_reference": True}


class NarrowingHook:
    """Allows reads; while ``local_only`` the caller sees only the local graph."""

    def __init__(self):
        self.local_only = True

    def evaluate(self, context):
        narrowing = (
            GraphAccessNarrowing(enabled=True, allow_local_graph=True)
            if self.local_only
            else GraphAccessNarrowing()
        )
        return GraphAuthorizationDecision(
            allowed=True, mode="test", source="test", graph_access=narrowing
        )


@pytest.fixture
def hook():
    return NarrowingHook()


@pytest.fixture
def service(empty_storage, hook):
    empty_storage.add_nodes(
        [
            Node(
                id="scb",
                type="Actor",
                name="SCB - Statistics Sweden",
                description="Swedish NSI",
                subtypes=["Agency"],
            ),
            Node(
                id="dst",
                type="Actor",
                name="DST - Statistics Denmark",
                subtypes=["Agency"],
            ),
            Node(
                id="eu",
                type="Actor",
                name="Eurostat",
                subtypes=["International organisation"],
            ),
            Node(
                id="abs",
                type="Actor",
                name="ABS - Australian Bureau of Statistics",
                subtypes=["Agency"],
                metadata=dict(HIDDEN),
            ),
            Node(id="census", type="Initiative", name="Census 2030"),
            Node(id="hub", type="Initiative", name="Data Hub"),
        ],
        [
            Edge(source="scb", target="census", type="BELONGS_TO", label="leads"),
            Edge(source="dst", target="census", type="BELONGS_TO", label="leads"),
            Edge(source="eu", target="hub", type="RELATES_TO"),
            Edge(source="abs", target="hub", type="BELONGS_TO", label="leads"),
        ],
    )
    return GraphService(empty_storage, authorization_hook=hook)


def _actor(result):
    (entry,) = result["node_types"]
    assert entry["node_type"] == "Actor"
    return entry


def test_digest_reports_shares_subtypes_name_patterns_and_completeness(service):
    entry = _actor(service.get_type_conventions("Actor"))
    usage = entry["usage"]

    assert usage["node_count"] == 3
    (pair,) = usage["pairs"]
    assert (pair["source_type"], pair["target_type"], pair["edge_count"]) == (
        "Actor",
        "Initiative",
        3,
    )
    assert [
        (r["relationship_type"], r["count"], r["share"])
        for r in pair["relationship_types"]
    ] == [
        ("BELONGS_TO", 2, 0.667),
        ("RELATES_TO", 1, 0.333),
    ]
    assert [(lab["label"], lab["count"]) for lab in pair["labels"]] == [("leads", 2)]
    assert [(s["subtype"], s["count"]) for s in usage["subtypes"]] == [
        ("Agency", 2),
        ("International organisation", 1),
    ]
    assert usage["subtypes"][0]["name_patterns"][0]["pattern"] == "acronym_dash_name"
    top = usage["name_patterns"][0]
    assert (top["pattern"], top["count"], top["share"]) == (
        "acronym_dash_name",
        2,
        0.667,
    )
    assert usage["field_completeness"]["name"] == 1.0
    assert usage["field_completeness"]["description"] == 0.333
    assert "summary" not in usage["field_completeness"]
    assert usage["relationships"][0] == {
        "direction": "outgoing",
        "relationship_type": "BELONGS_TO",
        "other_type": "Initiative",
        "node_count": 2,
        "node_share": 0.667,
    }
    # Schema: AIMS_FOR allows Actor as source, IMPLEMENTS only Initiative.
    outgoing = {
        r["relationship_type"] for r in entry["schema"]["relationships"]["outgoing"]
    }
    assert "AIMS_FOR" in outgoing and "IMPLEMENTS" not in outgoing
    assert [h["kind"] for h in entry["hints"]] == [
        "relationship",
        "subtypes",
        "name_pattern",
    ]
    assert {h["source"] for h in entry["hints"]} == {"generated"}


def test_name_patterns_classify_common_naming_styles():
    assert (
        type_conventions.name_pattern("SCB - Statistics Sweden") == "acronym_dash_name"
    )
    assert (
        type_conventions.name_pattern("Statistics Sweden (SCB)") == "name_paren_acronym"
    )
    assert type_conventions.name_pattern("OECD") == "acronym_only"
    assert type_conventions.name_pattern("Census - Round 2") == "name_dash_qualifier"
    assert type_conventions.name_pattern("Data Hub") == "plain"


def test_nodes_and_edges_the_caller_cannot_see_are_not_counted(service, hook):
    hidden_view = _actor(service.get_type_conventions("Actor"))["usage"]
    hook.local_only = False
    full_view = _actor(service.get_type_conventions("Actor"))["usage"]

    assert hidden_view["node_count"] == 3
    assert hidden_view["pairs"][0]["edge_count"] == 3
    assert full_view["node_count"] == 4
    assert full_view["pairs"][0]["edge_count"] == 4
    assert full_view["subtypes"][0] == {
        **full_view["subtypes"][0],
        "subtype": "Agency",
        "count": 3,
    }


def test_cache_serves_repeat_reads_and_is_dropped_on_a_write(service, monkeypatch):
    calls = []
    real = type_conventions.snapshot
    monkeypatch.setattr(
        type_conventions, "snapshot", lambda *a: calls.append(1) or real(*a)
    )
    service.get_type_conventions("Actor")
    service.get_type_conventions()
    assert len(calls) == 1

    service._storage.add_nodes([Node(id="nsi", type="Actor", name="NSI")], [])

    assert _actor(service.get_type_conventions("Actor"))["usage"]["node_count"] == 4
    assert len(calls) == 2


def test_cache_expires_after_the_ttl(service):
    now = [0.0]
    cache = type_conventions.TypeConventionsCache(ttl=10, clock=lambda: now[0])
    scope = GraphAccessNarrowing()
    schema = {"node_types": {}}
    first = cache.get(service._storage, schema, scope)
    # A change no local event announces, as another replica's write.
    service._storage.nodes["eu"].type = "Initiative"

    assert cache.get(service._storage, schema, scope) is first
    now[0] = 11
    assert cache.get(service._storage, schema, scope)["Actor"]["node_count"] == 3


def test_mcp_tool_returns_one_entry_per_type_and_refuses_unknown_types(service):
    tools = register_mcp_tools(MagicMock(), service)

    every = tools["get_type_conventions"]()
    one = tools["get_type_conventions"](node_type="Actor")
    unknown = tools["get_type_conventions"](node_type="Nope")

    assert {"Actor", "Initiative", "Risk"} <= {
        e["node_type"] for e in every["node_types"]
    }
    assert set(_actor(one)) == {"node_type", "schema", "usage", "hints"}
    assert set(_actor(one)["schema"]) == {"description", "fields", "relationships"}
    assert unknown["error"] == "unknown_node_type"


@pytest.mark.asyncio
async def test_rest_endpoint_serves_the_digest_and_404s_an_unknown_type(service):
    app = FastAPI()
    app.include_router(create_rest_router(service), prefix="/api")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        ok = await client.get(
            "/api/meta/type-conventions", params={"node_type": "Actor"}
        )
        missing = await client.get(
            "/api/meta/type-conventions", params={"node_type": "Nope"}
        )

    assert ok.status_code == 200
    assert _actor(ok.json())["usage"]["node_count"] == 3
    assert missing.status_code == 404
