# covers: backend/core/system_node_rules.py
"""Generic node writes hold system nodes to the dedicated tools' rules."""

import threading

import pytest

from backend.core import GraphStorage, Node
from backend.core.session_manager import SessionManager
from backend.core.session_store import InMemorySessionPersistenceBackend, SessionStore
from backend.core.storage_backends import FileGraphPersistenceBackend
from backend.core.system_node_rules import (
    SystemNodeInvalid,
    check_write,
    metadata_error,
    server_written,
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
    # Only the internal:// scheme names in-core agent delivery.
    "http://agent/agent-1",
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


def _collection(node_id, short_name):
    return {
        "id": node_id,
        "type": "ActiveKnowledgeCollection",
        "name": node_id,
        "metadata": {"short_name": short_name},
    }


@pytest.mark.parametrize("path", ["create", "rename", "staged"])
def test_no_generic_write_lets_a_collection_take_a_short_name_in_use(world, path):
    assert world.add_nodes([_collection("live", "kiosk")], [])["success"]
    if path == "create":
        result = world.add_nodes([_collection("copy", "kiosk")], [])
    else:
        assert world.add_nodes([_collection("copy", "other")], [])["success"]
        updates = {"metadata": {"short_name": "kiosk"}}
        if path == "rename":
            result = world.update_node("copy", updates, metadata_merge=True)
        else:
            with bind_session(world.manager.create_session("s", "staged").id):
                result = world.update_node("copy", updates, metadata_merge=True)
    assert result["success"] is False
    copy = world._storage.nodes.get("copy")
    assert copy is None or copy.metadata["short_name"] == "other"


def test_staged_creates_and_their_merge_keep_short_names_unique(world):
    sid = world.manager.create_session("s", "staged").id
    with bind_session(sid):
        assert world.add_nodes([_collection("a", "kiosk")], [])["success"]
        assert world.add_nodes([_collection("b", "kiosk")], [])["success"] is False
    # Main takes the short_name after the stage; the merge must not repeat it.
    assert world.add_nodes([_collection("live", "kiosk")], [])["success"]
    assert world.merge_staged_changes(sid, "m1")["success"] is False
    assert "a" not in world._storage.nodes


def test_a_create_checks_and_writes_its_short_name_in_one_hold(world, monkeypatch):
    storage = world._storage
    assert world.add_nodes([_collection("b", "other")], [])["success"]
    original = storage.add_nodes
    rename = {}

    def add_nodes(*args, **kwargs):
        # A rename runs while the create sits between its check and write.
        rename["thread"] = threading.Thread(
            target=lambda: rename.update(
                result=world.update_node(
                    "b", {"metadata": {"short_name": "kiosk"}}, metadata_merge=True
                )
            )
        )
        rename["thread"].start()
        rename["thread"].join(timeout=0.5)
        return original(*args, **kwargs)

    monkeypatch.setattr(storage, "add_nodes", add_nodes)
    created = world.add_nodes([_collection("a", "kiosk")], [])
    rename["thread"].join()
    assert [created["success"], rename["result"]["success"]].count(True) == 1
    names = [n.metadata["short_name"] for n in storage.nodes.values()]
    assert sorted(names) == sorted(set(names))


def test_only_the_server_writes_a_collection_response(world):
    metadata = {
        "collection_short_name": "kiosk",
        "submitted_at": "2026-01-01T00:00:00Z",
        "answers": [{"field_id": "a", "value": 1}],
    }
    response = {"id": "r", "type": "CollectionResponse", "name": "r"}
    assert world.add_nodes([{**response, "metadata": metadata}], [])["success"] is False
    with server_written():
        assert world.add_nodes([{**response, "metadata": metadata}], [])["success"]
    forged = {"metadata": {"submitted_at": "2020-01-01T00:00:00Z"}}
    assert world.update_node("r", forged, metadata_merge=True)["success"] is False
    assert world._storage.nodes["r"].metadata == metadata


@pytest.mark.parametrize(
    "node_type,metadata",
    [
        ("Agent", {"enabled": "yes"}),
        ("Agent", {"tool_allowlist": "delete_nodes"}),
        ("Agent", {"autonomy_level": "autonomous"}),
        ("Agent", {"stringency": "Strict"}),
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


def _conflicting_manual_merge(world, node_id, staged, theirs, manual):
    """Merge a manual resolution of a field the session and main both changed."""
    sid = world.manager.create_session("s", "staged").id
    with bind_session(sid), server_written():
        assert world.update_node(node_id, staged, metadata_merge=True)["success"]
    with server_written():
        assert world.update_node(node_id, theirs, metadata_merge=True)["success"]
    resolution = {"kind": "node", "entity_id": node_id, "choice": "manual"}
    return world.merge_staged_changes(sid, "m1", resolutions=[{**resolution, **manual}])


def test_a_manual_merge_value_cannot_point_a_webhook_inward(world):
    assert world.add_nodes([_subscription(PUBLIC_HOOK)], [])["success"]
    theirs = {"metadata": {"delivery": {"webhook_url": "https://93.184.216.35/h"}}}
    result = _conflicting_manual_merge(
        world,
        "sub",
        {"metadata": {"delivery": {"webhook_url": "https://93.184.216.36/h"}}},
        theirs,
        {"values": {"metadata.delivery": {"webhook_url": INTERNAL_HOOKS[0]}}},
    )
    assert result["success"] is False
    assert (
        world._storage.nodes["sub"].metadata["delivery"]
        == theirs["metadata"]["delivery"]
    )


def test_a_manual_merge_value_cannot_rewrite_a_collection_response(world):
    metadata = {
        "collection_short_name": "kiosk",
        "submitted_at": "2026-01-01T00:00:00Z",
        "answers": [{"field_id": "a", "value": 1}],
    }
    with server_written():
        response = {"id": "r", "type": "CollectionResponse", "name": "r"}
        assert world.add_nodes([{**response, "metadata": metadata}], [])["success"]
    theirs = {"metadata": {"answers": [{"field_id": "a", "value": 3}]}}
    result = _conflicting_manual_merge(
        world,
        "r",
        {"metadata": {"answers": [{"field_id": "a", "value": 2}]}},
        theirs,
        {"values": {"metadata.answers": [{"field_id": "a", "value": "forged"}]}},
    )
    assert result["success"] is False
    assert (
        world._storage.nodes["r"].metadata["answers"] == theirs["metadata"]["answers"]
    )


@pytest.mark.parametrize("path", ["staged_create", "direct", "staged", "merge"])
def test_a_webhook_is_resolved_before_the_graph_write_lock(world, path, monkeypatch):
    from backend.core import system_node_rules

    lock = world._storage.write_lock
    held = []
    resolve = system_node_rules.is_safe_url
    monkeypatch.setattr(
        system_node_rules,
        "is_safe_url",
        lambda url: held.append(lock.held_by_me()) or resolve(url),
    )
    moved = {"metadata": {"delivery": {"webhook_url": "https://93.184.216.35/h"}}}
    sid = world.manager.create_session("s", "staged").id
    if path == "staged_create":
        with bind_session(sid):
            assert world.add_nodes([_subscription(PUBLIC_HOOK)], [])["success"]
    else:
        assert world.add_nodes([_subscription(PUBLIC_HOOK)], [])["success"]
        held.clear()
    if path == "direct":
        assert world.update_node("sub", moved, metadata_merge=True)["success"]
    elif path in ("staged", "merge"):
        with bind_session(sid):
            assert world.update_node("sub", moved, metadata_merge=True)["success"]
        if path == "merge":
            held.clear()
            assert world.merge_staged_changes(sid, "m1")["success"]
    assert held and not any(held)


@pytest.mark.parametrize(
    "url,stored", [(PUBLIC_HOOK, True), (INTERNAL_HOOKS[1], False)]
)
@pytest.mark.parametrize("path", ["replace", "merge"])
def test_an_import_resolves_its_webhooks_before_the_graph_write_lock(
    world, path, url, stored, monkeypatch
):
    from backend.agents.execution import InMemoryExecutionStore
    from backend.core import system_node_rules

    lock = world._storage.write_lock
    held = []
    resolve = system_node_rules.is_safe_url
    monkeypatch.setattr(
        system_node_rules,
        "is_safe_url",
        lambda url: held.append(lock.held_by_me()) or resolve(url),
    )
    jobs = InMemoryExecutionStore()
    document = {"nodes": [_subscription(url)], "edges": []}
    if path == "replace":
        result = world.import_graph(document, jobs)
    else:
        merge = {"document": document, "include_system_types": True}
        digest = world.preview_merge_import(merge)["plan_digest"]
        held.clear()
        result = world.commit_merge_import({**merge, "plan_digest": digest}, jobs)
    assert result["success"] is stored
    assert ("sub" in world._storage.nodes) is stored
    assert held and not any(held)
