#!/usr/bin/env python3
"""Move a scope's sessions and templates between the files and PostgreSQL.

docs/design/session-template-postgres-store-migration.md (part 3a) and
docs/design/session-template-postgres-store-authority.md (part 3b). Run with
every instance of the scope stopped, after backing up both replicas (a copy of
``sessions_dir`` and a dump of the graph schema).

Without flags: migrate the files to the scope's ``session_records`` rows and
cut over (the rows are served). ``--export``: write the rows back to the
files and release the scope (the files are served). Both are idempotent and
resumable: re-run until exit 0.

Reads ``GRAPH_POSTGRES_DSN``, ``GRAPH_POSTGRES_SCHEMA`` and
``GRAPH_POSTGRES_SCOPE`` from the environment, never the DSN from argv.
Exit 0: done or nothing to do; 2: refused, nothing changed; 1: failed after a
write, re-run to resume.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.core import session_authority as sa  # noqa: E402
from backend.core.session_store import (  # noqa: E402
    FileSessionPersistenceBackend,
    Session,
    _session_files,
    is_valid_session_id,
)

BATCH_SIZE = 100
KIND_SESSION = "session"
KIND_TEMPLATE = "template"

Key = Tuple[str, str]  # (kind, record id)


class Refused(Exception):
    """Exit 2: the run changed nothing by this decision."""

    def __init__(self, remedy: str, detail: str = "") -> None:
        super().__init__(detail or remedy)
        self.remedy = remedy


class Failed(Exception):
    """Exit 1: a verify found a difference; re-run to resume."""


@dataclass(frozen=True)
class RowRecord:
    doc: str
    meta: Optional[str]


# -- the files --------------------------------------------------------------------


def _file_dirs(sessions_dir: Path) -> Dict[str, Path]:
    sessions, templates = sa.directories(sessions_dir)
    return {KIND_SESSION: sessions, KIND_TEMPLATE: templates}


def read_files(sessions_dir: Path) -> Dict[Key, bytes]:
    """Every record file, as ``_session_files`` enumerates them."""
    found: Dict[Key, bytes] = {}
    for kind, directory in _file_dirs(sessions_dir).items():
        if not directory.is_dir():
            continue
        for path in _session_files(directory):
            found[(kind, path.stem)] = path.read_bytes()
    return found


def _check_template(record_id: str, record: object) -> None:
    from backend.core.template_store import validate_template

    if not isinstance(record, dict) or record.get("id") != record_id:
        raise ValueError("record id differs from the file name")
    if record.get("deleted"):
        if (
            set(record) != {"id", "deleted", "revision"}
            or record["deleted"] is not True
            or type(record["revision"]) is not int
            or record["revision"] < 1
        ):
            raise ValueError("invalid tombstone")
        return
    if validate_template(record["document"])["template_id"] != record_id:
        raise ValueError("template_id differs from the file name")


def preflight(files: Dict[Key, bytes]) -> List[str]:
    """Problems that stop a migration, one per file; empty when it may run."""
    problems = []
    for (kind, record_id), data in sorted(files.items()):
        where = f"{kind} {record_id}"
        try:
            text = data.decode("utf-8")
            record = json.loads(text)
            if kind == KIND_SESSION:
                if not isinstance(record, dict) or record.get("id") != record_id:
                    raise ValueError("record id differs from the file name")
                # from_dict fills a missing timestamp with the clock, so the
                # meta written and the meta verified would differ.
                for field in ("created_at", "updated_at"):
                    if not record.get(field):
                        raise ValueError(f"no {field}")
                Session.from_dict(record).meta()
            else:
                _check_template(record_id, record)
        except Exception as exc:  # every failure is reported, not raised
            problems.append(f"{where}: {type(exc).__name__}: {exc}")
    sessions = {rid for kind, rid in files if kind == KIND_SESSION}
    for kind, record_id in sorted(files):
        if kind == KIND_TEMPLATE and record_id in sessions:
            problems.append(f"{record_id}: both a session and a template")
    return problems


def file_fingerprint(files: Dict[Key, bytes]) -> str:
    return sa.fingerprint((k, i, data) for (k, i), data in files.items())


def row_fingerprint(rows: Dict[Key, RowRecord]) -> str:
    return sa.fingerprint((k, i, r.doc.encode("utf-8")) for (k, i), r in rows.items())


# -- the database -----------------------------------------------------------------


class Database:
    """The scope's rows, through the graph backend's pool and binding."""

    def __init__(self, graph) -> None:
        self.graph = graph

    def tables_exist(self) -> bool:
        with self.graph._connection() as conn:
            return sa.session_tables_exist(conn, self.graph.schema)

    def transaction(self):
        return _Transaction(self.graph)


class _Transaction:
    """One transaction holding the scope's session and template keys."""

    def __init__(self, graph) -> None:
        self.graph = graph
        self._conn_cm = None
        self._tx_cm = None

    def __enter__(self):
        self._conn_cm = self.graph._connection()
        self.conn = self._conn_cm.__enter__()
        try:
            self._tx_cm = self.conn.transaction()
            self._tx_cm.__enter__()
            sa.begin(self.graph, self.conn, keys=("session", "template"))
        except BaseException:
            self._conn_cm.__exit__(*sys.exc_info())
            raise
        return self

    def __exit__(self, *exc):
        try:
            return self._tx_cm.__exit__(*exc)
        finally:
            self._conn_cm.__exit__(None, None, None)

    def state(self) -> Dict[str, dict]:
        return sa.read_state_rows(self.graph, self.conn)

    def write_state(self, key: str, doc: dict) -> None:
        sa.write_state_row(self.graph, self.conn, key, doc)

    def delete_state(self, key: str) -> None:
        sa.delete_state_row(self.graph, self.conn, key)

    def _scoped(self, query: str):
        from psycopg import sql

        from backend.core.postgres_backend import SCOPE_COLUMN

        return sql.SQL(query).format(
            table=self.graph._table("session_records"),
            scope=sql.Identifier(SCOPE_COLUMN),
        )

    def rows(self) -> Dict[Key, RowRecord]:
        found = self.conn.execute(
            self._scoped(
                "SELECT kind, record_id, doc, meta FROM {table}"
                " WHERE {scope} IS NOT DISTINCT FROM %s"
            ),
            (self.graph._scope,),
        ).fetchall()
        return {(k, i): RowRecord(doc, meta) for k, i, doc, meta in found}

    def delete_row(self, key: Key) -> None:
        self.conn.execute(
            self._scoped(
                "DELETE FROM {table} WHERE kind = %s AND record_id = %s"
                " AND {scope} IS NOT DISTINCT FROM %s"
            ),
            (key[0], key[1], self.graph._scope),
        )

    def upsert_row(self, key: Key, doc: str, meta: Optional[str]) -> None:
        from backend.core.postgres_backend import SESSION_RECORD_SEQUENCE

        sequence = ".".join(
            '"' + name.replace('"', '""') + '"'
            for name in (self.graph.schema, SESSION_RECORD_SEQUENCE)
        )
        self.conn.execute(
            self._scoped(
                "INSERT INTO {table} (record_id, kind, doc, meta, row_version,"
                " {scope}) VALUES (%s, %s, %s, %s, nextval(%s::regclass), %s)"
                " ON CONFLICT (scope_key, record_id) DO UPDATE SET"
                " doc = EXCLUDED.doc, meta = EXCLUDED.meta,"
                " row_version = nextval(%s::regclass), updated_at = now()"
            ),
            (key[1], key[0], doc, meta, sequence, self.graph._scope, sequence),
        )


def _meta(kind: str, doc: str) -> Optional[str]:
    from backend.core.postgres_session_store import record_meta

    return record_meta(kind, json.loads(doc))


# -- the run ----------------------------------------------------------------------


@dataclass
class Context:
    sessions_dir: Path
    digest: str
    db: Database
    backends: Dict[str, FileSessionPersistenceBackend]
    out: object = sys.stdout

    def say(self, message: str) -> None:
        print(message, file=self.out)

    def markers(self) -> Tuple[str, str]:
        return tuple(
            sa.classify(d, self.digest)[0] for d in sa.directories(self.sessions_dir)
        )

    def check_markers(self) -> None:
        state = sa.ScopeState(markers=self.markers())
        if state.damaged:
            raise Refused(sa.REMEDY_DAMAGED)
        if state.foreign:
            raise Refused(sa.REMEDY_FOREIGN)


def _verify(ctx: Context, tx: _Transaction, expected: str) -> Dict[Key, RowRecord]:
    """Re-read both replicas; the same records, bytes and meta, at
    ``expected``. Raises Failed."""
    files = read_files(ctx.sessions_dir)
    rows = tx.rows()
    if set(files) != set(rows):
        raise Failed("the files and the rows hold different records")
    for key, data in files.items():
        if rows[key].doc.encode("utf-8") != data:
            raise Failed(f"{key[0]} {key[1]}: row differs from its file")
        if rows[key].meta != _meta(key[0], rows[key].doc):
            raise Failed(f"{key[0]} {key[1]}: meta differs from its doc")
    if not file_fingerprint(files) == row_fingerprint(rows) == expected:
        raise Failed("the replicas changed during the run")
    return rows


def migrate(ctx: Context) -> int:
    files = read_files(ctx.sessions_dir)
    problems = preflight(files)
    if problems:
        for problem in problems:
            ctx.say(f"preflight: {problem}")
        raise Refused("preflight", "files that cannot be migrated")
    f = file_fingerprint(files)

    with ctx.db.transaction() as tx:
        state = tx.state()
        authority = state.get(sa.AUTHORITY_KEY)
        migration = state.get(sa.MIGRATION_KEY)
        m = (migration or {}).get("state")
        rows = tx.rows()
        r = row_fingerprint(rows)
        b = migration["fingerprint"] if m == sa.SYNCED else sa.EMPTY_FINGERPRINT
        if m in (sa.TO_ROWS, sa.TO_FILES):
            b = migration["base"]
        markers = sa.ScopeState(markers=ctx.markers())
        if authority is not None and m != sa.SYNCED:
            raise Refused(sa.REMEDY_BACKUPS, "authority without a sync point")
        if m == sa.TO_FILES:
            raise Refused(sa.REMEDY_EXPORT, "an export was interrupted")
        if authority is not None:
            if not markers.k2:
                if f not in (r, b):
                    raise Refused(sa.REMEDY_BACKUPS, "files changed since cut-over")
                sa.write_missing_markers(ctx.sessions_dir, ctx.digest)
                ctx.say("markers restored")
            ctx.say("already cut over; --export returns the scope to files")
            return 0
        if m == sa.SYNCED and markers.k:
            if r == f:
                raise Refused(sa.REMEDY_EXPORT, "an export left its markers")
            raise Refused(sa.REMEDY_BACKUPS, "a marked directory copy was restored")
        if m == sa.TO_ROWS:
            base = b
        elif r in (b, f):
            base = b
        else:
            raise Refused(sa.REMEDY_BACKUPS, "the rows changed since the last sync")
        deletes = sorted(k for k in rows if k not in files)
        writes = sorted(
            k for k in files if k not in rows or rows[k].doc.encode("utf-8") != files[k]
        )
        total = len(deletes) + len(writes)
        tx.write_state(
            sa.MIGRATION_KEY,
            _progress(sa.TO_ROWS, base, f, 0, total),
        )

    done = 0
    if deletes:
        with ctx.db.transaction() as tx:
            for key in deletes:
                tx.delete_row(key)
            done += len(deletes)
            tx.write_state(
                sa.MIGRATION_KEY, _progress(sa.TO_ROWS, base, f, done, total)
            )
    for start in range(0, len(writes), BATCH_SIZE):
        batch = writes[start : start + BATCH_SIZE]
        with ctx.db.transaction() as tx:
            for key in batch:
                doc = files[key].decode("utf-8")
                tx.upsert_row(key, doc, _meta(key[0], doc))
            done += len(batch)
            tx.write_state(
                sa.MIGRATION_KEY, _progress(sa.TO_ROWS, base, f, done, total)
            )
        _after_batch()

    # Markers before the authority row can commit.
    sa.write_missing_markers(ctx.sessions_dir, ctx.digest)
    with ctx.db.transaction() as tx:
        _verify(ctx, tx, f)
        at = sa.now_iso()
        tx.write_state(
            sa.MIGRATION_KEY,
            {"state": sa.SYNCED, "fingerprint": f, "records": len(files), "at": at},
        )
        tx.write_state(
            sa.AUTHORITY_KEY,
            {"store": "postgres", "origin": "migration", "fingerprint": f, "at": at},
        )
    ctx.say(f"cut over: {len(files)} records; --export returns the scope to files")
    return 0


def _progress(state: str, base: str, target: str, done: int, total: int) -> dict:
    return {
        "state": state,
        "base": base,
        "target": target,
        "done": done,
        "total": total,
        "at": sa.now_iso(),
    }


def _after_batch() -> None:
    """A point between two committed batches (a test kills the run here)."""


def leave_without_cutover(ctx: Context) -> None:
    """With no authority row and ``to_rows``, remove the markers so the files,
    which stayed authoritative, are served. Leaves them if it cannot read."""
    try:
        with ctx.db.transaction() as tx:
            state = tx.state()
            if (
                sa.AUTHORITY_KEY not in state
                and (state.get(sa.MIGRATION_KEY) or {}).get("state") == sa.TO_ROWS
            ):
                sa.remove_markers(ctx.sessions_dir, ctx.digest)
    except Exception as exc:
        ctx.say(f"could not read the scope's state; markers left: {exc}")


def export(ctx: Context) -> int:
    files = read_files(ctx.sessions_dir)
    f = file_fingerprint(files)
    if not ctx.db.tables_exist():
        if f == sa.EMPTY_FINGERPRINT:
            sa.remove_markers(ctx.sessions_dir, ctx.digest)
            return 0
        # Decided as for empty tables (part 3a), markers included.
        if sa.ScopeState(markers=ctx.markers()).k:
            raise Refused(sa.REMEDY_BACKUPS, "a marked directory copy was restored")
        raise Refused(sa.REMEDY_MIGRATE, "the files are served")

    with ctx.db.transaction() as tx:
        state = tx.state()
        authority = state.get(sa.AUTHORITY_KEY)
        migration = state.get(sa.MIGRATION_KEY)
        m = (migration or {}).get("state")
        b = migration["fingerprint"] if m == sa.SYNCED else sa.EMPTY_FINGERPRINT
        if m in (sa.TO_ROWS, sa.TO_FILES):
            b = migration["base"]
        if authority is not None and m != sa.SYNCED:
            raise Refused(sa.REMEDY_BACKUPS, "authority without a sync point")
        if m == sa.TO_ROWS:
            raise Refused(sa.REMEDY_MIGRATE, "a migration was interrupted")
        if authority is not None:
            # Before the rows are read; a refusal below rolls it back.
            tx.delete_state(sa.AUTHORITY_KEY)
        rows = tx.rows()
        r = row_fingerprint(rows)
        if authority is None and m != sa.TO_FILES:
            if r == f:
                sa.remove_markers(ctx.sessions_dir, ctx.digest)
                ctx.say("the files are served and equal the rows")
                return 0
            if sa.ScopeState(markers=ctx.markers()).k:
                raise Refused(sa.REMEDY_BACKUPS, "a marked directory copy was restored")
            raise Refused(sa.REMEDY_MIGRATE, "the files are served")
        if authority is not None and f not in (b, r):
            raise Refused(sa.REMEDY_BACKUPS, "files changed while rows were served")
        tx.write_state(sa.MIGRATION_KEY, _progress(sa.TO_FILES, b, r, 0, len(rows)))

    backends = ctx.backends
    for key in sorted(rows):
        if files.get(key) != rows[key].doc.encode("utf-8"):
            backends[key[0]].save_text(key[1], rows[key].doc)
            _after_batch()
    for key in sorted(files):
        if key not in rows and is_valid_session_id(key[1]):
            backends[key[0]].remove(key[1])

    with ctx.db.transaction() as tx:
        _verify(ctx, tx, r)
        tx.write_state(
            sa.MIGRATION_KEY,
            {
                "state": sa.SYNCED,
                "fingerprint": r,
                "records": len(rows),
                "at": sa.now_iso(),
            },
        )
    sa.remove_markers(ctx.sessions_dir, ctx.digest)
    ctx.say(f"exported {len(rows)} records; the files are served")
    return 0


def run(graph, sessions_dir: Path, *, export_mode: bool, out=sys.stdout) -> int:
    """One run against ``graph`` (a PostgresGraphPersistenceBackend built with
    ``session_store=True``); the exit code."""
    sessions_dir = Path(sessions_dir)
    # Both directories' locks through the backends' own transaction(),
    # sessions_dir first, held to exit; their writes then nest inside it.
    backends = {
        kind: FileSessionPersistenceBackend(directory)
        for kind, directory in _file_dirs(sessions_dir).items()
    }
    ctx = Context(
        sessions_dir,
        sa.scope_digest(graph.schema, graph._scope),
        Database(graph),
        backends,
        out,
    )
    with (
        backends[KIND_SESSION].transaction(),
        backends[KIND_TEMPLATE].transaction(),
    ):
        try:
            ctx.check_markers()
        except Refused as exc:
            ctx.say(f"refused ({exc.remedy}): {exc}")
            return 2
        if not export_mode:
            # The tables only once the markers allow the run (part 3b, D7).
            graph._ensure_schema()
        try:
            return export(ctx) if export_mode else migrate(ctx)
        except Refused as exc:
            ctx.say(f"refused ({exc.remedy}): {exc}")
            code = 2
        except Failed as exc:
            ctx.say(f"failed, re-run to resume: {exc}")
            code = 1
        except Exception as exc:
            ctx.say(f"failed, re-run to resume: {type(exc).__name__}: {exc}")
            code = 1
        if not export_mode:
            leave_without_cutover(ctx)
        return code


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--sessions-dir", help="default: the server's sessions_dir")
    parser.add_argument(
        "--export",
        action="store_true",
        help="write the rows back to the files and release the scope",
    )
    args = parser.parse_args(argv)

    from backend.api_host.config import AppConfig

    config = AppConfig()
    dsn = (os.environ.get("GRAPH_POSTGRES_DSN") or "").strip()
    if not dsn:
        print("GRAPH_POSTGRES_DSN is unset", file=sys.stderr)
        return 2
    scope = config.graph_postgres_scope
    if scope is not None and not scope.strip():
        print("GRAPH_POSTGRES_SCOPE is set but empty", file=sys.stderr)
        return 2
    sessions_dir = Path(args.sessions_dir or config.resolve_sessions_dir())

    from backend.core.postgres_backend import PostgresGraphPersistenceBackend

    graph = PostgresGraphPersistenceBackend(
        dsn,
        schema=config.graph_postgres_schema,
        scope=scope,
        session_store=True,
    )
    try:
        return run(graph, sessions_dir, export_mode=args.export)
    finally:
        graph.close()


if __name__ == "__main__":
    sys.exit(main())
