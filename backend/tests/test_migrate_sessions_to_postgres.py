# covers: scripts/migrate_sessions_to_postgres.py
"""The session migration and export: part 3a's tests 15-18 and part 3b's
script cases (docs/design/session-template-postgres-store-migration.md,
docs/design/session-template-postgres-store-authority.md).

Preflight and fingerprints run without a database; the runs against
PostgreSQL skip with the rest of the PostgreSQL suite when no server is
configured.
"""

from __future__ import annotations

import io
import json
import uuid

import pytest

from backend.core import session_authority as sa
from backend.core.session_store import FileSessionPersistenceBackend, Session
from backend.core.tests.test_template_store import document
from scripts import migrate_sessions_to_postgres as script

S1, S2, S3, S4, S5 = (f"1111-0000-0000-000{n}" for n in range(1, 6))
T1 = "2222-0000-0000-0001"


def write_session(sessions_dir, session_id, name="s"):
    session = Session(id=session_id, name=name).to_dict()
    FileSessionPersistenceBackend(sessions_dir).save(session)
    return session


def template_record(template_id):
    return {"id": template_id, "document": {**document(), "template_id": template_id}}


def write_template(sessions_dir, template_id, record=None):
    FileSessionPersistenceBackend(sessions_dir / "templates").save(
        record or template_record(template_id)
    )


# Preflight and fingerprints ----------------------------------------------------------


def test_preflight_lists_every_file_a_migration_cannot_take(tmp_path):
    write_session(tmp_path, S1)
    write_template(tmp_path, S1)
    (tmp_path / f"{S2}.json").write_bytes(b'{"id": "\xff"}')
    (tmp_path / f"{S3}.json").write_text(json.dumps({"id": S1}))
    write_template(tmp_path, T1, {"id": T1, "deleted": True, "revision": 0})
    no_created = Session(id=S4).to_dict()
    del no_created["created_at"]
    empty_updated = {**Session(id=S5).to_dict(), "updated_at": ""}
    for session in (no_created, empty_updated):
        (tmp_path / f"{session['id']}.json").write_text(json.dumps(session))
    problems = script.preflight(script.read_files(tmp_path))
    assert len(problems) == 6


def test_a_valid_directory_passes_preflight_with_a_tombstone(tmp_path):
    write_session(tmp_path, S1, "naïve \u0000")
    write_template(tmp_path, T1)
    write_template(tmp_path, S2, {"id": S2, "deleted": True, "revision": 3})
    assert script.preflight(script.read_files(tmp_path)) == []


def test_the_fingerprint_tells_a_session_from_a_template_with_the_same_bytes():
    data = b'{"id": "x"}'
    assert script.file_fingerprint({("session", S1): data}) != script.file_fingerprint(
        {("template", S1): data}
    )
    assert script.file_fingerprint({}) == sa.EMPTY_FINGERPRINT


# Against PostgreSQL ------------------------------------------------------------------

try:
    from backend.core.tests.test_persistence_contract_postgres import (
        DSN,
        _server_reachable,
        psycopg,
    )
except ImportError:  # psycopg is optional
    DSN, psycopg = "", None

    def _server_reachable():
        return False


requires_postgres = pytest.mark.skipif(
    not _server_reachable(), reason="no PostgreSQL server configured"
)


class Killed(BaseException):
    """A kill: no handler of the script runs."""


@pytest.fixture
def schema():
    name = f"co_mig_{uuid.uuid4().hex[:16]}"
    yield name
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')


@pytest.fixture
def graph(schema):
    from backend.core.postgres_backend import PostgresGraphPersistenceBackend

    made = []

    def build(scope=None, schema_name=None):
        backend = PostgresGraphPersistenceBackend(
            DSN, schema=schema_name or schema, scope=scope, session_store=True
        )
        made.append(backend)
        return backend

    yield build
    for backend in made:
        backend.close()


def run(graph, sessions_dir, export=False):
    return script.run(graph, sessions_dir, export_mode=export, out=io.StringIO())


def rows(schema, scope=""):
    with psycopg.connect(DSN) as conn:
        return {
            (kind, rid): (doc, version)
            for kind, rid, doc, version in conn.execute(
                f'SELECT kind, record_id, doc, row_version FROM "{schema}".session_records'
                " WHERE scope_key = %s",
                (scope,),
            )
        }


def state(schema, scope=""):
    with psycopg.connect(DSN) as conn:
        return dict(
            conn.execute(
                f'SELECT key, doc FROM "{schema}".session_store_state'
                " WHERE scope_key = %s",
                (scope,),
            ).fetchall()
        )


def markers(sessions_dir, schema, scope=None):
    digest = sa.scope_digest(schema, scope)
    return [sa.classify(d, digest)[0] for d in sa.directories(sessions_dir)]


def boot(graph, sessions_dir, backend):
    """The guard's rule, or the refusal's (rule, remedy)."""
    try:
        return sa.check_session_authority(
            session_backend=backend, sessions_dir=sessions_dir, graph_backend=graph
        ).rule
    except sa.SessionAuthorityRefused as refused:
        return (refused.rule, refused.remedy)


def files_of(sessions_dir):
    return script.read_files(sessions_dir)


def pg_backends(graph):
    from backend.core.postgres_session_store import PostgresSessionPersistenceBackend

    return (
        PostgresSessionPersistenceBackend(graph, "session"),
        PostgresSessionPersistenceBackend(graph, "template"),
    )


@requires_postgres
def test_15_migration_resumes_verifies_and_cuts_over(
    graph, tmp_path, schema, monkeypatch
):
    write_session(tmp_path, S1, "naïve \u0000 text")
    write_session(tmp_path, S2)
    write_template(tmp_path, T1, {"id": T1, "deleted": True, "revision": 2})
    monkeypatch.setattr(script, "BATCH_SIZE", 1)

    def kill():
        raise Killed

    monkeypatch.setattr(script, "_after_batch", kill)
    with pytest.raises(Killed):
        run(graph(), tmp_path)
    assert "authority" not in state(schema)
    assert markers(tmp_path, schema) == [sa.ABSENT, sa.ABSENT]
    assert boot(graph(), tmp_path, "file") == "files"

    monkeypatch.setattr(script, "_after_batch", lambda: None)
    assert run(graph(), tmp_path) == 0
    files = files_of(tmp_path)
    stored = rows(schema)
    assert {k: doc.encode("utf-8") for k, (doc, _) in stored.items()} == files
    f = script.file_fingerprint(files)
    assert state(schema)["migration"]["fingerprint"] == f
    assert state(schema)["authority"]["origin"] == "migration"
    assert markers(tmp_path, schema) == [sa.OURS, sa.OURS]
    assert run(graph(), tmp_path) == 0
    assert rows(schema) == stored


@requires_postgres
def test_15_a_preflight_failure_writes_nothing(graph, tmp_path, schema):
    write_session(tmp_path, S1)
    write_template(tmp_path, S1)
    assert run(graph(), tmp_path) == 2
    assert rows(schema) == {} and state(schema) == {}


@requires_postgres
def test_15_a_failed_verify_leaves_no_authority_and_no_marker(
    graph, tmp_path, schema, monkeypatch
):
    write_session(tmp_path, S1)

    def differ(ctx, tx, expected):
        raise script.Failed("a row differs")

    monkeypatch.setattr(script, "_verify", differ)
    assert run(graph(), tmp_path) == 1
    assert "authority" not in state(schema)
    assert markers(tmp_path, schema) == [sa.ABSENT, sa.ABSENT]
    assert boot(graph(), tmp_path, "file") == "files"


@requires_postgres
def test_15_killed_after_the_markers_a_file_boot_names_the_migration(
    graph, tmp_path, schema, monkeypatch
):
    write_session(tmp_path, S1)
    verify = script._verify

    def killed(ctx, tx, expected):
        raise Killed

    monkeypatch.setattr(script, "_verify", killed)
    with pytest.raises(Killed):
        run(graph(), tmp_path)
    assert boot(graph(), tmp_path, "file") == ("migration-in-step-4", "migrate")
    monkeypatch.setattr(script, "_verify", verify)
    assert run(graph(), tmp_path) == 0
    assert boot(graph(), tmp_path, "postgres") == "rows"


@requires_postgres
def test_16_migrating_and_exporting_one_scope_leaves_the_others_alone(
    graph, tmp_path, schema
):
    for scope in ("b", None):
        directory = tmp_path / (scope or "unscoped")
        write_session(directory, S1, f"in {scope}")
        assert run(graph(scope), directory) == 0
    before = {scope: (rows(schema, scope), state(schema, scope)) for scope in ("b", "")}
    directory = tmp_path / "a"
    write_session(directory, S1, "in a")
    assert run(graph("a"), directory) == 0
    assert run(graph("a"), directory, export=True) == 0
    assert {s: (rows(schema, s), state(schema, s)) for s in ("b", "")} == before


@requires_postgres
def test_17_a_remigration_drops_deleted_records_and_keeps_tombstones(
    graph, tmp_path, schema
):
    write_session(tmp_path, S1)
    write_session(tmp_path, S2)
    write_template(tmp_path, T1)
    assert run(graph(), tmp_path) == 0
    assert run(graph(), tmp_path, export=True) == 0
    assert boot(graph(), tmp_path, "file") == "files"
    (tmp_path / f"{S1}.json").unlink()
    write_template(tmp_path, T1, {"id": T1, "deleted": True, "revision": 1})
    write_template(tmp_path, S1)
    assert run(graph(), tmp_path) == 0
    stored = rows(schema)
    assert set(stored) == {("session", S2), ("template", T1), ("template", S1)}
    assert json.loads(stored[("template", T1)][0])["deleted"] is True


@requires_postgres
def test_17_rows_changed_outside_the_scripts_refuse_a_migration(
    graph, tmp_path, schema
):
    write_session(tmp_path, S1)
    assert run(graph(), tmp_path) == 0
    assert run(graph(), tmp_path, export=True) == 0
    with psycopg.connect(DSN) as conn:
        conn.execute(f"UPDATE \"{schema}\".session_records SET doc = doc || ' '")
    before = rows(schema)
    assert run(graph(), tmp_path) == 2
    assert rows(schema) == before


@requires_postgres
def test_17_files_changed_while_rows_were_served_refuse_an_export(
    graph, tmp_path, schema
):
    write_session(tmp_path, S1)
    assert run(graph(), tmp_path) == 0
    write_session(tmp_path, S1, "written behind the cut-over")
    before = (files_of(tmp_path), rows(schema), state(schema))
    assert run(graph(), tmp_path, export=True) == 2
    assert (files_of(tmp_path), rows(schema), state(schema)) == before


@requires_postgres
def test_18_export_writes_the_served_rows_back_byte_for_byte(
    graph, tmp_path, schema, monkeypatch
):
    write_session(tmp_path, S1)
    write_session(tmp_path, S2)
    keep = {
        "shape-library/library.json": b'{"library": 1}',
        "user-preferences/u.json": b"{}",
        "conversation-taint/c.json": b"[]",
    }
    for name, data in keep.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(data)
    lock_bytes = (tmp_path / ".sessions.lock").read_bytes()
    assert run(graph(), tmp_path) == 0
    assert boot(graph(), tmp_path, "postgres") == "rows"

    served = graph()
    sessions, templates = pg_backends(served)
    updated = Session(id=S1, name="line\r\nbreak").to_dict()
    with sessions.transaction():
        sessions.load(S1)
        sessions.save(updated)
        sessions.load(S2)
        sessions.delete(S2)
        sessions.save(Session(id=S3, name="new").to_dict())
    templates.save(template_record(S2))

    def kill():
        raise Killed

    monkeypatch.setattr(script, "_after_batch", kill)
    with pytest.raises(Killed):
        run(graph(), tmp_path, export=True)
    monkeypatch.undo()
    assert boot(graph(), tmp_path, "file") == ("export-interrupted", "export")
    assert boot(graph(), tmp_path, "postgres") == ("export-interrupted", "export")
    assert run(graph(), tmp_path) == 2

    assert run(graph(), tmp_path, export=True) == 0
    stored = rows(schema)
    assert files_of(tmp_path) == {
        k: doc.encode("utf-8") for k, (doc, _) in stored.items()
    }
    assert set(stored) == {("session", S1), ("session", S3), ("template", S2)}
    assert {name: (tmp_path / name).read_bytes() for name in keep} == keep
    assert (tmp_path / ".sessions.lock").read_bytes() == lock_bytes
    assert "authority" not in state(schema)
    assert markers(tmp_path, schema) == [sa.ABSENT, sa.ABSENT]
    assert boot(graph(), tmp_path, "file") == "files"
    assert FileSessionPersistenceBackend(tmp_path).load(S1) == updated


@requires_postgres
def test_18_an_export_killed_after_its_verify_is_finished_by_a_rerun(
    graph, tmp_path, schema, monkeypatch
):
    write_session(tmp_path, S1)
    assert run(graph(), tmp_path) == 0

    def killed(*args):
        raise Killed

    monkeypatch.setattr(sa, "remove_markers", killed)
    with pytest.raises(Killed):
        run(graph(), tmp_path, export=True)
    monkeypatch.undo()
    assert state(schema)["migration"]["state"] == "synced"
    assert boot(graph(), tmp_path, "file") == ("export-markers-left", "export")
    assert boot(graph(), tmp_path, "postgres") == ("export-markers-left", "export")
    assert run(graph(), tmp_path) == 2
    assert "authority" not in state(schema)
    assert run(graph(), tmp_path, export=True) == 0
    assert markers(tmp_path, schema) == [sa.ABSENT, sa.ABSENT]


@requires_postgres
@pytest.mark.parametrize(
    "marked, remedy", [(False, sa.REMEDY_MIGRATE), (True, sa.REMEDY_BACKUPS)]
)
def test_18_export_without_session_tables_creates_nothing(
    graph, tmp_path, schema, monkeypatch, marked, remedy
):
    assert run(graph(), tmp_path, export=True) == 0
    write_session(tmp_path, S1)
    if marked:
        sa.write_marker(tmp_path, sa.scope_digest(schema, None))
    refused = []
    real_export = script.export

    def export(ctx):
        try:
            return real_export(ctx)
        except script.Refused as exc:
            refused.append(exc.remedy)
            raise

    monkeypatch.setattr(script, "export", export)
    assert run(graph(), tmp_path, export=True) == 2
    assert refused == [remedy]
    with psycopg.connect(DSN) as conn:
        assert conn.execute(
            "SELECT to_regclass(%s)", (f'"{schema}".session_records',)
        ).fetchone() == (None,)


@requires_postgres
def test_authority_without_a_sync_point_refuses_both_scripts(graph, tmp_path, schema):
    write_session(tmp_path, S1)
    assert run(graph(), tmp_path) == 0
    for migration in ({"state": "to_rows", "base": "b", "target": "t"}, None):
        with psycopg.connect(DSN) as conn:
            conn.execute(
                f'DELETE FROM "{schema}".session_store_state WHERE key = %s',
                ("migration",),
            )
            if migration is not None:
                conn.execute(
                    f'INSERT INTO "{schema}".session_store_state (key, doc)'
                    " VALUES ('migration', %s::jsonb)",
                    (json.dumps(migration),),
                )
        before = (
            files_of(tmp_path),
            rows(schema),
            state(schema),
            markers(tmp_path, schema),
        )
        assert run(graph(), tmp_path) == 2
        assert run(graph(), tmp_path, export=True) == 2
        after = (
            files_of(tmp_path),
            rows(schema),
            state(schema),
            markers(tmp_path, schema),
        )
        assert after == before


@requires_postgres
def test_a_foreign_marker_refuses_the_migration_before_any_table(
    graph, tmp_path, schema
):
    write_session(tmp_path, S1)
    sa.write_marker(tmp_path, sa.scope_digest("elsewhere", "a"))
    assert run(graph(), tmp_path) == 2
    with psycopg.connect(DSN) as conn:
        assert conn.execute(
            "SELECT to_regclass(%s)", (f'"{schema}".session_records',)
        ).fetchone() == (None,)


@requires_postgres
def test_lost_markers_are_restored_by_the_migration_when_files_equal_the_rows(
    graph, tmp_path, schema
):
    write_session(tmp_path, S1)
    assert run(graph(), tmp_path) == 0
    (tmp_path / sa.MARKER_NAME).unlink()
    assert boot(graph(), tmp_path, "postgres") == ("rows-unmarked-files", "migrate")
    assert run(graph(), tmp_path) == 0
    assert markers(tmp_path, schema) == [sa.OURS, sa.OURS]
    assert boot(graph(), tmp_path, "postgres") == "rows"
