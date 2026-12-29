# covers: backend/core/actor_attribution.py
"""Targeted tests for actor attribution in mutation results and events."""

import copy
import json
import os
import sqlite3
import stat
import sys
import types
from pathlib import Path
from unittest.mock import Mock

import pytest

from backend.agents.execution import ExecutionJob, ExecutionKind
from backend.agents.execution.memory_store import InMemoryExecutionStore
from backend.agents.execution.sqlite_store import SqliteExecutionStore
from backend.agents.governance.models import AutonomyLevel, Proposal, ProposalStatus
from backend.agents.governance.store import InMemoryProposalStore, SqliteProposalStore
from backend.agents.governance.store import _SCHEMA_VERSION as proposal_schema_version
from backend.core import Node, Edge, NodeType, RelationshipType
from backend.core.events import EventContext, EventAttribution, EventActorAttribution
from backend.core import actor_attribution
from backend.core.history_store import GraphHistoryStore
from backend.core.session_store import (
    FileSessionPersistenceBackend,
    InMemorySessionPersistenceBackend,
    SessionStore,
)
from backend.core.storage_backends import FileGraphPersistenceBackend
from backend.functions.controls import FunctionControls
from backend.functions.schedule_slots import ScheduleSlots
from backend.service.actor_erasure import ActorErasureService, main

from typing import TYPE_CHECKING

from backend.runtime.authorization import use_request_authorization

if TYPE_CHECKING:
    from backend.service.service import GraphService


class TestMutationAttribution:
    def test_standalone_mutation_defaults_to_no_attribution(
        self, empty_service: "GraphService"
    ):
        captured_events = []
        empty_service.storage.add_system_listener(captured_events.append)

        result = empty_service.add_nodes(
            nodes=[
                {"id": "actor-standalone", "type": "Actor", "name": "Standalone Actor"}
            ],
            edges=[],
            event_origin="web-ui",
        )

        assert result["success"] is True
        assert "attribution" not in result
        assert len(captured_events) == 1
        assert captured_events[0].origin.event_origin == "web-ui"
        assert captured_events[0].origin.attribution is None

    def test_request_bound_mutation_includes_actor_and_scope_attribution(
        self, empty_service: "GraphService"
    ):
        captured_events = []
        empty_service.storage.add_system_listener(captured_events.append)

        with use_request_authorization(
            headers={
                "x-communityoverview-actor-id": "member-123",
                "x-communityoverview-actor-type": "member",
                "x-communityoverview-auth-source": "gateway",
                "x-communityoverview-workspace-id": "workspace-7",
                "x-communityoverview-workspace-kind": "team",
                "x-communityoverview-graph-id": "graph-42",
            }
        ):
            result = empty_service.add_nodes(
                nodes=[
                    {"id": "actor-request", "type": "Actor", "name": "Request Actor"}
                ],
                edges=[],
                event_origin="web-ui",
            )

        assert result["success"] is True
        assert result["attribution"] == {
            "actor": {
                "actor_id": "member-123",
                "actor_type": "member",
                "is_authenticated": True,
                "auth_source": "gateway",
                "source": "request",
            },
            "scope": {
                "workspace_id": "workspace-7",
                "workspace_kind": "team",
                "graph_id": "graph-42",
                "source": "request",
            },
        }

        assert len(captured_events) == 1
        event = captured_events[0]
        assert event.origin.event_origin == "web-ui"
        assert event.origin.attribution is not None
        assert event.origin.attribution.to_dict() == result["attribution"]


ACTOR = "member-private-123"
TOKEN = "erased"
ACTOR_NAME = "Private Member Name"


@pytest.fixture(params=["memory", "sqlite"])
def erasure_stores(request, tmp_path):
    if request.param == "memory":
        runs, proposals = InMemoryExecutionStore(), InMemoryProposalStore()
    else:
        runs = SqliteExecutionStore(tmp_path / "runs.db")
        proposals = SqliteProposalStore(tmp_path / "proposals.db")
    yield runs, proposals
    for store in (runs, proposals):
        if hasattr(store, "close"):
            store.close()


def _run(store, actor=ACTOR):
    return store.enqueue(
        ExecutionJob(
            agent_id="agent-1",
            kind=ExecutionKind.EVENT,
            idempotency_key=f"run:{actor}",
            origin=f"agent:{actor}",
            payload={
                "event": {
                    "origin": {
                        "attribution": {"actor": {"actor_id": actor}},
                        "staged_by": actor,
                    },
                    "on_behalf_of": {"id": actor, "type": "user"},
                }
            },
            result={"attribution": {"actor": {"actor_id": actor}}},
        )
    )


def _proposal(store, actor=ACTOR):
    proposal = Proposal(
        agent_id="agent-1",
        tool="graph.update",
        input_args={"name": "Keep"},
        autonomy_level=AutonomyLevel.PROPOSE,
    )
    proposal.status = ProposalStatus.APPROVED
    proposal.decided_by = actor
    return store.create(proposal)


def test_erasure_replaces_all_attribution_and_preserves_graph_bytes(
    empty_storage, erasure_stores, tmp_path, caplog
):
    """All four stores erase attribution once; graph data is never rewritten."""
    runs, proposals = erasure_stores
    context = EventContext(
        attribution=EventAttribution(
            actor=EventActorAttribution(actor_id=ACTOR, display_name=ACTOR_NAME)
        )
    )
    empty_storage.add_nodes(
        [
            Node(id="node-a", type=NodeType.ACTOR, name="A"),
            Node(id="node-b", type=NodeType.ACTOR, name="B"),
        ],
        [
            Edge(
                id="edge-a",
                source="node-a",
                target="node-b",
                type=RelationshipType.RELATES_TO,
            )
        ],
        event_context=context,
    )
    empty_storage.flush()
    graph_bytes = empty_storage.json_path.read_bytes()
    before_nodes = copy.deepcopy(empty_storage.nodes)
    before_edges = copy.deepcopy(empty_storage.edges)
    history = empty_storage._history_store
    before_history = history.get_recent(limit=100)
    run = _run(runs)
    other_run = _run(runs, "other-member")
    proposal = _proposal(proposals)
    other_proposal = _proposal(proposals, "other-member")
    sessions_backend = FileSessionPersistenceBackend(tmp_path / "sessions")
    sessions = SessionStore(sessions_backend)
    session = sessions.create()
    session.activity_log = [
        {"id": "activity-a", "actor": ACTOR, "inverse_op": {"client_id": ACTOR}},
        {"id": "activity-b", "actor": "other-member"},
    ]
    sessions.persist(session)
    original_session = sessions_backend.load(session.id)
    service = ActorErasureService(
        mutation_history=history,
        run_history=runs,
        proposals=proposals,
        session_activity=sessions,
    )
    report = service.erase_actor(ACTOR, TOKEN)
    assert report == {
        "counts": {
            "mutation_history": 3,
            "run_history": 1,
            "proposals": 1,
            "session_activity": 1,
            "staged_layers": 0,
            "merge_records": 0,
            "layer_entries": 0,
            "postgres_mutation_history": 0,
            "function_controls": 0,
            "delivery_ledger": 0,
        },
        "failed_stores": [],
    }
    assert service.erase_actor(ACTOR, TOKEN) == {
        "counts": dict.fromkeys(report["counts"], 0),
        "failed_stores": [],
    }
    assert ACTOR not in json.dumps(history.get_recent(limit=100))
    assert ACTOR_NAME not in json.dumps(history.get_recent(limit=100))
    assert ACTOR not in json.dumps(runs.get(run.id).payload)
    assert runs.get(run.id).origin == f"agent:{TOKEN}"
    assert ACTOR not in json.dumps(runs.get(run.id).result)
    assert proposals.get(proposal.id).decided_by == TOKEN
    assert proposals.get(proposal.id).updated_at == proposal.updated_at
    assert runs.get(other_run.id).to_dict() == other_run.to_dict()
    assert proposals.get(other_proposal.id).to_dict() == other_proposal.to_dict()
    assert ACTOR not in json.dumps(session.activity_log)
    reloaded = SessionStore(sessions_backend).get(session.id)
    assert reloaded.activity_log == session.activity_log
    after_session = sessions_backend.load(session.id)
    assert {k: v for k, v in after_session.items() if k != "activity_log"} == {
        k: v for k, v in original_session.items() if k != "activity_log"
    }
    for old, new in zip(before_history, history.get_recent(limit=100)):
        assert old["before"] == new["before"] and old["after"] == new["after"]
    empty_storage.flush()
    assert empty_storage.json_path.read_bytes() == graph_bytes
    assert empty_storage.nodes == before_nodes
    assert empty_storage.edges == before_edges
    assert ACTOR not in json.dumps(report) + caplog.text
    assert TOKEN not in json.dumps(report) + caplog.text


def test_erasure_handles_absent_stores_and_unloaded_sessions(tmp_path):
    """Missing stores return zero, and cold persisted sessions are included."""
    backend = InMemorySessionPersistenceBackend()
    sessions = SessionStore(backend)
    session = sessions.create()
    session.activity_log = [{"id": "a", "actor": ACTOR}]
    sessions.persist(session)
    cold = SessionStore(backend)
    report = ActorErasureService(session_activity=cold).erase_actor(ACTOR, TOKEN)
    assert report["counts"] == {
        "mutation_history": 0,
        "run_history": 0,
        "proposals": 0,
        "session_activity": 1,
        "staged_layers": 0,
        "merge_records": 0,
        "layer_entries": 0,
        "postgres_mutation_history": 0,
        "function_controls": 0,
        "delivery_ledger": 0,
    }
    assert cold.get(session.id).activity_log[0]["actor"] == TOKEN
    missing = GraphHistoryStore(tmp_path / "absent" / "history.ndjson")
    assert missing.erase_actor(ACTOR, TOKEN) == 0
    assert not missing.history_path.parent.exists()


def test_erasure_rejects_invalid_inputs_before_writing():
    """Validation never echoes personal inputs and runs before any store call."""
    store = Mock()
    service = ActorErasureService(run_history=store)
    for actor, token in [("", TOKEN), (ACTOR, ""), (ACTOR, ACTOR), (None, TOKEN)]:
        with pytest.raises(ValueError) as exc:
            service.erase_actor(actor, token)
        assert ACTOR not in str(exc.value)
    store.erase_actor.assert_not_called()


def test_erasure_reports_failures_without_exception_content(erasure_stores, caplog):
    """One failed store does not block the others or disclose its exception."""
    runs, proposals = erasure_stores
    _proposal(proposals)
    broken = Mock()
    broken.erase_actor.side_effect = RuntimeError(ACTOR)
    report = ActorErasureService(run_history=broken, proposals=proposals).erase_actor(
        ACTOR, TOKEN
    )
    assert report["counts"]["run_history"] is None
    assert report["counts"]["proposals"] == 1
    assert report["failed_stores"] == ["run_history"]
    assert ACTOR not in json.dumps(report) + caplog.text


def test_proposal_erasure_replaces_approver_in_applied_result(erasure_stores):
    """Mutation attribution stored in apply_result is erased; other content stays."""
    _, proposals = erasure_stores
    proposal = Proposal(
        agent_id="agent-1",
        tool="graph.update",
        input_args={"name": "Keep"},
        autonomy_level=AutonomyLevel.PROPOSE,
    )
    proposal.status = ProposalStatus.APPLIED
    proposal.decided_by = "other-member"
    proposal.apply_result = {
        "success": True,
        "note": ACTOR,
        "attribution": {
            "actor": {"actor_id": ACTOR, "actor_type": "member"},
            "scope": {"graph_id": "graph-42"},
        },
    }
    proposal = proposals.create(proposal)
    report = ActorErasureService(proposals=proposals).erase_actor(ACTOR, TOKEN)
    assert report["counts"]["proposals"] == 1
    after = proposals.get(proposal.id)
    assert after.apply_result == {
        "success": True,
        "note": ACTOR,
        "attribution": {
            "actor": {"actor_id": TOKEN, "actor_type": "member"},
            "scope": {"graph_id": "graph-42"},
        },
    }
    assert after.decided_by == "other-member"
    assert after.status == ProposalStatus.APPLIED
    assert after.updated_at == proposal.updated_at
    assert proposals.erase_actor(ACTOR, TOKEN) == 0


def test_cli_close_failure_after_erasure_reports_store_with_exit_1(
    tmp_path, monkeypatch, capsys
):
    """A failure after stores were modified must not exit 2 or drop the report."""
    monkeypatch.delenv("AGENTS_RUN_HISTORY_DB", raising=False)
    monkeypatch.delenv("AGENTS_GOVERNANCE_DB", raising=False)
    proposals = SqliteProposalStore(tmp_path / "proposals.db")
    proposal = _proposal(proposals)
    proposals.close()

    def broken_close(self):
        raise RuntimeError(ACTOR)

    monkeypatch.setattr(SqliteProposalStore, "close", broken_close)
    args = ["--actor-id", ACTOR, "--replacement-token", TOKEN]
    args += ["--governance-db", str(tmp_path / "proposals.db")]
    assert main(args) == 1
    captured = capsys.readouterr()
    assert ACTOR not in captured.out + captured.err
    assert json.loads(captured.out) == {
        "counts": {
            "mutation_history": 0,
            "run_history": 0,
            "proposals": None,
            "session_activity": 0,
            "staged_layers": 0,
            "merge_records": 0,
            "layer_entries": 0,
            "postgres_mutation_history": 0,
            "function_controls": 0,
            "delivery_ledger": 0,
        },
        "failed_stores": ["proposals"],
    }
    monkeypatch.undo()
    proposals = SqliteProposalStore(tmp_path / "proposals.db")
    assert proposals.get(proposal.id).decided_by == TOKEN
    proposals.close()


def test_history_erasure_is_atomic_on_malformed_records(tmp_path):
    """An unreadable record fails the store without committing an incomplete rewrite."""
    path = tmp_path / "history.ndjson"
    history = GraphHistoryStore(path)
    history.append_record({"actor": ACTOR})
    history.close()
    with path.open("ab") as out:
        out.write(b'{"invalid":')
    before = path.read_bytes()
    report = ActorErasureService(mutation_history=history).erase_actor(ACTOR, TOKEN)
    assert report["failed_stores"] == ["mutation_history"]
    assert path.read_bytes() == before
    assert not list(tmp_path.glob("graph_history_*"))


def test_session_erasure_does_not_skip_corrupt_persisted_files(tmp_path):
    """Erasure must report corrupt sessions even when metadata listing omits them."""
    (tmp_path / "1234-5678.json").write_text('{"invalid":')
    sessions = SessionStore(FileSessionPersistenceBackend(tmp_path))
    assert sessions.list_meta() == []
    report = ActorErasureService(session_activity=sessions).erase_actor(ACTOR, TOKEN)
    assert report["failed_stores"] == ["session_activity"]


def test_history_append_after_erasure_uses_replaced_sidecar(tmp_path):
    """A cached append handle cannot restore or append to the replaced file."""
    history = GraphHistoryStore(tmp_path / "history.ndjson")
    history.append_record({"actor": ACTOR})
    assert history.erase_actor(ACTOR, TOKEN) == 1
    history.append_record({"actor": "other"})
    assert history.get_recent() == [{"actor": "other"}, {"actor": TOKEN}]
    history.close()


def test_cli_erases_durable_stores_and_outputs_only_counts(
    tmp_path, monkeypatch, capsys
):
    """CLI changes survive reopening and repeated invocations return zero counts."""
    monkeypatch.delenv("AGENTS_RUN_HISTORY_DB", raising=False)
    monkeypatch.delenv("AGENTS_GOVERNANCE_DB", raising=False)
    runs = SqliteExecutionStore(tmp_path / "runs.db")
    proposals = SqliteProposalStore(tmp_path / "proposals.db")
    run, proposal = _run(runs), _proposal(proposals)
    runs.close()
    proposals.close()
    args = [
        "--actor-id",
        ACTOR,
        "--replacement-token",
        TOKEN,
        "--run-history-db",
        str(tmp_path / "runs.db"),
        "--governance-db",
        str(tmp_path / "proposals.db"),
        "--history-path",
        str(tmp_path / "absent.ndjson"),
        "--sessions-dir",
        str(tmp_path / "absent-sessions"),
    ]
    assert main(args) == 0
    captured = capsys.readouterr()
    assert ACTOR not in captured.out + captured.err
    assert TOKEN not in captured.out + captured.err
    assert json.loads(captured.out)["counts"] == {
        "mutation_history": 0,
        "run_history": 1,
        "proposals": 1,
        "session_activity": 0,
        "staged_layers": 0,
        "merge_records": 0,
        "layer_entries": 0,
        "postgres_mutation_history": 0,
        "function_controls": 0,
        "delivery_ledger": 0,
    }
    assert main(args) == 0
    assert set(json.loads(capsys.readouterr().out)["counts"].values()) == {0}
    runs = SqliteExecutionStore(tmp_path / "runs.db")
    proposals = SqliteProposalStore(tmp_path / "proposals.db")
    assert runs.get(run.id).payload["event"]["origin"]["staged_by"] == TOKEN
    assert proposals.get(proposal.id).decided_by == TOKEN
    runs.close()
    proposals.close()
    assert not (tmp_path / "absent.ndjson").exists()
    assert not (tmp_path / "absent-sessions").exists()


def test_cli_failure_and_argument_errors_do_not_echo_inputs(
    tmp_path, monkeypatch, capsys
):
    """Failure exits are nonzero and neither decoder errors nor argv are echoed."""
    monkeypatch.delenv("AGENTS_RUN_HISTORY_DB", raising=False)
    monkeypatch.delenv("AGENTS_GOVERNANCE_DB", raising=False)
    damaged = tmp_path / "history.ndjson"
    damaged.write_text(ACTOR)
    assert (
        main(
            [
                "--actor-id",
                ACTOR,
                "--replacement-token",
                TOKEN,
                "--history-path",
                str(damaged),
            ]
        )
        == 1
    )
    captured = capsys.readouterr()
    assert ACTOR not in captured.out + captured.err
    assert json.loads(captured.out)["failed_stores"] == ["mutation_history"]
    with pytest.raises(SystemExit) as exc:
        main(["--unexpected", ACTOR])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert ACTOR not in captured.out + captured.err


def test_sqlite_erasure_rolls_back_on_invalid_run_payload(tmp_path):
    """A later invalid run cannot leave earlier updates committed in the same store."""
    store = SqliteExecutionStore(tmp_path / "runs.db")
    try:
        run = _run(store)
        invalid = _run(store, "other-member")
        store._conn.execute(
            "UPDATE execution_jobs SET payload = ? WHERE id = ?", ("{", invalid.id)
        )
        store._conn.commit()
        report = ActorErasureService(run_history=store).erase_actor(ACTOR, TOKEN)
        assert report["failed_stores"] == ["run_history"]
        assert store.get(run.id).payload == run.payload
    finally:
        store.close()


def test_session_erasure_updates_different_loaded_and_persisted_records():
    """Both copies are erased without persisting unrelated unsaved session changes."""
    backend = InMemorySessionPersistenceBackend()
    store = SessionStore(backend)
    session = store.create()
    session.activity_log = [{"id": "disk-record", "actor": ACTOR}]
    store.persist(session)
    session.activity_log = [{"id": "live-record", "actor": ACTOR}]
    session.name = "unsaved name"
    assert store.erase_actor(ACTOR, TOKEN) == 2
    assert session.activity_log[0]["actor"] == TOKEN
    assert backend.load(session.id)["activity_log"][0]["actor"] == TOKEN
    assert backend.load(session.id)["name"] != session.name
    store.persist(session)
    assert ACTOR not in json.dumps(backend.load(session.id))
    assert store.erase_actor(ACTOR, TOKEN) == 0


def _cli_store_bytes(tmp_path):
    return {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}


def test_cli_rejects_wrong_store_path_type_before_touching_any_store(
    tmp_path, monkeypatch, capsys
):
    """A file passed as a sessions directory is exit 2 with every store unchanged."""
    monkeypatch.delenv("AGENTS_RUN_HISTORY_DB", raising=False)
    monkeypatch.delenv("AGENTS_GOVERNANCE_DB", raising=False)
    proposals = SqliteProposalStore(tmp_path / "proposals.db")
    _proposal(proposals)
    proposals.close()
    path = tmp_path / ACTOR
    path.write_text("{}")
    before = _cli_store_bytes(tmp_path)
    args = ["--actor-id", ACTOR, "--replacement-token", TOKEN]
    args += ["--governance-db", str(tmp_path / "proposals.db")]
    assert main(args + ["--sessions-dir", str(path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert ACTOR not in captured.err
    assert _cli_store_bytes(tmp_path) == before


def test_cli_treats_empty_store_paths_as_omitted(tmp_path, monkeypatch, capsys):
    """Empty env or argument paths skip the store instead of exiting 2 or using cwd."""
    monkeypatch.setenv("AGENTS_RUN_HISTORY_DB", "")
    monkeypatch.setenv("AGENTS_GOVERNANCE_DB", "")
    monkeypatch.chdir(tmp_path)
    history = tmp_path / "history.ndjson"
    history.write_text("")
    (tmp_path / "session.json").write_text(json.dumps({"actor": ACTOR}))
    before = _cli_store_bytes(tmp_path)
    args = ["--actor-id", ACTOR, "--replacement-token", TOKEN]
    args += ["--history-path", str(history), "--sessions-dir", ""]
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["failed_stores"] == []
    assert set(report["counts"].values()) == {0}
    assert _cli_store_bytes(tmp_path) == before


@pytest.mark.parametrize("kind", ["run_history_db", "empty_file", "old_schema"])
def test_cli_refuses_sqlite_file_that_is_not_a_current_store_without_writing(
    tmp_path, monkeypatch, capsys, kind
):
    """A mis-pointed, empty or older governance DB is exit 2 and never migrated."""
    monkeypatch.delenv("AGENTS_RUN_HISTORY_DB", raising=False)
    monkeypatch.delenv("AGENTS_GOVERNANCE_DB", raising=False)
    target = tmp_path / "target.db"
    if kind == "run_history_db":
        SqliteExecutionStore(target).close()
    elif kind == "empty_file":
        target.write_bytes(b"")
    else:
        SqliteProposalStore(target).close()
        conn = sqlite3.connect(target)
        conn.execute("PRAGMA user_version=2")
        conn.commit()
        conn.close()
    runs = SqliteExecutionStore(tmp_path / "runs.db")
    _run(runs)
    runs.close()
    before = _cli_store_bytes(tmp_path)
    args = ["--actor-id", ACTOR, "--replacement-token", TOKEN]
    args += ["--run-history-db", str(tmp_path / "runs.db")]
    assert main(args + ["--governance-db", str(target)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert ACTOR not in captured.err
    assert _cli_store_bytes(tmp_path) == before


def test_erasure_preserves_entity_and_execution_content(erasure_stores, tmp_path):
    """Attribution-like keys in user content must survive erasure unchanged."""
    runs, _ = erasure_stores
    content = {
        "actor": ACTOR,
        "actor_id": ACTOR,
        "client_id": ACTOR,
        "origin": ACTOR,
        "event_origin": f"agent:{ACTOR}",
        "staged_by": ACTOR,
        "decided_by": ACTOR,
        "on_behalf_of": {"id": ACTOR},
        "attribution": {"actor": {"actor_id": ACTOR}},
        "metadata": {"actor": ACTOR},
    }
    history = GraphHistoryStore(tmp_path / "history.ndjson")
    record = {
        "before": copy.deepcopy(content),
        "after": copy.deepcopy(content),
        "patch": copy.deepcopy(content),
        "attribution": {"actor": {"actor_id": ACTOR}},
    }
    history.append_record(record)
    run = _run(runs)
    # Store copies on enqueue, so add content before creating this job.
    job = ExecutionJob(
        agent_id="agent-1",
        kind=ExecutionKind.EVENT,
        idempotency_key="content",
        payload={
            "event": {
                "entity": copy.deepcopy(content),
                "origin": {"attribution": {"actor": {"actor_id": ACTOR}}},
            },
            "data": copy.deepcopy(content),
        },
        result={"data": copy.deepcopy(content), "attribution": record["attribution"]},
    )
    content_run = runs.enqueue(job)
    backend = InMemorySessionPersistenceBackend()
    sessions = SessionStore(backend)
    session = sessions.create()
    session.activity_log = [
        {
            "id": "content",
            "actor": ACTOR,
            "before": copy.deepcopy(content),
            "after": copy.deepcopy(content),
            "inverse_op": {"client_id": ACTOR, "data": copy.deepcopy(content)},
        }
    ]
    sessions.persist(session)
    try:
        service = ActorErasureService(
            mutation_history=history, run_history=runs, session_activity=sessions
        )
        assert service.erase_actor(ACTOR, TOKEN)["counts"] == {
            "mutation_history": 1,
            "run_history": 2,
            "proposals": 0,
            "session_activity": 1,
            "staged_layers": 0,
            "merge_records": 0,
            "layer_entries": 0,
            "postgres_mutation_history": 0,
            "function_controls": 0,
            "delivery_ledger": 0,
        }
        cleaned = history.get_recent()[0]
        for key in ("before", "after", "patch"):
            assert cleaned[key] == content
        assert cleaned["attribution"]["actor"]["actor_id"] == TOKEN
        cleaned_run = runs.get(content_run.id)
        assert cleaned_run.payload["event"]["entity"] == content
        assert cleaned_run.payload["data"] == content
        assert cleaned_run.result["data"] == content
        assert cleaned_run.result["attribution"]["actor"]["actor_id"] == TOKEN
        assert (
            cleaned_run.payload["event"]["origin"]["attribution"]["actor"]["actor_id"]
            == TOKEN
        )
        assert runs.get(run.id).origin == f"agent:{TOKEN}"
        for activity in (
            session.activity_log,
            backend.load(session.id)["activity_log"],
        ):
            assert activity[0]["actor"] == TOKEN
            assert activity[0]["inverse_op"]["client_id"] == TOKEN
            assert activity[0]["inverse_op"]["data"] == content
            assert activity[0]["before"] == activity[0]["after"] == content
        assert set(service.erase_actor(ACTOR, TOKEN)["counts"].values()) == {0}
    finally:
        history.close()


@pytest.mark.parametrize("cold", [False, True])
def test_erasure_scrubs_annotation_history_and_delete_undo(tmp_path, cold):
    """Another actor's delete must not preserve or resurrect creator attribution."""
    from backend.core.session_manager import SessionManager

    backend = FileSessionPersistenceBackend(tmp_path / "sessions")
    store = SessionStore(backend)
    manager = SessionManager(store)
    session = manager.create_session()
    manager.upsert_annotation(
        session.id, ACTOR, {"id": "note", "type": "note", "text": "original"}
    )
    manager.update_annotation(
        session.id, "other", {"id": "note", "type": "note", "text": "edited"}
    )
    manager.delete_annotation(session.id, "other", "note")
    store.persist(session)
    original = copy.deepcopy(session.activity_log)
    if cold:
        store = SessionStore(backend)
        manager = SessionManager(store)
    assert store.erase_actor(ACTOR, TOKEN) == 3
    session = store.get(session.id)
    expected = copy.deepcopy(original)
    expected[0]["actor"] = TOKEN
    for record in expected:
        for key in ("before", "after"):
            if isinstance(record[key], dict):
                record[key]["created_by"] = TOKEN
        for key in ("inverse_op", "forward_op"):
            if "annotation" in record[key]:
                record[key]["annotation"]["created_by"] = TOKEN
    assert session.activity_log == expected
    assert backend.load(session.id)["activity_log"] == expected
    assert ACTOR not in json.dumps(expected)
    assert store.erase_actor(ACTOR, TOKEN) == 0
    manager.undo_last_action(session.id, "other")
    assert session.state["annotations"][0]["created_by"] == TOKEN
    assert session.state["annotations"][0]["text"] == "edited"
    manager.undo_last_action(session.id, "other")
    manager.redo_last_action(session.id, "other")
    assert session.state["annotations"][0]["created_by"] == TOKEN
    assert session.state["annotations"][0]["text"] == "edited"
    store.persist(session)
    assert ACTOR not in json.dumps(backend.load(session.id))


def test_erasure_limits_annotation_traversal_to_defined_fields():
    from backend.core.actor_attribution import replace_attribution

    content = {"created_by": ACTOR, "text": ACTOR, "data": {"created_by": ACTOR}}
    record = {
        "affected": {"kind": "annotation"},
        "before": copy.deepcopy(content),
        "after": copy.deepcopy(content),
        "inverse_op": {
            "op": "annotation_updated",
            "annotation": copy.deepcopy(content),
        },
        "forward_op": {
            "op": "annotation_updated",
            "annotation": copy.deepcopy(content),
        },
    }
    cleaned = replace_attribution(record, ACTOR, TOKEN, envelope="activity")
    for snapshot in (
        cleaned["before"],
        cleaned["after"],
        cleaned["inverse_op"]["annotation"],
        cleaned["forward_op"]["annotation"],
    ):
        assert snapshot == {**content, "created_by": TOKEN}
    # Identical keys in graph snapshots and non-annotation activity are content.
    assert replace_attribution(record, ACTOR, TOKEN) == record
    record["affected"]["kind"] = "node"
    record["inverse_op"]["op"] = "node_moved"
    record["forward_op"]["op"] = "node_moved"
    assert replace_attribution(record, ACTOR, TOKEN, envelope="activity") == record


def _layer_entry(entity_id, staged_by):
    return {
        "session_id": "1234-5678",
        "kind": "node",
        "entity_id": entity_id,
        "action": "create",
        "base_revision": None,
        "base": None,
        "staged": {"name": ACTOR, "metadata": {"staged_by": ACTOR}},
        "staged_by": staged_by,
        "staged_by_name": f"Name of {staged_by}",
        "staged_at": "2026-01-01T00:00:00+00:00",
        "session_seq": 1,
    }


def test_cli_replaces_staged_by_in_layers_and_changes_nothing_else(
    tmp_path, monkeypatch, capsys
):
    """Only `staged_by` and its name of pending layer entries change; a rerun
    counts zero."""
    monkeypatch.delenv("AGENTS_RUN_HISTORY_DB", raising=False)
    monkeypatch.delenv("AGENTS_GOVERNANCE_DB", raising=False)
    backend = FileGraphPersistenceBackend(tmp_path / "graph.json", staged_sessions=True)
    backend.save_graph_data({"nodes": [], "edges": []})
    backend.record_staged("1234-5678")
    backend.stage(
        "1234-5678",
        [_layer_entry("node-a", ACTOR), _layer_entry("node-b", "other-member")],
    )
    before = backend.load_layer("1234-5678")
    graph_bytes = (tmp_path / "graph.json").read_bytes()
    args = ["--actor-id", ACTOR, "--replacement-token", TOKEN]
    args += ["--layers-path", str(backend.layers_path)]
    assert main(args) == 0
    captured = capsys.readouterr()
    assert ACTOR not in captured.out + captured.err
    assert TOKEN not in captured.out + captured.err
    assert json.loads(captured.out)["counts"]["staged_layers"] == 1
    after = FileGraphPersistenceBackend(
        tmp_path / "graph.json", staged_sessions=True
    ).load_layer("1234-5678")
    expected = copy.deepcopy(before)
    for entry in expected:
        if entry["entity_id"] == "node-a":
            entry["staged_by"] = TOKEN
            entry["staged_by_name"] = TOKEN
    assert sorted(after, key=lambda e: e["entity_id"]) == sorted(
        expected, key=lambda e: e["entity_id"]
    )
    assert (tmp_path / "graph.json").read_bytes() == graph_bytes
    layer_bytes = backend.layers_path.read_bytes()
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["staged_layers"] == 0
    assert backend.layers_path.read_bytes() == layer_bytes


def test_cli_replaces_merging_actor_in_merge_log_and_changes_nothing_else(
    tmp_path, monkeypatch, capsys
):
    """A merge record's `actor` is replaced; other merges and the graph keep their bytes."""
    monkeypatch.delenv("AGENTS_RUN_HISTORY_DB", raising=False)
    monkeypatch.delenv("AGENTS_GOVERNANCE_DB", raising=False)
    backend = FileGraphPersistenceBackend(tmp_path / "graph.json", staged_sessions=True)
    backend.save_graph_data({"nodes": [], "edges": []})
    backend.record_staged("1234-5678")
    backend.stage(
        "1234-5678",
        [_layer_entry("node-a", "other-member"), _layer_entry("node-b", "other")],
    )
    when = "2026-01-01T00:00:00+00:00"
    backend.merge(
        "1234-5678",
        "merge-mine",
        [],
        [],
        [("node", "node-a")],
        {"actor": ACTOR, "merged_at": when, "entries": []},
    )
    backend.merge(
        "1234-5678",
        "merge-other",
        [],
        [],
        [("node", "node-b")],
        {"actor": "other-member", "merged_at": when, "entries": []},
    )
    mine = backend.load_merge("merge-mine")
    other_line = next(
        line
        for line in backend.merge_log_path.read_bytes().splitlines(keepends=True)
        if b"merge-other" in line
    )
    graph_bytes = (tmp_path / "graph.json").read_bytes()
    layer_bytes = backend.layers_path.read_bytes()
    args = ["--actor-id", ACTOR, "--replacement-token", TOKEN]
    args += ["--layers-path", str(backend.layers_path)]
    assert main(args) == 0
    captured = capsys.readouterr()
    assert ACTOR not in captured.out + captured.err
    assert TOKEN not in captured.out + captured.err
    assert json.loads(captured.out)["counts"]["staged_layers"] == 1
    log_bytes = backend.merge_log_path.read_bytes()
    assert ACTOR.encode() not in log_bytes
    assert other_line in log_bytes
    reloaded = FileGraphPersistenceBackend(
        tmp_path / "graph.json", staged_sessions=True
    )
    assert reloaded.load_merge("merge-mine") == {**mine, "actor": TOKEN}
    assert reloaded.load_merge("merge-other")["actor"] == "other-member"
    assert (tmp_path / "graph.json").read_bytes() == graph_bytes
    assert backend.layers_path.read_bytes() == layer_bytes
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["staged_layers"] == 0
    assert backend.merge_log_path.read_bytes() == log_bytes


def test_layer_erasure_fails_malformed_merge_log_without_rewriting(tmp_path, capsys):
    """A damaged merge log fails the store and neither sidecar is rewritten."""
    layers = tmp_path / "graph.layers.json"
    layers.write_text(
        json.dumps({"sessions": {"s": {"entries": [_layer_entry("n", ACTOR)]}}})
    )
    log = tmp_path / "graph.merges.ndjson"
    log.write_text(json.dumps({"record": {"actor": ACTOR}}) + "\n{not json\n")
    before = layers.read_bytes(), log.read_bytes()
    args = ["--actor-id", ACTOR, "--replacement-token", TOKEN]
    assert main(args + ["--layers-path", str(layers)]) == 1
    captured = capsys.readouterr()
    assert ACTOR not in captured.out + captured.err
    assert json.loads(captured.out)["failed_stores"] == ["staged_layers"]
    assert (layers.read_bytes(), log.read_bytes()) == before


def test_layer_erasure_fails_malformed_file_without_rewriting(tmp_path, capsys):
    """A damaged layers file is a store failure with its bytes unchanged."""
    path = tmp_path / "graph.layers.json"
    path.write_text(json.dumps({"sessions": {"s": {"entries": [ACTOR]}}}))
    before = path.read_bytes()
    args = ["--actor-id", ACTOR, "--replacement-token", TOKEN]
    assert main(args + ["--layers-path", str(path)]) == 1
    captured = capsys.readouterr()
    assert ACTOR not in captured.out + captured.err
    assert json.loads(captured.out)["failed_stores"] == ["staged_layers"]
    assert path.read_bytes() == before


def _tree(root):
    """Every entry under *root*: file bytes, or the kind of anything else."""
    tree = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            mode = path.lstat().st_mode
            key = str(path.relative_to(root))
            tree[key] = path.read_bytes() if stat.S_ISREG(mode) else stat.S_IFMT(mode)
    return tree


def _owner_permissions(monkeypatch):
    """Make os.open and os.access honour owner mode bits even for root.

    Returns the resolved paths passed to os.open, in order.
    """
    real_open, real_access = os.open, os.access
    opened = []

    def allowed(path, want_read, want_write, want_exec=False):
        try:
            mode = os.stat(path).st_mode
        except OSError:
            return True
        return not (
            (want_read and not mode & stat.S_IRUSR)
            or (want_write and not mode & stat.S_IWUSR)
            or (want_exec and not mode & stat.S_IXUSR)
        )

    def fake_open(path, flags, *args, **kwargs):
        opened.append(os.path.realpath(path))
        access = flags & (os.O_RDONLY | os.O_WRONLY | os.O_RDWR)
        if not allowed(path, access != os.O_WRONLY, access != os.O_RDONLY):
            raise PermissionError(13, "Permission denied")
        return real_open(path, flags, *args, **kwargs)

    def fake_access(path, mode, **kwargs):
        if not allowed(path, mode & os.R_OK, mode & os.W_OK, mode & os.X_OK):
            return False
        return real_access(path, mode, **kwargs)

    monkeypatch.setattr(os, "open", fake_open)
    monkeypatch.setattr(os, "access", fake_access)
    return opened


def _protected_regular_applies_to_root():
    try:
        level = Path("/proc/sys/fs/protected_regular").read_text().strip()
    except OSError:
        return False
    return hasattr(os, "geteuid") and os.geteuid() == 0 and level != "0"


# The kernel refuses these O_CREAT opens; only root can chown the file away.
_protected_regular = pytest.mark.skipif(
    not _protected_regular_applies_to_root(),
    reason="needs root and fs.protected_regular",
)


class _FakeMergeRecords:
    def __init__(self, dsn, *, schema, scope):
        self.erased = []
        _FakeMergeRecords.made.append(self)

    def preflight(self):
        if _FakeMergeRecords.refuse:
            raise PermissionError("UPDATE refused")
        return True

    def erase_actor(self, actor_id, replacement_token):
        self.erased.append(actor_id)
        return 1

    def close(self):
        pass


@pytest.mark.parametrize(
    "broken",
    [
        None,
        "session_file_dangling_symlink",
        "history_is_directory",
        "history_directory_read_only",
        "history_directory_sticky_and_file_not_owned",
        "run_history_read_only",
        "run_history_wal_read_only",
        "run_history_shm_is_directory",
        "run_history_journal_is_directory",
        "run_history_wal_symlink_to_writable_file",
        "run_history_journal_dangling_symlink",
        "run_history_symlink_target_shm_is_directory",
        pytest.param(
            "run_history_foreign_in_sticky_directory", marks=_protected_regular
        ),
        "db_directory_read_only",
        "db_directory_sticky_and_journal_not_owned",
        "proposals_is_fifo",
        "proposals_is_device_symlink",
        "proposals_shm_read_only",
        "session_file_is_fifo",
        "session_file_unreadable",
        "session_lock_is_directory",
        "session_lock_read_only",
        "session_lock_dangling_symlink",
        pytest.param(
            "session_lock_foreign_in_sticky_directory", marks=_protected_regular
        ),
        "sessions_directory_read_only",
        "sessions_directory_sticky_and_file_not_owned",
        "sessions_directory_sticky_and_leftover_not_owned",
        "merge_log_is_directory",
        "layers_directory_read_only",
        "layers_directory_sticky_and_file_not_owned",
        "merge_records_not_updatable",
    ],
)
def test_cli_runs_every_store_preflight_before_touching_any_store(
    tmp_path, monkeypatch, capsys, broken
):
    """One unusable store target is exit 2 with every store unchanged; else all erase."""
    monkeypatch.delenv("AGENTS_RUN_HISTORY_DB", raising=False)
    monkeypatch.delenv("AGENTS_GOVERNANCE_DB", raising=False)
    for name in ("history", "db", "sessions", "graph"):
        (tmp_path / name).mkdir()
    history = tmp_path / "history" / "history.ndjson"
    history.write_text(json.dumps({"actor": ACTOR}) + "\n")
    runs = SqliteExecutionStore(tmp_path / "db" / "runs.db")
    proposals = SqliteProposalStore(tmp_path / "db" / "proposals.db")
    _run(runs)
    _proposal(proposals)
    runs.close()
    proposals.close()
    controls = FunctionControls(tmp_path / "db" / "controls.db")
    controls.set_disabled("example", True, actor_id=ACTOR)
    controls.close()
    ledger = ScheduleSlots(tmp_path / "db" / "ledger.db")
    event = types.SimpleNamespace(
        to_webhook_payload=lambda: {"event_id": "e", "origin": {}}
    )
    ledger.enqueue_event("example", event, {"actor": ACTOR}, graph_id="g")
    ledger.close()
    sessions = tmp_path / "sessions"
    FileSessionPersistenceBackend(sessions).save(
        {"id": "1234-5678", "activity_log": [{"id": "a", "actor": ACTOR}]}
    )
    graph = FileGraphPersistenceBackend(
        tmp_path / "graph" / "graph.json", staged_sessions=True
    )
    graph.save_graph_data({"nodes": [], "edges": []})
    graph.record_staged("1234-5678")
    graph.stage("1234-5678", [_layer_entry("node-a", ACTOR)])
    merge_log = tmp_path / "graph" / "graph.merges.ndjson"
    db = tmp_path / "db"
    opened = _owner_permissions(monkeypatch)
    if broken == "session_file_dangling_symlink":
        # load() skips it, so the erasure has nothing to open there.
        (sessions / "2222-3333.json").symlink_to(tmp_path / "missing.json")
    elif broken == "history_is_directory":
        history.unlink()
        history.mkdir()
    elif broken == "history_directory_read_only":
        history.parent.chmod(0o555)
    elif broken == "history_directory_sticky_and_file_not_owned":
        history.parent.chmod(0o1777)
        # An owner of neither the directory nor the file, root or not.
        monkeypatch.setattr(os, "geteuid", lambda: 4242)
    elif broken == "run_history_read_only":
        (db / "runs.db").chmod(0o444)
    elif broken == "run_history_wal_read_only":
        (db / "runs.db-wal").write_bytes(b"")
        (db / "runs.db-wal").chmod(0o444)
    elif broken == "run_history_shm_is_directory":
        (tmp_path / "db" / "runs.db-shm").mkdir()
    elif broken == "run_history_journal_is_directory":
        (db / "runs.db-journal").mkdir()
    elif broken == "run_history_wal_symlink_to_writable_file":
        (tmp_path / "wal").write_bytes(b"")
        (db / "runs.db-wal").symlink_to(tmp_path / "wal")
    elif broken == "run_history_journal_dangling_symlink":
        (db / "runs.db-journal").symlink_to(tmp_path / "missing-journal")
    elif broken == "db_directory_read_only":
        db.chmod(0o555)
    elif broken == "db_directory_sticky_and_journal_not_owned":
        (db / "runs.db-journal").write_bytes(b"")
        db.chmod(0o1777)
        monkeypatch.setattr(os, "geteuid", lambda: 4242)
    elif broken == "run_history_symlink_target_shm_is_directory":
        # SQLite keeps the sidecars of a symlinked database beside its target.
        (tmp_path / "target").mkdir()
        (tmp_path / "db" / "runs.db").rename(tmp_path / "target" / "runs.db")
        (tmp_path / "db" / "runs.db").symlink_to(tmp_path / "target" / "runs.db")
        (tmp_path / "target" / "runs.db-shm").mkdir()
    elif broken == "run_history_foreign_in_sticky_directory":
        db.chmod(0o1777)
        os.chown(db / "runs.db", 4242, 4242)
    elif broken == "proposals_is_fifo":
        (tmp_path / "db" / "proposals.db").unlink()
        os.mkfifo(tmp_path / "db" / "proposals.db")
    elif broken == "proposals_is_device_symlink":
        (db / "proposals.db").unlink()
        (db / "proposals.db").symlink_to(os.devnull)
    elif broken == "proposals_shm_read_only":
        (db / "proposals.db-shm").write_bytes(b"")
        (db / "proposals.db-shm").chmod(0o444)
    elif broken == "session_file_is_fifo":
        os.mkfifo(sessions / "2222-3333.json")
    elif broken == "session_lock_is_directory":
        (sessions / ".sessions.lock").unlink()
        (sessions / ".sessions.lock").mkdir()
    elif broken == "session_lock_read_only":
        (sessions / ".sessions.lock").chmod(0o444)
    elif broken == "session_lock_dangling_symlink":
        (sessions / ".sessions.lock").unlink()
        (sessions / ".sessions.lock").symlink_to(tmp_path / "missing.lock")
    elif broken == "session_lock_foreign_in_sticky_directory":
        sessions.chmod(0o1777)
        os.chown(sessions / ".sessions.lock", 4242, 4242)
    elif broken == "sessions_directory_read_only":
        sessions.chmod(0o555)
    elif broken == "sessions_directory_sticky_and_file_not_owned":
        sessions.chmod(0o1777)
        monkeypatch.setattr(os, "geteuid", lambda: 4242)
    elif broken == "sessions_directory_sticky_and_leftover_not_owned":
        # The leftover temp file is the only file the directory replaces.
        (sessions / "1234-5678.json").unlink()
        (sessions / "session_tmp.json").write_text("{}")
        sessions.chmod(0o1777)
        monkeypatch.setattr(os, "geteuid", lambda: 4242)
    elif broken == "merge_log_is_directory":
        merge_log.unlink(missing_ok=True)
        merge_log.mkdir()
    elif broken == "layers_directory_read_only":
        graph.layers_path.parent.chmod(0o555)
    elif broken == "layers_directory_sticky_and_file_not_owned":
        graph.layers_path.parent.chmod(0o1777)
        monkeypatch.setattr(os, "geteuid", lambda: 4242)
    fake_module = types.ModuleType("backend.core.postgres_backend")
    fake_module.PostgresMergeRecords = _FakeMergeRecords
    fake_module.PostgresLayerEntries = _FakeMergeRecords
    monkeypatch.setitem(sys.modules, "backend.core.postgres_backend", fake_module)
    fake_history = types.ModuleType("backend.core.postgres_history")
    fake_history.PostgresHistoryErasure = _FakeMergeRecords
    monkeypatch.setitem(sys.modules, "backend.core.postgres_history", fake_history)
    monkeypatch.setattr(_FakeMergeRecords, "made", [], raising=False)
    monkeypatch.setattr(
        _FakeMergeRecords,
        "refuse",
        broken == "merge_records_not_updatable",
        raising=False,
    )
    monkeypatch.setenv("GRAPH_POSTGRES_DSN", "postgresql://localhost/graph")
    before = _tree(tmp_path)
    # Mode 0o200 after the snapshot: _tree cannot read the file unless root.
    if broken == "session_file_unreadable":
        (sessions / "1234-5678.json").chmod(0o200)
    args = ["--actor-id", ACTOR, "--replacement-token", TOKEN]
    args += ["--history-path", str(history), "--sessions-dir", str(sessions)]
    args += ["--run-history-db", str(tmp_path / "db" / "runs.db")]
    args += ["--governance-db", str(tmp_path / "db" / "proposals.db")]
    args += ["--function-controls-db", str(tmp_path / "db" / "controls.db")]
    args += ["--schedule-ledger-db", str(tmp_path / "db" / "ledger.db")]
    args += ["--layers-path", str(graph.layers_path), "--postgres-schema", "public"]
    try:
        code = main(args)
    finally:
        for directory in (history.parent, db, sessions, graph.layers_path.parent):
            directory.chmod(0o755)
        if broken == "session_file_unreadable":
            (sessions / "1234-5678.json").chmod(0o644)
    captured = capsys.readouterr()
    assert ACTOR not in captured.out + captured.err
    if broken in (None, "session_file_dangling_symlink"):
        assert code == 0
        assert set(json.loads(captured.out)["counts"].values()) == {1}
        # Merge records, pending layer entries and history, each erased once.
        assert [made.erased for made in _FakeMergeRecords.made] == [[ACTOR]] * 3
    else:
        assert code == 2
        assert captured.out == ""
        assert _tree(tmp_path) == before
        assert all(not made.erased for made in _FakeMergeRecords.made)
        assert os.devnull not in opened


@pytest.mark.parametrize("store", ["PostgresMergeRecords", "PostgresLayerEntries"])
def test_postgres_erasure_binds_actor_and_token_as_parameters(store):
    """The UPDATE names its table by Identifier and binds the actor and the
    token to its Placeholders, never composing either into the statement."""
    pg = pytest.importorskip("backend.core.postgres_backend")
    sql = pytest.importorskip("psycopg.sql")
    table = sql.Identifier("schema", getattr(pg, store)._TABLE)
    statement, values = getattr(pg, store).statement(table, ACTOR, TOKEN)
    parts = list(statement)
    assert table in parts
    assert sum(isinstance(part, sql.Placeholder) for part in parts) == len(values)
    assert {value.obj for value in values} == {ACTOR, TOKEN}
    assert sql.Literal(ACTOR) not in parts and sql.Literal(TOKEN) not in parts


def _crashed_wal_copy(store_cls, source, target):
    """Copy a store while it is open, leaving a -wal and no clean shutdown."""
    store = store_cls(source)
    try:
        if store_cls is SqliteProposalStore:
            _proposal(store)
        else:
            _run(store)
        assert (source.parent / f"{source.name}-wal").stat().st_size > 0
        target.write_bytes(source.read_bytes())
        (target.parent / f"{target.name}-wal").write_bytes(
            (source.parent / f"{source.name}-wal").read_bytes()
        )
    finally:
        store.close()


@pytest.mark.parametrize("matches", [True, False])
def test_schema_probe_with_leftover_wal_leaves_sidecars_untouched(
    tmp_path, monkeypatch, capsys, matches
):
    """With a pending WAL the probe neither creates -shm nor changes any file."""
    monkeypatch.delenv("AGENTS_RUN_HISTORY_DB", raising=False)
    monkeypatch.delenv("AGENTS_GOVERNANCE_DB", raising=False)
    live = tmp_path / "live"
    live.mkdir()
    store_dir = tmp_path / "store"
    store_dir.mkdir()
    target = store_dir / "target.db"
    store_cls = SqliteProposalStore if matches else SqliteExecutionStore
    _crashed_wal_copy(store_cls, live / "source.db", target)
    before = _cli_store_bytes(store_dir)
    assert (
        actor_attribution._sqlite_schema_matches(
            str(target), "proposals", proposal_schema_version
        )
        is matches
    )
    assert _cli_store_bytes(store_dir) == before
    if not matches:
        args = ["--actor-id", ACTOR, "--replacement-token", TOKEN]
        assert main(args + ["--governance-db", str(target)]) == 2
        assert capsys.readouterr().out == ""
        assert _cli_store_bytes(store_dir) == before
