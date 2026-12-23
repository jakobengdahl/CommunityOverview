"""MCP HTTP transport mounting for the api_host application.

Builds the dynamic MCP instructions from the loaded schema, wraps the MCPServer
SSE / Streamable-HTTP transports so browser requests are routed correctly, and
mounts them at ``/mcp``.
"""

import contextlib
import logging
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from mcp.server.transport_security import TransportSecuritySettings

from backend.config import config_loader
from backend.llm.language_policy import format_language_policy_for_prompt
from backend.llm.user_guidance import (
    format_arrange_guidance,
    format_coverage_guidance,
    format_existing_node_guidance,
    format_user_guidance,
    format_view_change_guidance,
)
from backend.runtime.authorization import use_request_authorization
from backend.runtime.session_context import current_session_id
from backend.service.tool_profiles import (
    OPENING_PROFILE_KEY,
    UNKNOWN_PROFILE_MESSAGE,
    UnknownToolProfile,
    requested_profile,
    tool_profile_middleware,
)

logger = logging.getLogger(__name__)


def build_mcp_instructions(
    skills_fallback: bool | None = None, default_write_mode: str | None = None
) -> str:
    """Build MCP instructions dynamically from the loaded schema configuration.

    ``default_write_mode`` is the write mode new sessions get here, when known.
    """
    if skills_fallback is None:
        skills_config = config_loader.get_skills_config().mcp
        skills_fallback = skills_config.enabled and skills_config.fallback
    schema = config_loader.get_schema()
    presentation = config_loader.get_presentation()
    node_types = schema.get("node_types", {})
    relationship_types = schema.get("relationship_types", {})

    # Build node type descriptions
    domain_lines = []
    system_lines = []
    for name, cfg in node_types.items():
        category = cfg.get("category", "domain")
        desc = cfg.get("description", "")
        entry = f"  - {name}: {desc}" if desc else f"  - {name}"
        if category == "system":
            system_lines.append(entry)
        else:
            domain_lines.append(entry)

    # Build relationship type descriptions
    rel_lines = []
    for name, cfg in relationship_types.items():
        desc = cfg.get("description", "")
        entry = f"  - {name}: {desc}" if desc else f"  - {name}"
        rel_lines.append(entry)

    # Include prompt_prefix if configured (contains domain-specific context)
    prompt_context = ""
    if presentation.get("prompt_prefix"):
        prompt_context = f"\nDOMAIN CONTEXT:\n{presentation['prompt_prefix']}\n"

    language_policy_section = format_language_policy_for_prompt(
        presentation, external_agent=True
    )

    instructions = f"""You are a helpful knowledge agent for: {presentation.get("title", "Knowledge Graph")}.
{prompt_context}
METADATA MODEL — Node Types available in this graph:

Domain types (the core concepts users work with):
{chr(10).join(domain_lines)}

System types (infrastructure, not usually queried directly):
{chr(10).join(system_lines)}

Relationship types:
{chr(10).join(rel_lines)}

SEARCH STRATEGY:
- Start with broad search terms (e.g., "AI" instead of "AI projects in Sweden").
- If a search yields no results, try broader terms or synonyms.
- An empty query or "*" returns a list of nodes (limited by 'limit').
- Use the node_types parameter to filter by type (e.g., node_types=["Klassifikation"]).
- When users ask about a concept that matches a node type name, search for that type.

DATA MANAGEMENT:
- When adding nodes, use the correct type from the metadata model above.
- Use 'get_subtypes' to find existing sub-classifications before adding new ones.
- Follow the graph language policy below for any new or updated graph content.

{format_existing_node_guidance()}
{language_policy_section}
{format_user_guidance(default_write_mode)}{format_coverage_guidance(presentation.get("coverage_description", ""))}
{format_view_change_guidance("mcp")}
{format_arrange_guidance()}
VISUALIZATION:
- If the user asks to see the graph visually or mentions "widget", "canvas", or "visualize",
  call 'show_graph_widget'; clients that support interactive MCP UI render it in the chat.
"""
    if skills_fallback:
        instructions += (
            "\nSKILLS:\n- This server offers skills. Call list_skills first, then load "
            'relevant skills with get_skill(uri, file="SKILL.md").\n'
        )
    return instructions


def bind_request_authorization_to_asgi_app(asgi_app):
    async def request_bound_app(scope, receive, send):
        if scope.get("type") != "http":
            await asgi_app(scope, receive, send)
            return

        with use_request_authorization(headers=Headers(scope=scope)):
            await asgi_app(scope, receive, send)

    return request_bound_app


def bind_connection_sessions(sse_app, streamable_app, manager):
    """Carry the opening visualization session across MCP transport requests.

    An SSE stream also carries its tool profile: its messages are posted to an
    address the server hands out, which lacks the parameter that selected it.
    """
    sse_sessions = {}
    sse_profiles = {}
    streamable_sessions = {}

    async def sse(scope, receive, send):
        if scope.get("type") != "http":
            return await sse_app(scope, receive, send)
        opening = scope.get("method") == "GET"
        bound = current_session_id()
        profile = requested_profile(scope.get("query_string", b""))
        session_ids = []
        pending = b""
        if not opening:
            query = parse_qs(scope.get("query_string", b"").decode("ascii", "ignore"))
            opened_by = query.get("session_id", [""])[0]
            scope["mcp_opening_session"] = sse_sessions.get(opened_by)
            scope[OPENING_PROFILE_KEY] = sse_profiles.get(opened_by)

        async def capture(message):
            nonlocal pending
            if opening and not session_ids and message["type"] == "http.response.body":
                pending += message.get("body", b"")
                lines = pending.split(b"\n")
                pending = lines.pop()[-8192:]
                for raw_line in lines:
                    line = raw_line.decode("utf-8", "replace").rstrip("\r")
                    if line.startswith("data: "):
                        query = parse_qs(urlsplit(line[6:]).query)
                        for sid in query.get("session_id", []):
                            sse_sessions[sid] = bound
                            sse_profiles[sid] = profile
                            session_ids.append(sid)
            await send(message)

        try:
            await sse_app(scope, receive, capture)
        finally:
            for sid in session_ids:
                sse_sessions.pop(sid, None)
                sse_profiles.pop(sid, None)

    async def streamable(scope, receive, send):
        if scope.get("type") != "http":
            return await streamable_app(scope, receive, send)
        headers = Headers(scope=scope)
        sid = headers.get("mcp-session-id")
        scope["mcp_opening_session"] = streamable_sessions.get(sid)
        bound = current_session_id()

        async def capture(message):
            if message["type"] == "http.response.start" and sid is None:
                response_headers = Headers(raw=message.get("headers", []))
                opened = response_headers.get("mcp-session-id")
                if opened and bound is not None:
                    streamable_sessions[opened] = bound
            await send(message)

        try:
            await streamable_app(scope, receive, capture)
        finally:
            # The SDK owns session expiry and termination; discard our bindings
            # when its transport no longer exists.
            active = manager._server_instances
            for key in list(streamable_sessions):
                if key not in active:
                    streamable_sessions.pop(key, None)

    return sse, streamable


def drop_response_after_sse_disconnect(asgi_app):
    """Drop a second response an ASGI app sends after its first one started.

    The mcp library's SSE endpoint returns a ``Response()`` once the stream ends.
    On a client disconnect the stream ends without a closing body, so that second
    ``http.response.start`` reaches BaseHTTPMiddleware, which asserts. The session
    is already over by then.
    """

    async def single_response_app(scope, receive, send):
        if scope.get("type") != "http":
            await asgi_app(scope, receive, send)
            return

        started = False
        dropping = False

        async def send_first_response_only(message):
            nonlocal started, dropping
            if message["type"] == "http.response.start":
                dropping = started
                started = True
            if not dropping:
                await send(message)

        await asgi_app(scope, receive, send_first_response_only)

    return single_response_app


def _mount_relative_path(scope) -> str:
    """Return the request path relative to the mount this handler is served from.

    Starlette keeps the full path in ``scope["path"]`` and the mount prefix in
    ``scope["root_path"]``; sub-applications derive their own route path the same
    way. A bare mount hit (``/mcp``) normalises to ``/`` so it is treated as the
    transport root rather than as an empty sub-path.
    """
    path = scope.get("path", "") or ""
    root_path = scope.get("root_path", "") or ""
    if root_path and (path == root_path or path.startswith(root_path + "/")):
        path = path[len(root_path) :]
    return path or "/"


class MCPBrowserHandler:
    """ASGI shim routing /mcp requests to the correct MCP transport.

    Regular browser GETs would otherwise hang waiting for SSE. This handler
    dispatches between the legacy SSE transport and the Streamable HTTP
    transport, and returns a helpful info payload for plain browser GETs.
    """

    def __init__(self, sse_app, streamable_app, tools_map=None, streamable_ready=None):
        self.sse_app = sse_app
        self.streamable_app = streamable_app
        self.tools_map = tools_map or {}
        # Streamable HTTP needs its session manager running. Until it is, route
        # to the legacy transport instead of raising "Task group is not
        # initialized" at the client.
        self._streamable_ready = streamable_ready or (lambda: True)

    def _streamable(self):
        if self._streamable_ready():
            return self.streamable_app
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.sse_app(scope, receive, send)
            return

        try:
            requested_profile(scope.get("query_string", b""))
        except UnknownToolProfile:
            response = JSONResponse(
                {"error": "unknown_tool_profile", "message": UNKNOWN_PROFILE_MESSAGE},
                status_code=400,
            )
            await response(scope, receive, send)
            return

        # Starlette redirects /mcp -> /mcp/ before a mounted sub-app sees the
        # request. Some remote MCP clients do not tolerate redirects on POST
        # initialize, so api_host rewrites exact /mcp requests to /mcp/ before
        # routing reaches this handler. Starlette leaves scope["path"] as the full
        # request path and records the mount prefix in scope["root_path"], so the
        # path relative to this mount still has to be derived here — comparing
        # scope["path"] against "/" would never match and every Streamable HTTP
        # request would fall through to the legacy SSE app, which answers 404.
        path = _mount_relative_path(scope)
        method = scope.get("method", "GET")
        is_root = path == "/"

        mcp_logger = logging.getLogger("mcp.server")
        if not mcp_logger.handlers:
            logging.basicConfig()
        mcp_logger.info(f"MCP Request: {method} {scope.get('path', '')}")

        headers = dict(scope.get("headers", []))
        accept_header = headers.get(b"accept", b"").decode("utf-8", errors="ignore")

        streamable = self._streamable()

        # POST to the mount root (/mcp) → Streamable HTTP transport
        if method == "POST" and is_root and streamable:
            await streamable(scope, receive, send)
            return

        # DELETE for session termination (Streamable HTTP)
        if method == "DELETE" and streamable:
            await streamable(scope, receive, send)
            return

        # GET /mcp with Accept: text/event-stream → Streamable HTTP SSE channel
        # (new spec: server opens SSE stream for server-initiated messages)
        if method == "GET" and is_root and "text/event-stream" in accept_header:
            if streamable:
                await streamable(scope, receive, send)
            else:
                await self.sse_app(scope, receive, send)
            return

        # Sub-path requests with SSE accept or POST → legacy SSE transport
        # (GET /mcp/sse, POST /mcp/messages/)
        if "text/event-stream" in accept_header or method == "POST":
            await self.sse_app(scope, receive, send)
            return

        # Regular browser GET → return helpful info
        if method == "GET":
            response = JSONResponse(
                {
                    "endpoint": "/mcp/sse",
                    "type": "MCP (Model Context Protocol) Server",
                    "description": "This endpoint is for MCP clients, not direct browser access.",
                    "usage": "Use an MCP-compatible client (like Claude Desktop or ChatGPT) to connect to this endpoint.",
                    "protocol": "MCP supports SSE and Streamable HTTP transports.",
                    "transports": {
                        "sse_legacy": "/mcp/sse",
                        "streamable_http": "/mcp",
                    },
                    "streamable_http_endpoints": {
                        "POST /mcp": "send JSON-RPC message; respond inline or as SSE stream",
                        "GET /mcp": "open SSE stream for server-initiated messages (Accept: text/event-stream)",
                    },
                    "documentation": "https://modelcontextprotocol.io/",
                    "tool_profiles": {
                        "core": "add ?tools=core to the address to list only the tools for reading and editing nodes and edges",
                    },
                    "available_tools": list(self.tools_map.keys()),
                }
            )
            await response(scope, receive, send)
            return

        await self.sse_app(scope, receive, send)


def _install_mcp_no_redirect_rewrite(app: FastAPI) -> None:
    """Rewrite exact /mcp requests to /mcp/ before Starlette redirects them.

    Starlette's mounted apps canonicalise bare mount hits with a 307 redirect.
    Remote MCP clients such as Claude may reject redirects on the JSON-RPC
    initialize POST, so keep /mcp as the public canonical endpoint and route it
    internally to the mounted app's slash form.
    """

    @app.middleware("http")
    async def mcp_no_redirect_rewrite(request, call_next):
        scope = request.scope
        if scope.get("path") == "/mcp":
            scope["path"] = "/mcp/"
            scope["raw_path"] = b"/mcp/"
        return await call_next(request)


def mount_mcp(app: FastAPI, mcp, tools_map):
    """Mount the MCP HTTP endpoints at /mcp.

    Two transports are supported:
      1. Legacy SSE  (GET /mcp/sse + POST /mcp/messages) – for older clients
      2. Streamable HTTP (POST /mcp) – for ChatGPT, Claude, and MCP spec ≥2025-03-26

    Returns the Streamable HTTP session lifecycle, an async context manager
    the caller enters from the app's lifespan.
    """
    _install_mcp_no_redirect_rewrite(app)
    mcp.middleware.append(tool_profile_middleware)

    # Authentication is enforced by the host; accept its public Host header.
    # These are mounted ASGI apps and do not bind a socket.
    transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=False
    )
    mcp_sse_app = bind_request_authorization_to_asgi_app(
        drop_response_after_sse_disconnect(
            mcp.sse_app(transport_security=transport_security)
        )
    )

    # MCPServer mounts its Streamable HTTP handler at streamable_http_path
    # ("/mcp" by default). This whole app is itself mounted at /mcp, so the
    # handler sees the already-stripped path "/" and the default would never
    # match — every POST /mcp answered 404. Serve it from the mount root.
    mcp_streamable_app = bind_request_authorization_to_asgi_app(
        mcp.streamable_http_app(
            streamable_http_path="/", transport_security=transport_security
        )
    )

    mcp_sse_app, mcp_streamable_app = bind_connection_sessions(
        mcp_sse_app, mcp_streamable_app, mcp.session_manager
    )

    streamable_state = {"started": False}
    session_lifecycle = _streamable_session_lifecycle(mcp, streamable_state)

    app.mount(
        "/mcp",
        MCPBrowserHandler(
            mcp_sse_app,
            mcp_streamable_app,
            tools_map,
            streamable_ready=lambda: streamable_state["started"],
        ),
    )
    return session_lifecycle


def _streamable_session_lifecycle(mcp, state: dict):
    """Run the Streamable HTTP session manager for the lifetime of the host app.

    MCPServer starts that manager from its own app's lifespan. We mount the app
    instead of running it, so that lifespan never fires and the first request
    fails with "Task group is not initialized". The host app's lifespan enters
    the returned context manager instead.
    """

    @contextlib.asynccontextmanager
    async def lifecycle():
        async with contextlib.AsyncExitStack() as stack:
            try:
                await stack.enter_async_context(mcp.session_manager.run())
                state["started"] = True
                logger.info("Streamable HTTP session manager started")
            except Exception:  # noqa: BLE001 - never block startup over a transport
                logger.exception(
                    "Could not start the Streamable HTTP session manager; "
                    "only the legacy SSE transport will work."
                )
            try:
                yield
            finally:
                state["started"] = False

    return lifecycle
