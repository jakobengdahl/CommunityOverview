# covers: backend/functions/operation_routes.py, backend/functions/invocation.py
"""Listing, dry runs and redelivery of user functions (contract §11.2)."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from backend.agents.execution import RetryPolicy, SqliteExecutionStore
from backend.api_host.middleware import AUTHENTICATED_ACTOR_SCOPE_KEY
from backend.functions import invocation
from backend.functions.controls import FunctionControls
from backend.functions.operation_routes import register_operation_routes
from backend.functions.runner import FunctionRunResult, RunnerProbe
from backend.functions.schedule_slots import ScheduleSlots
from backend.functions.scheduler import FunctionScheduler
from backend.runtime.authorization import (
    GRAPH_ACTION_ADMIN,
    GraphAccessNarrowing,
    GraphAuthorizationDecision,
)
from backend.service import GraphService

TRIGGER = {
    "kind": "graph_change",
    "node_types": ["Task"],
    "fields": ["name", "metadata.note"],
}
MANIFEST = {
    "contract_version": "6",
    "id": "example",
    "version": "1.0.0",
    "name": "Example",
    "runtime": "python",
    "entry_point": "main.py",
    "triggers": [{"kind": "manual"}, {"kind": "webhook"}, TRIGGER],
    "grants": ["graph:read", "graph:write"],
    "input_schema": {"type": "object"},
}


def install(root, function_id, **changes):
    package = root / function_id
    package.mkdir(parents=True)
    (package / "main.py").write_text("pass")
    manifest = {**MANIFEST, "id": function_id, **changes}
    (package / "function.json").write_text(json.dumps(manifest))


@pytest.fixture
def app(tmp_path, monkeypatch, storage):
    root = tmp_path / "functions"
    install(root, "example")

    class Hook:
        def evaluate(self, context):
            admin = context.actor["actor_id"] == "admin"
            return GraphAuthorizationDecision(
                allowed=admin or context.action != GRAPH_ACTION_ADMIN,
                graph_access=GraphAccessNarrowing(
                    enabled=True, include_graph_ids=("g",)
                ),
            )

    graph = GraphService(storage, authorization_hook=Hook())
    store = SqliteExecutionStore(
        tmp_path / "history.db", retry_policy=RetryPolicy(max_attempts=1)
    )
    controls = FunctionControls(tmp_path / "controls.db", failure_threshold=1)
    service = invocation.FunctionInvocationService(
        graph,
        store,
        root=root,
        enabled={"example": ["graph:read", "graph:write"]},
        runner=SimpleNamespace(probe=lambda: RunnerProbe("full", (), ("python",))),
        controls=controls,
    )
    service.schedule_graph_bindings = {"example": "g"}
    service.webhook_graph_bindings = {"example": "g"}
    slots = ScheduleSlots(tmp_path / "slots.db", rate_limit=1)
    sensitive = {}
    FunctionScheduler(
        service, slots, {"example": "g"}, sensitive_fields=lambda: sensitive
    )
    ran = SimpleNamespace(calls=[], envelopes=[], answers=[], result=None)

    def run(runner, spec, broker, envelope):
        ran.envelopes.append(envelope)
        ran.answers = [
            broker.handle_request(
                {"id": 1, "params": {"name": name, "arguments": arguments}}
            )
            for name, arguments in ran.calls
        ]
        return ran.result or FunctionRunResult(
            "succeeded", output={}, tool_calls=broker.tool_calls
        )

    monkeypatch.setattr(invocation, "run_function", run)
    web, router = FastAPI(), APIRouter()
    register_operation_routes(router, service)
    web.include_router(router)

    @web.middleware("http")
    async def bind(request, call_next):
        request.scope[AUTHENTICATED_ACTOR_SCOPE_KEY] = {
            "actor_id": request.headers.get("actor", "admin")
        }
        return await call_next(request)

    yield SimpleNamespace(
        client=TestClient(web),
        service=service,
        slots=slots,
        ran=ran,
        root=root,
        graph=graph,
        sensitive=sensitive,
    )
    slots.close()
    store.close()
    controls.close()


def deliver(app, name="evt"):
    """A captured change; returns the delivery's id."""
    data = {"id": "n", "type": "Task", "name": "New", "metadata": {"note": "private"}}
    data["metadata"]["origin_graph_id"] = "g"
    entity = {
        "kind": "node",
        "id": "n",
        "type": "Task",
        "data": {"before": {**data, "name": "Old"}, "after": data, "patch": {}},
    }
    event = SimpleNamespace(
        origin=SimpleNamespace(event_origin="ui"),
        to_webhook_payload=lambda: {"event_id": name, "origin": {}, "entity": entity},
    )
    app.service.scheduler.on_graph_event(event)
    return app.slots.graph_deliveries("example", "g")[0]["id"]


def tick(app, seconds):
    """One dispatch, ``seconds`` from now."""
    app.slots.dispatch(
        app.service,
        "worker",
        now=datetime.now(timezone.utc) + timedelta(seconds=seconds),
        lease_seconds=60,
        graph_event_filter=app.service.scheduler._filter_graph_event,
        actor_binding={
            "actor_id": "function_schedule:example",
            "actor_type": "function_schedule",
            "graph_id": "g",
        },
    )


def test_listing_reports_every_validation_state_to_an_admin_only(app):
    install(app.root, "broken", contract_version="99")
    install(app.root, "schema", input_schema={"type": "nonsense"})
    install(app.root, "waiting")
    app.service.enabled["partial"] = ["graph:read"]
    install(app.root, "partial")
    app.service.enabled["missing"] = []
    app.service.set_disabled("example", True)

    listed = app.client.get("/functions").json()["functions"]
    assert {item["id"]: item["state"] for item in listed} == {
        "broken": "invalid",
        "example": "disabled",
        "missing": "invalid",
        "partial": "not_enabled",
        "schema": "invalid",
        "waiting": "not_enabled",
    }
    by_id = {item["id"]: item for item in listed}
    assert by_id["partial"]["missing_grants"] == ["graph:write"]
    assert all(by_id[name]["error"] for name in ("broken", "missing", "schema"))
    stranger = app.client.get("/functions", headers={"actor": "x"}).json()
    assert stranger == {"functions": []}


def test_a_dry_run_answers_writes_without_making_them(app):
    app.graph.add_nodes(
        [
            {
                "id": "n1",
                "type": "Actor",
                "name": "Before",
                "metadata": {"origin_graph_id": "g", "kept": 1},
            }
        ],
        [],
    )
    before = app.graph.get_node_details("n1")
    update = {"name": "After", "metadata": {"added": 2}}
    app.ran.calls = [
        ("graph.add", {"nodes": [{"type": "Actor", "name": "Extra"}]}),
        (
            "graph.update_node",
            {"node_id": "n1", "updates": update, "metadata_merge": True},
        ),
        ("graph.update_node", {"node_id": "absent", "updates": {"name": "x"}}),
        ("graph.search", {"query": "Extra"}),
    ]
    run = app.client.post("/functions/example/dry-run", json={"trigger": "webhook"})
    assert run.json()["status"] == "succeeded" and run.json()["dry_run"]
    added, updated, absent, found = app.ran.answers
    assert added["result"]["added_node_ids"] == [added["result"]["nodes"][0]["id"]]
    assert updated["result"]["node"]["name"] == "After"
    assert updated["result"]["node"]["metadata"]["kept"] == 1
    assert absent["error"]["data"]["code"] == "tool_failed"
    assert [node["name"] for node in found["result"]["nodes"]] == ["Before"]
    assert app.graph.get_node_details("n1") == before
    proposed = run.json()["proposed_writes"]
    assert [item["tool"] for item in proposed] == [
        "graph.add",
        "graph.update_node",
        "graph.update_node",
    ]
    assert proposed[1]["arguments"]["updates"] == update
    # Readers of run history may lack access to the graph.
    recorded = app.service.store.get(run.json()["id"])
    assert "Extra" not in json.dumps([recorded.payload, recorded.result])


def test_a_dry_run_is_neither_counted_nor_held_by_the_circuit(app):
    app.ran.result = FunctionRunResult("failed", "function_error")
    entity = {"type": "Task", "id": "made-up"}
    body = {"trigger": "graph_change", "entity": entity}
    for _ in range(2):
        run = app.client.post("/functions/example/dry-run", json=body).json()
        assert run["status"] == "failed"
    assert app.service.controls.open_circuits() == set()
    app.service.controls.record_outcome("example", "graph_change", False)
    app.ran.result = None
    run = app.client.post("/functions/example/dry-run", json=body).json()
    assert run["status"] == "succeeded"
    assert app.ran.envelopes[-1]["entity"] == entity
    app.service.set_disabled("example", True)
    run = app.client.post("/functions/example/dry-run", json=body).json()
    assert run["error"]["code"] == "disabled"


@pytest.mark.parametrize("trigger", ["webhook", "graph_change"])
def test_only_an_admin_dry_runs_an_automatic_trigger(app, trigger):
    body = {"trigger": trigger}
    if trigger == "graph_change":
        body["delivery_id"] = deliver(app)
    path, stranger = "/functions/example/dry-run", {"actor": "x"}
    assert app.client.post(path, json=body, headers=stranger).status_code == 403
    assert not app.ran.envelopes
    assert app.client.post(path, json=body).json()["status"] == "succeeded"
    assert app.client.post(path, json={}, headers=stranger).status_code == 200


@pytest.mark.parametrize(
    "body,status",
    [
        ({"trigger": "graph_change"}, 422),
        ({"trigger": "graph_change", "entity": {}, "delivery_id": "x"}, 422),
        ({"trigger": "manual", "entity": {"id": "n"}}, 422),
        ({"trigger": "graph_change", "delivery_id": "absent"}, 404),
        ({"input": {"text": "x" * 70_000}}, 413),
    ],
)
def test_a_dry_run_refuses_a_malformed_request(app, body, status):
    assert app.client.post("/functions/example/dry-run", json=body).status_code == (
        status
    )
    assert not app.ran.envelopes


def test_a_captured_delivery_is_filtered_by_the_schema_of_today(app):
    body = {"trigger": "graph_change", "delivery_id": deliver(app)}
    path = "/functions/example/dry-run"
    app.client.post(path, json=body)
    assert "private" in json.dumps(app.ran.envelopes[-1])
    app.sensitive["Task"] = ["metadata"]
    # The trigger now asks for a sensitive field, so nothing is delivered.
    assert app.client.post(path, json=body).status_code == 409


def test_a_failed_delivery_is_replayed_once_per_request_and_keeps_its_record(app):
    app.ran.result = FunctionRunResult("failed", "function_error")
    failed = deliver(app)
    tick(app, 1)
    app.service.controls.reset_circuit("example")
    app.ran.result = None
    listed = app.client.get("/functions/example/deliveries?state=dead_letter").json()
    assert [item["id"] for item in listed["deliveries"]] == [failed]
    assert "private" not in json.dumps(listed)

    path = f"/functions/example/deliveries/{failed}/replay"
    assert app.client.post(path, headers={"actor": "x"}).status_code == 403
    first, second = app.client.post(path), app.client.post(path)
    assert (first.status_code, first.json()["replay_of"]) == (202, failed)
    assert first.json()["id"] == second.json()["id"]
    # The rate limit delays it, although it was already used up.
    tick(app, 2)
    assert len(app.ran.envelopes) == 1
    tick(app, 62)
    tick(app, 130)
    assert len(app.ran.envelopes) == 2
    assert app.ran.envelopes[0]["entity"] == app.ran.envelopes[1]["entity"]
    replayed = app.slots.graph_delivery("example", "g", first.json()["id"])
    assert replayed.state.value == "succeeded"
    assert app.slots.graph_delivery("example", "g", failed).state.value == (
        "dead_letter"
    )
    actions = app.service.controls.describe("example")["events"]
    assert {event["actor_id"] for event in actions if event["action"] == "replay"} == {
        "admin"
    }
    # A delivery that succeeded is never repeated.
    path = f"/functions/example/deliveries/{replayed.id}/replay"
    assert app.client.post(path).status_code == 409


def test_a_replay_waits_until_the_function_can_run(app):
    delivery = deliver(app)
    path = f"/functions/example/deliveries/{delivery}/replay"
    assert app.client.post(path).status_code == 409  # still pending
    app.service.set_disabled("example", True)
    tick(app, 1)
    assert app.client.post(path).status_code == 409  # disabled
    app.service.set_disabled("example", False)
    assert app.client.post(path).status_code == 202


def test_deliveries_of_another_graph_or_function_are_not_found(app):
    delivery = deliver(app)
    app.service.scheduler.graph_bindings["example"] = "other"
    assert app.client.get("/functions/example/deliveries").json() == {"deliveries": []}
    path = f"/functions/example/deliveries/{delivery}/replay"
    assert app.client.post(path).status_code == 404
    app.service.scheduler.graph_bindings["example"] = "g"
    assert app.slots.graph_delivery("second", "g", delivery) is None
