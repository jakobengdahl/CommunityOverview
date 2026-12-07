"""Sessions and templates in the graph's PostgreSQL schema.

Part 1 of docs/design/session-template-postgres-store.md: the
``SessionPersistenceBackend`` protocol over the ``session_records`` table that
the graph backend's boot migration creates when it is constructed with
``session_store=True``. Imported only by whoever selects it, so ``psycopg``
stays off the base import path.

The session backend and the template backend are two views of one table,
filtered by ``kind``. Both use the graph backend's pool, schema and scope, and
the two backends of one graph backend share its store lock and its per-thread
binding (docs/design/session-template-postgres-store-locking.md): a
``transaction()`` checks out nothing until its first statement, which binds
one connection that every nested transaction and layer call on the thread then
joins, and only its owner commits. A ``unit_of_work()`` must be entered before
any statement binds: it checks out the connection itself and refuses to start
once one is bound.

Writes are conditional on ``row_version``, a value drawn from a sequence on
every insert and update, so a stale instance can neither overwrite a newer
row nor bring back one another instance deleted. ``SessionStore`` asks the
backend to ``remember`` the version of each document it caches; a version is
promoted only when the transaction that read or wrote it commits.

With ``fencing=True`` the backend also checks ownership epochs
(``check_epoch``): integers, one row per session in ``session_owner_epochs``
holding the highest epoch that has written it. A write under a lower epoch is
rejected; one under an equal or higher epoch raises the fence in the same
transaction as the write.
"""

from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Set

import psycopg
from psycopg import sql

from backend.core import lock_order
from backend.core.postgres_backend import (
    COMMITTED,
    EVIDENCE_CONNECT_TIMEOUT_SECONDS,
    ROLLED_BACK,
    SCOPE_COLUMN,
    SESSION_EPOCH_TABLE,
    SESSION_LOCK_KEY,
    SESSION_RECORD_SEQUENCE,
    UNKNOWN,
    PostgresGraphPersistenceBackend,
    StoreBinding,
)
from backend.core.session_store import (
    OpError,
    Session,
    SessionEpochRejected,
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

__all__ = [
    "COMMITTED",
    "ROLLED_BACK",
    "SESSION_LOCK_KEY",
    "UNKNOWN",
    "PostgresSessionPersistenceBackend",
    "record_meta",
]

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
    # Record id -> the version its first save in the transaction was
    # conditioned on (None: inserted), for an unknown outcome's evidence.
    bases: Dict[str, Optional[int]] = field(default_factory=dict)


def _encode(document: Dict[str, Any]) -> str:
    # The file backend's encoder, so the stored text equals the file's bytes.
    return json.dumps(document, indent=2, ensure_ascii=False)


def record_meta(kind: str, document: Dict[str, Any]) -> Optional[str]:
    """The ``meta`` column of a record: a session's listing entry, else None."""
    if kind != KIND_SESSION:
        return None
    return json.dumps(Session.from_dict(document).meta(), ensure_ascii=False)


class PostgresSessionPersistenceBackend:
    """Sessions (``kind="session"``) or templates (``kind="template"``) as
    rows of the graph schema's ``session_records`` table."""

    def __init__(
        self,
        graph_backend: PostgresGraphPersistenceBackend,
        kind: str,
        *,
        fencing: bool = False,
    ):
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}, not {kind!r}")
        if not graph_backend._session_store:
            raise RuntimeError(
                "the graph backend was constructed without session_store; its "
                "schema holds no session tables"
            )
        # At construction, during boot: a joined call never reaches the
        # migration.
        graph_backend._ensure_schema()
        if fencing:
            graph_backend.ensure_session_epoch_table()
        self._fencing = fencing
        self.kind = kind
        self._graph = graph_backend
        self._scope = graph_backend._scope
        self._lock = graph_backend.store_lock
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
        # Set by SessionStore: the lock its ``on_transaction_end`` takes,
        # which is ordered before the store lock, so a report runs where the
        # thread holds it or no longer holds the store lock.
        self.report_lock: Optional[lock_order.OrderedRLock] = None
        # Set by SessionStore: a peer instance's write of ``record_id``
        # (``(record_id, row_version, deleted)``), and notifications lost.
        self.on_peer_change: Optional[Callable[[str, int, bool], None]] = None
        self.on_peers_unknown: Optional[Callable[[], None]] = None
        graph_backend.register_session_backend(kind, self)

    # -- transactions ----------------------------------------------------------

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Exclusive per scope and kind, across instances; reentrant in a
        thread, and joined by the other kind's backend on the same thread.
        Takes the store lock; the connection, the setup and the advisory keys
        come with the first statement."""
        with self._graph.store_transaction(self.kind):
            yield

    def checkout(self) -> None:
        """Check out and take the keys now, inside an open ``transaction()``:
        for a path that takes the shape library's lock before its first
        statement (lock 9 only after keys 4 and 5)."""
        try:
            self._graph.bound_connection()
        except psycopg.Error as exc:
            raise SessionStoreError(f"session store unavailable: {exc}") from exc

    def joins(self, layer_store: Any) -> bool:
        """Whether ``layer_store``'s writes commit and roll back with this
        store's transactions."""
        return (
            layer_store is self._graph
            and self._graph.capabilities().cross_store_transactions
        )

    def after_commit(
        self, callback: Callable[[], None], session_id: Optional[str] = None
    ) -> bool:
        return self._graph.after_commit(callback, session_id)

    def report_lock_held(self) -> bool:
        return self.report_lock is not None and self.report_lock.held_by_me()

    def _report(self, outcome: str, report) -> None:
        if self.on_transaction_end is None:
            return
        try:
            self.on_transaction_end(outcome, *report)
        except Exception:
            logger.exception("session store transaction listener failed")

    def _finish(self, state: "_TxState", outcome: str):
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

    def _state(self) -> _TxState:
        binding = self._graph.binding()
        state = binding.states.get(self)
        if state is None:
            state = binding.states[self] = _TxState()
        return state

    def _bound(self) -> StoreBinding:
        """The binding, its connection checked out (a statement follows)."""
        self.checkout()
        return self._graph.binding()

    def _execute(self, binding: StoreBinding, query, params=()):
        try:
            return self._graph._bound_execute(binding, query, params)
        except psycopg.Error as exc:
            raise SessionStoreError(f"session store statement failed: {exc}") from exc

    def _run(self, query: sql.Composable, params=()):
        return self._execute(self._bound(), query, params)

    def _notify(self, record_id: str, version: int, deleted: bool) -> None:
        binding = self._bound()
        try:
            self._graph.session_notify(
                binding.conn,
                {
                    "kind": self.kind,
                    "record_id": record_id,
                    "row_version": version,
                    "deleted": deleted,
                },
            )
        except psycopg.Error as exc:
            binding.rollback_only = f"session notify failed: {exc}"
            raise SessionStoreError(f"session store statement failed: {exc}") from exc

    def _insert(self, record_id: str, doc: str, meta: Optional[str]):
        """The one ``session_records`` INSERT, only under the scope's session
        key: it alone serializes every insert of the scope, of either kind."""
        binding = self._bound()
        if "session" not in binding.keys:
            recorder = lock_order.recorder()
            if recorder is not None:
                recorder.note("session_records INSERT without the session key")
            raise SessionStoreError(
                "a session_records INSERT without the scope's session key"
            )
        return self._execute(
            binding,
            sql.SQL(
                "INSERT INTO {} (record_id, kind, doc, meta, row_version, {})"
                " VALUES (%s, %s, %s, %s, nextval(%s::regclass), %s)"
                " ON CONFLICT (scope_key, record_id) DO NOTHING"
                " RETURNING row_version"
            ).format(self._table, sql.Identifier(SCOPE_COLUMN)),
            (record_id, self.kind, doc, meta, self._sequence, self._scope),
        ).fetchone()

    # -- notifications ---------------------------------------------------------

    def is_stale(self, record_id: str, version: int, deleted: bool) -> bool:
        """Whether a peer's write at ``version`` leaves the cached document
        behind: a save newer than it, or a delete at or after it."""
        with self._lock:
            remembered = self._remembered.get(record_id)
        if remembered is None:
            return False
        return remembered <= version if deleted else remembered < version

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
        with self._lock:
            if not self._graph.binding().open:
                return
            state = self._state()
            version = state.loaded.get(record_id)
            if version is not None:
                state.pending[record_id] = version
                state.remembered.add(record_id)

    def forget(self, record_id: str) -> None:
        """Drop the remembered version, committed and pending (eviction)."""
        with self._lock:
            self._remembered.pop(record_id, None)
            if self._graph.binding().open:
                state = self._state()
                state.pending.pop(record_id, None)
                state.remembered.discard(record_id)

    def remembers(self, record_id: str) -> bool:
        with self._lock:
            if self._graph.binding().open:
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
        meta = record_meta(self.kind, session)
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
                row = self._insert(record_id, doc, meta)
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
            self._notify(record_id, version, deleted=False)
            state.bases.setdefault(record_id, base)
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
            self._notify(session_id, base, deleted=True)
            state.loaded[session_id] = None
            if self._entry(state, session_id) is not None:
                state.pending[session_id] = _FORGET
            state.written.add(session_id)

    def check_epoch(self, session_id: str, epoch: Any) -> None:
        """Without ``fencing``, accept. Otherwise refuse ``epoch`` below the
        highest one that has written ``session_id``, and raise the fence to
        it, holding the fence row until the caller's transaction ends."""
        if not self._fencing:
            return
        with self.transaction():
            self._raise_fence(self._run, session_id, epoch)

    def check_epoch_in(self, session_id: str, epoch: Any, conn) -> None:
        """``check_epoch`` on ``conn``, a graph-store transaction the caller
        commits: a session merge's unit, which then holds the fence row."""
        if self._fencing:
            self._raise_fence(conn.execute, session_id, epoch)

    def _raise_fence(self, run, session_id: str, epoch: Any) -> None:
        self._check_id(session_id)
        if type(epoch) is not int:
            raise OpError(f"a fencing epoch is an integer, not {epoch!r}")
        table = self._graph._table(SESSION_EPOCH_TABLE)
        row = run(
            sql.SQL(
                "INSERT INTO {} AS f (record_id, epoch, {}) VALUES (%s, %s, %s)"
                " ON CONFLICT (scope_key, record_id) DO UPDATE"
                " SET epoch = EXCLUDED.epoch WHERE f.epoch <= EXCLUDED.epoch"
                " RETURNING epoch"
            ).format(table, sql.Identifier(SCOPE_COLUMN)),
            (session_id, epoch, self._scope),
        ).fetchone()
        if row is None:
            raise SessionEpochRejected(session_id, epoch)

    def read_evidence(self, record_ids: List[str]) -> Dict[str, Optional[int]]:
        """Each record's stored version, or None when absent, read by key
        without the advisory key, in one snapshot on a connection of its own:
        what a unit's unknown COMMIT is judged on."""
        found: Dict[str, Optional[int]] = {record_id: None for record_id in record_ids}
        graph = self._graph
        with graph._connection(timeout=EVIDENCE_CONNECT_TIMEOUT_SECONDS) as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                graph._bind_scope(conn)
                rows = conn.execute(
                    sql.SQL(
                        "SELECT record_id, row_version FROM {}"
                        " WHERE record_id = ANY(%s) AND {}"
                    ).format(self._table, self._where()),
                    (list(record_ids), self.kind, self._scope),
                ).fetchall()
        for record_id, version in rows:
            found[record_id] = version
        return found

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
