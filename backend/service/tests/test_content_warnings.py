"""Content warnings: what each check lists, and for whom."""

from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import FastAPI

from backend.config import config_loader
from backend.config.config_loader import CONTENT_CHECKS
from backend.core import Edge, Node
from backend.runtime.authorization import (
    GraphAccessNarrowing,
    GraphAuthorizationDecision,
)
from backend.service import GraphService, create_rest_router, register_mcp_tools
from backend.service.content_warnings import MAX_GROUP_NODES

REMOTE = {"origin_graph_id": "graph-hidden", "is_federated_reference": True}


class Hook:
    allowed = True
    narrow = False

    def evaluate(self, context):
        return GraphAuthorizationDecision(
            allowed=self.allowed,
            graph_access=GraphAccessNarrowing(
                enabled=self.narrow, allow_local_graph=True
            ),
        )


@pytest.fixture
def hook():
    return Hook()


@pytest.fixture
def service(empty_storage, hook):
    """One deviation per check among otherwise clean content."""

    def node(node_id, type="Actor", description="d", **fields):
        return Node(
            id=node_id,
            type=type,
            description=description,
            **{"name": node_id, **fields},
        )

    empty_storage.add_nodes(
        [
            node("hub"),
            node("law", "Legislation"),
            node("twin", name="Statistics  Sweden", aliases=["SCB"]),
            node("alias", name="scb", aliases=["statistics sweden"]),
            node("law-scb", "Legislation", name="SCB"),
            node("bare", description=" "),
            node("alone"),
            node("odd"),
            node("remote", metadata=dict(REMOTE), description=""),
            node("remote-only"),
            node("old", description="", archived=True),
            node("agent", "Agent", description=""),
        ],
        [
            Edge(id=f"hub-{other}", source="hub", target=other, type="RELATES_TO")
            for other in ("law", "twin", "alias", "law-scb", "bare", "odd", "agent")
        ]
        + [
            Edge(id="misfit", source="hub", target="law", type="IMPLEMENTS"),
            Edge(id="made-up", source="hub", target="law", type="MADE_UP"),
            Edge(id="system", source="agent", target="hub", type="MADE_UP"),
            Edge(id="far", source="remote", target="remote-only", type="IMPLEMENTS"),
            Edge(id="dangling", source="hub", target="odd", type="RELATES_TO"),
        ],
    )
    empty_storage.nodes["odd"].type = "Gadget"
    empty_storage.edges["dangling"].target = "gone"
    return GraphService(empty_storage, authorization_hook=hook)


def _found(result):
    """Check code -> the edge id, or the node ids, of each listed item."""
    return {
        check["code"]: [
            item.get("edge_id") or [n["id"] for n in item["nodes"]]
            for item in check["items"]
        ]
        for check in result["checks"]
    }


def test_each_check_lists_exactly_what_deviates(service):
    """Archived content, system nodes and other types' names are not judged."""
    result = service.list_content_warnings()
    assert _found(result) == {
        "relationship_rule": ["misfit", "far"],
        "missing_node": ["dangling"],
        "unknown_node_type": [["odd"]],
        "unknown_relationship_type": ["made-up"],
        "duplicate_name": [["twin", "alias"]],
        "missing_description": [["bare"], ["remote"]],
        "no_connections": [["alone"]],
    }
    assert {c["code"]: c["level"] for c in result["checks"]} == CONTENT_CHECKS
    assert result["warning_count"] == 9


def test_a_narrowed_caller_learns_nothing_about_hidden_content(service, hook):
    """No hidden node or edge is listed, nor that an endpoint is out of sight."""
    hook.narrow = True
    found = _found(service.list_content_warnings())
    assert found["relationship_rule"] == ["misfit"]
    assert found["missing_node"] == []
    assert found["missing_description"] == [["bare"]]
    assert found["no_connections"] == [["alone"], ["remote-only"]]

    hook.allowed = False
    assert service.list_content_warnings()["error_code"] == "access_denied"


def test_a_check_switched_off_in_the_profile_is_left_out(service, monkeypatch):
    monkeypatch.setattr(
        config_loader._get_loader().config.schema_,
        "content_checks",
        {"no_connections": False, "duplicate_name": True},
    )
    codes = [c["code"] for c in service.list_content_warnings()["checks"]]
    assert codes == [c for c in CONTENT_CHECKS if c != "no_connections"]


def test_long_lists_are_capped_and_counts_are_not(empty_service):
    total = MAX_GROUP_NODES + 1
    empty_service.add_nodes(
        nodes=[{"id": f"n{i}", "type": "Actor", "name": "Same"} for i in range(total)],
        edges=[],
    )
    checks = {
        c["code"]: c for c in empty_service.list_content_warnings(limit=3)["checks"]
    }
    assert checks["no_connections"]["count"] == total
    assert len(checks["no_connections"]["items"]) == 3
    (group,) = checks["duplicate_name"]["items"]
    assert (len(group["nodes"]), group["node_count"]) == (MAX_GROUP_NODES, total)


@pytest.mark.asyncio
async def test_rest_and_mcp_answer_as_the_service(service):
    tools = register_mcp_tools(MagicMock(), service)
    app = FastAPI()
    app.include_router(create_rest_router(service), prefix="/api")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        rest = await client.get("/api/meta/content-warnings", params={"limit": 1})
        refused = await client.get("/api/meta/content-warnings", params={"limit": 0})
    expected = service.list_content_warnings(1)
    assert rest.json() == expected
    assert tools["list_content_warnings"](limit=1) == expected
    assert refused.status_code == 422
