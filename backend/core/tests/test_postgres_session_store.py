# covers: backend/core/postgres_session_store.py, backend/core/session_store.py
"""Sessions and templates in the graph's PostgreSQL schema: part 1's tests 1-8
of docs/design/session-template-postgres-store.md.

Skips with the rest of the PostgreSQL suite when no server is configured;
see test_persistence_contract_postgres.py.
"""

from __future__ import annotations

import asyncio
import json
import copy
import secrets
import threading
import uuid
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from backend.core.tests.test_persistence_contract_postgres import (
    DSN,
    _dsn_as_role,
    _provision_revision_sequence,
    _server_reachable,
    psycopg,
)

from backend.core import Edge, GraphStorage, Node  # noqa: E402
from backend.core import session_store  # noqa: E402
from backend.core.postgres_backend import PostgresGraphPersistenceBackend  # noqa: E402
from backend.core.postgres_session_store import (  # noqa: E402
    PostgresSessionPersistenceBackend,
)
from backend.core.session_manager import SessionManager  # noqa: E402
from backend.core.session_routing import fencing_epoch  # noqa: E402
from backend.core.session_store import (  # noqa: E402
    FileSessionPersistenceBackend,
    Session,
    SessionEpochRejected,
    SessionRetired,
    SessionStore,
    SessionStoreError,
    SessionWriteConflict,
)
from backend.core.shape_library import (  # noqa: E402
    FileShapeLibraryPersistenceBackend,
    ShapeLibrary,
)
from backend.core.template_store import TemplateError, TemplateStore  # noqa: E402
from backend.core.tests.test_shape_library import DEFINITION, _reference  # noqa: E402
from backend.core.tests.test_template_store import document  # noqa: E402

pytestmark = pytest.mark.skipif(
    not _server_reachable(), reason="no PostgreSQL server configured"
)

A_ID = "1111-2222-3333-4444"
T_ID = "5555-6666-7777-8888"


@pytest.fixture
def schema():
    name = f"co_sess_{uuid.uuid4().hex[:16]}"
    yield name
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')


@pytest.fixture
def instance(schema):
    """``instance(scope)``: one instance's (sessions, templates) backends."""
    made = []

    def build(scope=None, fencing=False):
        graph = PostgresGraphPersistenceBackend(
            DSN, schema=schema, scope=scope, session_store=True
        )
        made.append(graph)
        return (
            PostgresSessionPersistenceBackend(graph, "session", fencing=fencing),
            PostgresSessionPersistenceBackend(graph, "template"),
        )

    yield build
    for graph in made:
        graph.close()


@contextmanager
def commit_lost():
    """Every COMMIT in the block loses its connection: the server rolls the
    transaction back, and the caller cannot know whether it committed."""

    def lost(conn):
        conn.rollback()
        raise psycopg.OperationalError("connection lost during COMMIT")

    with patch.object(psycopg.Connection, "commit", lost):
        yield


def row_doc(schema, record_id):
    with psycopg.connect(DSN) as conn:
        row = conn.execute(
            f'SELECT doc FROM "{schema}".session_records WHERE record_id = %s',
            (record_id,),
        ).fetchone()
    return row and row[0]


def with_activity(session_id, actor="member-1"):
    session = Session(id=session_id, name="original")
    session.activity_log = [{"id": "r1", "actor": actor, "op": "nodes_added"}]
    return session.to_dict()


# Build item 1: tables -------------------------------------------------------


def tables_in(schema):
    with psycopg.connect(DSN) as conn:
        return {
            row[0]
            for row in conn.execute(
                "SELECT c.relname FROM pg_class c JOIN pg_namespace n"
                " ON n.oid = c.relnamespace WHERE n.nspname = %s",
                (schema,),
            )
        }


def test_only_an_instance_with_the_session_store_creates_its_tables(schema, instance):
    graph = PostgresGraphPersistenceBackend(DSN, schema=schema)
    try:
        graph.load_graph_data()
        assert not tables_in(schema) & {"session_records", "session_store_state"}
        with pytest.raises(RuntimeError):
            PostgresSessionPersistenceBackend(graph, "session")
    finally:
        graph.close()
    instance()
    assert {
        "session_records",
        "session_store_state",
        "session_record_version_seq",
    } <= tables_in(schema)


@pytest.fixture
def dml_only_role(schema):
    """A role with DML on a schema whose graph tables an operator provisioned."""
    role, password = f"co_sdml_{uuid.uuid4().hex[:12]}", secrets.token_hex(16)
    ident = psycopg.sql.Identifier
    with psycopg.connect(DSN, autocommit=True) as conn:
        try:
            conn.execute(
                psycopg.sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    ident(role), psycopg.sql.Literal(password)
                )
            )
        except psycopg.errors.InsufficientPrivilege:
            pytest.skip("the test role may not create roles")
        conn.execute(psycopg.sql.SQL("CREATE SCHEMA {}").format(ident(schema)))
        conn.execute(
            psycopg.sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                ident(schema), ident(role)
            )
        )
        for table, columns in (
            ("graph_nodes", "id text PRIMARY KEY, doc jsonb NOT NULL"),
            ("graph_edges", "id text PRIMARY KEY, doc jsonb NOT NULL"),
            ("graph_metadata", "only_row boolean PRIMARY KEY, doc jsonb NOT NULL"),
        ):
            conn.execute(
                psycopg.sql.SQL("CREATE TABLE {} ({})").format(
                    ident(schema, table), psycopg.sql.SQL(columns)
                )
            )
        conn.execute(
            psycopg.sql.SQL(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}"
            ).format(ident(schema), ident(role))
        )
        _provision_revision_sequence(conn, schema, role)
    yield _dsn_as_role(role, password)
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(
            psycopg.sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(ident(schema))
        )
        conn.execute(psycopg.sql.SQL("DROP OWNED BY {}").format(ident(role)))
        conn.execute(psycopg.sql.SQL("DROP ROLE {}").format(ident(role)))


def test_a_role_that_may_not_create_the_tables_is_refused_at_boot(
    schema, dml_only_role
):
    graph = PostgresGraphPersistenceBackend(
        dml_only_role, schema=schema, session_store=True
    )
    try:
        with pytest.raises(RuntimeError) as refused:
            PostgresSessionPersistenceBackend(graph, "session")
        assert isinstance(refused.value.__cause__, psycopg.errors.InsufficientPrivilege)
        assert not tables_in(schema) & {"session_records", "session_store_state"}
    finally:
        graph.close()


# 1. Protocol conformance ------------------------------------------------------


@pytest.mark.parametrize("backend", ["file", "postgres"])
def test_backends_conform_to_the_session_and_template_protocol(
    backend, tmp_path, instance
):
    if backend == "file":
        sessions = FileSessionPersistenceBackend(tmp_path / "sessions")
        templates = FileSessionPersistenceBackend(tmp_path / "templates")
    else:
        sessions, templates = instance()
    first = Session(id=A_ID, name="a", updated_at="2026-01-01T00:00:00Z").to_dict()
    second = Session(id=T_ID, name="b", updated_at="2026-02-01T00:00:00Z").to_dict()
    assert sessions.load(A_ID) is None
    assert sessions.list_ids() == [] and sessions.list_meta() == []
    sessions.save(first)
    sessions.save(second)
    renamed = {**first, "name": "renamed"}
    with sessions.transaction():
        sessions.load(A_ID)
        sessions.save(renamed)
    assert sessions.load(A_ID) == renamed
    assert sorted(sessions.list_ids()) == [A_ID, T_ID]
    assert sessions.list_meta() == [
        Session.from_dict(second).meta(),
        Session.from_dict(renamed).meta(),
    ]
    for _ in range(2):  # the second delete finds nothing and changes nothing
        with sessions.transaction():
            sessions.load(A_ID)
            sessions.delete(A_ID)
    assert sessions.load(A_ID) is None and sessions.list_ids() == [T_ID]
    assert templates.list_ids() == []

    store = TemplateStore(templates)
    saved = store.save(document(), 0)
    assert store.get(saved["template_id"]) == saved and store.list() == [saved]
    changed = store.save({**copy.deepcopy(saved), "name": "Changed"}, 1)
    assert changed["revision"] == 2
    with pytest.raises(TemplateError):
        store.save(changed, 1)
    store.delete(changed["template_id"], 2)
    assert store.get(changed["template_id"]) is None and store.list() == []
    with pytest.raises(TemplateError):
        store.save(document(), 0)


# 2. Hostile bytes -------------------------------------------------------------


def test_nul_and_non_ascii_text_round_trips_as_the_file_backend_writes_it(
    tmp_path, schema, instance
):
    sessions, _ = instance()
    doc = Session(id=A_ID, name="n\u0000ä", description="d\u0000€").to_dict()
    doc["state"]["annotations"] = [{"id": "x", "type": "note", "text": "t\u0000✓"}]
    FileSessionPersistenceBackend(tmp_path).save(doc)
    sessions.save(doc)
    assert row_doc(schema, A_ID) == (tmp_path / f"{A_ID}.json").read_text("utf-8")
    assert sessions.load(A_ID) == doc
    [meta] = sessions.list_meta()
    assert (meta["name"], meta["description"]) == (doc["name"], doc["description"])


# 3. Keys per scope ------------------------------------------------------------


def test_each_scope_holds_its_own_ids_and_state_rows(schema, instance):
    scopes = ("scope-a", "scope-b", None)
    stores = {scope: instance(scope) for scope in scopes}
    for scope, (sessions, templates) in stores.items():
        sessions.save(Session(id=A_ID, name=f"s-{scope}").to_dict())
        templates.save({"id": T_ID, "document": {"scope": scope}})
    for scope, (sessions, templates) in stores.items():
        assert sessions.load(A_ID)["name"] == f"s-{scope}"
        assert templates.load(T_ID)["document"] == {"scope": scope}
        assert sessions.list_ids() == [A_ID] and templates.list_ids() == [T_ID]
    with psycopg.connect(DSN) as conn:
        for scope in scopes:
            conn.execute(
                f'INSERT INTO "{schema}".session_store_state (key, doc, scope_id)'
                " VALUES ('authority', %s, %s)",
                (psycopg.types.json.Jsonb({"by": scope}), scope),
            )
        rows = conn.execute(
            f'SELECT scope_id, doc FROM "{schema}".session_store_state'
        ).fetchall()
    assert sorted(rows, key=str) == sorted(
        [(scope, {"by": scope}) for scope in scopes], key=str
    )


# 4. Conditional writes --------------------------------------------------------


def test_a_stale_save_or_delete_is_refused_and_never_resurrects(instance):
    a, b = SessionStore(instance()[0]), SessionStore(instance()[0])
    created = a.create()
    held = a.get(created.id)
    peer = b.get(created.id)
    peer.name = "peer"
    b.persist(peer)
    held.name = "stale"
    with pytest.raises(SessionWriteConflict):
        a.persist(held)
    assert a.get(created.id).name == "peer"

    reloaded = a.get(created.id)
    b.delete(created.id)
    with pytest.raises(SessionWriteConflict):
        a.persist(reloaded)
    assert a._backend.load(created.id) is None

    kept = a.create()
    b.get(kept.id)
    a.persist(kept)
    with pytest.raises(SessionWriteConflict):
        b.delete(kept.id)
    assert a._backend.load(kept.id) is not None

    recreated = a.create()
    b.get(recreated.id)
    b.delete(recreated.id)
    b.get_or_create(recreated.id)
    with pytest.raises(SessionWriteConflict):
        a.persist(recreated)


def test_with_fencing_a_superseded_epoch_is_refused_and_the_record_kept(
    schema, instance
):
    instance()[0].check_epoch(A_ID, 1)
    assert "session_owner_epochs" not in tables_in(schema)
    old = SessionStore(instance(fencing=True)[0])
    new = SessionStore(instance(fencing=True)[0])
    created = old.create()
    with fencing_epoch(created.id, 1):
        old.rename(created.id, "old")
    with fencing_epoch(created.id, 2):
        new.rename(created.id, "new")
    with fencing_epoch(created.id, 1), pytest.raises(SessionEpochRejected):
        old.delete(created.id)
    assert json.loads(row_doc(schema, created.id))["name"] == "new"
    # The same check on a merge unit's own connection.
    graph = old._backend._graph
    with graph._connection() as conn, conn.transaction():
        graph._layer_transaction(conn)
        new._backend.check_epoch_in(created.id, 2, conn)
        with pytest.raises(SessionEpochRejected):
            old._backend.check_epoch_in(created.id, 1, conn)


# 5. Versions after rollback ---------------------------------------------------


def test_an_uncommitted_save_leaves_the_remembered_version_committed(instance):
    sessions, _ = instance()
    doc = Session(id=A_ID).to_dict()
    sessions.save(doc)
    with sessions.transaction():
        sessions.load(A_ID)
        sessions.remember(A_ID)
    with pytest.raises(RuntimeError):
        with sessions.transaction():
            sessions.save({**doc, "name": "rolled back"})
            raise RuntimeError()
    with pytest.raises(SessionStoreError), commit_lost():
        with sessions.transaction():
            sessions.save({**doc, "name": "outcome unknown"})
    sessions.save({**doc, "name": "next"})
    assert sessions.load(A_ID)["name"] == "next"


@pytest.mark.parametrize("outcome", ["rolled_back", "unknown"])
def test_a_cache_fill_that_did_not_commit_is_evicted(instance, outcome):
    sessions, _ = instance()
    sessions.save(Session(id=A_ID).to_dict())
    store = SessionStore(sessions)
    filled = []
    if outcome == "rolled_back":
        with pytest.raises(RuntimeError):
            with sessions.transaction():
                filled.append(store.get(A_ID))
                raise RuntimeError()
    else:
        with pytest.raises(SessionStoreError), commit_lost():
            store.get(A_ID)
    reloaded = store.get(A_ID)
    assert all(reloaded is not session for session in filled)
    reloaded.name = "saved"
    store.persist(reloaded)
    assert sessions.load(A_ID)["name"] == "saved"


def _library(tmp_path, sessions, store, invalidated=None):
    return ShapeLibrary(
        FileShapeLibraryPersistenceBackend(tmp_path / "library"),
        sessions,
        writes_enabled=True,
        writers=store,
        invalidate=(
            (lambda key, revision, users: invalidated.append(users))
            if invalidated is not None
            else None
        ),
    )


def test_a_library_commit_whose_session_commit_is_lost_evicts_the_session(
    tmp_path, instance
):
    sessions, _ = instance()
    store = SessionStore(sessions)
    session = store.create()
    before = sessions.load(session.id)
    library = _library(tmp_path, sessions, store)
    with pytest.raises(SessionStoreError), commit_lost():
        library.put(
            "card", "Card", DEFINITION, identity="o", session=session, apply=_reference
        )
    fresh = store.get(session.id)
    assert fresh is not session
    assert (fresh.state, fresh.updated_at) == (before["state"], before["updated_at"])
    store.persist(fresh)


def test_a_library_commit_that_drops_the_sessions_own_reference_does_not_notify_it(
    tmp_path, instance
):
    sessions, _ = instance()
    store = SessionStore(sessions)
    invalidated = []
    library = _library(tmp_path, sessions, store, invalidated)
    entry = library.put("card", "Card", DEFINITION, identity="o")
    own, other = store.create(), store.create()
    for session in (own, other):
        _reference(session.state, entry)
        store.persist(session)

    def unreference(state, _entry):
        state["type_shapes"].pop("X")

    library.put(
        "card",
        "Card",
        DEFINITION,
        identity="o",
        expected_revision=entry["revision"],
        expected_usage=2,
        session=own,
        apply=unreference,
    )
    assert invalidated == [[other.id]]


# 6. Loads do not advance ------------------------------------------------------


def _peer_write(backend, session_id, name):
    peer = SessionStore(backend)
    session = peer.get(session_id)
    session.name = name
    peer.persist(session)


def test_reads_never_advance_a_cached_sessions_version(tmp_path, instance):
    sessions, _ = instance()
    store, peer = SessionStore(sessions), instance()[0]
    x = store.create()
    sessions_x = x.id
    _peer_write(peer, sessions_x, "peer")
    _library(tmp_path, sessions, store).references()
    with pytest.raises(SessionWriteConflict):
        store.persist(x)
    assert sessions.load(sessions_x)["name"] == "peer"

    store.get(sessions_x)
    _peer_write(peer, sessions_x, "peer again")
    with pytest.raises(SessionWriteConflict):
        store.delete(sessions_x)
    assert sessions.load(sessions_x)["name"] == "peer again"


def test_actor_erasure_scrubs_a_peers_write_and_leaves_no_stale_version(instance):
    sessions, _ = instance()
    store, peer = SessionStore(sessions), instance()[0]
    cached = Session.from_dict(with_activity(A_ID))
    sessions.save(cached.to_dict())
    cached = store.get(A_ID)
    peer.save(with_activity(T_ID))  # uncached here
    _peer_write(peer, A_ID, "peer")

    assert store.erase_actor("member-1", "erased") == 2
    for record_id in (A_ID, T_ID):
        assert sessions.load(record_id)["activity_log"][0]["actor"] == "erased"
    assert sessions.load(A_ID)["name"] == "peer"
    with pytest.raises(SessionWriteConflict):
        store.persist(cached)

    for record_id in (A_ID, T_ID):
        _peer_write(instance()[0], record_id, "later")
        assert store.delete(record_id)


def test_a_failed_delete_statement_keeps_the_cached_session_and_its_version(
    instance, monkeypatch
):
    sessions, _ = instance()
    store = SessionStore(sessions)
    session = store.create()

    def failing(_session_id):
        sessions._run("SELECT 1 / 0")

    with monkeypatch.context() as patched:
        patched.setattr(sessions, "delete", failing)
        with pytest.raises(SessionStoreError):
            store.delete(session.id)
    assert store.get(session.id) is session
    session.name = "kept"
    store.persist(session)
    assert sessions.load(session.id)["name"] == "kept"


# 7. Eviction ------------------------------------------------------------------


def _manager_at_seq_5(instance):
    """A's manager holding a session at seq 5, and B having written 6-8."""
    manager = SessionManager(SessionStore(instance()[0]))
    session = manager.create_session()
    for i in range(5):
        manager._apply_op_sync(
            session, session.id, "c1", {"op": "nodes_added", "node_ids": [f"a{i}"]}
        )
    peer = SessionStore(instance()[0])
    remote = peer.get(session.id)
    for i in range(3):
        peer.apply_state_op(remote, {"op": "nodes_added", "node_ids": [f"b{i}"]})
    peer.persist(remote)
    return manager, session


@pytest.mark.parametrize("path", ["apply_op_sync", "apply_ops"])
def test_a_conflicting_op_evicts_resyncs_and_never_replays_a_stale_ring(
    instance, monkeypatch, path
):
    manager, session = _manager_at_seq_5(instance)
    store = manager.store
    subscriber = manager.bus.subscribe(session.id)
    restore_ring = store.restore_ring

    def reload_first(*args, **kwargs):
        # Another thread reloads the row between the eviction and the restore.
        reader = threading.Thread(target=store.get, args=(session.id,))
        reader.start()
        reader.join(5)
        restore_ring(*args, **kwargs)

    monkeypatch.setattr(store, "restore_ring", reload_first)
    op = {"op": "nodes_added", "node_ids": ["late"]}
    with pytest.raises(SessionWriteConflict):
        if path == "apply_op_sync":
            manager._apply_op_sync(session, session.id, "c1", op)
        else:
            asyncio.run(manager.apply_ops(session.id, "c1", None, [op]))
    assert subscriber.queue.get_nowait() == {"type": "resync"}
    assert store.get(session.id).seq == 8
    assert store.ops_since(session.id, 3) is None

    saves = []
    monkeypatch.setattr(store._backend, "save", saves.append)
    for write in (
        lambda: store.persist(session),
        lambda: store.persist_snapshot(session.to_dict(), source=session),
    ):
        with pytest.raises(SessionWriteConflict):
            write()
    assert saves == []


def test_a_library_commit_on_a_conflicting_or_evicted_session_evicts_or_refuses(
    tmp_path, instance, monkeypatch
):
    manager = SessionManager(SessionStore(instance()[0]))
    store = manager.store
    session = manager.create_session()
    library = _library(tmp_path, store._backend, store)
    subscriber = manager.bus.subscribe(session.id)
    _peer_write(instance()[0], session.id, "peer")
    with pytest.raises(SessionWriteConflict):
        library.put(
            "card", "Card", DEFINITION, identity="o", session=session, apply=_reference
        )
    assert subscriber.queue.get_nowait() == {"type": "resync"}
    assert store.get(session.id).name == "peer"

    saves = []
    monkeypatch.setattr(store._backend, "save", saves.append)
    with pytest.raises(SessionWriteConflict):
        library.put(
            "other",
            "Other",
            DEFINITION,
            identity="o",
            session=session,
            apply=_reference,
        )
    assert saves == []


@pytest.mark.parametrize("failure", ["op_save_conflicts", "fails_after_persist"])
def test_copy_insertion_into_an_evicted_session_answers_its_own_error(
    tmp_path, instance, monkeypatch, caplog, failure
):
    from backend.service import templates
    from backend.service.service import GraphService

    storage = GraphStorage(json_path=str(tmp_path / "graph.json"))
    storage.nodes.update(
        a=Node(id="a", type="Actor", name="A"), b=Node(id="b", type="Actor", name="B")
    )
    storage.graph.add_edge(
        "a", "b", data=Edge(id="e", source="a", target="b", type="LINK")
    )
    service = GraphService(storage)
    sessions, template_backend = instance()
    manager = SessionManager(SessionStore(sessions))
    manager.template_store = TemplateStore(template_backend)
    source = manager.create_session("source")
    source.state.update(node_refs=["a", "b"])
    manager.store.persist(source)
    doc = templates.save_template(service, manager, source.id, "T", source.seq)
    target = manager.create_session("target")
    before = sessions.load(target.id)
    if failure == "op_save_conflicts":
        _peer_write(instance()[0], target.id, "peer")
        before = sessions.load(target.id)
    else:
        # The op persists, then the insertion fails inside its transaction.
        # (A raising publish no longer can: it runs after commit, part 2a.)
        apply_op = manager._apply_op_sync

        def persisted_then_failed(*args, **kwargs):
            apply_op(*args, **kwargs)
            raise OSError("after persist")

        monkeypatch.setattr(manager, "_apply_op_sync", persisted_then_failed)
    result = templates.insert_template(
        service, manager, target.id, doc["template"]["template_id"], x=0, y=0
    )
    assert result["error"] == "storage_error"
    assert "rollback failed" not in caplog.text
    assert set(storage.nodes) == {"a", "b"}
    assert manager.store.get(target.id).to_dict() == before


@pytest.mark.parametrize("backend", ["file", "postgres"])
def test_library_commits_and_template_saves_run_beside_reads_and_creates(
    tmp_path, instance, backend
):
    if backend == "file":
        sessions = FileSessionPersistenceBackend(tmp_path / "sessions")
        template_backend = FileSessionPersistenceBackend(tmp_path / "templates")
        other = FileSessionPersistenceBackend(tmp_path / "sessions")
    else:
        sessions, template_backend = instance()
        other = instance()[0]
    manager = SessionManager(SessionStore(sessions))
    manager.template_store = TemplateStore(template_backend)
    store = manager.store
    library = ShapeLibrary(
        FileShapeLibraryPersistenceBackend(tmp_path / "library"),
        sessions,
        templates=manager.template_store,
        writes_enabled=True,
        writers=store,
    )
    committed = [manager.create_session() for _ in range(4)]
    uncached = [f"9999-0000-0000-000{i}" for i in range(4)]
    for session_id in uncached:
        other.save(Session(id=session_id).to_dict())

    def commit(i):
        library.put(
            f"card-{i}",
            "Card",
            DEFINITION,
            identity="o",
            session=committed[i],
            apply=_reference,
        )

    def save_template(i):
        with manager._creating_session():
            manager.template_store.save(
                {**document(), "template_id": f"8888-0000-0000-000{i}"}, 0
            )

    work = [
        *(lambda i=i: commit(i) for i in range(4)),
        *(lambda i=i: save_template(i) for i in range(4)),
        *(lambda i=i: store.get(uncached[i]) for i in range(4)),
        *(manager.create_session for _ in range(4)),
    ]
    errors = []

    def run(task):
        try:
            task()
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(task,)) for task in work]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert len(manager.template_store.list()) == 4


# 8. Id taken ------------------------------------------------------------------


def test_an_insert_over_a_taken_id_fails_without_redrawing_and_stays_usable(
    instance, monkeypatch
):
    sessions, templates = instance()
    templates.save({"id": T_ID, "document": {}})
    store = SessionStore(sessions)
    store.id_reserved = lambda _session_id: False
    evicted = []
    store.on_evict = evicted.append
    drawn = []
    monkeypatch.setattr(
        session_store.secrets, "randbelow", lambda n: drawn.append(n) or int(n * 0.5)
    )
    generated = "5000-5000-5000-5000"
    templates.save({"id": generated, "document": {}})
    with sessions.transaction():
        with pytest.raises(SessionRetired):
            store.get_or_create(T_ID)
        with pytest.raises(RuntimeError):
            store.create()
        sessions.save(Session(id=A_ID).to_dict())
    assert len(drawn) == 4
    assert evicted == [] and sessions.load(A_ID) is not None


def test_a_template_save_after_a_peers_update_commits(instance):
    mine, theirs = TemplateStore(instance()[1]), TemplateStore(instance()[1])
    first = mine.save(document(), 0)
    second = theirs.save({**copy.deepcopy(first), "name": "Peer"}, 1)
    third = mine.save({**copy.deepcopy(second), "name": "Mine"}, 2)
    assert theirs.get(first["template_id"]) == third
