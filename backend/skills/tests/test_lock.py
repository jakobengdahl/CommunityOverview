# covers: backend/skills/lock.py, backend/service/mutations.py, backend/service/staging.py, backend/service/attachments.py, backend/service/import_service.py
"""Agents may not change a human-locked Skill node or set or clear its lock."""

import asyncio
import threading
from contextlib import contextmanager

import pytest

from backend.agents.execution import InMemoryExecutionStore
from backend.core import GraphStorage, Node
from backend.core.attachment_store import FileAttachmentStore
from backend.core.events.causation import agent_mutation_context
from backend.core.storage_backends import FileGraphPersistenceBackend
from backend.runtime.authorization import (
    GraphAccessNarrowing,
    GraphAuthorizationDecision,
    use_request_authorization,
)
from backend.runtime.session_context import bind_session
from backend.service import GraphService, attachments
from backend.service.attachment_tools import tool_caller
from backend.service.mcp_tools import _mcp_message_request
from backend.service.tests.test_staged_writes import World
from backend.skills.lock import SKILL_LOCKED, is_locked
from backend.ui.chat_service import ChatService


@contextmanager
def mcp_message():
    token = _mcp_message_request.set(None)
    try:
        yield
    finally:
        _mcp_message_request.reset(token)


SIGNALS = {
    "agent_run": lambda: tool_caller("agent", "a1"),
    "agent_event": lambda: agent_mutation_context("a1", {"event_id": "e1"}),
    "mcp_client": mcp_message,
    "agent_actor_type": lambda: use_request_authorization(actor_type="agent"),
}
AGENT = SIGNALS["agent_run"]


class LocalOnly:
    """Shows local nodes only, so a node from another graph is hidden."""

    def evaluate(self, context):
        return GraphAuthorizationDecision(
            allowed=True,
            graph_access=GraphAccessNarrowing(
                enabled=True, allow_local_graph=True, include_graph_ids=()
            ),
        )


def skill(node_id, locked=False, **meta):
    if locked:
        meta["locked"] = True
    return Node(
        id=node_id, type="Skill", name=node_id, metadata={"content": "Do", **meta}
    )


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setattr(attachments, "type_allows_attachments", lambda node: True)
    storage = GraphStorage(json_path=str(tmp_path / "graph.json"))
    storage.add_nodes(
        [
            skill("s", locked=True),
            skill("u"),
            skill("hidden", locked=True, origin_graph_id="other"),
        ],
        [],
    )
    store = FileAttachmentStore(tmp_path / "attachments")
    service = GraphService(
        storage, attachment_settings=attachments.AttachmentSettings(store, "n")
    )
    service.attachment_id = _attach(service, "a.txt")["attachment"]["id"]
    return service


def _attach(service, filename, node_id="s"):
    return asyncio.run(
        service.add_node_attachment(
            node_id, filename=filename, declared_content_type=None, content=b"x"
        )
    )


def _state(service, node_id="s"):
    settings = service.attachment_settings
    node = service._storage.get_node(node_id)
    return node.to_dict(), [r.id for r in settings.store.list("n", node_id)]


def _code(result):
    result = (result.get("results") or [result])[0]
    return result.get("error_code") or result.get("error")


WRITES = {
    "update": lambda svc: svc.update_node("s", {"description": "x"}),
    "batch": lambda svc: svc.batch_update_nodes(
        [{"node_id": "s", "updates": {"description": "x"}}]
    ),
    "archive": lambda svc: svc.archive_nodes(["s"]),
    "add_attachment": lambda svc: _attach(svc, "b.txt"),
    "delete_attachment": lambda svc: svc.delete_node_attachment("s", svc.attachment_id),
    "delete": lambda svc: svc.delete_nodes(["s"], confirmed=True),
}


@pytest.mark.parametrize("write", WRITES)
def test_agent_writes_to_a_locked_skill_node_are_refused_and_a_persons_are_not(
    service, write
):
    before = _state(service)
    with AGENT():
        assert _code(WRITES[write](service)) == SKILL_LOCKED
    assert _state(service) == before
    result = WRITES[write](service)
    assert result["success"] and _code(result) in (None, "ok")


@pytest.mark.parametrize(
    "node_id, updates, merge",
    [
        ("u", {"metadata": {"locked": True}}, True),
        ("s", {"metadata": {"locked": False}}, True),
        ("s", {"metadata": {"locked": None}}, True),
        ("s", {"metadata": {"content": "Do"}}, False),
    ],
    ids=["set", "clear", "null", "drop_by_replace"],
)
def test_only_a_person_sets_or_clears_the_lock(service, node_id, updates, merge):
    before = _state(service, node_id)
    with AGENT():
        refused = service.update_node(node_id, updates, metadata_merge=merge)
        assert _code(refused) == SKILL_LOCKED
        created = service.add_nodes(
            [{"id": "new", "type": "Skill", "name": "s", "locked": True}], []
        )
        assert _code(created) == SKILL_LOCKED
    assert _state(service, node_id) == before
    assert service._storage.get_node("new") is None
    assert service.update_node(node_id, updates, metadata_merge=merge)["success"]
    assert is_locked(service._storage.get_node(node_id)) == (node_id == "u")


@pytest.mark.parametrize("signal", [*SIGNALS, "chat_assistant"])
def test_every_agent_signal_counts_as_an_agent(service, signal, monkeypatch):
    if signal == "chat_assistant":
        # The signed-in person's in-app assistant runs its tools in this call.
        chat = ChatService(service)
        monkeypatch.setattr(
            chat._processor,
            "process_message",
            lambda **_: service.update_node("s", {"description": "x"}),
        )
        result = chat.process_message(messages=[{"role": "user", "content": "x"}])
        assert _code(result) == SKILL_LOCKED
        return
    with SIGNALS[signal]():
        assert _code(service.update_node("s", {"description": "x"})) == SKILL_LOCKED


@pytest.mark.parametrize("write", ["delete_attachment", "import"])
def test_the_lock_check_and_the_write_hold_the_graph_write_lock(
    service, write, monkeypatch
):
    """A person's lock write waits from the agent's lock check to its write."""
    from backend.service import import_service

    storage = service._storage
    for node_id in ("s", "hidden"):
        storage.update_node(node_id, {"metadata": {"locked": False}})
    store = service.attachment_settings.store
    target, name = {
        "delete_attachment": (store, "delete"),
        "import": (import_service, "_write_backup"),
    }[write]
    inner, free = getattr(target, name), []

    def try_lock():
        free.append(storage.write_lock.acquire(blocking=False))
        if free[-1]:
            storage.write_lock.release()

    def write_step(*args):
        probe = threading.Thread(target=try_lock)
        probe.start()
        probe.join()
        return inner(*args)

    monkeypatch.setattr(target, name, write_step)
    with AGENT():
        result = (
            service.delete_node_attachment("s", service.attachment_id)
            if write == "delete_attachment"
            else service.import_graph(
                {"nodes": [{"id": "x", "type": "Actor", "name": "X"}], "edges": []},
                InMemoryExecutionStore(),
            )
        )
    assert result["success"] and free == [False]


def test_a_hidden_locked_node_answers_as_a_missing_one(service):
    service._authorization_hook = LocalOnly()
    writes = (
        lambda: service.update_node("hidden", {"description": "x"}),
        lambda: service.archive_nodes(["hidden"]),
        lambda: service.delete_nodes(["hidden"], confirmed=True),
        lambda: service.delete_node_attachment("hidden", service.attachment_id),
    )
    with AGENT():
        hidden = [write() for write in writes]
    assert service._storage.get_node("hidden") is not None
    service._storage.delete_nodes(["hidden"], confirmed=True)
    with AGENT():
        assert hidden == [write() for write in writes]


def test_staged_writes_and_merges_by_an_agent_keep_the_lock(tmp_path):
    path = tmp_path / "graph.json"
    storage = GraphStorage(
        str(path),
        persistence_backend=FileGraphPersistenceBackend(path, staged_sessions=True),
    )
    storage.add_nodes([skill("s", locked=True), skill("u")], [])
    world = World(storage)
    service, sid = world.service, world.staged_session()
    with bind_session(sid):
        with AGENT():
            for result in (
                service.update_node("s", {"description": "x"}),
                service.archive_nodes(["s"]),
                service.delete_nodes(["s"], confirmed=True),
            ):
                assert _code(result) == SKILL_LOCKED
        assert world.layer(sid) == {}
        lock = {"metadata": {"locked": True}}
        assert service.update_node("u", lock, metadata_merge=True)["staged"]
    with AGENT():
        assert _code(service.merge_staged_changes(sid, "m1")) == SKILL_LOCKED
    assert not is_locked(storage.get_node("u"))
    assert service.merge_staged_changes(sid, "m2")["success"]
    assert is_locked(storage.get_node("u"))
    storage.shutdown_events()


def test_imports_by_an_agent_leave_a_locked_skill_node_alone(service):
    jobs = InMemoryExecutionStore()
    replace = {"nodes": [{"id": "x", "type": "Actor", "name": "X"}], "edges": []}
    merge = {
        "document": {
            "nodes": [{"id": "s", "type": "Skill", "name": "s", "metadata": {}}],
            "edges": [],
        },
        "policy": {"default": "overwrite"},
        "include_system_types": True,
    }
    before = _state(service)
    with AGENT():
        assert _code(service.import_graph(replace, jobs)) == SKILL_LOCKED
        digest = service.preview_merge_import(merge)["plan_digest"]
        result = service.commit_merge_import({**merge, "plan_digest": digest}, jobs)
        assert _code(result) == SKILL_LOCKED
    assert _state(service) == before
