# covers: backend/functions/broker.py
"""Invariants of the user-function tool broker (USER_FUNCTION_CONTRACT §6.3–§7, §9)."""

import json
from datetime import datetime, timezone
from typing import Any, Dict, List

import pytest

from backend.functions.broker import (
    BROKER_ERROR_CODE,
    MAX_MESSAGE_BYTES,
    MAX_TOOL_CALLS,
    wire_size,
    GRANT_GRAPH_READ,
    GRANT_GRAPH_WRITE,
    BrokerContext,
    FunctionBroker,
    function_origin,
)
from backend.runtime.authorization import (
    GRAPH_ACTION_MUTATE,
    GraphAccessNarrowing,
    GraphAuthorizationContext,
    GraphAuthorizationDecision,
)
from backend.core import Node, NodeType
from backend.service import GraphService

INVOKER = {"actor_id": "user-42", "actor_type": "human", "auth_source": "test"}


class RecordingHook:
    """Allows everything and records the actor each decision saw."""

    def __init__(self, deny_mutate: bool = False, narrowing=None):
        self.deny_mutate = deny_mutate
        self.narrowing = narrowing
        self.contexts: List[GraphAuthorizationContext] = []

    def evaluate(self, context):
        self.contexts.append(context)
        if self.deny_mutate and context.action == GRAPH_ACTION_MUTATE:
            return GraphAuthorizationDecision(
                allowed=False, reason="read-only actor", mode="custom", source="test"
            )
        kwargs = {"graph_access": self.narrowing} if self.narrowing else {}
        return GraphAuthorizationDecision(
            allowed=True, mode="custom", source="test", **kwargs
        )


class SpyService(GraphService):
    """Records the keyword arguments each graph method received."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls: List[Dict[str, Any]] = []

    def add_nodes(self, nodes, edges, **kwargs):
        self.calls.append({"method": "add_nodes", **kwargs})
        return super().add_nodes(nodes, edges, **kwargs)

    def update_node(self, node_id, updates, **kwargs):
        self.calls.append({"method": "update_node", **kwargs})
        return super().update_node(node_id, updates, **kwargs)

    def search_graph(self, query, **kwargs):
        self.calls.append({"method": "search_graph", **kwargs})
        return super().search_graph(query, **kwargs)


def make_broker(service, grants=(GRANT_GRAPH_READ, GRANT_GRAPH_WRITE), **overrides):
    overrides.setdefault("grant_enabled", lambda grant: True)
    overrides.setdefault("authorization_inputs", INVOKER)
    context = BrokerContext(
        run_id="job-test",
        function_id="recompute",
        function_version="1.2.0",
        declared_grants=frozenset(grants),
        correlation_id="corr-1",
        **overrides,
    )
    return FunctionBroker(service, context)


def call(broker, name, arguments=None, request_id=1):
    return broker.handle_request(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tool",
            "params": {"name": name, "arguments": arguments or {}},
        }
    )


def error_code(response):
    assert "error" in response, response
    assert response["error"]["code"] == BROKER_ERROR_CODE
    return response["error"]["data"]["code"]


@pytest.fixture
def hook():
    return RecordingHook()


@pytest.fixture
def service(storage, hook):
    return SpyService(storage, authorization_hook=hook)


def add_node(broker, name="Threshold A", **extra):
    response = call(
        broker, "graph.add", {"nodes": [{"name": name, "type": "Actor", **extra}]}
    )
    assert "result" in response, response
    return response["result"]["added_node_ids"][0]


def test_read_tool_returns_the_service_result_with_the_request_id(service):
    broker = make_broker(service)
    add_node(broker, "Threshold A")
    response = call(broker, "graph.search", {"query": "Threshold"}, request_id="r7")
    assert response["id"] == "r7"
    names = [n["name"] for n in response["result"]["nodes"]]
    assert "Threshold A" in names


def test_unknown_tool_is_refused(service):
    assert error_code(call(make_broker(service), "graph.delete")) == "unknown_tool"


def test_tool_outside_declared_grants_is_refused_without_reaching_the_service(service):
    broker = make_broker(service, grants=(GRANT_GRAPH_READ,))
    response = call(broker, "graph.add", {"nodes": [{"name": "X", "type": "Actor"}]})
    assert error_code(response) == "grant_denied"
    assert service.calls == []


def test_revoking_a_grant_takes_effect_at_the_next_call_of_a_running_run(service):
    enabled = {GRANT_GRAPH_READ, GRANT_GRAPH_WRITE}
    broker = make_broker(service, grant_enabled=lambda grant: grant in enabled)
    add_node(broker, "Before revocation")
    enabled.discard(GRANT_GRAPH_WRITE)
    response = call(
        broker, "graph.add", {"nodes": [{"name": "After", "type": "Actor"}]}
    )
    assert error_code(response) == "grant_denied"
    assert "result" in call(broker, "graph.search", {"query": "Before"})


@pytest.mark.parametrize(
    "scope_argument",
    [
        "graph_id",
        "session_id",
        "event_origin",
        "event_session_id",
        "event_correlation_id",
        "federation_depth",
        "action",
    ],
)
def test_scope_changing_arguments_are_refused(service, scope_argument):
    broker = make_broker(service)
    response = call(broker, "graph.search", {"query": "x", scope_argument: "other"})
    assert error_code(response) == "invalid_arguments"
    assert "fixed by the host" in response["error"]["message"]
    assert service.calls == []


def test_unknown_and_missing_arguments_are_refused(service):
    broker = make_broker(service)
    assert error_code(call(broker, "graph.search", {"query": "x", "bogus": 1})) == (
        "invalid_arguments"
    )
    assert error_code(call(broker, "graph.update_node", {"node_id": "n"})) == (
        "invalid_arguments"
    )
    assert error_code(
        broker.handle_request(
            {"jsonrpc": "2.0", "id": 3, "method": "tool", "params": {"name": 5}}
        )
    ) == ("invalid_arguments")


def test_writes_carry_the_function_origin_and_run_correlation_id(service, storage):
    broker = make_broker(service)
    node_id = add_node(broker, "Origin check")
    response = call(
        broker,
        "graph.update_node",
        {"node_id": node_id, "updates": {"description": "changed"}},
    )
    assert "result" in response, response
    writes = [c for c in service.calls if c["method"] in ("add_nodes", "update_node")]
    assert len(writes) == 2
    for write in writes:
        assert write["event_origin"] == function_origin("recompute", "1.2.0")
        assert write["event_origin"] == "function:recompute@1.2.0"
        assert write["event_correlation_id"] == "corr-1"
    assert storage.get_node(node_id).description == "changed"


def test_reads_carry_no_origin_or_correlation(service):
    broker = make_broker(service)
    call(broker, "graph.search", {"query": "x"})
    (search,) = [c for c in service.calls if c["method"] == "search_graph"]
    assert "event_origin" not in search
    assert "event_correlation_id" not in search


def test_each_call_is_authorized_as_the_invoking_actor(service, hook):
    broker = make_broker(service)
    call(broker, "graph.search", {"query": "x"})
    assert hook.contexts, "the hook was never consulted"
    assert {c.actor["actor_id"] for c in hook.contexts} == {"user-42"}


def test_a_function_never_writes_more_than_its_invoking_actor_may(storage):
    hook = RecordingHook(deny_mutate=True)
    service = SpyService(storage, authorization_hook=hook)
    broker = make_broker(service)
    response = call(
        broker, "graph.add", {"nodes": [{"name": "Denied", "type": "Actor"}]}
    )
    assert error_code(response) == "access_denied"
    assert service.calls == []
    assert storage.search_nodes("Denied") == []


def test_similarity_search_is_narrowed_to_graphs_the_actor_may_see(storage):
    narrowing = GraphAccessNarrowing(
        enabled=True, allow_local_graph=True, include_graph_ids=()
    )
    hook = RecordingHook(narrowing=narrowing)
    service = SpyService(storage, authorization_hook=hook)
    broker = make_broker(service)
    add_node(broker, "Similar Local")
    storage.add_nodes(
        [
            Node(
                name="Similar Remote",
                type=NodeType.ACTOR,
                metadata={"origin_graph_id": "other-graph"},
            )
        ],
        [],
    )
    response = call(broker, "graph.find_similar", {"name": "Similar", "threshold": 0.1})
    names = [item["node"]["name"] for item in response["result"]["similar_nodes"]]
    assert "Similar Local" in names
    assert "Similar Remote" not in names
    assert response["result"]["total"] == len(names)


def test_the_tool_call_budget_is_enforced(service):
    broker = make_broker(service, max_tool_calls=2)
    assert "result" in call(broker, "graph.search", {"query": "a"})
    assert "result" in call(broker, "graph.search", {"query": "b"})
    assert error_code(call(broker, "graph.search", {"query": "c"})) == "limit_exceeded"


def test_an_oversized_response_becomes_tool_failed(service):
    broker = make_broker(service, max_message_bytes=64)
    assert error_code(call(broker, "graph.search", {"query": "x"})) == "tool_failed"


def test_service_exceptions_never_leak_their_text(storage, hook):
    class Exploding(GraphService):
        def search_graph(self, query, **kwargs):
            raise RuntimeError("secret internal path /srv/app/config")

    broker = make_broker(Exploding(storage, authorization_hook=hook))
    response = call(broker, "graph.search", {"query": "x"})
    assert error_code(response) == "tool_failed"
    assert "secret" not in response["error"]["message"]


def test_a_failed_operation_is_reported_as_tool_failed(service):
    broker = make_broker(service)
    response = call(
        broker,
        "graph.update_node",
        {"node_id": "does-not-exist", "updates": {"description": "x"}},
    )
    assert error_code(response) == "tool_failed"


def test_tool_call_records_hold_outcomes_but_no_arguments_or_results(service):
    broker = make_broker(service, grants=(GRANT_GRAPH_READ,))
    call(broker, "graph.search", {"query": "secret-query"})
    call(broker, "graph.add", {"nodes": []})
    assert [(r.tool, r.outcome) for r in broker.tool_calls] == [
        ("graph.search", "ok"),
        ("graph.add", "grant_denied"),
    ]
    assert "secret-query" not in repr(broker.tool_calls)


@pytest.mark.parametrize(
    "arguments",
    [
        {"nodes": [{"name": "N", "type": "Actor", "origin_graph_id": "other"}]},
        {
            "nodes": [
                {"name": "N", "type": "Actor", "metadata": {"origin_graph_id": "o"}}
            ]
        },
    ],
)
def test_a_function_cannot_add_nodes_into_another_graph_scope(service, arguments):
    response = call(make_broker(service), "graph.add", arguments)
    assert error_code(response) == "invalid_arguments"
    assert service.calls == []


def test_a_function_cannot_move_a_node_into_another_graph_scope(service, storage):
    broker = make_broker(service)
    node_id = add_node(broker, "Local node")
    response = call(
        broker,
        "graph.update_node",
        {"node_id": node_id, "updates": {"metadata": {"origin_graph_id": "other"}}},
    )
    assert error_code(response) == "invalid_arguments"
    assert "origin_graph_id" not in (storage.get_node(node_id).metadata or {})


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("graph.search", {"query": "x", "limit": 501}),
        ("graph.search", {"query": "x", "limit": True}),
        ("graph.get_related", {"node_id": "n", "depth": 4}),
        ("graph.get_related", {"node_id": "n", "depth": -1}),
    ],
)
def test_work_bounds_on_a_single_call_are_enforced(service, tool, arguments):
    assert error_code(call(make_broker(service), tool, arguments)) == (
        "invalid_arguments"
    )


def test_an_access_denied_result_from_the_service_is_reported_as_access_denied(
    storage, hook
):
    class DenyingInside(GraphService):
        def search_graph(self, query, **kwargs):
            return {"success": False, "error_code": "access_denied", "message": "no"}

    broker = make_broker(DenyingInside(storage, authorization_hook=hook))
    assert error_code(call(broker, "graph.search", {"query": "x"})) == "access_denied"


def test_refused_requests_count_toward_the_budget(service):
    broker = make_broker(service, max_tool_calls=2)
    broker.refuse(
        {"id": 1, "params": {"name": "graph.search"}}, "concurrent_call", "busy"
    )
    assert "result" in call(broker, "graph.search", {"query": "a"})
    assert error_code(call(broker, "graph.search", {"query": "b"})) == "limit_exceeded"


def test_call_records_stay_bounded_and_never_keep_function_chosen_names(service):
    broker = make_broker(service, max_tool_calls=3)
    long_name = "x" * 100_000
    for i in range(50):
        call(broker, long_name, request_id=i)
    assert len(broker.tool_calls) == 3
    assert broker.calls_over_budget == 47
    assert all(record.tool == "" for record in broker.tool_calls)


def test_malformed_arguments_are_refused_and_handle_request_never_raises(service):
    broker = make_broker(service)
    for bad in ([1, 2], "query"):
        response = broker.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tool",
                "params": {"name": "graph.search", "arguments": bad},
            }
        )
        assert error_code(response) == "invalid_arguments"


def test_the_hook_sees_the_service_method_as_target(service, hook):
    call(make_broker(service), "graph.search", {"query": "x"})
    assert {c.target for c in hook.contexts} == {"search_graph"}


def test_every_captured_authorization_input_is_rebound_for_the_call(storage):
    from backend.runtime.authorization import get_current_request_authorization_inputs

    seen = []

    class CapturingHook(RecordingHook):
        def evaluate(self, context):
            seen.append(get_current_request_authorization_inputs())
            return super().evaluate(context)

    inputs = {
        "authenticated_principal": {"kind": "user", "id": "user-42"},
        "headers": {"x-communityoverview-actor-id": "h-actor"},
        "actor_id": "user-42",
        "actor_type": "human",
        "auth_source": "test",
        "workspace_id": "ws-1",
        "workspace_kind": "team",
        "graph_id": "graph-1",
    }
    broker = make_broker(
        SpyService(storage, authorization_hook=CapturingHook()),
        authorization_inputs=inputs,
    )
    call(broker, "graph.search", {"query": "x"})
    assert seen and all(captured == inputs for captured in seen)


def _long_message_service(storage, hook, message):
    class Failing(GraphService):
        def search_graph(self, query, **kwargs):
            return {"success": False, "error": message}

        def get_node_details(self, node_id):
            return {"success": False, "error_code": "access_denied", "message": message}

    return Failing(storage, authorization_hook=hook)


def test_error_messages_are_bounded_and_never_empty(storage, hook):
    broker = make_broker(_long_message_service(storage, hook, "e" * 5000))
    failed = call(broker, "graph.search", {"query": "x"})
    denied = call(broker, "graph.get_node", {"node_id": "n"})
    assert error_code(failed) == "tool_failed"
    assert error_code(denied) == "access_denied"
    for response in (failed, denied):
        assert 0 < len(response["error"]["message"]) <= 500

    blank = make_broker(_long_message_service(storage, hook, "   "))
    message = call(blank, "graph.search", {"query": "x"})["error"]["message"]
    assert message == "The operation failed."


def test_a_long_hook_reason_is_bounded(storage):
    class LongReasonHook(RecordingHook):
        def evaluate(self, context):
            return GraphAuthorizationDecision(
                allowed=False, reason="r" * 5000, mode="custom", source="test"
            )

    broker = make_broker(SpyService(storage, authorization_hook=LongReasonHook()))
    response = call(broker, "graph.search", {"query": "x"})
    assert error_code(response) == "access_denied"
    assert len(response["error"]["message"]) <= 500


def test_reflected_names_in_error_messages_are_bounded(service):
    broker = make_broker(service)
    unknown_tool = call(broker, "t" * 1000)
    unknown_args = call(broker, "graph.search", {"query": "x", "a" * 1000: 1})
    for response in (unknown_tool, unknown_args):
        assert len(response["error"]["message"]) <= 500


def test_the_response_limit_is_measured_in_bytes_and_is_inclusive(storage, hook):
    class Fixed(GraphService):
        payload = {}

        def search_graph(self, query, **kwargs):
            return dict(Fixed.payload)

    service = Fixed(storage, authorization_hook=hook)
    Fixed.payload = {"t": "a" * 100}
    # Measured independently of wire_size: the exact line protocol.py writes.
    line = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "result": Fixed.payload}, separators=(",", ":")
    )
    exact = len((line + "\n").encode("utf-8"))
    assert wire_size({"jsonrpc": "2.0", "id": 1, "result": Fixed.payload}) == exact
    assert "result" in call(
        make_broker(service, max_message_bytes=exact), "graph.search", {"query": "q"}
    )
    assert error_code(
        call(
            make_broker(service, max_message_bytes=exact - 1),
            "graph.search",
            {"query": "q"},
        )
    ) == ("tool_failed")
    # The id counts too: the whole line written to the function is measured.
    assert error_code(
        call(
            make_broker(service, max_message_bytes=exact),
            "graph.search",
            {"query": "q"},
            request_id="long-id",
        )
    ) == ("tool_failed")
    # 60 characters, 120 bytes of UTF-8, 360 bytes once escaped on the wire:
    # a limit between the raw and the escaped size must refuse it.
    Fixed.payload = {"t": "é" * 60}
    over = make_broker(service, max_message_bytes=250)
    assert error_code(call(over, "graph.search", {"query": "q"})) == "tool_failed"


def test_results_are_returned_as_plain_json(storage, hook):
    class WithDate(GraphService):
        def search_graph(self, query, **kwargs):
            return {"when": datetime(2026, 1, 2, tzinfo=timezone.utc)}

    response = call(
        make_broker(WithDate(storage, authorization_hook=hook)),
        "graph.search",
        {"query": "q"},
    )
    assert isinstance(response["result"]["when"], str)
    json.dumps(response)


def test_contract_limits_are_the_documented_maximums():
    assert MAX_TOOL_CALLS == 200
    assert MAX_MESSAGE_BYTES == 1024 * 1024


def test_a_refused_request_is_recorded(service):
    broker = make_broker(service)
    broker.refuse(
        {"id": 1, "params": {"name": "graph.search"}}, "concurrent_call", "busy"
    )
    assert (broker.tool_calls[-1].tool, broker.tool_calls[-1].outcome) == (
        "graph.search",
        "concurrent_call",
    )


def test_replacing_metadata_wholesale_is_refused_so_scope_keys_survive(
    service, storage
):
    storage.add_nodes(
        [
            Node(
                id="scoped",
                name="Scoped",
                type=NodeType.ACTOR,
                metadata={"origin_graph_id": "g1", "k": 1},
            )
        ],
        [],
    )
    broker = make_broker(service)
    replaced = call(
        broker,
        "graph.update_node",
        {"node_id": "scoped", "updates": {"metadata": {"k": 2}}},
    )
    assert error_code(replaced) == "invalid_arguments"
    merged = call(
        broker,
        "graph.update_node",
        {
            "node_id": "scoped",
            "updates": {"metadata": {"k": 2}},
            "metadata_merge": True,
        },
    )
    assert "result" in merged, merged
    assert storage.get_node("scoped").metadata == {"origin_graph_id": "g1", "k": 2}
    cleared = call(
        broker,
        "graph.update_node",
        {
            "node_id": "scoped",
            "updates": {"metadata": {"origin_graph_id": None}},
            "metadata_merge": True,
        },
    )
    assert error_code(cleared) == "invalid_arguments"


@pytest.mark.parametrize(
    "key",
    [
        "origin_graph_id",
        "origin_node_id",
        "federation_distance",
        "is_federated",
        "is_federated_reference",
        "read_only",
        "adopted_from",
    ],
)
def test_scope_and_provenance_keys_are_refused_on_nodes_edges_and_updates(service, key):
    broker = make_broker(service)
    node = {"name": "N", "type": "Actor"}
    edge = {"source": "a", "target": "b", "type": "RELATES_TO"}
    attempts = [
        ("graph.add", {"nodes": [{**node, key: "x"}]}),
        ("graph.add", {"nodes": [{**node, "metadata": {key: "x"}}]}),
        ("graph.add", {"nodes": [], "edges": [{**edge, "metadata": {key: "x"}}]}),
        ("graph.add", {"nodes": [], "edges": [{**edge, key: "x"}]}),
        (
            "graph.update_node",
            {
                "node_id": "n",
                "updates": {"metadata": {key: "x"}},
                "metadata_merge": True,
            },
        ),
    ]
    for tool, arguments in attempts:
        assert error_code(call(broker, tool, arguments)) == "invalid_arguments", (
            tool,
            arguments,
        )
    assert service.calls == []


def test_reserved_federated_node_ids_and_malformed_edges_are_refused(service):
    broker = make_broker(service)
    spoof = {"nodes": [{"id": "federated::g9::real", "name": "S", "type": "Actor"}]}
    assert error_code(call(broker, "graph.add", spoof)) == "invalid_arguments"
    assert error_code(call(broker, "graph.add", {"nodes": [], "edges": {"a": 1}})) == (
        "invalid_arguments"
    )
    assert service.calls == []


def test_a_failing_hook_still_produces_an_answer(storage):
    class BrokenHook(RecordingHook):
        def evaluate(self, context):
            raise TimeoutError("authorization service unreachable at 10.0.0.5")

    broker = make_broker(SpyService(storage, authorization_hook=BrokenHook()))
    response = call(broker, "graph.search", {"query": "x"})
    assert error_code(response) == "tool_failed"
    assert "10.0.0.5" not in response["error"]["message"]
    assert broker.tool_calls[-1].outcome == "tool_failed"


def test_a_failing_enablement_check_still_produces_an_answer(service):
    def broken(grant):
        raise RuntimeError("config store down")

    broker = make_broker(service, grant_enabled=broken)
    assert error_code(call(broker, "graph.search", {"query": "x"})) == "tool_failed"


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("graph.search", {"query": "x", "limit": 0}),
        ("graph.search", {"query": "x", "limit": 500}),
        ("graph.get_related", {"node_id": "n", "depth": 3}),
    ],
)
def test_work_bounds_accept_their_inclusive_limits(service, tool, arguments):
    response = call(make_broker(service), tool, arguments)
    # The node may not exist; what matters is that the bound itself is accepted.
    assert "result" in response or error_code(response) == "tool_failed"


@pytest.mark.parametrize(
    "arguments",
    [{"query": "x", "limit": None}, {"query": "x", "limit": "10"}],
)
def test_work_bounds_reject_non_integers(service, arguments):
    assert error_code(call(make_broker(service), "graph.search", arguments)) == (
        "invalid_arguments"
    )


def test_every_node_in_a_batch_is_scope_checked(service):
    nodes = [
        {"name": "Fine", "type": "Actor"},
        {"name": "Sneaky", "type": "Actor", "metadata": {"origin_graph_id": "g"}},
    ]
    assert error_code(call(make_broker(service), "graph.add", {"nodes": nodes})) == (
        "invalid_arguments"
    )
    assert service.calls == []


@pytest.mark.parametrize(
    "actor_type,bound",
    [("function_webhook", False), ("function_schedule", False), ("user", True)],
)
def test_trigger_broker_intersects_every_service_decision_with_bound_graph(
    storage, actor_type, bound
):
    hook = RecordingHook(
        narrowing=GraphAccessNarrowing(
            enabled=True, allow_local_graph=True, include_graph_ids=("g1", "g2")
        )
    )
    service = SpyService(storage, authorization_hook=hook)
    storage.add_nodes(
        [
            Node(
                id="one",
                name="First",
                type=NodeType.ACTOR,
                metadata={"origin_graph_id": "g1"},
            ),
            Node(
                id="two",
                name="Second",
                type=NodeType.ACTOR,
                metadata={"origin_graph_id": "g2"},
            ),
            Node(id="local", name="Local", type=NodeType.ACTOR),
        ],
        [],
    )
    enabled = {GRANT_GRAPH_READ, GRANT_GRAPH_WRITE}
    broker = make_broker(
        service,
        grant_enabled=lambda grant: grant in enabled,
        authorization_inputs={
            "actor_id": "fn",
            "actor_type": actor_type,
            "graph_id": "g1",
        },
        graph_bound=bound,
    )
    assert "result" in call(broker, "graph.get_node", {"node_id": "one"})
    for node_id in ("two", "local"):
        assert "error" in call(broker, "graph.get_node", {"node_id": node_id})
        assert "error" in call(
            broker,
            "graph.update_node",
            {"node_id": node_id, "updates": {"name": "Changed"}},
        )
    assert "result" in call(
        broker, "graph.update_node", {"node_id": "one", "updates": {"name": "Changed"}}
    )
    assert "result" in call(
        broker, "graph.add", {"nodes": [{"id": "new", "name": "New", "type": "Actor"}]}
    )
    assert storage.nodes["new"].metadata["origin_graph_id"] == "g1"
    assert "result" in call(broker, "graph.get_node", {"node_id": "new"})
    assert "error" in call(
        broker,
        "graph.add",
        {"nodes": [], "edges": [{"source": "new", "target": "two"}]},
    )
    hook.narrowing = GraphAccessNarrowing(enabled=True, include_graph_ids=("g2",))
    assert (
        error_code(
            call(broker, "graph.add", {"nodes": [{"name": "Denied", "type": "Actor"}]})
        )
        == "access_denied"
    )
    enabled.remove(GRANT_GRAPH_WRITE)
    assert error_code(call(broker, "graph.add", {"nodes": []})) == "grant_denied"


def test_grant_enablement_has_no_default():
    with pytest.raises(TypeError):
        BrokerContext(
            run_id="r",
            function_id="f",
            function_version="1",
            declared_grants=frozenset(),
            correlation_id="c",
            authorization_inputs={},
        )


def test_similarity_search_hides_local_nodes_when_the_local_graph_is_excluded(
    storage,
):
    narrowing = GraphAccessNarrowing(
        enabled=True, allow_local_graph=False, include_graph_ids=("g1",)
    )
    service = SpyService(storage, authorization_hook=RecordingHook(narrowing=narrowing))
    storage.add_nodes([Node(name="Local Similar", type=NodeType.ACTOR)], [])
    response = call(
        make_broker(service), "graph.find_similar", {"name": "Local", "threshold": 0.1}
    )
    assert response["result"]["similar_nodes"] == []


def test_only_an_explicit_false_success_is_a_failure(storage, hook):
    class Odd(GraphService):
        def search_graph(self, query, **kwargs):
            return {"success": None, "nodes": []}

    response = call(
        make_broker(Odd(storage, authorization_hook=hook)),
        "graph.search",
        {"query": "q"},
    )
    assert "result" in response


def test_metadata_must_be_an_object_so_coerced_shapes_cannot_carry_scope(
    service, storage
):
    broker = make_broker(service)
    pairs = [["origin_graph_id", "other-graph"], ["is_federated", True]]
    attempts = [
        (
            "graph.add",
            {"nodes": [{"type": "Actor", "name": "X", "foo": 1, "metadata": pairs}]},
        ),
        (
            "graph.add",
            {"nodes": [], "edges": [{"source": "a", "target": "b", "metadata": pairs}]},
        ),
        (
            "graph.update_node",
            {"node_id": "n", "updates": {"metadata": pairs}, "metadata_merge": True},
        ),
    ]
    for tool, arguments in attempts:
        assert error_code(call(broker, tool, arguments)) == "invalid_arguments", tool
    assert service.calls == []
    assert storage.search_nodes("X") == []


@pytest.mark.parametrize("name", [["graph.search"], {"a": 1}, 7])
def test_a_non_string_tool_name_is_answered_never_raised(service, name):
    broker = make_broker(service)
    response = broker.handle_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tool", "params": {"name": name}}
    )
    assert error_code(response) == "invalid_arguments"
    refused = broker.refuse(
        {"id": 2, "params": {"name": name}}, "concurrent_call", "busy"
    )
    assert error_code(refused) == "concurrent_call"
    assert all(record.tool == "" for record in broker.tool_calls)


def test_federated_reference_nodes_are_not_writable(service):
    broker = make_broker(service)
    update = call(
        broker,
        "graph.update_node",
        {"node_id": "federated::g2::n1", "updates": {"name": "hijacked"}},
    )
    assert error_code(update) == "invalid_arguments"
    for end in ("source", "target"):
        edge = {
            "source": "a",
            "target": "b",
            "type": "RELATES_TO",
            end: "federated::g2::n1",
        }
        response = call(broker, "graph.add", {"nodes": [], "edges": [edge]})
        assert error_code(response) == "invalid_arguments", end
    assert service.calls == []


@pytest.mark.parametrize("key", ["origin_graph_id", "is_federated_lineage"])
def test_top_level_scope_keys_in_updates_are_refused(service, key):
    response = call(
        make_broker(service),
        "graph.update_node",
        {"node_id": "n", "updates": {key: "x"}},
    )
    assert error_code(response) == "invalid_arguments"
    assert "fixed by the host" in response["error"]["message"]


def test_an_edge_endpoint_naming_a_federated_reference_node_is_refused(
    service, storage
):
    storage.add_nodes(
        [
            Node(name="Local", type=NodeType.ACTOR),
            Node(
                id="federated::g2::n1",
                name="Remote Ref",
                type=NodeType.ACTOR,
                metadata={"is_federated_reference": True, "read_only": True},
            ),
        ],
        [],
    )
    broker = make_broker(service)
    edge = {"source": "Local", "target": "Remote Ref", "type": "RELATES_TO"}
    response = call(broker, "graph.add", {"nodes": [], "edges": [edge]})
    assert error_code(response) == "tool_failed"
    assert service.calls[0]["allow_federated_endpoints"] is False
    assert not any(e.target.startswith("federated::") for e in storage.edges.values())


def test_an_edge_endpoint_naming_a_node_created_in_the_same_call_is_allowed(
    service, storage
):
    storage.add_nodes(
        [Node(id="federated::g2::n1", name="Shared", type=NodeType.ACTOR)], []
    )
    broker = make_broker(service)
    response = call(
        broker,
        "graph.add",
        {
            "nodes": [
                {"name": "Shared", "type": "Actor"},
                {"name": "Other", "type": "Actor"},
            ],
            "edges": [{"source": "Other", "target": "Shared", "type": "RELATES_TO"}],
        },
    )
    assert "result" in response, response
    assert not any(e.target.startswith("federated::") for e in storage.edges.values())


@pytest.mark.parametrize("end", ["source", "target"])
def test_a_same_call_node_id_shared_with_a_reference_name_resolves_locally(
    service, storage, end
):
    storage.add_nodes(
        [Node(id="federated::g2::n1", name="Remote Ref", type=NodeType.ACTOR)], []
    )
    other = "source" if end == "target" else "target"
    edge = {end: "Remote Ref", other: "local-other", "type": "RELATES_TO"}
    response = call(
        make_broker(service),
        "graph.add",
        {
            "nodes": [
                {"id": "Remote Ref", "name": "Local by id", "type": "Actor"},
                {"id": "local-other", "name": "Other", "type": "Actor"},
            ],
            "edges": [edge],
        },
    )
    assert "result" in response, response
    (stored_edge,) = storage.edges.values()
    assert getattr(stored_edge, end) == "Remote Ref"
    assert getattr(stored_edge, other) == "local-other"
    assert storage.get_node(getattr(stored_edge, end)).name == "Local by id"


def test_reference_node_names_cannot_be_probed_without_write_access(storage):
    storage.add_nodes(
        [Node(id="federated::g2::n1", name="Secret Ref", type=NodeType.ACTOR)], []
    )
    service = SpyService(storage, authorization_hook=RecordingHook(deny_mutate=True))
    broker = make_broker(service)
    for target in ("Secret Ref", "Nope"):
        edge = {"source": "a", "target": target, "type": "RELATES_TO"}
        response = call(broker, "graph.add", {"nodes": [], "edges": [edge]})
        assert error_code(response) == "access_denied", target
    assert service.calls == []


def test_a_non_string_node_name_does_not_break_the_endpoint_check(service, caplog):
    response = call(
        make_broker(service),
        "graph.add",
        {
            "nodes": [{"name": ["x"], "type": "Actor"}],
            "edges": [{"source": "a", "target": "b", "type": "RELATES_TO"}],
        },
    )
    assert "error" in response
    assert "raised" not in caplog.text and "failed in the broker" not in caplog.text


def _seed_reference(storage, *local_names):
    storage.add_nodes(
        [Node(name=name, type=NodeType.ACTOR) for name in local_names]
        + [Node(id="federated::g2::n1", name="Remote Ref", type=NodeType.ACTOR)],
        [],
    )


@pytest.mark.parametrize("end", ["source", "target"])
def test_a_reference_node_name_is_refused_on_either_end_without_naming_it_back(
    service, storage, end
):
    _seed_reference(storage, "Mine")
    other = "source" if end == "target" else "target"
    edge = {end: "Remote Ref", other: "Mine", "type": "RELATES_TO"}
    response = call(make_broker(service), "graph.add", {"nodes": [], "edges": [edge]})
    assert error_code(response) == "tool_failed"
    assert "Remote Ref" not in response["error"]["message"]
    assert not storage.edges


@pytest.mark.parametrize("end", ["source", "target"])
def test_reference_adopted_before_storage_write_cannot_be_resolved_by_name(
    service, storage, monkeypatch, end
):
    """The storage write checks references adopted after broker validation."""
    storage.add_nodes([Node(id="local", name="Local", type="Actor")], [])
    original_add = storage.add_nodes

    def adopt_then_add(nodes, edges, **kwargs):
        original_add(
            [Node(id="federated::g2::late", name="Late reference", type="Actor")], []
        )
        return original_add(nodes, edges, **kwargs)

    monkeypatch.setattr(storage, "add_nodes", adopt_then_add)
    edge = {"source": "local", "target": "local", "type": "RELATES_TO"}
    edge[end] = "Late reference"
    response = call(make_broker(service), "graph.add", {"nodes": [], "edges": [edge]})
    assert error_code(response) == "tool_failed"
    assert not storage.edges


def test_hidden_reference_names_and_unknown_names_get_the_same_broker_refusal(storage):
    """A narrowed function cannot probe hidden federated reference names."""
    _seed_reference(storage, "Local")
    storage.update_node("federated::g2::n1", {"metadata": {"origin_graph_id": "g2"}})
    service = SpyService(
        storage,
        authorization_hook=RecordingHook(
            narrowing=GraphAccessNarrowing(enabled=True, allow_local_graph=True)
        ),
    )
    responses = [
        call(
            make_broker(service),
            "graph.add",
            {
                "nodes": [],
                "edges": [{"source": "Local", "target": name, "type": "RELATES_TO"}],
            },
        )
        for name in ("Remote Ref", "Missing")
    ]
    assert error_code(responses[0]) == "tool_failed"
    assert responses[0]["error"] == responses[1]["error"]
    assert not storage.edges


def test_local_nodes_may_be_named_as_edge_endpoints(service, storage):
    _seed_reference(storage, "Alpha", "Beta")
    edge = {"source": "Alpha", "target": "Beta", "type": "RELATES_TO"}
    response = call(make_broker(service), "graph.add", {"nodes": [], "edges": [edge]})
    assert "result" in response, response


def test_a_node_id_equal_to_a_reference_node_name_resolves_by_id(service, storage):
    storage.add_nodes(
        [
            Node(id="Remote Ref", name="Local by id", type=NodeType.ACTOR),
            Node(name="Other", type=NodeType.ACTOR),
            Node(id="federated::g2::n1", name="Remote Ref", type=NodeType.ACTOR),
        ],
        [],
    )
    edge = {"source": "Other", "target": "Remote Ref", "type": "RELATES_TO"}
    response = call(make_broker(service), "graph.add", {"nodes": [], "edges": [edge]})
    assert "result" in response, response


@pytest.mark.parametrize(
    "arguments",
    [
        {"nodes": ["not an object"]},
        {"nodes": [], "edges": ["not an object"]},
        {"nodes": [], "edges": [{"source": 1, "target": "b"}]},
        {"nodes": [], "edges": [{"source": "a"}]},
        {"nodes": [{"name": "N", "type": "Actor", "metadata": []}]},
    ],
)
def test_malformed_nodes_and_edges_are_refused(service, arguments):
    response = call(make_broker(service), "graph.add", arguments)
    assert error_code(response) == "invalid_arguments"
    assert service.calls == []


def test_run_file_tools_are_scoped_authorized_and_return_bounded_untrusted_text(
    service, hook, tmp_path
):
    from backend.functions.run_files import RunFiles

    first, second = RunFiles(tmp_path), RunFiles(tmp_path)
    file_id = first.add("../notes.txt", "application/octet-stream")
    first.append(file_id, b"abcdef")
    second.add("other.txt", "text/plain")
    other_id = second.add("secret.txt", "text/plain")
    second.append(other_id, b"secret")
    broker = make_broker(service, grants=(), run_files=first)
    try:
        listing = call(broker, "run_files.list")["result"]
        assert listing["untrusted_content"] is True
        assert listing["files"] == [
            {
                "file_id": file_id,
                "filename": "notes.txt",
                "size": 6,
            }
        ]
        result = call(
            broker, "run_files.read", {"file_id": file_id, "offset": 1, "max_chars": 2}
        )["result"]
        assert result["untrusted_content"] is True
        assert result["filename"] == "notes.txt"
        assert result["content_type"] == "text/plain"
        assert [c.target for c in hook.contexts] == ["list_run_files", "read_run_file"]
        assert result["segments"][0]["text"] == "bc"
        assert result["next_offset"] == 3
        for args in (
            {"file_id": other_id},
            {"file_id": "../notes.txt"},
            {"file_id": file_id, "path": "/tmp/x"},
            {"file_id": file_id, "offset": True},
        ):
            assert "error" in call(broker, "run_files.read", args)
        assert (
            call(make_broker(service, run_files=None), "run_files.list")["result"][
                "files"
            ]
            == []
        )
        hook.evaluate = lambda context: GraphAuthorizationDecision(
            allowed=False, reason="revoked", mode="custom", source="test"
        )
        assert error_code(call(broker, "run_files.list")) == "access_denied"
        response = call(broker, "run_files.read", {"file_id": file_id})
        assert error_code(response) == "access_denied"
    finally:
        first.close()
        second.close()


def test_run_file_read_applies_type_policy_and_extraction_limits(
    service, tmp_path, monkeypatch
):
    from dataclasses import replace
    from backend.functions.run_files import RunFiles
    from backend.core import attachment_extract

    files = RunFiles(tmp_path)
    text_id = files.add("note.txt", "text/plain")
    files.append(text_id, b"abcdef")
    bad_id = files.add("bad.txt", "text/plain")
    files.append(bad_id, b"<html>")
    broker = make_broker(service, run_files=files)
    tools = service._attachment_read_tools
    try:
        assert "error" in call(broker, "run_files.read", {"file_id": bad_id})
        monkeypatch.setenv("ATTACHMENT_ALLOWED_TYPES", "application/pdf")
        assert "error" in call(broker, "run_files.read", {"file_id": text_id})
        monkeypatch.delenv("ATTACHMENT_ALLOWED_TYPES")
        monkeypatch.setattr(tools, "limits", replace(tools.limits, read_max_chars=2))
        observed = []
        original = attachment_extract.detect_and_extract

        def detect_and_extract(data, filename, allowed, limits):
            observed.append(limits)
            return original(data, filename, allowed, limits)

        monkeypatch.setattr(
            attachment_extract, "detect_and_extract", detect_and_extract
        )
        result = call(broker, "run_files.read", {"file_id": text_id, "max_chars": 100})[
            "result"
        ]
        assert result["returned_chars"] == 2
        assert observed == [
            replace(tools.extraction_limits, max_input_bytes=25 * 1024 * 1024)
        ]
    finally:
        files.close()


@pytest.mark.parametrize("version", ["3", "4", "5"])
def test_attach_run_file_uses_upload_authorization_and_audits(
    service, hook, tmp_path, monkeypatch, caplog, version
):
    from backend.config import config_loader
    from backend.core.attachment_store import FileAttachmentStore
    from backend.functions.run_files import RunFiles
    from backend.service.attachments import AttachmentSettings

    schema = tmp_path / "schema.json"
    schema.write_text(
        json.dumps(
            {
                "schema": {
                    "node_types": {
                        "Document": {"fields": ["name"], "allows_attachments": True}
                    }
                }
            }
        )
    )
    monkeypatch.setenv("SCHEMA_FILE", str(schema))
    monkeypatch.setenv("ATTACHMENT_CONTENT_ACCESS", "read")
    config_loader.reset_loader()
    service._attachment_settings = AttachmentSettings(
        FileAttachmentStore(tmp_path / "attachments"), "test"
    )
    files, other = RunFiles(tmp_path / "runs"), RunFiles(tmp_path / "runs")
    file_id = files.add("note.txt", "text/plain")
    files.append(file_id, b"untrusted input")
    other.add("first.txt", "text/plain")
    other_id = other.add("other.txt", "text/plain")
    broker = make_broker(service, run_files=files, contract_version=version)
    try:
        node_id = call(
            broker, "graph.add", {"nodes": [{"name": "Doc", "type": "Document"}]}
        )["result"]["added_node_ids"][0]
        args = {"node_id": node_id, "file_id": file_id}
        assert (
            error_code(
                call(
                    make_broker(service, run_files=files), "graph.attach_run_file", args
                )
            )
            == "unknown_tool"
        )
        disabled = make_broker(
            service,
            run_files=files,
            contract_version=version,
            grant_enabled=lambda grant: False,
        )
        assert (
            error_code(call(disabled, "graph.attach_run_file", args)) == "grant_denied"
        )
        denied = make_broker(
            service, grants=(), run_files=files, contract_version=version
        )
        assert error_code(call(denied, "graph.attach_run_file", args)) == "grant_denied"
        hook.deny_mutate = True
        assert (
            error_code(call(broker, "graph.attach_run_file", args)) == "access_denied"
        )
        hook.deny_mutate = False
        for bad in (
            {**args, "file_id": other_id},
            {**args, "file_id": "../note.txt"},
            {**args, "path": "/tmp/note.txt"},
        ):
            assert "error" in call(broker, "graph.attach_run_file", bad)
        # The instance ceiling binds this tool like every attachment write.
        assert "error" in call(broker, "graph.attach_run_file", args)
        assert service.list_node_attachments(node_id)["attachments"] == []
        monkeypatch.setenv("ATTACHMENT_CONTENT_ACCESS", "read_write")
        with caplog.at_level("INFO", logger="attachments.audit"):
            result = call(broker, "graph.attach_run_file", args)["result"]
        attachment = result["attachment"]
        assert broker.tool_calls[-1].outcome == "ok"
        assert any(
            c.action == GRAPH_ACTION_MUTATE and c.target == "add_node_attachment"
            for c in hook.contexts
        )
        audit = [r for r in caplog.records if r.name == "attachments.audit"][-1]
        assert (audit.event, audit.node_id, audit.attachment_id, audit.outcome) == (
            "attachment_added",
            node_id,
            attachment["id"],
            "ok",
        )
        assert audit.correlation_id == "corr-1"
        read = service._attachment_read_tools.read(
            node_id=node_id, attachment_id=attachment["id"]
        )
        assert read["untrusted_content"] is True
        assert read["segments"][0]["text"] == "untrusted input"
    finally:
        files.close()
        other.close()
        config_loader.reset_loader()


@pytest.mark.parametrize("host_tool", [False, True])
def test_function_writes_carry_run_causation_depth(service, storage, host_tool):
    events = []
    storage.add_system_listener(events.append)
    if host_tool:
        from backend.functions.broker import HostToolRegistry

        registry = HostToolRegistry()

        def write(scope, args):
            assert scope.chain_depth == 2
            return service.add_nodes(
                nodes=[{"name": "Host", "type": "Actor"}], edges=[]
            )

        registry.register("sample.write", write)
        broker = make_broker(
            service, chain_depth=2, contract_version="8", grants=("host:sample.write",)
        )
        broker._host_tools = registry
        assert "result" in call(broker, "sample.write")
    else:
        add_node(make_broker(service, chain_depth=2))
    assert events[-1].origin.event_origin == function_origin("recompute", "1.2.0")
    assert events[-1].origin.event_correlation_id == "corr-1"
    assert events[-1].origin.event_causation_depth == 2


def test_host_write_uses_run_authorization(service, hook):
    from backend.functions.broker import HostToolRegistry
    from backend.runtime.authorization import get_current_request_authorization_inputs

    seen = []
    original_evaluate = hook.evaluate

    def evaluate(context):
        seen.append(get_current_request_authorization_inputs())
        return original_evaluate(context)

    hook.evaluate = evaluate
    registry = HostToolRegistry()
    registry.register(
        "sample.write",
        lambda scope, args: service.add_nodes(
            nodes=[{"name": "Host", "type": "Actor"}], edges=[]
        ),
    )
    inputs = {
        **INVOKER,
        "workspace_id": "ws-1",
        "workspace_kind": "team",
        "headers": {"authorization": "Bearer secret"},
        "authenticated_principal": {"token": "secret"},
    }
    broker = make_broker(
        service,
        grants=("host:sample.write", "host:sample.inspect"),
        contract_version="8",
        authorization_inputs=inputs,
    )
    broker._host_tools = registry
    assert "result" in call(broker, "sample.write")
    assert seen and all(
        context["actor_id"] == inputs["actor_id"]
        and context["workspace_id"] == "ws-1"
        and context["headers"] is None
        and context["authenticated_principal"] is None
        and context["workspace_kind"] == "team"
        and context["auth_source"] == inputs["auth_source"]
        for context in seen
    )
    registry.register(
        "sample.inspect", lambda scope, args: get_current_request_authorization_inputs()
    )
    result = call(broker, "sample.inspect")["result"]
    assert result["headers"] is None and result["authenticated_principal"] is None


def test_host_write_uses_staged_session_and_function_origin(tmp_path):
    from backend.core import GraphStorage
    from backend.core.storage_backends import FileGraphPersistenceBackend
    from backend.functions.broker import HostToolRegistry
    from backend.service.tests.test_staged_writes import World, _seed

    path = tmp_path / "graph.json"
    storage = GraphStorage(
        str(path),
        persistence_backend=FileGraphPersistenceBackend(path, staged_sessions=True),
    )
    try:
        _seed(storage)
        world = World(storage)
        sid = world.staged_session()
        registry = HostToolRegistry()
        registry.register(
            "sample.write",
            lambda scope, args: world.service.update_node("a", {"name": "Staged"}),
        )
        broker = make_broker(
            world.service,
            grants=("host:sample.write",),
            contract_version="8",
            session_id=sid,
        )
        broker._host_tools = registry
        assert call(broker, "sample.write")["result"]["staged"]
        assert storage.get_node("a").name == "Alpha"
        assert world.layer(sid)[("node", "a")]["function_origin"] == {
            "function_id": "recompute",
            "function_version": "1.2.0",
            "run_id": "job-test",
            "correlation_id": "corr-1",
        }
    finally:
        storage.shutdown_events()


def test_host_tool_grants_scope_and_revocation(service):
    from backend.functions.broker import HostToolRegistry

    registry = HostToolRegistry()
    received = []
    registry.register(
        "sample.inspect",
        lambda scope, args: received.append((scope, args)) or {"ok": True},
    )
    enabled = {"host:sample.inspect"}
    broker = make_broker(
        service,
        grants=enabled,
        contract_version="8",
        grant_enabled=lambda grant: grant in enabled,
    )
    broker._host_tools = registry
    assert call(broker, "sample.inspect", {"value": 4})["result"] == {"ok": True}
    scope, arguments = received[0]
    assert scope.function_id == "recompute" and scope.actor_id == "user-42"
    assert arguments == {"value": 4}
    assert not hasattr(scope, "authorization_inputs")
    dry = make_broker(service, grants=enabled, contract_version="8", proposed_writes=[])
    dry._host_tools = registry
    assert error_code(call(dry, "sample.inspect")) == "tool_failed"
    enabled.clear()
    assert error_code(call(broker, "sample.inspect")) == "grant_denied"
    assert len(received) == 1
    assert error_code(call(broker, "sample.missing")) == "unknown_tool"
    undeclared = make_broker(service, grants=(), contract_version="8")
    undeclared._host_tools = registry
    assert error_code(call(undeclared, "sample.inspect")) == "grant_denied"


def test_host_tool_isolation_and_registration(service):
    from backend.functions.broker import HostToolRegistry

    registry = HostToolRegistry()
    for name in ("graph.search", "graph.delete", "run_files.read", "run_files.other"):
        with pytest.raises(ValueError):
            registry.register(name, lambda scope, args: None)
    registry.register(
        "sample.inspect", lambda scope, args: {}, isolation_minimum="full"
    )
    with pytest.raises(ValueError):
        registry.register("sample.inspect", lambda scope, args: None)
    broker = make_broker(service, grants=("host:sample.inspect",), contract_version="8")
    broker._host_tools = registry
    assert error_code(call(broker, "sample.inspect")) == "isolation_below_minimum"
    full = make_broker(
        service,
        grants=("host:sample.inspect",),
        contract_version="8",
        isolation_level="full",
    )
    full._host_tools = registry
    assert call(full, "sample.inspect")["result"] == {}
