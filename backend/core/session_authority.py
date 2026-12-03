"""Which store serves a scope's sessions and templates, decided at boot.

docs/design/session-template-postgres-store-authority.md (part 3b) and
docs/design/session-template-postgres-store-migration.md (part 3a). The
``authority`` row in ``session_store_state`` says PostgreSQL serves the scope;
the marker files ``.session-authority`` in ``sessions_dir`` and its
``templates`` directory say so to what never asks the database. The guard
reads both, with the ``migration`` row, before any session backend exists,
and refuses an instance whose ``SESSION_BACKEND`` does not match the scope's
state, naming what the operator runs next. The migration script uses the
same marker helpers and fingerprints.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, Optional, Tuple

from backend.core.session_store import (
    _fsync_directory,
    _session_files,
    directory_lock,
)

logger = logging.getLogger(__name__)

MARKER_NAME = ".session-authority"
TEMPLATES_SUBDIR = "templates"
STATE_TABLE = "session_store_state"
AUTHORITY_KEY = "authority"
MIGRATION_KEY = "migration"

# Marker states, per directory.
ABSENT = "absent"
OURS = "ours"
FOREIGN = "foreign"
DAMAGED = "damaged"

# migration row states
SYNCED = "synced"
TO_ROWS = "to_rows"
TO_FILES = "to_files"

# What a refusal asks the operator to do.
REMEDY_EXPORT = "export"
REMEDY_MIGRATE = "migrate"
REMEDY_BACKUPS = "backups"
REMEDY_FOREIGN = "foreign_marker"
REMEDY_DAMAGED = "damaged_marker"
REMEDY_POSTGRES_SETTINGS = "postgres_settings"

# What a boot that is not refused does.
BOOT_FILES = "boot_files"
BOOT_ROWS = "boot_rows"
RESTORE_MARKERS = "restore_markers"
CLAIM = "claim"

_REMEDY_TEXT = {
    REMEDY_EXPORT: (
        "run scripts/migrate_sessions_to_postgres.py --export with every "
        "instance of the scope stopped"
    ),
    REMEDY_MIGRATE: (
        "run scripts/migrate_sessions_to_postgres.py with every instance of the "
        "scope stopped"
    ),
    REMEDY_BACKUPS: (
        "a replica changed outside the migration script; restore the one to "
        "drop from the backup taken before the last migration or export, then "
        "run the script again"
    ),
    REMEDY_FOREIGN: (
        "the marker belongs to another scope: run --export under that scope's "
        "settings, or correct this scope's SESSIONS_DIR"
    ),
    REMEDY_DAMAGED: (
        "the marker is not one this build wrote; inspect it, remove it by "
        "hand, and boot again"
    ),
    REMEDY_POSTGRES_SETTINGS: (
        "the directory belongs to a PostgreSQL session store; boot or run the "
        "migration script with that graph's settings"
    ),
}


class PersistenceConfigurationError(RuntimeError):
    """The configured backend cannot be built, and the message says why.

    Raised at boot rather than on the first write. A graph server that starts
    and only then discovers it has nowhere to persist has already accepted
    requests it cannot honour. Re-exported by ``backend.api_host.persistence``.
    """


class SessionAuthorityRefused(PersistenceConfigurationError):
    """The scope's state does not allow this boot or script run. ``rule`` is
    the guard table's row, ``remedy`` what the operator runs next."""

    def __init__(self, rule: str, remedy: str, detail: str = "") -> None:
        message = f"session store refused ({rule}): {_REMEDY_TEXT[remedy]}"
        if detail:
            message += f" [{detail}]"
        super().__init__(message)
        self.rule = rule
        self.remedy = remedy


# -- digest, fingerprints -------------------------------------------------------


def scope_digest(schema: str, scope: Optional[str]) -> str:
    """sha256(schema, NUL, scope_key) in hex; ``scope_key`` is '' unscoped."""
    return hashlib.sha256(
        schema.encode("utf-8") + b"\x00" + (scope or "").encode("utf-8")
    ).hexdigest()


def fingerprint(entries: Iterable[Tuple[str, str, bytes]]) -> str:
    """Part 3a's fingerprint over ``(kind, id, bytes)`` records."""
    listed = sorted(
        [kind, record_id, hashlib.sha256(data).hexdigest()]
        for kind, record_id, data in entries
    )
    return hashlib.sha256(
        json.dumps(listed, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


EMPTY_FINGERPRINT = fingerprint(())


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# -- the markers ----------------------------------------------------------------


def directories(sessions_dir: str | Path) -> Tuple[Path, Path]:
    sessions_dir = Path(sessions_dir)
    return sessions_dir, sessions_dir / TEMPLATES_SUBDIR


def read_marker(directory: Path) -> Tuple[str, Optional[str]]:
    """``(ABSENT, None)``, ``(DAMAGED, None)``, or ``(OURS, digest)`` for a
    well-formed marker; ``classify`` tells ours from foreign."""
    path = directory / MARKER_NAME
    if not os.path.lexists(path):
        return ABSENT, None
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return DAMAGED, None
    if (
        not isinstance(data, dict)
        or set(data) != {"store", "scope_digest"}
        or data["store"] != "postgres"
        or not isinstance(data["scope_digest"], str)
        or len(data["scope_digest"]) != 64
        or any(c not in "0123456789abcdef" for c in data["scope_digest"])
    ):
        return DAMAGED, None
    return OURS, data["scope_digest"]


def classify(directory: Path, digest: str) -> Tuple[str, Optional[str]]:
    """The marker's state for the scope whose digest is ``digest``, and the
    digest it carries."""
    state, found = read_marker(directory)
    if state == OURS and found != digest:
        return FOREIGN, found
    return state, found


def write_marker(directory: Path, digest: str) -> None:
    """Write this scope's marker through the file backend's temp-file
    sequence; the caller holds the directory's lock."""
    payload = json.dumps(
        {"store": "postgres", "scope_digest": digest}, separators=(",", ":")
    ).encode("utf-8")
    fd, temp = tempfile.mkstemp(prefix="session_", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, directory / MARKER_NAME)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise
    _fsync_directory(directory)


def remove_marker(directory: Path, digest: str) -> bool:
    """Remove the marker if it is this scope's; whether one was removed."""
    if classify(directory, digest)[0] != OURS:
        return False
    os.unlink(directory / MARKER_NAME)
    _fsync_directory(directory)
    return True


def write_missing_markers(sessions_dir: str | Path, digest: str) -> bool:
    """Write each absent marker; whether any was written. The caller has
    checked neither directory holds a foreign or damaged one."""
    wrote = False
    for directory in directories(sessions_dir):
        if classify(directory, digest)[0] == ABSENT:
            write_marker(directory, digest)
            wrote = True
    return wrote


def remove_markers(sessions_dir: str | Path, digest: str) -> None:
    for directory in directories(sessions_dir):
        remove_marker(directory, digest)


@contextmanager
def hold_directories(sessions_dir: str | Path) -> Iterator[None]:
    """Both ``.sessions.lock``: ``sessions_dir`` first, then ``templates``,
    the one order the guard and the scripts take them in."""
    with ExitStack() as stack:
        for directory in directories(sessions_dir):
            stack.enter_context(directory_lock(directory))
        yield


def has_files(sessions_dir: str | Path) -> bool:
    return any(d.is_dir() and _session_files(d) for d in directories(sessions_dir))


# -- the decision -----------------------------------------------------------------


@dataclass(frozen=True)
class ScopeState:
    """What the guard observed. ``markers``: the two directories' states."""

    markers: Tuple[str, str] = (ABSENT, ABSENT)
    files: bool = False
    authority: Optional[Dict[str, Any]] = None
    migration: Optional[Dict[str, Any]] = None
    rows: bool = False

    @property
    def damaged(self) -> bool:
        return DAMAGED in self.markers

    @property
    def foreign(self) -> bool:
        return FOREIGN in self.markers or self.damaged

    @property
    def k(self) -> bool:
        return not self.foreign and OURS in self.markers

    @property
    def k2(self) -> bool:
        return self.markers == (OURS, OURS)

    @property
    def m_state(self) -> Optional[str]:
        return (self.migration or {}).get("state")


@dataclass(frozen=True)
class Decision:
    rule: str
    action: Optional[str] = None
    remedy: Optional[str] = None

    def raise_if_refused(self, detail: str = "") -> None:
        if self.remedy is not None:
            raise SessionAuthorityRefused(self.rule, self.remedy, detail)


def _refuse(rule: str, remedy: str) -> Decision:
    return Decision(rule, remedy=remedy)


def decide_file_graph(state: ScopeState) -> Decision:
    """``GRAPH_BACKEND=file``: no database, so a well-formed marker cannot be
    judged ours or foreign."""
    if state.damaged:
        return _refuse("file-graph-damaged", REMEDY_DAMAGED)
    if any(m != ABSENT for m in state.markers):
        return _refuse("file-graph-marker", REMEDY_POSTGRES_SETTINGS)
    return Decision("file-graph-ok", BOOT_FILES)


def decide_file(state: ScopeState) -> Decision:
    """``SESSION_BACKEND=file`` on a PostgreSQL graph."""
    m = state.m_state
    if state.damaged:
        return _refuse("damaged", REMEDY_DAMAGED)
    if state.foreign:
        return _refuse("foreign", REMEDY_FOREIGN)
    if state.authority is not None and m != SYNCED:
        return _refuse("authority-unsynced", REMEDY_BACKUPS)
    if state.authority is not None:
        return _refuse("served-rows", REMEDY_EXPORT)
    if m == TO_FILES:
        return _refuse("export-interrupted", REMEDY_EXPORT)
    if m == SYNCED and state.k:
        return _refuse("export-markers-left", REMEDY_EXPORT)
    if m == TO_ROWS and state.k:
        return _refuse("migration-in-step-4", REMEDY_MIGRATE)
    if m is None and state.k:
        return _refuse("claim-interrupted", REMEDY_EXPORT)
    return Decision("files", BOOT_FILES)


def decide_postgres(state: ScopeState) -> Decision:
    """``SESSION_BACKEND=postgres``."""
    m = state.m_state
    if state.damaged:
        return _refuse("damaged", REMEDY_DAMAGED)
    if state.foreign:
        return _refuse("foreign", REMEDY_FOREIGN)
    if state.authority is not None and m != SYNCED:
        return _refuse("authority-unsynced", REMEDY_BACKUPS)
    if state.authority is not None and state.k2:
        return Decision("rows", BOOT_ROWS)
    if state.authority is not None and not state.files:
        return Decision("rows-restore-markers", RESTORE_MARKERS)
    if state.authority is not None:
        return _refuse("rows-unmarked-files", REMEDY_MIGRATE)
    if m == TO_FILES:
        return _refuse("export-interrupted", REMEDY_EXPORT)
    if m == SYNCED and state.k:
        return _refuse("export-markers-left", REMEDY_EXPORT)
    if m == TO_ROWS:
        return _refuse("migration-unfinished", REMEDY_MIGRATE)
    if state.files or state.rows or state.migration is not None:
        return _refuse("not-migrated", REMEDY_MIGRATE)
    return Decision("claim", CLAIM)


# -- the database side ------------------------------------------------------------


def session_tables_exist(conn, schema: str) -> bool:
    found = conn.execute(
        "SELECT count(*) FROM pg_class c JOIN pg_namespace n"
        " ON n.oid = c.relnamespace"
        " WHERE n.nspname = %s AND c.relname = ANY(%s) AND c.relkind = 'r'",
        (schema, ["session_records", STATE_TABLE]),
    ).fetchone()[0]
    return found == 2


def begin(graph, conn, *, keys: Tuple[str, ...]) -> None:
    """Part 2a's setup statements, then the scope's advisory keys in order."""
    from backend.core.postgres_backend import SESSION_LOCK_KEY

    conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
    graph._bind_scope(conn)
    for name in keys:
        conn.execute(
            "SELECT pg_advisory_xact_lock(%s, hashtext(%s))",
            (SESSION_LOCK_KEY, graph._lock_name(name)),
        )


def read_state_rows(graph, conn) -> Dict[str, Dict[str, Any]]:
    """The scope's ``authority`` and ``migration`` rows, by key."""
    from psycopg import sql

    from backend.core.postgres_backend import SCOPE_COLUMN

    rows = conn.execute(
        sql.SQL(
            "SELECT key, doc FROM {} WHERE key IN (%s, %s)"
            " AND {} IS NOT DISTINCT FROM %s"
        ).format(graph._table(STATE_TABLE), sql.Identifier(SCOPE_COLUMN)),
        (AUTHORITY_KEY, MIGRATION_KEY, graph._scope),
    ).fetchall()
    return {key: doc for key, doc in rows}


def write_state_row(
    graph, conn, key: str, doc: Dict[str, Any], *, replace: bool = True
) -> None:
    from psycopg import sql
    from psycopg.types.json import Jsonb

    from backend.core.postgres_backend import SCOPE_COLUMN

    statement = (
        "INSERT INTO {} (key, doc, {}) VALUES (%s, %s, %s)"
        " ON CONFLICT (scope_key, key) DO UPDATE SET doc = EXCLUDED.doc"
        if replace
        else "INSERT INTO {} (key, doc, {}) VALUES (%s, %s, %s)"
        " ON CONFLICT (scope_key, key) DO NOTHING"
    )
    conn.execute(
        sql.SQL(statement).format(
            graph._table(STATE_TABLE), sql.Identifier(SCOPE_COLUMN)
        ),
        (key, Jsonb(doc), graph._scope),
    )


def delete_state_row(graph, conn, key: str) -> None:
    from psycopg import sql

    from backend.core.postgres_backend import SCOPE_COLUMN

    conn.execute(
        sql.SQL("DELETE FROM {} WHERE key = %s AND {} IS NOT DISTINCT FROM %s").format(
            graph._table(STATE_TABLE), sql.Identifier(SCOPE_COLUMN)
        ),
        (key, graph._scope),
    )


def scope_has_rows(graph, conn) -> bool:
    from psycopg import sql

    from backend.core.postgres_backend import SCOPE_COLUMN

    return (
        conn.execute(
            sql.SQL("SELECT 1 FROM {} WHERE {} IS NOT DISTINCT FROM %s LIMIT 1").format(
                graph._table("session_records"), sql.Identifier(SCOPE_COLUMN)
            ),
            (graph._scope,),
        ).fetchone()
        is not None
    )


# -- the guard --------------------------------------------------------------------


@dataclass(frozen=True)
class GuardResult:
    rule: str
    session_backend: str
    origin: Optional[str] = None
    claimed: bool = False
    restored_markers: bool = False


def _markers(sessions_dir: Path, digest: Optional[str]) -> Tuple[str, str]:
    if digest is None:
        return tuple(read_marker(d)[0] for d in directories(sessions_dir))
    return tuple(classify(d, digest)[0] for d in directories(sessions_dir))


def check_session_authority(
    *,
    session_backend: str,
    sessions_dir: str | Path,
    graph_backend: Any = None,
) -> GuardResult:
    """Decide this boot for the scope, before any session backend exists.

    ``graph_backend`` is the PostgreSQL graph persistence backend, or None on
    a file graph. A ``postgres`` boot passes one constructed with
    ``session_store=True``. Raises ``SessionAuthorityRefused``.
    """
    sessions_dir = Path(sessions_dir)
    with hold_directories(sessions_dir):
        if graph_backend is None:
            state = ScopeState(
                markers=_markers(sessions_dir, None),
                files=has_files(sessions_dir),
            )
            decision = decide_file_graph(state)
            decision.raise_if_refused(_marker_detail(sessions_dir, None))
            return GuardResult(decision.rule, session_backend)
        digest = scope_digest(graph_backend.schema, graph_backend._scope)
        markers = _markers(sessions_dir, digest)
        files = has_files(sessions_dir)
        if session_backend != "postgres":
            with graph_backend._connection() as conn:
                with conn.transaction():
                    # A file boot takes no key and never creates the tables.
                    begin(graph_backend, conn, keys=())
                    if session_tables_exist(conn, graph_backend.schema):
                        found = read_state_rows(graph_backend, conn)
                        rows = scope_has_rows(graph_backend, conn)
                    else:
                        found, rows = {}, False
            state = ScopeState(
                markers, files, found.get(AUTHORITY_KEY), found.get(MIGRATION_KEY), rows
            )
            decision = decide_file(state)
            decision.raise_if_refused(_marker_detail(sessions_dir, digest))
            return GuardResult(decision.rule, session_backend)

        graph_backend._ensure_schema()
        with graph_backend._connection() as conn:
            with conn.transaction():
                begin(graph_backend, conn, keys=("session",))
                found = read_state_rows(graph_backend, conn)
                state = ScopeState(
                    markers,
                    files,
                    found.get(AUTHORITY_KEY),
                    found.get(MIGRATION_KEY),
                    scope_has_rows(graph_backend, conn),
                )
                decision = decide_postgres(state)
                decision.raise_if_refused(_marker_detail(sessions_dir, digest))
                if decision.action == RESTORE_MARKERS:
                    write_missing_markers(sessions_dir, digest)
                    return GuardResult(
                        decision.rule,
                        session_backend,
                        origin=state.authority.get("origin"),
                        restored_markers=True,
                    )
                if decision.action == CLAIM:
                    write_missing_markers(sessions_dir, digest)
                    at = now_iso()
                    write_state_row(
                        graph_backend,
                        conn,
                        AUTHORITY_KEY,
                        {
                            "store": "postgres",
                            "origin": "fresh",
                            "fingerprint": EMPTY_FINGERPRINT,
                            "at": at,
                        },
                        replace=False,
                    )
                    write_state_row(
                        graph_backend,
                        conn,
                        MIGRATION_KEY,
                        {
                            "state": SYNCED,
                            "fingerprint": EMPTY_FINGERPRINT,
                            "records": 0,
                            "at": at,
                        },
                        replace=False,
                    )
                    return GuardResult(
                        decision.rule, session_backend, origin="fresh", claimed=True
                    )
                return GuardResult(
                    decision.rule,
                    session_backend,
                    origin=state.authority.get("origin"),
                )


def _marker_detail(sessions_dir: Path, digest: Optional[str]) -> str:
    """The marker paths and, for a foreign one, both digests."""
    parts = []
    for directory in directories(sessions_dir):
        state, found = (
            read_marker(directory) if digest is None else classify(directory, digest)
        )
        if state == ABSENT:
            continue
        part = f"{directory / MARKER_NAME}: {state}"
        if state == FOREIGN or (digest is None and found):
            part += f", marker scope_digest {found}"
            if digest is not None:
                part += f", this scope's {digest}"
        parts.append(part)
    return "; ".join(parts)
