# covers: backend/ui/content_fixes.py, backend/ui/chat_service.py
"""A turn asking for fixes to content warnings writes only what gets reviewed."""

import copy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import Edge, GraphStorage, Node
from backend.core.session_manager import SessionManager
from backend.core.session_store import InMemorySessionPersistenceBackend, SessionStore
from backend.core.storage_backends import FileGraphPersistenceBackend
from backend.core.write_modes import WriteModes
from backend.runtime.authorization import use_request_authorization
from backend.runtime.session_context import bind_session
from backend.service import GraphService
from backend.ui import DocumentService, content_fixes, create_ui_router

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


def test_a_session_whose_mode_cannot_be_read_is_not_written(
    chat_service, graph_service, monkeypatch
):
    service, llm = chat_service
    manager = graph_service.session_gate.session_manager
    session_id = manager.create_session("s", "staged").id

    def unreadable(_):
        raise RuntimeError

    monkeypatch.setattr(manager.write_modes, "mode_of", unreadable)
    with bind_session(session_id):
        service.process_message(ASK, suggest_fixes=True)
    offered = {tool["name"] for tool in llm.received_tools[0]}
    assert offered == set(content_fixes.READ_TOOLS)


@pytest.mark.parametrize("suggest_fixes", [True, False])
def test_the_chat_route_passes_the_restriction_on(chat_service, suggest_fixes):
    service, llm = chat_service
    app = FastAPI()
    app.include_router(create_ui_router(service, DocumentService()), prefix="/ui")
    TestClient(app).post(
        "/ui/chat", json={"messages": ASK, "suggest_fixes": suggest_fixes}
    )
    offered = {tool["name"] for tool in llm.received_tools[0]}
    assert ("update_node" in offered) is not suggest_fixes


def test_confirming_outside_the_staged_session_writes_nothing(
    chat_service, graph_service
):
    """A tainted turn's write is judged again by the request that confirms it."""
    service, llm = chat_service
    manager = graph_service.session_gate.session_manager
    session_id = manager.create_session("s", "staged").id
    service._processor.tools_map["get_schema"] = lambda: {"untrusted_content": True}
    llm.mock_tool_call_sequence = [
        [{"name": "get_schema"}],
        [WRITES[0], copy.deepcopy(WRITES[0])],
    ]
    with use_request_authorization(
        actor_id="owner", authenticated_principal={"kind": "user", "id": "owner"}
    ):
        with bind_session(session_id):
            turn = service.process_message(
                ASK, suggest_fixes=True, visualization_session_id=session_id
            )
        cards = [
            (card["token"], card["conversation_id"]) for card in turn["pending_actions"]
        ]
        unbound = service.confirm_action(*cards[0])
        with bind_session(session_id):
            bound = service.confirm_action(*cards[1])

    storage = graph_service._storage
    assert (unbound["outcome"], bound["outcome"]) == ("failed", "ok")
    assert storage.nodes["a"].summary != "new"
    assert len(storage.layer_store.load_layer(session_id)) == 1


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
