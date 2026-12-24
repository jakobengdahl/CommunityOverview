# covers: backend/functions/redaction.py, backend/functions/scheduler.py
"""Attacks and failures end to end: the threats of user-functions-triggers.md."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.agents.execution import RetryPolicy, SqliteExecutionStore
from backend.agents.run_history import function_run_to_dict
from backend.functions import invocation
from backend.functions.redaction import REDACTED, Redactor, host_secrets
from backend.functions.runner import (
    FunctionRunResult,
    HardenedSubprocessRunner,
    RunnerProbe,
)
from backend.functions.schedule_slots import ScheduleSlots
from backend.functions.scheduler import FunctionScheduler
from backend.runtime.authorization import (
    GraphAccessNarrowing,
    GraphAuthorizationDecision,
)
from backend.service import GraphService

SECRET = 'correct-horse"battery'
MANIFEST = {
    "contract_version": "6",
    "version": "1.0.0",
    "name": "Example",
    "runtime": "python",
    "entry_point": "main.py",
    "triggers": [{"kind": "manual"}],
    "grants": ["graph:read", "graph:write"],
    "input_schema": {"type": "object"},
}


@pytest.fixture
def host(tmp_path, storage):
    """``start(name=manifest changes)`` returns a service with those functions."""
    hook = SimpleNamespace(
        evaluate=lambda context: GraphAuthorizationDecision(
            allowed=True,
            graph_access=GraphAccessNarrowing(enabled=True, include_graph_ids=("g",)),
        )
    )
    store = SqliteExecutionStore(
        tmp_path / "history.db", retry_policy=RetryPolicy(max_attempts=1)
    )
    slots = ScheduleSlots(tmp_path / "slots.db", rate_limit=20)

    def start(source="", runner=None, **functions):
        for name, changes in functions.items():
            package = tmp_path / name
            package.mkdir()
            (package / "main.py").write_text(source)
            (package / "function.json").write_text(
                json.dumps({**MANIFEST, "id": name, **changes})
            )
        service = invocation.FunctionInvocationService(
            GraphService(storage, authorization_hook=hook),
            store,
            root=tmp_path,
            enabled={name: MANIFEST["grants"] for name in functions},
            runner=runner
            or SimpleNamespace(probe=lambda: RunnerProbe("full", (), ("python",))),
        )
        bindings = {name: "g" for name in functions}
        storage.add_system_listener(
            FunctionScheduler(service, slots, bindings).on_graph_event
        )
        return service

    yield SimpleNamespace(start=start, slots=slots, storage=storage)
    slots.close()
    store.close()


def dispatch(service, minutes):
    """Run what is due ``minutes`` from now, and return how many ran."""
    start = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    for index in range(1000):
        done = service.scheduler.slots.dispatch(
            service,
            "worker",
            now=start + timedelta(milliseconds=index),
            lease_seconds=60,
            graph_event_filter=service.scheduler._filter_graph_event,
            actor_binding={
                "actor_id": "function_schedule",
                "actor_type": "function_schedule",
                "graph_id": "g",
            },
        )
        if done is None and not pending(service, start + timedelta(seconds=1)):
            return
    raise AssertionError("The scheduler never became idle")


def pending(service, before):
    return service.scheduler.slots._store._conn.execute(
        "SELECT COUNT(*) FROM schedule_jobs WHERE state = 'pending' AND run_at <= ?"
        " AND id NOT IN (SELECT job_id FROM schedule_held)",
        (before.timestamp(),),
    ).fetchone()[0]


def states(host, function_id):
    listed = host.slots.graph_deliveries(function_id, "g", limit=1000)
    return [(item["state"], item["reason"]) for item in listed]


# --- secret leakage -----------------------------------------------------------


def test_a_run_record_holds_no_host_secret_the_function_reports(host, monkeypatch):
    monkeypatch.setenv("SAMPLE_API_KEY", SECRET)
    source = """
import json, sys
envelope = json.loads(sys.stdin.readline())["params"]
secret = envelope["invocation"]["input"]["found"]
print("key=" + secret, json.dumps(secret), file=sys.stderr)
kind = envelope["invocation"]["input"]["kind"]
result = (
    {"status": "error", "error": {"code": secret, "message": "bad " + secret}}
    if kind == "error"
    else {"status": "ok", "output": {"nested": [{secret: "x" + secret}]}}
)
print(json.dumps({"jsonrpc": "2.0", "method": "result", "params": result}))
"""
    service = host.start(source, HardenedSubprocessRunner(), leaky={})
    for kind, status in (("error", "failed"), ("output", "succeeded")):
        job = service.invoke(
            "leaky",
            {"found": SECRET, "kind": kind},
            actor_binding={"actor_id": "a"},
        )
        run = function_run_to_dict(job)
        assert run["status"] == status, run
        assert run["log"].startswith(f"key={REDACTED} ")
        stored = json.dumps([job.payload, job.result, job.last_error])
        assert "battery" not in stored
    assert run["output"] == {"nested": [{REDACTED: "x" + REDACTED}]}


@pytest.mark.parametrize(
    "text,kept",
    [
        ("Authorization: Bearer abc.def-123456", "Authorization: Bearer "),
        ("https://user:hunter22@example.org/x", "https://"),
        ("ghp_" + "a" * 36, ""),
        ("-----BEGIN PRIVATE KEY-----\nMIIabc", ""),
        ("eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl", ""),
    ],
)
def test_a_log_loses_text_shaped_like_a_credential(text, kept):
    suffix = "@example.org/x" if "example" in text else ""
    assert Redactor([]).text(text) == kept + REDACTED + suffix


def test_a_secret_cut_off_with_the_log_is_still_removed():
    redactor = Redactor(host_secrets({"DB_PASSWORD": "hunter2-hunter2"}))
    assert redactor.text("tried hunter2-h", cut=True) == "tried " + REDACTED
    assert redactor.text("tried hunter2-h") == "tried hunter2-h"


def test_only_credentials_are_taken_for_secrets():
    found = host_secrets(
        {
            "DATABASE_URL": "postgresql://app:p%40ssword1@db/app",
            "SERVICE_TOKEN_CURRENT": "token-value",
            "SHORT_KEY": "abc",
            "HOME": "/home/application",
        }
    )
    assert set(found) == {"p%40ssword1", "p@ssword1", "p%2540ssword1", "token-value"}


# --- event storms -------------------------------------------------------------


def writes_back(monkeypatch, ran):
    """Every run renames the node it was told about, which is a new change."""

    def run(runner, spec, broker, envelope):
        ran.append(broker.context.function_id)
        arguments = {"node_id": "n", "updates": {"name": f"Change {len(ran)}"}}
        answer = broker.handle_request(
            {"id": 1, "params": {"name": "graph.update_node", "arguments": arguments}}
        )
        assert "result" in answer, answer
        return FunctionRunResult("succeeded", output={})

    monkeypatch.setattr(invocation, "run_function", run)


TASK_CHANGE = {
    "triggers": [{"kind": "graph_change", "node_types": ["Task"], "fields": ["name"]}]
}


def add_task(host, node_id="n"):
    from backend.core import Node

    host.storage.add_nodes(
        [Node(id=node_id, type="Task", name="New", metadata={"origin_graph_id": "g"})],
        [],
    )


def test_functions_that_trigger_each_other_stop_at_the_chain_limit(host, monkeypatch):
    ran = []
    writes_back(monkeypatch, ran)
    service = host.start(ping=TASK_CHANGE, pong=TASK_CHANGE)
    add_task(host)
    dispatch(service, 1)
    # Two chains, one started by each function, of depth 0 up to the limit.
    assert len(ran) == 2 * (service.chain_depth_limit + 1)
    assert set(ran) == {"ping", "pong"}


def test_a_burst_of_changes_is_held_to_the_rate_and_spares_others(host, monkeypatch):
    ran = []

    def run(runner, spec, broker, envelope):
        ran.append(broker.context.function_id)
        return FunctionRunResult("succeeded", output={})

    monkeypatch.setattr(invocation, "run_function", run)
    schedule = {"triggers": [{"kind": "schedule", "interval_seconds": 60}]}
    service = host.start(flooded=TASK_CHANGE, quiet=schedule)
    for index in range(100):
        add_task(host, f"n{index}")
    host.slots.enqueue("quiet", datetime.now(timezone.utc))
    dispatch(service, 1)
    assert ran.count("flooded") == host.slots.rate_limit
    assert ran.count("quiet") == 1
    outcomes = states(host, "flooded")
    assert len(outcomes) == 100
    assert sum(state == "cancelled" for state, _ in outcomes) == 80


# --- requests and writes outside the function's reach ---------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data",
        "http://127.0.0.1:8000/api/export",
        "http://[::1]/",
        "http://10.0.0.5/hook",
        "http://localhost/hook",
        "file:///etc/passwd",
    ],
)
def test_a_function_cannot_make_the_host_call_an_internal_address(
    host, monkeypatch, url
):
    answers = []

    def run(runner, spec, broker, envelope):
        node = {
            "type": "EventSubscription",
            "name": "Hook",
            "metadata": {"filters": {}, "delivery": {"webhook_url": url}},
        }
        call = {"name": "graph.add", "arguments": {"nodes": [node]}}
        answers.append(broker.handle_request({"id": 1, "params": call}))
        return FunctionRunResult("succeeded", output={})

    monkeypatch.setattr(invocation, "run_function", run)
    service = host.start(caller={})
    service.invoke("caller", {}, actor_binding={"actor_id": "a", "graph_id": "g"})
    assert answers[0]["error"]["data"]["code"] == "tool_failed"
    assert not host.storage.nodes


# --- failures of the host -------------------------------------------------------


def test_a_crash_of_the_runner_ends_the_run_and_frees_the_function(host, monkeypatch):
    def crash(*args):
        raise RuntimeError(f"could not start with {SECRET}")

    monkeypatch.setattr(invocation, "run_function", crash)
    service = host.start(example={})
    for _ in range(2):
        job = service.invoke("example", {}, actor_binding={"actor_id": "a"})
        assert function_run_to_dict(job)["error"]["code"] == "runner_lost"
        assert "battery" not in json.dumps([job.result, job.last_error])


def test_a_delivery_whose_run_crashed_is_not_run_again(host, monkeypatch):
    calls = []

    def crash(*args):
        calls.append(1)
        raise OSError("disk full")

    monkeypatch.setattr(invocation, "run_function", crash)
    service = host.start(example=TASK_CHANGE)
    add_task(host)
    dispatch(service, 1)
    dispatch(service, 5)
    assert len(calls) == 1
    assert [state for state, _ in states(host, "example")] == ["dead_letter"]
