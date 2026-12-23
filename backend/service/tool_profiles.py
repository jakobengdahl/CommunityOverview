"""Tool profiles an MCP client selects with ``?tools=<profile>`` on its address.

A profile shortens the tool list a client loads. It is not access control: every
call is authorized the same way, and a tool the profile leaves out still runs
when called by name.
"""

from typing import Optional

from starlette.datastructures import QueryParams

TOOLS_PARAMETER = "tools"
# ASGI scope key holding the profile of the request that opened an SSE stream,
# whose later messages arrive on an address without the parameter.
OPENING_PROFILE_KEY = "mcp_opening_tool_profile"

FULL = "full"
CORE = "core"
PROFILES = (FULL, CORE)

CORE_TOOLS = frozenset(
    {
        # Read
        "search_graph",
        "get_node_details",
        "get_related_nodes",
        "find_similar_nodes",
        "find_similar_nodes_batch",
        "describe_graph",
        "get_graph_stats",
        "get_schema",
        "get_subtypes",
        "get_type_conventions",
        # Write
        "add_nodes",
        "update_node",
        "batch_update_nodes",
        "update_edge",
        "delete_nodes",
        "delete_edges",
        "archive_nodes",
        "archive_edges",
        "unarchive_nodes",
        "unarchive_edges",
    }
)
# Registered only where the skills fallback is on; the instructions name them.
SKILL_TOOLS = frozenset({"list_skills", "get_skill"})

CORE_INSTRUCTIONS = """
TOOL PROFILE:
- This connection lists only the core tools for reading and editing nodes and edges.
  Creating sessions, arranging a view, annotations and the graph widget need a connection
  with the full tool list; say so if the user asks for them. Every rule above about asking
  before changing or replacing a view still applies.
- A write that names no session goes to the shared graph at once, whatever the default for
  new sessions is. Tell the user that before a write they may expect to review first.
"""


UNKNOWN_PROFILE_MESSAGE = f"'{TOOLS_PARAMETER}' must be one of: {', '.join(PROFILES)}"


class UnknownToolProfile(ValueError):
    """The address names no profile this server has, or more than one."""


def requested_profile(query_string: bytes) -> str:
    """The profile a query string selects; ``full`` when it names none."""
    named = set(
        QueryParams(query_string.decode("latin-1")).getlist(TOOLS_PARAMETER)
    ) or {FULL}
    profile = named.pop()
    if named or profile not in PROFILES:
        raise UnknownToolProfile(UNKNOWN_PROFILE_MESSAGE)
    return profile


def _message_profile(request) -> Optional[str]:
    scope = getattr(request, "scope", None)
    if scope is None:
        return FULL
    return scope.get(OPENING_PROFILE_KEY) or requested_profile(
        scope.get("query_string", b"")
    )


async def tool_profile_middleware(context, call_next):
    """Shorten ``tools/list`` and adapt the instructions to the client's profile."""
    result = await call_next(context)
    if context.method not in ("tools/list", "initialize", "server/discover"):
        return result
    if _message_profile(context.request) != CORE:
        return result
    if context.method == "tools/list":
        listed = CORE_TOOLS | SKILL_TOOLS
        tools = [tool for tool in result["tools"] if tool["name"] in listed]
        return {**result, "tools": tools}
    return {
        **result,
        "instructions": (result.get("instructions") or "") + CORE_INSTRUCTIONS,
    }
