# covers: backend/core/session_store.py, backend/core/session_manager.py, backend/core/session_routing.py
"""Ownership epoch fencing: every session write and side effect carries the
epoch bound for its session, and a superseded epoch is rejected with the
session evicted and nothing partial left behind."""

import asyncio
import copy
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from backend.core import GraphStorage, Node
from backend.core.session_manager import SessionManager
from backend.core.session_routing import fencing_epoch
from backend.core.session_store import (
    InMemorySessionPersistenceBackend,
    SessionEpochRejected,
    SessionStore,
)
from backend.core.storage_backends import FileGraphPersistenceBackend
from backend.core.write_modes import WriteModes
from backend.runtime.session_context import bind_session
from backend.service import GraphService, templates

NEW_ID = "1234-5678-1234-5678"


class FencedBackend(InMemorySessionPersistenceBackend):
    """Keeps the highest epoch that has written each session, as a fencing
    store does, and records every check. ``rival`` - (session id, epoch,
    probe) - is a newer owner raising the fence as soon as no transaction
    holds it after a check; ``rival_saw`` is what ``probe()`` saw then."""

    def __init__(self):
        super().__init__()
        self.fence = {}
        self.checked = []
        self.depth = 0
        self.rival = None
        self.rival_saw = None

    @contextmanager
    def transaction(self):
        with super().transaction():
            self.depth += 1
            try:
                yield
            finally:
                self.depth -= 1
        if not self.depth and self.checked and self.rival is not None:
            sid, epoch, probe = self.rival
            self.rival = None
            self.fence[sid] = epoch
            self.rival_saw = probe()

    def check_epoch(self, session_id, epoch):
        self.checked.append((session_id, epoch))
        if epoch < self.fence.get(session_id, epoch):
            raise SessionEpochRejected(session_id, epoch)
        self.fence[session_id] = epoch


@pytest.fixture
def world(tmp_path):
    graph = FileGraphPersistenceBackend(tmp_path / "graph.json", staged_sessions=True)
    storage = GraphStorage(str(tmp_path / "graph.json"), persistence_backend=graph)
    storage.add_nodes([Node(id="a", type="Actor", name="Alpha")], [])
    modes = WriteModes(storage.layer_store)
    backend = FencedBackend()
    manager = SessionManager(
        SessionStore(backend, staged_status=modes.staged_status), write_modes=modes
    )
    service = GraphService(storage)
    service.attach_sessions(manager)
    yield SimpleNamespace(
        storage=storage, backend=backend, manager=manager, service=service
    )
    storage.shutdown_events()


def _staged(world, sid):
    world.manager.set_write_mode_sync(sid, "staged", "setup")
    with bind_session(sid):
        assert world.service.update_node("a", {"description": "staged"})["staged"]


def _template_insert(world, sid):
    source = world.manager.create_session("source")
    world.manager.add_node_refs(source.id, "setup", ["a"])
    saved = templates.save_template(
        world.service, world.manager, source.id, "T", source.seq
    )["template"]
    return lambda: templates.insert_template(
        world.service, world.manager, sid, saved["template_id"], mode="reference"
    )


def _graph_write(world, sid):
    def write():
        with bind_session(sid):
            return world.service.update_node("a", {"description": "fenced"})

    return write


def _copy_cleanup(world, sid):
    world.manager.set_write_mode_sync(sid, "staged", "setup")
    return lambda: world.manager.discard_copy(sid, True)


def _copy(world, sid):
    _staged(world, sid)
    world.manager.store._new_id = lambda: NEW_ID
    return lambda: world.manager.copy_session(sid)


def _erase_actor(world, sid):
    world.manager.add_node_refs(sid, "member-1", ["a"])
    return lambda: world.manager.store.erase_actor("member-1", "erased")


# Each case prepares unfenced and returns the write to run under the epoch.
CASES = {
    "materialise": lambda w, sid: lambda: w.manager.get_or_create(NEW_ID),
    "apply_ops": lambda w, sid: (
        lambda: asyncio.run(
            w.manager.apply_ops(
                sid, "c1", None, [{"op": "nodes_added", "node_ids": ["a"]}]
            )
        )
    ),
    "sync op": lambda w, sid: lambda: w.manager.add_node_refs(sid, "c1", ["a"]),
    "rename": lambda w, sid: lambda: w.manager.rename_session_sync(sid, "x"),
    "write mode": lambda w, sid: lambda: w.manager.set_write_mode_sync(sid, "staged"),
    "delete": lambda w, sid: lambda: w.manager.delete_session_sync(sid),
    "direct graph write": _graph_write,
    "staged graph write": lambda w, sid: _staged(w, sid) or _graph_write(w, sid),
    "discard": lambda w, sid: (
        _staged(w, sid) or (lambda: w.service.discard_staged_changes(sid))
    ),
    "template insert": _template_insert,
    "copy cleanup": _copy_cleanup,
    "create": lambda w, sid: (
        setattr(w.manager.store, "_new_id", lambda: NEW_ID)
        or (lambda: w.manager.create_session("new", "staged"))
    ),
    "copy": _copy,
    "merge": lambda w, sid: (
        _staged(w, sid) or (lambda: w.service.merge_staged_changes(sid, "m1"))
    ),
    "erase actor": _erase_actor,
    "announce": lambda w, sid: (
        _staged(w, sid)
        or (
            lambda: w.manager.announce_layer_change(
                sid, {"op": "graph_changes_discarded", "removals": []}
            )
        )
    ),
}


@pytest.mark.parametrize("case", CASES)
def test_every_session_write_and_side_effect_carries_the_bound_epoch(world, case):
    sid = world.manager.create_session("s").id
    write = CASES[case](world, sid)
    assert world.backend.checked == []
    target = NEW_ID if case in ("materialise", "create", "copy") else sid
    # A creation without an id carries the epoch bound for the session it creates.
    with fencing_epoch(None if case in ("create", "copy") else target, 7):
        write()
    assert world.backend.checked
    assert set(world.backend.checked) == {(target, 7)}


def test_without_a_bound_epoch_or_a_checking_backend_nothing_is_fenced(world):
    sid = world.manager.create_session("s").id
    world.backend.fence[sid] = 9
    world.manager.add_node_refs(sid, "c1", ["a"])
    assert world.backend.checked == []
    plain = SessionManager(SessionStore(InMemorySessionPersistenceBackend()))
    other = plain.create_session("s").id
    with fencing_epoch(other, 1):
        plain.add_node_refs(other, "c1", ["a"])
    assert plain.get_session(other).seq == 1


@pytest.mark.parametrize(
    "case", ["apply_ops", "sync op", "staged graph write", "announce", "erase actor"]
)
def test_a_superseded_epoch_is_rejected_and_the_session_resyncs_from_storage(
    world, case
):
    manager = world.manager
    sid = manager.create_session("s").id
    write = CASES[case](world, sid)
    cached = manager.get_session(sid)
    persisted = copy.deepcopy(world.backend.load(sid))
    layer = world.storage.layer_store.load_layer(sid)
    subscription = manager.bus.subscribe(sid)
    manager.join_presence(sid, "c1", "One")
    manager.claims.claim(sid, "c1", ["a"])
    manager.leases.acquire(sid, "c1", ["n1"])
    while not subscription.queue.empty():
        subscription.queue.get_nowait()
    world.backend.fence[sid] = 2

    with fencing_epoch(sid, 1), pytest.raises(SessionEpochRejected):
        write()

    assert world.backend.load(sid) == persisted
    assert world.storage.layer_store.load_layer(sid) == layer
    events = []
    while not subscription.queue.empty():
        events.append(subscription.queue.get_nowait()["type"])
    assert events == ["resync"]
    assert manager.presence.roster(sid) == []
    assert manager.claims.snapshot(sid) == {} and manager.leases.snapshot(sid) == {}
    reloaded = manager.get_session(sid)
    assert reloaded is not cached and reloaded.to_dict() == persisted


@pytest.mark.parametrize(
    "case",
    ["write mode", "delete", "direct graph write", "discard", "copy cleanup"],
)
def test_a_side_effect_holds_the_fence_until_it_is_done(world, case):
    sid = world.manager.create_session("s").id
    write = CASES[case](world, sid)

    def probe():
        return (
            world.manager.write_modes.staged_status(sid),
            world.backend.load(sid),
            world.storage.get_node("a").description,
            world.storage.layer_store.load_layer(sid),
        )

    world.backend.rival = (sid, 8, probe)
    with fencing_epoch(sid, 7):
        write()

    assert world.backend.fence[sid] == 8
    assert world.backend.rival_saw == probe()


@pytest.mark.parametrize("case", ["merge", "copy"])
def test_a_merge_or_creation_refused_inside_its_unit_writes_nothing(world, case):
    sid = world.manager.create_session("s").id
    write = CASES[case](world, sid)
    cached = world.manager.get_session(sid)
    node = world.storage.get_node("a").to_dict()
    layer = world.storage.layer_store.load_layer(sid)
    if case == "merge":
        # A newer owner raises the fence after the pre-check, before the merge.
        world.backend.rival = (sid, 8, lambda: None)
    else:
        world.backend.fence[NEW_ID] = 8

    with fencing_epoch(sid if case == "merge" else None, 7):
        with pytest.raises(SessionEpochRejected):
            write()

    assert world.backend.checked == (
        [(sid, 7), (sid, 7)] if case == "merge" else [(NEW_ID, 7)]
    )
    assert world.storage.get_node("a").to_dict() == node
    assert world.storage.layer_store.load_layer(sid) == layer
    assert world.backend.load(NEW_ID) is None
    assert world.manager.write_modes.staged_status(NEW_ID) == "none"
    assert (world.manager.get_session(sid) is not cached) == (case == "merge")
