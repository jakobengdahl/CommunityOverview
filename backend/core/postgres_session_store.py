"""Sessions and templates in the graph's PostgreSQL schema.

Part 1 of docs/design/session-template-postgres-store.md: the
``SessionPersistenceBackend`` protocol over the ``session_records`` table that
the graph backend's boot migration creates when it is constructed with
``session_store=True``. Imported only by whoever selects it, so ``psycopg``
stays off the base import path.

The session backend and the template backend are two views of one table,
filtered by ``kind``. Both use the graph backend's pool, schema and scope, and
the two backends of one graph backend share one in-process lock (the *store
lock*) and one connection per thread: a nested ``transaction()`` on either
joins the connection the outermost one checked out.

Writes are conditional on ``row_version``, a value drawn from a sequence on
every insert and update, so a stale instance can neither overwrite a newer
row nor bring back one another instance deleted. ``SessionStore`` asks the
backend to ``remember`` the version of each document it caches; a version is
promoted only when the transaction that read or wrote it commits.
"""

from __future__ import annotations

import json
import logging
import threading
import weakref
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Set

import psycopg
from psycopg import sql

from backend.core.postgres_backend import (
    SCOPE_COLUMN,
    SCOPE_SETTING,
    SESSION_RECORD_SEQUENCE,
    PostgresGraphPersistenceBackend,
)
from backend.core.session_store import (
    OpError,
    Session,
    SessionIdTaken,
    SessionStoreError,
    SessionWriteConflict,
    is_valid_session_id,
)

logger = logging.getLogger(__name__)

KIND_SESSION = "session"
KIND_TEMPLATE = "template"
KINDS = (KIND_SESSION, KIND_TEMPLATE)

RECORDS_TABLE = "session_records"

# The exclusive lock of one scope and kind, two-argument form (int4, int4),
# beside the graph's SAVE_LOCK_KEY and MERGE_LOCK_KEY. The second half is
# hashtext(schema:scope:kind); a collision between two scopes only makes them
# wait for each other.
SESSION_LOCK_KEY = 1_872_015_735

# Transaction outcomes reported to ``on_transaction_end``.
COMMITTED = "committed"
ROLLED_BACK = "rolled_back"
UNKNOWN = "unknown"

# A pending ``remembered`` change that drops the entry on commit.
_FORGET = object()


@dataclass
class _TxState:
    """One backend's part of the thread's open transaction."""

    # Record id -> the version a load read or a save returned (None: absent).
    loaded: Dict[str, Optional[int]] = field(default_factory=dict)
    # Session id -> the remembered version to promote on commit, or _FORGET.
    pending: Dict[str, Any] = field(default_factory=dict)
    # Ids ``remember`` was called for, reported when the pending change is
    # discarded so SessionStore can evict the cache fill.
    remembered: Set[str] = field(default_factory=set)
    saved: Set[str] = field(default_factory=set)
    written: Set[str] = field(default_factory=set)


class _Binding:
    """The thread's connection while a ``transaction()`` is open on it."""

    def __init__(self) -> None:
        self.conn: Optional[psycopg.Connection] = None
        self.keys: Set[str] = set()
        # A statement failed, so the database transaction is aborted: every
        # later statement raises and the owner rolls back.
        self.failed = False
        self.states: Dict["PostgresSessionPersistenceBackend", _TxState] = {}


class _SharedStore:
    """What the session and template backends of one graph backend share."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._local = threading.local()

    def binding(self) -> _Binding:
        binding = getattr(self._local, "binding", None)
        if binding is None:
            binding = self._local.binding = _Binding()
        return binding


_shared: "weakref.WeakKeyDictionary[PostgresGraphPersistenceBackend, _SharedStore]" = (
    weakref.WeakKeyDictionary()
)
_shared_lock = threading.Lock()


def _shared_for(graph: PostgresGraphPersistenceBackend) -> _SharedStore:
    with _shared_lock:
        shared = _shared.get(graph)
        if shared is None:
            shared = _shared[graph] = _SharedStore()
        return shared


def _encode(document: Dict[str, Any]) -> str:
    # The file backend's encoder, so the stored text equals the file's bytes.
    return json.dumps(document, indent=2, ensure_ascii=False)


class PostgresSessionPersistenceBackend:
    """Sessions (``kind="session"``) or templates (``kind="template"``) as
    rows of the graph schema's ``session_records`` table."""

    def __init__(self, graph_backend: PostgresGraphPersistenceBackend, kind: str):
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}, not {kind!r}")
        if not graph_backend._session_store:
            raise RuntimeError(
                "the graph backend was constructed without session_store; its "
                "schema holds no session tables"
            )
        graph_backend._ensure_schema()
        self.kind = kind
        self._graph = graph_backend
        self._scope = graph_backend._scope
        self._shared = _shared_for(graph_backend)
        self._table = graph_backend._table(RECORDS_TABLE)
        # A regclass literal passed as a parameter, quoted as the graph
        # backend quotes its revision sequence, so the schema reaches the
        # server as data.
        self._sequence = ".".join(
            '"' + name.replace('"', '""') + '"'
            for name in (graph_backend.schema, SESSION_RECORD_SEQUENCE)
        )
        # Session id -> row_version of the document SessionStore caches.
        # Read and written only under the store lock.
        self._remembered: Dict[str, int] = {}
        # Set by SessionStore: ``(outcome, remembered, saved, written)`` after
        # an outermost transaction that did not commit, with the store lock
        # released.
        self.on_transaction_end: Optional[
            Callable[[str, Set[str], Set[str], Set[str]], None]
        ] = None

    # -- transactions ----------------------------------------------------------

    def _lock_name(self, kind: str) -> str:
        return f"{self._graph.schema}:{self._scope or ''}:{kind}"

    def _take_keys(self, binding: _Binding) -> None:
        # A template transaction takes the session key first, so every
        # transaction that can insert a row of the scope holds the session key.
        wanted = [KIND_SESSION] if self.kind == KIND_SESSION else list(KINDS)
        for kind in wanted:
            if kind not in binding.keys:
                self._execute(
                    binding,
                    "SELECT pg_advisory_xact_lock(%s, hashtext(%s))",
                    (SESSION_LOCK_KEY, self._lock_name(kind)),
                )
                binding.keys.add(kind)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Exclusive per scope and kind, across instances; reentrant in a
        thread, and joined by the other kind's backend on the same thread."""
        shared = self._shared
        shared.lock.acquire()
        binding = shared.binding()
        if binding.conn is not None:
            try:
                self._take_keys(binding)
                yield
            finally:
                shared.lock.release()
            return
        outcome = ROLLED_BACK
        reports = []
        try:
            try:
                binding.conn = self._graph._pool.getconn()
            except psycopg.Error as exc:
                raise SessionStoreError(f"session store unavailable: {exc}") from exc
            # Stated, not inherited: each statement must read what was
            # committed when it started (SessionIdTaken, the conflict checks).
            self._execute(binding, "SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            if self._scope is not None:
                self._execute(
                    binding,
                    "SELECT set_config(%s, %s, true)",
                    (SCOPE_SETTING, self._scope),
                )
            self._take_keys(binding)
            yield
            if binding.failed:
                raise SessionStoreError("session store transaction rolled back")
            try:
                binding.conn.commit()
            except Exception as exc:
                outcome = UNKNOWN
                raise SessionStoreError(
                    f"session store commit outcome unknown: {exc}"
                ) from exc
            outcome = COMMITTED
        finally:
            conn = binding.conn
            if conn is not None and outcome != COMMITTED and not conn.closed:
                self._rollback(binding)
            for backend, state in binding.states.items():
                report = backend._finish(state, outcome)
                if report is not None:
                    reports.append((backend, report))
            binding.conn = None
            binding.keys = set()
            binding.failed = False
            binding.states = {}
            if conn is not None:
                self._graph._pool.putconn(conn)
            shared.lock.release()
            for backend, report in reports:
                backend._report(outcome, report)

    def _rollback(self, binding: _Binding) -> None:
        try:
            binding.conn.rollback()
        except Exception:
            logger.debug("session store rollback failed", exc_info=True)

    def _finish(self, state: _TxState, outcome: str):
        if outcome == COMMITTED:
            for record_id, version in state.pending.items():
                if version is _FORGET:
                    self._remembered.pop(record_id, None)
                else:
                    self._remembered[record_id] = version
            return None
        if not (state.remembered or state.written):
            return None
        return (set(state.remembered), set(state.saved), set(state.written))

    def _report(self, outcome: str, report) -> None:
        if self.on_transaction_end is None:
            return
        try:
            self.on_transaction_end(outcome, *report)
        except Exception:
            logger.exception("session store transaction listener failed")

    def _state(self) -> _TxState:
        binding = self._shared.binding()
        state = binding.states.get(self)
        if state is None:
            state = binding.states[self] = _TxState()
        return state

    def _execute(self, binding: _Binding, query, params=()):
        if binding.failed:
            raise SessionStoreError("session store transaction is aborted")
        try:
            return binding.conn.execute(query, params)
        except psycopg.Error as exc:
            binding.failed = True
            raise SessionStoreError(f"session store statement failed: {exc}") from exc

    def _run(self, query: sql.Composable, params=()):
        return self._execute(self._shared.binding(), query, params)

    # -- remembered versions ---------------------------------------------------

    def _entry(self, state: _TxState, record_id: str):
        """The remembered version (pending first), or None."""
        if record_id in state.pending:
            version = state.pending[record_id]
            return None if version is _FORGET else version
        return self._remembered.get(record_id)

    def _base_version(self, state: _TxState, record_id: str) -> Optional[int]:
        version = self._entry(state, record_id)
        return version if version is not None else state.loaded.get(record_id)

    def remember(self, record_id: str) -> None:
        """Keep the version this transaction loaded or saved for ``record_id``,
        once it commits, as the base of later writes of the cached document."""
        with self._shared.lock:
            if self._shared.binding().conn is None:
                return
            state = self._state()
            version = state.loaded.get(record_id)
            if version is not None:
                state.pending[record_id] = version
                state.remembered.add(record_id)

    def forget(self, record_id: str) -> None:
        """Drop the remembered version, committed and pending (eviction)."""
        with self._shared.lock:
            self._remembered.pop(record_id, None)
            if self._shared.binding().conn is not None:
                state = self._state()
                state.pending.pop(record_id, None)
                state.remembered.discard(record_id)

    def remembers(self, record_id: str) -> bool:
        with self._shared.lock:
            if self._shared.binding().conn is not None:
                return self._entry(self._state(), record_id) is not None
            return record_id in self._remembered

    # -- the protocol ----------------------------------------------------------

    def _where(self) -> sql.Composed:
        return sql.SQL("kind = %s AND {} IS NOT DISTINCT FROM %s").format(
            sql.Identifier(SCOPE_COLUMN)
        )

    def _check_id(self, record_id: str) -> str:
        if not is_valid_session_id(record_id):
            raise OpError(f"invalid session id: {record_id!r}")
        return record_id

    def load(self, session_id: str) -> Optional[Dict[str, Any]]:
        self._check_id(session_id)
        with self.transaction():
            row = self._run(
                sql.SQL(
                    "SELECT doc, row_version FROM {} WHERE record_id = %s AND {}"
                ).format(self._table, self._where()),
                (session_id, self.kind, self._scope),
            ).fetchone()
            self._state().loaded[session_id] = row[1] if row else None
            return json.loads(row[0]) if row else None

    def save(self, session: Dict[str, Any]) -> None:
        record_id = self._check_id(session["id"])
        doc = _encode(session)
        meta = (
            json.dumps(Session.from_dict(session).meta(), ensure_ascii=False)
            if self.kind == KIND_SESSION
            else None
        )
        with self.transaction():
            state = self._state()
            base = self._base_version(state, record_id)
            if base is not None:
                row = self._run(
                    sql.SQL(
                        "UPDATE {} SET doc = %s, meta = %s,"
                        " row_version = nextval(%s::regclass), updated_at = now()"
                        " WHERE record_id = %s AND {} AND row_version = %s"
                        " RETURNING row_version"
                    ).format(self._table, self._where()),
                    (
                        doc,
                        meta,
                        self._sequence,
                        record_id,
                        self.kind,
                        self._scope,
                        base,
                    ),
                ).fetchone()
                if row is None:
                    raise SessionWriteConflict(
                        f"{self.kind} {record_id} changed since it was read"
                    )
            else:
                row = self._run(
                    sql.SQL(
                        "INSERT INTO {} (record_id, kind, doc, meta, row_version, {})"
                        " VALUES (%s, %s, %s, %s, nextval(%s::regclass), %s)"
                        " ON CONFLICT (scope_key, record_id) DO NOTHING"
                        " RETURNING row_version"
                    ).format(self._table, sql.Identifier(SCOPE_COLUMN)),
                    (record_id, self.kind, doc, meta, self._sequence, self._scope),
                ).fetchone()
                if row is None:
                    holder = self._run(
                        sql.SQL(
                            "SELECT kind FROM {} WHERE record_id = %s"
                            " AND {} IS NOT DISTINCT FROM %s"
                        ).format(self._table, sql.Identifier(SCOPE_COLUMN)),
                        (record_id, self._scope),
                    ).fetchone()
                    raise SessionIdTaken(record_id, holder[0] if holder else None)
            version = row[0]
            state.loaded[record_id] = version
            # Only a cached session's entry follows its saves; any other save
            # leaves no version behind once the transaction ends.
            if self._entry(state, record_id) is not None:
                state.pending[record_id] = version
            state.saved.add(record_id)
            state.written.add(record_id)

    def delete(self, session_id: str) -> None:
        self._check_id(session_id)
        with self.transaction():
            state = self._state()
            base = self._base_version(state, session_id)
            if base is None:
                present = self._run(
                    sql.SQL("SELECT 1 FROM {} WHERE record_id = %s AND {}").format(
                        self._table, self._where()
                    ),
                    (session_id, self.kind, self._scope),
                ).fetchone()
                if present is None:
                    return
                raise SessionWriteConflict(
                    f"{self.kind} {session_id} exists at a version never read"
                )
            deleted = self._run(
                sql.SQL(
                    "DELETE FROM {} WHERE record_id = %s AND {} AND row_version = %s"
                ).format(self._table, self._where()),
                (session_id, self.kind, self._scope, base),
            ).rowcount
            if not deleted:
                raise SessionWriteConflict(
                    f"{self.kind} {session_id} changed since it was read"
                )
            state.loaded[session_id] = None
            if self._entry(state, session_id) is not None:
                state.pending[session_id] = _FORGET
            state.written.add(session_id)

    def list_ids(self) -> List[str]:
        with self.transaction():
            rows = self._run(
                sql.SQL("SELECT record_id FROM {} WHERE {} ORDER BY record_id").format(
                    self._table, self._where()
                ),
                (self.kind, self._scope),
            ).fetchall()
        return [row[0] for row in rows]

    def list_meta(self) -> List[Dict[str, Any]]:
        with self.transaction():
            rows = self._run(
                sql.SQL("SELECT meta FROM {} WHERE {} AND meta IS NOT NULL").format(
                    self._table, self._where()
                ),
                (self.kind, self._scope),
            ).fetchall()
        metas = [json.loads(row[0]) for row in rows]
        metas.sort(key=lambda m: m.get("updated_at") or "", reverse=True)
        return metas
