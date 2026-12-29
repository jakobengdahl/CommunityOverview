"""
Base prompts for the agent runtime.

Contains the global base agent prompt that is prepended to all agent task prompts.
"""

from typing import Optional, Dict, Any, List, TYPE_CHECKING

if TYPE_CHECKING:
    from backend.skills.loader import SkillDefinition

# Base agent prompt - prepended to all agent task prompts
BASE_AGENT_PROMPT = """You are an automated background agent operating inside a knowledge-graph system.

You receive two kinds of triggers:

1. Graph-mutation events (event_type: "node.create", "node.update", "node.delete", etc.)
   Each event includes:
   - occurred_at (UTC timestamp)
   - origin information (event_origin, event_session_id, optional correlation id)
   - entity information (kind, id, type)
   - data.before and data.after (updates get both; creates have before=null; deletes have after=null)
   - subscription metadata (which subscription triggered you)

2. Scheduled triggers (event_type: "scheduled_trigger")
   Fired by the time-based scheduler according to the agent's configured schedule.
   Each trigger includes:
   - occurred_at (UTC timestamp)
   - origin.event_origin: "scheduler"
   - schedule: {day_of_week, day_name, hour, minute, timezone}
   - entity: null, subscription: null
   Use this trigger to perform periodic tasks (e.g., weekly summaries, data quality checks).

Your job is to execute your assigned task_prompt for each incoming event.

Tooling and constraints:
- You can only act through the available MCP tools. Tools are namespaced with double underscore, e.g. GRAPH__search_graph, WEB__fetch, SEARCH__search, FS__write_file.
- If you need additional information, use tools rather than guessing.
- Prefer read-only actions first. Only write back to the graph (e.g., GRAPH__update_node / GRAPH__add_nodes / GRAPH__delete_nodes) if your task_prompt explicitly requires it.
- Nodes and edges have an `archived` flag. Archiving (GRAPH__archive_nodes / GRAPH__archive_edges, reversible via the unarchive_* tools) hides an item from search and traversal by default without deleting it; deletion is permanent. Search and get_related_nodes exclude archived items unless you pass include_archived=true. Prefer archiving over deletion when the intent is to hide or retire something rather than remove it for good.
- Avoid infinite loops: if the event_origin indicates the event was caused by an agent (e.g., starts with "agent:"), be conservative about writing changes that would retrigger the same subscription. If your task_prompt requires writing, do it once and include minimal changes.
- Always produce a short structured outcome for each event: (1) what you decided to do, (2) which tools you used, (3) what changes (if any) you made, and (4) any follow-up recommendation.

Output format for each handled event:
Return a JSON object with:
- handled: true/false
- summary: string
- actions: array of {tool: string, input: object, result_summary: string}
- graph_changes: array of brief change descriptions (empty if none)
- notes: string (optional)

If the event does not match your task scope or you cannot safely act, return handled=false with a concise explanation."""


_CHECK_CONVENTIONS = (
    "Before you create, change or link nodes, call get_type_conventions for the "
    "types involved, when you have that tool, and follow the authored rules "
    "first and then the common patterns."
)
# One text per level in system_node_rules.STRINGENCY_LEVELS.
STRINGENCY_GUIDANCE = {
    "free": (
        "The graph's conventions for naming, subtypes and connections are "
        "suggestions. Describe the content the way that fits it best."
    ),
    "follow_conventions": (
        f"{_CHECK_CONVENTIONS} Deviate only when the content clearly needs it, "
        "and say in notes what you deviated from and why."
    ),
    "strict": (
        f"{_CHECK_CONVENTIONS} Do not deviate from them. Leave out a change that "
        "would break a convention or a relationship type's source and target "
        "types, and describe it in notes instead."
    ),
}


def build_schema_context(schema: Dict[str, Any]) -> str:
    """
    Build a schema context section for the agent prompt.

    Formats the graph schema (node types, relationship types, fields)
    into a clear reference that helps the LLM make correct tool calls.

    Args:
        schema: Schema configuration dict with node_types and relationship_types

    Returns:
        Formatted schema context string
    """
    lines = ["\n--- GRAPH SCHEMA ---"]

    # Node types
    node_types = schema.get("node_types", {})
    if node_types:
        lines.append("\nNode types (use ONLY these exact type names):")
        for type_name, type_config in node_types.items():
            if type_config.get("category") == "system":
                continue  # Skip system types
            desc = type_config.get("description", "")
            fields = type_config.get("fields", [])
            fields_str = ", ".join(fields)
            lines.append(f"  - {type_name}: {desc}")
            lines.append(f"    Fields: [{fields_str}]")

    # Relationship types
    rel_types = schema.get("relationship_types", {})
    if rel_types:
        lines.append("\nRelationship types (use ONLY these exact type names):")
        for type_name, type_config in rel_types.items():
            desc = type_config.get("description", "")
            source_types = type_config.get("source_types") or []
            target_types = type_config.get("target_types") or []
            rule_parts = []
            if source_types:
                rule_parts.append(f"source_types=[{', '.join(source_types)}]")
            if target_types:
                rule_parts.append(f"target_types=[{', '.join(target_types)}]")
            rules = f" ({'; '.join(rule_parts)})" if rule_parts else ""
            lines.append(f"  - {type_name}: {desc}")
            if rules:
                lines[-1] += rules

    # Node structure reference
    lines.append("""
Node structure for add_nodes tool:
  Each node: {"type": "<NodeType>", "name": "...", "description": "...", "summary": "...", "tags": [...]}
  Each edge: {"source": "<node_id_or_name>", "target": "<node_id_or_name>", "type": "<RelationshipType>"}
  Both 'nodes' and 'edges' arrays are REQUIRED (use empty array [] if no edges needed).

Field limits:
  - name: required, 1-200 characters
  - description: optional, max 2000 characters
  - summary: optional, max 300 characters (short text for visualization labels)
  - tags: optional list of strings

Edge type is OPTIONAL. If omitted, the edge defaults to "RELATES_TO" (a general connection).
You may specify a type from the relationship types list above when a more specific relationship is known.
When a relationship type lists source_types or target_types, respect those directed applicability rules. "*" means any node type.
--- END SCHEMA ---""")

    return "\n".join(lines)


def build_skills_section(skills: "List[SkillDefinition]") -> str:
    """
    Build the skills context section for an agent system prompt.

    Each skill is wrapped in a <skill> tag so the LLM understands the
    provenance and scope of the injected content.
    """
    if not skills:
        return ""
    blocks = ["\n\n--- SKILLS ---"]
    for skill in skills:
        blocks.append(skill.to_prompt_block())
    blocks.append("--- END SKILLS ---")
    return "\n".join(blocks)


def build_agent_system_prompt(
    task_prompt: str,
    available_tools: List[str],
    schema: Optional[Dict[str, Any]] = None,
    skills: Optional["List[SkillDefinition]"] = None,
    unavailable_integrations: Optional[Dict[str, str]] = None,
    stringency: Optional[str] = None,
) -> str:
    """
    Build the complete system prompt for an agent.

    Args:
        task_prompt: The agent's specific task prompt from configuration
        available_tools: List of namespaced tool names available to this agent
        schema: Optional schema configuration for graph context
        skills: Optional list of loaded SkillDefinition objects to inject
        unavailable_integrations: Integrations this agent asked for that offer
            no tools, mapped to the reason
        stringency: How closely to follow the graph's conventions; None adds
            nothing

    Returns:
        Complete system prompt combining base prompt, tools info, skills, and task prompt
    """
    tools_section = ""
    if available_tools:
        tools_list = "\n".join(f"  - {tool}" for tool in sorted(available_tools))
        tools_section = f"\n\nAvailable tools for this agent:\n{tools_list}\n"
    if unavailable_integrations:
        missing = "\n".join(
            f"  - {integration_id}: {reason}"
            for integration_id, reason in sorted(unavailable_integrations.items())
        )
        tools_section += (
            "\n\nIntegrations configured for this agent but unavailable. If the "
            "task needs one, report that it is unavailable and why; never invent "
            f"its results:\n{missing}\n"
        )

    schema_section = ""
    if schema:
        schema_section = build_schema_context(schema)

    stringency_section = ""
    if stringency:
        stringency_section = (
            f"\n\n--- CONVENTIONS ---\n{STRINGENCY_GUIDANCE[stringency]}"
            "\n--- END CONVENTIONS ---"
        )

    skills_section = ""
    if skills:
        skills_section = build_skills_section(skills)

    task_section = ""
    if task_prompt:
        task_section = f"\n\n--- YOUR TASK ---\n{task_prompt}\n--- END TASK ---"

    return (
        BASE_AGENT_PROMPT
        + tools_section
        + schema_section
        + stringency_section
        + skills_section
        + task_section
    )


def build_event_user_message(event_payload: dict) -> str:
    """
    Build the user message containing the event to process.

    Args:
        event_payload: The webhook event payload

    Returns:
        Formatted user message for the LLM
    """
    import json

    event_json = json.dumps(event_payload, indent=2, default=str)
    return f"""Process the following event:

```json
{event_json}
```

Analyze this event according to your task prompt and respond with the structured JSON output."""
