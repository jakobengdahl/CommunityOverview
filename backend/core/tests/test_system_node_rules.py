# covers: backend/core/system_node_rules.py
"""Generic node writes hold system nodes to the dedicated tools' rules."""

import pytest

from backend.core import GraphStorage, Node
from backend.core.session_manager import SessionManager
from backend.core.session_store import InMemorySessionPersistenceBackend, SessionStore
from backend.core.storage_backends import FileGraphPersistenceBackend
from backend.core.system_node_rules import (
    SystemNodeInvalid,
    check_write,
    metadata_error,
)
from backend.core.write_modes import WriteModes
from backend.runtime.session_context import bind_session
from backend.service import GraphService

PUBLIC_HOOK = "https://93.184.216.34/hook"
INTERNAL_HOOKS = [
    "http://169.254.169.254/latest/meta-data/",
    "http://127.0.0.1:8000/export_graph",
    "https://user:pw@93.184.216.34/hook",
    "file:///etc/passwd",
]


def _subscription(url, node_id="sub"):
    return {
        "id": node_id,
        "type": "EventSubscription",
        "name": "Hook",
        "metadata": {"filters": {}, "delivery": {"webhook_url": url}},
    }


@pytest.fixture
def world(tmp_path):
    backend = FileGraphPersistenceBackend(tmp_path / "graph.json", staged_sessions=True)
    storage = GraphStorage(str(tmp_path / "graph.json"), persistence_backend=backend)
    write_modes = WriteModes(storage.layer_store, max_entries=1000)
    manager = SessionManager(
        SessionStore(
            InMemorySessionPersistenceBackend(),
            staged_status=write_modes.staged_status,
        ),
        write_modes=write_modes,
    )
    service = GraphService(storage)
    service.attach_sessions(manager)
    service.manager = manager
    yield service
    storage.shutdown_events()


@pytest.mark.parametrize("url", INTERNAL_HOOKS)
def test_generic_create_refuses_a_webhook_the_create_tool_would_refuse(world, url):
    result = world.add_nodes([_subscription(url)], [])
    assert result["success"] is False
    assert "sub" not in world._storage.nodes


@pytest.mark.parametrize("url", [PUBLIC_HOOK, "internal://agent/agent-1"])
def test_generic_create_keeps_public_and_agent_delivery(world, url):
    assert world.add_nodes([_subscription(url)], [])["success"]


@pytest.mark.parametrize("path", ["direct", "batch", "staged"])
def test_every_update_path_refuses_pointing_a_webhook_inward(world, path):
    assert world.add_nodes([_subscription(PUBLIC_HOOK)], [])["success"]
    updates = {"metadata": {"delivery": {"webhook_url": INTERNAL_HOOKS[1]}}}
    if path == "direct":
        result = world.update_node("sub", updates, metadata_merge=True)
    elif path == "batch":
        (entry,) = world.batch_update_nodes([{"node_id": "sub", "updates": updates}])[
            "results"
        ]
        result = {"success": entry["status"] == "ok"}
    else:
        sid = world.manager.create_session("s", "staged").id
        with bind_session(sid):
            result = world.update_node("sub", updates, metadata_merge=True)
    assert result["success"] is False
    stored = world._storage.nodes["sub"].metadata["delivery"]["webhook_url"]
    assert stored == PUBLIC_HOOK


@pytest.mark.parametrize(
    "node_type,metadata",
    [
        ("Agent", {"enabled": "yes"}),
        ("Agent", {"tool_allowlist": "delete_nodes"}),
        ("Agent", {"autonomy_level": "autonomous"}),
        ("Agent", {"mcp_integration_ids": "GRAPH"}),
        ("Skill", {"allowed_tools": "delete_nodes"}),
        ("Skill", {"content": ["not", "text"]}),
        ("ActiveKnowledgeCollection", {"short_name": "Not A Slug"}),
        (
            "ActiveKnowledgeCollection",
            {"short_name": "k", "node_type_permissions": {"Actor": {"x": True}}},
        ),
    ],
)
def test_generic_create_refuses_metadata_the_runtime_would_misread(
    world, node_type, metadata
):
    node = {"id": "n", "type": node_type, "name": "n", "metadata": metadata}
    assert world.add_nodes([node], [])["success"] is False
    assert metadata_error(node_type, metadata) is not None


def test_only_changed_keys_are_judged_so_an_older_node_stays_editable():
    before = Node(type="Agent", name="a", metadata={"enabled": "yes", "x": 1})
    after = Node(type="Agent", name="a", metadata={"enabled": "yes", "x": 2})
    check_write(before.to_dict(), after.to_dict())
    after.metadata["tool_allowlist"] = "all"
    with pytest.raises(SystemNodeInvalid):
        check_write(before.to_dict(), after.to_dict())
