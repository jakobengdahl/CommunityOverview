"""
Tool broker for user functions (docs/USER_FUNCTION_CONTRACT.md §6.3–§7, §9).

The broker answers one function run's tool calls. It is the only path from
function code to the graph, so every rule that keeps a run inside its scope is
enforced here, per call:

- the tool must exist in this contract version (§6.3);
- the function must declare the tool's grant and the operator must still have
  it enabled — checked on every call so that revocation takes effect at the
  run's next call (§7.1);
- arguments are allow-listed per tool; anything that would change scope (graph,
  session, origin, correlation) is refused (§6.3);
- the invoking actor's access is evaluated through the authorization hook, with
  that actor's request context re-bound for the call (§7.2);
- writes carry ``function:<id>@<version>`` and the run's correlation id (§9);
- the tool-call budget and the per-message size limit apply (§8).

The broker is transport-agnostic: ``handle_request`` takes and returns one
JSON-RPC message as a dict. ``protocol.run_session`` drives it over a process's
standard streams.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import time
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, List, Mapping

from backend.runtime.authorization import (
    GRAPH_ACTION_MUTATE,
    GRAPH_ACTION_READ,
    use_request_authorization,
)
from backend.core.storage import build_node_update
from backend.service import access
from backend.service.attachments import FEDERATED_NODE_PREFIX
from backend.service.mutations import (
    _FEDERATION_BOOKKEEPING_METADATA_KEYS,
    edge_from_input,
    node_from_input,
)
from backend.service.serializers import serialize_edge, serialize_node

logger = logging.getLogger(__name__)

GRANT_GRAPH_READ = "graph:read"
GRANT_GRAPH_WRITE = "graph:write"
KNOWN_GRANTS = frozenset({GRANT_GRAPH_READ, GRANT_GRAPH_WRITE})

# JSON-RPC error code for every refusal the broker makes (§6.4).
BROKER_ERROR_CODE = -32000

# §6.4 data.code values
ERR_UNKNOWN_TOOL = "unknown_tool"
ERR_GRANT_DENIED = "grant_denied"
ERR_ACCESS_DENIED = "access_denied"
ERR_INVALID_ARGUMENTS = "invalid_arguments"
ERR_LIMIT_EXCEEDED = "limit_exceeded"
ERR_TOOL_FAILED = "tool_failed"
ERR_CONCURRENT_CALL = "concurrent_call"
ERR_ISOLATION_BELOW_MINIMUM = "isolation_below_minimum"

# Contract maximums (§8).
MAX_TOOL_CALLS = 200
MAX_MESSAGE_BYTES = 1024 * 1024
# Write arguments a dry run may collect in host memory.
MAX_PROPOSED_BYTES = 4 * 1024 * 1024

# These system actors are confined to the graph that authorized the trigger.
_GRAPH_BOUND_ACTORS = frozenset(
    {"function_webhook", "function_schedule", "function_graph_change"}
)

# Arguments a function may never pass: scope is fixed by the host (§3, §6.3).
SCOPE_ARGUMENTS = frozenset(
    {
        "graph_id",
        "session_id",
        "visualization_session_id",
        "event_origin",
        "event_session_id",
        "event_correlation_id",
        "federation_depth",
        "action",
    }
)

_MAX_ERROR_MESSAGE_CHARS = 500


@dataclass(frozen=True)
class ToolSpec:
    method: str  # GraphService method, also the authorization target
    grant: str | None
    action: str  # GRAPH_ACTION_READ or GRAPH_ACTION_MUTATE
    required: FrozenSet[str]
    optional: FrozenSet[str] = frozenset()

    @property
    def allowed(self) -> FrozenSet[str]:
        return self.required | self.optional


TOOLS: Dict[str, ToolSpec] = {
    "run_files.list": ToolSpec("list_run_files", None, GRAPH_ACTION_READ, frozenset()),
    "run_files.read": ToolSpec(
        "read_run_file",
        None,
        GRAPH_ACTION_READ,
        frozenset({"file_id"}),
        frozenset({"offset", "max_chars"}),
    ),
    "graph.search": ToolSpec(
        "search_graph",
        GRANT_GRAPH_READ,
        GRAPH_ACTION_READ,
        required=frozenset({"query"}),
        optional=frozenset(
            {
                "node_types",
                "limit",
                "tags_any",
                "tags_all",
                "tags_none",
                "metadata_filters",
                "include_archived",
                "semantic",
                "match_mode",
            }
        ),
    ),
    "graph.get_node": ToolSpec(
        "get_node_details",
        GRANT_GRAPH_READ,
        GRAPH_ACTION_READ,
        required=frozenset({"node_id"}),
    ),
    "graph.get_related": ToolSpec(
        "get_related_nodes",
        GRANT_GRAPH_READ,
        GRAPH_ACTION_READ,
        required=frozenset({"node_id"}),
        optional=frozenset({"relationship_types", "depth", "include_archived"}),
    ),
    "graph.find_similar": ToolSpec(
        "find_similar_nodes",
        GRANT_GRAPH_READ,
        GRAPH_ACTION_READ,
        required=frozenset({"name"}),
        optional=frozenset({"node_type", "threshold", "limit"}),
    ),
    "graph.add": ToolSpec(
        "add_nodes",
        GRANT_GRAPH_WRITE,
        GRAPH_ACTION_MUTATE,
        required=frozenset({"nodes"}),
        optional=frozenset({"edges", "expect_absent"}),
    ),
    "graph.update_node": ToolSpec(
        "update_node",
        GRANT_GRAPH_WRITE,
        GRAPH_ACTION_MUTATE,
        required=frozenset({"node_id", "updates"}),
        optional=frozenset(
            {"metadata_merge", "expected_updated_at", "expected_revision"}
        ),
    ),
    "graph.attach_run_file": ToolSpec(
        "add_node_attachment",
        GRANT_GRAPH_WRITE,
        GRAPH_ACTION_MUTATE,
        required=frozenset({"node_id", "file_id"}),
    ),
}


_HOST_NAME = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+\Z")


def host_grant(name: str) -> str:
    return "host:" + name


def valid_host_name(name: Any) -> bool:
    return (
        isinstance(name, str)
        and len(name) <= 100
        and bool(_HOST_NAME.fullmatch(name))
        and name.split(".", 1)[0] not in {"graph", "run_files"}
    )


def valid_grant(grant: Any, version: str) -> bool:
    return grant in KNOWN_GRANTS or (
        version == "8"
        and isinstance(grant, str)
        and grant.startswith("host:")
        and valid_host_name(grant[5:])
    )


@dataclass(frozen=True)
class HostToolScope:
    run_id: str
    function_id: str
    function_version: str
    correlation_id: str
    workspace_id: str | None
    graph_id: str | None
    actor_id: str | None
    actor_type: str | None
    chain_depth: int = 0


@dataclass(frozen=True)
class HostTool:
    handler: Callable[[HostToolScope, Mapping[str, Any]], Any]
    isolation_minimum: str = "degraded"


class HostToolRegistry:
    """Host-owned registrations; function packages cannot modify this registry."""

    def __init__(self):
        self._tools: Dict[str, HostTool] = {}

    def register(self, name: str, handler: Callable, *, isolation_minimum="degraded"):
        if (
            not valid_host_name(name)
            or name in TOOLS
            or name in self._tools
            or not callable(handler)
            or isolation_minimum not in {"degraded", "full"}
        ):
            raise ValueError("Invalid host tool registration")
        self._tools[name] = HostTool(handler, isolation_minimum)

    def get(self, name: str) -> HostTool | None:
        return self._tools.get(name)


def function_origin(function_id: str, function_version: str) -> str:
    """The event origin every write of a run carries (§9)."""
    return f"function:{function_id}@{function_version}"


@dataclass(frozen=True)
class BrokerContext:
    """Everything the host fixes for one run before it starts."""

    run_id: str
    function_id: str
    function_version: str
    declared_grants: FrozenSet[str]
    correlation_id: str
    # The invoking actor's request authorization inputs, as captured by
    # backend.runtime.authorization.get_current_request_authorization_inputs()
    # when the invocation was accepted. Re-bound for every tool call.
    authorization_inputs: Mapping[str, Any]
    # Live operator enablement; consulted on every call so revocation applies
    # to a run in progress (§7.1). Required: a default would fail open.
    grant_enabled: Callable[[str], bool]
    max_tool_calls: int = MAX_TOOL_CALLS
    max_message_bytes: int = MAX_MESSAGE_BYTES
    # backend.functions.run_files.RunFiles of a webhook call with files.
    run_files: Any = None
    contract_version: str = "1"
    session_id: str | None = None
    chain_depth: int = 0
    isolation_level: str = "degraded"
    # backend.functions.runner.RunCancellation, when the run can be cancelled.
    cancellation: Any = None
    # A list makes this a dry run (§11.2): write calls are added to it and
    # answered without being made.
    proposed_writes: List[Dict[str, Any]] | None = None
    # Confine an actor that is not itself a trigger to the graph of its scope.
    graph_bound: bool = False

    @property
    def dry_run(self) -> bool:
        return self.proposed_writes is not None

    @property
    def confined(self) -> bool:
        return (
            self.graph_bound
            or self.authorization_inputs.get("actor_type") in _GRAPH_BOUND_ACTORS
        )


@dataclass
class ToolCallRecord:
    """One entry of the run record's tool_calls (§11): no arguments or results."""

    tool: str
    outcome: str  # "ok" or a §6.4 data.code
    duration_ms: int


class BrokerError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def error_response(request_id: Any, code: str, message: str) -> Dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {
            "code": BROKER_ERROR_CODE,
            "message": message,
            "data": {"code": code},
        },
    }


def wire_size(message: Any) -> int:
    """Bytes the message takes on the wire, as protocol.py writes it."""
    return len(json.dumps(message, separators=(",", ":")).encode("utf-8")) + 1


def _sanitize(message: Any) -> str:
    text = str(message or "").strip() or "The operation failed."
    return text[:_MAX_ERROR_MESSAGE_CHARS]


class FunctionBroker:
    """Answers the tool calls of one function run."""

    def __init__(
        self,
        graph_service: Any,
        context: BrokerContext,
        host_tools: HostToolRegistry | None = None,
    ):
        self._service = graph_service
        self._host_tools = host_tools
        self._context = context
        self._calls_made = 0
        self.tool_calls: List[ToolCallRecord] = []
        self._proposed_bytes = 0
        # Nodes as the dry run's writes would have left them, for later writes.
        self._simulated_nodes: Dict[str, Dict[str, Any]] = {}
        # Requests beyond the budget are counted, not recorded, so a function
        # cannot grow host memory or the run record by repeating refused calls.
        self.calls_over_budget = 0

    @property
    def context(self) -> BrokerContext:
        return self._context

    def handle_request(self, message: Mapping[str, Any]) -> Dict[str, Any]:
        """Answer one JSON-RPC ``tool`` request; never raises."""
        request_id = message.get("id")
        params = message.get("params")
        name = params.get("name") if isinstance(params, Mapping) else None
        started = time.monotonic()
        self._calls_made += 1
        try:
            result = self._dispatch(params)
            response = {"jsonrpc": "2.0", "id": request_id, "result": result}
            if wire_size(response) > self._context.max_message_bytes:
                raise BrokerError(
                    ERR_TOOL_FAILED, "The response exceeds the message size limit."
                )
        except BrokerError as exc:
            self._record(name, exc.code, started)
            return error_response(request_id, exc.code, exc.message)
        except Exception:
            # A failing hook or enablement check must still end in an answer,
            # never in an exception out of the session.
            logger.exception(
                "Function run %s: tool call failed in the broker", self._context.run_id
            )
            self._record(name, ERR_TOOL_FAILED, started)
            return error_response(request_id, ERR_TOOL_FAILED, "The operation failed.")
        self._record(name, "ok", started)
        return response

    def refuse(
        self, message: Mapping[str, Any], code: str, text: str
    ) -> Dict[str, Any]:
        """Answer a request the protocol layer refuses before dispatch."""
        params = message.get("params")
        name = params.get("name") if isinstance(params, Mapping) else None
        self._calls_made += 1
        self._record(name, code, time.monotonic())
        return error_response(message.get("id"), code, text)

    # -- internals ---------------------------------------------------------

    def _record(self, name: Any, outcome: str, started: float) -> None:
        if self._calls_made > self._context.max_tool_calls:
            self.calls_over_budget += 1
            return
        self.tool_calls.append(
            ToolCallRecord(
                # Only names the contract defines: the function chose this text.
                tool=(
                    name
                    if isinstance(name, str)
                    and (
                        name in TOOLS
                        or (self._host_tools and self._host_tools.get(name))
                    )
                    else ""
                ),
                outcome=outcome,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        )

    @contextmanager
    def _run_context(self):
        """Bind the run's authorization, staging, and mutation context."""
        from backend.core.events.causation import function_mutation_context
        from backend.runtime.session_context import bind_function_origin, bind_session

        ctx = self._context
        scope = (
            access.restrict_function_graph(
                ctx.authorization_inputs.get("graph_id") or ""
            )
            if ctx.confined
            else nullcontext()
        )
        with (
            bind_session(ctx.session_id),
            bind_function_origin(
                {
                    "function_id": ctx.function_id,
                    "function_version": ctx.function_version,
                    "run_id": ctx.run_id,
                    "correlation_id": ctx.correlation_id,
                }
                if ctx.session_id
                else None
            ),
            use_request_authorization(
                **_authorization_kwargs(ctx.authorization_inputs)
            ),
            scope,
            function_mutation_context(
                function_origin(ctx.function_id, ctx.function_version),
                ctx.correlation_id,
                ctx.chain_depth,
            ),
        ):
            if (
                ctx.session_id
                and self._service.session_gate.named_mode(ctx.session_id) != "staged"
            ):
                raise BrokerError(ERR_ACCESS_DENIED, "Staged session required.")
            yield

    def _dispatch(self, params: Any) -> Any:
        ctx = self._context
        if self._calls_made > ctx.max_tool_calls:
            raise BrokerError(
                ERR_LIMIT_EXCEEDED, "The run has used its tool-call budget."
            )

        if not isinstance(params, Mapping) or not isinstance(params.get("name"), str):
            raise BrokerError(ERR_INVALID_ARGUMENTS, "params.name must be a string.")
        name = params["name"]
        arguments = params.get("arguments", {})
        if not isinstance(arguments, Mapping):
            raise BrokerError(
                ERR_INVALID_ARGUMENTS, "params.arguments must be an object."
            )

        spec = TOOLS.get(name)
        if spec is None:
            tool = self._host_tools.get(name) if self._host_tools else None
            if tool is None or ctx.contract_version != "8":
                raise BrokerError(ERR_UNKNOWN_TOOL, "Unknown tool.")
            grant = host_grant(name)
            if grant not in ctx.declared_grants or not ctx.grant_enabled(grant):
                raise BrokerError(
                    ERR_GRANT_DENIED, "The function's grants do not cover this tool."
                )
            if tool.isolation_minimum == "full" and ctx.isolation_level != "full":
                raise BrokerError(
                    ERR_ISOLATION_BELOW_MINIMUM,
                    "The run's isolation is below the tool minimum.",
                )
            if ctx.dry_run:
                raise BrokerError(
                    ERR_TOOL_FAILED, "Host tools are not called in a dry run."
                )
            scope = HostToolScope(
                ctx.run_id,
                ctx.function_id,
                ctx.function_version,
                ctx.correlation_id,
                ctx.authorization_inputs.get("workspace_id"),
                ctx.authorization_inputs.get("graph_id"),
                ctx.authorization_inputs.get("actor_id"),
                ctx.authorization_inputs.get("actor_type"),
                ctx.chain_depth,
            )
            # Host handlers keep the run's identity and scope but never its headers.
            identity = _authorization_kwargs(ctx.authorization_inputs)
            identity.pop("headers", None)
            identity.pop("authenticated_principal", None)
            with (
                self._run_context(),
                use_request_authorization(**identity),
            ):
                try:
                    result = tool.handler(scope, dict(arguments))
                    return json.loads(json.dumps(result, default=str))
                except Exception:
                    # Handler exceptions may contain arguments or credentials.
                    raise BrokerError(
                        ERR_TOOL_FAILED, "The operation failed."
                    ) from None
        if name == "graph.attach_run_file" and ctx.session_id:
            raise BrokerError(ERR_ACCESS_DENIED, "Attachments cannot be staged.")
        if name == "graph.attach_run_file" and ctx.contract_version not in {
            "3",
            "4",
            "5",
            "6",
            "7",
            "8",
        }:
            raise BrokerError(ERR_UNKNOWN_TOOL, "Unknown tool.")

        if spec.grant is not None and (
            spec.grant not in ctx.declared_grants or not ctx.grant_enabled(spec.grant)
        ):
            raise BrokerError(
                ERR_GRANT_DENIED, f"The function's grants do not cover {name}."
            )

        self._validate_arguments(spec, arguments)
        call_args = dict(arguments)
        if spec.action == GRAPH_ACTION_MUTATE and name != "graph.attach_run_file":
            call_args["event_origin"] = function_origin(
                ctx.function_id, ctx.function_version
            )
            call_args["event_correlation_id"] = ctx.correlation_id
        if spec.method == "add_nodes":
            call_args.setdefault("edges", [])
            call_args["allow_federated_endpoints"] = False
            if ctx.confined:
                graph_id = ctx.authorization_inputs.get("graph_id") or ""
                call_args["nodes"] = [
                    {
                        **node,
                        "metadata": {
                            **(node.get("metadata") or {}),
                            "origin_graph_id": graph_id,
                        },
                    }
                    for node in call_args["nodes"]
                ]

        with self._run_context():
            decision = access.evaluate_graph_access(
                self._service.authorization_hook,
                action=spec.action,
                target=spec.method,
            )
            if not decision.allowed:
                raise BrokerError(
                    ERR_ACCESS_DENIED,
                    _sanitize(decision.reason or "Graph access denied."),
                )
            if ctx.confined and not decision.graph_access.matches(
                graph_id=ctx.authorization_inputs.get("graph_id") or ""
            ):
                raise BrokerError(ERR_ACCESS_DENIED, "Graph access denied.")
            if spec.grant is None:
                # Run files need no grant, but the actor's access is still
                # checked so revoking it stops reads mid-run (§7.2).
                return self._call_run_file_tool(spec, call_args)
            if ctx.dry_run and spec.action == GRAPH_ACTION_MUTATE:
                result = self._simulate(name, spec, arguments, call_args)
            elif name == "graph.attach_run_file":
                from backend.runtime.extensions import (
                    bind_execution_context,
                    runtime_context,
                )
                from backend.service.attachment_tools import attach_run_file

                with bind_execution_context(
                    runtime_context(spec.method, correlation_id=ctx.correlation_id)
                ):
                    result = attach_run_file(self._service, ctx.run_files, **call_args)
            else:
                try:
                    result = getattr(self._service, spec.method)(**call_args)
                except Exception:
                    # Never forward internal exception text to function code.
                    logger.exception(
                        "Function run %s: tool %s raised", ctx.run_id, name
                    )
                    raise BrokerError(ERR_TOOL_FAILED, "The operation failed.")

        if spec.method == "find_similar_nodes":
            # The service applies no visibility narrowing to similarity search;
            # filter here so a function never sees more than the actor may.
            result = _narrow_similar_nodes(result, decision.graph_access)

        if isinstance(result, Mapping):
            if result.get("error_code") == ERR_ACCESS_DENIED:
                raise BrokerError(ERR_ACCESS_DENIED, _sanitize(result.get("message")))
            if result.get("success") is False:
                raise BrokerError(
                    ERR_TOOL_FAILED,
                    _sanitize(result.get("error") or result.get("message")),
                )

        # Round-trip so the function receives plain JSON (dates become strings);
        # handle_request then measures the whole response envelope.
        return json.loads(json.dumps(result, default=str))

    def _simulate(self, name, spec: ToolSpec, arguments, call_args) -> Dict[str, Any]:
        """Answer a write as the service would, without changing anything."""
        if spec.method == "add_node_attachment":
            raise BrokerError(ERR_TOOL_FAILED, "A dry run has no run files.")
        proposal = {"tool": name, "arguments": copy.deepcopy(dict(arguments))}
        try:
            json.dumps(proposal, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except ValueError:  # Also a lone surrogate; the caller could not read it.
            raise BrokerError(ERR_TOOL_FAILED, "The arguments are not valid JSON text.")
        self._proposed_bytes += wire_size(proposal)
        if self._proposed_bytes > MAX_PROPOSED_BYTES:
            raise BrokerError(
                ERR_LIMIT_EXCEEDED, "The dry run has used its budget for writes."
            )
        node_id = call_args.get("node_id")
        if spec.method == "update_node" and node_id not in self._simulated_nodes:
            current = self._service.get_node_details(node_id)
            if current.get("success") is False:
                return current
            self._simulated_nodes[node_id] = current["node"]
        try:
            if spec.method == "update_node":
                node = serialize_node(
                    build_node_update(
                        self._simulated_nodes[node_id],
                        call_args["updates"],
                        metadata_merge=call_args.get("metadata_merge", False),
                    )
                )
                self._simulated_nodes[node_id] = node
                self._context.proposed_writes.append(proposal)
                return {"success": True, "node": node, "nodes": [node]}
            nodes = [
                serialize_node(node_from_input(item)) for item in call_args["nodes"]
            ]
            edges = [
                serialize_edge(edge_from_input(item)) for item in call_args["edges"]
            ]
        except Exception:
            raise BrokerError(ERR_TOOL_FAILED, "Error validating input.")
        self._simulated_nodes.update((node["id"], node) for node in nodes)
        self._context.proposed_writes.append(proposal)
        return {
            "success": True,
            "added_node_ids": [node["id"] for node in nodes],
            "added_edge_ids": [edge["id"] for edge in edges],
            "nodes": nodes,
            "edges": edges,
        }

    def _call_run_file_tool(
        self, spec: ToolSpec, call_args: Dict[str, Any]
    ) -> Dict[str, Any]:
        result = getattr(self._service._attachment_read_tools, spec.method)(
            self._context.run_files, **call_args
        )
        if result.get("success") is False:
            code = (
                ERR_INVALID_ARGUMENTS
                if result.get("error_code") == "invalid_arguments"
                else ERR_TOOL_FAILED
            )
            raise BrokerError(code, "The operation failed.")
        return result

    @staticmethod
    def _validate_arguments(spec: ToolSpec, arguments: Mapping[str, Any]) -> None:
        FunctionBroker._validate_keys(spec, arguments)
        for key, cap in _ARGUMENT_CAPS.items():
            value = arguments.get(key)
            if key in arguments and (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 0 <= value <= cap
            ):
                raise BrokerError(
                    ERR_INVALID_ARGUMENTS, f"{key} must be an integer from 0 to {cap}."
                )
        if spec.method == "add_nodes":
            nodes = arguments.get("nodes")
            if not isinstance(nodes, list):
                raise BrokerError(ERR_INVALID_ARGUMENTS, "nodes must be a list.")
            for node in nodes:
                if not isinstance(node, Mapping):
                    raise BrokerError(
                        ERR_INVALID_ARGUMENTS, "Each node must be an object."
                    )
                _refuse_graph_scope(node)
                _refuse_reserved_id(node.get("id"))
            edges = arguments.get("edges", [])
            if not isinstance(edges, list):
                raise BrokerError(ERR_INVALID_ARGUMENTS, "edges must be a list.")
            for edge in edges:
                if not isinstance(edge, Mapping) or not all(
                    isinstance(edge.get(end), str) for end in ("source", "target")
                ):
                    raise BrokerError(
                        ERR_INVALID_ARGUMENTS,
                        "Each edge must be an object with string source and target.",
                    )
                _refuse_graph_scope(edge)
                for end in ("source", "target"):
                    _refuse_reserved_id(edge[end])
        if spec.method == "update_node":
            _refuse_reserved_id(arguments.get("node_id"))
            updates = arguments.get("updates")
            _refuse_graph_scope(updates)
            if (
                isinstance(updates, Mapping)
                and "metadata" in updates
                and arguments.get("metadata_merge") is not True
            ):
                # Replacing metadata wholesale would drop the host-set scope
                # keys this guard exists to protect.
                raise BrokerError(
                    ERR_INVALID_ARGUMENTS,
                    "Updating metadata requires metadata_merge: true.",
                )
        if spec.method == "add_node_attachment":
            if not all(
                isinstance(arguments.get(k), str) for k in ("node_id", "file_id")
            ):
                raise BrokerError(ERR_INVALID_ARGUMENTS, "Expected string identifiers.")
            _refuse_reserved_id(arguments["node_id"])

    @staticmethod
    def _validate_keys(spec: ToolSpec, arguments: Mapping[str, Any]) -> None:
        keys = set(arguments)
        scope = keys & SCOPE_ARGUMENTS
        if scope:
            raise BrokerError(
                ERR_INVALID_ARGUMENTS,
                "Scope is fixed by the host; not allowed: " + ", ".join(sorted(scope)),
            )
        unknown = keys - spec.allowed
        if unknown:
            raise BrokerError(
                ERR_INVALID_ARGUMENTS,
                "Unknown arguments: " + ", ".join(sorted(unknown))[:200],
            )
        missing = spec.required - keys
        if missing:
            raise BrokerError(
                ERR_INVALID_ARGUMENTS,
                "Missing arguments: " + ", ".join(sorted(missing)),
            )


# Bounds on work a single call can ask of the host (the session cannot be
# interrupted while a service call runs).
_ARGUMENT_CAPS = {"limit": 500, "depth": 3}

# Keys through which the storage and federation layers record a node's or
# edge's graph scope and provenance. A function may neither set nor clear them,
# at the top level (folded into metadata on add) or inside metadata.
_SCOPE_KEYS = frozenset(_FEDERATION_BOOKKEEPING_METADATA_KEYS) | {
    "is_federated_reference",
    "read_only",
    "adopted_from",
    "is_federated_lineage",
}


def _refuse_reserved_id(node_id: Any) -> None:
    """Federated reference nodes are host-managed mirrors of remote nodes."""
    if isinstance(node_id, str) and node_id.startswith(FEDERATED_NODE_PREFIX):
        raise BrokerError(
            ERR_INVALID_ARGUMENTS,
            f"Node ids starting with {FEDERATED_NODE_PREFIX} are reserved.",
        )


def _refuse_graph_scope(payload: Any) -> None:
    if not isinstance(payload, Mapping):
        return
    metadata = payload.get("metadata")
    if metadata is not None and not isinstance(metadata, Mapping):
        # The service coerces some non-mapping shapes (a list of pairs) into a
        # dict after this check would have run; accept only a mapping.
        raise BrokerError(ERR_INVALID_ARGUMENTS, "metadata must be an object.")
    found = set(payload) & _SCOPE_KEYS
    if isinstance(metadata, Mapping):
        found |= set(metadata) & _SCOPE_KEYS
    if found:
        raise BrokerError(
            ERR_INVALID_ARGUMENTS,
            "Scope is fixed by the host; not allowed: " + ", ".join(sorted(found)),
        )


_AUTHORIZATION_KEYS = (
    "authenticated_principal",
    "headers",
    "actor_id",
    "actor_type",
    "auth_source",
    "workspace_id",
    "workspace_kind",
    "graph_id",
)


def _authorization_kwargs(inputs: Mapping[str, Any]) -> Dict[str, Any]:
    return {key: inputs.get(key) for key in _AUTHORIZATION_KEYS}


def _narrow_similar_nodes(result: Any, graph_access: Any) -> Any:
    if not isinstance(result, Mapping) or not isinstance(
        result.get("similar_nodes"), list
    ):
        return result
    visible = []
    for item in result["similar_nodes"]:
        node = item.get("node") if isinstance(item, Mapping) else None
        metadata = node.get("metadata") if isinstance(node, Mapping) else None
        graph_id = str((metadata or {}).get("origin_graph_id") or "").strip()
        if graph_access.matches(graph_id=graph_id):
            visible.append(item)
    narrowed = dict(result)
    narrowed["similar_nodes"] = visible
    narrowed["total"] = len(visible)
    return narrowed
