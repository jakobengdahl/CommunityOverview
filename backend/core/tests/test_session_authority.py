# covers: backend/core/session_authority.py
"""The session authority markers and boot guard: tests 23, 24 and 26 of
docs/design/session-template-postgres-store-authority.md.

The decision tables run without a database; the boots against PostgreSQL
skip with the rest of the PostgreSQL suite when no server is configured.
"""

from __future__ import annotations

import json
import os
import threading
import uuid

import pytest

from backend.core import session_authority as sa
from backend.core.session_authority import (
    ABSENT,
    DAMAGED,
    FOREIGN,
    OURS,
    ScopeState,
    SessionAuthorityRefused,
    check_session_authority,
    decide_file,
    decide_file_graph,
    decide_postgres,
)
from backend.core.session_store import FileSessionPersistenceBackend

A = {"store": "postgres", "origin": "migration", "fingerprint": "f", "at": "t"}
SYNCED = {"state": "synced", "fingerprint": "f", "records": 1, "at": "t"}
TO_ROWS = {"state": "to_rows", "base": "b", "target": "f", "done": 0, "total": 1}
TO_FILES = {"state": "to_files", "base": "b", "target": "f", "done": 0, "total": 1}
K2 = (OURS, OURS)
K1 = (OURS, ABSENT)
NONE = (ABSENT, ABSENT)


def state(markers=NONE, files=False, authority=None, migration=None, rows=False):
    return ScopeState(markers, files, authority, migration, rows)


# Test 23: every row of the three tables, in first-match order -----------------


@pytest.mark.parametrize(
    "observed, rule, outcome",
    [
        (state((DAMAGED, ABSENT)), "file-graph-damaged", "damaged_marker"),
        (state((OURS, DAMAGED)), "file-graph-damaged", "damaged_marker"),
        (state(K1), "file-graph-marker", "postgres_settings"),
        (state(files=True), "file-graph-ok", "boot_files"),
    ],
)
def test_file_graph_table(observed, rule, outcome):
    decision = decide_file_graph(observed)
    assert (decision.rule, decision.remedy or decision.action) == (rule, outcome)


@pytest.mark.parametrize(
    "observed, rule, outcome",
    [
        (
            state((FOREIGN, DAMAGED), authority=A, migration=SYNCED),
            "damaged",
            "damaged_marker",
        ),
        (state((FOREIGN, OURS)), "foreign", "foreign_marker"),
        (state(K2, authority=A, migration=TO_FILES), "authority-unsynced", "backups"),
        (state(K2, authority=A), "authority-unsynced", "backups"),
        (state(K2, authority=A, migration=SYNCED), "served-rows", "export"),
        (state(authority=A, migration=SYNCED), "served-rows", "export"),
        (state(K1, migration=TO_FILES), "export-interrupted", "export"),
        (state(migration=TO_FILES), "export-interrupted", "export"),
        (state(K1, migration=SYNCED), "export-markers-left", "export"),
        (state(K1, migration=TO_ROWS), "migration-in-step-4", "migrate"),
        (state((ABSENT, OURS)), "claim-interrupted", "export"),
        (state(files=True, rows=True), "files", "boot_files"),
        (state(files=True, migration=SYNCED), "files", "boot_files"),
        (state(files=True, migration=TO_ROWS), "files", "boot_files"),
    ],
)
def test_file_backend_table(observed, rule, outcome):
    decision = decide_file(observed)
    assert (decision.rule, decision.remedy or decision.action) == (rule, outcome)


@pytest.mark.parametrize(
    "observed, rule, outcome",
    [
        (state((DAMAGED, FOREIGN)), "damaged", "damaged_marker"),
        (
            state((OURS, FOREIGN), authority=A, migration=SYNCED),
            "foreign",
            "foreign_marker",
        ),
        (state(K2, authority=A, migration=TO_ROWS), "authority-unsynced", "backups"),
        (state(K2, files=True, authority=A, migration=SYNCED), "rows", "boot_rows"),
        (
            state(K1, authority=A, migration=SYNCED),
            "rows-restore-markers",
            "restore_markers",
        ),
        (
            state(K1, files=True, authority=A, migration=SYNCED),
            "rows-unmarked-files",
            "migrate",
        ),
        (state(K2, migration=TO_FILES), "export-interrupted", "export"),
        (state(K1, migration=SYNCED), "export-markers-left", "export"),
        (state(migration=TO_ROWS), "migration-unfinished", "migrate"),
        (state(K1, migration=TO_ROWS), "migration-unfinished", "migrate"),
        (state(files=True), "not-migrated", "migrate"),
        (state(rows=True), "not-migrated", "migrate"),
        (state(migration=SYNCED), "not-migrated", "migrate"),
        (state(), "claim", "claim"),
        (state(K1), "claim", "claim"),
    ],
)
def test_postgres_backend_table(observed, rule, outcome):
    decision = decide_postgres(observed)
    assert (decision.rule, decision.remedy or decision.action) == (rule, outcome)


def test_a_foreign_marker_refuses_every_state_that_would_otherwise_boot():
    for decide, booting in (
        (decide_file, state(files=True)),
        (decide_postgres, state(K2, authority=A, migration=SYNCED)),
        (decide_postgres, state()),
    ):
        foreign = ScopeState(
            (FOREIGN, booting.markers[1]),
            booting.files,
            booting.authority,
            booting.migration,
            booting.rows,
        )
        assert decide(booting).remedy is None
        assert decide(foreign).remedy == "foreign_marker"


# Test 24: the markers -------------------------------------------------------------


def test_a_written_marker_holds_exactly_the_store_and_the_scope_digest(tmp_path):
    digest = sa.scope_digest("public", "a")
    sa.write_marker(tmp_path, digest)
    data = json.loads((tmp_path / sa.MARKER_NAME).read_bytes())
    assert data == {"store": "postgres", "scope_digest": digest}
    assert sa.classify(tmp_path, digest) == (OURS, digest)
    other = sa.scope_digest("public", "b")
    assert sa.classify(tmp_path, other) == (FOREIGN, digest)
    assert not sa.remove_marker(tmp_path, other)
    assert sa.remove_marker(tmp_path, digest)
    assert sa.classify(tmp_path, digest) == (ABSENT, None)


def test_scopes_unscoped_and_schema_case_give_distinct_digests():
    digests = {
        sa.scope_digest("public", "a"),
        sa.scope_digest("public", "b"),
        sa.scope_digest("public", None),
        sa.scope_digest("Public", "a"),
    }
    assert len(digests) == 4
    assert sa.scope_digest("public", None) == sa.scope_digest("public", "")


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b'{"store": "postgres"}',
        b'{"store": "file", "scope_digest": "' + b"0" * 64 + b'"}',
        b'{"store": "postgres", "scope_digest": "' + b"0" * 64 + b'", "x": 1}',
        b'{"store": "postgres", "scope_digest": "XYZ"}',
        b"\xff\xfe",
    ],
)
def test_a_marker_this_build_did_not_write_is_damaged(tmp_path, content):
    (tmp_path / sa.MARKER_NAME).write_bytes(content)
    assert sa.classify(tmp_path, sa.scope_digest("public", None))[0] == DAMAGED
    assert not sa.remove_marker(tmp_path, sa.scope_digest("public", None))


def test_a_marker_temp_file_left_by_a_crash_is_no_record_and_is_removed(tmp_path):
    leftover = tmp_path / "session_k3j2.json"
    leftover.write_text("{}")
    sa.write_marker(tmp_path, sa.scope_digest("public", None))
    backend = FileSessionPersistenceBackend(tmp_path)
    assert backend.list_ids() == []
    assert not leftover.exists()
    assert (tmp_path / sa.MARKER_NAME).exists()


def test_a_file_graph_boots_without_markers_and_refuses_with_one(tmp_path):
    sessions = tmp_path / "sessions"
    result = check_session_authority(session_backend="file", sessions_dir=sessions)
    assert result.rule == "file-graph-ok"
    sa.write_marker(sessions / "templates", sa.scope_digest("public", "a"))
    with pytest.raises(SessionAuthorityRefused) as refused:
        check_session_authority(session_backend="file", sessions_dir=sessions)
    assert (refused.value.rule, refused.value.remedy) == (
        "file-graph-marker",
        "postgres_settings",
    )
    (sessions / sa.MARKER_NAME).write_text("garbage")
    with pytest.raises(SessionAuthorityRefused) as refused:
        check_session_authority(session_backend="file", sessions_dir=sessions)
    assert refused.value.remedy == "damaged_marker"


# Against PostgreSQL ----------------------------------------------------------------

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


@pytest.fixture
def schema():
    name = f"co_auth_{uuid.uuid4().hex[:16]}"
    yield name
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')


@pytest.fixture
def graph(schema):
    """``graph(scope=None, session_store=True)``: a graph backend."""
    from backend.core.postgres_backend import PostgresGraphPersistenceBackend

    made = []

    def build(scope=None, session_store=True):
        backend = PostgresGraphPersistenceBackend(
            DSN, schema=schema, scope=scope, session_store=session_store
        )
        made.append(backend)
        return backend

    yield build
    for backend in made:
        backend.close()


def state_rows(schema):
    with psycopg.connect(DSN) as conn:
        return conn.execute(
            f'SELECT scope_key, key, doc FROM "{schema}".session_store_state'
            " ORDER BY scope_key, key"
        ).fetchall()


@requires_postgres
def test_a_file_boot_without_session_tables_boots_and_creates_none(
    graph, tmp_path, schema
):
    backend = graph(session_store=False)
    backend._ensure_schema()
    result = check_session_authority(
        session_backend="file", sessions_dir=tmp_path, graph_backend=backend
    )
    assert result.rule == "files"
    with psycopg.connect(DSN) as conn:
        assert conn.execute(
            "SELECT to_regclass(%s)", (f'"{schema}".session_store_state',)
        ).fetchone() == (None,)


@requires_postgres
def test_postgres_instances_booting_together_claim_the_empty_scope_once(
    graph, tmp_path, schema
):
    results, errors = [], []

    def boot():
        try:
            results.append(
                check_session_authority(
                    session_backend="postgres",
                    sessions_dir=tmp_path,
                    graph_backend=graph(),
                ).rule
            )
        except Exception as exc:  # reported below
            errors.append(exc)

    threads = [threading.Thread(target=boot) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert sorted(results) == ["claim", "rows"]
    rows = state_rows(schema)
    assert [(key, doc.get("origin") or doc.get("state")) for _, key, doc in rows] == [
        ("authority", "fresh"),
        ("migration", "synced"),
    ]
    assert rows[0][2]["fingerprint"] == sa.EMPTY_FINGERPRINT
    digest = sa.scope_digest(schema, None)
    assert [sa.classify(d, digest)[0] for d in sa.directories(tmp_path)] == [OURS, OURS]
    with pytest.raises(SessionAuthorityRefused) as refused:
        check_session_authority(
            session_backend="file", sessions_dir=tmp_path, graph_backend=graph()
        )
    assert refused.value.rule == "served-rows"


@requires_postgres
def test_a_postgres_boot_over_an_emptied_directory_restores_both_markers(
    graph, tmp_path, schema
):
    check_session_authority(
        session_backend="postgres", sessions_dir=tmp_path, graph_backend=graph()
    )
    for directory in sa.directories(tmp_path):
        os.unlink(directory / sa.MARKER_NAME)
    result = check_session_authority(
        session_backend="postgres", sessions_dir=tmp_path, graph_backend=graph()
    )
    assert (result.rule, result.restored_markers) == ("rows-restore-markers", True)
    digest = sa.scope_digest(schema, None)
    assert [sa.classify(d, digest)[0] for d in sa.directories(tmp_path)] == [OURS, OURS]
    (tmp_path / "1111-2222.json").write_text('{"id": "1111-2222"}')
    os.unlink(tmp_path / sa.MARKER_NAME)
    with pytest.raises(SessionAuthorityRefused) as refused:
        check_session_authority(
            session_backend="postgres", sessions_dir=tmp_path, graph_backend=graph()
        )
    assert (refused.value.rule, refused.value.remedy) == (
        "rows-unmarked-files",
        "migrate",
    )


@requires_postgres
def test_another_scopes_marker_refuses_both_boots_and_is_left(graph, tmp_path, schema):
    check_session_authority(
        session_backend="postgres", sessions_dir=tmp_path, graph_backend=graph("a")
    )
    before = (tmp_path / sa.MARKER_NAME).read_bytes()
    for backend in ("file", "postgres"):
        with pytest.raises(SessionAuthorityRefused) as refused:
            check_session_authority(
                session_backend=backend, sessions_dir=tmp_path, graph_backend=graph("b")
            )
        assert (refused.value.rule, refused.value.remedy) == (
            "foreign",
            "foreign_marker",
        )
    assert (tmp_path / sa.MARKER_NAME).read_bytes() == before
    assert [key for scope, key, _ in state_rows(schema) if scope == "b"] == []
    own = check_session_authority(
        session_backend="postgres",
        sessions_dir=tmp_path / "b",
        graph_backend=graph("b"),
    )
    assert own.rule == "claim"
