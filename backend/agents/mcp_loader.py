"""
MCP Integration Loader for Agent Runtime.

Handles:
- Loading MCP server configurations
- Discovering tools from MCP servers
- Namespacing tools by integration ID
- Routing tool calls to the appropriate server
"""

import asyncio
import concurrent.futures
import json
import logging
import os
from os import open as _os_open
import shutil
import subprocess
import tempfile
import threading
from contextlib import ExitStack
from typing import List, Dict, Any, Optional, Callable
import urllib.parse
from dataclasses import dataclass, field
import httpx2 as httpx

from .config import (
    MCPIntegration,
    MCPTransport,
    agent_workspace_dir,
    fs_integration_refusal,
    fs_server_command,
)
from backend.core.events.delivery import (
    MAX_REDIRECTS,
    is_safe_url,
    pinned_transport,
)

from backend.runtime.content_logging import (
    argument_sizes,
    is_tainted,
    log_failure,
    mark_tainted,
)

logger = logging.getLogger(__name__)

# Ingest caps for the two redirect walkers below. Neither had one: both read
# the terminal body whole before anything could reject it, so EVERY server
# decided how much memory this process spent -- including one honestly
# advertising 500 MiB, because no advertised length was ever consulted here.
# That is the difference from skills/loader.py, which checks Content-Length
# ahead of its incremental read and keeps doing so; these two walkers have no
# such pre-check and rely on the incremental cap alone. The walk itself is
# bounded by MAX_REDIRECTS and streams every hop, so these bound the only body
# that is still read.
#
# The two numbers differ because the bodies do:
# - The info endpoint returns a JSON document listing a server's endpoints and
#   tools. 1 MiB is far above any real one. Exceeding it is an ERROR rather
#   than a truncation precisely because a truncated JSON document CAN still
#   parse: json.loads ignores trailing whitespace, and a cut landing exactly at
#   the document's end parses too, so truncating here would mean acting on a
#   partial tool list that looked complete.
# - The fetch tool returns a web page to an agent, and already truncates to
#   the caller's max_length. 10 MiB bounds the read while leaving any
#   reasonable max_length satisfiable; a larger max_length cannot be served in
#   full, and the truncation marker says so.
MAX_INFO_BODY_BYTES = 1024 * 1024
MAX_FETCH_BODY_BYTES = 10 * 1024 * 1024


def _read_capped(response, max_bytes: int) -> tuple[bytes, bool]:
    """Read a streamed response body incrementally, stopping past *max_bytes*.

    Returns at most ``max_bytes`` bytes, and whether the body was still going
    when the cap was passed. Peak memory is a small constant multiple of
    ``max_bytes`` -- the accumulated chunks, plus the joined copy, plus the
    slice -- and crucially does NOT depend on what the server chooses to send,
    which is the whole point. It is not ``max_bytes`` flat: joining allocates
    a second copy and slicing a third, so budget on the multiple rather than
    on the cap.

    The overshoot past the cap is one decoded chunk, and that chunk is bounded
    by httpx, not here: ``ZlibDecompressor`` drains a compressed body in
    ``MAX_DECODE_CHUNK_SIZE`` (1 MiB) pieces, so a gzip bomb cannot arrive as
    one enormous chunk. Measured: a 200 MiB bomb weighing 204 KB on the wire
    yields 1 MiB chunks. That is a property of the HTTP library rather than of
    this loop, so a move to a client without that hardening would need
    ``iter_bytes(chunk_size=...)`` here to keep the bound.

    Unlike the running-total reads in ``core/image_ingest.py`` and
    ``skills/loader.py``, this appends each chunk BEFORE testing the total.
    Those two only ever refuse, so they can drop the chunk that crosses the
    cap; this one has a truncating caller that needs the bytes inside that
    chunk, so it must keep it. That is the one respect in which it does not
    mirror them.
    """
    chunks: List[bytes] = []
    total = 0
    over_cap = False
    for chunk in response.iter_bytes():
        chunks.append(chunk)
        total += len(chunk)
        if total > max_bytes:
            over_cap = True
            break
    raw = b"".join(chunks)
    # Drop the per-chunk references before slicing, so the chunks and the
    # slice are not both alive alongside the join.
    chunks.clear()
    return (raw[:max_bytes], True) if over_cap else (raw, False)


def _summarize_args(args: Dict[str, Any]) -> str:
    """Summarize ordinary inputs, or sizes after reading untrusted content."""
    if is_tainted():
        return argument_sizes(args)
    return json.dumps(args, default=str, ensure_ascii=False)[:300]


@dataclass
class NamespacedTool:
    """A tool with its integration namespace."""

    integration_id: str
    original_name: str
    namespaced_name: str  # e.g., "GRAPH__search_graph"
    description: str
    input_schema: Dict[str, Any]


# Seconds to wait for a stdio server to start and list its tools. The first
# `npx -y` start downloads the package, which is why this is generous.
STDIO_START_TIMEOUT = 60.0
STDIO_CALL_TIMEOUT = 30.0

# Filesystem server tools advertised to agents. The server offers more
# (edit_file, move_file, ...), but the autonomy gate classifies tools by name
# (governance.gate.MUTATING_ORIGINAL_TOOLS), so a write tool it does not know
# would reach read-only agents as if it were a read.
FS_SERVER_TOOLS = frozenset(
    {"read_file", "read_text_file", "list_directory", "write_file"}
)


class StdioMCPClient:
    """An MCP stdio server kept running behind a private event-loop thread.

    Tool executors are synchronous and run on agent worker threads, so the
    async MCP session lives on its own loop and each call is handed to it.
    """

    def __init__(self, command: List[str], env: Dict[str, str], workspace: str):
        from mcp.client.stdio import StdioServerParameters

        # npx treats its cwd as the npm project and loads $HOME/.npmrc and the
        # cached package under $HOME/.npm: any of them decides what code runs.
        # The workspace is agent-writable, so the process starts in a fresh
        # private directory outside it that also serves as its HOME and cache.
        self.cwd = tempfile.mkdtemp(prefix="communityoverview-mcp-")
        real_cwd = os.path.realpath(self.cwd)
        real_workspace = os.path.realpath(workspace)
        if os.path.commonpath([real_cwd, real_workspace]) in (real_cwd, real_workspace):
            os.rmdir(self.cwd)
            raise ValueError("the temp directory overlaps the agent workspace")
        env = {
            **env,
            "HOME": self.cwd,
            "npm_config_cache": os.path.join(self.cwd, ".npm"),
            "npm_config_userconfig": os.path.join(self.cwd, ".npmrc"),
        }
        self._params = StdioServerParameters(
            command=command[0], args=list(command[1:]), env=env, cwd=self.cwd
        )
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="mcp-stdio", daemon=True
        )
        self._closing = asyncio.Event()
        self._serving: Optional[concurrent.futures.Future] = None
        self._session: Any = None

    @property
    def running(self) -> bool:
        return self._session is not None

    def start(self, timeout: float = STDIO_START_TIMEOUT) -> List[Any]:
        """Spawn the server and return the tools it lists."""
        self._thread.start()
        ready: concurrent.futures.Future = concurrent.futures.Future()
        self._serving = asyncio.run_coroutine_threadsafe(self._serve(ready), self._loop)
        try:
            return ready.result(timeout)
        except BaseException:
            self.close()
            raise

    async def _serve(self, ready: concurrent.futures.Future) -> None:
        from mcp.client.session import ClientSession
        from mcp.client.stdio import stdio_client

        try:
            # The server's stderr can echo file contents; keep it out of logs.
            with open(os.devnull, "w") as errlog:
                async with stdio_client(self._params, errlog=errlog) as streams:
                    async with ClientSession(*streams) as session:
                        await session.initialize()
                        listing = await session.list_tools()
                        self._session = session
                        ready.set_result(list(listing.tools))
                        await self._closing.wait()
        except BaseException as e:
            if not ready.done():
                ready.set_exception(e)
            raise
        finally:
            self._session = None

    def call(
        self, name: str, arguments: Dict[str, Any], timeout: float = STDIO_CALL_TIMEOUT
    ) -> Any:
        session = self._session
        if session is None:
            raise RuntimeError("the MCP server is not running")
        future = asyncio.run_coroutine_threadsafe(
            session.call_tool(name, arguments), self._loop
        )
        try:
            return future.result(timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise

    def close(self, timeout: float = 5.0) -> None:
        """Stop the server process and the loop thread."""
        if not self._thread.is_alive():
            shutil.rmtree(self.cwd, ignore_errors=True)
            return
        self._loop.call_soon_threadsafe(self._closing.set)
        if self._serving is not None:
            try:
                self._serving.result(timeout)
            except concurrent.futures.TimeoutError:
                # Still starting up: cancelling unwinds stdio_client, which
                # terminates the process.
                self._serving.cancel()
            except BaseException:
                pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout)
        shutil.rmtree(self.cwd, ignore_errors=True)


@dataclass
class MCPConnection:
    """Active connection to an MCP server."""

    integration: MCPIntegration
    tools: List[NamespacedTool] = field(default_factory=list)
    process: Optional[subprocess.Popen] = None
    # Set when a stdio server is actually running; tool calls route through it.
    client: Optional[StdioMCPClient] = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def is_connected(self) -> bool:
        """Check if the connection is active."""
        if self.integration.transport == MCPTransport.STDIO:
            if self.client is not None:
                return self.client.running
            return self.process is not None and self.process.poll() is None
        return True  # HTTP connections are stateless


def _unsafe_workspace_reason(path: str | int) -> Optional[str]:
    """Why a path or opened directory is unsafe as the workspace root, or None.

    Only the directory's own owner and mode are checked. Auditing every parent
    would reject ordinary layouts (a home under a root-owned /home), and the
    containment check in _execute_fs_tool already resolves symlinks on the way
    in, so the root itself is the surface that decides who controls the tree.
    """
    import os
    import stat as stat_module

    try:
        info = os.fstat(path) if isinstance(path, int) else os.stat(path)
    except OSError:
        return "cannot stat it"

    if not stat_module.S_ISDIR(info.st_mode):
        return "it is not a directory"

    geteuid = getattr(os, "geteuid", None)
    if geteuid is not None and info.st_uid != geteuid():
        return f"it is owned by uid {info.st_uid}, not uid {geteuid()}"

    if info.st_mode & (stat_module.S_IWGRP | stat_module.S_IWOTH):
        return f"mode {stat_module.S_IMODE(info.st_mode):04o} lets others write to it"

    return None


def _prepare_workspace() -> str:
    """Create the workspace and apply the executor's root checks before a spawn.

    The server resolves its root once at startup, so the same refusals as in
    _execute_fs_tool (symlink, other owner, writable by others) gate it here.
    """
    root = agent_workspace_dir()
    if os.path.islink(root):
        raise ValueError("Agent workspace must not be a symlink")
    os.makedirs(root, mode=0o700, exist_ok=True)
    unsafe = _unsafe_workspace_reason(root)
    if unsafe:
        raise ValueError(f"Agent workspace is not private: {unsafe}")
    # Agents could otherwise write the service user's own dotfiles (.npmrc,
    # shell and tool configs), which other processes of this user trust.
    home = os.path.expanduser("~")
    if os.path.isabs(home):
        real_root = os.path.realpath(root)
        if os.path.commonpath([real_root, os.path.realpath(home)]) == real_root:
            raise ValueError("Agent workspace must not be HOME or contain it")
    return root


class MCPLoader:
    """
    Loads and manages MCP server integrations.

    Provides namespaced tool discovery and execution for agents.
    """

    def __init__(self, integrations: Optional[List[MCPIntegration]] = None):
        """
        Initialize the MCP loader.

        Args:
            integrations: List of MCP integrations to manage
        """
        self._integrations = integrations or []
        self._connections: Dict[str, MCPConnection] = {}
        self._tools_cache: Dict[str, NamespacedTool] = {}
        # Why a configured integration failed to connect, by integration id.
        self._failures: Dict[str, str] = {}
        self._lock = threading.Lock()

    def add_integration(self, integration: MCPIntegration) -> None:
        """Add an integration to manage."""
        with self._lock:
            self._integrations.append(integration)

    def get_integration(self, integration_id: str) -> Optional[MCPIntegration]:
        """Get an integration by ID."""
        for integration in self._integrations:
            if integration.id == integration_id:
                return integration
        return None

    def connect_all(self) -> Dict[str, List[NamespacedTool]]:
        """
        Connect to all enabled integrations and discover tools.

        Returns:
            Dict mapping integration ID to list of discovered tools
        """
        results = {}
        for integration in self._integrations:
            if not integration.enabled:
                continue

            try:
                tools = self.connect(integration)
                results[integration.id] = tools
                logger.info(
                    f"Connected to MCP integration {integration.id}: "
                    f"{len(tools)} tools discovered"
                )
            except Exception as e:
                logger.error(f"Failed to connect to {integration.id}: {e}")
                self._failures[integration.id] = f"failed to connect: {e}"
                results[integration.id] = []

        return results

    def connect(self, integration: MCPIntegration) -> List[NamespacedTool]:
        """
        Connect to a single MCP integration and discover tools.

        Args:
            integration: The integration to connect to

        Returns:
            List of namespaced tools from this integration
        """
        if integration.transport == MCPTransport.HTTP:
            return self._connect_http(integration)
        elif integration.transport == MCPTransport.STDIO:
            return self._connect_stdio(integration)
        elif integration.transport == MCPTransport.BUILTIN:
            return self._connect_builtin(integration)
        else:
            raise ValueError(f"Unknown transport: {integration.transport}")

    def _connect_http(self, integration: MCPIntegration) -> List[NamespacedTool]:
        """Connect to an HTTP-based MCP server."""
        if not integration.url:
            raise ValueError(f"No URL configured for HTTP integration {integration.id}")

        # For HTTP MCP servers, we need to fetch the tool list
        # This depends on the MCP server implementation
        # For now, we'll try a few common approaches

        tools = []

        # Try to get tools from the server's info endpoint
        try:
            # First, try the execute_tool endpoint to get tool info
            # For our own graph MCP, we can query the available tools
            parsed_url = urllib.parse.urlsplit(integration.url)
            base_url = urllib.parse.urlunsplit(
                parsed_url._replace(
                    path=parsed_url.path.removesuffix("/sse").removesuffix("/mcp")
                )
            )

            # Try info endpoint
            info_url = f"{base_url}/info"
            # info_url is OPERATOR CONFIGURATION, so it is not address-checked:
            # an MCP server on localhost is the normal deployment, and the
            # shipped default GRAPH integration is exactly that
            # (http://localhost:PORT/mcp/sse -- see agents/config.py). What the
            # operator cannot vouch for is where that server then SENDS this
            # request, so every redirect hop below is re-validated with
            # is_safe_url before it is requested. Handing follow_redirects=True
            # to httpx, as this did before, let one 302 from that server pull
            # the request to any internal address with nothing checked at all.
            #
            # This is the one of the five hop-validating paths whose INITIAL
            # url is never address-checked, and the only one that differs from
            # the rest on purpose. The other four all check theirs, though not
            # all in the same place: image_ingest, the skills loader and
            # _execute_fetch_tool below each call is_safe_url at the top of the
            # walker, while the webhook path checks it in _deliver before
            # calling _post_with_redirect_ssrf_check -- so reading that walker
            # alone makes it look unchecked, and it is not.
            #
            # _execute_fetch_tool checks its initial URL because that URL comes
            # from the agent rather than from config; the skills loader checks
            # its own, because a skill URL is meant to name a public host and
            # it has a trusted_domains allowlist to match. Here the initial
            # address is the operator's own choice, and refusing it would break
            # the default install.
            #
            # So the first request goes out on a client that connects by name,
            # as before, and every hop on one whose transport connects only to
            # an address it has just checked: a hop that passed is_safe_url
            # cannot then resolve to an internal address at connect time.

            with (
                httpx.Client(timeout=5, follow_redirects=False) as configured,
                httpx.Client(
                    timeout=5, follow_redirects=False, transport=pinned_transport()
                ) as pinned,
            ):
                client = configured
                current_url = info_url
                for _ in range(MAX_REDIRECTS):
                    # Streamed so a redirect's body is never buffered: the walk
                    # is bounded by MAX_REDIRECTS hops, and client.get() would
                    # read every one of those bodies into memory to discard it.
                    with client.stream("GET", current_url) as response:
                        if response.is_redirect:
                            location = str(response.headers.get("location", ""))
                            if not location:
                                raise ValueError(
                                    "Redirect without a Location header from "
                                    f"{current_url}"
                                )
                            next_url = urllib.parse.urljoin(current_url, location)
                            if not is_safe_url(next_url):
                                raise ValueError(
                                    f"Redirected to unsafe URL: {next_url}"
                                )
                            current_url = next_url
                            client = pinned
                            continue
                        if response.status_code == 200:
                            raw, over_cap = _read_capped(response, MAX_INFO_BODY_BYTES)
                            if over_cap:
                                raise ValueError(
                                    "Info endpoint body exceeds "
                                    f"{MAX_INFO_BODY_BYTES} bytes from "
                                    f"{current_url}"
                                )
                            info = json.loads(raw)
                            # Our graph MCP includes tools in the info endpoint
                            if "endpoints" in info:
                                # We know our graph MCP tools
                                tools = self._get_graph_mcp_tools(integration)
                        break
                else:
                    raise ValueError(f"Too many redirects (limit {MAX_REDIRECTS})")

        except (httpx.RequestError, httpx.InvalidURL, ValueError) as e:
            # requests folded both a non-JSON-body decode error and a malformed-URL
            # error into RequestException, so both were swallowed-and-logged here.
            # httpx surfaces them as a plain ValueError (json.JSONDecodeError) and
            # httpx.InvalidURL respectively -- neither is an httpx.RequestError, so
            # they are listed explicitly to preserve that behaviour. The SSRF
            # refusals above are ValueErrors and join that degrade-to-no-tools
            # path: a server that cannot be reached safely discovers no tools.
            # InvalidURL stays listed because NOTHING screens the initial URL
            # any more (see the comment above the walk): whatever httpx cannot
            # build a request from -- "http://[::1/info", "http://host:abc/info"
            # -- reaches it and raises here. is_safe_url is not consulted on
            # that URL at all, so it cannot fail those closed first.
            # A server-controlled Location httpx cannot parse is NOT InvalidURL:
            # httpx wraps it as RemoteProtocolError, already an httpx.RequestError.
            logger.warning(f"Could not query {integration.id} info: {e}")

        # If no tools discovered, use known tools for GRAPH integration
        if not tools and integration.id == "GRAPH":
            tools = self._get_graph_mcp_tools(integration)

        # Cache the connection
        conn = MCPConnection(integration=integration, tools=tools)
        with self._lock:
            self._connections[integration.id] = conn
            for tool in tools:
                self._tools_cache[tool.namespaced_name] = tool

        return tools

    def _get_graph_mcp_tools(self, integration: MCPIntegration) -> List[NamespacedTool]:
        """Get the known tools for the GRAPH MCP integration."""
        # These match the tools registered in mcp_tools.py
        graph_tools = [
            (
                "search_graph",
                "Search nodes in the graph by text query. Use node_types from the schema to filter (e.g. 'Actor', 'Initiative', 'Goal', 'Event').",
                {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Search query (matches name, description, summary, tags)",
                        },
                        "node_types": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Filter by node types as defined in the schema (e.g. Actor, Initiative, Goal, Event, Resource)",
                        },
                        "limit": {
                            "type": "integer",
                            "default": 50,
                            "description": "Max results",
                        },
                    },
                    "required": ["query"],
                },
            ),
            (
                "get_node_details",
                "Get full details for a specific node by ID",
                {
                    "type": "object",
                    "properties": {
                        "node_id": {"type": "string", "description": "Node ID (UUID)"},
                    },
                    "required": ["node_id"],
                },
            ),
            (
                "get_related_nodes",
                "Get nodes related to a specific node",
                {
                    "type": "object",
                    "properties": {
                        "node_id": {"type": "string", "description": "Node ID (UUID)"},
                        "max_depth": {"type": "integer", "default": 1},
                    },
                    "required": ["node_id"],
                },
            ),
            (
                "add_nodes",
                "Add new nodes and edges to the graph. Both 'nodes' and 'edges' are required (use [] for edges if none needed).",
                {
                    "type": "object",
                    "properties": {
                        "nodes": {
                            "type": "array",
                            "description": "Nodes to add. Each: {type, name, description, tags?}",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "type": {
                                        "type": "string",
                                        "description": "Node type from schema (e.g. Actor, Initiative, Goal, Event, Resource)",
                                    },
                                    "name": {"type": "string"},
                                    "description": {"type": "string"},
                                    "tags": {
                                        "type": "array",
                                        "items": {"type": "string"},
                                    },
                                },
                                "required": ["type", "name"],
                            },
                        },
                        "edges": {
                            "type": "array",
                            "description": "Edges to add. Each: {source, target, type}. Use [] if no edges.",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "source": {
                                        "type": "string",
                                        "description": "Source node ID or name",
                                    },
                                    "target": {
                                        "type": "string",
                                        "description": "Target node ID or name",
                                    },
                                    "type": {
                                        "type": "string",
                                        "description": "Relationship type from schema (e.g. PRODUCES, BELONGS_TO, AIMS_FOR, RELATES_TO)",
                                    },
                                },
                                "required": ["source", "target", "type"],
                            },
                        },
                    },
                    "required": ["nodes", "edges"],
                },
            ),
            (
                "update_node",
                "Update an existing node's properties",
                {
                    "type": "object",
                    "properties": {
                        "node_id": {
                            "type": "string",
                            "description": "Node ID (UUID) to update",
                        },
                        "updates": {
                            "type": "object",
                            "description": "Fields to update: {name?, description?, summary?, tags?}",
                        },
                    },
                    "required": ["node_id", "updates"],
                },
            ),
            (
                "delete_nodes",
                "Delete nodes from the graph",
                {
                    "type": "object",
                    "properties": {
                        "node_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Node IDs to delete",
                        },
                        "confirmed": {"type": "boolean", "default": False},
                    },
                    "required": ["node_ids"],
                },
            ),
            (
                "delete_edges",
                "Delete edges from the graph (max 50 at a time)",
                {
                    "type": "object",
                    "properties": {
                        "edge_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Edge IDs to delete",
                        },
                    },
                    "required": ["edge_ids"],
                },
            ),
            (
                "find_similar_nodes",
                "Find nodes with similar names (fuzzy match)",
                {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "Name to search for"},
                        "node_type": {
                            "type": "string",
                            "description": "Filter by node type from schema",
                        },
                        "threshold": {
                            "type": "number",
                            "default": 0.7,
                            "description": "Similarity threshold 0-1",
                        },
                        "limit": {"type": "integer", "default": 5},
                    },
                    "required": ["name"],
                },
            ),
            (
                "get_type_conventions",
                "Get how a node type is used in this graph: allowed and common relationships, subtypes, name patterns and authored rules",
                {
                    "type": "object",
                    "properties": {
                        "node_type": {
                            "type": "string",
                            "description": "Node type (e.g. Actor); all types if omitted",
                        },
                    },
                    "required": [],
                },
            ),
            (
                "get_graph_stats",
                "Get graph statistics (node counts, etc.)",
                {
                    "type": "object",
                    "properties": {},
                },
            ),
            (
                "get_capabilities",
                "Get the capability manifest exposed to clients.",
                {
                    "type": "object",
                    "properties": {},
                },
            ),
            (
                "get_runtime_info",
                "Get the runtime mode and enabled extensions exposed to clients.",
                {
                    "type": "object",
                    "properties": {},
                },
            ),
            (
                "get_tenant_context",
                "Get the tenant identifier, tenant name, and deployment environment exposed to clients.",
                {
                    "type": "object",
                    "properties": {},
                },
            ),
            (
                "get_config_context",
                "Get the effective config scope and non-sensitive config source metadata exposed to clients.",
                {
                    "type": "object",
                    "properties": {},
                },
            ),
            (
                "get_request_actor",
                "Get the public request actor context. Safe optional overrides can simulate request identity inputs.",
                {
                    "type": "object",
                    "properties": {
                        "actor_id": {
                            "type": "string",
                            "description": "Optional actor identifier override",
                        },
                        "actor_type": {
                            "type": "string",
                            "description": "Optional actor type override",
                        },
                        "auth_source": {
                            "type": "string",
                            "description": "Optional auth source override",
                        },
                    },
                },
            ),
            (
                "get_request_scope",
                "Get the public workspace and graph scope context. Safe optional overrides can simulate request scope inputs.",
                {
                    "type": "object",
                    "properties": {
                        "workspace_id": {
                            "type": "string",
                            "description": "Optional workspace identifier override",
                        },
                        "workspace_kind": {
                            "type": "string",
                            "description": "Optional workspace kind override",
                        },
                        "graph_id": {
                            "type": "string",
                            "description": "Optional graph scope identifier override",
                        },
                    },
                },
            ),
            (
                "get_request_selection",
                "Get the public graph/workspace selection summary. Safe optional overrides can simulate request selection inputs.",
                {
                    "type": "object",
                    "properties": {
                        "workspace_id": {
                            "type": "string",
                            "description": "Optional workspace identifier override",
                        },
                        "workspace_kind": {
                            "type": "string",
                            "description": "Optional workspace kind override",
                        },
                        "graph_id": {
                            "type": "string",
                            "description": "Optional graph scope identifier override",
                        },
                    },
                },
            ),
        ]

        from backend.service.attachment_tools import tool_definitions

        graph_tools.extend(
            (t["name"], t["description"], t["input_schema"]) for t in tool_definitions()
        )

        return [
            NamespacedTool(
                integration_id=integration.id,
                original_name=name,
                namespaced_name=f"{integration.id}__{name}",
                description=desc,
                input_schema=schema,
            )
            for name, desc, schema in graph_tools
        ]

    def _connect_builtin(self, integration: MCPIntegration) -> List[NamespacedTool]:
        """Register the in-process WEB or SEARCH tools; nothing is spawned."""
        if integration.id == "WEB":
            tools = self._get_fetch_mcp_tools(integration)
        elif integration.id == "SEARCH":
            tools = self._get_search_mcp_tools(integration)
        else:
            raise ValueError(f"No built-in executor for integration {integration.id}")
        self._register_connection(integration, tools)
        return tools

    def _connect_stdio(self, integration: MCPIntegration) -> List[NamespacedTool]:
        """
        Connect to a stdio-based MCP server.

        Only the filesystem server is spawned; other ids get no tools.
        """
        # A stdio WEB or SEARCH entry in MCP_INTEGRATIONS still gets the
        # built-in tools: its command names a package that is never run.
        if integration.id in ("WEB", "SEARCH"):
            return self._connect_builtin(integration)

        if not integration.command:
            raise ValueError(
                f"No command configured for stdio integration {integration.id}"
            )

        tools = []
        client = None
        if integration.id == "FS":
            tools, client = self._connect_filesystem(integration)

        self._register_connection(integration, tools, client)
        return tools

    def _register_connection(
        self,
        integration: MCPIntegration,
        tools: List[NamespacedTool],
        client: Optional[StdioMCPClient] = None,
    ) -> None:
        conn = MCPConnection(integration=integration, tools=tools, client=client)
        with self._lock:
            self._connections[integration.id] = conn
            for tool in tools:
                self._tools_cache[tool.namespaced_name] = tool

    def _connect_filesystem(
        self, integration: MCPIntegration
    ) -> tuple[List[NamespacedTool], Optional[StdioMCPClient]]:
        """Spawn the filesystem server on agent_workspace_dir(), or fall back.

        Any configuration other than the pinned command is refused outright,
        and the server is spawned from fs_server_command() with only the
        default inherited environment, from a cwd outside the workspace that is
        also its HOME and npm cache (see StdioMCPClient). A workspace that is
        HOME or contains it is refused (see _prepare_workspace). A server that cannot start (no Node.js
        in the image, no network for npx) falls back to the built-in executor,
        which is confined to the same workspace, so agents keep their file tools.
        """
        refusal = fs_integration_refusal(integration)
        if refusal:
            raise ValueError(f"FS integration refused: {refusal}")

        try:
            root = _prepare_workspace()
            client = StdioMCPClient(fs_server_command(), {}, root)
            server_tools = client.start()
        except Exception as e:
            logger.warning(
                "Filesystem MCP server did not start (%s: %s); "
                "using the built-in filesystem executor",
                type(e).__name__,
                e,
            )
            return self._get_filesystem_mcp_tools(integration), None

        tools = [
            NamespacedTool(
                integration_id=integration.id,
                original_name=tool.name,
                namespaced_name=f"{integration.id}__{tool.name}",
                description=tool.description or tool.name,
                input_schema={
                    k: v for k, v in tool.input_schema.items() if k != "$schema"
                },
            )
            for tool in server_tools
            if tool.name in FS_SERVER_TOOLS
        ]
        return tools, client

    def _get_fetch_mcp_tools(self, integration: MCPIntegration) -> List[NamespacedTool]:
        """Get tools for the Fetch MCP server."""
        return [
            NamespacedTool(
                integration_id=integration.id,
                original_name="fetch",
                namespaced_name=f"{integration.id}__fetch",
                description="Fetch content from a URL and convert to markdown",
                input_schema={
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "URL to fetch"},
                        "max_length": {
                            "type": "integer",
                            "description": "Max content length",
                        },
                    },
                    "required": ["url"],
                },
            ),
        ]

    def _get_filesystem_mcp_tools(
        self, integration: MCPIntegration
    ) -> List[NamespacedTool]:
        """Get tools for the Filesystem MCP server."""
        return [
            NamespacedTool(
                integration_id=integration.id,
                original_name="read_file",
                namespaced_name=f"{integration.id}__read_file",
                description="Read contents of a file",
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "File path"},
                    },
                    "required": ["path"],
                },
            ),
            NamespacedTool(
                integration_id=integration.id,
                original_name="write_file",
                namespaced_name=f"{integration.id}__write_file",
                description="Write content to a file",
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "File path"},
                        "content": {
                            "type": "string",
                            "description": "Content to write",
                        },
                    },
                    "required": ["path", "content"],
                },
            ),
            NamespacedTool(
                integration_id=integration.id,
                original_name="list_directory",
                namespaced_name=f"{integration.id}__list_directory",
                description="List contents of a directory",
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Directory path"},
                    },
                    "required": ["path"],
                },
            ),
        ]

    def _get_search_mcp_tools(
        self, integration: MCPIntegration
    ) -> List[NamespacedTool]:
        """Get tools for the Brave Search MCP server."""
        return [
            NamespacedTool(
                integration_id=integration.id,
                original_name="search",
                namespaced_name=f"{integration.id}__search",
                description="Search the web using Brave Search",
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Search query"},
                        "count": {
                            "type": "integer",
                            "description": "Number of results",
                            "default": 10,
                        },
                    },
                    "required": ["query"],
                },
            ),
        ]

    def get_all_tools(self) -> List[NamespacedTool]:
        """Get all discovered tools across all integrations."""
        with self._lock:
            return list(self._tools_cache.values())

    def get_tools_for_integrations(
        self,
        integration_ids: List[str],
    ) -> List[NamespacedTool]:
        """
        Get tools for specific integrations only.

        Args:
            integration_ids: List of integration IDs to include

        Returns:
            List of namespaced tools from those integrations
        """
        with self._lock:
            return [
                tool
                for tool in self._tools_cache.values()
                if tool.integration_id in integration_ids
            ]

    def unavailable_integrations(self, integration_ids: List[str]) -> Dict[str, str]:
        """Why each requested integration offers no tools, keyed by its id.

        An agent asking for an integration that is not there would otherwise
        just run without those tools, with nothing telling it or anyone why.
        """
        with self._lock:
            served = {tool.integration_id for tool in self._tools_cache.values()}
        reasons = {}
        for integration_id in integration_ids:
            if integration_id in served:
                continue
            integration = self.get_integration(integration_id)
            if integration_id in self._failures:
                reasons[integration_id] = self._failures[integration_id]
            elif integration is None and integration_id == "SEARCH":
                reasons[integration_id] = (
                    "web search is not configured (set BRAVE_API_KEY)"
                )
            elif integration is None:
                reasons[integration_id] = "not configured"
            elif not integration.enabled:
                refusal = fs_integration_refusal(integration)
                reasons[integration_id] = (
                    f"refused: {refusal}" if refusal else "disabled"
                )
            else:
                reasons[integration_id] = "offers no tools"
        return reasons

    def get_tool(self, namespaced_name: str) -> Optional[NamespacedTool]:
        """Get a tool by its namespaced name."""
        with self._lock:
            return self._tools_cache.get(namespaced_name)

    def get_tool_definitions(
        self,
        integration_ids: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Get tool definitions in Claude format.

        Args:
            integration_ids: Optional list to filter by integration

        Returns:
            List of tool definitions for LLM
        """
        if integration_ids:
            tools = self.get_tools_for_integrations(integration_ids)
        else:
            tools = self.get_all_tools()

        return [
            {
                "name": tool.namespaced_name,
                "description": f"[{tool.integration_id}] {tool.description}",
                "input_schema": tool.input_schema,
            }
            for tool in tools
        ]

    def create_tool_executor(
        self,
        graph_service: Optional[Any] = None,
        agent_id: Optional[str] = None,
    ) -> Callable[[str, Dict[str, Any]], Any]:
        """
        Create a tool executor function for an agent.

        Args:
            graph_service: GraphService instance for GRAPH integration
            agent_id: Agent ID for setting event origin

        Returns:
            Function that executes tools by namespaced name
        """

        def execute_tool(namespaced_name: str, input_args: Dict[str, Any]) -> Any:
            """Execute a namespaced tool."""
            tool = self.get_tool(namespaced_name)
            if not tool:
                logger.warning(
                    "Tool not found: %s %s",
                    "unknown_tool" if is_tainted() else namespaced_name,
                    argument_sizes(input_args),
                )
                return {"error": f"Unknown tool: {namespaced_name}"}

            integration_id = tool.integration_id
            original_name = tool.original_name

            from backend.runtime.attachment_access import ATTACHMENT_TOOLS

            if original_name in ATTACHMENT_TOOLS or is_tainted():
                logger.info(
                    "Executing tool %s %s", namespaced_name, argument_sizes(input_args)
                )
            else:
                logger.info(
                    f"Executing tool {namespaced_name} "
                    f"with arguments: {_summarize_args(input_args)}"
                )

            # Route to appropriate executor
            if integration_id == "GRAPH":
                result = self._execute_graph_tool(
                    original_name, input_args, graph_service, agent_id
                )
            elif integration_id == "WEB":
                result = self._execute_fetch_tool(original_name, input_args)
            elif integration_id == "FS":
                conn = self._connections.get("FS")
                if conn is not None and conn.client is not None:
                    result = self._execute_stdio_tool(
                        conn.client, original_name, input_args
                    )
                else:
                    result = self._execute_fs_tool(original_name, input_args)
            elif integration_id == "SEARCH":
                result = self._execute_search_tool(original_name, input_args)
            else:
                result = {"error": f"No executor for integration: {integration_id}"}

            if isinstance(result, dict) and result.get("untrusted_content") is True:
                mark_tainted()
            if (
                isinstance(result, dict)
                and "error" in result
                and original_name not in ATTACHMENT_TOOLS
                and not is_tainted()
            ):
                logger.warning(
                    "Tool %s returned an error: %s", namespaced_name, result["error"]
                )
            elif isinstance(result, dict) and "error" in result:
                logger.warning(
                    "Tool %s returned an error: error_code=%s",
                    namespaced_name,
                    result.get("error_code")
                    if isinstance(result.get("error_code"), str)
                    and result.get("error_code")
                    in {
                        "invalid_arguments",
                        "access_denied",
                        "not_found",
                        "failed",
                        "busy",
                        "attachments_unavailable",
                        "too_many_nodes",
                        "attachment_index_corrupt",
                        "federated_node",
                        "attachments_not_allowed",
                        "node_archived",
                        "attachment_too_large",
                        "node_attachment_limit",
                        "unsupported_attachment_type",
                        "attachment_too_large_for_tool",
                    }
                    else "tool_failed",
                )

            return result

        return execute_tool

    def _execute_graph_tool(
        self,
        tool_name: str,
        input_args: Dict[str, Any],
        graph_service: Any,
        agent_id: Optional[str],
    ) -> Any:
        """Execute a GRAPH integration tool."""
        if not graph_service:
            return {"error": "Graph service not available"}

        # Add agent origin for event tracking
        if agent_id and tool_name in (
            "add_nodes",
            "update_node",
            "delete_nodes",
            "delete_edges",
        ):
            input_args["event_origin"] = f"agent:{agent_id}"

        # Ensure add_nodes always has both required args
        if tool_name == "add_nodes":
            input_args.setdefault("edges", [])
            input_args.setdefault("nodes", [])

        attachment_methods = {
            "list_node_attachments": "attachment_tool_list",
            "read_node_attachment": "attachment_tool_read",
            "search_node_attachments": "attachment_tool_search",
            "add_node_attachment": "attachment_tool_add",
            "delete_node_attachment": "attachment_tool_delete",
        }
        # Dispatch only advertised GRAPH tools, never REST attachment methods.
        if tool_name not in {
            t.original_name
            for t in self._get_graph_mcp_tools(MCPIntegration(id="GRAPH", name="Graph"))
        }:
            return {"error": f"Unknown graph tool: {tool_name}"}
        method = getattr(
            graph_service, attachment_methods.get(tool_name, tool_name), None
        )
        if not method:
            return {"error": f"Unknown graph tool: {tool_name}"}

        try:
            from backend.service.attachment_tools import (
                attachment_argument_refusal,
                tool_caller,
            )

            with tool_caller("agent", agent_id):
                invalid = attachment_argument_refusal(
                    tool_name, method, kwargs=input_args
                )
                if invalid is not None:
                    return invalid
                return method(**input_args)
        except Exception as e:
            from backend.runtime.attachment_access import ATTACHMENT_TOOLS

            redact = is_tainted() or tool_name in ATTACHMENT_TOOLS
            log_failure(
                logger,
                logging.ERROR,
                "graph_tool_failed",
                e,
                redact=redact,
                context=f"Graph tool {tool_name}",
            )
            return {"error": "Graph tool failed" if redact else str(e)}

    def _execute_fetch_tool(
        self,
        tool_name: str,
        input_args: Dict[str, Any],
    ) -> Any:
        """Execute a WEB/Fetch integration tool."""
        # For PoC, use requests directly
        if tool_name == "fetch":
            url = input_args.get("url")
            if not url:
                return {"error": "URL required"}
            if not is_safe_url(url):
                return {"error": "URL is not safe to fetch"}

            try:
                with httpx.Client(
                    timeout=30,
                    follow_redirects=False,
                    transport=pinned_transport(),
                ) as client:
                    current_url = url
                    for _ in range(MAX_REDIRECTS):
                        # Streamed so a redirect's body is never buffered: the
                        # walk is bounded by MAX_REDIRECTS hops, and client.get()
                        # would read every one of those bodies into memory only
                        # to discard it.
                        with client.stream("GET", current_url) as response:
                            if response.is_redirect:
                                location = str(response.headers.get("location", ""))
                                if not location:
                                    # urljoin(current, "") is current -- the
                                    # arguments in that order, which is what the
                                    # line below evaluates -- so an empty
                                    # Location used to re-request the same URL
                                    # until the cap ran out. Refuse it after one
                                    # request, as the skills loader does.
                                    return {
                                        "error": "Redirect without a Location header"
                                    }
                                next_url = urllib.parse.urljoin(current_url, location)
                                if not is_safe_url(next_url):
                                    return {"error": "Redirected to unsafe URL"}
                                current_url = next_url
                                continue

                            response.raise_for_status()
                            raw, over_cap = _read_capped(response, MAX_FETCH_BODY_BYTES)

                            # Simple HTML to text conversion. Decoded the way
                            # response.text would have, now that the body is
                            # read by the cap rather than buffered whole.
                            content = raw.decode(
                                response.encoding or "utf-8", errors="replace"
                            )
                            max_length = input_args.get("max_length", 10000)
                            if len(content) > max_length:
                                content = content[:max_length] + "... (truncated)"
                            elif over_cap:
                                # Stopped at the ingest cap below max_length:
                                # say so rather than passing a silently short
                                # page off as the whole document.
                                content += "... (truncated)"

                            return {
                                "url": url,
                                "status": response.status_code,
                                "content": content,
                            }
                    return {"error": f"Too many redirects (limit {MAX_REDIRECTS})"}
            except Exception as e:
                return {"error": f"Fetch failed: {e}"}

        return {"error": f"Unknown fetch tool: {tool_name}"}

    def _execute_fs_tool(
        self,
        tool_name: str,
        input_args: Dict[str, Any],
    ) -> Any:
        """Execute a FS/Filesystem integration tool."""
        import os

        base_path = agent_workspace_dir()
        # Refuse a symlinked root instead of resolving it: realpath() on the root
        # itself would make every containment check below compare against the
        # link's target, so a symlink planted here would widen the workspace to
        # whatever it points at rather than being caught as an escape.
        if os.path.islink(base_path):
            return {"error": "Agent workspace must not be a symlink"}
        try:
            os.makedirs(base_path, mode=0o700, exist_ok=True)
        except OSError:
            return {"error": "Agent workspace unavailable"}

        with ExitStack() as stack:
            # Pin the root before checking ownership/mode. All I/O stays relative
            # to this fd so replacing the root pathname cannot redirect a tool.
            use_directory_fds = (
                hasattr(os, "O_DIRECTORY")
                and hasattr(os, "O_NOFOLLOW")
                and {_os_open, os.mkdir} <= os.supports_dir_fd
                and os.listdir in os.supports_fd
            )
            if not use_directory_fds:
                return {"error": "Secure agent workspace access is unavailable"}
            directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            try:
                root_fd = os.open(base_path, directory_flags)
            except OSError:
                return {"error": "Agent workspace unavailable"}
            stack.callback(os.close, root_fd)
            unsafe = _unsafe_workspace_reason(root_fd)
            if unsafe:
                return {"error": f"Agent workspace is not private: {unsafe}"}
            base_path = os.path.realpath(base_path)

            path = input_args.get("path", "")
            if not path:
                return {"error": "Path required"}

            full_path = os.path.realpath(os.path.join(base_path, path))
            if os.path.commonpath([base_path, full_path]) != base_path:
                return {"error": "Path must be within agent workspace"}
            relative_path = os.path.relpath(full_path, base_path)

            try:
                if tool_name not in ("read_file", "write_file", "list_directory"):
                    return {"error": f"Unknown fs tool: {tool_name}"}
                # Resolve existing internal symlinks above, then refuse new ones
                # while walking the relative path, including newly made parents.
                parts = relative_path.split(os.sep)
                parent_fd = root_fd
                for part in parts[:-1]:
                    if tool_name == "write_file":
                        try:
                            os.mkdir(part, dir_fd=parent_fd)
                        except FileExistsError:
                            pass
                    parent_fd = os.open(part, directory_flags, dir_fd=parent_fd)
                    stack.callback(os.close, parent_fd)

                if tool_name == "list_directory":
                    directory_fd = os.open(parts[-1], directory_flags, dir_fd=parent_fd)
                    stack.callback(os.close, directory_fd)
                    return {"path": path, "entries": os.listdir(directory_fd)}

                writing = tool_name == "write_file"
                flags = (
                    os.O_WRONLY | os.O_CREAT | os.O_TRUNC if writing else os.O_RDONLY
                )
                fd = os.open(parts[-1], flags | os.O_NOFOLLOW, 0o666, dir_fd=parent_fd)
                with os.fdopen(fd, "w" if writing else "r") as f:
                    if writing:
                        content = input_args.get("content", "")
                        f.write(content)
                        return {"path": path, "written": len(content)}
                    return {"path": path, "content": f.read()}

            except Exception:
                return {"error": f"{relative_path}: Filesystem operation failed"}

    def _execute_stdio_tool(
        self,
        client: StdioMCPClient,
        tool_name: str,
        input_args: Dict[str, Any],
    ) -> Any:
        """Call a tool on a running stdio server and flatten its text result."""
        path = input_args.get("path")
        if isinstance(path, str) and not os.path.isabs(path):
            # The server resolves relative paths against its cwd, which is
            # deliberately not the workspace; it still confines the result.
            input_args = {
                **input_args,
                "path": os.path.join(agent_workspace_dir(), path),
            }
        try:
            result = client.call(tool_name, input_args)
        except concurrent.futures.TimeoutError:
            return {"error": f"{tool_name}: the filesystem server did not answer"}
        except Exception as e:
            log_failure(
                logger,
                logging.WARNING,
                "stdio_tool_failed",
                e,
                redact=is_tainted(),
                context=f"Stdio tool {tool_name}",
            )
            return {"error": f"{tool_name}: the filesystem server failed"}

        text = "\n".join(
            block.text
            for block in result.content
            if getattr(block, "type", "") == "text"
        )
        if result.is_error:
            # The server names absolute paths; report them workspace-relative,
            # as the built-in executor does.
            for root in {
                os.path.realpath(agent_workspace_dir()),
                agent_workspace_dir(),
            }:
                text = text.replace(root + os.sep, "").replace(root, ".")
            return {"error": text or f"{tool_name}: Filesystem operation failed"}
        return {"content": text}

    def _execute_search_tool(
        self,
        tool_name: str,
        input_args: Dict[str, Any],
    ) -> Any:
        """Execute a SEARCH/Brave integration tool."""
        import os

        api_key = os.environ.get("BRAVE_API_KEY")
        if not api_key:
            return {"error": "Brave API key not configured"}

        if tool_name == "search":
            query = input_args.get("query")
            if not query:
                return {"error": "Query required"}

            count = input_args.get("count", 10)

            try:
                response = httpx.get(
                    "https://api.search.brave.com/res/v1/web/search",
                    params={"q": query, "count": count},
                    headers={"X-Subscription-Token": api_key},
                    timeout=10,
                    # httpx strips only Authorization when a redirect leaves the
                    # origin, so following one would carry the subscription token
                    # to wherever Location points. A JSON search API has no reason
                    # to redirect: treat any 3xx as a failed search instead.
                    follow_redirects=False,
                )
                if response.is_redirect:
                    # Location is chosen by the far end; keep it out of the
                    # result the model reads.
                    return {
                        "error": "Search failed: unexpected redirect "
                        f"(HTTP {response.status_code}) from the search API"
                    }
                response.raise_for_status()
                data = response.json()

                # Extract relevant results
                results = []
                for item in data.get("web", {}).get("results", [])[:count]:
                    results.append(
                        {
                            "title": item.get("title"),
                            "url": item.get("url"),
                            "description": item.get("description"),
                        }
                    )

                return {"query": query, "results": results}

            except httpx.RemoteProtocolError:
                # Raised among others for an unparseable Location, and its
                # message quotes that far-end-chosen text; return a fixed one.
                return {
                    "error": "Search failed: malformed response from the search API"
                }
            except Exception as e:
                return {"error": f"Search failed: {e}"}

        return {"error": f"Unknown search tool: {tool_name}"}

    def disconnect_all(self) -> None:
        """Disconnect from all integrations."""
        with self._lock:
            for conn in self._connections.values():
                if conn.client:
                    conn.client.close()
                if conn.process:
                    try:
                        conn.process.terminate()
                        conn.process.wait(timeout=5)
                    except Exception:
                        conn.process.kill()

            self._connections.clear()
            self._tools_cache.clear()
            self._failures.clear()
