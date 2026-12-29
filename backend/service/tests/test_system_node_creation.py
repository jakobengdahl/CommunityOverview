# covers: backend/service/system_nodes.py, backend/service/mcp_tools.py, backend/ui/chat_service.py
"""System objects created over either assistant transport must work immediately."""

import threading
from unittest.mock import Mock, patch

import pytest
from mcp.server.mcpserver import MCPServer

from backend.agents.config import AgentConfig
from backend.config import agent_modes
from backend.runtime import session_context
from backend.core import GraphStorage, Node
from backend.core.events import EventDispatcher
from backend.core.session_manager import SessionManager
from backend.core.session_store import InMemorySessionPersistenceBackend, SessionStore
from backend.core.storage_backends import FileGraphPersistenceBackend
from backend.core.write_modes import WriteModes
from backend.runtime.authorization import (
    GRAPH_ACTION_MUTATE,
    GraphAccessNarrowing,
    GraphAuthorizationDecision,
)
from backend.service import GraphService, register_mcp_tools, system_nodes, templates
from backend.service.system_nodes import SYSTEM_CREATE_MODELS
from backend.ui import ChatService


@pytest.fixture(params=["mcp", "assistant"])
def client(request, tmp_path):
    backend = FileGraphPersistenceBackend(tmp_path / "graph.json", staged_sessions=True)
    storage = GraphStorage(str(tmp_path / "graph.json"), persistence_backend=backend)
    service = GraphService(storage)
    if request.param == "mcp":
        mcp = Mock()
        mcp.tool.return_value = lambda tool: tool
        tools = register_mcp_tools(mcp, service)
        chat = None
    else:
        with patch("backend.ui.chat_logic.create_provider"):
            chat = ChatService(service)
        tools = chat._tools_map
    yield tools, service, storage, chat
    storage.shutdown_events()


def test_agent_is_enabled_and_subscription_routes_to_its_exact_id(client):
    tools, _, storage, _ = client
    result = tools["create_agent"](
        config={
            "name": "Triage",
            "task_prompt": "Review new initiatives",
            "filters": {"target": {"node_types": ["Initiative"]}},
        }
    )
    assert result["success"], result
    agent = storage.get_node(result["created_node_id"])
    config = AgentConfig.from_node(agent)
    assert config.enabled is True
    assert config.prompts.task_prompt == "Review new initiatives"
    assert config.mcp_integration_ids == ["GRAPH"]
    assert config.stringency == "follow_conventions"
    subscription = storage.get_node(config.subscription_id)
    delivery = subscription.metadata["delivery"]
    assert delivery["webhook_url"] == f"internal://agent/{agent.id}"
    assert delivery["ignore_origins"] == [f"agent:{agent.id}"]
    loaded = EventDispatcher(storage)._load_subscriptions()
    assert loaded[0]["id"] == subscription.id
    assert loaded[0]["filters"].target.node_types == ["Initiative"]
    assert any(
        e.source == agent.id and e.target == subscription.id
        for e in storage.edges.values()
    )


def test_agent_can_be_created_disabled(client):
    tools, _, storage, _ = client
    result = tools["create_agent"](
        config={"name": "Off", "task_prompt": "Review", "enabled": False}
    )
    assert result["success"]
    assert storage.get_node(result["created_node_id"]).metadata["enabled"] is False


@pytest.mark.parametrize("kind", ["node", "schema"])
def test_event_subscription_has_loadable_filters_and_delivery(client, kind):
    tools, _, storage, _ = client
    result = tools["create_event_subscription"](
        config={
            "name": "Webhook",
            "webhook_url": "https://8.8.8.8/events",
            "filters": {
                "target": {"entity_kind": kind},
                "operations": ["update"],
                "keywords": {"any": ["review"]},
            },
            "ignore_origins": ["integration"],
        }
    )
    assert result["success"], result
    subscription = EventDispatcher(storage)._load_subscriptions()[0]
    assert subscription["filters"].target.entity_kind == kind
    assert subscription["filters"].operations == ["update"]
    assert subscription["filters"].keywords.any == ["review"]
    assert subscription["delivery"].ignore_origins == ["integration"]


def test_skill_persists_runtime_fields(client):
    tools, _, storage, _ = client
    result = tools["create_skill"](
        config={
            "name": "Review",
            "content": "# Review\nCheck consistency.",
            "when_to_use": "When reviewing",
            "allowed_tools": ["search_graph"],
            "version": "1",
        }
    )
    assert result["success"], result
    node = storage.get_node(result["created_node_id"])
    assert node.type_str == "Skill"
    assert node.metadata["content"] == "# Review\nCheck consistency."
    assert node.metadata["when_to_use"] == "When reviewing"
    assert node.metadata["allowed_tools"] == ["search_graph"]
    assert node.metadata["discoverable"] is False
    flagged = tools["create_skill"](
        config={
            "name": "Listed",
            "content": "x",
            "when_to_use": "y",
            "discoverable": True,
        }
    )
    assert storage.get_node(flagged["created_node_id"]).metadata["discoverable"] is True


def test_collection_resolves_and_response_is_linked_by_id(client):
    tools, _, storage, _ = client
    created = tools["create_active_knowledge_collection"](
        config={
            "name": "Ideas",
            "short_name": "ideas",
            "prompt": "Collect ideas",
            "node_type_permissions": {"Initiative": {"create": True}},
            "tool_allowlist": ["add_nodes", "save_collection_response"],
        }
    )
    assert created["success"], created
    collection_id = created["created_node_id"]
    with patch("backend.ui.chat_logic.create_provider"):
        chat = ChatService(GraphService(storage))
    prefix, perms, collect = chat._resolve_collection("ideas")
    assert "Collect ideas" in prefix
    assert perms["Initiative"]["create"]
    assert collect
    result = tools["create_collection_response"](
        config={
            "collection_id": collection_id,
            "answers": [{"field_id": "idea", "value": "Make reviews easier"}],
        }
    )
    assert result["success"], result
    response = storage.get_node(result["created_node_id"])
    assert response.metadata["collection_id"] == collection_id
    assert response.metadata["collection_short_name"] == "ideas"
    assert response.metadata["submitted_at"].endswith("Z")
    assert response.metadata["answers"][0]["value"] == "Make reviews easier"
    assert any(
        e.source == response.id and e.target == collection_id
        for e in storage.edges.values()
    )


def test_saved_view_loads_positions_without_frontend(client):
    tools, _, storage, _ = client
    assert "create_saved_view" not in tools
    assert not storage.nodes


@pytest.mark.parametrize(
    "name,config",
    [
        ("create_agent", {"name": "Bad", "task_prompt": " "}),
        ("create_agent", {"name": "Bad", "task_prompt": "Review", "enabled": "true"}),
        (
            "create_agent",
            {"name": "Bad", "task_prompt": "Review", "filters": {"operations": []}},
        ),
        (
            "create_agent",
            {
                "name": "Bad",
                "task_prompt": "Review",
                "filters": {"operations": ["typo"]},
            },
        ),
        (
            "create_event_subscription",
            {"name": "Bad", "webhook_url": "http://127.0.0.1/events"},
        ),
        (
            "create_event_subscription",
            {"name": "Bad", "webhook_url": "internal://agent/missing"},
        ),
        (
            "create_event_subscription",
            {"name": "Bad", "webhook_url": "https://8.8.8.8:99999/events"},
        ),
        (
            "create_event_subscription",
            {"name": "Bad", "webhook_url": "https://user:pass@8.8.8.8/events"},
        ),
        ("create_skill", {"name": "Bad", "content": "", "when_to_use": "Review"}),
        (
            "create_skill",
            {
                "name": "Bad",
                "content": "Review",
                "when_to_use": "Review",
                "contnet": "typo",
            },
        ),
        (
            "create_active_knowledge_collection",
            {"name": "Bad", "short_name": "Has spaces"},
        ),
        ("create_saved_view", {"name": "Bad", "node_ids": []}),
        ("create_saved_view", {"name": "Bad", "node_ids": ["missing"]}),
        (
            "create_collection_response",
            {"collection_id": "missing", "answers": [{"field_id": "a", "value": 1}]},
        ),
        ("create_collection_response", {"collection_id": "missing", "answers": []}),
        (
            "create_collection_response",
            {"collection_id": "missing", "answers": [{"field_id": "a"}]},
        ),
    ],
)
def test_invalid_creation_writes_nothing(client, name, config):
    tools, _, storage, _ = client
    if name == "create_saved_view":
        assert name not in tools
        return
    result = tools[name](config=config)
    assert result["success"] is False, result
    assert result["error"] == "validation_error"
    assert not storage.nodes
    assert not storage.edges


def test_duplicate_collection_short_name_is_refused_including_legacy_ids(client):
    tools, _, storage, _ = client
    storage.add_nodes(
        [
            Node(
                id="legacy",
                name="Legacy",
                type="ActiveKnowledgeCollection",
                metadata={"short_name": "ideas"},
            )
        ],
        [],
    )
    result = tools["create_active_knowledge_collection"](
        config={"name": "New", "short_name": "ideas"}
    )
    assert result["success"] is False
    assert set(storage.nodes) == {"legacy"}


def test_saved_view_rejects_invalid_geometry_and_unsafe_annotations(client):
    tools, _, storage, _ = client
    assert "create_saved_view" not in tools
    assert not storage.nodes


def test_all_tools_use_ui_create_authorization_before_validation(client):
    tools, service, storage, _ = client
    contexts = []

    class DenyCreate:
        def evaluate(self, context):
            contexts.append(context)
            return GraphAuthorizationDecision(
                allowed=context.action != GRAPH_ACTION_MUTATE
            )

    service._authorization_hook = DenyCreate()
    for name in SYSTEM_CREATE_MODELS:
        result = tools[name](config={})
        assert result["error_code"] == "access_denied", result
    assert len(contexts) == len(SYSTEM_CREATE_MODELS)
    assert all(
        c.action == GRAPH_ACTION_MUTATE and c.target == "add_nodes" for c in contexts
    )
    assert not storage.nodes


def test_references_outside_mutate_scope_are_refused(client):
    tools, service, storage, _ = client
    storage.add_nodes(
        [
            Node(
                id="hidden",
                name="Hidden",
                type="ActiveKnowledgeCollection",
                metadata={"short_name": "hidden"},
            )
        ],
        [],
    )

    class NarrowMutate:
        def evaluate(self, context):
            return GraphAuthorizationDecision(
                allowed=True,
                graph_access=GraphAccessNarrowing(
                    enabled=context.action == GRAPH_ACTION_MUTATE,
                    allow_local_graph=False,
                    include_graph_ids=("allowed",),
                ),
            )

    service._authorization_hook = NarrowMutate()
    for name, config in [
        ("create_saved_view", {"name": "View", "node_ids": ["hidden"]}),
        (
            "create_collection_response",
            {"collection_id": "hidden", "answers": [{"field_id": "a", "value": True}]},
        ),
    ]:
        if name == "create_saved_view":
            assert name not in tools
            continue
        result = tools[name](config=config)
        assert not result["success"]
    assert set(storage.nodes) == {"hidden"}


def test_dedicated_tools_obey_staging_and_can_reference_staged_nodes(client):
    tools, service, storage, _ = client
    modes = WriteModes(storage.layer_store)
    manager = SessionManager(
        SessionStore(
            InMemorySessionPersistenceBackend(), staged_status=modes.staged_status
        ),
        write_modes=modes,
    )
    service.attach_sessions(manager)
    session_id = manager.create_session("Draft", "staged").id
    result = tools["create_active_knowledge_collection"](
        config={"name": "Ideas", "short_name": "ideas"},
        visualization_session_id=session_id,
    )
    assert result["success"] and result["staged"], result
    response = tools["create_collection_response"](
        config={
            "collection_id": result["created_node_id"],
            "answers": [{"field_id": "a", "value": 1}],
        },
        visualization_session_id=session_id,
    )
    assert response["success"] and response["staged"], response
    duplicate = tools["create_active_knowledge_collection"](
        config={"name": "Duplicate", "short_name": "ideas"},
        visualization_session_id=session_id,
    )
    assert not duplicate["success"]
    assert not storage.nodes
    assert len(storage.layer_store.load_layer(session_id)) == 3


def test_direct_creation_alongside_copy_insertion_does_not_deadlock(client):
    """Direct creation never waits on the session store while holding the graph
    locks copy insertion takes after it."""
    tools, service, storage, _ = client
    modes = WriteModes(storage.layer_store)
    manager = SessionManager(
        SessionStore(
            InMemorySessionPersistenceBackend(), staged_status=modes.staged_status
        ),
        write_modes=modes,
    )
    service.attach_sessions(manager)
    assert service.add_nodes([{"id": "a", "type": "Actor", "name": "A"}], [])["success"]
    source = manager.create_session("source")
    source.state["node_refs"] = ["a"]
    doc = templates.save_template(service, manager, source.id, "T", source.seq)
    target = manager.create_session("target")
    assembling, copying, created = (threading.Event() for _ in range(3))
    real_assemble = system_nodes._assemble
    real_transaction = manager.store._backend.transaction

    def assemble(*args):
        assembling.set()
        copying.wait(5)
        return real_assemble(*args)

    def transaction():
        # Copy insertion holds SessionStore._lock here. Giving up after a bound
        # turns a lock inversion into a failure instead of a hung run.
        copying.set()
        if not created.wait(5):
            raise TimeoutError("creation waited on the session store")
        return real_transaction()

    results = {}

    def create_skill():
        results["skill"] = tools["create_skill"](
            config={"name": "S", "content": "x", "when_to_use": "y"},
            visualization_session_id=target.id,
        )
        created.set()

    create = threading.Thread(target=create_skill, daemon=True)
    insert = threading.Thread(
        target=lambda: results.update(
            copy=templates.insert_template(
                service, manager, target.id, doc["template"]["template_id"]
            )
        ),
        daemon=True,
    )
    with (
        patch.object(system_nodes, "_assemble", assemble),
        patch.object(manager.store._backend, "transaction", transaction),
    ):
        create.start()
        assert assembling.wait(5)
        insert.start()
        create.join(10)
        insert.join(10)
    assert not create.is_alive() and not insert.is_alive()
    assert results["skill"]["success"], results["skill"]
    assert results.get("copy", {}).get("success"), results
    assert storage.get_node(results["skill"]["created_node_id"]).type_str == "Skill"


class _Recorded:
    """A reentrant lock that records, per thread, which named locks a first
    acquisition of it happened under."""

    def __init__(self, name, inner, held, nested):
        self._name, self._inner, self._held, self._nested = name, inner, held, nested

    def acquire(self, *args, **kwargs):
        got = self._inner.acquire(*args, **kwargs)
        if got:
            stack = self._held.__dict__.setdefault("stack", [])
            if self._name not in stack:
                self._nested.append((self._name, tuple(stack)))
            stack.append(self._name)
        return got

    def release(self):
        self._held.stack.remove(self._name)
        self._inner.release()

    __enter__ = acquire

    def __exit__(self, *exc):
        self.release()


@pytest.mark.parametrize("in_session", [False, True])
def test_direct_creation_takes_session_locks_before_graph_locks(client, in_session):
    """Direct creation first takes the session store's locks (1, 2) before the
    lifecycle or write lock (3), the order the staged path takes them in."""
    tools, service, storage, _ = client
    modes = WriteModes(storage.layer_store)
    manager = SessionManager(
        SessionStore(
            InMemorySessionPersistenceBackend(), staged_status=modes.staged_status
        ),
        write_modes=modes,
    )
    service.attach_sessions(manager)
    session = manager.create_session("s") if in_session else None
    held, nested = threading.local(), []
    store = manager.store
    store._lock = _Recorded("1", store._lock, held, nested)
    store._backend._lock = _Recorded("2", store._backend._lock, held, nested)
    storage._lock = _Recorded("3", storage._lock, held, nested)
    storage.node_lifecycle_lock = _Recorded(
        "3", storage.node_lifecycle_lock, held, nested
    )
    result = tools["create_agent"](
        config={"name": "Triage", "task_prompt": "Review"},
        visualization_session_id=session.id if session else None,
    )
    assert result["success"], result
    assert storage.get_node(result["created_node_id"]) is not None
    late = [name for name, under in nested if name in "12" and "3" in under]
    assert late == []
    assert any(name == "1" for name, _ in nested) == in_session


def test_system_creates_cannot_bypass_collection_mode_permissions(client):
    _, service, storage, _ = client
    with patch("backend.ui.chat_logic.create_provider"):
        chat = ChatService(service)
    overlay = chat._make_enforced_tools({"Initiative": {"create": True}})
    for name in SYSTEM_CREATE_MODELS:
        result = overlay[name](config={})
        assert not result["success"]
        assert "collection mode" in result["error"]
    assert not storage.nodes


def test_real_mcp_and_assistant_advertise_matching_creation_models(empty_service):
    mcp = MCPServer("system-node-tests")
    register_mcp_tools(mcp, empty_service)
    advertised = {tool.name: tool.parameters for tool in mcp._tool_manager.list_tools()}
    with patch("backend.ui.chat_logic.create_provider"):
        chat = ChatService(empty_service)
    assistant = {
        tool["name"]: tool["input_schema"] for tool in chat._processor.tool_definitions
    }
    for name in SYSTEM_CREATE_MODELS:
        assert advertised[name]["required"] == ["config"]
        assert assistant[name]["required"] == ["config"]
        assert advertised[name]["properties"]["config"]["$ref"] in {
            f"#/$defs/{SYSTEM_CREATE_MODELS[name].__name__}"
        }
        model_schema = assistant[name]["properties"]["config"]
        assert _untitled(model_schema["properties"]) == _untitled(
            advertised[name]["$defs"][SYSTEM_CREATE_MODELS[name].__name__]["properties"]
        )


def _untitled(properties):
    # mcp 2.4 leaves out the titles pydantic derives from field names; 2.3 keeps them.
    return {
        key: {field: value for field, value in prop.items() if field != "title"}
        for key, prop in properties.items()
    }


CATALOG = agent_modes.AgentModesConfig(
    built_in=[{"id": "reviewer", "name": "Reviewer", "task_prompt": "Review"}],
    external_connectors=[{"id": "hosted", "name": "Hosted"}],
)
EXTERNAL = {"connector_id": "hosted", "secret_ref": "secret://hosted/agent-token"}


@pytest.mark.parametrize(
    "config, stored",
    [
        ({"task_prompt": "Review"}, {"agent_mode": "manual"}),
        (
            {"agent_mode": "built_in", "built_in_id": "reviewer"},
            {"agent_mode": "built_in", "built_in_id": "reviewer"},
        ),
        (
            {"agent_mode": "external", "external": EXTERNAL},
            {"agent_mode": "external", "external": EXTERNAL},
        ),
    ],
)
def test_create_agent_stores_each_mode_with_its_references(client, config, stored):
    tools, service, storage, _ = client
    with patch.object(agent_modes, "current_config", lambda: CATALOG):
        result = tools["create_agent"](config={"name": "A", **config})
        assert result["success"], result
        metadata = storage.get_node(result["created_node_id"]).metadata
        assert {k: metadata.get(k) for k in stored} == stored
        status = service.get_agent_modes(result["created_node_id"])["agent"]
    assert status["availability"] == "available"


@pytest.mark.parametrize(
    "config, agent_mode_error",
    [
        ({"agent_mode": "built_in"}, None),
        ({"agent_mode": "external", "external": {**EXTERNAL, "token": "x"}}, None),
        ({"agent_mode": "external", "external": {**EXTERNAL, "secret_ref": "x"}}, None),
        ({"agent_mode": "built_in", "built_in_id": "gone"}, "built_in_not_found"),
        (
            {
                "agent_mode": "external",
                "external": {
                    "connector_id": "x",
                    "secret_ref": "secret://x/agent-token",
                },
            },
            "connector_not_found",
        ),
    ],
)
def test_create_agent_refuses_incomplete_or_unknown_mode_references(
    client, config, agent_mode_error
):
    tools, _, storage, _ = client
    with patch.object(agent_modes, "current_config", lambda: CATALOG):
        result = tools["create_agent"](config={"name": "A", **config})
    assert result["success"] is False, result
    assert result.get("agent_mode_error") == agent_mode_error
    assert not storage.nodes


def test_generic_agent_writes_are_validated_direct_and_staged(client):
    _, service, storage, _ = client
    with patch.object(agent_modes, "current_config", lambda: CATALOG):
        added = service.add_nodes(
            nodes=[{"id": "a1", "type": "Agent", "name": "A", "agent_mode": "x"}],
            edges=[],
        )
        assert added["agent_mode_error"] == "invalid_agent_mode"
        plain = service.add_nodes(
            nodes=[{"id": "a0", "type": "Agent", "name": "P"}], edges=[]
        )
        assert plain["success"], plain
        assert storage.get_node("a0").metadata["agent_mode"] == "manual"
        storage.add_nodes(
            [Node(id="a1", type="Agent", name="A", metadata={"agent_mode": "manual"})],
            [],
        )
        leak = {"agent_mode": "external", "external": {**EXTERNAL, "token": "x"}}
        refused = service.update_node("a1", {"metadata": leak}, metadata_merge=True)
        assert refused["agent_mode_error"] == "external_config_invalid"
        assert storage.get_node("a1").metadata == {"agent_mode": "manual"}

        modes = WriteModes(storage.layer_store)
        manager = SessionManager(
            SessionStore(
                InMemorySessionPersistenceBackend(), staged_status=modes.staged_status
            ),
            write_modes=modes,
        )
        service.attach_sessions(manager)
        session_id = manager.create_session("Draft", "staged").id
        session = session_context.reconcile(None, session_id)
        with session_context.bind_session(session):
            staged = service.update_node("a1", {"metadata": leak})
        assert staged["agent_mode_error"] == "external_config_invalid"
        assert not storage.layer_store.load_layer(session_id)


def test_agent_modes_read_lists_choices_and_hides_other_node_types(client):
    tools, service, storage, _ = client
    storage.add_nodes(
        [
            Node(id="actor", type="Actor", name="Org"),
            Node(
                id="a1",
                type="Agent",
                name="A",
                metadata={"agent_mode": "built_in", "built_in_id": "removed"},
            ),
        ],
        [],
    )
    read = tools.get("get_agent_modes", service.get_agent_modes)
    with patch.object(agent_modes, "current_config", lambda: CATALOG):
        listed = read()
        status = read(agent_id="a1")["agent"]
        assert read(agent_id="actor")["success"] is False
    assert [c["id"] for c in listed["built_in"]] == ["reviewer"]
    assert listed["modes"] == list(agent_modes.AGENT_MODES)
    assert status["availability"] == "unavailable"
    assert status["error"]["code"] == "built_in_not_found"
