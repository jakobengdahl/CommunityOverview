# covers: backend/core/postgres_backend.py, backend/core/lock_order.py
"""Sessions and templates in PostgreSQL, part 2a: locking, connections and
joined transactions. Tests 9-11, 13 and 14 of
docs/design/session-template-postgres-store-locking.md; test 12 belongs to
build item 7 (copy insertion in one unit).

Skips with the rest of the PostgreSQL suite when no server is configured.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager
from unittest.mock import patch

import pytest

from backend.core.tests.test_persistence_contract_postgres import (
    DSN,
    _server_reachable,
    psycopg,
)

from backend.core import GraphStorage, Node, lock_order  # noqa: E402
from backend.core import postgres_backend  # noqa: E402
from backend.core.postgres_backend import (  # noqa: E402
    SESSION_LOCK_KEY,
    PostgresGraphPersistenceBackend,
)
from backend.core.postgres_session_store import (  # noqa: E402
    PostgresSessionPersistenceBackend,
)
from backend.core.session_manager import SessionManager  # noqa: E402
from backend.core.session_store import (  # noqa: E402
    Session,
    SessionStore,
    SessionStoreError,
)
from backend.core.shape_library import (  # noqa: E402
    FileShapeLibraryPersistenceBackend,
    ShapeLibrary,
)
from backend.core.storage_backends import GraphWriteOutsideUnit  # noqa: E402
from backend.core.template_store import TemplateStore  # noqa: E402
from backend.core.tests.test_shape_library import DEFINITION, _reference  # noqa: E402
from backend.core.write_modes import WriteModes  # noqa: E402
from backend.runtime.session_context import bind_session  # noqa: E402
from backend.service import GraphService, templates  # noqa: E402

pytestmark = pytest.mark.skipif(
    not _server_reachable(), reason="no PostgreSQL server configured"
)

SCOPE = "scope-a"


@pytest.fixture
def schema():
    name = f"co_lock_{uuid.uuid4().hex[:16]}"
    yield name
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')


class World:
    """One instance: a PostgreSQL graph whose pool also serves its sessions,
    templates and layers, with the service, manager and shape libraries."""

    def __init__(
        self,
        schema,
        tmp_path,
        *,
        pool_size=2,
        staging=True,
        scope=SCOPE,
        sessions_late=False,
    ):
        self.graph = PostgresGraphPersistenceBackend(
            DSN,
            schema=schema,
            scope=scope,
            pool_size=pool_size,
            staged_sessions=staging,
            session_store=True,
        )
        if sessions_late:  # registered after notification has started
            self.storage = GraphStorage(persistence_backend=self.graph)
        self.sessions = PostgresSessionPersistenceBackend(self.graph, "session")
        self.templates = PostgresSessionPersistenceBackend(self.graph, "template")
        if not sessions_late:
            self.storage = GraphStorage(persistence_backend=self.graph)
        self.storage.WRITE_RESOLVE_DELAY_SECONDS = 0.0
        # Staging off is wired as at boot: the store's staged-records check.
        self.write_modes = WriteModes(
            self.storage.layer_store,
            unreadable_records=None if staging else self.storage.staged_records_check,
        )
        self.store = SessionStore(
            self.sessions, staged_status=self.write_modes.staged_status
        )
        self.manager = SessionManager(self.store, write_modes=self.write_modes)
        self.manager.template_store = TemplateStore(self.templates)
        self.service = GraphService(self.storage)
        self.service.attach_sessions(self.manager)
        self.library = ShapeLibrary(
            FileShapeLibraryPersistenceBackend(tmp_path / f"library-{schema}"),
            self.sessions,
            templates=self.manager.template_store,
            writes_enabled=True,
            writers=self.store,
        )
        self.manager.shape_library = self.library
        self.bare_library = ShapeLibrary(
            FileShapeLibraryPersistenceBackend(tmp_path / f"bare-{schema}"),
            self.sessions,
            writes_enabled=True,
            writers=self.store,
        )
        self.published = []
        original = self.manager.bus.publish

        def publish(session_id, event):
            self.published.append((session_id, event))
            return original(session_id, event)

        self.manager.bus.publish = publish

    def close(self):
        self.storage.shutdown_events()
        self.graph.close()

    def copy_unit(self, session_id, template_id, node_id):
        """Copy insertion's shape with the capability: locks 1-3, both
        transaction() contexts, one unit; graph write and op inside it."""
        with ExitStack() as locks:
            locks.enter_context(self.store._lock)
            locks.enter_context(self.sessions.transaction())
            locks.enter_context(self.storage.node_lifecycle_lock)
            locks.enter_context(self.storage.write_lock)
            locks.enter_context(self.templates.transaction())
            with self.storage.unit_of_work():
                self.manager.template_store.get(template_id)
                session = self.manager.get_session(session_id)
                with bind_session(session_id):
                    created = self.service.add_nodes(
                        [{"id": node_id, "type": "Actor", "name": node_id}], []
                    )
                assert created["success"], created
                self.manager._apply_op_sync(
                    session,
                    session_id,
                    "copier",
                    {"op": "session_renamed", "name": node_id},
                )


@pytest.fixture
def world(schema, tmp_path):
    made = []

    def build(**kwargs):
        made.append(World(schema, tmp_path, **kwargs))
        return made[-1]

    yield build
    for built in made:
        built.close()


@contextmanager
def statement_log():
    """Every statement each connection runs, split into its transactions."""
    log = {}
    idle = psycopg.pq.TransactionStatus.IDLE
    execute, transaction = psycopg.Connection.execute, psycopg.Connection.transaction

    def segments(conn):
        return log.setdefault(id(conn), [[]])

    def logged_execute(self, query, params=None, **kwargs):
        if self.info.transaction_status == idle and not self.autocommit:
            segments(self).append([])
        text = query if isinstance(query, str) else query.as_string(self)
        segments(self)[-1].append(text)
        return execute(self, query, params, **kwargs)

    @contextmanager
    def logged_transaction(self, *args, **kwargs):
        if self.info.transaction_status == idle:
            segments(self).append([])
        with transaction(self, *args, **kwargs) as tx:
            yield tx

    with (
        patch.object(psycopg.Connection, "execute", logged_execute),
        patch.object(psycopg.Connection, "transaction", logged_transaction),
    ):
        yield log


def setup_out_of_place(log):
    """Transactions in which SET TRANSACTION or the scope binding was not one
    of the first two statements."""
    bad = []
    for segments in log.values():
        for statements in segments:
            for index, text in enumerate(statements):
                if ("SET TRANSACTION" in text and index != 0) or (
                    "set_config" in text and index > 1
                ):
                    bad.append(statements)
    return bad


def run_concurrently(work, timeout=120):
    errors = []

    def run(task):
        try:
            task()
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [
        threading.Thread(target=run, args=(task,), name=f"task-{i}")
        for i, task in enumerate(work)
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + timeout
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    return [t.name for t in threads if t.is_alive()], errors


def _seed(world, staging):
    world.storage.add_nodes(
        [Node(id=i, type="Actor", name=i.upper()) for i in ("a", "b", "d")], []
    )
    source = world.manager.create_session("source")
    source.state.update(node_refs=["a", "b"])
    world.store.persist(source)
    template = templates.save_template(
        world.service, world.manager, source.id, "T", source.seq
    )["template"]
    staged = None
    if staging:
        staged = world.manager.create_session("staged", "staged").id
        with bind_session(staged):
            assert world.service.update_node("a", {"name": "A staged"})["success"]
    world.library.put("card-0", "Card", DEFINITION, identity="o")
    return source, template["template_id"], staged


# 9. Lock order, pool and joined setup -------------------------------------------


@pytest.mark.parametrize("staging", [True, False], ids=["staging-on", "staging-off"])
@pytest.mark.parametrize("pool_size", [2, 1])
def test_session_work_keeps_the_lock_order_and_completes_on_a_pool_of_one_or_two(
    world, monkeypatch, staging, pool_size
):
    """No deadlock or pool timeout, at the minimum and below it, with every
    lock-order, checkout, key and setup-statement rule holding."""
    monkeypatch.setattr(postgres_backend, "MIN_SESSION_STORE_POOL_SIZE", 1)
    w = world(pool_size=pool_size, staging=staging)
    source, template_id, staged = _seed(w, staging)
    targets = [w.manager.create_session(f"target-{i}").id for i in range(8)]
    cached = w.manager.create_session("reference target").id
    library_sessions = [w.manager.create_session(f"lib-{i}") for i in range(2)]
    ops_target = w.manager.create_session("ops").id
    holds = []
    original_holds = w.graph.holds_staged_sessions

    def counting_holds():
        holds.append(w.graph.binding().conn is not None)
        return original_holds()

    if not staging:
        monkeypatch.setattr(w.write_modes, "_unreadable_records", counting_holds)

    def staged_write(i):
        with bind_session(staged):
            assert w.service.update_node("b", {"name": f"B{i}"})["success"]

    def reference_insertion():
        result = templates.insert_template(
            w.service, w.manager, cached, template_id, mode="reference", x=0, y=0
        )
        assert result["success"], result

    def library_commit(i):
        w.library.put(
            f"card-{i + 1}",
            "Card",
            DEFINITION,
            identity="o",
            session=library_sessions[i],
            apply=_reference,
        )

    def bare_library():
        w.bare_library.put("bare", "Card", DEFINITION, identity="o")
        w.bare_library.usage_snapshot("bare")

    def writing():
        with w.store.writing(ops_target):
            pass

    def apply_ops():
        asyncio.run(
            w.manager.apply_ops(
                ops_target, "client", None, [{"op": "session_renamed", "name": "z"}]
            )
        )

    work = [
        *(
            lambda i=i: w.copy_unit(targets[i], template_id, f"copy-{i}")
            for i in range(8)
        ),
        reference_insertion,
        lambda: w.storage.save().result(),
        lambda: w.manager.create_session("created"),
        lambda: templates.save_template(
            w.service, w.manager, source.id, "T2", source.seq
        ),
        lambda: w.manager.template_store.get(template_id),
        *(lambda i=i: library_commit(i) for i in range(2)),
        bare_library,
        lambda: w.service.delete_nodes(["d"], confirmed=True),
        lambda: w.library.usage_snapshot("card-0"),
        writing,
        apply_ops,
        w.manager.library_revision,
    ]
    if staging:
        work += [
            *(lambda i=i: staged_write(i) for i in range(2)),
            lambda: w.manager.copy_session(staged),
        ]
    with lock_order.recording() as recorder, statement_log() as log:
        alive, errors = run_concurrently(work)
    assert alive == [] and errors == []
    assert recorder.violations == []
    assert setup_out_of_place(log) == []
    assert {f"copy-{i}" for i in range(8)} <= set(w.storage.nodes)
    if not staging:
        # The copy units reached the staged-records check inside their units,
        # on their bound connection.
        assert True in holds


def test_a_joined_layer_deadlock_fails_the_copy_and_leaves_nothing(world, monkeypatch):
    """A deadlock in the joined stage makes the creation rollback-only: no
    retry, no statement after it, nothing of the copy kept, the peer commits."""
    w = world()
    _, _, staged = _seed(w, staging=True)
    copy_id = "4242-4242-4242-4242"
    monkeypatch.setattr(w.store, "_new_id", lambda: copy_id)
    peer = psycopg.connect(DSN)
    # The creation's backend runs the deadlock check first, so it is the one
    # PostgreSQL aborts.
    peer.execute("SET deadlock_timeout = '10s'")
    peer.commit()
    peer_done = threading.Event()
    record_staged = w.write_modes.record_staged
    after_deadlock = []

    def record_then_block(session_id):
        record_staged(session_id)
        # The peer takes the entry row the joined stage needs ...
        peer.execute(
            f'INSERT INTO "{w.graph.schema}".graph_layer_entries'
            " (session_id, kind, entity_id, doc, scope_id)"
            " VALUES (%s, 'node', 'a', '{}', %s)",
            (session_id, SCOPE),
        )

        # ... then waits on the session key the creation holds.
        def wait_on_key():
            peer.execute(
                "SELECT pg_advisory_xact_lock(%s, hashtext(%s))",
                (SESSION_LOCK_KEY, f"{w.graph.schema}:{SCOPE}:session"),
            )
            peer.execute(
                f'DELETE FROM "{w.graph.schema}".graph_layer_entries'
                " WHERE session_id = %s",
                (session_id,),
            )
            peer.commit()
            peer_done.set()

        threading.Thread(target=wait_on_key, daemon=True).start()
        time.sleep(0.3)

    monkeypatch.setattr(w.write_modes, "record_staged", record_then_block)
    run_joined = w.graph.run_joined

    def watched(work, *, label):
        if w.graph.binding().rollback_only is not None:
            after_deadlock.append(label)
        return run_joined(work, label=label)

    monkeypatch.setattr(w.graph, "run_joined", watched)
    with pytest.raises(SessionStoreError):
        w.manager.copy_session(staged)
    assert peer_done.wait(10)
    peer.close()
    assert after_deadlock == []
    assert w.sessions.load(copy_id) is None
    assert w.graph.staged_status(copy_id) == "none"
    assert w.graph.load_layer(copy_id) == []


# 10. One transaction, after-commit only -----------------------------------------


@pytest.mark.parametrize("mode", ["reference", "copy"])
def test_an_insertion_takes_the_session_keys_before_the_library_lock(
    world, monkeypatch, mode
):
    """A profile template into a cached session, with no layer call: nothing
    issues a statement before the library read."""
    w = world(staging=False)
    _, template_id, _ = _seed(w, staging=False)
    store = w.manager.template_store
    monkeypatch.setitem(store._profile, template_id, store.get(template_id))
    monkeypatch.setattr(w.write_modes, "is_retired", lambda _id: False)
    monkeypatch.setattr(w.write_modes, "staged_status", lambda _id: "none")
    target = w.manager.create_session("target").id
    with lock_order.recording() as recorder:
        templates.insert_template(w.service, w.manager, target, template_id, mode=mode)
    assert recorder.violations == []


def graph_rows(world):
    with psycopg.connect(DSN) as conn:
        return conn.execute(
            f'SELECT count(*) FROM "{world.graph.schema}".graph_nodes'
        ).fetchone()[0]


def test_a_graph_write_beside_a_bound_session_transaction_is_refused_first(world):
    w = world()
    _seed(w, staging=False)
    rows = graph_rows(w)
    submitted = []
    submit = w.storage._io_executor.submit
    with (
        patch.object(
            w.storage._io_executor,
            "submit",
            lambda *a, **k: submitted.append(a) or submit(*a, **k),
        ),
        w.sessions.transaction(),
    ):
        w.sessions.list_ids()
        with pytest.raises(GraphWriteOutsideUnit):
            w.storage.save()
        # A late unit is refused before it drains the I/O queue.
        with pytest.raises(RuntimeError), w.storage.unit_of_work():
            pass
        # add_nodes answers its write's failure as a failed result.
        result = w.storage.add_nodes([Node(id="x", type="Actor", name="X")], [])
    assert not result.success
    assert submitted == [] and "x" not in w.storage.nodes
    assert graph_rows(w) == rows


def test_callbacks_run_after_the_owners_commit_with_nothing_bound(world):
    """For a unit inside transaction() contexts and for a plain outermost
    owner: a callback's read uses its own connection, a nested after_commit
    runs at once, a graph write lands on its own, and no context checks out
    or commits again."""
    w = world()
    _, template_id, staged = _seed(w, staging=True)
    target = w.manager.create_session("target").id
    other = "7777-0000-0000-0001"
    w.sessions.save(Session(id=other).to_dict())
    seen = []
    logs = []

    def callback():
        log = logs[-1]
        seen.append(("marker", {conn: len(segments) for conn, segments in log.items()}))
        seen.append(("read", w.store.get(other) is not None))
        w.store.after_commit(lambda: seen.append("nested"))
        seen.append(("after nested",))
        seen.append(("bound", w.graph.binding().conn is not None))
        node = Node(id=f"cb-{uuid.uuid4().hex}", type="Actor", name="CB")
        seen.append(("written", w.storage.add_nodes([node], []).success))

    def register(*_args, **_kwargs):
        w.store._sessions.pop(other, None)
        w.store.after_commit(callback)

    def check(owner):
        seen.clear()
        with statement_log() as log:
            logs.append(log)
            owner()
        assert ("read", True) in seen and "nested" in seen
        assert seen[seen.index("nested") + 1] == ("after nested",)
        assert ("bound", False) in seen and ("written", True) in seen
        assert w.graph.binding().conn is None
        # After the owner's COMMIT, besides the graph write's (and its history
        # record's), only the read's own transaction ran: one setup, one
        # advisory lock, one record read.
        marker = seen[0][1]
        after = [
            statements
            for conn, segments in log.items()
            for statements in segments[marker.get(conn, 0) :]
            if statements
            and not any("graph_nodes" in s or "graph_history" in s for s in statements)
        ]
        assert len(after) == 1
        assert sum("pg_advisory_xact_lock" in s for s in after[0]) == 1
        assert any("session_records" in s for s in after[0])

    # A unit inside the session and template transaction() contexts.
    apply_op = w.manager._apply_op_sync

    def apply_and_register(*args, **kwargs):
        result = apply_op(*args, **kwargs)
        register()
        return result

    with patch.object(w.manager, "_apply_op_sync", apply_and_register):
        check(lambda: w.copy_unit(target, template_id, "copy-x"))
        # Reference insertion: its outermost transaction() owns it.
        check(
            lambda: templates.insert_template(
                w.service, w.manager, target, template_id, mode="reference"
            )
        )
    # The staged write path's outermost transaction().
    stage = w.manager.stage_graph_change

    def stage_and_register(*args, **kwargs):
        result = stage(*args, **kwargs)
        register()
        return result

    def staged_write():
        with bind_session(staged):
            assert w.service.update_node("b", {"name": "B2"})["success"]

    with patch.object(w.manager, "stage_graph_change", stage_and_register):
        check(staged_write)


@contextmanager
def commit_lost(world, landed=False):
    """Every session-store owner's COMMIT in the block loses its connection,
    after committing when ``landed``; the caller cannot tell which."""
    commit = psycopg.Connection.commit

    def lost(conn):
        if conn is not world.graph.binding().conn:
            return commit(conn)
        if landed:
            commit(conn)
        else:
            conn.rollback()
        raise psycopg.OperationalError("connection lost during COMMIT")

    with patch.object(psycopg.Connection, "commit", lost):
        yield


def ops_published(world, session_id):
    return [
        event
        for sid, event in world.published
        if sid == session_id and event.get("type") == "op"
    ]


def test_a_lost_commit_publishes_no_op_and_schedules_no_embedding(world):
    w = world()
    _, template_id, staged = _seed(w, staging=True)
    target = w.manager.create_session("target").id
    scheduled = []
    w.service.session_gate._embed_in_background = scheduled.append
    w.published.clear()
    with commit_lost(w):
        result = templates.insert_template(
            w.service, w.manager, target, template_id, mode="reference"
        )
        # The staged write path raises a store failure as OSError, which the
        # routes answer as storage_error.
        with bind_session(staged), pytest.raises(OSError):
            w.service.update_node("b", {"name": "lost"})
    assert result["error"] == "storage_error"
    assert ops_published(w, target) == [] and ops_published(w, staged) == []
    assert scheduled == []


@pytest.mark.parametrize("path", ["reference", "staged"])
def test_a_rollback_after_a_persisted_op_evicts_the_session(world, path):
    w = world()
    _, template_id, staged = _seed(w, staging=True)
    session_id = (
        w.manager.create_session("target").id if path == "reference" else staged
    )
    before = w.store.get(session_id)
    committed = (before.state, before.seq)
    apply_op = w.manager._apply_op_sync
    stage = w.manager.stage_graph_change

    def persisted_then_failed(*args, **kwargs):
        (apply_op if path == "reference" else stage)(*args, **kwargs)
        raise OSError("after persist")

    name = "_apply_op_sync" if path == "reference" else "stage_graph_change"
    with lock_order.recording() as recorder:
        with patch.object(w.manager, name, persisted_then_failed):
            if path == "reference":
                templates.insert_template(
                    w.service, w.manager, session_id, template_id, mode="reference"
                )
            else:
                with bind_session(staged), pytest.raises(OSError):
                    w.service.update_node("b", {"name": "rolled back"})
        # The owner entered holding the store lock and not lock 1: the
        # eviction waits for the store lock's release.
        cached = w.store.get(session_id)
        with pytest.raises(OSError), w.graph.store_lock, w.sessions.transaction():
            w.sessions.save({**cached.to_dict(), "name": "never"})
            raise OSError("after save")
    assert recorder.violations == []
    fresh = w.store.get(session_id)
    assert fresh is not before and (fresh.state, fresh.seq) == committed
    w.manager._apply_op_sync(
        fresh, session_id, "c", {"op": "session_renamed", "name": "next"}
    )
    assert w.sessions.load(session_id)["name"] == "next"


def test_subscribers_and_the_embedding_job_read_committed_rows(world):
    w = world()
    _, _, staged = _seed(w, staging=True)
    reader = PostgresGraphPersistenceBackend(
        DSN, schema=w.graph.schema, scope=SCOPE, staged_sessions=True
    )
    seen = []

    def embed(session_id):
        seen.append(("layer", [e["entity_id"] for e in reader.load_layer(session_id)]))

    w.service.session_gate._embed_in_background = embed

    def subscriber(session_id, event):
        if event.get("type") == "op":
            with psycopg.connect(DSN) as conn:
                seq = conn.execute(
                    f"SELECT doc::json->>'seq' FROM \"{w.graph.schema}\".session_records"
                    " WHERE record_id = %s",
                    (session_id,),
                ).fetchone()[0]
            seen.append(("op", int(seq) == event["seq"]))

    w.published.clear()
    original = w.manager.bus.publish
    w.manager.bus.publish = lambda sid, event: (
        subscriber(sid, event),
        original(sid, event),
    )
    try:
        with bind_session(staged):
            assert w.service.update_node("d", {"name": "D staged"})["success"]
    finally:
        reader.close()
    assert ("op", True) in seen
    assert any(kind == "layer" and "d" in ids for kind, ids in seen)


def test_a_copy_whose_document_save_fails_leaves_no_record_entry_or_retirement(
    world, monkeypatch
):
    w = world()
    _, _, staged = _seed(w, staging=True)
    copy_id = "4343-4343-4343-4343"
    monkeypatch.setattr(w.store, "_new_id", lambda: copy_id)
    save = w.sessions.save

    def failing(doc):
        if doc["id"] == copy_id:
            raise SessionStoreError("injected")
        return save(doc)

    monkeypatch.setattr(w.sessions, "save", failing)
    with pytest.raises(SessionStoreError):
        w.manager.copy_session(staged)
    assert w.graph.staged_status(copy_id) == "none"
    assert w.graph.load_layer(copy_id) == []


# 11. Unknown commit outcome on creation ------------------------------------------


@pytest.mark.parametrize("landed", [False, True], ids=["lost", "landed"])
def test_a_creation_with_an_unknown_commit_leaves_all_or_nothing(
    world, monkeypatch, landed
):
    w = world()
    session_id = "4444-4444-4444-4444"
    monkeypatch.setattr(w.store, "_new_id", lambda: session_id)
    with pytest.raises(SessionStoreError), commit_lost(w, landed):
        w.manager.create_session("staged", "staged")
    status = w.graph.staged_status(session_id)
    document = w.sessions.load(session_id)
    if landed:
        assert status == "active" and document is not None
    else:
        assert status == "none" and document is None
    assert session_id not in w.store._sessions


# 13. Notify eviction -------------------------------------------------------------


def wait_for(condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("sessions_late", [False, True])
def test_peer_writes_evict_by_notification_and_never_reload_the_graph(
    world, sessions_late
):
    a, b = world(sessions_late=sessions_late), world(sessions_late=sessions_late)
    external = []
    deliver = a.graph._deliver
    a.graph._deliver = lambda change: (external.append(change), deliver(change))
    resyncs = []
    a.manager.bus.publish = lambda sid, event: resyncs.append((sid, event["type"]))
    saved = a.manager.create_session("shared")
    gone = a.manager.create_session("to delete")
    listed = a.store.list_meta()
    assert {m["id"] for m in listed} >= {saved.id, gone.id}

    # A save on B evicts A's copy; A's next get() reads B's write.
    peer = b.store.get(saved.id)
    peer.name = "from B"
    b.store.persist(peer)
    assert wait_for(lambda: saved.id not in a.store._sessions)
    assert (saved.id, "resync") in resyncs
    assert a.store.get(saved.id).name == "from B"
    # A delete on B of a version A cached evicts it; get() then answers None.
    b.store.get(gone.id)
    b.store.delete(gone.id)
    assert wait_for(lambda: gone.id not in a.store._sessions)
    assert a.store.get(gone.id) is None
    # Records A never cached still change its list.
    created = b.manager.create_session("new on B")
    assert wait_for(lambda: a.store._meta_cache is None)
    ids = {m["id"] for m in a.store.list_meta()}
    assert created.id in ids and gone.id not in ids
    # B does not evict on its own notification.
    assert created.id in b.store._sessions
    # A rolled-back write on B notifies nobody.
    a.store.get(saved.id)
    with pytest.raises(OSError), b.sessions.transaction():
        b.sessions.save({**b.store.get(saved.id).to_dict(), "name": "never"})
        raise OSError("rolled back")
    time.sleep(1.0)
    assert saved.id in a.store._sessions
    # An unparseable payload evicts every cached session, not the graph.
    a.store.list_meta()
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("SELECT pg_notify(%s, %s)", (a.graph._session_channel, "not json"))
    assert wait_for(lambda: not a.store._sessions and a.store._meta_cache is None)
    assert external == []
    # A listener reconnect evicts every cached session.
    a.store.get(saved.id)
    a.store.list_meta()
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
            " WHERE query LIKE 'LISTEN%%' AND pid <> pg_backend_pid()"
            " AND backend_type = 'client backend'"
            " AND pid IN (SELECT pid FROM pg_stat_activity WHERE query ILIKE %s)",
            (f"%{a.graph._session_channel}%",),
        )
    assert wait_for(lambda: not a.store._sessions and a.store._meta_cache is None)


# 14. Id taken under a lock wait; the insert assertion ----------------------------


def test_a_create_waiting_on_a_peers_insert_returns_it_under_repeatable_read(
    world, schema
):
    """B holds the session key and commits X while A's explicit-id create of
    X waits on it in its first locking statement; A returns B's session."""
    _, b = world(), world()
    session_id = "5555-0000-0000-0001"
    a_graph = PostgresGraphPersistenceBackend(
        DSN + " options='-c default_transaction_isolation=repeatable\\\\ read'",
        schema=schema,
        scope=SCOPE,
        session_store=True,
    )
    try:
        a_store = SessionStore(PostgresSessionPersistenceBackend(a_graph, "session"))
        holding = threading.Event()
        release = threading.Event()

        def peer():
            with b.sessions.transaction():
                b.sessions.checkout()
                holding.set()
                release.wait(10)
                b.sessions.save(Session(id=session_id, name="peer").to_dict())

        thread = threading.Thread(target=peer)
        thread.start()
        assert holding.wait(10)
        result = []
        creator = threading.Thread(
            target=lambda: result.append(a_store.get_or_create(session_id))
        )
        creator.start()
        time.sleep(0.5)
        release.set()
        thread.join(10)
        creator.join(10)
        session, created = result[0]
        assert created is False and session.name == "peer"
        assert a_store.get_or_create("5555-0000-0000-0002")[1] is True
    finally:
        a_graph.close()


def test_an_insert_without_the_session_key_is_refused(world):
    w = world()
    with w.sessions.transaction(), patch.object(w.graph, "take_session_keys"):
        w.sessions.checkout()
        w.graph.binding().keys.discard("session")
        with pytest.raises(SessionStoreError):
            w.sessions.save(Session(id="6666-0000-0000-0001").to_dict())
    assert w.sessions.load("6666-0000-0000-0001") is None


# Pool sizing ---------------------------------------------------------------------


def test_the_session_store_raises_the_default_pool_and_refuses_one(schema):
    graph = PostgresGraphPersistenceBackend(DSN, schema=schema, session_store=True)
    try:
        assert graph._pool.max_size == postgres_backend.DEFAULT_SESSION_STORE_POOL_SIZE
    finally:
        graph.close()
    with pytest.raises(ValueError):
        PostgresGraphPersistenceBackend(
            DSN, schema=schema, session_store=True, pool_size=1
        )
