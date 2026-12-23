# covers: backend/functions/controls.py, backend/functions/control_routes.py
"""Operator controls: kill switch, circuit breaker, cancellation and their audit."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from backend.agents.execution import (
    ExecutionState,
    RetryPolicy,
    SqliteExecutionStore,
)
from backend.agents.run_history import function_run_to_dict
from backend.api_host.middleware import AUTHENTICATED_ACTOR_SCOPE_KEY
from backend.functions import controls as controls_module
from backend.functions import invocation
from backend.functions.control_routes import register_control_routes
from backend.functions.controls import FunctionControls
from backend.functions.runner import FunctionRunResult, RunnerProbe
from backend.functions.schedule_slots import ScheduleSlots
from backend.runtime.authorization import (
    GRAPH_ACTION_ADMIN,
    GraphAuthorizationDecision,
)
from backend.runtime.request_context import (
    GRAPH_SCOPE_ID_HEADER,
    WORKSPACE_ID_HEADER,
    WORKSPACE_KIND_HEADER,
)
from backend.service.actor_erasure import main as erase_main

FAILED = FunctionRunResult("failed", "function_error")
OK = FunctionRunResult("succeeded", output={})


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(value=1_800_000_000.0)
    monkeypatch.setattr(
        controls_module, "time", SimpleNamespace(time=lambda: now.value)
    )
    return now


@pytest.fixture
def host(tmp_path, monkeypatch):
    package = tmp_path / "functions" / "example"
    package.mkdir(parents=True)
    (package / "main.py").write_text("pass")
    (package / "function.json").write_text(
        json.dumps(
            {
                "contract_version": "5",
                "id": "example",
                "version": "1.0.0",
                "name": "Example",
                "runtime": "python",
                "entry_point": "main.py",
                "triggers": [
                    {"kind": "manual"},
                    {"kind": "schedule", "interval_seconds": 60},
                ],
                "grants": ["graph:read"],
            }
        )
    )
    store = SqliteExecutionStore(
        tmp_path / "history.db", retry_policy=RetryPolicy(max_attempts=1)
    )
    hook = Mock()
    hook.evaluate.side_effect = lambda context: GraphAuthorizationDecision(
        allowed=context.action != GRAPH_ACTION_ADMIN
        or context.actor["actor_id"] == "admin"
    )
    execute = Mock(return_value=OK)
    monkeypatch.setattr(invocation, "run_function", execute)
    controls = FunctionControls(
        tmp_path / "controls.db", failure_threshold=2, cooldown_seconds=60
    )
    service = invocation.FunctionInvocationService(
        SimpleNamespace(authorization_hook=hook),
        store,
        root=tmp_path / "functions",
        enabled={"example": ["graph:read"]},
        runner=Mock(probe=Mock(return_value=RunnerProbe("full", (), ("python",)))),
        controls=controls,
    )
    yield service, execute
    store.close()
    controls.close()


def invoke(service, trigger="schedule", actor="operator"):
    job = service.invoke(
        "example",
        {},
        trigger=trigger,
        actor_binding={"actor_id": actor, "graph_id": "graph"},
    )
    return function_run_to_dict(job)


def client(service, actor):
    app = FastAPI()
    router = APIRouter()
    register_control_routes(router, service)
    app.include_router(router)

    @app.middleware("http")
    async def bind(request, call_next):
        request.scope[AUTHENTICATED_ACTOR_SCOPE_KEY] = {
            "actor_id": actor,
            "graph_id": "graph",
        }
        return await call_next(request)

    return TestClient(app)


def hold(execute, during):
    """Run ``during(run_id)`` while a run is in progress; the run then ends as asked."""
    entered, release = Event(), Event()
    seen = {}

    def run(runner, spec, broker, envelope):
        seen["run_id"], seen["broker"] = spec.run_id, broker
        entered.set()
        assert release.wait(5)
        cancelled = broker.context.cancellation.requested
        return FunctionRunResult("cancelled") if cancelled else OK

    execute.side_effect = run

    def drive(call):
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(call)
            try:
                assert entered.wait(5)
                during(seen["run_id"], seen["broker"])
            finally:
                release.set()
            return future.result()

    return drive


def test_repeated_failures_hold_only_that_trigger_until_a_trial_succeeds(host, clock):
    service, execute = host
    execute.return_value = FAILED
    assert [invoke(service)["status"] for _ in range(2)] == ["failed", "failed"]
    held = invoke(service)
    assert (
        service.controls.describe("example")["circuits"][0]["consecutive_failures"] == 2
    )
    assert (held["status"], held["error"]["code"]) == ("rejected", "circuit_open")
    assert execute.call_count == 2
    # A manual run is not held, and does not count either way.
    execute.return_value = OK
    assert invoke(service, "manual")["status"] == "succeeded"
    assert invoke(service)["error"]["code"] == "circuit_open"
    # One failed trial after the cooldown opens the circuit again.
    execute.return_value = FAILED
    clock.value += 61
    assert invoke(service)["status"] == "failed"
    assert invoke(service)["error"]["code"] == "circuit_open"
    clock.value += 61
    execute.return_value = OK
    assert invoke(service)["status"] == "succeeded"
    execute.return_value = FAILED
    assert invoke(service)["status"] == "failed"
    execute.return_value = OK
    assert invoke(service)["status"] == "succeeded"


def test_a_delivery_behind_an_open_circuit_waits_and_then_runs(host, clock, tmp_path):
    service, execute = host
    now = datetime.fromtimestamp(clock.value, timezone.utc)
    slots = ScheduleSlots(tmp_path / "slots.db")

    def dispatch(at):
        return slots.dispatch(
            service,
            "worker",
            actor_binding={"actor_id": "scheduler", "graph_id": "graph"},
            now=at,
            lease_seconds=60,
        )

    try:
        for _ in range(2):
            service.controls.record_outcome("example", "schedule", False)
        slot = slots.enqueue("example", now)
        assert dispatch(now) is None
        assert slots.enqueue("example", now).state == ExecutionState.PENDING
        execute.assert_not_called()
        clock.value += 61
        assert dispatch(now + timedelta(seconds=61)).state == ExecutionState.SUCCEEDED
        assert slots.enqueue("example", now).id == slot.id
        assert slots.enqueue("example", now).state == ExecutionState.SUCCEEDED
    finally:
        slots.close()


def test_disabling_stops_running_and_later_runs_and_survives_a_restart(host, tmp_path):
    service, execute = host
    admin = client(service, "admin")
    path = "/functions/example/controls"

    def disable(run_id, broker):
        assert broker.context.grant_enabled("graph:read")
        response = admin.put(path, json={"disabled": True, "reason": "leaking"})
        assert response.status_code == 200
        assert not broker.context.grant_enabled("graph:read")

    record = function_run_to_dict(
        hold(execute, disable)(
            lambda: service.invoke(
                "example", {}, actor_binding={"actor_id": "operator"}
            )
        )
    )
    assert record["status"] == "cancelled"
    for trigger in ("manual", "schedule"):
        assert invoke(service, trigger)["error"]["code"] == "disabled"
    reopened = FunctionControls(tmp_path / "controls.db")
    try:
        state = reopened.describe("example")
    finally:
        reopened.close()
    assert state["disabled"] and state["disabled_reason"] == "leaking"
    assert [(e["action"], e["actor_id"]) for e in state["events"]] == [
        ("cancel", "admin"),
        ("disable", "admin"),
    ]
    execute.side_effect = None
    admin.put(path, json={"disabled": False})
    assert invoke(service)["status"] == "succeeded"


@pytest.mark.parametrize(
    "actor,allowed", [("operator", 202), ("admin", 202), ("x", 403)]
)
def test_only_the_invoker_or_an_admin_cancels_a_run(host, actor, allowed):
    service, execute = host
    caller = client(service, actor)

    def cancel(run_id, _):
        path = f"/functions/example/runs/{run_id}/cancel"
        assert caller.post(path, json={}).status_code == allowed

    run = hold(execute, cancel)(lambda: invoke(service, "manual"))
    assert run["status"] == ("cancelled" if allowed == 202 else "succeeded")
    # A finished run cannot be cancelled, and a stranger cannot probe for runs.
    done = client(service, "admin").post(
        f"/functions/example/runs/{run['id']}/cancel", json={}
    )
    assert done.status_code == 409
    missing = caller.post("/functions/example/runs/none/cancel", json={})
    assert missing.status_code == (404 if actor == "admin" else 403)


def test_enabling_leaves_a_running_run_alone_and_repeat_cancels_audit_once(host):
    service, execute = host

    def enable(run_id, broker):
        service.set_disabled("example", False)
        assert not broker.context.cancellation.requested
        for _ in range(3):
            assert service.cancel("example", run_id)

    assert hold(execute, enable)(lambda: invoke(service))["status"] == "cancelled"
    actions = [e["action"] for e in service.controls.describe("example")["events"]]
    assert actions == ["cancel", "enable"]


def test_a_cancelled_run_is_not_a_failure(host, clock):
    service, execute = host
    execute.return_value = FunctionRunResult("cancelled")
    assert [invoke(service)["status"] for _ in range(3)] == ["cancelled"] * 3
    assert service.controls.open_circuits() == set()
    # Nor is it a success: the failures around it are still consecutive.
    for status in ("timed_out", "cancelled", "timed_out"):
        execute.return_value = FunctionRunResult(status)
        invoke(service)
    assert service.controls.open_circuits() == {("example", "schedule")}


def test_a_failing_controls_store_does_not_lose_the_run(host, monkeypatch):
    service, _ = host
    monkeypatch.setattr(
        service.controls, "record_outcome", Mock(side_effect=sqlite3.OperationalError)
    )
    assert invoke(service)["status"] == "succeeded"


def test_disabling_waits_for_an_admission_in_progress(host):
    service, _ = host
    with ThreadPoolExecutor(1) as pool:
        with invocation._admission(service.root):
            disabling = pool.submit(service.set_disabled, "example", True)
            with pytest.raises(TimeoutError):
                disabling.result(timeout=0.2)
            assert not service.controls.disabled("example")
        disabling.result(timeout=10)


def test_controls_require_admin_on_every_bound_graph(host):
    service, _ = host
    service.webhook_graph_bindings = {"example": "graph-a"}
    service.schedule_graph_bindings = {"example": "graph-b"}
    service.webhook_token_store = Mock(get=lambda _: {"graph_id": "graph-c"})
    hook = service.graph_service.authorization_hook
    hook.evaluate.side_effect = lambda context: GraphAuthorizationDecision(
        allowed=context.graph_id in granted
    )
    admin = client(service, "admin")
    for granted, status in (
        ({"graph-b", "graph-c"}, 403),
        ({"graph-a", "graph-c"}, 403),
        ({"graph-a", "graph-b"}, 403),
        ({"graph-a", "graph-b", "graph-c"}, 200),
    ):
        assert admin.get("/functions/example/controls").status_code == status
        assert (
            admin.put(
                "/functions/example/controls", json={"disabled": False}
            ).status_code
            == status
        )
        assert (
            admin.post("/functions/example/circuit/reset", json={}).status_code
            == status
        )


def test_a_non_admin_cannot_probe_which_function_ids_exist(host):
    service, _ = host
    outsider, admin = client(service, "x"), client(service, "admin")
    for path in ("/functions/example/controls", "/functions/unknown/controls"):
        assert outsider.get(path).status_code == 403
        assert outsider.put(path, json={"disabled": True}).status_code == 403
    for function_id in ("example", "unknown"):
        reset = f"/functions/{function_id}/circuit/reset"
        assert outsider.post(reset, json={}).status_code == 403
    assert admin.get("/functions/unknown/controls").status_code == 404


def test_resetting_the_circuit_releases_held_runs(host, clock):
    service, execute = host
    execute.return_value = FAILED
    invoke(service), invoke(service)
    admin = client(service, "admin")
    circuit = admin.get("/functions/example/controls").json()["circuits"][0]
    assert circuit["open"] and circuit["consecutive_failures"] == 2
    state = admin.post("/functions/example/circuit/reset", json={}).json()
    assert state["circuits"] == []
    assert state["events"][0]["action"] == "reset_circuit"
    execute.return_value = OK
    assert invoke(service)["status"] == "succeeded"


def test_erasure_replaces_the_actor_of_control_events(tmp_path, capsys):
    path = tmp_path / "controls.db"
    controls = FunctionControls(path)
    controls.set_disabled("example", True, actor_id="person")
    controls.close()
    args = ["--actor-id", "person", "--replacement-token", "erased"]
    assert erase_main([*args, "--function-controls-db", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["function_controls"] == 1
    controls = FunctionControls(path)
    try:
        assert controls.describe("example")["events"][0]["actor_id"] == "erased"
    finally:
        controls.close()


def test_circuits_are_independent(tmp_path, clock):
    controls = FunctionControls(tmp_path / "c.db", failure_threshold=2)
    try:
        controls.record_outcome("a", "schedule", False)
        controls.record_outcome("a", "webhook", True)
        controls.record_outcome("a", "schedule", False)
        assert controls.open_circuits() == {("a", "schedule")}
        opened = controls.describe("a")["circuits"][0]["open_until"]
        clock.value += 10
        for _ in range(2):
            controls.record_outcome("b", "graph_change", False)
        assert controls.describe("a")["circuits"][0]["open_until"] == opened
    finally:
        controls.close()


def test_the_audit_is_bounded_per_function_and_action(tmp_path):
    controls = FunctionControls(tmp_path / "c.db")
    try:
        controls.set_disabled("a", True)
        controls.record_cancel("b", "run")
        for _ in range(controls_module.MAX_EVENTS_PER_ACTION + 5):
            controls.record_cancel("a", "run")
        events = [event["action"] for event in controls.describe("a")["events"]]
        assert events.count("cancel") == controls_module.MAX_EVENTS_PER_ACTION
        assert events.count("disable") == 1
        controls.set_disabled("a", True)
        events = [event["action"] for event in controls.describe("a")["events"]]
        assert events.count("disable") == 2
        assert len(controls.describe("b")["events"]) == 1
    finally:
        controls.close()


def test_the_scope_header_cannot_choose_the_graph_of_an_unbound_function(host):
    service, _ = host
    hook = service.graph_service.authorization_hook
    hook.evaluate.side_effect = lambda context: GraphAuthorizationDecision(
        allowed="mine" in context.scope.values()
    )
    for header in (GRAPH_SCOPE_ID_HEADER, WORKSPACE_ID_HEADER):
        response = client(service, "x").get(
            "/functions/example/controls",
            headers={header: "mine", WORKSPACE_KIND_HEADER: "team"},
        )
        assert response.status_code == 403


@pytest.mark.parametrize(
    "caller",
    [
        {},
        {"actor_id": "a", "actor_type": "agent", "graph_id": "g"},
        {"actor_id": "a", "actor_type": "user", "graph_id": "other"},
    ],
)
def test_a_run_belongs_to_its_exact_actor_and_scope(host, caller):
    service, _ = host
    binding = {"actor_id": "a", "actor_type": "user", "graph_id": "g"}
    job = service.invoke("example", {}, actor_binding=binding)
    assert service.started_by(job, binding)
    assert not service.started_by(job, caller)
    assert not service.started_by(SimpleNamespace(payload={}), caller)
    assert service.function_run("other", job.id) is None


def test_released_graph_changes_wait_for_budget_and_yield_to_new_work(tmp_path):
    now = datetime.now(timezone.utc) + timedelta(seconds=5)
    slots = ScheduleSlots(tmp_path / "slots.db", rate_limit=2)
    held = {("a", "graph_change")}

    def add(name):
        payload = {"event_id": name, "origin": {}}
        event = SimpleNamespace(to_webhook_payload=lambda: payload)
        return slots.enqueue_event("a", event, {"type": "T"}, graph_id="g").id

    def claim(seconds, held=()):
        job = slots.claim_next(
            "worker", now=now + timedelta(seconds=seconds), lease_seconds=60, held=held
        )
        return job and job.id

    try:
        old = [add(f"old-{index}") for index in range(3)]
        first = slots.enqueue("b", now).id
        assert claim(0, held) == first
        assert claim(1, held) is None
        # Newer work of any function goes before the released backlog.
        other = slots.enqueue("b", now + timedelta(seconds=2)).id
        assert [claim(2), claim(3), claim(4), claim(5)] == [other, *old[:2], None]
        # The backlog used the budget, so new deliveries wait: the slot goes
        # first, and a graph change queues behind what was held before it.
        late, slot = add("late"), slots.enqueue("a", now + timedelta(seconds=6)).id
        assert claim(6) is None
        assert claim(64) == slot
        new = [add("new-0"), add("new-1")]
        assert [claim(65), claim(66)] == [new[0], None]
        assert [claim(125), claim(126), claim(127)] == [old[2], late, None]
        assert [claim(186), claim(187)] == [new[1], None]
        # A held slot waits for budget that new work used up, and goes first.
        slot = slots.enqueue("a", now + timedelta(seconds=300)).id
        assert claim(301, {("a", "schedule")}) is None
        new = [add("new-2"), add("new-3")]
        assert [claim(302, {("a", "schedule")}) for _ in new] == new
        old = add("held")
        assert claim(303, held) is None
        # Over budget with new work alone, only new deliveries are skipped.
        dropped = add("new-4")
        assert claim(304) is None
        assert [claim(363), claim(364)] == [slot, old]
        states = dict(slots._store._conn.execute("SELECT id, state FROM schedule_jobs"))
        assert states[dropped] == ExecutionState.CANCELLED.value
    finally:
        slots.close()


def test_host_cli_only_changes_an_existing_controls_database(tmp_path, capsys):
    path = tmp_path / "controls.db"
    other = tmp_path / "other.db"
    ScheduleSlots(other).close()
    before = other.read_bytes()
    for wrong in (path, other):
        with pytest.raises(SystemExit):
            controls_module.main(["disable", "example", "--db", str(wrong)])
    assert not path.exists() and other.read_bytes() == before
    controls = FunctionControls(path)
    try:
        controls_module.main(["disable", "example", "--db", str(path)])
        assert controls.disabled("example")
        assert json.loads(capsys.readouterr().out)["disabled"]
        controls_module.main(["enable", "example", "--db", str(path)])
        assert not controls.disabled("example")
        for _ in range(controls.failure_threshold):
            controls.record_outcome("example", "schedule", False)
        controls_module.main(["reset", "example", "--db", str(path)])
        assert controls.open_circuits() == set()
    finally:
        controls.close()


@pytest.mark.parametrize("name", ["failure_threshold", "cooldown_seconds"])
def test_circuit_settings_are_validated(tmp_path, name):
    with pytest.raises(ValueError):
        FunctionControls(tmp_path / "controls.db", **{name: -1})
