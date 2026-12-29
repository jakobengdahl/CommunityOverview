"""Mutation history for the PostgreSQL graph backend.

The counterpart of the file backend's NDJSON sidecar (`history_store.py`):
the same records, built by the same `event_to_history_record`, appended to a
`graph_history` table in the graph's schema and read back newest-first by the
same three queries. See docs/PERSISTENCE_BACKENDS.md, *Vectors and history*.

The table is shared by every instance on the store, so each instance records
only its own writes. A peer's write reaches this instance as an
`external-change` event, and the peer has already recorded it.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import psycopg
from psycopg import sql

from .actor_attribution import replace_attribution, validate_erasure
from .history_store import event_to_history_record
from .postgres_backend import (
    MIGRATION_LOCK_KEY,
    PostgresGraphPersistenceBackend,
    _PostgresLayerErasure,
)
from .storage_backends import dumps_storable

if TYPE_CHECKING:
    from .events.models import Event

logger = logging.getLogger(__name__)

HISTORY_TABLE = "graph_history"

# `scope_key` is the scope as a plain, indexable value: the instance's scope,
# or '' for none (an empty scope is refused by the backend, so '' names only
# the unscoped rows). History belongs to exactly the scope that wrote it.
_HISTORY_COLUMNS = (
    "seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
    " occurred_at timestamptz NOT NULL,"
    " entity_kind text NOT NULL,"
    " entity_id text NOT NULL,"
    " record jsonb NOT NULL,"
    " scope_id text,"
    " scope_key text GENERATED ALWAYS AS (COALESCE(scope_id, '')) STORED"
)

_HISTORY_INDEXES = (
    ("graph_history_scope_seq_idx", "(scope_key, seq)"),
    ("graph_history_entity_idx", "(scope_key, entity_id, entity_kind, seq)"),
)

# Must match storage.EXTERNAL_CHANGE_ORIGIN; not imported, since storage
# imports the backends.
_EXTERNAL_CHANGE_ORIGIN = "external-change"

# Appends between retention passes when nothing else gives an interval, as the
# file sidecar's unmeasured basis does.
_DEFAULT_RETENTION_BASIS = 2560

# Rows fetched per round trip while erasure streams a scope's history.
_ERASURE_BATCH = 500


def ensure_history_table(backend: PostgresGraphPersistenceBackend) -> bool:
    """Create the history table if missing; False when it is not usable, so
    the caller runs without history as before. Indexes are best effort."""
    backend._ensure_schema()
    try:
        with backend._connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_KEY,))
            backend._create_missing(conn, HISTORY_TABLE, _HISTORY_COLUMNS)
            usable = all(
                conn.execute(
                    backend._COLUMN_PRESENT, (backend.schema, HISTORY_TABLE, column)
                ).fetchone()
                for column in ("scope_id", "scope_key")
            )
    except (
        psycopg.errors.InsufficientPrivilege,
        psycopg.errors.ReadOnlySqlTransaction,
    ):
        usable = False
    if not usable:
        logger.warning(
            f"{backend.schema}.{HISTORY_TABLE} is missing, or lacks its scope "
            f"columns, and this role may not create it, so mutation history is "
            f"off; provision it as docs/PERSISTENCE_BACKENDS.md shows"
        )
        return False
    for name, columns in _HISTORY_INDEXES:
        if backend._index_state(None, name) != "missing":
            continue
        try:
            with backend._connection() as conn, conn.transaction():
                conn.execute(
                    sql.SQL("CREATE INDEX IF NOT EXISTS {} ON {} {}").format(
                        sql.Identifier(name),
                        backend._table(HISTORY_TABLE),
                        sql.SQL(columns),
                    )
                )
        except psycopg.Error:
            logger.warning(
                f"index {name} on {backend.schema}.{HISTORY_TABLE} is missing and "
                f"this role may not create it; history reads scan the table"
            )
    if backend._scope is not None:
        # Best effort, as for the other tables: a role that owns nothing gets
        # the application's predicate alone, and a warning.
        try:
            backend._try_provision_scope_isolation(HISTORY_TABLE)
        except Exception:
            pass
        if backend._scope_isolation_state(HISTORY_TABLE)[1]:
            logger.warning(
                f"{HISTORY_TABLE} in schema {backend.schema!r} has no row-level "
                f"security policy, so its scope is enforced by this "
                f"application alone and not by the server"
            )
    return True


class PostgresGraphHistoryStore:
    """Append-only mutation history in `<schema>.graph_history`.

    The public surface of `GraphHistoryStore`. Rows are this instance's scope
    only (no scope being one), and optional retention trims that scope's rows
    every `compaction_interval` appends.
    """

    def __init__(
        self,
        backend: PostgresGraphPersistenceBackend,
        *,
        max_events: Optional[int] = None,
        max_age_days: Optional[float] = None,
        compaction_interval: Optional[int] = None,
    ):
        self._backend = backend
        self._scope_key = backend._scope or ""
        self.max_events = max_events if max_events and max_events > 0 else None
        self.max_age_days = max_age_days if max_age_days and max_age_days > 0 else None
        if compaction_interval is not None:
            self._interval = max(1, compaction_interval)
        else:
            self._interval = max(1, (self.max_events or _DEFAULT_RETENTION_BASIS) // 10)
        self._appends_since_compaction = 0

    def close(self) -> None:
        """Nothing to release: connections belong to the backend's pool."""

    def append_event(self, event: "Event") -> None:
        origin = event.origin
        if origin is not None and origin.event_origin == _EXTERNAL_CHANGE_ORIGIN:
            return
        self.append_record(event_to_history_record(event))

    def append_record(self, record: Dict[str, Any]) -> None:
        backend = self._backend
        occurred_at = record.get("occurred_at")
        insert = sql.SQL(
            "INSERT INTO {} (occurred_at, entity_kind, entity_id, record, scope_id)"
            " VALUES (%s, %s, %s, %s, %s)"
        ).format(backend._table(HISTORY_TABLE))
        params = (
            _parse_occurred_at(occurred_at),
            str(record.get("entity_kind") or ""),
            str(record.get("entity_id") or ""),
            psycopg.types.json.Jsonb(record, dumps=dumps_storable),
            backend._scope,
        )
        with backend._connection() as conn, conn.transaction():
            backend._layer_transaction(conn)
            conn.execute(insert, params)
        if self.max_events is None and self.max_age_days is None:
            return
        self._appends_since_compaction += 1
        if self._appends_since_compaction >= self._interval:
            self.compact()

    def compact(self) -> None:
        """Trim this scope's rows to the retention caps now."""
        if self.max_events is None and self.max_age_days is None:
            return
        self._appends_since_compaction = 0
        backend = self._backend
        table = backend._table(HISTORY_TABLE)
        with backend._connection() as conn, conn.transaction():
            backend._layer_transaction(conn)
            if self.max_age_days is not None:
                cutoff = datetime.now(timezone.utc) - timedelta(days=self.max_age_days)
                conn.execute(
                    sql.SQL(
                        "DELETE FROM {} WHERE scope_key = %s AND occurred_at < %s"
                    ).format(table),
                    (self._scope_key, cutoff),
                )
            if self.max_events is not None:
                conn.execute(
                    sql.SQL(
                        "DELETE FROM {t} WHERE scope_key = %s AND seq <= ("
                        "SELECT seq FROM {t} WHERE scope_key = %s"
                        " ORDER BY seq DESC OFFSET %s LIMIT 1)"
                    ).format(t=table),
                    (self._scope_key, self._scope_key, self.max_events),
                )

    def get_recent(self, limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
        return self._page(sql.SQL(""), (), limit, offset)

    def get_entity_history(
        self,
        entity_id: str,
        kind: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        if kind is None:
            return self._page(
                sql.SQL(" AND entity_id = %s"), (entity_id,), limit, offset
            )
        return self._page(
            sql.SQL(" AND entity_id = %s AND entity_kind = %s"),
            (entity_id, kind),
            limit,
            offset,
        )

    def _page(
        self, where: sql.Composable, params: tuple, limit: int, offset: int
    ) -> List[Dict[str, Any]]:
        offset = max(0, offset)
        if limit <= 0:
            return []
        backend = self._backend
        with backend._connection() as conn, conn.transaction():
            backend._layer_transaction(conn)
            rows = conn.execute(
                sql.SQL(
                    "SELECT record FROM {} WHERE scope_key = %s{}"
                    " ORDER BY seq DESC LIMIT %s OFFSET %s"
                ).format(backend._table(HISTORY_TABLE), where),
                (self._scope_key, *params, limit, offset),
            ).fetchall()
        return [row[0] for row in rows]

    def erase_actor(self, actor_id: str, replacement_token: str) -> int:
        return erase_history_actor(self._backend, actor_id, replacement_token)


def erase_history_actor(
    backend: PostgresGraphPersistenceBackend,
    actor_id: str,
    replacement_token: str,
    *,
    dry_run: bool = False,
) -> int:
    """Rewrite attribution in this scope's history rows, in one transaction,
    as `GraphHistoryStore.erase_actor` does for the sidecar; the rows changed."""
    validate_erasure(actor_id, replacement_token)
    table = backend._table(HISTORY_TABLE)
    count = 0
    with backend._connection() as conn, conn.transaction():
        backend._layer_transaction(conn)
        # FOR UPDATE: a writer that was not stopped cannot change a row
        # between its read here and its rewrite below.
        rows = conn.execute(
            sql.SQL(
                "SELECT seq, record FROM {} WHERE scope_key = %s ORDER BY seq FOR UPDATE"
            ).format(table),
            (backend._scope or "",),
        )
        changed = []
        while True:
            batch = rows.fetchmany(_ERASURE_BATCH)
            if not batch:
                break
            for seq, record in batch:
                rewritten = replace_attribution(record, actor_id, replacement_token)
                if rewritten != record:
                    changed.append((seq, rewritten))
        update = sql.SQL("UPDATE {} SET record = %s WHERE seq = %s").format(table)
        for seq, rewritten in changed:
            conn.execute(
                update, (psycopg.types.json.Jsonb(rewritten, dumps=dumps_storable), seq)
            )
            count += 1
        if dry_run:
            raise psycopg.Rollback()
    return count


class PostgresHistoryErasure(_PostgresLayerErasure):
    """Actor erasure over graph_history for the operator CLI: the PostgreSQL
    counterpart of erasing the file backend's history sidecar."""

    _TABLE = HISTORY_TABLE

    def _update(self, actor_id: str, replacement_token: str, *, dry_run: bool) -> int:
        if dry_run and not actor_id:
            # Preflight: the rewrite's own statements, matching nothing, so a
            # missing privilege on any column they name fails here.
            backend = self._backend
            table = backend._table(HISTORY_TABLE)
            with backend._connection() as conn, conn.transaction():
                backend._layer_transaction(conn)
                conn.execute(
                    sql.SQL(
                        "SELECT seq, record FROM {} WHERE scope_key = %s AND false"
                        " ORDER BY seq FOR UPDATE"
                    ).format(table),
                    (backend._scope or "",),
                )
                conn.execute(
                    sql.SQL(
                        "UPDATE {} SET record = %s WHERE seq = %s AND false"
                    ).format(table),
                    (psycopg.types.json.Jsonb({}), 0),
                )
                raise psycopg.Rollback()
            return 0
        return erase_history_actor(
            self._backend, actor_id, replacement_token, dry_run=dry_run
        )


def _parse_occurred_at(value: Any) -> datetime:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            parsed = None
        if parsed is not None:
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


__all__ = [
    "HISTORY_TABLE",
    "PostgresGraphHistoryStore",
    "PostgresHistoryErasure",
    "ensure_history_table",
    "erase_history_actor",
]
