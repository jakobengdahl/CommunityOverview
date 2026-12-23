# covers: backend/ui/content_fixes.py, backend/ui/chat_service.py
"""A turn asking for fixes to content warnings writes only what gets reviewed."""

import pytest

from backend.core import Edge, GraphStorage, Node
from backend.core.session_manager import SessionManager
from backend.core.session_store import InMemorySessionPersistenceBackend, SessionStore
from backend.core.storage_backends import FileGraphPersistenceBackend
from backend.core.write_modes import WriteModes
from backend.runtime.session_context import bind_session
from backend.service import GraphService
from backend.ui import content_fixes

ASK = [{"role": "user", "content": "Suggest fixes"}]
WRITES = [
    {"name": "update_node", "input": {"node_id": "a", "updates": {"summary": "new"}}},
    {"name": "delete_nodes", "input": {"node_ids": ["b"], "confirmed": True}},
    {"name": "delete_edges", "input": {"edge_ids": ["ab"], "confirmed": True}},
]


@pytest.fixture
def graph_service(tmp_path):
    """A graph that can stage; ``chat_service`` runs over it."""
    path = tmp_path / "graph.json"
    storage = GraphStorage(
        str(path),
        persistence_backend=FileGraphPersistenceBackend(path, staged_sessions=True),
    )
    storage.add_nodes(
        [Node(id=i, type="Actor", name=i) for i in "ab"],
        [Edge(id="ab", source="a", target="b", type="RELATES_TO")],
    )
    modes = WriteModes(storage.layer_store)
    store = SessionStore(
        InMemorySessionPersistenceBackend(), staged_status=modes.staged_status
    )
    service = GraphService(storage)
    service.attach_sessions(SessionManager(store, write_modes=modes))
    return service


@pytest.mark.parametrize("mode", ["direct", "staged", None])
def test_only_a_staged_session_is_written_and_no_node_is_deleted(
    chat_service, graph_service, mode
):
    """The graph itself never changes; a staged layer gets all but the delete."""
    service, llm = chat_service
    manager = graph_service.session_gate.session_manager
    session_id = manager.create_session("s", mode).id if mode else None
    llm.mock_tool_calls = WRITES

    with bind_session(session_id):
        service.process_message(ASK, suggest_fixes=True)

    storage = graph_service._storage
    assert set(storage.nodes) == {"a", "b"} and set(storage.edges) == {"ab"}
    assert storage.nodes["a"].summary != "new"
    offered = {tool["name"] for tool in llm.received_tools[0]}
    staged = mode == "staged"
    assert offered == set(content_fixes.fix_tools(staged))
    assert content_fixes.fix_guidance(staged) in llm.received_system_prompts[0]
    layer = storage.layer_store.load_layer(session_id) if staged else []
    assert {(e["entity_id"], e["action"]) for e in layer} == (
        {("a", "update"), ("ab", "delete")} if staged else set()
    )


def test_the_turn_after_the_users_answer_is_an_ordinary_one(
    chat_service, graph_service
):
    service, llm = chat_service
    llm.mock_tool_calls = WRITES[:1]
    service.process_message(ASK)
    assert graph_service._storage.nodes["a"].summary == "new"


def test_a_collections_allowlist_still_narrows_the_turn(chat_service, monkeypatch):
    """Even to nothing: an empty allowlist would offer every tool."""
    service, llm = chat_service
    monkeypatch.setattr(
        service, "_resolve_collection", lambda name, fresh: ("prefix", {}, False)
    )
    service._collection_nodes["c"] = {"id": "c", "tool_allowlist": ["add_nodes"]}
    service.process_message(ASK, suggest_fixes=True, collection_short_name="c")
    assert llm.received_tools[0] == []
