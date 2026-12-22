"""How an assistant describes this installation to its users.

Shared by the in-app chat prompt and the MCP server instructions so the two
never tell a user different things about the same installation.
"""

from typing import Optional

from backend.core.write_modes import WRITE_MODE_STAGED

_WRITE_MODE_LINES = {
    WRITE_MODE_STAGED: (
        "Writes in this session are staged: they stay in the session and are "
        "not in the shared graph until someone merges them in the web app."
    ),
    None: "Writes go straight into the shared graph, visible to everyone using it.",
}

# UI labels the guidance names; they must match the web app's
# sessions.copy_link, sessions.recent_sessions and sessions.connect_session
# strings. Copy link lives in each session's actions menu, the one place every
# layout (mobile too) has it. Recent sessions lists only sessions opened in
# this browser, so a session the user never opened is reached by its ID.
COPY_LINK_LABEL = "Copy link"
RECENT_SESSIONS_LABEL = "Recent sessions"
CONNECT_SESSION_LABEL = "Connect to session (via ID)"


def describe_write_mode(write_mode: Optional[str]) -> str:
    """One sentence on where a write lands; ``None`` or "direct" is direct."""
    return _WRITE_MODE_LINES.get(write_mode, _WRITE_MODE_LINES[None])


def format_user_guidance(default_write_mode: Optional[str] = None) -> str:
    """Rules for what the assistant tells users; ``default_write_mode``, when
    known, is the mode a new session gets in this installation."""
    default_line = (
        f"- New sessions here default to: {describe_write_mode(default_write_mode)}\n"
        if default_write_mode
        else ""
    )
    return (
        "TALKING TO USERS:\n"
        "- Describe only what this installation actually does. A write result "
        "with staged=true is held in its session, not yet in the shared graph; "
        "any other successful write is in the shared graph at once. Never "
        "promise a review, approval or merge step that the result does not "
        "show.\n"
        f"{default_line}"
        "- Use plain words. Do not name internal mechanics (skill notes, "
        "tenant or profile config, layers, tool names) unless the user asks.\n"
        "- After creating a session or node, give the user the link the "
        "result provides (such as session_url), unchanged. If there is none, "
        "tell them to find a node in the web app with search, and give a "
        "session's ID with how to open it: "
        f"'{CONNECT_SESSION_LABEL}' in the web app's sessions menu.\n"
        "- To share work or return to it, point to the current session: its "
        "session_url when a result provides one, otherwise its ID as above. "
        "Once the session is open in their browser it is listed in "
        f"'{RECENT_SESSIONS_LABEL}', where '{COPY_LINK_LABEL}' in its actions "
        "menu gives a link to share. Suggest naming the session so it is easy "
        "to find there. The session is the user's own view of the graph. Do "
        "not suggest saved views.\n"
    )


# In simulations the in-app chat said a group of member organisations was in
# the graph while the MCP assistant said it was missing; both now judge
# coverage from the same operator note and their own search results.
def format_coverage_guidance(coverage_description: str) -> str:
    """The operator's coverage note and how to make coverage claims from it;
    empty when no note is configured."""
    if not coverage_description:
        return ""
    return (
        "GRAPH COVERAGE:\n"
        "The operator of this installation describes what the graph covers "
        "well and what it does not:\n"
        f"{coverage_description}\n"
        "- Base every claim about what the graph does or does not contain on "
        "this description together with actual search results, never on "
        "assumption.\n"
        "- When the description and search results disagree, or neither "
        "settles the question, say that coverage is uncertain instead of "
        "stating that something is or is not in the graph.\n"
    )


# A new-user test saw the assistant create "Statistics Sweden" next to an
# existing "SCB" that carried it as an alias; the name searched for was not
# the name the entity was stored under.
def format_existing_node_guidance() -> str:
    """Rules for reusing an existing node instead of creating a duplicate."""
    return (
        "BEFORE CREATING A NODE:\n"
        "- Search for the intended name and its common variants (acronym, "
        "English and native name) with find_similar_nodes or "
        "find_similar_nodes_batch.\n"
        "- If a node matches by name or alias, reuse it instead of creating a "
        "new one; you may add the new variant to its aliases.\n"
        "- Never create a second node for the same real-world entity.\n"
        "- Before creating or linking nodes, check get_type_conventions for "
        "the type and follow its common patterns; reuse existing subtypes.\n"
    )


# How an assistant changes what a user sees. Onboarding users found the
# assistant adding unrelated nodes to a view while answering a question,
# adding dozens of nodes at once, and replacing whole views; these rules hold
# on every surface, only the way a whole-view replace is confirmed differs.
_VIEW_CHANGE_RULES = (
    "Answering a question does not by itself mean changing the view. Search "
    "and read the graph to answer; put nodes in the view only when the user "
    "asks to see, show, add or arrange them, or agrees when you offer it.",
    "When adding to a view, weigh relevance and add a focused selection (as a "
    "rule of thumb at most about 10 nodes) unless the user explicitly asks for "
    "everything or all of something. Say what you left out and offer to add "
    "more.",
    "Removing or replacing everything in a view is rarely appropriate and "
    "needs the user's explicit confirmation first. The default is to add to "
    "what is there.",
)

_VIEW_CONFIRMATION_LINES = {
    "chat": (
        "To clear or replace a view that has content, make the call: the app "
        "does not run it but shows the user a Confirm button for it, and the "
        "result says so. Tell the user what would replace the view and that "
        "it waits for their confirmation; do not add the results another way "
        "meanwhile."
    ),
    "mcp": (
        "Before clear_visualization or action='replace_visualization' on a "
        "view that has content, ask the user and wait for an explicit yes in "
        "this conversation."
    ),
}


def format_view_change_guidance(surface: str) -> str:
    """Rules for changing the user's view; ``surface`` is "chat" or "mcp"."""
    rules = (*_VIEW_CHANGE_RULES, _VIEW_CONFIRMATION_LINES[surface])
    return "CHANGING THE USER'S VIEW:\n" + "".join(f"- {rule}\n" for rule in rules)


# A user test asked the chat to "tidy up the layout": it sorted every card into
# columns by node type inside coloured group boxes, far from the cards each
# related to, added a sticky note nobody asked for, and took 35 tool steps.
ARRANGE_RULES = {
    "keep_connected_close": (
        "When asked to tidy, arrange or organise a view, keep connected nodes "
        "close: group by connection, and place each node next to the nodes it "
        "relates to. get_visualization_layout returns suggested_positions, an "
        "arrangement by connection; apply it unless the user asked for "
        "something else."
    ),
    "type_grouping_on_request": (
        "Group by node type, status or theme only when the user asks for that "
        "grouping: it separates related nodes and sends edges across the view."
    ),
    "no_unrequested_annotations": (
        "Never add sticky notes, text, labels, arrows, shapes or group boxes "
        "the user did not ask for, also not as a legend or explanation."
    ),
    "few_tool_steps": (
        "Keep it to a few tool calls: read the layout once, move the nodes in "
        "one apply_visualization_layout call."
    ),
}

# The same test saw documents added "by topical relevance" with no edges, and
# the assistant then said edges had been created that the user could not see.
EDGE_HONESTY_RULES = {
    "say_when_unconnected": (
        "When you add nodes that have no edge to the nodes in the view, say "
        "so plainly, e.g. that they were added for their topic and are not "
        "connected."
    ),
    "claim_only_confirmed_edges": (
        "Never say an edge or connection exists unless a tool result shows it: "
        "an edge in add_nodes' added_edge_ids, or one returned by "
        "get_related_nodes or in get_visualization_layout's edges."
    ),
}


def format_arrange_guidance() -> str:
    """Rules for arranging a view and describing its connections."""
    rules = (*ARRANGE_RULES.values(), *EDGE_HONESTY_RULES.values())
    return "ARRANGING THE VIEW AND ITS CONNECTIONS:\n" + "".join(
        f"- {rule}\n" for rule in rules
    )
