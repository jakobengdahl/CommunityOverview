"""
MCP (Model Context Protocol) tools registration for graph operations.

This module registers all GraphService methods as MCP tools that can be
called by LLMs through the MCP protocol.

Usage:
    from mcp.server.mcpserver import MCPServer
    from backend.service import GraphService, register_mcp_tools
    from backend.core import GraphStorage

    mcp = MCPServer("community-knowledge-graph")
    storage = GraphStorage("graph.json")
    service = GraphService(storage)
    tools_map = register_mcp_tools(mcp, service)
"""

from .attachment_tools import ATTACHMENT_READ_DEFAULT_CHARS

import functools
import inspect
import json
import logging
import math
import secrets
from typing import List, Optional, Dict, Any, Callable, Tuple, get_origin

from contextvars import ContextVar

from mcp.server.mcpserver import MCPServer
from starlette.requests import Request as StarletteRequest

from backend.core.session_auto_add import AutoAddRuleError
from backend.service.mcp_widget import (
    MCP_APP_MIME_TYPE,
    WIDGET_RESOURCE_URI,
    build_widget_html,
    widget_resource_meta,
    widget_tool_meta,
)
from backend.core.storage_search import MATCH_MODE_SUBSTRING
from backend.core.session_store import (
    NEW_SESSION_EDGE_INTENSITY,
    AnnotationFieldConflict,
    AnnotationLimitReached,
    OpError,
    is_valid_session_id,
)
from backend.core.session_manager import (
    AnnotationNotFound,
    AnnotationRecentlyDeleted,
    ImageBudgetExceeded,
    LayoutBusy,
    LeaseConflict,
    OpBatchTooLarge,
    RateLimited,
    RevisionConflict,
    SessionLimitReached,
    SessionNotFound,
    _ADDITIVE_ACTIONS,
    _REPLACING_ACTIONS,
)
from backend.core.image_ingest import (
    ImageFetchError,
    InvalidImageData,
    OptimizedImageTooLarge,
    SourceImageTooLarge,
    UnsupportedImageType,
    decode_image_data,
    fetch_image_bytes,
    optimize_image,
)
from backend.core.session_annotations import (
    build_note_annotation,
    build_note_patch,
    is_note,
    project_note,
    ALL_ANNOTATION_TYPES,
    ATTACHABLE_ANNOTATION_TYPES,
    GENERIC_ANNOTATION_TYPES,
    HEATMAP_DEFAULT_INTENSITY,
    HEATMAP_TYPE,
    IMAGE_TYPE,
    REFERENCE_TYPE,
    annotation_type_of,
    build_annotation,
    build_annotation_patch,
    build_group_annotation,
    group_member_origins,
    is_generic_annotation,
    is_group,
    normalize_generic_type,
    project_annotation,
    reference_content_error,
    resolve_annotation_type_alias,
    translate_freehand_points,
    translate_line_endpoints,
)
from backend.config.config_loader import build_session_url, get_coverage_description
from backend.core import layer_store
from backend.core.write_modes import WriteModeRefused
from backend.runtime import session_context
from backend.runtime.authorization import (
    GRAPH_ACTION_MUTATE,
    GRAPH_ACTION_READ,
    use_request_authorization,
)
from . import access, graph_merge_plan, session_capture, templates
from .service import GraphService
from .session_layout import suggest_layout
from .staging import refusal_result, session_storage_error
from .system_nodes import SYSTEM_CREATE_MODELS, make_system_create_tools

logger = logging.getLogger(__name__)

# Server-owned session state records node x/y but not rendered node dimensions
# (design §3.8: the browser no longer uploads canvas geometry). The layout tools
# advertise this typical node box (model-space units at zoom 1) as a spacing
# estimate; it is not a bound — see _NODE_WIDTH_BOUNDS.
_ASSUMED_NODE_SIZE = {"width": 220, "height": 120}

# The rendered width range of a card node's outer box, which the canvas CSS
# guarantees (.graph-custom-node in packages/ui-graph-canvas CustomNode.css:
# min-width/max-width under box-sizing: border-box, border included). Unlike
# _ASSUMED_NODE_SIZE this is a bound, not a guess: a column pitch of ``max`` plus a
# gap never overlaps horizontally between card nodes. A node drawn with a configured shape
# takes its width from the shape and its scale instead, so it is not covered.
# Height wraps with the label, so it has no bound.
_NODE_WIDTH_BOUNDS = {"min": 150, "max": 250}

# Gaps between cards in get_visualization_layout's suggested_positions: room
# for edge labels between columns, for wrapped labels between rows.
_SUGGESTED_GAP = {"x": 110, "y": 60}

# summon_session_viewport: who summoned, when the caller names no one, and the
# largest node set one summon may frame (the add_nodes_to_session batch size).
_SUMMON_DEFAULT_DISPLAY_NAME = "AI assistant"
_SUMMON_MAX_NODE_IDS = 500

# Stable client id the shared-session op protocol attributes MCP layout writes to,
# so an AI agent is just another collaborator (design 3.8) and rate limiting /
# presence group all its writes together.
_MCP_LAYOUT_CLIENT_ID = "mcp-agent"

# The same agent identity, used to attribute session lifecycle writes (rename,
# delete) so an assistant's session management is auditable as one actor.
_MCP_SESSION_CLIENT_ID = "mcp-agent"

# SESSION_ID_RE also accepts the older two-group form, which is what the tools'
# own docstring examples use, so the message must not name only the long one.
_INVALID_SESSION_ID_ERROR = session_capture.INVALID_SESSION_ID_MESSAGE


# Server-assigned default when an assistant creates a session without a name
# (contract §4: names are non-unique and the server fills a default).
_DEFAULT_SESSION_NAME = "Untitled session"

# Appended to every undelivered-push warning: an agent that simply retries an
# undelivered push gets the same silence. It deliberately names
# this report, not connect_to_visualization_session, as the verdict: that tool
# is read before the push, and a consumer present then can be gone by the time
# the push is sent.
_UNDELIVERED_PUSH_REMEDY = (
    " To change what the session holds whether or not a canvas is open, use "
    "add_nodes_to_session. Trust this report rather than a "
    "reachability check made before the push (connect_to_visualization_session): "
    "a client present then may have left by the time the push was sent."
)


# How a tool treats the session a request acts in (docs/SESSION_OVERLAY_CONTRACT
# .md §16.1). A graph write stages in a staged session; a graph read composes
# in one (§8). Both take the session as
# `visualization_session_id`. A session tool names its own session; any other
# tool refuses a session with `session_not_supported`.
_STAGING_TOOLS = frozenset(
    {
        *SYSTEM_CREATE_MODELS,
        "add_nodes",
        "update_node",
        "batch_update_nodes",
        "delete_nodes",
        "update_edge",
        "delete_edges",
        "archive_nodes",
        "unarchive_nodes",
        "archive_edges",
        "unarchive_edges",
    }
)
_COMPOSING_TOOLS = frozenset(
    {
        "search_graph",
        "get_node_details",
        "get_related_nodes",
        "find_similar_nodes",
        "find_similar_nodes_batch",
        "get_graph_stats",
        "describe_graph",
        "get_subtypes",
        "get_type_conventions",
        "audit_relationship_applicability",
        "list_content_warnings",
        "show_graph_widget",
    }
)
# The refusals a session tool passes on rather than reading the main graph.
_SESSION_REFUSALS = frozenset(
    {
        session_context.SESSION_NOT_FOUND,
        session_context.STAGED_UNSUPPORTED,
    }
)
# The read tools whose `visualization_session_id` was a push target first.
_PUSHING_TOOLS = frozenset({"search_graph", "get_related_nodes"})

# Tools that take a session id as a plain argument and answer every refusal
# with their own codes: the session is never reconciled with a bound one.
_RAW_SESSION_TOOLS = frozenset(
    {
        "save_session_view",
        "save_template",
        "insert_template",
        "list_templates",
        "get_template",
        "update_template",
        "delete_template",
    }
)


_NO_MCP_MESSAGE = object()
_mcp_message_request = ContextVar("mcp_message_request", default=_NO_MCP_MESSAGE)


async def _bind_mcp_message_request(context, call_next):
    token = _mcp_message_request.set(context.request)
    try:
        return await call_next(context)
    finally:
        _mcp_message_request.reset(token)


def in_mcp_message() -> bool:
    """Whether the current call serves a message from an MCP client."""
    return _mcp_message_request.get() is not _NO_MCP_MESSAGE


def _message_request(mcp) -> Tuple[bool, Any]:
    """Return the current MCP message's HTTP request, if any."""
    request = _mcp_message_request.get()
    if request is _NO_MCP_MESSAGE:
        return False, None
    return True, request if isinstance(request, StarletteRequest) else None


def _message_session(request) -> Optional[str]:
    """The session an MCP message's HTTP request names in its header."""
    if request is None:
        return None
    named = {
        value.strip()
        for value in request.headers.getlist(session_context.SESSION_ID_HEADER)
    }
    if len(named) > 1:
        first, second = sorted(named)[:2]
        raise session_context.mismatch(first, second)
    session_id = named.pop() if named else None
    if session_id == "":
        raise session_context.not_found(session_id)
    return session_id


def _session_aware(
    func: Callable,
    is_retired: Callable[[str], bool],
    is_staged: Callable[[str], bool],
    message_request: Callable[[], Tuple[bool, Any]] = lambda: (False, None),
    sessions_unreadable: Callable[[], bool] = lambda: False,
):
    """Wrap a tool so the session it acts in is decided once, before it runs.

    The session a request bound - the HTTP header of the MCP message, or the
    binding of a caller of ``tools_map`` - and the one the tool names must
    agree (`session_mismatch`). A staging or composing tool then runs bound to
    that session; the graph service decides from its write mode whether a
    write stages. A session tool's own session must not be a retired one. Any
    other tool refuses a bound session.

    The three read tools already took `visualization_session_id` as a push
    target before sessions could stage, and a push may go to a session with no
    stored state yet. So on them the argument binds the session only when it
    names a staged-session record or a document whose mode is staged;
    otherwise it stays a push target.
    """
    name = func.__name__
    params = inspect.signature(func).parameters
    if name in _RAW_SESSION_TOOLS:
        kind, key = "raw", None
    elif name in _STAGING_TOOLS or name in _COMPOSING_TOOLS:
        kind, key = (
            ("stage" if name in _STAGING_TOOLS else "compose"),
            (session_context.SESSION_ARGUMENT),
        )
    elif "session_id" in params:
        kind, key = "session", "session_id"
    elif session_context.SESSION_ARGUMENT in params:
        kind, key = "session", session_context.SESSION_ARGUMENT
    else:
        kind, key = None, None

    def run(bound, args, kwargs):
        if kind == "raw":
            return func(*args, **kwargs)
        if kind is None:
            if bound is not None:
                raise session_context.not_supported(f"tool {name}")
            return func(*args, **kwargs)
        named = kwargs.get(key)
        if (bound or named) and sessions_unreadable():
            raise session_context.sessions_unreadable()
        if named is not None and not isinstance(named, str):
            raise session_context.not_found(str(named))
        if kind == "session":
            session_context.reconcile(bound, named)
            if named and is_retired(named):
                raise session_context.not_found(named)
            return func(*args, **kwargs)
        if named == "" and name not in _PUSHING_TOOLS:
            # As for an empty header: a templated-out id names no session, and
            # reading it as none would turn a staged write into a direct one.
            raise session_context.not_found(named)
        session = session_context.reconcile(bound, named)
        if name in _PUSHING_TOOLS and bound is None and named and not is_staged(named):
            return func(*args, **kwargs)
        with session_context.bind_session(session):
            return func(*args, **kwargs)

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            in_message, request = message_request()
            inherited = session_context.current_session_id()
            if isinstance(request, StarletteRequest):
                inherited = request.scope.get("mcp_opening_session") or inherited
            if not in_message:
                return run(inherited, args, kwargs)
            # This message's own headers, for the session and for the
            # authorization inputs alike. What the task inherited is the
            # session of the request that opened the MCP connection; a
            # connection opened in a session stays in it, so a message
            # naming another session, or none, is refused rather than
            # written somewhere its client does not expect.
            bound = _message_session(request)
            if inherited is not None and bound != inherited:
                raise session_context.SessionRefused(
                    session_context.SESSION_MISMATCH,
                    "this MCP connection was opened in a session; every "
                    "message on it must name that same session",
                )
            authorization = (
                use_request_authorization(headers=request.headers)
                if request is not None
                else use_request_authorization()
            )
            with authorization, session_context.bind_session(bound):
                return run(bound, args, kwargs)
        except session_context.SessionRefused as exc:
            if kind == "raw":
                # Only the message's own session headers can refuse here.
                return {"success": False, "error": "invalid_request"}
            from .attachment_tools import audit_attachment_refusal, tool_caller

            with tool_caller("mcp"):
                audit_attachment_refusal(name, exc.to_result()["error"])
            return exc.to_result()

    return wrapper


_MEMBERSHIP_UNAPPLIED_WARNING = (
    "Nothing received this push: the server could not store the session it "
    "targets (the session id may be retired, or the server's session limit "
    "reached), so its nodes were not added and it was sent to no browser."
    + _UNDELIVERED_PUSH_REMEDY
)


def _undelivered_push_warning(
    *,
    registry_configured: bool,
    legacy_enqueued: bool,
    legacy_consumers: int,
    hub_configured: bool,
    hub_publish_failed: bool,
    hub_presence_read: bool,
    hub_published: bool,
    hub_clients: int,
    outcome_unknown: bool,
    legacy_withheld: bool = False,
) -> str:
    """Say why nothing received a push, reading the reason off the actual state.

    Several distinct states leave a push undelivered and they do not share a
    remedy, so one fixed sentence would be a false statement in some of them: a
    stale queue entry with nothing draining it is not the same situation as
    nobody having opened the session, and neither is a client connected to a
    session the store does not hold.

    That cuts both ways, which is why the two hub failures are told apart rather
    than sharing a clause. A publish that raised means nothing reached the hub at
    all — knowable, and not the same as an empty session. A publish that
    *succeeded* while the presence count could not be read means the command did
    go to the hub's subscribers and only their number is unknown; calling that
    "nothing received this push" would deny a delivery that may well have
    happened, so the whole sentence switches to the unknown form instead.
    """
    if not registry_configured:
        legacy_reason = "no legacy push channel is configured"
    elif legacy_withheld:
        legacy_reason = (
            "it was not sent to the legacy push channel, since the server could "
            "not confirm its nodes were added to the session"
        )
    elif legacy_enqueued and legacy_consumers == 0:
        legacy_reason = (
            "the session's legacy push channel has a registry entry but nothing "
            "draining it (an entry outlives the browser that created it, and is "
            "also created without one), so the command waits in its queue and a "
            "browser that opens the session later may still apply it"
        )
    else:
        legacy_reason = "no browser is holding the session's legacy push channel"

    if not hub_configured:
        hub_reason = "no shared-session hub is configured"
    elif hub_publish_failed:
        hub_reason = (
            "the publish to the shared-session hub failed, so nothing was "
            "published there"
        )
    elif hub_published and not hub_presence_read:
        # Both presence branches sit before the clauses below, which would
        # otherwise read the count the except arm forced to zero as a real zero.
        hub_reason = (
            "the command was published to the shared-session hub, but its "
            "presence count could not be read, so whether a client received it "
            "is unknown"
        )
    elif not hub_presence_read:
        # Nothing was published (a falsy return establishes that), and the count
        # is unknown — so this may not claim that nobody is connected.
        hub_reason = (
            "the session has no stored state, so the hub had nothing to publish "
            "to, and its presence count could not be read"
        )
    elif hub_clients > 0 and not hub_published:
        hub_reason = (
            "a client is connected to its op stream, but the session has no "
            "stored state, so the hub had nothing to publish to"
        )
    elif hub_clients == 0:
        hub_reason = "its op stream has no connected client"
    else:  # pragma: no cover - published to a connected client is a delivery
        hub_reason = "the shared-session hub did not deliver it"

    prefix = (
        "It is not known whether anything received this push: "
        if outcome_unknown
        else "Nothing received this push: "
    )
    return (
        prefix + "; ".join([legacy_reason, hub_reason]) + "." + _UNDELIVERED_PUSH_REMEDY
    )


def keep_result_wrapper(mcp) -> None:
    """Publish every dict-returning tool's structured output as ``{"result": ...}``.

    Clients read ``structuredContent.result``. mcp 2.3 wrapped ``Dict[str, Any]``
    and bare ``dict`` returns; 2.4 publishes the former unwrapped and the latter
    with no structured output. Idempotent, so it runs after each registration batch.
    """
    if not isinstance(mcp, MCPServer):
        return
    from pydantic import create_model

    for tool in mcp._tool_manager.list_tools():
        meta = tool.fn_metadata
        if meta.wrap_output:
            continue
        annotation = inspect.signature(tool.fn).return_annotation
        if annotation is not dict and get_origin(annotation) is not dict:
            continue
        # type(meta) keeps the argument-handling subclasses set at registration.
        tool.fn_metadata = type(meta)(
            arg_model=meta.arg_model,
            output_model=create_model(f"{tool.name}Output", result=annotation),
            wrap_output=True,
        )


def register_mcp_tools(
    mcp,
    service: GraphService,
    session_registry=None,
    session_manager=None,
    auto_add_registry=None,
    widget_dist_path=None,
    *,
    attachment_access: str = "off",
    profile_publisher=None,
) -> Dict[str, Callable]:
    """
    Register all GraphService methods as MCP tools.

    Args:
        mcp: MCPServer instance to register tools with
        service: GraphService instance to use for operations
        session_registry: legacy single-consumer visualization push registry
        session_manager: new shared-session manager; pushes are additionally
            broadcast to its hub subscribers so an AI agent is just another
            collaborator (design 3.8)
        auto_add_registry: SessionAutoAddRegistry backing the session-scoped
            auto-add agents (create/list/remove tools below). None disables
            those tools (they return an error).
        attachment_access: Attachment tool grant (off/read/read_write); filters
            both MCP registration and the returned execution map.
        widget_dist_path: directory holding the built widget bundle inlined
            into the MCP UI resource; defaults to ``frontend/widget/dist``.

    Returns:
        Dict mapping tool names to their functions (for ChatProcessor)
    """
    from backend.runtime.attachment_access import (
        ATTACHMENT_TOOLS,
        attachment_tool_allowed,
        attachment_tool_refusal,
        validate_attachment_setting,
    )

    if isinstance(mcp, MCPServer):
        mcp.middleware.append(_bind_mcp_message_request)

    validate_attachment_setting(attachment_access, "MCP_ATTACHMENT_TOOLS")
    tools_map = {}

    def _push(session_id, tool_name, result):
        """Push *result*, and report on *result* whether anything received it.

        The three read tools return the service payload verbatim, so without
        this an agent cannot tell a push that landed on a canvas from one that
        went nowhere: the session's stored state says what it holds, not
        whether a canvas showed it.

        What keeps this report out of what the canvas receives is the copy
        ``_push_to_session`` takes (``command_result = dict(result)``), not the
        ordering here: both delivery paths hand the command over asynchronously
        — the legacy queue via ``loop.call_soon``, the hub by passing the object
        to subscribers — so a later mutation of a shared ``result`` would still
        be visible to them. Do not remove that copy.

        A read tool's push writes the session (membership, a loaded view's
        layout and annotations), so it needs the same MUTATE grant as
        ``add_nodes_to_session``; a caller without it still gets the read.
        """
        if session_id and tool_name in _PUSHING_TOOLS:
            denied = _authorize_session(GRAPH_ACTION_MUTATE, tool_name)
            if denied:
                delivery = {
                    "requested": True,
                    "delivered": False,
                    "status": "not_delivered",
                    "live_consumers": 0,
                    "error_code": denied["error_code"],
                    "warning": "Not pushed: this caller may not change the "
                    "session. " + denied["message"],
                }
                if isinstance(result, dict):
                    result["visualization_delivery"] = delivery
                return delivery
        delivery = _push_to_session(
            session_registry, session_id, tool_name, result, session_manager
        )
        if session_id and isinstance(result, dict):
            result["visualization_delivery"] = delivery
            if "error_code" in delivery:
                result.update(success=False, error=delivery["error_code"])
        return delivery

    def _claimed_node_ids(session_id, node_refs):
        """The session's *node* ids that currently hold a selection claim.

        Claims are advisory soft-locks on session *elements*, so the claim map
        can hold edge ids as well as node ids. Both read tools report this as
        ``selected_node_ids``, so it is narrowed to the session's node
        references — an agent must be able to feed the field straight into a
        node argument such as ``apply_visualization_layout``'s positions map.
        """
        refs = set(node_refs)
        return [e for e in session_manager.claimed_elements(session_id) if e in refs]

    def _session_view_state(session_id):
        """Return ``(visible_node_ids, selected_node_ids)`` as the server sees them.

        Session state is server-owned (design §3.8): visible nodes come from the
        shared-session store's node references, the current selection from the
        advisory claim map narrowed to those same references. The browser no
        longer uploads canvas state — an MCP tool reads the same state every
        collaborator converges on.

        Both halves are read off the stored session, so a session the manager
        does not hold reports an empty selection rather than claims that outlived
        it: the claim map is not purged when a session is deleted.
        """
        visible: list = []
        selected: list = []
        if session_manager is not None:
            session = session_manager.get_session(session_id)
            if session is not None:
                node_refs = session.state.get("node_refs", [])
                hidden = set(session.state.get("hidden_node_ids", []))
                visible = [n for n in node_refs if n not in hidden]
                selected = _claimed_node_ids(session_id, node_refs)
        return visible, selected

    def _session_facts(session_id):
        """Return ``(has_stored_state, clients, push_target)`` for *session_id*.

        Two independent things can be true of a session id, and a tool that
        conflates them misleads the caller either way:

        - **stored state** — the session exists in the session store (design
          §3.1). This is what the tools acting on stored state
          (``add_nodes_to_session``, the layout tools) need; it is created by
          ``create_visualization_session`` or lazily by a browser's first
          change, so a browser sitting on a fresh session has none yet.
        - **a push destination** — either clients reporting presence on the op
          stream (``clients``) or a consumer draining the legacy push queue
          (``push_target``). ``_push_to_session`` sends to both, but neither is
          proof that a given push was read. ``push_target`` is deliberately the
          consumer count, not ``session_exists``: a registry entry outlives the
          browser that created it and is also created with no browser at all
          (``mint_trigger_token``, the session auto-add tools), so an entry
          alone would report a canvas nobody has open. A presence count is a
          live client, but the hub publishes only for a session with stored
          state. Whether a push reached a consumer is the
          ``visualization_delivery`` report that ``_push_to_session`` returns,
          not either of these facts.

        Gating the read tools on the registry alone made a session created and
        populated over MCP — with no browser ever opened — report not-found even
        though its state was there and ``get_visualization_layout`` read it fine.
        """
        stored = (
            session_manager is not None
            and session_manager.get_session(session_id) is not None
        )
        clients = (
            session_manager.connected_count(session_id)
            if session_manager is not None
            else 0
        )
        # A registry that cannot report its consumers cannot support a claim
        # that anything is reading its queue.
        has_consumer = getattr(session_registry, "has_consumer", None)
        push_target = bool(callable(has_consumer) and has_consumer(session_id))
        return stored, clients, push_target

    def _staged_status(session_id: str) -> str:
        if session_manager is None:
            return layer_store.STATUS_NONE
        return session_manager.write_modes.staged_status(session_id)

    def _sessions_unreadable() -> bool:
        return (
            session_manager is not None
            and session_manager.write_modes.store_holds_unreadable_records()
        )

    def register_tool(func: Callable) -> Callable:
        """Register a function as both MCP tool and in tools_map."""
        if not attachment_tool_allowed(func.__name__, attachment_access):
            return func
        if func.__name__ in ATTACHMENT_TOOLS:
            if service.attachment_settings is None:
                return func
            original = func

            @functools.wraps(original)
            def func(*args, **kwargs):
                from .attachment_tools import audit_attachment_refusal, tool_caller

                with tool_caller("mcp"):
                    refused = attachment_tool_refusal(
                        original.__name__, attachment_access, service.authorization_hook
                    )
                    if refused is not None:
                        audit_attachment_refusal(
                            original.__name__, refused["error_code"]
                        )
                        return refused
                    from .attachment_tools import attachment_argument_refusal

                    invalid = attachment_argument_refusal(
                        original.__name__, original, args, kwargs
                    )
                    if invalid is not None:
                        return invalid
                    return original(*args, **kwargs)

        wrapped = _session_aware(
            func,
            lambda sid: _staged_status(sid) == layer_store.STATUS_RETIRED,
            service.session_gate.is_staged,
            lambda: _message_request(mcp),
            _sessions_unreadable,
        )
        if func.__name__ in ATTACHMENT_TOOLS:

            @functools.wraps(wrapped)
            async def async_tool(*args, **kwargs):
                import asyncio

                return await asyncio.to_thread(wrapped, *args, **kwargs)

            mcp.tool()(async_tool)
            # Keep the public schema, but handle validation refusals before
            # MCPServer can turn a ValidationError (including inputs) into ToolError.
            from mcp.server.mcpserver import MCPServer
            from mcp.server.mcpserver.utilities.func_metadata import FuncMetadata
            from pydantic import ValidationError

            if isinstance(mcp, MCPServer):

                class AttachmentMetadata(FuncMetadata):
                    def validate_arguments(self, arguments):
                        try:
                            return super().validate_arguments(arguments)
                        except ValidationError:
                            return {"__invalid_attachment_arguments__": True}

                    async def call_fn(
                        self,
                        fn,
                        fn_is_async,
                        arguments,
                        arguments_to_pass_directly=None,
                    ):
                        if "__invalid_attachment_arguments__" in arguments:
                            from .attachment_tools import (
                                audit_attachment_refusal,
                                error,
                                tool_caller,
                            )

                            with tool_caller("mcp"):
                                audit_attachment_refusal(
                                    fn.__name__, "invalid_arguments"
                                )
                            return error("invalid_arguments")
                        return await super().call_fn(
                            fn, fn_is_async, arguments, arguments_to_pass_directly
                        )

                tool = mcp._tool_manager.get_tool(func.__name__)
                tool.fn_metadata = AttachmentMetadata(**tool.fn_metadata.__dict__)
        else:
            mcp.tool()(wrapped)
            from mcp.server.mcpserver import MCPServer

            if func.__name__ in _RAW_SESSION_TOOLS and isinstance(mcp, MCPServer):
                from mcp.server.mcpserver.utilities.func_metadata import FuncMetadata

                class RawArgumentMetadata(FuncMetadata):
                    # The tool validates its own arguments, as REST does, so a
                    # wrong type answers `invalid_request`, not a ToolError.
                    def validate_arguments(self, arguments):
                        return {
                            k: v
                            for k, v in arguments.items()
                            if k in self.arg_model.model_fields
                        }

                tool = mcp._tool_manager.get_tool(func.__name__)
                tool.fn_metadata = RawArgumentMetadata(**tool.fn_metadata.__dict__)
                # The Python defaults only let a missing argument reach the
                # tool's own validation; the advertised schema requires all.
                properties = {
                    k: {f: v for f, v in prop.items() if f != "default"}
                    for k, prop in tool.parameters["properties"].items()
                }
                tool.parameters = {
                    **tool.parameters,
                    "properties": properties,
                    "required": (
                        list(properties)
                        if func.__name__ == "save_session_view"
                        else {
                            "save_template": [
                                "session_id",
                                "name",
                                "expected_revision",
                            ],
                            "insert_template": ["session_id", "template_id"],
                            "list_templates": [],
                            "get_template": ["template_id"],
                            "update_template": ["template_id", "expected_revision"],
                            "delete_template": ["template_id", "expected_revision"],
                        }[func.__name__]
                    ),
                }
        tools_map[func.__name__] = wrapped
        return wrapped

    @register_tool
    def list_node_attachments(node_id: str) -> Dict[str, Any]:
        """List untrusted attachment metadata for a visible node."""
        return service.attachment_tool_list(node_id)

    @register_tool
    def read_node_attachment(
        node_id: str,
        attachment_id: str,
        offset: int = 0,
        max_chars: int = ATTACHMENT_READ_DEFAULT_CHARS,
    ) -> Dict[str, Any]:
        """Read untrusted file text with citation locators."""
        return service.attachment_tool_read(node_id, attachment_id, offset, max_chars)

    @register_tool
    def search_node_attachments(
        query: str, node_ids: List[str], top_k: int = 8
    ) -> Dict[str, Any]:
        """Search files on up to 20 visible nodes; report unreadable files."""
        return service.attachment_tool_search(query, node_ids, top_k)

    @register_tool
    def add_node_attachment(
        node_id: str,
        filename: str,
        content_text: Optional[str] = None,
        content_base64: Optional[str] = None,
        content_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Attach one file to a node, as the REST upload does.

        Give exactly one of `content_text` (stored as its UTF-8 bytes) or
        `content_base64` (standard base64). At most
        `ATTACHMENT_MCP_MAX_DECODED_BYTES` decoded bytes, 3,000,000 by default
        and at most that: the MCP transport refuses request bodies over 4 MiB,
        and 3,000,000 bytes are 4,000,000 base64 characters. Keep `content_text` well under 3 MB, since JSON escaping
        grows it in transit. A larger file goes through
        `POST /api/nodes/{node_id}/attachments`, which keeps the full per-file
        limit.

        The type is sniffed from the bytes; `content_type` is diagnostic only.
        Sniffing, node-type and archive rules, limits and error codes are the
        REST upload's.

        Returns:
            `{"success": true, "attachment": <record>}`, or an error with
            `error_code`.
        """
        return service.attachment_tool_add(
            node_id, filename, content_text, content_base64, content_type
        )

    @register_tool
    def delete_node_attachment(node_id: str, attachment_id: str) -> Dict[str, Any]:
        """Delete one attachment from a node, as the REST delete does."""
        return service.attachment_tool_delete(node_id, attachment_id)

    # ==================== Search Tools ====================

    @register_tool
    def search_graph(
        query: str,
        node_types: Optional[List[str]] = None,
        limit: int = 50,
        action: Optional[str] = None,
        federation_depth: Optional[int] = None,
        tags_any: Optional[List[str]] = None,
        tags_all: Optional[List[str]] = None,
        tags_none: Optional[List[str]] = None,
        metadata_filters: Optional[List[Dict[str, Any]]] = None,
        include_archived: bool = False,
        semantic: bool = False,
        match_mode: str = MATCH_MODE_SUBSTRING,
        visualization_session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Search for nodes in the graph based on text query, with optional generic
        tag and metadata filtering.

        The tag/metadata filters are use-case agnostic: they match on whatever
        tags and metadata a deployment has put on its nodes and hardcode no field
        names or values. Pass an empty query ("") to filter purely by tags and/or
        metadata. When no filter argument is given the search behaves exactly as
        before.

        By default the query is matched lexically (substring). Multi-word or
        natural-language queries that no node contains verbatim therefore match
        nothing lexically; set ``match_mode="any_term"`` to match any single term
        instead, or ``semantic=True`` to rank nodes by embedding meaning.
        As a safety net the search falls back to semantic ranking automatically
        when a non-empty lexical query matches no local node, so such a
        query's local results come only from that fallback (none where no
        embedding model is available); federated results are always matched
        lexically in the requested ``match_mode``. The response includes a
        ``"semantic"`` boolean
        indicating whether semantic ranking produced the returned nodes.

        Args:
            query: Search text, matched against a node's name, description,
                summary, tags, subtypes, aliases and type label; local and
                federated nodes are matched on the same fields. Use "" to match
                on the filters alone.
            node_types: List of node types to filter on (Actor, Initiative, etc.)
            limit: Max number of results (default 50)
            action: Optional action for frontend ('add_to_visualization' to add to current view)
            tags_any: Keep only nodes carrying at least one of these tags (OR).
            tags_all: Keep only nodes carrying every one of these tags (AND).
            tags_none: Drop nodes carrying any of these tags (exclude).
            metadata_filters: A list of generic metadata filters, each a dict
                ``{"key": <field>, "values": [...], "match": "any"|"all"|"none"}``.
                ``any`` (default) keeps a node whose metadata value(s) at ``key``
                intersect the given values; ``all`` requires every given value to
                be present (for list-valued metadata); ``none`` excludes nodes that
                match any given value. Values compare as strings. Multiple filters
                combine with AND.
            include_archived: When False (default) archived nodes and edges are
                excluded. Set True to include archived items in the results.
            semantic: When True, rank results by embedding meaning (cosine
                similarity) instead of lexical substring matching. Default False
                keeps the lexical behavior. A query other than "" or "*" that
                matches no local node of the requested types (archived nodes
                count only with ``include_archived``) falls back to semantic
                ranking for local results. The check runs before tag, metadata
                and access filters, so a match those filters remove gets no
                fallback.
            match_mode: How the lexical query is matched. ``"substring"``
                (default) requires the whole query verbatim — unchanged
                behaviour. ``"any_term"`` splits the query on whitespace into
                distinct terms and matches nodes containing **any** of them,
                which is what a multi-word query such as "plan pricing offering"
                usually means; a node still ranks by its single best-matching
                term, so more terms never outweigh a stronger match, and a term
                you repeat counts once. Each term is matched as a
                substring, not as a word, so pass the distinctive terms: a short
                or common one ("a", "the") matches almost everything and pads
                the tail of the result with noise. Applies to local and
                federated search alike; ``semantic=True`` replaces it for local
                results only, since federated results are always matched
                lexically.
            visualization_session_id: Optional browser session ID — when provided, the result
                is pushed to that session's live canvas, if one is open. The
                result then carries a ``visualization_delivery`` report saying
                whether anything actually received it (``delivered``,
                ``status``, ``live_consumers``, and a ``warning`` naming the
                state when nothing did). A push that adds or replaces nodes
                also writes them into the session's stored membership, but
                whether a canvas showed it is only in this field — check it
                rather than assuming the canvas changed. Undelivered is not
                always discarded: a legacy registry entry with nothing draining
                it keeps the command queued, and a browser that opens the
                session later may still apply it.

        Returns:
            Dict with matching nodes and edges connecting them, and
            ``visualization_delivery`` when a session id was given
        """
        result = service.search_graph(
            query=query,
            node_types=node_types,
            limit=limit,
            action=action,
            federation_depth=federation_depth,
            tags_any=tags_any,
            tags_all=tags_all,
            tags_none=tags_none,
            metadata_filters=metadata_filters,
            include_archived=include_archived,
            semantic=semantic,
            match_mode=match_mode,
        )
        _push(visualization_session_id, "search_graph", result)
        return result

    # ==================== Interactive widget (MCP Apps) ====================
    # Registered on the MCP server only: the in-app chat and the REST tool
    # route have no host that could render the UI resource.

    def show_graph_widget(
        query: str,
        node_types: Optional[List[str]] = None,
        limit: int = 50,
        visualization_session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Show matching nodes as an interactive graph the user can explore in the
        chat (search, expand neighbours). Use when the user asks to see,
        visualize or explore the graph. Hosts without interactive UI support
        receive the matching nodes and edges with fields used by the canvas.

        Args:
            query: Search text, as for search_graph ("" or "*" lists nodes)
            node_types: List of node types to filter on
            limit: Max number of nodes (default 50)

        Returns:
            Dict with nodes, edges and the query that produced them
        """
        result = service.search_graph(query=query, node_types=node_types, limit=limit)
        if result.get("success") is False:
            # An access denial or invalid argument must read as one, exactly as
            # search_graph reports it, not as an empty graph.
            return result
        return {
            "query": query,
            "nodes": [
                {
                    **{
                        key: node[key]
                        for key in (
                            "id",
                            "type",
                            "name",
                            "description",
                            "tags",
                            "subtypes",
                        )
                        if key in node
                    },
                    "summary": node.get("summary")
                    or (node.get("description") or "")[:100],
                }
                for node in result.get("nodes", [])
            ],
            "edges": result.get("edges", []),
        }

    # MCP only, not in tools_map; still decided per message like every tool.
    mcp.tool(meta=widget_tool_meta())(
        _session_aware(
            show_graph_widget,
            lambda sid: _staged_status(sid) == layer_store.STATUS_RETIRED,
            service.session_gate.is_staged,
            lambda: _message_request(mcp),
            _sessions_unreadable,
        )
    )

    @mcp.resource(
        WIDGET_RESOURCE_URI,
        name="graph_widget",
        description="Interactive graph canvas rendered by show_graph_widget",
        mime_type=MCP_APP_MIME_TYPE,
        meta=widget_resource_meta(),
    )
    def graph_widget_resource() -> str:
        return build_widget_html(widget_dist_path)

    @register_tool
    def get_node_details(
        node_id: str, visualization_session_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Get complete information about a specific node

        Args:
            node_id: ID of the node
            visualization_session_id: Optional. The session to read in; one
                that does not exist is refused with session_not_found, and a
                staged session is read as composed: the graph with the
                session's staged changes applied, each entity marked with its
                staged_state.

        Returns:
            Dict with the node and its incident edges (``edges``, visible ones
            only — an edge whose other endpoint is not visible or is archived
            is omitted), or an error.
        """
        return service.get_node_details(node_id)

    @register_tool
    def get_related_nodes(
        node_id: str,
        relationship_types: Optional[List[str]] = None,
        depth: int = 1,
        include_archived: bool = False,
        visualization_session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Get nodes connected to the given node

        Args:
            node_id: ID of the starting node
            relationship_types: List of relationship types to filter on
            depth: How many hops from the starting node (default 1)
            include_archived: When False (default) archived edges are not traversed
                and archived neighbour nodes are excluded. Set True to include them.
            visualization_session_id: Optional browser session ID — when provided, the result
                is pushed to that session's live canvas, if one is open. The
                result then carries a ``visualization_delivery`` report saying
                whether anything actually received it (``delivered``,
                ``status``, ``live_consumers``, and a ``warning`` naming the
                state when nothing did). A push that adds or replaces nodes
                also writes them into the session's stored membership, but
                whether a canvas showed it is only in this field — check it
                rather than assuming the canvas changed. Undelivered is not
                always discarded: a legacy registry entry with nothing draining
                it keeps the command queued, and a browser that opens the
                session later may still apply it.

        Returns:
            Dict with nodes and edges, and ``visualization_delivery`` when a
            session id was given
        """
        result = service.get_related_nodes(
            node_id=node_id,
            relationship_types=relationship_types,
            depth=depth,
            include_archived=include_archived,
        )
        _push(visualization_session_id, "get_related_nodes", result)
        return result

    # ==================== Similarity Tools ====================

    @register_tool
    def find_similar_nodes(
        name: str,
        node_type: Optional[str] = None,
        threshold: float = 0.7,
        limit: int = 5,
        visualization_session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Find similar nodes based on name (for duplicate detection). An exact
        case-insensitive match on a node's name or alias scores 1.0 and ranks
        first.

        Args:
            name: The name to search for similar nodes
            node_type: Optional node type to filter on
            threshold: Similarity threshold 0.0-1.0 (default 0.7)
            limit: Max number of results (default 5)
            visualization_session_id: Optional. The session to read in; one
                that does not exist is refused with session_not_found, and a
                staged session is read as composed: the graph with the
                session's staged changes applied, each entity marked with its
                staged_state.

        Returns:
            Dict with similar nodes and similarity scores
        """
        return service.find_similar_nodes(
            name=name, node_type=node_type, threshold=threshold, limit=limit
        )

    @register_tool
    def find_similar_nodes_batch(
        names: List[str],
        node_type: Optional[str] = None,
        threshold: float = 0.7,
        limit: int = 5,
        visualization_session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Find similar nodes for multiple names at once (batch processing)

        This is MUCH more efficient than calling find_similar_nodes multiple times
        when processing documents with many entities. Use this when extracting
        multiple nodes from a document.

        Args:
            names: List of names to search for similar nodes
            node_type: Optional node type to filter on
            threshold: Similarity threshold 0.0-1.0 (default 0.7)
            limit: Max number of results per name (default 5)
            visualization_session_id: Optional. The session to read in; one
                that does not exist is refused with session_not_found, and a
                staged session is read as composed: the graph with the
                session's staged changes applied, each entity marked with its
                staged_state.

        Returns:
            Dict with results for each name
        """
        return service.find_similar_nodes_batch(
            names=names, node_type=node_type, threshold=threshold, limit=limit
        )

    # ==================== CRUD Tools ====================

    for create_tool in make_system_create_tools(service, event_origin="mcp").values():
        register_tool(create_tool)

    @register_tool
    def get_agent_modes(agent_id: Optional[str] = None) -> Dict[str, Any]:
        """
        List the agent modes and the configured choices for them, and with
        agent_id report that Agent's availability.

        Modes: manual (task prompt in the node), built_in (built_in_id names
        one of `built_in`), external (external.connector_id names one of
        `external_connectors`; external.secret_ref is a
        secret://<connector-id>/<name> identifier, never a credential). Set
        agent_mode and those fields with create_agent or update_node on the
        Agent node's metadata.

        Args:
            agent_id: Optional Agent node id to report on

        Returns:
            Dict with modes, built_in, external_connectors and, with agent_id,
            agent: {agent_mode, runtime, availability (available | disabled |
            unavailable), error: {code, message} or null, capabilities}
        """
        return service.get_agent_modes(agent_id)

    @register_tool
    def add_nodes(
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expect_absent: bool = False,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Add new nodes and edges to the graph

        Field limits for nodes:
          - name: required, 1-200 characters
          - description: optional, max 2000 characters
          - summary: optional, max 300 characters (short text for visualization)
          - tags: optional list of strings
          - subtypes: optional list of strings for sub-classification within the node type
          - aliases: optional list of alternative names/synonyms; also matched in search

        Edge type is optional. If omitted, it defaults to "RELATES_TO".

        Args:
            nodes: List of node objects to add
            edges: List of edge objects (source, target, type). Type is optional.
            event_session_id: Optional session ID for webhook loop prevention
            event_correlation_id: Optional correlation ID for chaining events
            expect_absent: When True, every node and edge must not exist yet;
                if one does, nothing is added and the result carries
                error="entity_revision_conflict".
            visualization_session_id: Optional. The session to act in. In a
                staged session the change is held in the session's layer
                (result has staged=true) and the graph is not changed; in a
                direct session it lands in the graph as without one. A session
                that does not exist is refused with session_not_found.
            expected_session_seq: Optional, with a session: the session
                sequence number you last read. If another participant changed
                the session since, nothing is written and the result has
                error="session_seq_conflict".

        A node "id" that is not a UUID and not an existing node's is a
        placeholder: the server assigns the real id, edges in this call that
        use the placeholder follow it, and id_mapping maps placeholder to id.
        Other references to it (metadata, later calls) must use id_mapping.

        Returns:
            Dict with result (added_node_ids, added_edge_ids, success, message,
            and id_mapping when placeholders were replaced). ``warnings``
            lists saved edges that break a relationship rule; correct them.
        """
        return service.add_nodes(
            nodes=nodes,
            edges=edges,
            event_origin="mcp",
            event_session_id=event_session_id,
            event_correlation_id=event_correlation_id,
            expect_absent=expect_absent,
            expected_session_seq=expected_session_seq,
            assign_ids=True,
        )

    @register_tool
    def update_node(
        node_id: str,
        updates: Dict[str, Any],
        metadata_merge: bool = True,
        expected_updated_at: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expected_revision: Optional[int] = None,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Update an existing node

        Args:
            node_id: ID of the node to update
            updates: Dict with fields to update (name, description, summary, tags, aliases, metadata)
            metadata_merge: Defaults to True. The `metadata` object is merged
                field-by-field onto the node's existing metadata: only the keys
                you send are changed, other keys are preserved, and a key whose
                value is null (None) is removed. Pass False only when you intend
                `metadata` to replace the whole object and drop unspecified keys.
            expected_updated_at: Optional optimistic-concurrency guard. Pass the
                `updated_at` value you last read for this node; the update is
                rejected (result has success=False and conflict=True) if the node
                has changed since then, instead of silently overwriting a
                concurrent write. On conflict the result includes the live
                `current_updated_at` so you can re-read and retry.
            event_session_id: Optional session ID for webhook loop prevention
            event_correlation_id: Optional correlation ID for chaining events
            expected_revision: Optional. The node's `revision` as you last
                read it; if it has moved, nothing is written and the result
                has error="entity_revision_conflict" and `current_revision`.
            visualization_session_id: Optional. The session to act in. In a
                staged session the change is held in the session's layer
                (result has staged=true) and the graph is not changed; in a
                direct session it lands in the graph as without one. A session
                that does not exist is refused with session_not_found.
            expected_session_seq: Optional, with a session: the session
                sequence number you last read. If another participant changed
                the session since, nothing is written and the result has
                error="session_seq_conflict".

        Returns:
            Dict with updated node or error. After a subtype change,
            ``warnings`` lists the node's edges that break a relationship rule.
        """
        return service.update_node(
            node_id,
            updates,
            event_origin="mcp",
            event_session_id=event_session_id,
            event_correlation_id=event_correlation_id,
            metadata_merge=metadata_merge,
            expected_updated_at=expected_updated_at,
            expected_revision=expected_revision,
            expected_session_seq=expected_session_seq,
        )

    @register_tool
    def batch_update_nodes(
        updates: List[Dict[str, Any]],
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Update multiple nodes in a single call (max 100)

        Each node in the batch is processed through the same authorization,
        validation and staging path as ``update_node``.  One node failing
        (not found, conflict, forbidden, invalid) does **not** stop the others
        from being applied — partial success is the default.

        The call is rejected (writes nothing) when the batch exceeds 100 nodes
        or contains duplicate node_ids.

        Args:
            updates: List of per-node update dicts, each with:

                * ``node_id`` (str, required): the node to update
                * ``updates`` (dict, required): same dict as ``update_node`` —
                  fields to update (name, description, summary, tags, aliases,
                  metadata). ``tags`` **replace** existing tags, not append.
                * ``metadata_merge`` (bool, default True): see ``update_node``.
                * ``expected_updated_at`` (str, optional): optimistic concurrency
                  guard, same semantics as ``update_node``.
                * ``expected_revision`` (int, optional): the node's ``revision``
                  must still equal this value; otherwise the per-node result has
                  status ``conflict``.

            event_session_id: Optional session ID for webhook loop prevention
            event_correlation_id: Optional correlation ID for chaining events
            visualization_session_id: Optional. The session to act in. In a
                staged session the change is held in the session's layer and
                the graph is not changed; in a direct session it lands in the
                graph. A session that does not exist is refused with
                session_not_found.
            expected_session_seq: Optional, with a session: the session
                sequence number you last read. If another participant changed
                the session since, nothing is written and the result has
                error="session_seq_conflict".

        Returns:
            Dict with compact result (no full node bodies):

            .. code-block:: json

                {
                  "success": true,
                  "results": [
                    { "node_id": "a", "status": "ok", "revision": 3,
                      "updated_at": "2025-..." },
                    { "node_id": "b", "status": "conflict",
                      "current_revision": 3 },
                    { "node_id": "c", "status": "not_found",
                      "error": "Node with ID c not found" },
                    { "node_id": "d", "status": "forbidden" },
                    { "node_id": "e", "status": "error",
                      "error": "..." }
                  ],
                  "counts": { "ok": 1, "conflict": 1, "not_found": 1,
                              "forbidden": 1, "error": 1 }
                }

            Status values are ``ok``, ``conflict``, ``not_found``, ``forbidden``,
            or ``error``. A top-level ``success: true`` means the batch
            *executed* (not that every node was updated — ``counts`` show the
            breakdown). An ``ok`` entry also has ``warnings`` and
            ``warning_count`` when the update changed subtypes and edges of the
            node break a relationship rule. An over-cap or duplicate-id batch
            returns ``success: false`` with no writes. In a staged session the
            result has ``staged: true``, and a policy denial or a full
            session (``layer_full``) refuses the whole batch.
        """
        return service.batch_update_nodes(
            updates,
            event_origin="mcp",
            event_session_id=event_session_id,
            event_correlation_id=event_correlation_id,
            expected_session_seq=expected_session_seq,
        )

    @register_tool
    def delete_nodes(
        node_ids: List[str],
        confirmed: bool = False,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expected_revisions: Optional[Dict[str, int]] = None,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Delete nodes from the graph (max 10 at a time)

        SECURITY: Requires confirmed=True and max 10 nodes per call

        Args:
            node_ids: List of node IDs to delete
            confirmed: Must be True to execute deletion
            event_session_id: Optional session ID for webhook loop prevention
            event_correlation_id: Optional correlation ID for chaining events
            expected_revisions: Optional map of node id -> the `revision` it
                must still have. Any mismatch deletes nothing and returns
                error="entity_revision_conflict".
            visualization_session_id: Optional. The session to act in. In a
                staged session the change is held in the session's layer
                (result has staged=true) and the graph is not changed; in a
                direct session it lands in the graph as without one. A session
                that does not exist is refused with session_not_found.
            expected_session_seq: Optional, with a session: the session
                sequence number you last read. If another participant changed
                the session since, nothing is written and the result has
                error="session_seq_conflict".

        Returns:
            Dict with result (deleted_node_ids, affected_edge_ids, success, message)
        """
        return service.delete_nodes(
            node_ids=node_ids,
            confirmed=confirmed,
            event_origin="mcp",
            event_session_id=event_session_id,
            event_correlation_id=event_correlation_id,
            expected_revisions=expected_revisions,
            expected_session_seq=expected_session_seq,
        )

    @register_tool
    def update_edge(
        edge_id: str,
        updates: Dict[str, Any],
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expected_revision: Optional[int] = None,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Update an existing edge in place, keeping its id and history

        Use this to relabel or retype a connection instead of deleting and
        re-adding it, which would give it a new id and lose its history.

        Args:
            edge_id: ID of the edge to update
            updates: Dict with fields to update: `label` (free text shown on
                the canvas), `type` (a relationship type valid between the
                endpoints; null resets it to RELATES_TO) and `metadata`
                (replaces the whole metadata object)
            event_session_id: Optional session ID for webhook loop prevention
            event_correlation_id: Optional correlation ID for chaining events
            expected_revision: Optional. The edge's `revision` as you last
                read it; if it has moved, nothing is written and the result
                has error="entity_revision_conflict" and `current_revision`.
            visualization_session_id: Optional. The session to act in. In a
                staged session the change is held in the session's layer
                (result has staged=true) and the graph is not changed; in a
                direct session it lands in the graph as without one. A session
                that does not exist is refused with session_not_found.
            expected_session_seq: Optional, with a session: the session
                sequence number you last read. If another participant changed
                the session since, nothing is written and the result has
                error="session_seq_conflict".

        Returns:
            Dict with the updated edge or error, and ``warnings`` when the
            edge breaks a relationship rule.
        """
        return service.update_edge(
            edge_id,
            updates,
            event_origin="mcp",
            event_session_id=event_session_id,
            event_correlation_id=event_correlation_id,
            expected_revision=expected_revision,
            expected_session_seq=expected_session_seq,
        )

    @register_tool
    def delete_edges(
        edge_ids: List[str],
        confirmed: bool = False,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Delete edges from the graph (max 50 at a time)

        Args:
            edge_ids: List of edge IDs to delete
            confirmed: Must be True to execute deletion
            event_session_id: Optional session ID for webhook loop prevention
            event_correlation_id: Optional correlation ID for chaining events
            visualization_session_id: Optional. The session to act in. In a
                staged session the change is held in the session's layer
                (result has staged=true) and the graph is not changed; in a
                direct session it lands in the graph as without one. A session
                that does not exist is refused with session_not_found.
            expected_session_seq: Optional, with a session: the session
                sequence number you last read. If another participant changed
                the session since, nothing is written and the result has
                error="session_seq_conflict".

        Returns:
            Dict with result (deleted_edge_ids, success, message)
        """
        return service.delete_edges(
            edge_ids=edge_ids,
            confirmed=confirmed,
            event_origin="mcp",
            event_session_id=event_session_id,
            event_correlation_id=event_correlation_id,
            expected_session_seq=expected_session_seq,
        )

    # ==================== Archive Tools ====================
    # Archiving hides nodes/edges from search and traversal by default while
    # keeping them in the graph, in contrast to delete_* which is permanent.

    @register_tool
    def archive_nodes(
        node_ids: List[str],
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Archive nodes: hide them from search/traversal by default without deleting.

        Archived nodes remain in the graph and can be restored with unarchive_nodes.
        Prefer this over delete_nodes when the intent is to hide/retire a node
        rather than permanently remove it.

        Args:
            node_ids: List of node IDs to archive
            event_session_id: Optional session ID for webhook loop prevention
            event_correlation_id: Optional correlation ID for chaining events
            visualization_session_id: Optional. The session to act in. In a
                staged session the change is held in the session's layer
                (result has staged=true) and the graph is not changed; in a
                direct session it lands in the graph as without one. A session
                that does not exist is refused with session_not_found.
            expected_session_seq: Optional, with a session: the session
                sequence number you last read. If another participant changed
                the session since, nothing is written and the result has
                error="session_seq_conflict".

        Returns:
            Dict with result (archived, node_ids, nodes, success)
        """
        return service.archive_nodes(
            node_ids=node_ids,
            event_origin="mcp",
            event_session_id=event_session_id,
            event_correlation_id=event_correlation_id,
            expected_session_seq=expected_session_seq,
        )

    @register_tool
    def unarchive_nodes(
        node_ids: List[str],
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Unarchive nodes: make previously archived nodes visible again.

        Args:
            node_ids: List of node IDs to unarchive
            event_session_id: Optional session ID for webhook loop prevention
            event_correlation_id: Optional correlation ID for chaining events
            visualization_session_id: Optional. The session to act in. In a
                staged session the change is held in the session's layer
                (result has staged=true) and the graph is not changed; in a
                direct session it lands in the graph as without one. A session
                that does not exist is refused with session_not_found.
            expected_session_seq: Optional, with a session: the session
                sequence number you last read. If another participant changed
                the session since, nothing is written and the result has
                error="session_seq_conflict".

        Returns:
            Dict with result (archived, node_ids, nodes, success)
        """
        return service.unarchive_nodes(
            node_ids=node_ids,
            event_origin="mcp",
            event_session_id=event_session_id,
            event_correlation_id=event_correlation_id,
            expected_session_seq=expected_session_seq,
        )

    @register_tool
    def archive_edges(
        edge_ids: List[str],
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Archive edges: hide them from search/traversal by default without deleting.

        Archived edges remain in the graph and can be restored with unarchive_edges.

        Args:
            edge_ids: List of edge IDs to archive
            event_session_id: Optional session ID for webhook loop prevention
            event_correlation_id: Optional correlation ID for chaining events
            visualization_session_id: Optional. The session to act in. In a
                staged session the change is held in the session's layer
                (result has staged=true) and the graph is not changed; in a
                direct session it lands in the graph as without one. A session
                that does not exist is refused with session_not_found.
            expected_session_seq: Optional, with a session: the session
                sequence number you last read. If another participant changed
                the session since, nothing is written and the result has
                error="session_seq_conflict".

        Returns:
            Dict with result (archived, edge_ids, edges, success)
        """
        return service.archive_edges(
            edge_ids=edge_ids,
            event_origin="mcp",
            event_session_id=event_session_id,
            event_correlation_id=event_correlation_id,
            expected_session_seq=expected_session_seq,
        )

    @register_tool
    def unarchive_edges(
        edge_ids: List[str],
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Unarchive edges: make previously archived edges visible again.

        Args:
            edge_ids: List of edge IDs to unarchive
            event_session_id: Optional session ID for webhook loop prevention
            event_correlation_id: Optional correlation ID for chaining events
            visualization_session_id: Optional. The session to act in. In a
                staged session the change is held in the session's layer
                (result has staged=true) and the graph is not changed; in a
                direct session it lands in the graph as without one. A session
                that does not exist is refused with session_not_found.
            expected_session_seq: Optional, with a session: the session
                sequence number you last read. If another participant changed
                the session since, nothing is written and the result has
                error="session_seq_conflict".

        Returns:
            Dict with result (archived, edge_ids, edges, success)
        """
        return service.unarchive_edges(
            edge_ids=edge_ids,
            event_origin="mcp",
            event_session_id=event_session_id,
            event_correlation_id=event_correlation_id,
            expected_session_seq=expected_session_seq,
        )

    # ==================== Statistics & Metadata Tools ====================

    @register_tool
    def describe_graph() -> dict:
        """Describe visible graph content with deterministic aggregate statistics.

        When the operator has described the graph's coverage, the result also
        has coverage_description: what the graph covers well and what it does
        not. Base coverage claims on it together with actual search results.
        """
        from .graph_profile import describe

        result = service._read(
            "get_node_details",
            lambda storage: describe(
                storage, service.authorization_hook, profile_publisher
            ),
        )
        coverage = get_coverage_description()
        if coverage and result.get("success", True):
            result["coverage_description"] = coverage
        return result

    @mcp.resource("graph://profile", mime_type="application/json")
    def graph_profile_resource() -> str:
        """Read the same access-filtered profile as describe_graph."""
        import json

        return json.dumps(describe_graph(), sort_keys=True, ensure_ascii=False)

    @register_tool
    def get_graph_stats(
        visualization_session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Get statistics for the graph

        Args:
            visualization_session_id: Optional. The session to read in; one
                that does not exist is refused with session_not_found, and a
                staged session is read as composed: the graph with the
                session's staged changes applied, each entity marked with its
                staged_state.

        Returns:
            Dict with statistics (total_nodes, total_edges, nodes_by_type, edges_by_type)
        """
        return service.get_graph_stats()

    @register_tool
    def preview_graph_merge(
        document: Dict[str, Any],
        policy: Optional[Dict[str, Any]] = None,
        include_system_types: bool = False,
        stamp_provenance: bool = False,
    ) -> Dict[str, Any]:
        """
        Preview merging a small graph document (at most 10,000 nodes and
        20,000 edges) into the live graph. Writes
        NOTHING: returns the plan a merge import would apply and its
        plan_digest. There is no MCP tool that commits a merge.

        Args:
            document: {"nodes": [...], "edges": [...]} in the export shape
            policy: what to do when a document id already exists live —
                {"default": "fail"|"skip"|"overwrite"|"rename",
                 "by_type": {"<node or relationship type>": "<policy>"}};
                default is fail
            include_system_types: also merge system nodes (Agent,
                EventSubscription, ...); excluded by default
            stamp_provenance: not supported yet; must be false

        Returns:
            Dict with plan (adds, overwrites, renames, skips, conflicts,
            rejected, attachments, embeddings, events, committable) and
            plan_digest, or an error. Requires graph mutation and read
            access, both with full graph scope.
        """
        body: Dict[str, Any] = {
            "document": document,
            "include_system_types": include_system_types,
            "stamp_provenance": stamp_provenance,
        }
        if policy is not None:
            body["policy"] = policy
        return service.preview_merge_import(
            body,
            max_nodes=graph_merge_plan.MCP_PREVIEW_MAX_NODES,
            max_edges=graph_merge_plan.MCP_PREVIEW_MAX_EDGES,
        )

    @register_tool
    def list_node_types() -> Dict[str, Any]:
        """
        List all allowed node types according to the metamodel

        Returns:
            Dict with node types and their color coding
        """
        return service.list_node_types()

    @register_tool
    def get_subtypes(
        node_type: Optional[str] = None, visualization_session_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Get existing subtypes used in the graph, grouped by node type.
        Use this to suggest consistent subtypes when adding or updating nodes.

        Args:
            node_type: Optional filter for a specific node type (e.g. 'Actor')
            visualization_session_id: Optional. The session to read in; one
                that does not exist is refused with session_not_found, and a
                staged session is read as composed: the graph with the
                session's staged changes applied, each entity marked with its
                staged_state.

        Returns:
            Dict with subtypes grouped by node type
        """
        return service.get_subtypes(node_type)

    @register_tool
    def get_type_conventions(
        node_type: Optional[str] = None, visualization_session_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Get the conventions for a node type (read-only): the relationships and
        fields the schema allows, and how the visible graph uses the type:
        the most common relationship types and edge labels per (source type,
        target type) pair with shares, existing subtypes with counts, common
        name patterns (e.g. 'acronym_dash_name' for 'SCB - Statistics Sweden')
        and the share of nodes having each field and each relationship.
        A type whose profile authors conventions also has `authored`: rule
        lists (preferred_relationships, quality, naming, avoid) that take
        precedence over the generated `hints`. Before creating or linking
        nodes of a type, check it, follow the authored rules first and then
        the common patterns; reuse existing subtypes.

        Args:
            node_type: Optional node type (e.g. 'Actor'); all types if omitted.
                An unknown type returns error="unknown_node_type".
            visualization_session_id: Optional. The session to read in; one
                that does not exist is refused with session_not_found, and a
                staged session is read as composed: the graph with the
                session's staged changes applied.

        Returns:
            Dict with node_types: a list of {node_type, schema, usage,
            authored (only when the profile has rules), hints (generated)}
        """
        return service.get_type_conventions(node_type)

    @register_tool
    def list_relationship_types() -> Dict[str, Any]:
        """
        List all allowed relationship types

        Returns:
            Dict with relationship types
        """
        return service.list_relationship_types()

    @register_tool
    def audit_relationship_applicability(
        visualization_session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Report existing edges that violate configured relationship applicability rules.

        This tool is read-only. It does not delete or modify legacy graph data.

        Args:
            visualization_session_id: Optional. The session to read in; one
                that does not exist is refused with session_not_found, and a
                staged session is read as composed: the graph with the
                session's staged changes applied, each entity marked with its
                staged_state.
        """
        return service.audit_relationship_applicability()

    @register_tool
    def list_content_warnings(
        limit: int = 20,
        visualization_session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        List content that breaks the graph's schema or looks unfinished.

        Read-only. Level "fix": relationships between types the schema does
        not allow, and node or relationship types not in the schema. Level
        "review": nodes sharing a name or alias, without a description, or
        without connections; these can be intentional.

        Args:
            limit: Items listed per check, 1-200. `count` is always the total.
            visualization_session_id: Optional. The session to read in; one
                that does not exist is refused with session_not_found, and a
                staged session is read with its staged changes applied.

        Returns:
            Dict with `warning_count` and `checks`, each with `code`, `level`,
            `count` and `items`.
        """
        return service.list_content_warnings(limit)

    @register_tool
    def get_schema() -> Dict[str, Any]:
        """
        Get the complete schema configuration.

        Returns the full schema including all node types with their fields,
        colors, and descriptions, as well as all relationship types.

        Returns:
            Dict with node_types, relationship_types and relationship_rules:
            whether an edge outside its type's source_types/target_types is
            saved with a warning ("warn") or refused ("block")
        """
        return service.get_schema()

    @register_tool
    def get_presentation() -> Dict[str, Any]:
        """
        Get the presentation configuration for the UI.

        Returns settings for UI display including colors, introduction text,
        and prompt configuration.

        Returns:
            Dict with title, introduction, colors, prompt_prefix, prompt_suffix
        """
        return service.get_presentation()

    @register_tool
    def get_capabilities() -> Dict[str, Any]:
        """Get the public capability manifest for client discovery."""
        return service.get_capabilities()

    @register_tool
    def get_runtime_info() -> Dict[str, Any]:
        """Get the public runtime metadata for deployment introspection."""
        return service.get_runtime_info()

    @register_tool
    def get_tenant_context() -> Dict[str, Any]:
        """Get the tenant/deployment context metadata.

        Returns the tenant identifier, name, and deployment environment
        for this CommunityOverview instance.

        Returns:
            Dict with tenant_id, tenant_name, and environment
        """
        return service.get_tenant_context()

    @register_tool
    def get_config_context() -> Dict[str, Any]:
        """Get the effective config scope and non-sensitive config source metadata."""
        return service.get_config_context()

    @register_tool
    def get_request_actor(
        actor_id: Optional[str] = None,
        actor_type: Optional[str] = None,
        auth_source: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Get the public request actor context with optional safe overrides."""
        return service.get_request_actor_info(
            actor_id=actor_id,
            actor_type=actor_type,
            auth_source=auth_source,
        )

    @register_tool
    def get_request_scope(
        workspace_id: Optional[str] = None,
        workspace_kind: Optional[str] = None,
        graph_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Get the public workspace/graph scope context with optional safe overrides."""
        return service.get_request_scope_info(
            workspace_id=workspace_id,
            workspace_kind=workspace_kind,
            graph_id=graph_id,
        )

    @register_tool
    def get_request_selection(
        workspace_id: Optional[str] = None,
        workspace_kind: Optional[str] = None,
        graph_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Get the public graph/workspace selection summary with optional safe overrides."""
        return service.get_request_graph_selection_info(
            workspace_id=workspace_id,
            workspace_kind=workspace_kind,
            graph_id=graph_id,
        )

    # ==================== Visualization Session Tools ====================

    @register_tool
    def clear_visualization(
        visualization_session_id: str, expected_revision: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Clear all nodes, edges, and annotations from the visualization canvas.

        Removes everything currently displayed in the browser window without
        affecting the underlying graph data. Use this to start a fresh view.

        This is a live-canvas command. It refuses unless a client is currently
        reporting presence on the shared-session op stream or draining the
        legacy push channel. A leftover legacy registry entry with nothing
        reading it does not count. The tools that act on the session's stored
        state have no such live-client requirement.

        When ``expected_revision`` is supplied and the session has stored state,
        the clear is rejected unless it matches the current session revision.
        This mirrors the optimistic-concurrency contract used by
        ``add_nodes_to_session`` and ``apply_visualization_layout``.

        Args:
            visualization_session_id: The browser session ID shown in the header
                (e.g. "8244-1742-0913-5527")
            expected_revision: If given, the clear is rejected unless it equals
                the session's current ``revision``. Omit for fire-and-forget
                live-canvas clears.

        Returns:
            Dict with success status and message. On a concurrency clash returns
            success=false with error=revision_conflict and the current revision.
        """
        if session_registry is None and session_manager is None:
            return {
                "success": False,
                "error": "Visualization sessions are not available",
            }
        if not is_valid_session_id(visualization_session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        # Gated before any session lookup so a denied caller learns nothing
        # about whether the session exists or has a live canvas.
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "clear_visualization")
        if denied:
            return denied
        stored, clients, push_target = _session_facts(visualization_session_id)
        if not push_target and clients <= 0:
            # Keep the contract's not-found error for an id that names no
            # session at all (§8); "nobody has a live canvas open" is a
            # different condition and must not be reported as if the session
            # existed.
            if not stored:
                return {
                    "success": False,
                    "error": (
                        f"Session '{visualization_session_id}' not found. "
                        "Create one with create_visualization_session, or use "
                        "the session ID displayed in an open browser."
                    ),
                }
            return {
                "success": False,
                "error": (
                    f"Session '{visualization_session_id}' exists, but no "
                    "client is connected to its op stream or draining its "
                    "legacy push channel."
                ),
            }
        session = (
            session_manager.get_session(visualization_session_id)
            if session_manager is not None
            else None
        )
        if (
            expected_revision is not None
            and session is not None
            and expected_revision != session.seq
        ):
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since it was read. Re-read the "
                    "session and retry with the current revision."
                ),
                "expected_revision": expected_revision,
                "current_revision": session.seq,
            }
        result = {
            "action": "clear_visualization",
            "nodes": [],
            "edges": [],
            "success": True,
        }
        _push(visualization_session_id, "clear_visualization", result)
        return {
            "success": True,
            "message": f"Canvas cleared in session '{visualization_session_id}'",
        }

    def _auto_add_unavailable() -> Dict[str, Any]:
        return {"success": False, "error": "Auto-add agents are not available"}

    @register_tool
    def create_session_auto_add_agent(
        visualization_session_id: str,
        node_types: Optional[List[str]] = None,
        keywords: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Create a session-scoped agent that auto-adds matching new nodes to a view.

        The agent watches for nodes newly created anywhere in the graph and, for
        each one that matches the pattern, ADDS it to this session's live
        visualization — additively, without clearing what is already shown. It is
        bound to this one session: it only ever pushes to this session and stops
        when the session ends. It never modifies the graph.

        Give at least one of ``node_types`` or ``keywords``; a rule with neither
        is rejected because it would add every created node. When both are given a
        node must match both (e.g. an Actor whose text contains a keyword).

        Args:
            visualization_session_id: The browser session ID shown in the header
                (e.g. "8244-1742-0913-5527")
            node_types: Node types to match (e.g. ["Actor"]); empty = any type
            keywords: Case-insensitive substrings matched against a node's
                name/description/summary/tags; empty = any text

        Returns:
            Dict with success status and the created agent (agent_id, pattern)
        """
        if auto_add_registry is None or not session_registry:
            return _auto_add_unavailable()
        if not session_registry.is_valid_session_id(visualization_session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(
            GRAPH_ACTION_MUTATE, "create_session_auto_add_agent"
        )
        if denied:
            return denied
        try:
            rule = auto_add_registry.add_rule(
                visualization_session_id,
                node_types=node_types,
                keywords=keywords,
            )
        except AutoAddRuleError as exc:
            return {"success": False, "error": str(exc)}
        # Materialise the push session so the periodic prune keeps this agent
        # while the session is live, even if configured before the browser's SSE
        # stream has (re)connected — mirrors mint_trigger_token.
        session_registry.get_or_create(visualization_session_id)
        return {"success": True, "agent": rule.to_dict()}

    @register_tool
    def list_session_auto_add_agents(
        visualization_session_id: str,
    ) -> Dict[str, Any]:
        """
        List the auto-add agents configured on a visualization session.

        Args:
            visualization_session_id: The browser session ID shown in the header

        Returns:
            Dict with success status and the session's agents
        """
        if auto_add_registry is None or not session_registry:
            return _auto_add_unavailable()
        if not session_registry.is_valid_session_id(visualization_session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_READ, "list_session_auto_add_agents")
        if denied:
            return denied
        agents = [
            r.to_dict() for r in auto_add_registry.list_rules(visualization_session_id)
        ]
        return {"success": True, "agents": agents}

    @register_tool
    def remove_session_auto_add_agent(
        visualization_session_id: str,
        agent_id: str,
    ) -> Dict[str, Any]:
        """
        Remove an auto-add agent from a visualization session.

        Args:
            visualization_session_id: The browser session ID shown in the header
            agent_id: The agent id returned by create_session_auto_add_agent

        Returns:
            Dict with success status
        """
        if auto_add_registry is None or not session_registry:
            return _auto_add_unavailable()
        if not session_registry.is_valid_session_id(visualization_session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(
            GRAPH_ACTION_MUTATE, "remove_session_auto_add_agent"
        )
        if denied:
            return denied
        removed = auto_add_registry.remove_rule(visualization_session_id, agent_id)
        if not removed:
            return {
                "success": False,
                "error": f"Auto-add agent '{agent_id}' not found in this session",
            }
        return {"success": True}

    @register_tool
    def connect_to_visualization_session(session_id: str) -> Dict[str, Any]:
        """
        Verify that a visualization session exists and can be addressed.

        Use this tool first to confirm the session ID before using the
        visualization_session_id parameter in other tools.

        A session resolves when it has stored state, or while a browser is
        draining its legacy push channel. No browser needs to be connected to a
        stored session: session state is server-owned, so a client that opens
        the session later picks up whatever was put there meanwhile. A push
        registry entry left behind by a browser that has gone does not count:
        an id with no stored state and nothing draining its push channel
        reports not found.

        Two facts decide what you can do with it, and the result reports both:

        - ``has_stored_state`` — the session exists in the session store. The
          tools that act on stored state (``add_nodes_to_session``,
          ``remove_nodes_from_session``, ``get_visualization_layout``,
          ``apply_visualization_layout``) work
          exactly when this is true. A browser sitting on a session it has not
          changed yet has none: the store entry materialises on the first
          change, so those tools report not-found until then.
        - ``connected_clients`` — how many clients report presence on the
          session's op stream (the same count ``get_visualization_layout``
          returns). Results pushed with the ``visualization_session_id``
          parameter reach a live canvas; ``message`` says whether one is there.

        Args:
            session_id: The session ID shown in the browser header, or the one
                returned by create_visualization_session (e.g. "8244-1742-0913-5527")

        Returns:
            Dict with connected status, has_stored_state, connected_clients and
            canvas summary
        """
        if session_registry is None and session_manager is None:
            return {
                "connected": False,
                "error": "Visualization sessions are not available",
            }
        if not is_valid_session_id(session_id):
            return {
                "connected": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        # Same read gate as get_visualization_session_state: this tool reports a
        # session's existence and node count, so a hook that narrows reads must
        # be asked here too.
        denied = _authorize_session(
            GRAPH_ACTION_READ, "connect_to_visualization_session"
        )
        if denied:
            return denied
        stored, clients, push_target = _session_facts(session_id)
        # Existence is the store or a live legacy consumer — deliberately not
        # op-stream presence. A client can still be attached to a session that
        # was just deleted, and reporting that as found would resurrect it.
        if not stored and not push_target:
            return {
                "connected": False,
                "message": (
                    f"Session '{session_id}' not found. "
                    "Create one with create_visualization_session, or use the "
                    "session ID displayed in an open browser."
                ),
            }
        visible, _ = _session_view_state(session_id)
        stored_state_tools = (
            "add_nodes_to_session, remove_nodes_from_session, "
            "get_visualization_layout and apply_visualization_layout act on "
            "its stored state"
        )
        if stored and clients > 0:
            message = (
                f"Session '{session_id}' exists with {clients} connected "
                f"client(s). {stored_state_tools}, and results pushed with the "
                "visualization_session_id parameter reach the canvas."
            )
        elif stored and push_target:
            # Reachable through the legacy push channel only: a client is
            # draining it without reporting presence on the op stream, so the
            # count in this very payload is 0 and must not be contradicted.
            message = (
                f"Session '{session_id}' exists and a client is draining its "
                "legacy push channel, though none is reporting presence on the "
                f"op stream (connected_clients is 0). "
                f"{stored_state_tools}, and results pushed with the "
                "visualization_session_id parameter reach that client."
            )
        elif stored:
            message = (
                f"Session '{session_id}' exists, with no client connected to "
                f"it. {stored_state_tools} and work now; anything aimed at a "
                "live canvas (clear_visualization, and the "
                "visualization_session_id parameter on the search/read tools) "
                "reaches nobody until a browser opens the session."
            )
        else:
            message = (
                f"Session '{session_id}' is open in a client but has no stored "
                "state yet — it materialises on the first change to it. Results "
                "pushed with the visualization_session_id parameter reach the "
                "canvas now, while add_nodes_to_session, "
                "remove_nodes_from_session, get_visualization_layout and "
                "apply_visualization_layout report it as not found until it "
                "materialises."
            )
        return {
            "connected": True,
            "session_id": session_id,
            "has_stored_state": stored,
            "connected_clients": clients,
            "message": message,
            "visible_node_count": len(visible),
        }

    @register_tool
    def get_session_activity(
        session_id: str,
        limit: int = 50,
        offset: int = 0,
        action: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Read retained session activity, newest first, without changing it.

        Records include prior annotation data and inverse ops when available.
        The log retains at most 500 records for 7 days. Filter by the exact
        op name (for example annotation_deleted) before paging. Offset paging
        follows the current log; new activity can shift subsequent pages.

        Args:
            session_id: Visualization session ID.
            limit: Page size, from 1 to 500 (default 50).
            offset: Number of matching records to skip (default 0).
            action: Optional exact activity op name.

        Returns:
            session_id, activity, total matching records, and next_offset
            (null when there are no more records).
        """
        if session_manager is None:
            return {"error": "Visualization sessions are not available"}
        if not is_valid_session_id(session_id):
            return {"error": _INVALID_SESSION_ID_ERROR}
        denied = _authorize_session(GRAPH_ACTION_READ, "get_session_activity")
        if denied:
            return denied
        if (
            type(limit) is not int
            or not 1 <= limit <= 500
            or type(offset) is not int
            or offset < 0
            or (action is not None and not isinstance(action, str))
        ):
            return {"error": "Invalid activity paging or action filter"}
        try:
            records = session_manager.list_activity(session_id, limit=500)
        except SessionNotFound:
            return {"error": f"Session '{session_id}' not found"}
        if action is not None:
            records = [record for record in records if record.get("op") == action]
        page = records[offset : offset + limit]
        end = offset + len(page)
        return {
            "session_id": session_id,
            "activity": page,
            "total": len(records),
            "next_offset": end if end < len(records) else None,
        }

    @register_tool
    def get_visualization_session_state(session_id: str) -> Dict[str, Any]:
        """
        Get the current visualization state of a session.

        Returns the node IDs currently displayed and selected in the canvas,
        plus which nodes/edges are session-locally dimmed (visible but
        de-emphasised — see ``dimmed_node_ids``/``dimmed_edge_ids``) and the
        session's global edge-intensity baseline. Use this to understand what
        the user is looking at, and how prominently, before deciding which
        nodes to add, which view to load, or whether a dim/restore action is
        still needed.

        The state is server-owned, so it reads back for any session that exists
        — including one created over MCP that no browser has opened yet, where
        the selection is simply empty.

        ``selected_node_ids`` holds node ids only. A selection claim can also be
        taken on an edge, but this field is narrowed to the session's nodes, so
        it is safe to pass into any argument that expects node ids.

        Dimming is session-local visualization state, not a graph edit: it
        never changes the underlying nodes or edges, only how this session
        currently renders them.

        Args:
            session_id: The session ID shown in the browser header, or the one
                returned by create_visualization_session (e.g. "8244-1742-0913-5527")

        Returns:
            Dict with visible_node_ids, selected_node_ids, node_count (every
            node the session references, hidden ones included — the same value
            get_visualization_layout and add_nodes_to_session report),
            visible_node_count (the length of visible_node_ids, as
            connect_to_visualization_session reports it), dimmed_node_ids,
            dimmed_edge_ids and edge_intensity (0.0-1.0, the baseline opacity
            every non-dimmed edge renders at; 1.0 is full prominence).
        """
        if session_registry is None and session_manager is None:
            return {"error": "Visualization sessions are not available"}
        if not is_valid_session_id(session_id):
            return {"error": _INVALID_SESSION_ID_ERROR}
        denied = _authorize_session(
            GRAPH_ACTION_READ, "get_visualization_session_state"
        )
        if denied:
            return denied
        stored, _, push_target = _session_facts(session_id)
        if not stored and not push_target:
            return {
                "error": (
                    f"Session '{session_id}' not found. "
                    "Create one with create_visualization_session, or use the "
                    "session ID displayed in an open browser."
                )
            }
        visible, selected = _session_view_state(session_id)
        node_count = 0
        dimmed_node_ids: list = []
        dimmed_edge_ids: list = []
        # No stored document: an open browser's fresh canvas, drawn as a new
        # session is.
        edge_intensity = NEW_SESSION_EDGE_INTENSITY
        if session_manager is not None:
            session = session_manager.get_session(session_id)
            if session is not None:
                node_count = len(session.state.get("node_refs", []))
                visible_set = set(visible)
                dimmed_node_ids = [
                    n
                    for n in session.state.get("dimmed_node_ids", [])
                    if n in visible_set
                ]
                dimmed_edge_ids = list(session.state.get("dimmed_edge_ids", []))
                edge_intensity = session.state.get("edge_intensity", 1.0)
        return {
            "session_id": session_id,
            "visible_node_ids": visible,
            "selected_node_ids": selected,
            "node_count": node_count,
            "visible_node_count": len(visible),
            "dimmed_node_ids": dimmed_node_ids,
            "dimmed_edge_ids": dimmed_edge_ids,
            "edge_intensity": edge_intensity,
        }

    # ==================== Visualization Layout (geometry) ====================
    #
    # These two tools let an assistant read node geometry and move nodes in an
    # open session. They implement the versioned geometry/movement contract in
    # docs/MCP_VISUALIZATION_LAYOUT_CONTRACT.md: coordinates are model space
    # (pixels at zoom 1, x/y = node top-left), node width/height are not
    # server-owned (an assumed_node_size is advertised for spacing), a write is
    # one atomic layout_applied op with optimistic-concurrency and batch caps,
    # and the animation fields are a forward-compatible hint carried on the
    # broadcast op for the canvas to honor.

    @register_tool
    def get_visualization_layout(session_id: str) -> Dict[str, Any]:
        """
        Read the geometry of every node in an open visualization session.

        Returns each node's model-space position, *what it is* and how the nodes
        connect, so an AI agent can arrange them and then call
        ``apply_visualization_layout`` to move them.

        Arranging ("tidy up", "organise"): ``suggested_positions`` is the default
        arrangement for the visible nodes — each connected cluster laid out by
        its edges, so a node sits next to what it relates to, unconnected nodes
        in a compact grid after the clusters, starting where the nodes already
        are. Pass it (or an adjusted copy) as ``positions``. Columns by type or
        status lanes separate related nodes; use them only when the user asks
        for that grouping. ``edges`` are the edges between this session's
        readable nodes as ``{id, source, target, type}``; only these exist
        between them, so never describe a connection that is not listed.

        Geometry contract (read this before computing positions):
        - Coordinates are **model space**: independent of the user's zoom and pan,
          in pixels at zoom 1. Origin is (0, 0); +x is right, +y is down.
        - ``x``/``y`` is the node's **top-left** corner (React Flow convention).
        - A node inside a group box is reported in this same absolute space;
          the server stores it relative to its group, as the canvas does, and
          converts both ways.
        - Node width/height are not server-owned, so they are not returned per
          node. A card node's rendered width always lies within
          ``node_width_bounds``; a column pitch of ``node_width_bounds.max``
          plus a gap never overlaps two card nodes horizontally. A node drawn
          with a configured shape is sized by that shape and its scale and is
          not covered. ``assumed_node_size`` is a typical box, not a bound, and
          height grows with the label.
        - ``revision`` is a monotonic counter. Pass it back as
          ``expected_revision`` to ``apply_visualization_layout`` for optimistic
          concurrency (the write is rejected if someone else changed the session
          in between). A node with no recorded position yet has ``x``/``y`` null.
        - The connected users' viewports are not reported; prefer placing nodes
          relative to their related nodes over guessing where a viewport is,
          especially when several clients are connected.

        Semantics for arranging by meaning (never parse the node id for this):
        - ``type`` is the node's graph type, e.g. "Initiative". It is null when
          the node reference does not resolve to a node this caller may read.
        - ``status`` is whatever the deployment stores under the node's
          ``metadata["status"]``, trimmed, and is null when that value is blank
          or the deployment does not use the field. It is a convention, not a
          schema-enforced field, so treat a null as "unknown", not as "no
          status".
        - ``selected_node_ids`` is what the users currently have selected, the
          same value ``get_visualization_session_state`` reports, so an arrange
          that should respect the selection needs only this one call. It holds
          node ids only — a selection claim can also be taken on an edge, but
          this field is narrowed to this response's nodes, so every id in it can
          be passed straight back to ``apply_visualization_layout``. The visible
          set is not repeated here: it is this response's nodes with
          ``hidden`` false.
        - ``dimmed`` is session-local focus state (independent of ``hidden``):
          the node is still on the canvas but rendered at reduced prominence.
          See ``get_visualization_session_state`` for the session's global
          ``edge_intensity`` baseline and the dimmed edge ids.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")

        Returns:
            Dict with revision, node_count, nodes (id/x/y/hidden/dimmed/type/status),
            edges, suggested_positions ({node_id: {x, y}}), selected_node_ids,
            assumed_node_size, node_width_bounds (the
            rendered min/max outer width of a card node; space columns at
            ``max`` plus a gap to rule out horizontal overlap between card nodes — shaped
            nodes are not covered and height has no bound)
        """
        if session_manager is None:
            return {"error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {"error": _INVALID_SESSION_ID_ERROR}
        denied = _authorize_session(GRAPH_ACTION_READ, "get_visualization_layout")
        if denied:
            return denied
        session = session_manager.get_session(session_id)
        if session is None:
            return {
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                )
            }
        positions = session.state.get("positions", {})
        hidden = set(session.state.get("hidden_node_ids", []))
        dimmed = set(session.state.get("dimmed_node_ids", []))
        node_refs = session.state.get("node_refs", [])
        # Read scope, and this tool's own name as the target: same rule the
        # write path follows, so a target-aware hook is never asked about the
        # helper. It matters here because the projection's denial is swallowed
        # into {} below — a narrowing meant for some other target would silently
        # report every node as type/status None rather than erroring.
        with service.reading_in(session_id):
            resolved = service.resolve_session_node_semantics(
                node_refs,
                action=GRAPH_ACTION_READ,
                target="get_visualization_layout",
                with_edges=True,
            )
        if resolved.get("error") in _SESSION_REFUSALS:
            # A staged session this instance cannot read is refused, never
            # laid out from the main graph.
            return resolved
        semantics = resolved.get("nodes") or {}
        # A group member is stored relative to its group; report it absolute.
        origins = group_member_origins(session.state.get("annotations"))
        nodes = []
        for node_id in node_refs:
            pos = positions.get(node_id)
            meaning = semantics.get(node_id) or {}
            x = pos["x"] if pos else None
            y = pos["y"] if pos else None
            if node_id in origins and _finite(x) and _finite(y):
                x, y = x + origins[node_id][1], y + origins[node_id][2]
            nodes.append(
                {
                    "id": node_id,
                    "x": x,
                    "y": y,
                    "hidden": node_id in hidden,
                    "dimmed": node_id in dimmed,
                    "type": meaning.get("type"),
                    "status": meaning.get("status"),
                    **(
                        {"staged_state": meaning["staged_state"]}
                        if "staged_state" in meaning
                        else {}
                    ),
                }
            )
        edges = resolved.get("edges") or []
        shown = [n for n in nodes if not n["hidden"]]
        placed = [n for n in shown if _finite(n["x"]) and _finite(n["y"])]
        suggested = suggest_layout(
            [n["id"] for n in shown],
            [(e["source"], e["target"]) for e in edges],
            column_pitch=_NODE_WIDTH_BOUNDS["max"] + _SUGGESTED_GAP["x"],
            row_pitch=_ASSUMED_NODE_SIZE["height"] + _SUGGESTED_GAP["y"],
            # Arranged where the cards already are, so the camera need not travel.
            origin={
                "x": min(n["x"] for n in placed),
                "y": min(n["y"] for n in placed),
            }
            if placed
            else None,
        )
        return {
            "session_id": session_id,
            "revision": session.seq,
            "node_count": len(nodes),
            "nodes": nodes,
            "edges": edges,
            "suggested_positions": suggested,
            "selected_node_ids": _claimed_node_ids(session_id, node_refs),
            "assumed_node_size": _ASSUMED_NODE_SIZE,
            "node_width_bounds": _NODE_WIDTH_BOUNDS,
            "coordinate_space": "model-space, pixels at zoom 1, x/y = node top-left",
            "connected_clients": session_manager.connected_count(session_id),
        }

    @register_tool
    def apply_visualization_layout(
        session_id: str,
        positions: Optional[Dict[str, Any]] = None,
        deltas: Optional[Dict[str, Any]] = None,
        expected_revision: Optional[int] = None,
        animate: bool = True,
        duration_ms: int = 400,
        easing: str = "ease-in-out",
    ) -> Dict[str, Any]:
        """
        Move nodes in a visualization session by setting their positions.

        The whole batch is applied as one atomic operation and mirrored live to
        every connected browser, so a bulk re-layout arrives as a single change
        rather than node-by-node jumps. The canvas tweens the batch from the
        nodes' current positions to the targets using the animation hint below,
        so an arrange reads as one coherent motion.

        Coordinates are model space (zoom/pan independent, pixels at zoom 1,
        ``x``/``y`` = node top-left), exactly as ``get_visualization_layout``
        reports them — absolute for a group member too, which stays in its
        group wherever it is moved. Only the nodes you name move; a write is a partial update of
        the position map, not a replacement. A batch is capped at 500 moves and
        256 KiB of payload (``too_large`` above that), and each write that
        passes those caps and fits the full budget draws from this tool's rate
        budget, sized to the number of moves — so a single very large arrange may return ``rate_limited``
        before the hard cap, and one with more moves than the full budget (200
        at default settings) returns ``too_large`` and draws nothing, since
        waiting would never admit it. The
        budget is per tool, not per client: every MCP client on the instance
        draws from the same one. Either
        way, split a large session across successive writes, threading the
        returned ``revision`` into the next ``expected_revision``.
        Layout patterns (horizontal DAG, grid, swimlanes) and the full geometry
        contract are documented in
        ``docs/MCP_VISUALIZATION_LAYOUT_CONTRACT.md`` and ``backend/DEVELOPMENT.md``.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            positions: Absolute targets ``{node_id: {"x": <n>, "y": <n>}}`` in the
                model space described by ``get_visualization_layout``.
            deltas: Relative moves ``{node_id: {"dx": <n>, "dy": <n>}}`` from each
                node's current position (unknown ⇒ origin). Provide exactly one of
                positions/deltas. Deltas are resolved to absolute positions before
                broadcast, so every client applies identical coordinates.
            expected_revision: If given, the write is rejected unless it equals the
                session's current ``revision`` (optimistic concurrency). Read it
                from ``get_visualization_layout`` first. Omit for last-write-wins.
            animate: Whether the canvas should tween this move (default true). Send
                the hint you intend; do not try to detect reduced motion yourself —
                a viewer who asked for reduced motion snaps to the final positions
                regardless (a client-side decision).
            duration_ms: Tween duration in milliseconds (default 400).
            easing: Tween easing, e.g. "ease-in-out" (default), "linear",
                "ease-in", "ease-out".

        Returns:
            Dict with success, moved (node count), and the new revision. On a
            concurrency clash returns success=false with the current revision so
            the caller can re-read and retry. Retryable errors: revision_conflict,
            busy, rate_limited; change the request for too_large or a validation
            error.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "apply_visualization_layout")
        if denied:
            return denied
        animation = {
            "animate": bool(animate),
            "duration_ms": duration_ms,
            "easing": easing,
        }
        try:
            result = session_manager.apply_layout(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                positions=positions,
                deltas=deltas,
                expected_revision=expected_revision,
                animation=animation,
                rate_limit_label="apply_visualization_layout",
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read the layout "
                    "and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many layout writes; slow down and retry.",
            }
        except OpBatchTooLarge:
            return {
                "success": False,
                "error": "too_large",
                "message": "Too many nodes in one layout write; split into batches.",
            }
        except SessionNotFound:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session_id": session_id,
            "moved": result["moved"],
            "revision": result["revision"],
        }

    @register_tool
    def summon_session_viewport(
        session_id: str,
        bounds: Optional[Dict[str, Any]] = None,
        node_ids: Optional[List[str]] = None,
        display_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Move every browser connected to a session to the same region of the canvas.

        Use it to bring everyone's attention to one place ("look here"). Each
        connected client animates its camera to fit the region (a viewer who
        asked for reduced motion jumps instead), sees a short notice naming who
        summoned them, and can press Return to go back to where they were.
        The summon is ephemeral: nothing is stored in the session, and a user
        who joins afterwards is not moved. Clients in other sessions are
        never affected.

        Give exactly one target:
        - ``bounds``: a model-space region ``{"x", "y", "width", "height"}``
          (pixels at zoom 1, ``x``/``y`` = top-left, the same space
          ``get_visualization_layout`` reports). Every value must be a finite
          number and width/height positive. Clients with different screen
          sizes all fit this same region.
        - ``node_ids``: ids of nodes on the session's canvas (at most 500). The
          region is their bounding box, using ``assumed_node_size`` for the
          node extent. Every id must be on the canvas with a position and
          readable by you; in a staged session that is the composed view,
          staged nodes included.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            bounds: Model-space region to frame. Provide this or ``node_ids``.
            node_ids: Nodes to frame. Provide this or ``bounds``.
            display_name: Name shown to the summoned users (max 100 characters).
                Defaults to "AI assistant".

        Returns:
            Dict with success, the model-space ``bounds`` sent and
            ``connected_clients`` (how many clients were connected to receive
            it; 0 means nobody was moved). Retryable error: rate_limited.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {"success": False, "error": _INVALID_SESSION_ID_ERROR}
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "summon_session_viewport")
        if denied:
            return denied
        if (bounds is None) == (node_ids is None):
            return {
                "success": False,
                "error": "Provide exactly one of bounds or node_ids.",
            }
        if display_name is not None and not isinstance(display_name, str):
            return {"success": False, "error": "display_name must be a string"}
        name = (display_name or "").strip()[:100] or _SUMMON_DEFAULT_DISPLAY_NAME
        session = session_manager.get_session(session_id)
        if session is None:
            return {"success": False, "error": f"Session '{session_id}' not found."}
        if node_ids is not None:
            if (
                not isinstance(node_ids, list)
                or not node_ids
                or not all(isinstance(n, str) and n for n in node_ids)
            ):
                return {
                    "success": False,
                    "error": "node_ids must be a non-empty list of node ids",
                }
            if len(node_ids) > _SUMMON_MAX_NODE_IDS:
                return {
                    "success": False,
                    "error": "too_large",
                    "message": f"At most {_SUMMON_MAX_NODE_IDS} node_ids per summon.",
                }
            wanted = list(dict.fromkeys(node_ids))
            refs = set(session.state.get("node_refs", []))
            positions = session.state.get("positions", {})
            # A browser op can store a non-finite position (json accepts NaN
            # and Infinity); such a node has no frameable position either.
            on_canvas = [
                n
                for n in wanted
                if n in refs
                and n in positions
                and _finite(positions[n].get("x"))
                and _finite(positions[n].get("y"))
            ]
            # Read in the session, so a staged session resolves its composed
            # view; an id the caller may not read is reported like an absent
            # one rather than confirming that it exists.
            with service.reading_in(session_id):
                resolved = service.resolve_session_node_semantics(
                    on_canvas,
                    action=GRAPH_ACTION_READ,
                    target="summon_session_viewport",
                )
            if resolved.get("error") in _SESSION_REFUSALS:
                return resolved
            semantics = resolved.get("nodes") or {}
            missing = [
                n for n in wanted if (semantics.get(n) or {}).get("type") is None
            ]
            if missing:
                return {
                    "success": False,
                    "error": "unknown_node_ids",
                    "message": (
                        "These node ids are not on the session's canvas with a "
                        "position: " + ", ".join(missing)
                    ),
                    "node_ids": missing,
                }
            # A group member's stored position is relative to its group (the
            # canvas keeps ReactFlow's parent-relative coordinates), so add the
            # group's origin to frame where the node actually is.
            origins = group_member_origins(session.state.get("annotations"))
            xs = [
                float(positions[n]["x"]) + origins.get(n, (None, 0.0, 0.0))[1]
                for n in wanted
            ]
            ys = [
                float(positions[n]["y"]) + origins.get(n, (None, 0.0, 0.0))[2]
                for n in wanted
            ]
            bounds = {
                "x": min(xs),
                "y": min(ys),
                "width": max(xs) - min(xs) + _ASSUMED_NODE_SIZE["width"],
                "height": max(ys) - min(ys) + _ASSUMED_NODE_SIZE["height"],
            }
        try:
            result = session_manager.summon_viewport_sync(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                bounds,
                display_name=name,
                rate_limit_label="summon_session_viewport",
            )
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many summons; slow down and retry.",
            }
        except SessionNotFound:
            return {"success": False, "error": f"Session '{session_id}' not found."}
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "session_id": session_id, **result}

    def _dedupe_and_charge_node_ids(node_ids: List[Any], label: str):
        """Dedupe, cap and rate-charge a session tool's ``node_ids``.

        Returns ``(unique_ids, unencodable, None)``, or ``(None, None, error)``
        with the result dict to return when a cap or the budget refuses.
        """
        # A repeated id is one id: dedupe before the caps and the rate budget
        # below count it. This runs on the uncapped list, so it must stay
        # linear — an unhashable value (a dict or list arriving unvalidated
        # through POST /execute_tool) is keyed by its canonical JSON instead of
        # being compared pairwise. Every id is encoded once here, and the byte
        # cap below is summed from those encodings. A value with no canonical
        # JSON (a cycle, mixed-type dict keys, nesting past the recursion
        # limit, a ``__str__`` that raises) can only come from an in-process
        # caller; it could never resolve and the byte cap could not measure
        # it, so it is skipped before both, whether it is hashable or not.
        unique_ids: List[Any] = []
        unique_ids_bytes = 0
        unencodable: List[Any] = []
        seen: set = set()
        for node_id in node_ids:
            try:
                key = ("h", node_id)
                hash(key)
                hashable = True
            except Exception:
                hashable = False
            if hashable and key in seen:
                continue
            # Only an unhashable id needs the sorted form, as its dedupe key;
            # sorting a hashable one could refuse keys the unsorted form takes.
            try:
                encoded = json.dumps(node_id, sort_keys=not hashable, default=str)
            except Exception:
                key = ("i", id(node_id))
                if key not in seen:
                    seen.add(key)
                    unencodable.append(node_id)
                continue
            if not hashable:
                key = ("u", encoded)
            if key not in seen:
                seen.add(key)
                unique_ids.append(node_id)
                unique_ids_bytes += len(encoded)
        # Both caps are checked before any per-id work (add_nodes_to_session's
        # resolve costs one node lookup per id): the write path enforces them
        # too, but only after that work is already done.
        if len(unique_ids) > session_manager.max_ops_per_batch:
            return (
                None,
                None,
                {
                    "success": False,
                    "error": "too_large",
                    "message": (
                        f"Too many node ids in one write (the cap is "
                        f"{session_manager.max_ops_per_batch}); split into batches."
                    ),
                },
            )
        # The length of ``json.dumps(unique_ids)``: the brackets plus a ", "
        # between items.
        if unique_ids_bytes + 2 * max(len(unique_ids), 1) > (
            session_manager.max_op_batch_bytes
        ):
            return (
                None,
                None,
                {
                    "success": False,
                    "error": "too_large",
                    "message": (
                        f"The node ids in one write exceed the "
                        f"{session_manager.max_op_batch_bytes}-byte size cap; send "
                        "fewer or shorter ids per call."
                    ),
                },
            )

        # Charged before any per-id work, so a call where no id resolves (or,
        # for a removal, none is in the session) is not free.
        try:
            session_manager.consume_mcp_rate_budget(
                _MCP_SESSION_CLIENT_ID,
                max(1, len(unique_ids)),
                rate_limit_label=label,
            )
        except RateLimited:
            return (
                None,
                None,
                {
                    "success": False,
                    "error": "rate_limited",
                    "message": "Too many session writes; slow down and retry.",
                },
            )
        except OpBatchTooLarge:
            return (
                None,
                None,
                {
                    "success": False,
                    "error": "too_large",
                    "message": (
                        f"More node ids than this tool's rate budget admits in one "
                        f"call (at most {session_manager.mcp_rate_budget_capacity:g}); "
                        "split into batches."
                    ),
                },
            )
        return unique_ids, unencodable, None

    @register_tool
    def add_nodes_to_session(
        session_id: str,
        node_ids: List[str],
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Put a known set of nodes on a session's canvas by their ids.

        Use this when you already know which nodes belong in the view — the ids
        from an earlier ``search_graph`` / ``get_related_nodes`` / traversal —
        instead of crafting a search whose results happen to be exactly that
        set. It is additive: nodes already in the session stay, and ids already
        present are not added twice (a call that adds nothing new leaves the
        revision untouched).

        Ids that do not resolve to a node you may add are skipped and returned
        in ``skipped``, so a stale id cannot put a phantom reference in the
        session. Only ids in **this server's own graph storage** are addable: a
        ``search_graph`` result can also contain federated nodes, which live in a
        remote graph, so an *unadopted* federated id is skipped. Once
        ``adopt_federated_node`` has run, that same id names a local reference
        and becomes addable. The nodes arrive with no position; arrange them with
        ``apply_visualization_layout``, threading the ``revision`` returned here
        into its ``expected_revision``.

        An id already in the session is left exactly as it is — including when
        it is currently hidden, which this tool does not undo. So a call can
        legitimately report success with an empty ``added`` and still show
        nothing new on the canvas.

        A batch is capped at 500 distinct ids and 256 KiB of ids, and each call
        that passes those caps and fits the full budget also draws from this
        tool's rate budget, one unit per distinct id sent (at least one), before
        any id is resolved — ids reported in ``skipped`` are charged too, and so
        is a call that returns ``no_resolvable_nodes`` — so a batch well below
        the hard caps can still return ``rate_limited``. One with more distinct
        ids than the full budget (200 at default settings) returns ``too_large``
        and draws nothing, since waiting would never admit it. The budget is per tool, not per client: every
        MCP client on the instance draws from the same one. A repeated
        id counts once against all three. Split
        large sets across successive calls, threading the returned ``revision``
        into the next ``expected_revision``.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            node_ids: Ids of the nodes to add.
            expected_revision: If given, the write is rejected unless it equals
                the session's current ``revision`` (optimistic concurrency).
                Omit for last-write-wins.

        Returns:
            Dict with success, added (ids actually added, deduplicated), skipped
            (ids that did not resolve, deduplicated), node_count (nodes the
            session references, hidden ones included — the same node_count
            ``get_visualization_session``, ``get_visualization_layout`` and
            ``get_visualization_session_state`` report; the visible count is the
            latter's ``visible_node_count``) and the new revision. On a
            concurrency clash returns success=false with the current revision so
            the caller can re-read and retry. Retryable errors:
            revision_conflict, busy, rate_limited; change the request for
            too_large, no_resolvable_nodes (none of the ids resolve; the
            response carries them in ``skipped``) or a validation error. An
            unknown session is reported as not found whether or not any id
            resolves.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "add_nodes_to_session")
        if denied:
            return denied
        if not isinstance(node_ids, list) or not node_ids:
            return {"success": False, "error": "'node_ids' must be a non-empty list"}
        session_not_found = {
            "success": False,
            "error": (
                f"Session '{session_id}' not found. "
                "This tool acts on a session's stored state, which exists "
                "once create_visualization_session created it or a browser "
                "made its first change to it."
            ),
        }
        # Before the resolve, so an unknown session is not masked by
        # no_resolvable_nodes when none of the ids resolve either.
        if session_manager.get_session(session_id) is None:
            return session_not_found
        unique_ids, unencodable, refused = _dedupe_and_charge_node_ids(
            node_ids, "add_nodes_to_session"
        )
        if refused:
            return refused

        # Resolve through the projection under the *mutate* decision, not a read
        # one: a hook may narrow the two to different graph scopes, and this call
        # writes the ids into server-owned session state. Filtering by what the
        # caller may read would let a read-only-visible node be written in, the
        # gap every sibling mutation closes by narrowing with its own decision.
        # An id that no longer exists drops out here too. Same target as the gate
        # above, so a target-aware hook is asked about this tool twice rather
        # than about a helper it has never heard of.
        with service.reading_in(session_id):
            resolved = service.resolve_session_node_semantics(
                unique_ids, action=GRAPH_ACTION_MUTATE, target="add_nodes_to_session"
            )
        if not resolved.get("success"):
            return resolved
        known = resolved.get("nodes") or {}
        # Anything not resolvable is skipped, including an id that is not a
        # string at all — `known` is keyed by string id, so testing membership
        # for an unhashable value would raise instead.
        resolvable = [
            node_id
            for node_id in unique_ids
            if isinstance(node_id, str) and node_id in known
        ]
        skipped = [
            node_id
            for node_id in unique_ids
            if not (isinstance(node_id, str) and node_id in known)
        ] + unencodable
        if not resolvable:
            return {
                "success": False,
                "error": "no_resolvable_nodes",
                "message": (
                    "None of the given ids resolve to a node you may add. Only "
                    "ids in this server's own graph storage are addable; an "
                    "unadopted federated search result's ids are not — adopt "
                    "the node first, or use its local id."
                ),
                "skipped": skipped,
            }

        try:
            result = session_manager.add_node_refs(
                session_id,
                _MCP_SESSION_CLIENT_ID,
                resolvable,
                expected_revision=expected_revision,
                rate_limit_label="add_nodes_to_session",
                precharged=True,
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read the session "
                    "and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except OpBatchTooLarge:
            return {
                "success": False,
                "error": "too_large",
                "message": (
                    "Too many node ids, or too many bytes of them, in one write; "
                    "split into batches."
                ),
            }
        except SessionNotFound:
            return session_not_found
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session_id": session_id,
            "added": result["added"],
            "skipped": skipped,
            "node_count": result["node_count"],
            "revision": result["revision"],
        }

    @register_tool
    def remove_nodes_from_session(
        session_id: str,
        node_ids: List[str],
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Take a known set of nodes off a session's canvas by their ids.

        The complement of ``add_nodes_to_session``: it writes the session's
        stored state whether or not anyone has it open, and connected clients
        receive the change live. Only the given nodes go; the other nodes keep
        their positions and annotations stay (a removed node drops out of any
        group annotation's members). The graph itself is not touched.

        A removed node's position and hidden/dimmed state go with it, so adding
        the id back with ``add_nodes_to_session`` brings it back unpositioned
        and visible, like any newly added node.

        Ids not in the session — including ids that never named a node — are
        reported in ``skipped`` and change nothing; a call that removes nothing
        leaves the revision untouched. Caps, rate budget and the ``too_large``
        threshold are the same as ``add_nodes_to_session``'s, on this tool's own
        budget, charged per distinct id sent, skipped ids included.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            node_ids: Ids of the nodes to remove.
            expected_revision: If given, the write is rejected unless it equals
                the session's current ``revision`` (optimistic concurrency).
                Omit for last-write-wins.

        Returns:
            Dict with success, removed (ids actually removed, deduplicated),
            skipped (ids not in the session, deduplicated), node_count (nodes
            the session still references, hidden ones included) and the
            revision. Retryable errors: revision_conflict, busy, rate_limited;
            change the request for too_large or a validation error.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "remove_nodes_from_session")
        if denied:
            return denied
        if not isinstance(node_ids, list) or not node_ids:
            return {"success": False, "error": "'node_ids' must be a non-empty list"}
        session_not_found = {
            "success": False,
            "error": (
                f"Session '{session_id}' not found. "
                "This tool acts on a session's stored state, which exists "
                "once create_visualization_session created it or a browser "
                "made its first change to it."
            ),
        }
        if session_manager.get_session(session_id) is None:
            return session_not_found
        unique_ids, unencodable, refused = _dedupe_and_charge_node_ids(
            node_ids, "remove_nodes_from_session"
        )
        if refused:
            return refused
        # Not resolved against the graph: a ref whose node has since been
        # deleted must still be removable, and the session's refs are already
        # readable as-is through get_visualization_layout.
        # A non-string id can never be in the session; the write path only
        # takes strings, so one is reported skipped without reaching it.
        strings = [n for n in unique_ids if isinstance(n, str)]
        if not strings:
            session = session_manager.get_session(session_id)
            if session is None:
                return session_not_found
            if expected_revision is not None and expected_revision != session.seq:
                return {
                    "success": False,
                    "error": "revision_conflict",
                    "message": (
                        "The session changed since you read it; re-read the "
                        "session and retry with the current revision."
                    ),
                    "expected_revision": expected_revision,
                    "current_revision": session.seq,
                }
            return {
                "success": True,
                "session_id": session_id,
                "removed": [],
                "skipped": unique_ids + unencodable,
                "node_count": len(session.state.get("node_refs", [])),
                "revision": session.seq,
            }
        try:
            result = session_manager.remove_node_refs(
                session_id,
                _MCP_SESSION_CLIENT_ID,
                strings,
                expected_revision=expected_revision,
                rate_limit_label="remove_nodes_from_session",
                precharged=True,
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read the session "
                    "and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except OpBatchTooLarge:
            return {
                "success": False,
                "error": "too_large",
                "message": (
                    "Too many node ids, or too many bytes of them, in one write; "
                    "split into batches."
                ),
            }
        except SessionNotFound:
            return session_not_found
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        removed = set(result["removed"])
        skipped = [
            n for n in unique_ids if not (isinstance(n, str) and n in removed)
        ] + unencodable
        return {
            "success": True,
            "session_id": session_id,
            "removed": result["removed"],
            "skipped": skipped,
            "node_count": result["node_count"],
            "revision": result["revision"],
        }

    # ==================== Visualization Session CRUD ====================
    #
    # These let an assistant manage session *resources* (create/list/get/rename/
    # delete), as opposed to the tools above that inspect or lay out an already
    # open session. They implement the versioned contract in
    # docs/MCP_SESSION_LIFECYCLE_CONTRACT.md: every operation is gated by the
    # service authorization hook (permissive/anonymous by default in the open
    # core; the hosted layer swaps the hook in to enforce tenancy), names are
    # non-unique with a server default, and deletion is a confirmed hard delete.

    def _authorize_session(action: str, target: str):
        """Return None when allowed, or the access-denied result dict when not."""
        return access.authorize_graph_access(
            service.authorization_hook, action=action, target=target
        )

    def _project_session(session, *, mutate_allowed: bool) -> Dict[str, Any]:
        """Full session-resource projection (contract §2) from a Session object."""
        return {
            "session_id": session.id,
            "name": session.name,
            "description": session.description,
            "lifecycle_state": "active",
            "owner": None,  # reserved; bound by the hosted layer, null in open core
            "workspace": None,  # reserved; bound by the hosted layer
            "created_at": session.created_at,
            "updated_at": session.updated_at,
            "revision": session.seq,
            "node_count": len(session.state.get("node_refs", [])),
            **session_manager.write_mode_of(session),
            "capabilities": ["read"]
            + (["rename", "delete", "layout"] if mutate_allowed else []),
            # Server-owned canonical link (contract §5); None when no public base
            # URL is configured. The assistant must never construct one itself.
            "session_url": build_session_url(session.id),
        }

    def _project_meta(meta: Dict[str, Any], *, mutate_allowed: bool) -> Dict[str, Any]:
        """Lightweight projection for the list index (no full state loaded).

        ``node_count`` is intentionally omitted here — the list is served from a
        cached meta index (session_store R13) to avoid a full-state disk scan per
        session; call ``get_visualization_session`` for a session's node count.
        """
        return {
            "session_id": meta["id"],
            "name": meta.get("name"),
            "description": meta.get("description"),
            "lifecycle_state": "active",
            "owner": None,
            "workspace": None,
            "created_at": meta.get("created_at"),
            "updated_at": meta.get("updated_at"),
            "revision": meta.get("seq"),
            "write_mode": meta.get("write_mode", "direct"),
            "write_mode_source": meta.get("write_mode_source", "inherited"),
            "capabilities": ["read"]
            + (["rename", "delete", "layout"] if mutate_allowed else []),
            "session_url": build_session_url(meta["id"]),
        }

    @register_tool
    def create_visualization_session(
        name: Optional[str] = None, write_mode: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Create a new, empty visualization session and return its identity.

        Use this to prepare a named session from scratch: create it, add nodes
        with ``add_nodes_to_session``, inspect its geometry with
        ``get_visualization_layout``, arrange it with
        ``apply_visualization_layout``, then hand the user its link.

        ``add_nodes_to_session`` writes the session's stored state whether or
        not anyone has it open. Passing the session id as
        ``visualization_session_id`` to the search/related tools is not a
        substitute: such a push stores its nodes only in a session the server
        already holds or can create, and shows them only on a canvas that
        receives it. Check ``visualization_delivery`` (``delivered``,
        ``status``) on such a result before assuming the push reached anything.

        Args:
            name: Optional display name. Names are not required to be unique; when
                omitted the server assigns a default.
            write_mode: Optional, "direct" or "staged". In a staged session,
                graph writes made in it (``visualization_session_id`` on the
                write tools) are held in the session and do not change the
                graph. Omitted, the session takes the deployment's default. A
                deployment that cannot hold staged sessions refuses "staged"
                with staged_unsupported.

        Returns:
            Dict with success and the session resource (session_id, name,
            lifecycle_state, timestamps, revision, node_count, capabilities and
            ``session_url``). ``session_url`` is the server-owned canonical direct
            link — give that to the user as-is; never build a link from a hostname
            yourself. It is null when no public base URL is configured for the
            deployment.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "create_visualization_session")
        if denied:
            return denied
        chosen = name.strip() if isinstance(name, str) and name.strip() else None
        try:
            session = session_manager.create_session(
                chosen or _DEFAULT_SESSION_NAME, write_mode
            )
        except WriteModeRefused as exc:
            return exc.to_result()
        except OSError:
            return session_storage_error()
        except SessionLimitReached:
            return {
                "success": False,
                "error": "too_many_sessions",
                "message": "The session limit has been reached; delete unused sessions and retry.",
            }
        return {
            "success": True,
            "session": _project_session(session, mutate_allowed=True),
        }

    @register_tool
    def copy_visualization_session(session_id: str) -> Dict[str, Any]:
        """Copy a session to a new one named "Copy of <source name>".

        Canvas state, appearance choices, write mode and staged graph changes
        are copied, annotations under fresh IDs; graph entities remain shared.
        A hook holding per-session roles gives the copy the source's, capped at
        the copier's rights, with the copier as owner. Participants, history
        and leases are excluded.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {"success": False, "error": _INVALID_SESSION_ID_ERROR}
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "create_visualization_session")
        if denied:
            return denied
        denied = access.authorize_graph_access(
            service.authorization_hook,
            action=GRAPH_ACTION_READ,
            target="get_visualization_session",
            session_id=session_id,
        )
        if denied:
            return denied

        try:
            session = session_manager.copy_session(
                session_id,
                staged_by=access.build_mutation_actor_id(
                    target="copy_visualization_session"
                ),
                authorize=True,
            )
        except OSError:
            return session_storage_error()
        except access.SessionAccessDenied as exc:
            return exc.result
        except layer_store.LayerFull as exc:
            # The source holds more staged entries than the current cap.
            return refusal_result(exc)
        except WriteModeRefused as exc:
            return exc.to_result()
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        except (
            SessionNotFound,
            SessionLimitReached,
            OpBatchTooLarge,
            LayoutBusy,
        ) as exc:
            codes = {
                SessionNotFound: "session_not_found",
                SessionLimitReached: "too_many_sessions",
                OpBatchTooLarge: "session_too_large",
                LayoutBusy: "session_busy",
            }
            return {"success": False, "error": codes[type(exc)]}
        return {
            "success": True,
            "session": _project_session(session, mutate_allowed=True),
        }

    @register_tool
    def save_session_view(
        # Schema only, all required: MCPServer passes the raw arguments through
        # unvalidated (``_RAW_SESSION_TOOLS``) and the tool validates them as
        # REST does.
        session_id: str = None,  # type: ignore[assignment]
        name: str = None,  # type: ignore[assignment]
        expected_revision: Any = None,
    ) -> Dict[str, Any]:
        """Save a session's current view as a new, independently editable session.

        All three arguments are required. ``expected_revision`` is the source's
        ``revision`` from ``get_visualization_session``; a session changed
        since answers ``revision_conflict`` with ``current_revision``: inspect
        it and retry explicitly. ``name`` is 1-200 characters and need not be
        unique. Node references (hidden ones too), positions, visibility,
        dimming, appearance, annotations and the description are copied; graph content
        is not. A source with staged changes (``staged_changes``) or invalid
        annotations (``invalid_presentation``) is refused, and so is the save when
        it references a node the caller may not read (``access_denied``).

        Returns:
            ``success``, ``kind: "saved_session"``, ``source_session_id``,
            ``source_revision``, the new ``session_id``, its ``revision``,
            ``missing_node_ids`` (kept references to nodes that no longer
            exist) and ``session_url``: give that link to the user as-is, never
            build one. On failure ``success: false`` and a stable ``error``.
        """
        return session_capture.save_session_view(
            service, session_manager, session_id, name, expected_revision
        )

    @register_tool
    def save_template(
        session_id: str = None,
        name: str = None,
        expected_revision: Any = None,
        node_ids: Any = None,
        annotation_ids: Any = None,
        description: Any = "",
        tags: Any = None,
    ) -> Dict[str, Any]:
        """Capture a session as a reusable template."""
        return templates.save_template(
            service,
            session_manager,
            session_id,
            name,
            expected_revision,
            node_ids,
            annotation_ids,
            description,
            tags,
        )

    @register_tool
    def insert_template(
        session_id: str,
        template_id: str,
        mode: str = "copy",
        x: Any = None,
        y: Any = None,
        expected_revision: Any = None,
        template_revision: Any = None,
        expected_session_seq: Any = None,
    ) -> Dict[str, Any]:
        """Insert a template into a session."""
        return templates.insert_template(
            service,
            session_manager,
            session_id,
            template_id,
            mode,
            x,
            y,
            expected_revision,
            template_revision,
            expected_session_seq,
        )

    @register_tool
    def list_templates(
        query: Any = None, tags: Any = None, limit: Any = None
    ) -> Dict[str, Any]:
        """List accessible templates, optionally filtered by text and tags."""
        return templates.list_templates(service, session_manager, query, tags, limit)

    @register_tool
    def get_template(template_id: str = None) -> Dict[str, Any]:
        """Read a template by ID."""
        return templates.get_template(service, session_manager, template_id)

    @register_tool
    def update_template(
        template_id: str = None,
        expected_revision: Any = None,
        name: Any = None,
        description: Any = None,
        tags: Any = None,
        replace_from: Any = None,
    ) -> Dict[str, Any]:
        """Update template metadata or replace its capture at a source revision."""
        return templates.update_template(
            service,
            session_manager,
            template_id,
            expected_revision,
            name,
            description,
            tags,
            replace_from,
        )

    @register_tool
    def delete_template(
        template_id: str = None, expected_revision: Any = None
    ) -> Dict[str, Any]:
        """Delete a template at its current revision."""
        return templates.delete_template(
            service, session_manager, template_id, expected_revision
        )

    @register_tool
    def list_visualization_sessions() -> Dict[str, Any]:
        """
        List existing visualization sessions, most recently updated first.

        Returns a lightweight index; call ``get_visualization_session`` for a
        single session's full detail (including its node count).

        Returns:
            Dict with success, sessions (list of resource projections) and count.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        denied = _authorize_session(GRAPH_ACTION_READ, "list_visualization_sessions")
        if denied:
            return denied
        mutate_allowed = (
            _authorize_session(GRAPH_ACTION_MUTATE, "visualization_session") is None
        )
        metas = session_manager.list_sessions()
        return {
            "success": True,
            "count": len(metas),
            "sessions": [
                _project_meta(m, mutate_allowed=mutate_allowed) for m in metas
            ],
        }

    @register_tool
    def search_reference_target_sessions(
        query: Optional[str] = None,
        limit: int = 20,
        exclude_session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Find sessions a `reference` annotation can point at.

        The discovery half of a session reference (`create_annotation` with
        type `reference` and `content.target_kind` "session"): search the
        sessions by id or display name, then pass the `session_id` you want
        as `content.target`.

        Matching is a case-insensitive substring over the session id and its
        display name, so a partial id ("8244") and a partial name ("programme")
        both work. An omitted or empty `query` lists the candidates, most
        recently updated first — the same order `list_visualization_sessions`
        uses.

        Only sessions are returned: this tool reads the session index and
        nothing else, so it can never surface a graph node as a candidate.
        Hosted deployments additionally restrict which sessions a given viewer
        may see; that enforcement is not in this repo, so here the result is
        every session the caller's read authorization already allows.

        Args:
            query: Optional case-insensitive substring matched against each
                session's id and display name. Omit to list candidates.
            limit: Maximum number of candidates to return (1-100, default 20).
            exclude_session_id: A session to leave out of the results —
                normally the session you are placing the reference on, since a
                tile pointing at the session it sits in goes nowhere. Ignored
                when it is not a valid session id.

        Returns:
            Dict with success, sessions (the same lightweight projections
            `list_visualization_sessions` returns, each usable as a
            reference's `target` via its `session_id`), count (how many are
            returned) and total_matches (how many matched before `limit`).
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        denied = _authorize_session(
            GRAPH_ACTION_READ, "search_reference_target_sessions"
        )
        if denied:
            return denied
        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or not 1 <= limit <= 100
        ):
            return {
                "success": False,
                "error": "invalid_limit",
                "message": "limit must be an integer from 1 to 100.",
            }
        mutate_allowed = (
            _authorize_session(GRAPH_ACTION_MUTATE, "visualization_session") is None
        )
        needle = (query or "").strip().lower()
        matches = []
        for meta in session_manager.list_sessions():
            meta_id = meta.get("id") or ""
            if exclude_session_id and meta_id == exclude_session_id:
                continue
            if needle:
                name = meta.get("name") or ""
                if needle not in meta_id.lower() and needle not in name.lower():
                    continue
            matches.append(meta)
        return {
            "success": True,
            "count": len(matches[:limit]),
            "total_matches": len(matches),
            "sessions": [
                _project_meta(m, mutate_allowed=mutate_allowed) for m in matches[:limit]
            ],
        }

    @register_tool
    def get_visualization_session(session_id: str) -> Dict[str, Any]:
        """
        Inspect one visualization session's resource metadata.

        Args:
            session_id: The session ID (e.g. "8244-1742-3391-0057").

        Returns:
            Dict with success and the session resource, or an error when the id is
            malformed or the session does not exist.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_READ, "get_visualization_session")
        if denied:
            return denied
        session = session_manager.get_session(session_id)
        if session is None:
            return {"success": False, "error": f"Session '{session_id}' not found."}
        mutate_allowed = (
            _authorize_session(GRAPH_ACTION_MUTATE, "visualization_session") is None
        )
        return {
            "success": True,
            "session": _project_session(session, mutate_allowed=mutate_allowed),
        }

    @register_tool
    def rename_visualization_session(
        session_id: str, name: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Set or clear a visualization session's display name.

        Names are not required to be unique. Pass ``name=null`` to clear it.

        Args:
            session_id: The session ID (e.g. "8244-1742-3391-0057").
            name: The new display name, or null to clear it.

        Returns:
            Dict with success and the updated session resource. Each call draws
            one unit from a rate budget shared with no other tool; busy and
            rate_limited are retryable.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "rename_visualization_session")
        if denied:
            return denied
        try:
            session = session_manager.rename_session_sync(
                session_id,
                name,
                client_id=_MCP_SESSION_CLIENT_ID,
                rate_limit_label="rename_visualization_session",
            )
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except OSError:
            return session_storage_error()
        except SessionLimitReached:
            return {
                "success": False,
                "error": "too_many_sessions",
                "message": "The session limit has been reached; delete unused sessions and retry.",
            }
        except OpBatchTooLarge:
            return {"success": False, "error": "session_too_large"}
        except SessionNotFound:
            return {"success": False, "error": f"Session '{session_id}' not found."}
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session": _project_session(session, mutate_allowed=True),
        }

    @register_tool
    def describe_visualization_session(
        session_id: str, description: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Set or clear a visualization session's description: what the session
        is for, what has been done and what the next participant should pick
        up. Read it back as ``description`` on the session resource.

        It belongs to the session, not the canvas, so clearing the
        visualization keeps it. Last write wins. Pass ``description=null`` to
        clear it.

        Args:
            session_id: The session ID (e.g. "8244-1742-3391-0057").
            description: The new description (at most 4000 characters), or
                null to clear it.

        Returns:
            Dict with success and the updated session resource. Each call draws
            one unit from a rate budget shared with no other tool; busy and
            rate_limited are retryable.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(
            GRAPH_ACTION_MUTATE, "describe_visualization_session"
        )
        if denied:
            return denied
        try:
            session = session_manager.describe_session_sync(
                session_id,
                description,
                client_id=_MCP_SESSION_CLIENT_ID,
                rate_limit_label="describe_visualization_session",
            )
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except OSError:
            return session_storage_error()
        except SessionLimitReached:
            return {
                "success": False,
                "error": "too_many_sessions",
                "message": "The session limit has been reached; delete unused sessions and retry.",
            }
        except OpBatchTooLarge:
            return {"success": False, "error": "session_too_large"}
        except SessionNotFound:
            return {"success": False, "error": f"Session '{session_id}' not found."}
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session": _project_session(session, mutate_allowed=True),
        }

    @register_tool
    def set_session_write_mode(session_id: str, write_mode: str) -> Dict[str, Any]:
        """
        Switch a visualization session to another write mode.

        Only "direct" -> "staged" is allowed. From then on every graph write
        made in the session (``visualization_session_id`` on the write tools)
        is held in the session's layer, and nothing reaches the graph until
        the staged changes are merged. A staged session never becomes direct
        again: asking for it is refused with write_mode_irreversible - start a
        new session to edit the graph directly.

        Args:
            session_id: The session ID (e.g. "8244-1742-3391-0057").
            write_mode: "staged" (or "direct", which changes nothing for a
                direct session).

        Returns:
            Dict with success and the session resource, or an error:
            staged_unsupported, write_mode_irreversible, session_not_found,
            busy (retryable).
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {"success": False, "error": _INVALID_SESSION_ID_ERROR}
        denied = access.authorize_graph_access(
            service.authorization_hook,
            action=GRAPH_ACTION_MUTATE,
            target="set_session_write_mode",
            session_id=session_id,
        )
        if denied:
            return denied
        try:
            session = session_manager.set_write_mode_sync(
                session_id,
                write_mode,
                client_id=_MCP_SESSION_CLIENT_ID,
                rate_limit_label="set_session_write_mode",
            )
        except WriteModeRefused as exc:
            return exc.to_result()
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except (SessionNotFound, layer_store.StagedSessionRetired):
            return session_context.not_found(session_id).to_result()
        return {
            "success": True,
            "session": _project_session(session, mutate_allowed=True),
        }

    @register_tool
    def delete_visualization_session(
        session_id: str, confirm: bool = False, discard_staged: bool = False
    ) -> Dict[str, Any]:
        """
        Permanently delete a visualization session (hard delete, no recovery).

        Deletion is irreversible and requires explicit confirmation: call once to
        see the confirmation prompt, then again with ``confirm=true``. Connected
        browsers are notified that the session was deleted.

        Args:
            session_id: The session ID (e.g. "8244-1742-3391-0057").
            confirm: Must be true to actually delete. Defaults to false so a delete
                is never performed on a loose instruction.
            discard_staged: A staged session holding staged changes is not
                deleted (layer_not_empty) unless this is true; then its staged
                changes are dropped with it.

        Returns:
            Dict with success and deleted=true, or a confirmation_required / error
            result. A confirmed call draws one unit from a rate budget shared with
            no other tool; busy and rate_limited are retryable.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = access.authorize_graph_access(
            service.authorization_hook,
            action=GRAPH_ACTION_MUTATE,
            target="delete_visualization_session",
            graph_operation="discard" if discard_staged else "",
            session_id=session_id,
        )
        if denied:
            return denied
        if not confirm:
            return {
                "success": False,
                "error": "confirmation_required",
                "message": (
                    f"Deleting session '{session_id}' is permanent and cannot be "
                    "undone. Re-call with confirm=true to proceed."
                ),
            }
        try:
            existed = session_manager.delete_session_sync(
                session_id,
                deleted_by=_MCP_SESSION_CLIENT_ID,
                rate_limit_label="delete_visualization_session",
                discard_staged=discard_staged,
            )
        except layer_store.LayerNotEmpty as exc:
            return {
                "success": False,
                "error": exc.code,
                "message": (
                    f"The session holds {exc.entries} staged changes; merge or "
                    "discard them, or re-call with discard_staged=true."
                ),
                "entries": exc.entries,
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        if not existed:
            return {"success": False, "error": f"Session '{session_id}' not found."}
        return {"success": True, "deleted": True, "session_id": session_id}

    # ==================== Staged changes (§10-§12) ====================

    @register_tool
    def get_staged_changes(session_id: str) -> Dict[str, Any]:
        """
        Review a staged session's pending changes: the diff of its layer.

        One item per staged entry: kind, entity_id, action (create | update |
        delete), base_revision and main_revision, per field its base, staged
        and current main value with a conflict flag, status (clean |
        conflict | orphaned | id_taken | dangling) and depends_on. A direct
        session has no staged changes.

        Args:
            session_id: The session ID (e.g. "8244-1742-3391-0057").

        Returns:
            Dict with success, write_mode, items and count, or an error:
            session_not_found, staged_unsupported, access denied.
        """
        if not is_valid_session_id(session_id):
            return {"success": False, "error": _INVALID_SESSION_ID_ERROR}
        return service.get_staged_changes(session_id)

    @register_tool
    def merge_staged_changes(
        session_id: str,
        merge_id: str,
        entries: Any = "all",
        resolutions: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Merge a staged session's changes into the graph, all or nothing.

        Read the diff first (get_staged_changes). Every selected entry that is
        not clean needs a resolution, or nothing is merged (merge_blocked).

        Args:
            session_id: The session ID.
            merge_id: An id you choose for this merge. Repeating a merge with
                the same id returns the first result and writes nothing more.
            entries: "all", or a list of {"kind": "node" | "edge",
                "entity_id": ..., "version": optional}. The selection must
                include every entry listed in a selected entry's depends_on
                (merge_incomplete). "version", as get_staged_changes gave it,
                refuses the merge (merge_raced) if the entry was restaged
                since you read it.
            resolutions: Optional list of {"kind", "entity_id", "choice"}:
                take_session (the session's version wins), keep_main (drop
                the entry, keep the graph's version), as_new (nodes only: the
                session's version becomes a new node), manual (updates only:
                add "values": {field: final value} for every conflicting
                field).

        Returns:
            Dict with success, merged (per entry: outcome, resolution,
            resulting revision) and removed_entries, or an error:
            merge_blocked (with the blocking items), merge_raced (read the
            diff again), merge_incomplete (with missing), merge_id_taken,
            invalid_merge_request, session_not_staged, session_not_found.
        """
        if not is_valid_session_id(session_id):
            return {"success": False, "error": _INVALID_SESSION_ID_ERROR}
        return service.merge_staged_changes(
            session_id, merge_id, entries=entries, resolutions=resolutions
        )

    @register_tool
    def discard_staged_changes(session_id: str, entries: Any = "all") -> Dict[str, Any]:
        """
        Discard a staged session's changes. The graph is not changed.

        Args:
            session_id: The session ID.
            entries: "all", or a list of {"kind": "node" | "edge",
                "entity_id": ..., "version": optional}. "version", as
                get_staged_changes gave it, refuses the discard
                (merge_raced) if the entry was restaged since you read it.

        Returns:
            Dict with success and removed_entries, or an error:
            merge_raced, session_not_staged, session_not_found.
        """
        if not is_valid_session_id(session_id):
            return {"success": False, "error": _INVALID_SESSION_ID_ERROR}
        return service.discard_staged_changes(session_id, entries=entries)

    # ==================== Sticky Note Annotations ====================
    #
    # These tools let an assistant read and edit sticky-note annotations in an
    # open visualization session — the same server-owned annotation document
    # (docs/ANNOTATION_CONTRACT.md) a connected browser renders and edits.
    # Positions/sizes are model-space, matching the layout tools above, and
    # writes share their optimistic-concurrency contract (`expected_revision`
    # / `revision_conflict`). Only the `note` annotation type is exposed here;
    # the rest of the v1 types (line, shape, ...) have their own
    # generic tool set below ("Generic Annotations"); `group` has its own
    # dedicated tool set too (create_group_annotation/update_group_members).

    def _find_note(session, annotation_id: str):
        for annotation in session.state.get("annotations", []):
            if annotation.get("id") == annotation_id:
                return annotation if is_note(annotation) else None
        return None

    def _find_any_annotation(session, annotation_id: str):
        for annotation in session.state.get("annotations", []):
            if annotation.get("id") == annotation_id:
                return annotation
        return None

    @register_tool
    def list_sticky_notes(session_id: str) -> Dict[str, Any]:
        """
        List every sticky note in a visualization session.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")

        Returns:
            Dict with session_id, revision, notes (id/text/x/y/w/h/color/font_size/
            z/locked/created_at/updated_at). ``revision`` can be threaded into
            ``create_sticky_note``/``update_sticky_note``/``delete_sticky_note``'s
            ``expected_revision`` for optimistic concurrency.
        """
        if session_manager is None:
            return {"error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {"error": _INVALID_SESSION_ID_ERROR}
        denied = _authorize_session(GRAPH_ACTION_READ, "list_sticky_notes")
        if denied:
            return denied
        session = session_manager.get_session(session_id)
        if session is None:
            return {
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                )
            }
        notes = [
            project_note(annotation)
            for annotation in session.state.get("annotations", [])
            if is_note(annotation)
        ]
        return {
            "session_id": session_id,
            "revision": session.seq,
            "notes": notes,
            "coordinate_space": "model-space, pixels at zoom 1, x/y = top-left",
        }

    @register_tool
    def create_sticky_note(
        session_id: str,
        x: float,
        y: float,
        text: str = "",
        color: Optional[str] = None,
        font_size: Optional[float] = None,
        w: Optional[float] = None,
        h: Optional[float] = None,
        rotation: Optional[float] = None,
        z: Optional[float] = None,
        locked: bool = False,
        annotation_id: Optional[str] = None,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Create a sticky note, or replace one by id (create/upsert).

        Coordinates are model space (zoom/pan independent, pixels at zoom 1,
        ``x``/``y`` = top-left), the same space ``list_sticky_notes`` reports.
        Pass ``annotation_id`` to replace an existing note by its stable id
        (an upsert — the write is idempotent for a retried call with the same
        id); omit it to have the server mint one, returned in the result.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            x: Model-space x of the note's top-left corner.
            y: Model-space y of the note's top-left corner.
            text: Note body text.
            color: Optional note color (any CSS color the canvas accepts).
            font_size: Optional font size in px.
            w: Optional width in model-space px (default 160).
            h: Optional height in model-space px (default 96).
            rotation: Optional rotation in degrees. Defaults to 0.
            z: Optional layer order (higher draws on top). Defaults to 0.
            locked: Whether the note starts locked against edits.
            annotation_id: Stable id to create or replace. Omit to let the
                server assign one.
            expected_revision: If given, the write is rejected unless it equals
                the session's current ``revision`` (optimistic concurrency).
                Read it from ``list_sticky_notes`` first. Omit for last-write-wins.

        Returns:
            Dict with success, the created/replaced note, and the new revision.
            On a concurrency clash returns success=false with the current
            revision so the caller can re-read and retry. Retryable errors:
            revision_conflict, lease_conflict, busy, rate_limited; change the request for
            wrong_type or a validation error.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "create_sticky_note")
        if denied:
            return denied
        if annotation_id is not None:
            session = session_manager.get_session(session_id)
            if session is not None:
                existing_annotation = _find_any_annotation(session, annotation_id)
                if existing_annotation is not None and not is_note(existing_annotation):
                    return {
                        "success": False,
                        "error": "wrong_type",
                        "message": (
                            f"Annotation id {annotation_id!r} already exists as a "
                            "different annotation type; create_sticky_note only "
                            "creates or replaces notes."
                        ),
                    }
        annotation = build_note_annotation(
            x=x,
            y=y,
            text=text,
            color=color,
            font_size=font_size,
            w=w,
            h=h,
            rotation=rotation,
            z=z,
            locked=locked,
            annotation_id=annotation_id,
        )
        try:
            result = session_manager.upsert_annotation(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                annotation,
                expected_revision=expected_revision,
                rate_limit_label="create_sticky_note",
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read "
                    "list_sticky_notes and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except LeaseConflict as exc:
            return {
                "success": False,
                "error": "lease_conflict",
                "message": str(exc),
                "annotation_id": exc.annotation_id,
                "held_by": exc.held_by,
            }
        except AnnotationRecentlyDeleted:
            return {
                "success": False,
                "error": "annotation_recently_deleted",
                "message": (
                    f"Annotation id {annotation_id!r} was just deleted by another "
                    "collaborator; retry with a different id."
                ),
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except OpBatchTooLarge:
            return {
                "success": False,
                "error": "too_large",
                "message": "Note payload too large for one write.",
            }
        except SessionNotFound:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session_id": session_id,
            "note": project_note(result["annotation"]),
            "revision": result["revision"],
        }

    @register_tool
    def update_sticky_note(
        session_id: str,
        annotation_id: str,
        text: Optional[str] = None,
        color: Optional[str] = None,
        font_size: Optional[float] = None,
        x: Optional[float] = None,
        y: Optional[float] = None,
        w: Optional[float] = None,
        h: Optional[float] = None,
        rotation: Optional[float] = None,
        z: Optional[float] = None,
        locked: Optional[bool] = None,
        expected_revision: Optional[int] = None,
        base_version: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Update a sticky note's content, style, position, size, rotation, layer
        order and/or lock state.

        A partial update: only the arguments given change, everything else on
        the note (including fields not modeled by this tool) is left as-is.
        Position and size are model space, matching ``list_sticky_notes``.
        This is the note equivalent of the generic ``update_annotation`` /
        ``reorder_annotation`` / ``set_annotation_lock`` tools, which refuse
        note ids — a note's ``rotation``/``z``/``locked`` are set here
        instead. Like those generic tools, ``locked`` is the canvas UI's own
        edit-lock convention, not a server-enforced permission: this tool does
        not check the note's current ``locked`` value before applying a write.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            annotation_id: The note's stable id, from ``list_sticky_notes`` or a
                prior ``create_sticky_note`` result.
            text: New body text, if changing it.
            color: New color, if changing it.
            font_size: New font size in px, if changing it.
            x: New model-space x of the top-left corner, if moving it.
            y: New model-space y of the top-left corner, if moving it.
            w: New width in model-space px, if resizing it.
            h: New height in model-space px, if resizing it.
            rotation: New rotation in degrees, if changing it.
            z: New layer order (higher draws on top), if changing it.
            locked: New lock state, if changing it.
            expected_revision: If given, the write is rejected unless it equals
                the session's current ``revision`` (optimistic concurrency).
                Read it from ``list_sticky_notes`` first. Omit for last-write-wins.
            base_version: If given, the write is rejected with a
                field_conflict — rather than silently overwriting — when one
                of the fields you are changing here (text/color/font_size/
                x/y/w/h/rotation/z/locked) was itself changed by someone else
                since this version. Unlike expected_revision this does not
                reject on an unrelated change elsewhere in the session or to
                a different field of this same note. In particular, a
                position-only move (x/y) still resends the note's current w/h
                inside geometry (see build_note_patch), so without
                base_version a concurrent resize is silently clobbered even
                though only position was meant to change — this is exactly
                what base_version protects against. Read it from this note's
                ``version`` in ``list_sticky_notes``/a prior write's result.
                Omit for the pre-existing unconditional-merge behaviour.

        Returns:
            Dict with success, the updated note, and the new revision. On a
            concurrency clash returns success=false with the current revision
            so the caller can re-read and retry. Retryable errors:
            revision_conflict, lease_conflict, busy, rate_limited; change the request for
            not_found, or field_conflict (re-read list_sticky_notes and retry
            with the fields that are still yours to set, at the new version).
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "update_sticky_note")
        if denied:
            return denied
        if all(
            v is None for v in (text, color, font_size, x, y, w, h, rotation, z, locked)
        ):
            return {
                "success": False,
                "error": "no_fields_to_update",
                "message": (
                    "Give at least one of "
                    "text/color/font_size/x/y/w/h/rotation/z/locked."
                ),
            }
        session = session_manager.get_session(session_id)
        if session is None:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        existing = _find_note(session, annotation_id)
        if existing is None:
            return {
                "success": False,
                "error": "not_found",
                "message": f"No sticky note with id {annotation_id!r} in this session.",
            }
        patch = build_note_patch(
            existing,
            text=text,
            color=color,
            font_size=font_size,
            x=x,
            y=y,
            w=w,
            h=h,
            rotation=rotation,
            z=z,
            locked=locked,
        )
        try:
            result = session_manager.update_annotation(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                patch,
                expected_revision=expected_revision,
                base_version=base_version,
                rate_limit_label="update_sticky_note",
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read "
                    "list_sticky_notes and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except AnnotationFieldConflict as exc:
            return {
                "success": False,
                "error": "field_conflict",
                "message": str(exc),
                "conflicting_fields": exc.conflicts,
                "server_version": exc.server_version,
                "note": project_note(exc.server_annotation),
            }
        except LeaseConflict as exc:
            return {
                "success": False,
                "error": "lease_conflict",
                "message": str(exc),
                "annotation_id": exc.annotation_id,
                "held_by": exc.held_by,
            }
        except AnnotationNotFound:
            return {
                "success": False,
                "error": "not_found",
                "message": f"No sticky note with id {annotation_id!r} in this session.",
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except OpBatchTooLarge:
            return {
                "success": False,
                "error": "too_large",
                "message": "Note payload too large for one write.",
            }
        except SessionNotFound:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session_id": session_id,
            "note": project_note(result["annotation"]),
            "revision": result["revision"],
        }

    @register_tool
    def delete_sticky_note(
        session_id: str,
        annotation_id: str,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Delete a sticky note by its stable id.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            annotation_id: The note's stable id, from ``list_sticky_notes`` or a
                prior ``create_sticky_note`` result.
            expected_revision: If given, the write is rejected unless it equals
                the session's current ``revision`` (optimistic concurrency).
                Read it from ``list_sticky_notes`` first. Omit for last-write-wins.

        Returns:
            Dict with success, deleted annotation_id, and the new revision. On a
            concurrency clash returns success=false with the current revision so
            the caller can re-read and retry. Retryable errors: revision_conflict, lease_conflict,
            busy, rate_limited; change the request for not_found or a validation
            error.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "delete_sticky_note")
        if denied:
            return denied
        session = session_manager.get_session(session_id)
        if session is None:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        if _find_note(session, annotation_id) is None:
            return {
                "success": False,
                "error": "not_found",
                "message": f"No sticky note with id {annotation_id!r} in this session.",
            }
        try:
            result = session_manager.delete_annotation(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                annotation_id,
                expected_revision=expected_revision,
                rate_limit_label="delete_sticky_note",
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read "
                    "list_sticky_notes and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except LeaseConflict as exc:
            return {
                "success": False,
                "error": "lease_conflict",
                "message": str(exc),
                "annotation_id": exc.annotation_id,
                "held_by": exc.held_by,
            }
        except AnnotationNotFound:
            return {
                "success": False,
                "error": "not_found",
                "message": f"No sticky note with id {annotation_id!r} in this session.",
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except SessionNotFound:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session_id": session_id,
            "annotation_id": annotation_id,
            "revision": result["revision"],
        }

    # ==================== Generic Annotations ====================
    #
    # These tools extend note-only MCP annotation access to the rest of the
    # v1 model: text, label, line/arrow, shape, icon, vote_dot, image, heatmap.
    # `note` keeps its dedicated tool set above (list_sticky_notes / ...);
    # `group` (node-membership boxes) keeps its own dedicated tool set below
    # (create_group_annotation / update_group_members) — folding it into a
    # generic content patch would risk silently dropping or corrupting
    # member_node_ids via a shallow dict.update, the same reason
    # build_group_annotation only ever writes that key when a caller
    # explicitly passes it. Reading/writing a note or group id through these
    # generic tools is refused with "wrong_type"/"not_found", mirroring
    # create_sticky_note's existing cross-type guard, so a type is never
    # silently converted into another by any of the three tool sets.

    def _find_generic_annotation(session, annotation_id: str):
        for annotation in session.state.get("annotations", []):
            if annotation.get("id") == annotation_id:
                return annotation if is_generic_annotation(annotation) else None
        return None

    def _lock_detach_content(existing: Dict[str, Any]) -> Dict[str, Any]:
        """The `content` fields that drop an attached/anchored annotation's
        binding at the moment it is locked (dec-annotation-lock-semantics
        point 2). `locked` now freezes geometry outright (the two canvas
        effects in GraphCanvas.jsx that resolve a binding's geometry skip a
        locked annotation entirely), so a binding left in place would claim an
        attachment the annotation no longer honours — a locked attached label
        that silently drifts from what it labels once its target moves later,
        or a locked anchored arrow that snaps back onto a now-distant target
        the instant it is unlocked. The annotation's stored geometry is kept
        resolved continuously by the browser's own follow effects while it is
        unlocked, so there is nothing left to (re)compute here — only the
        binding reference itself needs to go. Unlocking does not restore it;
        the contract is deliberate that a user re-attaches by hand. Returns
        an empty dict when *existing* carries no binding to drop.

        Shared by `set_annotation_lock` (patching a stored annotation) and
        `create_annotation` (applied before the annotation is stored, so a
        caller cannot smuggle `locked=True` plus an attached `content` past
        the same rule through a fresh create or an upsert-replace — see
        docs/ANNOTATION_CONTRACT.md's "Locking and bindings"). Both call
        sites pass a dict with the payload fields already merged onto the
        top level (`_apply_content`'s shape), but what dict that is differs:
        `set_annotation_lock` always has the real stored annotation to read.
        `create_annotation`'s fresh-create case has no prior stored state,
        so the freshly built dict *is* the whole picture there — but its
        upsert-replace case must pass a merged view (the existing stored
        annotation overlaid by this call's own fields), not the freshly
        built dict alone, or a binding field this call's `content` omits
        would read as absent instead of falling back to the value the
        underlying shallow-merge write (session_store.py's
        `existing.update(annotation)`) would otherwise carry forward
        untouched.
        """
        ann_type = annotation_type_of(existing)
        content: Dict[str, Any] = {}
        if ann_type in ATTACHABLE_ANNOTATION_TYPES and existing.get("attachment"):
            content["attachment"] = None
        if ann_type == "line":
            if existing.get("startAnchor"):
                content["startAnchor"] = None
            if existing.get("endAnchor"):
                content["endAnchor"] = None
            for key in ("start", "end"):
                endpoint = existing.get(key)
                if isinstance(endpoint, dict) and endpoint.get("attachment"):
                    content[key] = None
        return content

    @register_tool
    def list_annotations(
        session_id: str, types: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """
        List annotations in a visualization session, across every v1 type.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            types: Optional list of annotation types to include (e.g.
                ["line", "label"]; "arrow" is accepted as an alias for
                "line"). Omit to list every type, including notes and groups.

        Returns:
            Dict with session_id, revision, annotations (id/type/x/y/w/h/
            rotation/style/z/locked/content/created_at/updated_at/
            created_by/updated_by — ``content`` holds the type-specific
            payload fields, e.g. a line's ``from``/``to``, a label's
            ``text``). ``revision`` can be threaded into the write tools'
            ``expected_revision`` for optimistic concurrency.
        """
        if session_manager is None:
            return {"error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {"error": _INVALID_SESSION_ID_ERROR}
        denied = _authorize_session(GRAPH_ACTION_READ, "list_annotations")
        if denied:
            return denied
        wanted: Optional[set] = None
        if types is not None:
            wanted = set()
            for raw_type in types:
                resolved = resolve_annotation_type_alias(raw_type)
                if resolved not in ALL_ANNOTATION_TYPES:
                    return {
                        "error": (
                            f"Unknown annotation type {raw_type!r}; expected one "
                            f"of {sorted(ALL_ANNOTATION_TYPES)} (or 'arrow' as an "
                            "alias for 'line')."
                        )
                    }
                wanted.add(resolved)
        session = session_manager.get_session(session_id)
        if session is None:
            return {
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                )
            }
        annotations = [
            project_annotation(annotation)
            for annotation in session.state.get("annotations", [])
            if wanted is None or annotation_type_of(annotation) in wanted
        ]
        return {
            "session_id": session_id,
            "revision": session.seq,
            "annotations": annotations,
            "coordinate_space": "model-space, pixels at zoom 1, x/y = top-left",
        }

    @register_tool
    def create_annotation(
        session_id: str,
        type: str,
        x: float,
        y: float,
        w: Optional[float] = None,
        h: Optional[float] = None,
        rotation: Optional[float] = None,
        content: Optional[Dict[str, Any]] = None,
        style: Optional[Dict[str, Any]] = None,
        z: Optional[float] = None,
        locked: bool = False,
        annotation_id: Optional[str] = None,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Create an annotation, or replace one by id (create/upsert).

        Covers every v1 annotation type except `note`, `group` and `image`:
        `text`, `label`, `line` (`arrow` accepted as an alias),
        `shape`, `icon`, `vote_dot`, `freehand`, `heatmap`, `reference`. Use `create_sticky_note` for notes,
        `create_group_annotation` for groups, and `create_image_annotation`
        for images (an image's pixel content must be ingested server-side, so
        it cannot be created from a bare envelope here). An image annotation
        that already exists is updated, moved, reordered, locked, duplicated
        and deleted through these generic tools like any other type.

        Coordinates are model space (zoom/pan independent, pixels at zoom 1,
        `x`/`y` = top-left or anchor point), the same space `list_annotations`
        reports. Pass `annotation_id` to replace an existing annotation of
        the *same* type by its stable id (an upsert — idempotent for a
        retried call with the same id); replacing an id that already holds a
        different type is refused rather than silently converted. Omit
        `annotation_id` to have the server mint one, returned in the result.

        `content` carries the type-specific payload verbatim (the shape
        differs per type — see docs/ANNOTATION_CONTRACT.md), for example:
          - text/label: {"text": "..."}
          - line: {"to": {"x": .., "y": ..}, "endArrow": true}
          - shape: {"shape": "rectangle", "text": "optional caption"}
          - icon: {"icon": "flag"}
          - vote_dot: a plain coloured dot — no type-specific content field of
            its own; use `style.color` to set its colour, same as `icon`
          - heatmap: {"intensity": 7} — a soft red heat-map circle; intensity
            is an integer 0-10 (0 invisible, 10 strongest red) and defaults to
            5 on a fresh create. The circle's diameter is min(w, h) (w/h
            default to 160; give one and the other matches it). Overlapping
            circles blend into one field, so the result does not depend on
            their z order among themselves; like `shape` it starts at z -1,
            behind graph nodes.
          - reference: {"target_kind": "session", "target": "8244-1742-3391-0057",
            "label": "Programme overview"} — a navigational tile pointing at
            another session, an external page or supporting material in the
            graph. `target_kind` is one of "session" (a session id — find
            candidates with `search_reference_target_sessions`), "url" (an
            http/https page) or "resource" (a graph node id). BOTH
            `target_kind` and `target` are required on a create. Optional
            `label` (shown on the tile; falls back to the target itself),
            `icon` (a name from the annotation icon set) and `preview`, a
            text-only object limited to {"title", "description", "site"}.
            A "url" target must be an http or https URL with a host:
            `javascript:`, `data:`, `file:`, `vbscript:` and every other
            scheme are refused as `invalid_content`, because the target is
            rendered into a link a viewer activates. A reference is
            annotation state — it is never written to the main graph, and a
            "resource" reference names a node it neither creates nor owns.
            Box defaults to 220x72.

        `locked=True` combined with an attached/anchored binding (an
        attachable type's `attachment`, or a `line`'s `start`/`end`
        attachment) never stores both together — the binding is dropped in
        the same write, the same rule `set_annotation_lock` enforces when
        locking an already-stored annotation (dec-annotation-lock-semantics
        point 2; see docs/ANNOTATION_CONTRACT.md's "Locking and bindings").
        This applies to a fresh create and to an upsert-replace alike,
        including replacing an existing unlocked, attached annotation with
        `locked=True` and the binding either resent verbatim in `content` or
        left out of `content` entirely — the previously stored binding is
        looked up and dropped either way, not only a resent one.

        `text` and `shape` also read typography out of `style` (not
        `content`): `style.fontSize` (px), `style.font` (one of the curated
        family names GENERIC_FONT_FAMILIES in
        packages/ui-graph-canvas/src/utils/annotations.js lists — currently
        "serif", "monospace", "cursive"; omit for the app's own default font),
        and `style.textAlign` (one of the nine box positions "top-left"
        through "bottom-right", e.g. {"style": {"fontSize": 20, "font":
        "serif", "textAlign": "middle-center"}}). All three are optional and
        each falls back independently to what the canvas already rendered
        before this existed, so omitting them changes nothing.

        `shape` reads its fill and border out of `style` too —
        `style.fill`/`style.border`, each either a CSS colour string or the
        literal string "transparent" (independent of each other, e.g.
        {"style": {"fill": "transparent", "border": "#94a3b8"}} for a
        transparent-bodied box with a coloured outline — what the retired
        `frame` type used to be, before it was folded into `shape`). Omitting
        either leaves it at its default (a solid grey fill, no border), the
        same look a plain `shape` always had.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            type: One of
                text/label/line/shape/icon/vote_dot/freehand/heatmap/reference
                ("arrow" accepted as an alias for "line"; "image" is
                rejected — use create_image_annotation).
            x: Model-space x of the annotation's anchor/top-left corner.
            y: Model-space y of the annotation's anchor/top-left corner.
            w: Optional width in model-space px. No default for most types
                (shape usually needs one, line/icon usually don't); a
                `heatmap` defaults to 160, and given only one of w/h the
                other matches it. A `reference` defaults to 220 wide and 72
                tall, each side independently, so giving only one keeps the
                other's default.
            h: Optional height in model-space px (same heatmap/reference
                rules as w).
            rotation: Optional rotation in degrees.
            content: Optional type-specific payload fields (see above).
            style: Optional style dict (color/opacity; for
                text/shape also fontSize/font/textAlign, and for shape also
                fill/border — see above).
            z: Optional layer order (higher draws on top). Defaults to 0 for
                every type except `shape` and `heatmap`, which default to -1
                so a freshly created one starts one layer behind the rest — the
                semantic default described in docs/ANNOTATION_CONTRACT.md's
                "Layer order" section. Applies only when creating (or
                upsert-replacing without resending `z`); pass an explicit
                value to override it.
            locked: Whether the annotation starts locked against edits.
            annotation_id: Stable id to create or replace. Omit to let the
                server assign one.
            expected_revision: If given, the write is rejected unless it
                equals the session's current `revision` (optimistic
                concurrency). Read it from `list_annotations` first. Omit
                for last-write-wins.

        Returns:
            Dict with success, the created/replaced annotation (same shape
            as `list_annotations`), and the new revision. Retryable errors:
            revision_conflict, lease_conflict, busy, rate_limited; change the request for
            invalid_type, invalid_content, wrong_type, or too_large.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "create_annotation")
        if denied:
            return denied
        normalized_type = normalize_generic_type(type)
        if normalized_type is None:
            return {
                "success": False,
                "error": "invalid_type",
                "message": (
                    "type must be one of "
                    f"{sorted(GENERIC_ANNOTATION_TYPES - {IMAGE_TYPE})} "
                    "('arrow' accepted as an alias for 'line'); use "
                    "create_sticky_note for notes, create_group_annotation for "
                    "groups, and create_image_annotation for images."
                ),
            }
        if normalized_type == IMAGE_TYPE:
            return {
                "success": False,
                "error": "invalid_type",
                "message": (
                    "image annotations are created with create_image_annotation, "
                    "which ingests the picture server-side (format validation, "
                    "downscale, embed) — this tool would otherwise store an "
                    "unvalidated image reference. Every other operation "
                    "(update/move/reorder/lock/duplicate/delete) works on an "
                    "image annotation through the generic tools."
                ),
            }
        existing_annotation = None
        if annotation_id is not None:
            session = session_manager.get_session(session_id)
            if session is not None:
                existing_annotation = _find_any_annotation(session, annotation_id)
                if existing_annotation is not None:
                    if not is_generic_annotation(existing_annotation):
                        return {
                            "success": False,
                            "error": "wrong_type",
                            "message": (
                                f"Annotation id {annotation_id!r} already exists as "
                                "a note or group; create_annotation only creates or "
                                "replaces the generic types it manages."
                            ),
                        }
                    existing_type = annotation_type_of(existing_annotation)
                    if existing_type != normalized_type:
                        return {
                            "success": False,
                            "error": "wrong_type",
                            "message": (
                                f"Annotation id {annotation_id!r} already exists as "
                                f"type {existing_type!r}; create_annotation will not "
                                "silently convert it to a different type. Delete it "
                                "first or use a new annotation_id."
                            ),
                        }
        # A fresh heat-map circle gets its default intensity stored, so a
        # later `list_annotations` reports the level the canvas draws. Only
        # on a fresh create: an upsert-replace that omits it keeps the stored
        # intensity under the store's shallow merge.
        if (
            normalized_type == HEATMAP_TYPE
            and existing_annotation is None
            and (content is None or isinstance(content, dict))
            and "intensity" not in (content or {})
        ):
            content = {**(content or {}), "intensity": HEATMAP_DEFAULT_INTENSITY}
        # A `reference` is the first generic type whose content is REQUIRED, so it
        # is the first to reach this with nothing to validate: `_apply_content`
        # early-returns on a falsy `content`, so a create with `content` omitted
        # or `{}` used to pass the builders untouched and be refused by the
        # store instead — correctly, but as a bare op error rather than the
        # `invalid_content` this tool documents (round 2 of the review loop).
        # Only for a FRESH create: an upsert that re-sends a subset of the
        # payload keeps the stored rest under the store's shallow merge, so
        # demanding a complete one there would break a legitimate edit.
        if normalized_type == REFERENCE_TYPE and existing_annotation is None:
            reference_error = reference_content_error(
                content or {}, require_complete=True
            )
            if reference_error:
                return {
                    "success": False,
                    "error": "invalid_content",
                    "message": reference_error,
                }

        try:
            annotation = build_annotation(
                type=normalized_type,
                x=x,
                y=y,
                w=w,
                h=h,
                rotation=rotation,
                content=content,
                style=style,
                z=z,
                locked=locked,
                annotation_id=annotation_id,
                existing=existing_annotation,
            )
        except ValueError as exc:
            return {"success": False, "error": "invalid_content", "message": str(exc)}
        # dec-annotation-lock-semantics point 2: a fresh create or an
        # upsert-replace (annotation_id matching an existing annotation) that
        # sets locked=True must not store a binding alongside it either —
        # session_manager.upsert_annotation's actual write
        # (session_store.py's `existing.update(annotation)`) is a shallow
        # per-key merge onto the previously stored record, not a full
        # replace, so any binding field this call's `content` omits survives
        # untouched from the old stored annotation. Detecting the binding to
        # drop on `annotation` alone (the freshly built dict) is therefore
        # only correct for a fresh create, where there is no prior stored
        # state — a caller flipping `locked` to True on an existing
        # attached annotation while omitting `content` (the natural
        # "just lock it" call) would otherwise leave the old binding in
        # place under the shallow merge, reproducing the bypass this whole
        # rule exists to prevent. For an upsert-replace we instead detect
        # against a merged view — the existing stored annotation overlaid by
        # whatever this call is about to write — so an omitted binding field
        # falls back to the stored value instead of reading as absent, and
        # any field this call does supply still takes precedence.
        if annotation.get("locked"):
            if existing_annotation is not None:
                merged_view = dict(existing_annotation)
                merged_view.update(annotation)
                annotation.update(_lock_detach_content(merged_view))
            else:
                annotation.update(_lock_detach_content(annotation))
        try:
            result = session_manager.upsert_annotation(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                annotation,
                expected_revision=expected_revision,
                rate_limit_label="create_annotation",
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read "
                    "list_annotations and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except LeaseConflict as exc:
            return {
                "success": False,
                "error": "lease_conflict",
                "message": str(exc),
                "annotation_id": exc.annotation_id,
                "held_by": exc.held_by,
            }
        except AnnotationRecentlyDeleted:
            return {
                "success": False,
                "error": "annotation_recently_deleted",
                "message": (
                    f"Annotation id {annotation_id!r} was just deleted by another "
                    "collaborator; retry with a different id."
                ),
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except ImageBudgetExceeded as exc:
            return {"success": False, "error": "too_large", "message": str(exc)}
        except OpBatchTooLarge:
            return {
                "success": False,
                "error": "too_large",
                "message": "Annotation payload too large for one write.",
            }
        except SessionNotFound:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session_id": session_id,
            "annotation": project_annotation(result["annotation"]),
            "revision": result["revision"],
        }

    @register_tool
    def create_image_annotation(
        session_id: str,
        x: float,
        y: float,
        image_data: Optional[str] = None,
        image_url: Optional[str] = None,
        w: Optional[float] = None,
        h: Optional[float] = None,
        rotation: Optional[float] = None,
        alt: str = "",
        style: Optional[Dict[str, Any]] = None,
        z: Optional[float] = None,
        locked: bool = False,
        annotation_id: Optional[str] = None,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Create an `image` annotation by embedding an image, or replace one by id.

        Ingests the image server-side and stores the result as an embedded
        data URI — never a remote link — so the annotation still renders if
        the source later disappears. Give exactly one of `image_data` (a
        `data:image/...;base64,...` string, or bare base64) or `image_url`
        (an http(s) URL fetched once, server-side). Only PNG, JPEG and WebP
        are accepted, validated from the decoded bytes rather than a
        declared content-type; the image is downscaled to a longest side of
        2560px if needed and re-encoded as WebP, preserving PNG/WebP
        transparency.

        The MCP transport refuses request bodies over 4 MiB, so inline
        `image_data` fits a source image of roughly 3 MiB at most once
        base64-encoded; pass `image_url` for a larger image (still subject to
        the ingest limits).

        This is a separate tool from `create_annotation` because an embedded
        image is orders of magnitude larger than the generic op-batch cap
        that tool's writes share (see its docstring) — this tool enforces
        its own, larger, image-specific budgets instead: a per-image cap
        after optimization, a per-session cap on total embedded image bytes,
        and a cap on the full session document size. Once created, an image
        annotation is an ordinary generic annotation: `update_annotation`,
        `delete_annotation`, `reorder_annotation` and `set_annotation_lock`
        all act on it like any other type (moving, resizing, rotating,
        relayering and locking touch only the envelope, not the embedded
        bytes). `duplicate_annotation` works too, except on an annotation
        whose stored URL is not an embedded one — a copy lands on a new id,
        so it counts as a new reference to unvalidated content and is
        refused. Replacing the *picture* means calling this tool
        again with the same `annotation_id`; `create_annotation` and
        `update_annotation` cannot set image content, so no path stores a
        picture that has not been ingested here.

        Coordinates are model space (zoom/pan independent, pixels at zoom 1,
        `x`/`y` = top-left), the same space `list_annotations` reports.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            x: Model-space x of the image's top-left corner.
            y: Model-space y of the image's top-left corner.
            image_data: The image's bytes, as a `data:` URL or bare base64.
                Give this or `image_url`, not both.
            image_url: An http(s) URL to fetch the image from, server-side,
                exactly once. Give this or `image_data`, not both.
            w: Optional width in model-space px. Defaults to the image's
                (possibly downscaled) pixel width.
            h: Optional height in model-space px. Defaults to the image's
                (possibly downscaled) pixel height.
            rotation: Optional rotation in degrees.
            alt: Optional alt text for the image.
            style: Optional style dict (opacity, border, ...).
            z: Optional layer order (higher draws on top). Defaults to 0.
            locked: Whether the annotation starts locked against edits.
            annotation_id: Stable id to create or replace. Omit to let the
                server assign one.
            expected_revision: If given, the write is rejected unless it
                equals the session's current `revision` (optimistic
                concurrency). Read it from `list_annotations` first. Omit
                for last-write-wins.

        Returns:
            Dict with success, the created/replaced annotation (same shape
            as `list_annotations`), and the new revision. Retryable errors:
            revision_conflict, lease_conflict, busy, rate_limited; change the request for
            invalid_source, invalid_image, unsupported_type, fetch_failed,
            invalid_content, wrong_type or too_large.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "create_image_annotation")
        if denied:
            return denied
        if bool(image_data) == bool(image_url):
            return {
                "success": False,
                "error": "invalid_source",
                "message": "Give exactly one of image_data or image_url.",
            }

        if annotation_id is not None:
            session = session_manager.get_session(session_id)
            if session is not None:
                existing_annotation = _find_any_annotation(session, annotation_id)
                if existing_annotation is not None:
                    if not is_generic_annotation(existing_annotation):
                        return {
                            "success": False,
                            "error": "wrong_type",
                            "message": (
                                f"Annotation id {annotation_id!r} already exists as "
                                "a note or group; create_image_annotation only "
                                "creates or replaces image annotations."
                            ),
                        }
                    existing_type = annotation_type_of(existing_annotation)
                    if existing_type != "image":
                        return {
                            "success": False,
                            "error": "wrong_type",
                            "message": (
                                f"Annotation id {annotation_id!r} already exists as "
                                f"type {existing_type!r}; create_image_annotation "
                                "will not silently convert it to image. Delete it "
                                "first or use a new annotation_id."
                            ),
                        }

        try:
            raw = (
                fetch_image_bytes(image_url)
                if image_url is not None
                else decode_image_data(image_data)
            )
        except SourceImageTooLarge as exc:
            return {"success": False, "error": "too_large", "message": str(exc)}
        except ImageFetchError as exc:
            return {"success": False, "error": "fetch_failed", "message": str(exc)}
        except InvalidImageData as exc:
            return {"success": False, "error": "invalid_image", "message": str(exc)}

        try:
            optimized = optimize_image(raw)
        except UnsupportedImageType as exc:
            return {"success": False, "error": "unsupported_type", "message": str(exc)}
        except OptimizedImageTooLarge as exc:
            return {"success": False, "error": "too_large", "message": str(exc)}
        except InvalidImageData as exc:
            return {"success": False, "error": "invalid_image", "message": str(exc)}

        content = {
            "image": {
                "url": optimized.data_url,
                "width": optimized.width,
                "height": optimized.height,
            },
            "alt": alt or "",
        }
        try:
            annotation = build_annotation(
                type="image",
                x=x,
                y=y,
                w=w if w is not None else optimized.width,
                h=h if h is not None else optimized.height,
                rotation=rotation,
                content=content,
                style=style,
                z=z,
                locked=locked,
                annotation_id=annotation_id,
            )
        except ValueError as exc:
            return {"success": False, "error": "invalid_content", "message": str(exc)}

        try:
            result = session_manager.upsert_image_annotation(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                annotation,
                optimized_image_bytes=len(optimized.data),
                expected_revision=expected_revision,
                rate_limit_label="create_image_annotation",
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read "
                    "list_annotations and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except LeaseConflict as exc:
            return {
                "success": False,
                "error": "lease_conflict",
                "message": str(exc),
                "annotation_id": exc.annotation_id,
                "held_by": exc.held_by,
            }
        except AnnotationRecentlyDeleted:
            return {
                "success": False,
                "error": "annotation_recently_deleted",
                "message": (
                    f"Annotation id {annotation_id!r} was just deleted by another "
                    "collaborator; retry with a different id."
                ),
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except ImageBudgetExceeded as exc:
            return {"success": False, "error": "too_large", "message": str(exc)}
        except SessionNotFound:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        except OpError as exc:
            # A same-id collision with a different type slipped past the
            # pre-check above (a concurrent write landed in the window between
            # that read and this write — the pre-check is a fast-path UX
            # nicety, not the enforcement point); SessionStore.apply_state_op
            # is the actual authority and raises OpError here instead of
            # silently retyping the annotation. Same race, same handling, as
            # the REST endpoint's ingest_session_image.
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session_id": session_id,
            "annotation": project_annotation(result["annotation"]),
            "revision": result["revision"],
        }

    @register_tool
    def update_annotation(
        session_id: str,
        annotation_id: str,
        x: Optional[float] = None,
        y: Optional[float] = None,
        w: Optional[float] = None,
        h: Optional[float] = None,
        rotation: Optional[float] = None,
        content: Optional[Dict[str, Any]] = None,
        style: Optional[Dict[str, Any]] = None,
        expected_revision: Optional[int] = None,
        base_version: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Update an annotation's content, style, and/or geometry.

        A partial update: only the arguments given change, everything else
        on the annotation is left as-is. Position/size are model space,
        matching `list_annotations`. Only acts on the generic types
        `create_annotation` manages (not `note`/`group` — see its tool
        docstring); layer order and lock state have their own tools
        (`reorder_annotation`, `set_annotation_lock`).

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            annotation_id: The annotation's stable id, from `list_annotations`
                or a prior `create_annotation` result.
            x: New model-space x of the anchor/top-left corner, if moving it.
            y: New model-space y of the anchor/top-left corner, if moving it.
            w: New width in model-space px, if resizing it.
            h: New height in model-space px, if resizing it.
            rotation: New rotation in degrees, if changing it.
            content: Type-specific payload fields to overwrite (see
                `create_annotation`'s docstring for the shape per type).
                `image` is rejected here: an image annotation's picture is
                replaced by calling `create_image_annotation` again with the
                same annotation_id, so the new bytes go through ingest.
                For a `reference` this is a genuine partial update — send
                just `{"label": "..."}` to rename one, or just
                `{"target": "https://..."}` to repoint it, and the fields you
                leave out keep their stored values. Repointing is still held
                to the scheme rule: a `target` sent for a reference whose
                stored `target_kind` is "url" must be an http/https URL with
                a host, and switching kind and target together (e.g.
                `{"target_kind": "url", "target": "https://..."}`) is judged
                on the kind in the same write.
            style: New style dict, if changing it (replaces the whole dict —
                for text/shape this includes fontSize/font/textAlign, so
                changing only one of them still means resending every style
                field you want kept, per create_annotation's docstring).
            expected_revision: If given, the write is rejected unless it
                equals the session's current `revision` (optimistic
                concurrency). Read it from `list_annotations` first. Omit
                for last-write-wins.
            base_version: If given, the write is rejected with a
                field_conflict — rather than silently overwriting — when one
                of the fields you are changing here (x/y/w/h/rotation →
                geometry, content, style) was itself changed by someone else
                since this version. Unlike expected_revision this does not
                reject on an unrelated change elsewhere in the session or to
                a different field of this same annotation. Read it from this
                annotation's `version` in `list_annotations`/a prior write's
                result. Omit for the pre-existing unconditional-merge
                behaviour.

        Returns:
            Dict with success, the updated annotation, and the new revision.
            Retryable errors: revision_conflict, lease_conflict, busy, rate_limited; change
            the request for not_found, invalid_content, no_fields_to_update,
            or field_conflict (re-read list_annotations and retry with the
            fields that are still yours to set, at the new version).
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "update_annotation")
        if denied:
            return denied
        if all(v is None for v in (x, y, w, h, rotation, content, style)):
            return {
                "success": False,
                "error": "no_fields_to_update",
                "message": "Give at least one of x/y/w/h/rotation/content/style.",
            }
        if isinstance(content, dict) and "image" in content:
            return {
                "success": False,
                "error": "invalid_content",
                "message": (
                    "an image annotation's picture is replaced with "
                    "create_image_annotation (same annotation_id), which ingests "
                    "the new picture server-side; this tool cannot set "
                    "content.image directly. Alt text and every other field are "
                    "editable here."
                ),
            }
        session = session_manager.get_session(session_id)
        if session is None:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        existing = _find_generic_annotation(session, annotation_id)
        if existing is None:
            return {
                "success": False,
                "error": "not_found",
                "message": f"No annotation with id {annotation_id!r} in this session.",
            }
        try:
            patch = build_annotation_patch(
                existing,
                x=x,
                y=y,
                w=w,
                h=h,
                rotation=rotation,
                content=content,
                style=style,
            )
        except ValueError as exc:
            return {"success": False, "error": "invalid_content", "message": str(exc)}
        try:
            result = session_manager.update_annotation(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                patch,
                expected_revision=expected_revision,
                base_version=base_version,
                rate_limit_label="update_annotation",
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read "
                    "list_annotations and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except AnnotationFieldConflict as exc:
            return {
                "success": False,
                "error": "field_conflict",
                "message": str(exc),
                "conflicting_fields": exc.conflicts,
                "server_version": exc.server_version,
                "annotation": project_annotation(exc.server_annotation),
            }
        except LeaseConflict as exc:
            return {
                "success": False,
                "error": "lease_conflict",
                "message": str(exc),
                "annotation_id": exc.annotation_id,
                "held_by": exc.held_by,
            }
        except AnnotationNotFound:
            return {
                "success": False,
                "error": "not_found",
                "message": f"No annotation with id {annotation_id!r} in this session.",
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except OpBatchTooLarge:
            return {
                "success": False,
                "error": "too_large",
                "message": "Annotation payload too large for one write.",
            }
        except SessionNotFound:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session_id": session_id,
            "annotation": project_annotation(result["annotation"]),
            "revision": result["revision"],
        }

    @register_tool
    def reorder_annotation(
        session_id: str,
        annotation_id: str,
        z: float,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Change an annotation's layer order (`z`; higher draws on top).

        Only acts on the generic types `create_annotation` manages (not
        `note`/`group`).

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            annotation_id: The annotation's stable id.
            z: The new layer order value.
            expected_revision: If given, the write is rejected unless it
                equals the session's current `revision`. Omit for
                last-write-wins.

        Returns:
            Dict with success, the updated annotation, and the new revision.
            Retryable errors: revision_conflict, lease_conflict, busy, rate_limited; change
            the request for not_found.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "reorder_annotation")
        if denied:
            return denied
        session = session_manager.get_session(session_id)
        if session is None:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        existing = _find_generic_annotation(session, annotation_id)
        if existing is None:
            return {
                "success": False,
                "error": "not_found",
                "message": f"No annotation with id {annotation_id!r} in this session.",
            }
        patch = build_annotation_patch(existing, z=z)
        try:
            result = session_manager.update_annotation(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                patch,
                expected_revision=expected_revision,
                rate_limit_label="reorder_annotation",
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read "
                    "list_annotations and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except LeaseConflict as exc:
            return {
                "success": False,
                "error": "lease_conflict",
                "message": str(exc),
                "annotation_id": exc.annotation_id,
                "held_by": exc.held_by,
            }
        except AnnotationNotFound:
            return {
                "success": False,
                "error": "not_found",
                "message": f"No annotation with id {annotation_id!r} in this session.",
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except OpBatchTooLarge:
            return {
                "success": False,
                "error": "too_large",
                "message": "Annotation payload too large for one write.",
            }
        except SessionNotFound:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session_id": session_id,
            "annotation": project_annotation(result["annotation"]),
            "revision": result["revision"],
        }

    @register_tool
    def set_annotation_lock(
        session_id: str,
        annotation_id: str,
        locked: bool,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Lock or unlock an annotation against edits (`locked=True`/`False`).

        This is the canvas UI's own edit-lock convention, not a
        server-enforced permission: `update_annotation`/`reorder_annotation`/
        `delete_annotation` do not check the flag themselves, so an agent can
        still edit or unlock a locked annotation deliberately. Only acts on
        the generic types `create_annotation` manages (not `note`/`group`).

        Locking freezes ALL geometry change, including a binding's own
        follow behaviour — so locking an attached (`text`/`label`/`icon`)
        or anchored (`line`) annotation drops that binding in the
        same write: its current, already-resolved position is kept, but the
        attachment/anchor reference itself is cleared. Unlocking does not
        restore it; re-attach manually if that is what you want.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            annotation_id: The annotation's stable id.
            locked: True to lock, False to unlock.
            expected_revision: If given, the write is rejected unless it
                equals the session's current `revision`. Omit for
                last-write-wins.

        Returns:
            Dict with success, the updated annotation, and the new revision.
            Retryable errors: revision_conflict, lease_conflict, busy, rate_limited; change
            the request for not_found.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "set_annotation_lock")
        if denied:
            return denied
        session = session_manager.get_session(session_id)
        if session is None:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        existing = _find_generic_annotation(session, annotation_id)
        if existing is None:
            return {
                "success": False,
                "error": "not_found",
                "message": f"No annotation with id {annotation_id!r} in this session.",
            }
        # Locking drops an attached/anchored annotation's binding in the same
        # write (dec-annotation-lock-semantics point 2) — unlocking does not
        # bring it back, per that decision.
        detach_content = _lock_detach_content(existing) if locked else None
        patch = build_annotation_patch(existing, locked=locked, content=detach_content)
        try:
            result = session_manager.update_annotation(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                patch,
                expected_revision=expected_revision,
                rate_limit_label="set_annotation_lock",
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read "
                    "list_annotations and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except LeaseConflict as exc:
            return {
                "success": False,
                "error": "lease_conflict",
                "message": str(exc),
                "annotation_id": exc.annotation_id,
                "held_by": exc.held_by,
            }
        except AnnotationNotFound:
            return {
                "success": False,
                "error": "not_found",
                "message": f"No annotation with id {annotation_id!r} in this session.",
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except OpBatchTooLarge:
            return {
                "success": False,
                "error": "too_large",
                "message": "Annotation payload too large for one write.",
            }
        except SessionNotFound:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session_id": session_id,
            "annotation": project_annotation(result["annotation"]),
            "revision": result["revision"],
        }

    @register_tool
    def duplicate_annotation(
        session_id: str,
        annotation_id: str,
        new_annotation_id: Optional[str] = None,
        dx: float = 0,
        dy: float = 0,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Duplicate an annotation at an optional offset.

        Copies every field of the existing annotation — including its
        type-specific content and style — onto a new id, so the caller does
        not need to know the type's payload shape to duplicate it (mirrors
        the canvas's `duplicate` operation, docs/ANNOTATION_CONTRACT.md).
        Only acts on the generic types `create_annotation` manages (not
        `note`/`group`).

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            annotation_id: The stable id of the annotation to duplicate.
            new_annotation_id: Stable id for the copy. Omit to let the
                server assign one. Rejected if it already names another
                annotation.
            dx: Model-space x offset applied to the copy. Default 0.
            dy: Model-space y offset applied to the copy. Default 0.
            expected_revision: If given, the write is rejected unless it
                equals the session's current `revision`. Omit for
                last-write-wins.

        Returns:
            Dict with success, the new annotation, and the new revision.
            Retryable errors: revision_conflict, lease_conflict, busy, rate_limited; change
            the request for not_found or id_exists.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "duplicate_annotation")
        if denied:
            return denied
        session = session_manager.get_session(session_id)
        if session is None:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        existing = _find_generic_annotation(session, annotation_id)
        if existing is None:
            return {
                "success": False,
                "error": "not_found",
                "message": f"No annotation with id {annotation_id!r} in this session's generic annotation set.",
            }
        if new_annotation_id is not None:
            collision = _find_any_annotation(session, new_annotation_id)
            if collision is not None:
                return {
                    "success": False,
                    "error": "id_exists",
                    "message": (
                        f"Annotation id {new_annotation_id!r} already exists; "
                        "choose a different new_annotation_id or omit it to let "
                        "the server assign one."
                    ),
                }
        copy = dict(existing)
        for key in ("id", "created_at", "updated_at", "created_by", "updated_by"):
            copy.pop(key, None)
        geometry = dict(copy.get("geometry") or {})
        geometry["x"] = geometry.get("x", 0) + dx
        geometry["y"] = geometry.get("y", 0) + dy
        copy["geometry"] = geometry
        position = dict(
            copy.get("position")
            or {"x": geometry.get("x", 0), "y": geometry.get("y", 0)}
        )
        position["x"] = position.get("x", 0) + dx
        position["y"] = position.get("y", 0) + dy
        copy["position"] = position
        copy.update(translate_line_endpoints(existing, dx, dy))
        copy.update(translate_freehand_points(existing, dx, dy))
        if new_annotation_id is not None:
            copy["id"] = new_annotation_id
        try:
            result = session_manager.upsert_annotation(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                copy,
                expected_revision=expected_revision,
                rate_limit_label="duplicate_annotation",
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read "
                    "list_annotations and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except LeaseConflict as exc:
            return {
                "success": False,
                "error": "lease_conflict",
                "message": str(exc),
                "annotation_id": exc.annotation_id,
                "held_by": exc.held_by,
            }
        except AnnotationRecentlyDeleted:
            return {
                "success": False,
                "error": "annotation_recently_deleted",
                "message": (
                    f"Annotation id {new_annotation_id!r} was just deleted by "
                    "another collaborator; retry with a different id."
                ),
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except ImageBudgetExceeded as exc:
            return {"success": False, "error": "too_large", "message": str(exc)}
        except OpBatchTooLarge:
            return {
                "success": False,
                "error": "too_large",
                "message": "Annotation payload too large for one write.",
            }
        except SessionNotFound:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session_id": session_id,
            "annotation": project_annotation(result["annotation"]),
            "revision": result["revision"],
        }

    @register_tool
    def delete_annotation(
        session_id: str,
        annotation_id: str,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Delete an annotation by its stable id.

        Only acts on the generic types `create_annotation` manages (not
        `note`/`group` — use `delete_sticky_note` for notes and
        `delete_group_annotation` for group boxes).

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            annotation_id: The annotation's stable id.
            expected_revision: If given, the write is rejected unless it
                equals the session's current `revision`. Omit for
                last-write-wins.

        Returns:
            Dict with success, deleted annotation_id, and the new revision.
            Retryable errors: revision_conflict, lease_conflict, busy, rate_limited; change
            the request for not_found.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "delete_annotation")
        if denied:
            return denied
        session = session_manager.get_session(session_id)
        if session is None:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        if _find_generic_annotation(session, annotation_id) is None:
            return {
                "success": False,
                "error": "not_found",
                "message": f"No annotation with id {annotation_id!r} in this session.",
            }
        try:
            result = session_manager.delete_annotation(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                annotation_id,
                expected_revision=expected_revision,
                rate_limit_label="delete_annotation",
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read "
                    "list_annotations and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except LeaseConflict as exc:
            return {
                "success": False,
                "error": "lease_conflict",
                "message": str(exc),
                "annotation_id": exc.annotation_id,
                "held_by": exc.held_by,
            }
        except AnnotationNotFound:
            return {
                "success": False,
                "error": "not_found",
                "message": f"No annotation with id {annotation_id!r} in this session.",
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except SessionNotFound:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session_id": session_id,
            "annotation_id": annotation_id,
            "revision": result["revision"],
        }

    @register_tool
    def create_group_annotation(
        session_id: str,
        x: float,
        y: float,
        w: Optional[float] = None,
        h: Optional[float] = None,
        label: str = "",
        description: str = "",
        color: Optional[str] = None,
        text_color: Optional[str] = None,
        member_node_ids: Optional[List[str]] = None,
        z: Optional[float] = None,
        locked: bool = False,
        annotation_id: Optional[str] = None,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Create a `group` (node-membership box) annotation, or replace one by id.

        A group is a visual box that tracks a set of graph node ids
        (`member_node_ids`) — not attachment, and not a canonical graph
        relationship (docs/ANNOTATION_CONTRACT.md's "Attachment and detach
        behavior"). Use `update_group_members` to add or remove members after
        creation.

        Coordinates are model space (zoom/pan independent, pixels at zoom 1,
        `x`/`y` = top-left), the same space `list_annotations` and
        `get_visualization_layout` report. A node the group adopts stays
        where it is: lay the nodes out first, then draw the box around them.
        Every layout tool keeps reporting and taking a member's position in
        absolute model space. Moving an existing group (an upsert with a new
        `x`/`y`) carries its members along, as dragging it on the canvas
        does. Pass `annotation_id` to replace an existing group by its stable id (an
        upsert — idempotent for a retried call with the same id); replacing
        an id that already holds a different annotation type is refused
        rather than silently converted. Omit `annotation_id` to have the
        server mint one, returned in the result.

        Unlike the other fields, omitting `member_node_ids` on an upsert
        leaves the group's current membership untouched rather than clearing
        it — resending a group's label or color should not also have to
        resend every member id, and doing so would fight
        `update_group_members`'s own writes. Pass an explicit list
        (including `[]`) to set membership from this call instead.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            x: Model-space x of the group box's top-left corner.
            y: Model-space y of the group box's top-left corner.
            w: Optional width in model-space px (default 320).
            h: Optional height in model-space px (default 200).
            label: Optional group label shown on the box.
            description: Optional longer description.
            color: Optional box color (any CSS color the canvas accepts).
            text_color: Optional label text color (any CSS color). Pass ""
                for automatic — dark or white, whichever contrasts more with
                `color`. Omit to keep the current value on an upsert.
            member_node_ids: Optional list of graph node ids to start the
                group with. Omit to leave current membership alone on an
                upsert, or create an empty group. Use `update_group_members`
                afterward for ongoing add/remove.
            z: Optional layer order. Defaults to 0. Determines paint order
                relative to OTHER groups only (higher z paints on top of
                lower z among group backdrops) — it never affects a group's
                members, which always paint above every group backdrop
                regardless of z.
            locked: Whether the group starts locked against edits. The canvas
                honours it: a locked group refuses recolour, rename, resize,
                drag and delete, and offers only unlock, duplicate and save as
                template. A group's menu has no hide action at all, locked or
                not.
            annotation_id: Stable id to create or replace. Omit to let the
                server assign one.
            expected_revision: If given, the write is rejected unless it
                equals the session's current `revision` (optimistic
                concurrency). Read it from `list_annotations` first. Omit
                for last-write-wins.

        Returns:
            Dict with success, the created/replaced group (same projected
            shape as `list_annotations`, with `label`/`description`/`color`/
            `textColor`/`member_node_ids` under `content`; no `textColor`
            means automatic, same as ""), and the new revision.
            Retryable errors: revision_conflict, lease_conflict, busy, rate_limited; change
            the request for invalid_content, wrong_type, or too_large.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "create_group_annotation")
        if denied:
            return denied
        if annotation_id is not None:
            session = session_manager.get_session(session_id)
            if session is not None:
                existing_annotation = _find_any_annotation(session, annotation_id)
                if existing_annotation is not None and not is_group(
                    existing_annotation
                ):
                    return {
                        "success": False,
                        "error": "wrong_type",
                        "message": (
                            f"Annotation id {annotation_id!r} already exists as a "
                            "different annotation type; create_group_annotation "
                            "only creates or replaces groups."
                        ),
                    }
        try:
            annotation = build_group_annotation(
                x=x,
                y=y,
                w=w,
                h=h,
                label=label,
                description=description,
                color=color,
                text_color=text_color,
                member_node_ids=member_node_ids,
                z=z,
                locked=locked,
                annotation_id=annotation_id,
            )
        except ValueError as exc:
            return {"success": False, "error": "invalid_content", "message": str(exc)}
        try:
            result = session_manager.upsert_annotation(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                annotation,
                expected_revision=expected_revision,
                rate_limit_label="create_group_annotation",
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read "
                    "list_annotations and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except LeaseConflict as exc:
            return {
                "success": False,
                "error": "lease_conflict",
                "message": str(exc),
                "annotation_id": exc.annotation_id,
                "held_by": exc.held_by,
            }
        except AnnotationRecentlyDeleted:
            return {
                "success": False,
                "error": "annotation_recently_deleted",
                "message": (
                    f"Annotation id {annotation_id!r} was just deleted by another "
                    "collaborator; retry with a different id."
                ),
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except OpBatchTooLarge:
            return {
                "success": False,
                "error": "too_large",
                "message": "Group payload too large for one write.",
            }
        except SessionNotFound:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session_id": session_id,
            "group": project_annotation(result["annotation"]),
            "revision": result["revision"],
        }

    @register_tool
    def update_group_members(
        session_id: str,
        group_id: str,
        add_member_node_ids: Optional[List[str]] = None,
        remove_member_node_ids: Optional[List[str]] = None,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Add and/or remove graph node ids from an existing group's membership.

        Reads the group's current `member_node_ids`, applies the given
        additions and removals (dedupes; a duplicate add is a no-op, an id
        not present is dropped by a remove without error), and writes the
        result as one `group_membership_changed` op; an added or removed node
        stays where it is on the canvas — so the caller does not
        have to fetch the full current list first just to add or remove one
        id. Two calls issued back to back each compute their delta from the
        list the previous call actually wrote, so neither has to know the
        other's outcome in advance — but, like every other MCP annotation
        write, this is last-write-wins under a genuine race between two
        concurrent calls (no CRDT — see `session_manager.py`'s module
        docstring): pass `expected_revision` if you need the write rejected
        instead of silently applied over a concurrent change. This op has no
        undo entry (docs/ANNOTATION_CONTRACT.md's cross-type row, and
        `session_activity.UNDOABLE_OPS`'s docstring — membership changes are
        not currently undoable through `undo_last_action`, unlike most other
        annotation writes).

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            group_id: The group annotation's stable id (from
                `create_group_annotation` or `list_annotations`).
            add_member_node_ids: Optional list of graph node ids to add.
            remove_member_node_ids: Optional list of graph node ids to remove.
                At least one of `add_member_node_ids`/`remove_member_node_ids`
                is required.
            expected_revision: If given, the write is rejected unless it
                equals the session's current `revision` (optimistic
                concurrency). Read it from `list_annotations` first. Omit
                for last-write-wins.

        Returns:
            Dict with success, the group (same projected shape as
            `list_annotations`), the resulting `member_node_ids`, and the new
            revision. Retryable errors: revision_conflict, lease_conflict, busy, rate_limited;
            change the request for invalid_content, not_found, or too_large.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "update_group_members")
        if denied:
            return denied
        if add_member_node_ids is None and remove_member_node_ids is None:
            return {
                "success": False,
                "error": "no_fields_to_update",
                "message": (
                    "Provide add_member_node_ids and/or remove_member_node_ids."
                ),
            }
        for field_name, value in (
            ("add_member_node_ids", add_member_node_ids),
            ("remove_member_node_ids", remove_member_node_ids),
        ):
            if value is not None and (
                not isinstance(value, list)
                or not all(isinstance(v, str) for v in value)
            ):
                return {
                    "success": False,
                    "error": "invalid_content",
                    "message": f"{field_name} must be a list of strings",
                }
        session = session_manager.get_session(session_id)
        if session is None:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        existing = _find_any_annotation(session, group_id)
        if existing is None or not is_group(existing):
            return {
                "success": False,
                "error": "not_found",
                "message": f"No group annotation with id {group_id!r} in this session.",
            }
        current = [
            m for m in (existing.get("member_node_ids") or []) if isinstance(m, str)
        ]
        seen = set(current)
        for node_id in add_member_node_ids or []:
            if node_id not in seen:
                current.append(node_id)
                seen.add(node_id)
        if remove_member_node_ids:
            removing = set(remove_member_node_ids)
            current = [m for m in current if m not in removing]
        try:
            result = session_manager.set_group_members(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                group_id,
                current,
                expected_revision=expected_revision,
                rate_limit_label="update_group_members",
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read "
                    "list_annotations and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except LeaseConflict as exc:
            return {
                "success": False,
                "error": "lease_conflict",
                "message": str(exc),
                "annotation_id": exc.annotation_id,
                "held_by": exc.held_by,
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except OpBatchTooLarge:
            return {
                "success": False,
                "error": "too_large",
                "message": "Membership payload too large for one write.",
            }
        except SessionNotFound:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        updated = result.get("annotation")
        return {
            "success": True,
            "session_id": session_id,
            "group": project_annotation(updated) if updated else None,
            "member_node_ids": current,
            "revision": result["revision"],
        }

    @register_tool
    def delete_group_annotation(
        session_id: str,
        group_id: str,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Delete a `group` (node-membership box) annotation by its stable id.

        This removes only the group box itself; its members stay where they
        are on the canvas. `member_node_ids` names
        graph nodes by id, not annotations the group owns — the annotation
        model never writes graph nodes or edges
        (docs/ANNOTATION_CONTRACT.md's "Scope" and "Persistence" sections),
        so there is nothing else to cascade-delete. This matches the GUI's
        own group-delete behavior (`GroupNode.jsx`'s "Delete Group" action,
        `removeGroupKeepChildren`): it un-parents and keeps every member
        node, never deleting or hiding them, and only removes the group
        container. A membership change is not itself undoable through
        `undo_last_action` (`update_group_members`'s docstring), but
        deleting the group annotation is, like any other annotation type
        (`session_activity.UNDOABLE_OPS`).

        Only acts on `group`-typed annotations — a note or generic-type id
        is refused as `not_found`, matching `update_group_members`'s and
        `delete_annotation`'s cross-type boundary; use `delete_annotation`
        for generic types and `delete_sticky_note` for notes.

        Args:
            session_id: The session ID shown in the browser header (e.g. "8244-1742-0913-5527")
            group_id: The group annotation's stable id (from
                `create_group_annotation` or `list_annotations`).
            expected_revision: If given, the write is rejected unless it
                equals the session's current `revision`. Omit for
                last-write-wins.

        Returns:
            Dict with success, deleted group_id, and the new revision.
            Retryable errors: revision_conflict, lease_conflict, busy, rate_limited; change
            the request for not_found.
        """
        if session_manager is None:
            return {"success": False, "error": "Session manager not available"}
        if not is_valid_session_id(session_id):
            return {
                "success": False,
                "error": _INVALID_SESSION_ID_ERROR,
            }
        denied = _authorize_session(GRAPH_ACTION_MUTATE, "delete_group_annotation")
        if denied:
            return denied
        session = session_manager.get_session(session_id)
        if session is None:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        existing = _find_any_annotation(session, group_id)
        if existing is None or not is_group(existing):
            return {
                "success": False,
                "error": "not_found",
                "message": f"No group annotation with id {group_id!r} in this session.",
            }
        try:
            result = session_manager.delete_annotation(
                session_id,
                _MCP_LAYOUT_CLIENT_ID,
                group_id,
                expected_revision=expected_revision,
                rate_limit_label="delete_group_annotation",
            )
        except RevisionConflict as exc:
            return {
                "success": False,
                "error": "revision_conflict",
                "message": (
                    "The session changed since you read it; re-read "
                    "list_annotations and retry with the current revision."
                ),
                "expected_revision": exc.expected,
                "current_revision": exc.actual,
            }
        except LeaseConflict as exc:
            return {
                "success": False,
                "error": "lease_conflict",
                "message": str(exc),
                "annotation_id": exc.annotation_id,
                "held_by": exc.held_by,
            }
        except AnnotationNotFound:
            return {
                "success": False,
                "error": "not_found",
                "message": f"No group annotation with id {group_id!r} in this session.",
            }
        except LayoutBusy:
            return {
                "success": False,
                "error": "busy",
                "message": "Another change is being applied to this session; retry.",
            }
        except RateLimited:
            return {
                "success": False,
                "error": "rate_limited",
                "message": "Too many session writes; slow down and retry.",
            }
        except SessionNotFound:
            return {
                "success": False,
                "error": (
                    f"Session '{session_id}' not found. "
                    "This tool acts on a session's stored state, which exists "
                    "once create_visualization_session created it or a browser "
                    "made its first change to it."
                ),
            }
        except OpError as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "session_id": session_id,
            "group_id": group_id,
            "revision": result["revision"],
        }

    keep_result_wrapper(mcp)
    return tools_map


def _finite(value: Any) -> bool:
    """``Number.isFinite`` for a JSON value: a number, not a bool, and finite
    as a float (an integer too large for one reads as Infinity in the browser)."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _carries_membership(result: Dict[str, Any]) -> bool:
    """Whether applying *result* gives a session that holds nothing nodes.

    A clear or an empty replace changes nothing in a session never stored, so
    it does not materialise one.
    """
    action = result.get("action")
    return (action in _REPLACING_ACTIONS or action in _ADDITIVE_ACTIONS) and bool(
        result.get("nodes")
    )


def _push_to_session(
    session_registry,
    session_id: Optional[str],
    tool_name: str,
    result: Dict[str, Any],
    session_manager=None,
) -> Dict[str, Any]:
    """Push *result* to a browser session if *session_id* is set.

    When the result has nodes but no *action* the canvas knows (none, or a
    free-form one), it is pushed as "add_to_visualization" so external AI
    tools add to the canvas rather than silently replacing it.

    The command goes to the legacy single-consumer registry (current frontend)
    and, when a *session_manager* is supplied, is also broadcast to the new
    shared-session hub so every connected collaborator receives it (design 3.8).

    Returns a ``visualization_delivery`` report:

    - ``requested`` — whether a push was attempted at all.
    - ``delivered`` — a live consumer took the command: the legacy queue accepted
      it *and* something is draining that queue, or the hub published it with at
      least one connected client. Neither half suffices alone. A queue entry is
      not a reader: it outlives the browser that created it (nothing removes it
      when the SSE connection closes, and every push refreshes its TTL, so it is
      never reclaimed while being pushed to) and is also created with no browser
      involved, by ``mint_trigger_token`` and the session auto-add tools. The hub
      likewise accepts a publish on the session's *stored state* alone, so it can
      succeed with nobody listening.
    - ``status`` — ``"delivered"``, ``"not_delivered"``, ``"unknown"``, or
      ``"not_requested"`` when no session id was given. ``"unknown"`` means the
      command was published to the hub but its presence count could not be read,
      so its subscribers may well have received it: treat it as "not confirmed",
      not as a failure, and do not retry blindly.
    - ``live_consumers`` — consumers actually attached to the session: those
      draining the legacy queue plus the clients reporting presence on the op
      stream (the count ``connect_to_visualization_session`` returns). A queue
      entry with nothing draining it counts for nothing here.
    - ``warning`` — present only when undelivered, naming the state that made it
      so.

    Every push applies its node membership on the server before broadcasting
    (``SessionManager._apply_command_membership``), materialising a session
    a browser holds only client-side (a legacy registry entry), so browsers only render it and never
    send it back. A push whose membership cannot be applied (the session cannot
    be stored, or applying it raised) is sent to no browser and reported
    undelivered; one queued behind an in-flight batch reaches a legacy browser
    only after that apply succeeds. An
    undelivered push is not necessarily discarded: a legacy registry entry with
    nothing draining it keeps the command queued, and a browser that opens the
    session later may still apply it.
    ``delivered`` means a consumer was attached when the command was sent, not
    that the canvas has finished applying it.
    """
    if not session_id:
        return {"requested": False, "delivered": False, "status": "not_requested"}
    command_result = dict(result)
    action = command_result.get("action")
    if (
        action not in _REPLACING_ACTIONS
        and action not in _ADDITIVE_ACTIONS
        and command_result.get("nodes")
    ):
        # search_graph passes its action through unchecked, and browsers draw
        # any other node-carrying push as an add: the server applies it as one.
        command_result["action"] = "add_to_visualization"
    # A unique id lets the browser dedupe the legacy stream and the hub
    # broadcast delivering the same push during the handover between them
    # (design §8.1 R5) without mistaking a later, genuinely repeated command
    # for a duplicate of this one.
    command = {
        "type": "tool_result",
        "tool": tool_name,
        "result": command_result,
        "command_id": secrets.token_hex(8),
    }
    hub_published = False
    hub_clients = 0
    # The two hub calls fail independently and mean different things, so they are
    # tracked apart. Collapsing them loses the distinction between "nothing
    # reached the hub" and "the hub took it but we cannot see who was listening",
    # and the second of those must not be reported as a non-delivery.
    hub_publish_failed = False
    hub_presence_read = True
    membership_unapplied = False
    materialization_error = None
    legacy_withheld = False
    # A push carrying membership reaches a legacy browser only after the hub
    # applied it: legacy browsers render without writing membership back, so a
    # render ahead of a failed apply would show nodes the session never gains.
    legacy_gated = session_manager is not None and _carries_membership(command_result)
    legacy = {"sent": False, "enqueued": False, "consumers": 0}

    def _send_legacy() -> None:
        legacy["sent"] = True
        if not (
            session_registry
            and session_registry.is_valid_session_id(session_id)
            and not membership_unapplied
            and not legacy_withheld
        ):
            return
        legacy["enqueued"] = bool(
            session_registry.push_command_sync(session_id, command)
        )
        # A registry that cannot report its consumers cannot support a delivery
        # claim, so the verdict falls back to the hub rather than assuming a
        # reader that may not be there.
        counter = getattr(session_registry, "consumer_count", None)
        if callable(counter):
            legacy["consumers"] = max(0, int(counter(session_id)))

    def _send_legacy_after_apply() -> None:
        try:
            _send_legacy()
        except Exception:
            logger.exception("legacy push failed for session %s", session_id)

    def _withhold_legacy() -> None:
        # The owner instance queued the push and no event loop here can
        # follow its publish, so the gated legacy render never comes after it.
        nonlocal legacy_withheld
        legacy_withheld = True

    if session_manager is not None:
        membership_applied = False
        if (
            legacy_gated
            and session_registry
            and session_registry.is_valid_session_id(session_id)
            and session_registry.session_exists(session_id)
        ):
            try:
                # The server is the only writer of pushed membership, so a
                # session a browser holds but never stored is materialised here
                # rather than by whichever browser renders the push first.
                membership_applied = session_manager.materialize_command(
                    session_id, command
                )
            except (
                OSError,
                SessionLimitReached,
                OpBatchTooLarge,
                AnnotationLimitReached,
            ) as exc:
                materialization_error = (
                    "storage_error"
                    if isinstance(exc, OSError)
                    else "too_many_sessions"
                    if isinstance(exc, SessionLimitReached)
                    else "session_too_large"
                )
                membership_unapplied = True
            except Exception:
                # Retired id, session limit: no browser writes membership back,
                # so a legacy render alone would show nodes the session never
                # gains. The push goes nowhere rather than half-applied.
                membership_unapplied = True
        try:
            hub_clients = max(0, int(session_manager.connected_count(session_id)))
        except Exception:
            hub_clients = 0
            hub_presence_read = False
        if not membership_unapplied:
            try:
                if legacy_gated:
                    hub_published = bool(
                        session_manager.push_command(
                            session_id,
                            command,
                            on_published=_send_legacy_after_apply,
                            membership_applied=membership_applied,
                            on_withheld=_withhold_legacy,
                        )
                    )
                else:
                    hub_published = bool(
                        session_manager.push_command(session_id, command)
                    )
            except Exception:
                # Best-effort mirror to the hub; never break the legacy push path.
                hub_published = False
                hub_publish_failed = True
                # Applying the membership may be what failed (and rolled back),
                # so a gated push is not sent to a legacy browser either.
                legacy_withheld = legacy_gated and not legacy["sent"]
    if hub_published and legacy_gated and not legacy["sent"] and not legacy_withheld:
        # Queued behind an in-flight batch: the legacy send follows the apply.
        # Like the queued hub publish, acceptance stands in for delivery.
        legacy["enqueued"] = bool(
            session_registry and session_registry.is_valid_session_id(session_id)
        )
        counter = getattr(session_registry, "consumer_count", None)
        if legacy["enqueued"] and callable(counter):
            legacy["consumers"] = max(0, int(counter(session_id)))
    elif not legacy["sent"]:
        _send_legacy()
    legacy_enqueued = legacy["enqueued"]
    legacy_consumers = legacy["consumers"]
    # Each path needs both halves: a queue that took the command AND something
    # draining it, or a publish that happened AND a client on the op stream.
    delivered = (legacy_enqueued and legacy_consumers > 0) or (
        hub_published and hub_clients > 0
    )
    # Published to the hub, but the presence count was unreadable: its subscribers
    # did receive the command and only their number is unknown. Reporting that as
    # a non-delivery would deny a push that landed, so it is reported as unknown.
    outcome_unknown = not delivered and hub_published and not hub_presence_read
    if delivered:
        status = "delivered"
    elif outcome_unknown:
        status = "unknown"
    else:
        status = "not_delivered"
    delivery = {
        "requested": True,
        "delivered": delivered,
        "status": status,
        "live_consumers": legacy_consumers + hub_clients,
    }
    if not delivered:
        delivery["warning"] = (
            _MEMBERSHIP_UNAPPLIED_WARNING
            if membership_unapplied
            else _undelivered_push_warning(
                registry_configured=bool(session_registry),
                legacy_enqueued=legacy_enqueued,
                legacy_consumers=legacy_consumers,
                hub_configured=session_manager is not None,
                hub_publish_failed=hub_publish_failed,
                hub_presence_read=hub_presence_read,
                hub_published=hub_published,
                hub_clients=hub_clients,
                outcome_unknown=outcome_unknown,
                legacy_withheld=legacy_withheld,
            )
        )
    if materialization_error is not None:
        delivery["error_code"] = materialization_error
    return delivery
