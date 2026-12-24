# covers: backend/functions/redaction.py, backend/functions/scheduler.py
"""Attacks and failures end to end: the threats of user-functions-triggers.md."""

import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from backend.agents.execution import RetryPolicy, SqliteExecutionStore
from backend.agents.run_history import function_run_to_dict
from backend.functions import invocation
from backend.functions.protocol import MAX_ERROR_TEXT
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


# The JSON encoder of Python 3.11 refuses about 1000 levels, and the runner refuses such output first.
@pytest.mark.parametrize("nesting", [1, 800])
def test_redaction_changes_only_the_secret_in_an_output(nesting):
    output = {"a\n": [1.5, None, 'x"y', "é\ud800"], "n": 1234567890}
    leaking = {SECRET: ["x" + SECRET, 1234567890, 'x"y', 1.5]}
    for _ in range(nesting):
        output, leaking = [output], [leaking]
    redactor = Redactor(host_secrets({"A_KEY": SECRET, "PIN_TOKEN": "1234567890"}))
    assert Redactor([]).value(output) is output
    assert Redactor([]).value({"a": SECRET}) == {"a": SECRET}
    redacted = redactor.value(leaking)
    for _ in range(nesting):
        redacted = redacted[0]
    assert redacted == {REDACTED: ["x" + REDACTED, REDACTED, 'x"y', 1.5]}
    # A string that is itself JSON holds the secret escaped.
    body = {"body": json.dumps({"k": SECRET})}
    assert redactor.value(body) == {"body": json.dumps({"k": REDACTED})}


@pytest.mark.parametrize(
    "text,expected",
    [
        ('Authorization: Digest a="b", c="d"\nx', "Authorization: #\nx"),
        ("{'Authorization': '0123abcd'}", "{'Authorization': #"),
        ("Authorization: Bearer abcdefgh\nmore", "Authorization: #\nmore"),
        ("Authorization: 1 -----BEGIN CERTIFICATE----- a", "Authorization: #"),
        ("Authorization: x1 -----BEGIN RSA PRIVATE KEY-----\nMII", "Authorization: ##"),
        ("ssh://" + "a" * 16 + "@example.org", "ssh://#@example.org"),
        ("ssh://" + "a" * 600 + "@example.org", "ssh://#@example.org"),
        ("ssh://" + "a" * 300 + ":b@example.org", "ssh://#@example.org"),
        ("redis://:hunter22@example.org", "redis://#@example.org"),
        ("https://a@b.se:hunter22@example.org", "https://#@example.org"),
        ("https://" + "a" * 20 + ":@example.org", "https://#@example.org"),
        ("https://a:p@ss" + "w" * 600 + "@example.org", "https://#@example.org"),
        ("{'authorization': 'Bearer abcdefgh'} ", "{'authorization': #"),
        ("sent Bearer abc.def-123456", "sent Bearer #"),
        ("Basic dXNlcjpwYXNzd29yZA==", "Basic #"),
        ("https://user:hunter22@example.org/x", "https://#@example.org/x"),
        ("'\\nghp_" + "a" * 36 + "'", "'\\n#'"),
        ("sk-" + "a" * 20, "#"),
        ("xoxb-" + "1" * 12, "#"),
        ("AKIA" + "A" * 16, "#"),
        ("AIza" + "a" * 35, "#"),
        ("eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl", "#"),
        ("-----BEGIN PRIVATE KEY-----\nMIIabc", "#"),
    ],
)
def test_a_log_loses_text_shaped_like_a_credential(text, expected):
    assert Redactor([]).text(text) == expected.replace("#", REDACTED)


@pytest.mark.parametrize(
    "text",
    [
        "Basic validation failed: bearer authentication missing",
        "see https://example.org?mail=a@b.se, cloned ssh://git@example.org/x",
        "Authorization: access denied for user\nLine 2",
        "Authorization:\nretry 3 of 5",
        "Authorization: Bearer credentials missing",
        "task-user-function-safety-observability",
    ],
)
def test_a_log_keeps_ordinary_text(text):
    assert Redactor([]).text(text) == text


@pytest.mark.parametrize(
    "unit",
    ["-eyJ", "eyJ", "\\neyJaaaaaaaa.", "sk-", "Bearer ", "bearer a", "a://", "Basic\n"]
    + ["a://b:"]
    + ["-----BEGIN PRIVATE KEY-----", "Authorization: a ", "hunter2-"],
)
def test_no_log_makes_redaction_slow(unit):
    redactor = Redactor(["hunter2-hunter2"])
    started = time.perf_counter()
    redactor.text(unit * (256 * 1024 // len(unit)), cut=True)
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize(
    "secret,unit",
    [
        ("\\" * 20 + "password", "\\"),
        ("\\" * 20 + "password", "%5C"),
        ('\\"' * 8 + "password", '\\\\"'),
    ],
)
def test_backslashes_in_a_host_secret_keep_redaction_linear(secret, unit):
    redactor = Redactor([secret])
    log = unit * (256 * 1024 // len(unit))
    for cut in (False, True):
        started = time.perf_counter()
        redacted = redactor.text(log, cut=cut)
        assert time.perf_counter() - started < 1
        # Cut off, the end could be the start of the secret.
        assert redacted == log if not cut else redacted.endswith(REDACTED)
    for written in (secret, json.dumps(secret)[1:-1], quote(secret)):
        assert redactor.text(f"a {written} b") == f"a {REDACTED} b"


def test_a_secret_cut_off_with_the_text_is_still_removed(host, monkeypatch):
    monkeypatch.setenv("DB_PASSWORD", "hunter2-hunter2")
    monkeypatch.setenv("SHORT_KEY", "hunter2-")
    long_secret = "".join(f"{index:03}." for index in range(150))
    monkeypatch.setenv("LONG_KEY", long_secret)
    result = FunctionRunResult(
        "failed",
        "function_error",
        (long_secret * 2)[:MAX_ERROR_TEXT],
        function_error_code="x" * 95 + " hunt",
        log="tried hunter2-h\ufffd",
        log_truncated=True,
    )
    monkeypatch.setattr(invocation, "run_function", lambda *args: result)
    redactor = Redactor(host_secrets())
    service = host.start(example={})
    run = function_run_to_dict(
        service.invoke("example", {}, actor_binding={"actor_id": "a"})
    )
    assert run["log"] == "tried " + REDACTED
    assert run["error"]["message"] == REDACTED * 2
    assert run["error"]["function_code"] == "x" * 95 + " " + REDACTED
    # Text that was not cut keeps an ending that happens to match.
    assert redactor.text("on the hunt") == "on the hunt"
    assert redactor.text("hunt", cut=True) == REDACTED
    assert redactor.text("binary\ufffd\ufffd", cut=True) == "binary\ufffd\ufffd"
    assert Redactor(["abcd%efgh"]).text("x abcd%2", cut=True) == "x " + REDACTED
    overlapping = Redactor(["abcd1234abcd"])
    for text in ("x abcd1234abcd", "x abcd1234abcd1234abcd"):
        assert overlapping.text(text, cut=True) == "x " + REDACTED


def test_credentials_are_found_by_name_and_as_passwords():
    found = host_secrets(
        {
            "DATABASE_URL": "postgresql://app:p%40ss#word1@db/app",
            "QUERY_URL": "postgresql://db/app?password=p%40ssword2&user=app",
            "CONNECTION": r"host=db password='field\' pass' user=app",
            "OTHER_CONNECTION": "password=plain-only,x",
            "BARE_CONNECTION": r"password=bare\ value,x user=app",
            "LOGIN_URL": "postgresql://app@srv:p@ssword3@db/app",
            "MAIL": '{"url":"smtp://u:pass%40word4@h","a":"a@b.se","c":"c@d.se"}',
            "SERVICE_TOKEN_CURRENT": "token-value\n",
            "DB_PASS": "pass-only-value",
            "API_KEYS": "abcdefgh",
            "SHORT_KEY": "abc",
            "LLM_MAX_TOKENS": "16000",
            "HOME": "/home/application",
            "KEYBOARD": "international",
        }
    )
    assert {"p%40ss#word1", "p@ss#word1", "p@ssword2", "field' pass"} <= set(found)
    assert {
        r"field\' pass",
        "bare value,x",
        "p@ssword3",
        "pass@word4",
        "pass%40word4",
    } <= set(found)
    assert {"plain-only,x", "plain-only", "token-value"} <= set(found)
    assert {"pass-only-value", "abcdefgh"} <= set(found)
    assert not {"abc", "16000", "/home/application", "international"} & set(found)
    nested = Redactor(host_secrets({"A_KEY": "password1", "B_KEY": "password1-more"}))
    assert nested.text("password1-more") == REDACTED


@pytest.mark.parametrize(
    "written",
    [
        'ö"/+ =!\udcff8',
        'ö\\"/+ =!\udcff8',
        '\\u00f6\\"/+ =!\\udcff8',
        "%C3%B6%22%2F%2B%20%3D%21%FF8",
        "%c3%b6%22%2f%2b+%3d!%ff8",
        "%C3%B6%22/+%20=!%FF8",
    ],
)
def test_a_secret_is_found_as_written_in_json_and_in_a_url(written):
    redactor = Redactor(host_secrets({"API_KEY": 'ö"/+ =!\udcff8'}))
    assert redactor.text(f"a {written} b") == f"a {REDACTED} b"
    # From the first whole character on, which takes at most six.
    for size in range(6, len(written)):
        assert redactor.text("a " + written[:size], cut=True) == "a " + REDACTED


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
