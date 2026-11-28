"""The lock on human-curated Skill nodes (ADR 0016 §Security).

A Skill node whose ``metadata.locked`` is true was locked by a person: an
agent may not change, delete, archive or re-attach files to it, nor set or
clear the flag on any Skill node. Every graph write path calls ``check`` with
the node as it stands and as the write leaves it, after its visibility check,
so a hidden node stays not-found.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Optional

SKILL_LOCKED = "skill_locked"
_AGENT_ACTOR_TYPES = ("agent", "ai")
# An LLM assistant acting in a person's chat is an agent too: the person edits
# a locked node directly, not through a tool call, even a confirmed one.
_assistant_turn = ContextVar("skill_lock_assistant_turn", default=False)


class SkillNodeLocked(RuntimeError):
    """An agent's write would change a locked Skill node or a lock flag."""

    code = SKILL_LOCKED

    def __init__(self, node_id: Optional[str]):
        super().__init__(f"Skill node {node_id!r} is locked against agent changes")
        self.node_id = node_id


def _field(node: Any, name: str) -> Any:
    return node.get(name) if isinstance(node, dict) else getattr(node, name, None)


def is_locked(node: Any) -> bool:
    """Whether ``node`` (a Node or its dict) is a Skill node a person locked."""
    if node is None:
        return False
    node_type = _field(node, "type")
    if getattr(node_type, "value", node_type) != "Skill":
        return False
    flag = (_field(node, "metadata") or {}).get("locked")
    return flag is True or (isinstance(flag, str) and flag.strip().lower() == "true")


@contextmanager
def assistant_turn():
    """Mark the writes inside as an in-app chat assistant's."""
    token = _assistant_turn.set(True)
    try:
        yield
    finally:
        _assistant_turn.reset(token)


def agent_actor() -> bool:
    """Whether the current write is an agent's rather than a person's.

    Any one signal is enough: an in-process agent run, a chat or kiosk
    assistant, a message from an MCP client, or a request actor of an agent
    type.
    """
    from backend.core.events.causation import current_agent_mutation_context
    from backend.runtime.authorization import (
        GRAPH_ACTION_MUTATE,
        build_graph_authorization_context,
    )
    from backend.service.attachment_tools import _caller
    from backend.service.mcp_tools import in_mcp_message

    if (
        _assistant_turn.get()
        or _caller.get()[0] in ("agent", "kiosk", "mcp")
        or in_mcp_message()
    ):
        return True
    agent_context = current_agent_mutation_context()
    if agent_context is not None and (agent_context.event_origin or "").startswith(
        "agent:"
    ):
        return True
    actor = build_graph_authorization_context(
        action=GRAPH_ACTION_MUTATE, target="skill_lock"
    ).actor
    return (actor.get("actor_type") or "").lower() in _AGENT_ACTOR_TYPES


def check(before: Any, after: Any) -> None:
    """Raise SkillNodeLocked when an agent's write from ``before`` to ``after``
    (None for an absent or deleted node) touches a locked Skill node or sets
    the lock."""
    if (is_locked(before) or is_locked(after)) and agent_actor():
        raise SkillNodeLocked(_field(before if before is not None else after, "id"))
