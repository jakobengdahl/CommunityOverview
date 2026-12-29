# covers: backend/core/postgres_history.py
"""Mutation history on the PostgreSQL backend: the file sidecar's contract
over `graph_history`, per scope, shared by every instance on the store.

Skips with the rest of the PostgreSQL suite when no server is configured;
see test_persistence_contract_postgres.py.
"""

from __future__ import annotations

import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from backend.core.tests.test_persistence_contract_postgres import (
    DSN,
    _dsn_as_role,
    _server_reachable,
    psycopg,
)

from backend.core.events.models import EventContext  # noqa: E402
from backend.core.models import Edge, Node, NodeType, RelationshipType  # noqa: E402
from backend.core.postgres_backend import PostgresGraphPersistenceBackend  # noqa: E402
from backend.core.postgres_history import (  # noqa: E402
    HISTORY_TABLE,
    PostgresGraphHistoryStore,
    ensure_history_table,
)
from backend.core.storage import EXTERNAL_CHANGE_ORIGIN, GraphStorage  # noqa: E402
from backend.service.actor_erasure import main as erase_actor_cli  # noqa: E402

pytestmark = pytest.mark.skipif(
    not _server_reachable(), reason="no PostgreSQL server configured"
)

ACTOR = "user-erase-me"
TOKEN = "erased-actor-token"


@pytest.fixture
def schema():
    name = f"co_hist_{uuid.uuid4().hex[:16]}"
    yield name
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')


@pytest.fixture
def make(schema):
    made = []

    def build(**kwargs):
        backend = PostgresGraphPersistenceBackend(DSN, schema=schema, **kwargs)
        made.append(backend)
        return backend

    yield build
    for backend in made:
        backend.close()


def _record(entity_id, kind="node", actor=None, occurred_at=None):
    return {
        "event_id": uuid.uuid4().hex,
        "event_type": f"{kind}.create",
        "occurred_at": occurred_at or datetime.now(timezone.utc).isoformat(),
        "entity_kind": kind,
        "entity_id": entity_id,
        "after": {"id": entity_id, "name": entity_id},
        "event_origin": "web",
        "attribution": {"actor": {"actor_id": actor or "someone"}},
    }


def test_storage_on_postgres_serves_history_newest_first_per_entity(make):
    """A GraphStorage on the PostgreSQL backend records its mutations and
    serves the recent, node and edge histories from them, newest first."""
    storage = GraphStorage(persistence_backend=make())
    storage.add_nodes([Node(id="a", type=NodeType.ACTOR, name="A")], [])
    storage.add_nodes([Node(id="b", type=NodeType.ACTOR, name="B")], [])
    storage.update_node("a", {"name": "A2"})
    storage.add_edge(
        Edge(id="e", source="a", target="b", type=RelationshipType.RELATES_TO)
    )

    recent = storage.get_recent_history(limit=10)
    assert [(r["entity_kind"], r["entity_id"]) for r in recent] == [
        ("edge", "e"),
        ("node", "a"),
        ("node", "b"),
        ("node", "a"),
    ]
    assert [r["event_type"] for r in storage.get_node_history("a")] == [
        "node.update",
        "node.create",
    ]
    assert storage.get_node_history("a")[0]["patch"]["name"] == "A2"
    assert [r["entity_id"] for r in storage.get_edge_history("e")] == ["e"]
    assert [r["entity_id"] for r in storage.get_recent_history(limit=1, offset=1)] == [
        "a"
    ]
    assert storage.get_recent_history(limit=0) == []
    storage.shutdown_events()


def test_kind_filter_keeps_a_node_and_an_edge_sharing_an_id_apart(make):
    backend = make()
    assert ensure_history_table(backend)
    store = PostgresGraphHistoryStore(backend)
    store.append_record(_record("x", "node"))
    store.append_record(_record("x", "edge"))
    assert [r["entity_kind"] for r in store.get_entity_history("x", kind="edge")] == [
        "edge"
    ]
    assert len(store.get_entity_history("x")) == 2
    assert len(store.get_recent(limit=5, offset=-3)) == 2


def test_peer_writes_are_recorded_once_by_the_instance_that_made_them(make):
    """An external-change event is the peer's write, which the peer recorded:
    the shared table holds one record per write, not one per instance."""
    backend = make()
    assert ensure_history_table(backend)
    store = PostgresGraphHistoryStore(backend)
    storage = GraphStorage(persistence_backend=make())
    storage._history_store = store
    storage.add_nodes(
        [Node(id="p", type=NodeType.ACTOR, name="P")],
        [],
        EventContext(event_origin=EXTERNAL_CHANGE_ORIGIN),
    )
    storage.add_nodes([Node(id="q", type=NodeType.ACTOR, name="Q")], [])
    assert [r["entity_id"] for r in store.get_recent()] == ["q"]
    storage.shutdown_events()


def test_each_scope_reads_and_trims_only_its_own_history(make):
    a = make(scope="scope-a")
    b = make(scope="scope-b")
    unscoped = make()
    for backend in (a, b, unscoped):
        assert ensure_history_table(backend)
    store_a = PostgresGraphHistoryStore(a, max_events=2, compaction_interval=1)
    store_b = PostgresGraphHistoryStore(b)
    store_u = PostgresGraphHistoryStore(unscoped)
    store_b.append_record(_record("b1"))
    store_u.append_record(_record("u1"))
    for name in ("a1", "a2", "a3"):
        store_a.append_record(_record(name))

    assert [r["entity_id"] for r in store_a.get_recent()] == ["a3", "a2"]
    assert [r["entity_id"] for r in store_b.get_recent()] == ["b1"]
    assert [r["entity_id"] for r in store_u.get_recent()] == ["u1"]
    assert store_u.get_entity_history("a3") == []


def test_age_retention_drops_only_records_older_than_the_cap(make):
    backend = make()
    assert ensure_history_table(backend)
    store = PostgresGraphHistoryStore(backend, max_age_days=1, compaction_interval=99)
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    store.append_record(_record("old", occurred_at=old))
    store.append_record(_record("new"))
    store.compact()
    assert [r["entity_id"] for r in store.get_recent()] == ["new"]


def test_erasure_cli_rewrites_attribution_in_this_scopes_history_only(
    make, schema, monkeypatch, capsys
):
    mine = make(scope="scope-a")
    other = make(scope="scope-b")
    for backend in (mine, other):
        assert ensure_history_table(backend)
    PostgresGraphHistoryStore(mine).append_record(_record("m", actor=ACTOR))
    PostgresGraphHistoryStore(mine).append_record(_record("n", actor="keep"))
    PostgresGraphHistoryStore(other).append_record(_record("o", actor=ACTOR))
    monkeypatch.setenv("GRAPH_POSTGRES_DSN", DSN)
    monkeypatch.setenv("GRAPH_POSTGRES_SCOPE", "scope-a")

    code = erase_actor_cli(
        ["--actor-id", ACTOR, "--replacement-token", TOKEN, "--postgres-schema", schema]
    )

    assert code == 0
    assert (
        json.loads(capsys.readouterr().out)["counts"]["postgres_mutation_history"] == 1
    )
    actors = {
        r["entity_id"]: r["attribution"]["actor"]["actor_id"]
        for r in PostgresGraphHistoryStore(mine).get_recent()
    }
    assert actors == {"m": TOKEN, "n": "keep"}
    assert (
        PostgresGraphHistoryStore(other).get_recent()[0]["attribution"]["actor"][
            "actor_id"
        ]
        == ACTOR
    )


@pytest.fixture
def dml_role(make, schema):
    """A role holding DML on a store an operator provisioned, and no DDL."""
    make().save_graph_data({"nodes": [], "edges": [], "metadata": {}})
    name, password = f"co_hdml_{uuid.uuid4().hex[:12]}", secrets.token_hex(16)
    ident = psycopg.sql.Identifier
    with psycopg.connect(DSN, autocommit=True) as conn:
        try:
            conn.execute(
                psycopg.sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER PASSWORD {}").format(
                    ident(name), psycopg.sql.Literal(password)
                )
            )
        except psycopg.errors.InsufficientPrivilege:
            pytest.skip("the test role may not create roles")
        for statement in (
            "GRANT USAGE ON SCHEMA {s} TO {r}",
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {s} TO {r}",
            "GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA {s} TO {r}",
        ):
            conn.execute(
                psycopg.sql.SQL(statement).format(s=ident(schema), r=ident(name))
            )
    try:
        yield _dsn_as_role(name, password)
    finally:
        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute(psycopg.sql.SQL("DROP OWNED BY {}").format(ident(name)))
            conn.execute(psycopg.sql.SQL("DROP ROLE IF EXISTS {}").format(ident(name)))


def test_a_role_that_may_not_create_the_table_boots_without_history(dml_role, schema):
    """The pre-history behaviour, rather than a refused boot: no table, no
    store, and the graph still writes."""
    backend = PostgresGraphPersistenceBackend(dml_role, schema=schema, pool_size=2)
    try:
        assert backend.open_history_store() is None
        storage = GraphStorage(persistence_backend=backend)
        storage.add_nodes([Node(id="z", type=NodeType.ACTOR, name="Z")], [])
        assert storage.get_recent_history() == []
        storage.shutdown_events()
    finally:
        backend.close()
    with psycopg.connect(DSN) as conn:
        assert (
            conn.execute(
                "SELECT to_regclass(%s)",
                (psycopg.sql.Identifier(schema, HISTORY_TABLE).as_string(conn),),
            ).fetchone()[0]
            is None
        )


def test_erasure_preflight_refuses_a_role_that_cannot_rewrite_history(
    make, dml_role, schema, monkeypatch, capsys
):
    """Exit 2 with every row unchanged, before any store is touched."""
    backend = make()
    assert ensure_history_table(backend)
    PostgresGraphHistoryStore(backend).append_record(_record("m", actor=ACTOR))
    role = psycopg.conninfo.conninfo_to_dict(dml_role)["user"]
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(
            psycopg.sql.SQL("GRANT SELECT ON {} TO {}").format(
                psycopg.sql.Identifier(schema, HISTORY_TABLE),
                psycopg.sql.Identifier(role),
            )
        )
    monkeypatch.setenv("GRAPH_POSTGRES_DSN", dml_role)
    monkeypatch.delenv("GRAPH_POSTGRES_SCOPE", raising=False)

    code = erase_actor_cli(
        ["--actor-id", ACTOR, "--replacement-token", TOKEN, "--postgres-schema", schema]
    )

    assert code == 2
    assert capsys.readouterr().out == ""
    record = PostgresGraphHistoryStore(backend).get_recent()[0]
    assert record["attribution"]["actor"]["actor_id"] == ACTOR
