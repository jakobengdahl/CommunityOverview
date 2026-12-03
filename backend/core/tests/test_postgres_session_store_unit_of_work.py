# covers: backend/core/storage.py, backend/core/postgres_backend.py, backend/service/templates.py
"""Sessions and templates in PostgreSQL, part 2b: unit-of-work commit and
failure semantics. Tests 20-22 of
docs/design/session-template-postgres-store-unit-of-work.md, on copy
insertion's shape (locks 1-3, both transaction() contexts, one unit) or a
unit driven directly.

Skips with the rest of the PostgreSQL suite when no server is configured.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from unittest.mock import patch

import pytest

from backend.core.tests.test_persistence_contract_postgres import DSN, psycopg
from backend.core.tests import test_postgres_session_store_locking as locking
from backend.core.tests.test_postgres_session_store_locking import (
    _seed,
    commit_lost,
    ops_published,
    run_concurrently,
    statement_log,
)

from backend.core import Edge, Node, lock_order
from backend.core.session_store import SessionStoreError
from backend.core.storage_backends import (
    EntityRevisionConflict,
    ExternalChange,
    ExternalChangeRefused,
    GraphWriteFailed,
    GraphWriteOutcomeUnknown,
)
from backend.runtime.session_context import bind_session
from backend.service import templates

pytestmark = locking.pytestmark
# The locking tests' fixtures: a per-test schema, and instances on it.
schema = locking.schema
world = locking.world


@contextmanager
def copy_shape(w):
    """Copy insertion's locks and contexts around one unit."""
    with ExitStack() as locks:
        locks.enter_context(w.store._lock)
        locks.enter_context(w.sessions.transaction())
        locks.enter_context(w.storage.node_lifecycle_lock)
        locks.enter_context(w.storage.write_lock)
        locks.enter_context(w.templates.transaction())
        with w.storage.unit_of_work():
            yield


def copy_body(w, session_id, node_id):
    """The insertion's graph write and op, inside the unit."""
    session = w.manager.get_session(session_id)
    with bind_session(session_id):
        created = w.service.add_nodes(
            [{"id": node_id, "type": "Actor", "name": node_id}], []
        )
    assert created["success"], created
    w.manager._apply_op_sync(
        session, session_id, "copier", {"op": "session_renamed", "name": node_id}
    )


def stored_ids(w, table="graph_nodes"):
    with psycopg.connect(DSN) as conn:
        rows = conn.execute(f'SELECT id FROM "{w.graph.schema}".{table}').fetchall()
    return {row[0] for row in rows}


def watch(w):
    events = []
    w.storage.add_system_listener(events.append)
    w.published.clear()
    return events


@contextmanager
def commit_answered(w, answer):
    """The unit's COMMIT answered with ``answer``: a SQLSTATE the server
    raises at ERROR severity (the transaction stays open, aborted), or
    ``fatal`` (commits, then a FATAL 57P01 with no usable answer) or
    ``nostate`` (rolls back, then an error with no SQLSTATE)."""
    commit = psycopg.Connection.commit

    def answered(conn):
        if conn is not w.graph.binding().conn:
            return commit(conn)
        if answer == "fatal":
            commit(conn)
            raise psycopg.errors.AdminShutdown("terminating connection")
        if answer == "nostate":
            conn.rollback()
            raise psycopg.OperationalError("connection lost during COMMIT")
        conn.execute(
            f"DO $$ BEGIN RAISE EXCEPTION 'refused' USING ERRCODE = '{answer}'; END $$"
        )

    with patch.object(psycopg.Connection, "commit", answered):
        yield


# 20. Traversal inside a unit ------------------------------------------------------


@pytest.mark.parametrize("ends", ["commits", "rolls back"])
def test_a_traversal_inside_a_unit_answers_from_memory_until_the_unit_ends(world, ends):
    w = world()
    _seed(w, staging=False)
    target = w.manager.create_session("target").id
    with lock_order.recording() as recorder:
        with pytest.raises(RuntimeError) if ends == "rolls back" else ExitStack():
            with copy_shape(w):
                copy_body(w, target, "n1")
                w.storage.add_nodes(
                    [], [Edge(id="e1", source="n1", target="a", type="BELONGS_TO")]
                )
                assert not w.storage._store_traversal_is_current()
                related = w.storage.get_related_nodes("a")
                assert "n1" in {node.id for node in related["nodes"]}
                if ends == "rolls back":
                    raise RuntimeError("the copy failed")
    assert recorder.violations == []
    assert w.storage._store_traversal_is_current()
    assert set(w.storage.nodes) == stored_ids(w)
    assert set(w.storage.edges) == stored_ids(w, "graph_edges")


# 21. Failure inside a unit -------------------------------------------------------


@pytest.mark.parametrize("failure", ["session save", "commit refused"])
def test_a_failed_copy_unit_leaves_nothing_and_publishes_nothing(world, failure):
    w = world()
    _seed(w, staging=False)
    target = w.manager.create_session("target").id
    name = w.store.get(target).name
    events = watch(w)

    def failing_save(document):
        raise SessionStoreError("session save failed")

    patched = (
        patch.object(w.sessions, "save", failing_save)
        if failure == "session save"
        else commit_answered(w, "40001")
    )
    with pytest.raises((SessionStoreError, GraphWriteFailed)), patched:
        with copy_shape(w):
            copy_body(w, target, "n1")
    assert "n1" not in w.storage.nodes and "n1" not in stored_ids(w)
    assert events == [] and ops_published(w, target) == []
    assert w.store.get(target).name == name
    assert w.graph.binding().conn is None
    peer = world()
    assert "n1" not in peer.storage.nodes


def test_a_failed_joined_batch_makes_the_unit_roll_back_though_its_body_returned(
    world,
):
    w = world()
    _seed(w, staging=False)
    original = w.graph._refuse_dangling_edges_on_create
    calls = []

    def driver_error(*args):
        original(*args)
        raise psycopg.OperationalError("injected after the writes")

    apply = w.storage._do_apply

    def counted(*args, **kwargs):
        calls.append(args)
        return apply(*args, **kwargs)

    with (
        patch.object(w.graph, "_refuse_dangling_edges_on_create", driver_error),
        patch.object(w.storage, "_do_apply", counted),
        pytest.raises(GraphWriteFailed),
    ):
        with w.storage.unit_of_work():
            with pytest.raises(GraphWriteFailed):
                w.storage.add_nodes([Node(id="n1", type="Actor", name="N1")], [])
            with pytest.raises(GraphWriteFailed):
                w.storage.update_node("a", {"name": "later"})
    assert len(calls) == 1
    assert "n1" not in w.storage.nodes and "n1" not in stored_ids(w)
    assert w.storage.nodes["a"].name == "A"


def test_a_joined_refusal_keeps_its_type_and_undoes_memory(world):
    w = world()
    _seed(w, staging=False)
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(
            f'INSERT INTO "{w.graph.schema}".graph_edges (id, doc) VALUES'
            ' (\'stale\', \'{"id": "stale", "source": "n1", "target": "a",'
            ' "type": "BELONGS_TO"}\')'
        )
    with pytest.raises(GraphWriteFailed), w.storage.unit_of_work():
        with pytest.raises(EntityRevisionConflict):
            w.storage.add_nodes([Node(id="n1", type="Actor", name="N1")], [])
    assert "n1" not in w.storage.nodes and "n1" not in stored_ids(w)

    apply_in = w.graph._apply_batch_in

    def reports_here(*args):
        w.storage.apply_external_change(ExternalChange.unknown())
        return apply_in(*args)

    with patch.object(w.graph, "_apply_batch_in", reports_here):
        with pytest.raises(GraphWriteFailed), w.storage.unit_of_work():
            with pytest.raises(ExternalChangeRefused):
                w.storage.update_node("a", {"name": "refused"})
            assert w.storage.nodes["a"].name == "A"
    assert w.storage.nodes["a"].name == "A"


# 22. Unknown commit outcome ------------------------------------------------------


@pytest.mark.parametrize("target_kind", ["graph", "staged"])
@pytest.mark.parametrize("landed", [True, False], ids=["landed", "lost"])
def test_a_lost_copy_commit_is_decided_on_the_saved_session_row(
    world, target_kind, landed
):
    w = world()
    _, _, staged = _seed(w, staging=True)
    target = staged if target_kind == "staged" else w.manager.create_session("t").id
    w.store.get(target)
    events = watch(w)
    with statement_log() as log, commit_lost(w, landed):
        with pytest.raises(GraphWriteFailed) if not landed else ExitStack():
            with copy_shape(w):
                copy_body(w, target, "n1")
    assert ops_published(w, target) == []
    assert target not in w.store._sessions
    if target_kind == "graph":
        assert ("n1" in w.storage.nodes) is landed
        assert ("n1" in stored_ids(w)) is landed
        assert len([e for e in events if e.entity.id == "n1"]) == (1 if landed else 0)
    if landed:
        w.manager._apply_op_sync(
            w.manager.get_session(target),
            target,
            "copier",
            {"op": "session_renamed", "name": "next"},
        )
    else:
        assert events == []
    # The evidence reads are fresh transactions of their own: no advisory
    # lock rode along with them.
    for segments in log.values():
        for statements in segments:
            if any("row_version FROM" in s for s in statements):
                assert not any("advisory" in s for s in statements)


@pytest.mark.parametrize("case", ["unreadable", "peer updated the row", "insert only"])
def test_an_unprovable_copy_commit_rereads_the_graph_and_runs_no_undo(world, case):
    w = world()
    _seed(w, staging=False)
    target = w.manager.create_session("t").id
    w.store.get(target)
    peer = world()
    loads = []
    load = w.storage.load

    def counted_load(*args, **kwargs):
        loads.append(kwargs)
        return load(*args, **kwargs)

    read = w.sessions.read_evidence

    def evidence(ids):
        if case == "unreadable":
            raise psycopg.OperationalError("store down")
        if case == "peer updated the row" and not loads:
            peer.store.persist(peer.store.get(target))
        return read(ids)

    def body():
        if case == "insert only":
            w.storage.add_nodes([Node(id="n1", type="Actor", name="N1")], [])
            w.sessions.save({**w.sessions.load(target), "id": "5555-5555-5555-5555"})
        else:
            copy_body(w, target, "n1")

    undone = []
    with (
        patch.object(w.storage, "load", counted_load),
        patch.object(w.sessions, "read_evidence", evidence),
        patch.object(w.storage, "_undo_unit", undone.append),
        pytest.raises(GraphWriteOutcomeUnknown),
        commit_lost(w, landed=case != "insert only"),
    ):
        with copy_shape(w):
            body()
    assert loads == [{"bootstrap_if_missing": False}]
    assert undone == []
    assert (target in w.store._sessions) is (case == "insert only")
    assert w.storage._resync_pending is False


@pytest.mark.parametrize(
    "shape,landed,expected",
    [
        ("same entity twice", True, None),
        ("created then deleted", True, GraphWriteOutcomeUnknown),
        ("created then deleted, a stored one updated", False, GraphWriteFailed),
    ],
)
def test_a_graph_only_unit_is_judged_on_each_keys_last_write(
    world, shape, landed, expected
):
    w = world()
    _seed(w, staging=False)
    with (
        pytest.raises(expected) if expected else ExitStack(),
        commit_lost(w, landed),
    ):
        with w.storage.unit_of_work():
            if shape == "same entity twice":
                w.storage.update_node("a", {"name": "first"})
                w.storage.update_node("a", {"name": "second"})
            else:
                w.storage.add_nodes([Node(id="n1", type="Actor", name="N1")], [])
                w.storage.delete_nodes(["n1"], confirmed=True)
                if "updated" in shape:
                    w.storage.update_node("a", {"name": "lost"})
    assert set(w.storage.nodes) == stored_ids(w)
    if shape == "same entity twice":
        assert w.storage.nodes["a"].name == "second"
    if expected is GraphWriteFailed:
        assert w.storage.nodes["a"].name == "A"


@pytest.mark.parametrize(
    "answer,evidence_read",
    [("fatal", True), ("23505", False), ("40001", False), ("40003", True)]
    + [("nostate", True)],
)
def test_only_an_error_with_a_known_rollback_sqlstate_skips_the_evidence(
    world, answer, evidence_read
):
    w = world()
    _seed(w, staging=False)
    target = w.manager.create_session("t").id
    w.store.get(target)
    events = watch(w)
    reads = []
    read = w.sessions.read_evidence

    def counted(ids):
        reads.append(ids)
        return read(ids)

    landed = answer == "fatal"
    with (
        patch.object(w.sessions, "read_evidence", counted),
        commit_answered(w, answer),
        ExitStack() if landed else pytest.raises(GraphWriteFailed),
    ):
        with copy_shape(w):
            copy_body(w, target, "n1")
    assert bool(reads) is evidence_read
    assert ("n1" in w.storage.nodes) is landed
    assert len([e for e in events if e.entity.id == "n1"]) == (1 if landed else 0)
    assert ops_published(w, target) == []


# Copy insertion in one unit (part 2a task 7) -------------------------------------


def copied_ids(w):
    return {i for i in w.storage.nodes if i not in {"a", "b", "d"}}


@pytest.mark.parametrize("target_kind", ["graph", "staged"])
def test_insert_template_commits_its_copies_and_session_together(world, target_kind):
    w = world()
    _, template_id, staged = _seed(w, staging=True)
    target = staged if target_kind == "staged" else w.manager.create_session("t").id
    before = w.sessions.load(target)
    events = watch(w)
    result = templates.insert_template(w.service, w.manager, target, template_id)
    assert result["success"], result
    row = w.sessions.load(target)
    assert row["seq"] == result["revision"] > before["seq"]
    assert set(result["node_id_map"].values()) <= set(row["state"]["node_refs"])
    assert ops_published(w, target)[-1]["seq"] == result["revision"]
    if target_kind == "graph":
        assert copied_ids(w) == set(result["node_id_map"].values())
        assert copied_ids(w) <= stored_ids(w)
        assert {e.entity.id for e in events} >= copied_ids(w)
    else:
        assert copied_ids(w) == set()
        staged_ids = {e["entity_id"] for e in w.graph.load_layer(target)}
        assert set(result["node_id_map"].values()) <= staged_ids


@pytest.mark.parametrize("target_kind", ["graph", "staged"])
def test_insert_template_failing_after_its_graph_write_leaves_both_stores_unchanged(
    world, target_kind
):
    """No partial state: the unit rolls back and the except block issues no
    compensating write."""
    w = world()
    _, template_id, staged = _seed(w, staging=True)
    target = staged if target_kind == "staged" else w.manager.create_session("t").id
    before = w.sessions.load(target)
    layer_before = w.graph.load_layer(target)
    events = watch(w)

    def failing_save(document):
        raise SessionStoreError("session save failed")

    with (
        patch.object(w.sessions, "save", failing_save),
        patch.object(w.storage, "delete_nodes") as delete_nodes,
        patch.object(w.graph, "discard") as discard,
    ):
        result = templates.insert_template(w.service, w.manager, target, template_id)
    assert result == {"success": False, "error": "storage_error"}
    delete_nodes.assert_not_called()
    discard.assert_not_called()
    assert copied_ids(w) == set() and stored_ids(w) == {"a", "b", "d"}
    assert w.graph.load_layer(target) == layer_before
    assert w.sessions.load(target) == before
    assert w.manager.get_session(target).seq == before["seq"]
    assert events == [] and ops_published(w, target) == []
    assert w.graph.binding().conn is None
    assert copied_ids(world()) == set()


def test_concurrent_insert_template_calls_keep_graph_and_sessions_consistent(world):
    w = world(pool_size=2)
    _, template_id, _ = _seed(w, staging=False)
    targets = [w.manager.create_session(f"t{i}").id for i in range(3)]
    results = []

    def insert(target):
        return lambda: results.append(
            templates.insert_template(w.service, w.manager, target, template_id)
        )

    stuck, errors = run_concurrently([insert(t) for t in targets * 2])
    assert stuck == [] and errors == []
    copied = set()
    for result in results:
        if result["success"]:
            copied |= set(result["node_id_map"].values())
        else:
            assert result["error"] == "session_busy"
    assert copied and copied_ids(w) == copied
    assert stored_ids(w) == set(w.storage.nodes)
    refs = set()
    for target in targets:
        refs |= set(w.sessions.load(target)["state"]["node_refs"])
    assert refs - {"a", "b", "d"} == copied
