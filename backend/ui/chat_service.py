"""
ChatService - Wraps ChatProcessor and integrates with GraphService.

This module provides chat functionality by:
- Using ChatProcessor for LLM interactions
- Routing tool calls through GraphService (not direct graph access)
- Supporting multiple LLM providers (OpenAI, Claude)
- Loading and injecting skills for expert agents (Phase 3)

All graph mutations MUST go through GraphService to ensure
consistency and proper validation.
"""

from typing import List, Dict, Any, Optional, Callable, Iterable
import asyncio
import copy
import functools
import contextvars
import inspect
import logging
import json
import re
import secrets
import threading
import time
from datetime import datetime, timezone

from backend.config.config_loader import build_session_url
from backend.core import layer_store, system_node_rules
from backend.core.session_annotations import group_member_origins
from backend.core.session_manager import ASSISTANT_ACTORS
from backend.core.session_store import is_valid_session_id
from backend.core.storage_search import MATCH_MODE_SUBSTRING
from backend.core.write_modes import WRITE_MODE_STAGED
from backend.runtime import session_context
from backend.runtime.authorization import GRAPH_ACTION_MUTATE, GRAPH_ACTION_READ
from backend.service.access import authorize_graph_access
from backend.llm.llm_providers import provider_max_tokens
from backend.llm.user_guidance import describe_write_mode
from backend.ui.chat_logic import (
    VIEW_SESSION_TOOLS,
    VIEW_SESSION_WRITE_TOOLS,
    ChatProcessor,
    run_on_event_loop,
)
from backend.service import GraphService
from backend.service.system_nodes import SYSTEM_CREATE_MODELS, make_system_create_tools
from backend.skills import lock as skill_lock
from backend.runtime.attachment_access import (
    attachment_content_enabled,
    validate_attachment_setting,
)

from backend.runtime.authorization import request_authenticated_principal
from backend.ui.attachment_confirmation import (
    REASON_VIEW_REPLACE,
    confirmation_outcome,
    pending_actions,
    refusal,
    request_actor,
)
from backend.ui import (
    agent_stringency,
    content_fixes,
    conversation_state as conversation_states,
)

logger = logging.getLogger(__name__)

# Per request: concurrent chats share one ChatService.
_request_federation_depth: contextvars.ContextVar[Optional[int]] = (
    contextvars.ContextVar("chat_request_federation_depth", default=None)
)


_LAYOUT_FIELDS = ("positions", "deltas")
_KEPT_MESSAGE = (
    "Cards that were already in the user's view stay where they are; only "
    "cards added this turn can be moved. Pass rearrange_existing=true only "
    "when the user asked to rearrange the view."
)


def _without_moves_of(kwargs: Dict, locked: set) -> tuple:
    """A layout call's arguments without moves of the ``locked`` cards, and
    the ids left out."""
    kept: List[str] = []
    out = dict(kwargs)
    for field in _LAYOUT_FIELDS:
        moves = kwargs.get(field)
        if isinstance(moves, dict):
            kept += [node_id for node_id in moves if node_id in locked]
            out[field] = {k: v for k, v in moves.items() if k not in locked}
    return out, kept


# The view tools that can move cards already in the view.
_MOVING_TOOLS = ("apply_visualization_layout", "create_group_annotation")


def _existing_kept(kept: List[str]) -> Dict:
    return {
        "success": False,
        "error": "existing_cards_kept",
        "kept_in_place": kept,
        "message": _KEPT_MESSAGE,
    }


class ChatService:
    """
    High-level chat service that handles user conversations.

    This class wraps ChatProcessor and ensures all graph operations
    go through the provided GraphService instance.

    Key responsibilities:
    - Process chat messages through LLM providers
    - Execute tool calls via GraphService methods
    - Handle conversation history
    - Support multiple LLM providers

    Note: This class does NOT access GraphStorage directly.
    All graph operations go through GraphService.
    """

    def __init__(
        self,
        graph_service: GraphService,
        *,
        assistant_attachment_access: str = "off",
        conversation_registry=None,
        skill_provider=None,
    ):
        """
        Initialize ChatService with a GraphService instance.

        Args:
            graph_service: The GraphService instance to use for all graph operations
        """
        self._conversation_registry = conversation_registry
        self._assistant_attachment_access = validate_attachment_setting(
            assistant_attachment_access, "ASSISTANT_ATTACHMENT_ACCESS"
        )
        self._graph_service = graph_service
        # The app's GraphSkillProvider; expert Skill nodes are read through it.
        self._skill_provider = skill_provider

        # Build tools map that routes to GraphService methods
        self._tools_map = self._build_tools_map()
        # The MCP layout/annotation tools, bound per request to the chat's
        # session (attach_view_session_tools).
        self._view_session_tools: Dict[str, Callable] = {}

        # Create the underlying ChatProcessor with our tools map
        self._processor = ChatProcessor(
            self._tools_map, authorization_hook=graph_service.authorization_hook
        )
        # Cache for resolved AKC configs — avoids repeated 500-node scans within a session.
        # Keyed by short_name; value is (prefix, perms, collect_responses) from
        # _resolve_collection.
        self._collection_cache: Dict[str, tuple] = {}
        # Identity of the resolved AKC node, keyed by short_name: {"id", "name"}.
        # Used by save_collection_response to link responses back to their collection.
        self._collection_nodes: Dict[str, Dict[str, Any]] = {}

        # Expert agent registry — populated by load_expert_skills() at startup.
        self._expert_contexts: Dict[str, str] = {}
        # Stage 1: skill metadata (frontmatter only, no body content).
        self._expert_skills: Dict[str, List] = {}  # List[SkillMetadata]
        # Stage 2: full skill content, populated lazily on first _build_expert_context call.
        self._expert_skills_full: Dict[str, List] = {}  # List[SkillDefinition]
        # Shared SkillsLoader instance — holds the raw-text cache for Stage 1→2 promotion.
        self._skills_loader = None

    def _build_tools_map(self) -> Dict[str, Callable]:
        """
        Build a mapping from tool names to GraphService methods.

        All tool calls are routed through GraphService to ensure
        proper validation and consistency.

        Returns:
            Dict mapping tool names to callable methods
        """
        return {
            **make_system_create_tools(self._graph_service),
            **(
                {
                    "list_node_attachments": self._graph_service.attachment_tool_list,
                    "read_node_attachment": self._graph_service.attachment_tool_read,
                    "search_node_attachments": self._graph_service.attachment_tool_search,
                    "add_node_attachment": self._graph_service.attachment_tool_add,
                    "delete_node_attachment": self._graph_service.attachment_tool_delete,
                }
                if self._graph_service.attachment_settings is not None
                else {}
            ),
            "search_graph": self._search_graph_tool,
            "get_node_details": self._graph_service.get_node_details,
            "get_related_nodes": self._graph_service.get_related_nodes,
            "find_similar_nodes": self._graph_service.find_similar_nodes,
            "find_similar_nodes_batch": self._graph_service.find_similar_nodes_batch,
            # The assistant may name new nodes with placeholder ids.
            "add_nodes": functools.partial(
                self._graph_service.add_nodes, assign_ids=True
            ),
            "update_node": self._graph_service.update_node,
            "delete_nodes": self._graph_service.delete_nodes,
            "delete_edges": self._graph_service.delete_edges,
            "archive_nodes": self._graph_service.archive_nodes,
            "unarchive_nodes": self._graph_service.unarchive_nodes,
            "archive_edges": self._graph_service.archive_edges,
            "unarchive_edges": self._graph_service.unarchive_edges,
            "list_node_types": self._graph_service.list_node_types,
            "get_subtypes": self._graph_service.get_subtypes,
            "get_type_conventions": self._graph_service.get_type_conventions,
            "get_graph_stats": self._graph_service.get_graph_stats,
            "list_visualization_sessions": self._list_visualization_sessions,
            "get_schema": self._graph_service.get_schema,
            "get_presentation": self._graph_service.get_presentation,
        }

    def attach_view_session_tools(self, mcp_tools_map: Dict[str, Callable]) -> None:
        """Use the MCP tools (register_mcp_tools' map) for VIEW_SESSION_TOOLS.

        They keep the MCP session scoping, authorization and refusals; the chat
        only binds their ``session_id`` to the session it is attached to.
        """
        self._view_session_tools = {
            name: mcp_tools_map[name]
            for name in VIEW_SESSION_TOOLS
            if name in mcp_tools_map
        }

    def _bind_view_session_tools(
        self, session_id: str, existing_ids: Optional[Iterable[str]] = None
    ) -> Dict[str, Callable]:
        """VIEW_SESSION_TOOLS acting in *session_id*, without a session_id parameter.

        ``existing_ids`` are the cards in the user's view when the turn began:
        apply_visualization_layout and a create_group_annotation that moves a
        group leave them where they are unless the call passes
        ``rearrange_existing`` (the user asked to rearrange the view).
        """
        locked = set(existing_ids or [])
        bound = {}
        for name, func in self._view_session_tools.items():
            signature = inspect.signature(func)

            def call(_func=func, _name=name, **kwargs):
                kept: List[str] = []
                rearrange = (
                    _name in _MOVING_TOOLS
                    and kwargs.pop("rearrange_existing", False) is True
                )
                if _name == "apply_visualization_layout" and not rearrange:
                    kwargs, kept = _without_moves_of(kwargs, locked)
                    if kept and not any(kwargs.get(f) for f in _LAYOUT_FIELDS):
                        return _existing_kept(kept)
                if _name == "create_group_annotation" and not rearrange:
                    carried = self._group_move_carries(session_id, kwargs) & locked
                    if carried:
                        return _existing_kept(sorted(carried))
                created = (
                    _name in VIEW_SESSION_WRITE_TOOLS
                    and self._materialize_view_session(session_id, _name)
                )
                seq_before = (
                    self._session_seq(session_id)
                    if _name in VIEW_SESSION_WRITE_TOOLS
                    else None
                )
                try:
                    result = _func(session_id=session_id, **kwargs)
                except Exception:
                    if created:
                        self._discard_materialized_session(session_id)
                    raise
                if (
                    created
                    and isinstance(result, dict)
                    and (result.get("error") or result.get("success") is False)
                ):
                    self._discard_materialized_session(session_id)
                if seq_before is not None and isinstance(result, dict):
                    activity_ids = self._assistant_activity_since(
                        session_id, seq_before
                    )
                    if activity_ids:
                        result = {**result, "activity_ids": activity_ids}
                if kept and isinstance(result, dict) and result.get("success"):
                    result = {**result, "kept_in_place": kept, "message": _KEPT_MESSAGE}
                if (
                    _name == "add_nodes_to_session"
                    and isinstance(result, dict)
                    and isinstance(result.get("added"), list)
                ):
                    # A card the browser already shows may not be stored yet
                    # (its own add still in flight): it is not new to the view.
                    shown = [n for n in result["added"] if n in locked]
                    if shown:
                        result = {
                            **result,
                            "added": [n for n in result["added"] if n not in locked],
                            "already_in_view": shown,
                        }
                return result

            parameters = [
                p for p in signature.parameters.values() if p.name != "session_id"
            ]
            if name in _MOVING_TOOLS:
                parameters.append(
                    inspect.Parameter(
                        "rearrange_existing",
                        inspect.Parameter.KEYWORD_ONLY,
                        default=False,
                    )
                )
            call.__name__ = name
            call.__signature__ = signature.replace(parameters=parameters)
            bound[name] = call
        return bound

    def _session_seq(self, session_id: str) -> int:
        manager = self._graph_service.session_gate.session_manager
        session = (
            manager.get_session(session_id)
            if manager is not None and is_valid_session_id(session_id)
            else None
        )
        return session.seq if session is not None else 0

    def _assistant_activity_since(self, session_id: str, seq: int) -> List[str]:
        """Ids of the undoable assistant activity records written after *seq*.

        A bound tool runs whole on the event loop, so every record past the
        seq read before it is that call's own."""
        manager = self._graph_service.session_gate.session_manager
        session = manager.get_session(session_id) if manager is not None else None
        if session is None:
            return []
        ids = []
        for record in reversed(session.activity_log):
            if record.get("seq", 0) <= seq:
                break
            if record.get("actor") in ASSISTANT_ACTORS and record.get("inverse_op"):
                ids.append(record["id"])
        return ids[::-1]

    def _cards_in_view(
        self, session_id: str, visible_node_ids: Optional[List[str]]
    ) -> set:
        """The cards in the view as the turn begins: the stored session's, and
        those the browser reports (it may hold some it has not saved yet)."""
        cards = set(visible_node_ids or [])
        manager = self._graph_service.session_gate.session_manager
        session = (
            manager.get_session(session_id)
            if manager is not None and is_valid_session_id(session_id)
            else None
        )
        if session is not None:
            cards.update(session.state.get("node_refs", []))
        return cards

    def _group_move_carries(self, session_id: str, kwargs: Dict) -> set:
        """The cards a create_group_annotation call would carry along: the
        members a moved group keeps (session_store rebases only the others)."""
        group_id = kwargs.get("annotation_id")
        manager = self._graph_service.session_gate.session_manager
        if not isinstance(group_id, str) or manager is None:
            return set()
        session = manager.get_session(session_id)
        if session is None:
            return set()
        origins = {
            member: origin
            for member, origin in group_member_origins(
                session.state.get("annotations", [])
            ).items()
            if origin[0] == group_id
        }
        if not origins:
            return set()
        _, old_x, old_y = next(iter(origins.values()))
        try:
            moved = float(kwargs.get("x")) != old_x or float(kwargs.get("y")) != old_y
        except (TypeError, ValueError):
            return set()
        if not moved:
            return set()
        members = kwargs.get("member_node_ids")
        kept = set(origins) if members is None else set(origins) & set(members)
        return kept

    def _materialize_view_session(self, session_id: str, tool_name: str) -> bool:
        """Store a session the browser holds but has not saved yet.

        A browser stores its session only on its first non-empty save, so a
        chat that fills an empty view in the same turn would find no session to
        arrange. Materialising it is what that first save does; a refused
        caller, a retired id or an unreadable store is left to the tool to
        answer. Returns whether a session was stored.
        """
        manager = self._graph_service.session_gate.session_manager
        if (
            manager is None
            or not is_valid_session_id(session_id)
            or manager.get_session(session_id) is not None
            or manager.write_modes.store_holds_unreadable_records()
            or manager.write_modes.staged_status(session_id)
            == layer_store.STATUS_RETIRED
            or authorize_graph_access(
                self._graph_service.authorization_hook,
                action=GRAPH_ACTION_MUTATE,
                target=tool_name,
            )
        ):
            return False
        return manager.get_or_create(session_id)[1]

    def _discard_materialized_session(self, session_id: str) -> None:
        """Remove the session a failed write materialised: the MCP tool it
        stands in for stores nothing when it refuses. Nothing else interleaves,
        since the bound tool runs on the event loop thread."""
        self._graph_service.session_gate.session_manager.discard_copy(
            session_id, staged=False
        )

    def _list_visualization_sessions(self) -> Dict[str, Any]:
        denied = authorize_graph_access(
            self._graph_service.authorization_hook,
            action=GRAPH_ACTION_READ,
            target="list_visualization_sessions",
        )
        if denied:
            return denied
        manager = self._graph_service.session_gate.session_manager
        if manager is None:
            return {"success": False, "error": "Session manager not available"}
        sessions = [
            {
                "session_id": meta["id"],
                "name": meta.get("name"),
                "session_url": build_session_url(meta["id"]),
            }
            for meta in manager.list_sessions()
            if not authorize_graph_access(
                self._graph_service.authorization_hook,
                action=GRAPH_ACTION_READ,
                target="get_visualization_session",
                session_id=meta["id"],
            )
        ]
        return {"success": True, "sessions": sessions, "count": len(sessions)}

    def _search_graph_tool(
        self,
        query: str,
        node_types: Optional[List[str]] = None,
        limit: int = 50,
        action: Optional[str] = None,
        federation_depth: Optional[int] = None,
        include_archived: bool = False,
        match_mode: str = MATCH_MODE_SUBSTRING,
        semantic: bool = False,
    ) -> Dict[str, Any]:
        effective_depth = (
            federation_depth
            if federation_depth is not None
            else _request_federation_depth.get()
        )
        return self._graph_service.search_graph(
            query=query,
            node_types=node_types,
            limit=limit,
            action=action,
            federation_depth=effective_depth,
            include_archived=include_archived,
            match_mode=match_mode,
            semantic=semantic,
        )

    # ------------------------------------------------------------------
    # Expert agent skills loading
    # ------------------------------------------------------------------

    async def load_expert_skills(self, experts: list, skills_config) -> None:
        """
        Progressive skill loading (Stage 1 → Stage 2) for all configured expert agents.

        Stage 1: fetches YAML frontmatter only (SkillMetadata), stored in
        _expert_skills.  Stage 2: immediately promotes each set of metadata
        to full SkillDefinition objects (with body content) using the shared
        SkillsLoader text cache, so no additional HTTP round-trips are needed.
        Full content is stored in _expert_skills_full and used by
        _build_expert_context() at request time without any async work.

        Both stages run in this async context, eliminating any need to spawn
        a new event loop inside synchronous request handlers.

        Clears all expert state before loading so that experts removed from
        config are not retained across reloads.

        Args:
            experts: List of ExpertAgentConfig objects
            skills_config: SkillsConfig to use for the loader
        """
        from backend.skills.graph import GraphSkillProvider
        from backend.skills.loader import SkillsLoader

        provider = self._skill_provider or GraphSkillProvider(
            self._graph_service.storage
        )
        # Clear stale state from any previous load (handles config reload)
        self._expert_contexts.clear()
        self._expert_skills.clear()
        self._expert_skills_full.clear()

        self._skills_loader = SkillsLoader(skills_config)
        for expert in experts:
            self._expert_contexts[expert.id] = expert.system_context
            if expert.skills_urls:
                try:
                    # Stage 1: frontmatter only (text cached for Stage 2)
                    metas = await self._skills_loader.load_metadata_from_urls(
                        expert.skills_urls
                    )
                    self._expert_skills[expert.id] = metas
                    # Stage 2: full content — uses text cache, no extra HTTP requests
                    full_skills = await self._skills_loader.load_full_skills(metas)
                    self._expert_skills_full[expert.id] = full_skills
                    logger.info(
                        "Expert %s: loaded %d skill(s) from %d URL(s)",
                        expert.id,
                        len(full_skills),
                        len(expert.skills_urls),
                    )
                except Exception as exc:
                    logger.warning("Expert %s: skills load failed: %s", expert.id, exc)
                    self._expert_skills[expert.id] = []
                    self._expert_skills_full[expert.id] = []
            else:
                self._expert_skills[expert.id] = []
                self._expert_skills_full[expert.id] = []
            for node_id in getattr(expert, "skill_node_ids", []):
                try:
                    skill = provider.skill_definition(
                        node_id, skills_config.max_skill_body_chars
                    )
                except Exception as exc:
                    logger.warning(
                        "Expert %s: Skill node load failed: %s", expert.id, exc
                    )
                    continue
                if skill is not None:
                    self._expert_skills_full[expert.id].append(skill)

    def load_expert_skills_sync(self, experts: list, skills_config) -> None:
        """Synchronous wrapper for startup use outside an async context."""
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(self.load_expert_skills(experts, skills_config))
        finally:
            loop.close()

    def _build_expert_context(self, expert_agent_id: str) -> Optional[str]:
        """
        Build the extra system context string for a given expert agent.

        Full skill content is pre-loaded by load_expert_skills() at startup
        and stored in _expert_skills_full — this method is purely a read.

        Returns None if the ID is unknown, or a combined string of:
          - expert's system_context (if set)
          - skills section (if skills were loaded for this expert)
        """
        if expert_agent_id not in self._expert_contexts:
            logger.debug("Unknown expert_agent_id: %s", expert_agent_id)
            return None

        from backend.agents.prompts import build_skills_section
        from backend.skills.loader import SkillDefinition

        parts: List[str] = []
        ctx = self._expert_contexts.get(expert_agent_id, "")
        if ctx:
            parts.append(ctx)

        # Full skills pre-populated by load_expert_skills().
        # Fall back to _expert_skills if items are already SkillDefinition
        # (test-compat: tests may set _expert_skills directly).
        full_skills = self._expert_skills_full.get(expert_agent_id)
        if full_skills is None:
            items = self._expert_skills.get(expert_agent_id, [])
            full_skills = [s for s in items if isinstance(s, SkillDefinition)]
        if full_skills:
            parts.append(build_skills_section(full_skills))

        return "\n\n".join(parts) if parts else None

    # ------------------------------------------------------------------

    @property
    def graph_service(self) -> GraphService:
        """Access the underlying GraphService."""
        return self._graph_service

    @property
    def provider_type(self) -> str:
        """Get the current LLM provider type (openai or claude)."""
        return self._processor.provider_type

    @staticmethod
    def _normalize_tool_allowlist(raw: Any) -> Optional[List[str]]:
        """Normalize a collection's configured tool allowlist.

        Returns None (unrestricted — all tools available) when the value is unset,
        not a list, or empty after filtering. Otherwise returns the list of
        non-empty string tool names. Mirrors the AIAgent model where a falsy
        allowlist means "no restriction" rather than "no tools".
        """
        if not isinstance(raw, list):
            return None
        names = [t for t in raw if isinstance(t, str) and t]
        return names or None

    def _resolve_collection(self, short_name: str, *, fresh=False) -> tuple:
        """Resolve an AKC short_name → (system_prompt_prefix, permissions_dict, collect_responses).

        Returns:
          - (prefix, perms, collect_responses) on success — `prefix` and `perms` are
            non-None; `perms` may be {} if no permissions are configured (enforced tools
            still installed, all writes denied). `collect_responses` defaults to True
            unless the collection metadata sets `collect_responses` to false.
          - (None, None, True) when short_name is not found — no enforcement applied.
            Not cached so a collection created after first miss is picked up immediately.
          - ("", {}, True) on exception — fail-closed; enforced tools installed, all
            node writes denied. Not cached so transient errors are retried on the next
            message.
          - ("", {}, False) when the caller may not read collections — fail-closed as
            above, and no save_collection_response tool, so the assistant cannot
            write at all. Not cached.

        permissions_dict maps node_type → {"create": bool, "update": bool, "delete": bool}.
        Successful lookups are cached on this instance to avoid repeated 500-node scans;
        a cached entry is served only to a caller who may read the collection node.
        """
        try:
            cached = None if fresh else self._collection_cache.get(short_name)
            if cached is not None:
                # The cache is shared by every caller: serve it only to a caller
                # who may read the collection node, else resolve again as them.
                node_id = self._collection_nodes.get(short_name, {}).get("id")
                if node_id and (
                    self._graph_service.get_node_details(node_id).get("success")
                    is not False
                ):
                    return cached
            result = self._graph_service.search_graph(
                query="", node_types=["ActiveKnowledgeCollection"], limit=500
            )
            if result.get("success") is False:
                # The caller may not read collections: fail closed with no
                # writes at all rather than treating it as "not found", which
                # would drop the collection's write restrictions.
                logger.warning(
                    "AKC short_name %r could not be resolved: %s",
                    short_name,
                    result.get("error_code") or result.get("error"),
                )
                return ("", {}, False)
            nodes = result.get("nodes", [])
            found = False
            for node in nodes:
                meta = node.get("metadata") or {}
                if meta.get("short_name") == short_name:
                    found = True
                    # Whether the CollectionResponse should be linked to every node
                    # created or updated during a run. Consumed by the collection
                    # response tool (via _collection_nodes), not by process_message,
                    # so it is stored alongside the collection identity rather than
                    # returned in the resolution tuple. Set in one step: a concurrent
                    # chat's worker thread reads this entry.
                    link_results = meta.get("link_results", True)
                    self._collection_nodes[short_name] = {
                        "id": node.get("id"),
                        "name": node.get("name") or short_name,
                        "tool_allowlist": self._normalize_tool_allowlist(
                            meta.get("tool_allowlist")
                        ),
                        "link_results": link_results is None or bool(link_results),
                    }
                    raw_perms = meta.get("node_type_permissions") or {}
                    # Guard against individual null entries in the permissions dict
                    perms = {k: (v or {}) for k, v in raw_perms.items()}

                    lines = ["COLLECTION MODE INSTRUCTIONS:"]
                    if meta.get("prompt"):
                        lines.append(meta["prompt"])
                        lines.append("")

                    perm_entries = list(perms.items())
                    any_permitted = any(
                        ops.get(op)
                        for _, ops in perm_entries
                        for op in ("create", "update", "delete")
                    )
                    if any_permitted:
                        lines.append("PERMITTED OPERATIONS:")
                        for node_type, ops in perm_entries:
                            allowed = [
                                op
                                for op in ("create", "update", "delete")
                                if ops.get(op)
                            ]
                            if allowed:
                                lines.append(f"- {node_type}: {', '.join(allowed)}")
                    else:
                        lines.append(
                            "PERMITTED OPERATIONS: none — do not create, update, or delete any nodes."
                        )
                    lines.append("")
                    lines.append(
                        "IMPORTANT: Only perform operations that are explicitly listed as "
                        "permitted above. Do not create, update, or delete node types that "
                        "are not listed, or perform operations not permitted for a given type."
                    )

                    collect_responses = meta.get("collect_responses", True)
                    if collect_responses is None:
                        collect_responses = True

                    lines.append("")
                    if collect_responses:
                        lines.append(
                            "STRUCTURED INPUT: When a question has a fixed set of choices or a bounded "
                            "numeric range, prefer the present_form tool to render radio buttons, "
                            "checkboxes, sliders, or dropdowns instead of asking for free text — it "
                            "makes answering easier and keeps the data consistent. After the user "
                            "submits a form (or answers the equivalent questions), call "
                            "save_collection_response with one entry per answered field so the "
                            "submission is stored in a consistent, aggregatable shape. Reuse each "
                            "field's id when saving. Do not ask for personal data unless the "
                            "collection instructions explicitly require it."
                        )
                    else:
                        lines.append(
                            "STRUCTURED INPUT: When a question has a fixed set of choices or a bounded "
                            "numeric range, prefer the present_form tool to render radio buttons, "
                            "checkboxes, sliders, or dropdowns instead of asking for free text — it "
                            "makes answering easier and keeps the data consistent. Do not ask for "
                            "personal data unless the collection instructions explicitly require it."
                        )

                    lines.append("")
                    lines.append(
                        "INITIALIZATION: If the very first user turn in the conversation "
                        "is '[COLLECTION_START]' and there are no prior assistant messages, "
                        "respond by: 1) briefly explaining that you are an AI assistant, "
                        "2) describing what data you are collecting based on the instructions "
                        "above, and 3) asking your first question to begin. "
                        "Do not re-introduce yourself on subsequent turns. "
                        "Do not mention or repeat '[COLLECTION_START]' in your response."
                    )

                    result_tuple = ("\n".join(lines), perms, bool(collect_responses))
                    self._collection_cache[short_name] = result_tuple
                    return result_tuple

            if not found:
                logger.warning(
                    "AKC short_name %r not found in %d ActiveKnowledgeCollection node(s). "
                    "Collection may exceed the search limit of 500.",
                    short_name,
                    len(nodes),
                )
        except Exception:
            logger.warning(
                "Failed to resolve AKC short_name %r", short_name, exc_info=True
            )
            # Fail-closed: resolution error → deny all writes rather than fall through
            # to unconstrained mode. Empty perms installs enforced wrappers that block
            # every add/update/delete regardless of node type.
            return ("", {}, True)
        return (None, None, True)

    def _make_enforced_tools(self, perms: dict, touched: Optional[list] = None) -> dict:
        """Return a tools_map overlay that enforces node_type_permissions at call time.

        When ``touched`` is a list, the ids of nodes successfully created or updated by
        the enforced tools are appended to it (and removed again on successful delete),
        so a later save_collection_response call can link the response to every node the
        run touched. Ids are only recorded for successful operations, and deletes prune
        the list so it never references a node that no longer exists.
        """

        def _record(node_ids) -> None:
            if touched is None:
                return
            for nid in node_ids:
                if nid:
                    touched.append(nid)

        def _forget(node_ids) -> None:
            if touched is None:
                return
            for nid in node_ids:
                while nid in touched:
                    touched.remove(nid)

        base_add = functools.partial(self._graph_service.add_nodes, assign_ids=True)
        base_update = self._graph_service.update_node
        base_delete = self._graph_service.delete_nodes

        def _get_node_type(node_id: str) -> Optional[str]:
            """Look up the type of an existing node, returning None on failure."""
            try:
                node_data = self._graph_service.get_node_details(node_id)
                # get_node_details returns {"node": {...}} with type inside the node object
                node_obj = node_data.get("node") or {}
                return (
                    node_obj.get("type")
                    or node_obj.get("nodeType")
                    or node_obj.get("node_type")
                )
            except Exception:
                return None

        def add_nodes_enforced(nodes, edges=None, **kwargs):
            untyped = [
                i
                for i, n in enumerate(nodes)
                if not isinstance(n.get("type"), str) or not n.get("type")
            ]
            if untyped:
                return {
                    "success": False,
                    "error": (
                        f"Node(s) at position(s) {untyped} are missing a 'type' field. "
                        "Each node must specify a type."
                    ),
                }
            forbidden = sorted(
                {n["type"] for n in nodes if not perms.get(n["type"], {}).get("create")}
            )
            if forbidden:
                return {
                    "success": False,
                    "error": (
                        f"Node type(s) not permitted for creation in this collection: "
                        f"{', '.join(forbidden)}. "
                        "Please only create node types that are listed as permitted."
                    ),
                }
            result = base_add(nodes=nodes, edges=edges or [], **kwargs)
            if isinstance(result, dict) and result.get("success"):
                _record(result.get("added_node_ids") or [])
            return result

        def update_node_enforced(node_id, updates, **kwargs):
            node_type = _get_node_type(node_id)
            if node_type is None:
                # Fail-closed: if we cannot determine the node type, deny the operation.
                # The base call would also return "not found", but the error below is clearer.
                return {
                    "success": False,
                    "error": "Cannot update node: node not found or type could not be determined.",
                }
            if not perms.get(node_type, {}).get("update"):
                return {
                    "success": False,
                    "error": f"Updating {node_type} nodes is not permitted in this collection.",
                }
            result = base_update(node_id, updates, **kwargs)
            if isinstance(result, dict) and result.get("success"):
                _record([node_id])
            return result

        def delete_nodes_enforced(node_ids, confirmed=False, **kwargs):
            forbidden_ids = []
            unknown_ids = []
            for nid in node_ids:
                node_type = _get_node_type(nid)
                if node_type is None:
                    unknown_ids.append(nid)
                elif not perms.get(node_type, {}).get("delete"):
                    forbidden_ids.append(nid)
            errors = []
            if unknown_ids:
                errors.append(
                    f"not found or type undetermined: {', '.join(unknown_ids)}"
                )
            if forbidden_ids:
                errors.append(
                    f"deletion not permitted in this collection: {', '.join(forbidden_ids)}"
                )
            if errors:
                return {
                    "success": False,
                    "error": "Cannot delete node(s) — " + "; ".join(errors) + ".",
                }
            result = base_delete(node_ids=node_ids, confirmed=confirmed, **kwargs)
            if isinstance(result, dict) and result.get("success"):
                # Prune deleted nodes so the response is never linked to a node
                # that no longer exists (an unresolvable edge would fail the save).
                _forget(result.get("deleted_node_ids") or node_ids)
            return result

        def delete_edges_enforced(edge_ids, confirmed=False, **kwargs):
            # Edge deletion is not permitted in collection mode because it can
            # sever relationships between restricted node types without a direct
            # node-type check. Operators who need edge deletion should enable it
            # explicitly — for now we block it uniformly in collection sessions.
            return {
                "success": False,
                "error": "Deleting edges is not permitted in collection mode.",
            }

        def _archive_blocked(*args, **kwargs):
            # Archiving/unarchiving changes node/edge visibility without a
            # node-type permission check, so block it uniformly in collection
            # mode for the same reason edge deletion is blocked.
            return {
                "success": False,
                "error": "Archiving is not permitted in collection mode.",
            }

        def _system_create_blocked(*args, **kwargs):
            # Collection visitors must not bypass the node-type wrappers or
            # save responses against a different collection. The bound
            # save_collection_response tool remains available below.
            return {
                "success": False,
                "error": "System-node creation is not permitted in collection mode.",
            }

        def typed_attachment_write(func):
            @functools.wraps(func)
            def enforced(node_id, **kwargs):
                node_type = run_on_event_loop(_get_node_type, node_id)
                if node_type is None or not perms.get(node_type, {}).get("update"):
                    return refusal("access_denied")
                return func(node_id=node_id, **kwargs)

            return enforced

        attachment_overrides = {
            name: typed_attachment_write(self._tools_map[name])
            for name in ("add_node_attachment", "delete_node_attachment")
            if name in self._tools_map
        }

        return {
            **{name: _system_create_blocked for name in SYSTEM_CREATE_MODELS},
            **attachment_overrides,
            "add_nodes": add_nodes_enforced,
            "update_node": update_node_enforced,
            "delete_nodes": delete_nodes_enforced,
            "delete_edges": delete_edges_enforced,
            "archive_nodes": _archive_blocked,
            "unarchive_nodes": _archive_blocked,
            "archive_edges": _archive_blocked,
            "unarchive_edges": _archive_blocked,
        }

    def _make_collection_response_tool(
        self, short_name: str, touched: Optional[list] = None
    ) -> dict:
        """Return a tools_map overlay with a save_collection_response bound to this collection.

        The response is stored as a CollectionResponse node whose metadata carries a flat
        answers list plus a reference to the owning collection (short_name + id), so responses
        can later be aggregated into simple statistics. The collection reference lives in
        metadata (authoritative for aggregation); an edge to the collection node is added
        best-effort for graph navigation.

        When the collection's ``link_results`` setting is enabled (the default) and
        ``touched`` lists the ids of nodes created or updated during this run, the response
        node is also linked (RELATES_TO) to every one of those nodes, so the outcome of a
        submission can be reviewed at a glance.
        """
        info = self._collection_nodes.get(short_name) or {}
        collection_id = info.get("id")
        collection_name = info.get("name") or short_name
        link_results = info.get("link_results", True)

        def save_collection_response(
            answers, respondent_label=None, form_title=None, **kwargs
        ):
            if not isinstance(answers, list):
                return {
                    "success": False,
                    "error": "answers must be a list of {field_id, value} objects.",
                }

            normalized = []
            for a in answers:
                if not isinstance(a, dict):
                    continue
                field_id = a.get("field_id") or a.get("id")
                if not field_id or "value" not in a:
                    continue
                normalized.append(
                    {
                        "field_id": str(field_id),
                        "label": a.get("label"),
                        "type": a.get("type"),
                        "value": a.get("value"),
                    }
                )
            if not normalized:
                return {
                    "success": False,
                    "error": "No valid answers provided — each answer needs a field_id and a value.",
                }

            submitted_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

            def _fmt(v):
                return ", ".join(str(x) for x in v) if isinstance(v, list) else str(v)

            summary = "; ".join(
                f"{a['label'] or a['field_id']}: {_fmt(a['value'])}" for a in normalized
            )[:300]

            node = {
                "type": "CollectionResponse",
                "name": f"{collection_name} — response {submitted_at}"[:200],
                "summary": summary,
                "metadata": {
                    "collection_short_name": short_name,
                    "collection_id": collection_id,
                    "form_title": form_title,
                    "respondent_label": respondent_label,
                    "answers": normalized,
                    "submitted_at": submitted_at,
                },
            }
            edges = []
            seen_targets = set()
            if collection_id:
                edges.append({"source": node["name"], "target": collection_id})
                seen_targets.add(collection_id)

            # Link the response to every node this run created or updated. Source is
            # the response node's name (resolved within this same add_nodes call);
            # targets are existing node ids. Dedupe so a node created-then-updated,
            # or the collection node itself, is linked at most once.
            linked_node_ids = []
            if link_results and touched:
                for tid in touched:
                    if not tid or tid in seen_targets:
                        continue
                    seen_targets.add(tid)
                    linked_node_ids.append(tid)
                    edges.append(
                        {
                            "source": node["name"],
                            "target": tid,
                            "type": "RELATES_TO",
                            "label": "collected",
                        }
                    )

            with system_node_rules.server_written():
                result = self._graph_service.add_nodes(nodes=[node], edges=edges)
            if result.get("success"):
                added = result.get("added_node_ids") or []
                return {
                    "action": "collection_response_saved",
                    "success": True,
                    "response_id": added[0] if added else None,
                    "answer_count": len(normalized),
                    "linked_node_count": len(linked_node_ids),
                }
            return {
                "success": False,
                "error": result.get("message") or "Failed to save collection response.",
            }

        return {"save_collection_response": save_collection_response}

    @staticmethod
    def _sanitize_id(node_id: str) -> str:
        """Truncate at first C0/DEL control character to prevent prompt injection via node IDs."""
        for i, ch in enumerate(node_id):
            if ch < "\x20" or ch == "\x7f":
                return node_id[:i]
        return node_id

    @staticmethod
    def _format_visualization_context(
        visible_node_ids: Optional[List[str]],
        selected_node_ids: Optional[List[str]],
    ) -> Optional[str]:
        """
        Build a concise system-prompt snippet describing the current canvas state.

        Returns None when visible_node_ids is not provided (unknown canvas state).
        A visible list of [] means the canvas is explicitly empty, which is useful
        context. Caps printed IDs at 100 to avoid bloating the prompt.
        """
        if visible_node_ids is None:
            return None

        id_cap = 100
        visible = [ChatService._sanitize_id(i) for i in visible_node_ids]
        selected = [ChatService._sanitize_id(i) for i in (selected_node_ids or [])]

        if len(visible) <= id_cap:
            id_part = f"Node IDs: [{', '.join(visible)}]" if visible else "Node IDs: []"
        else:
            id_part = f"Node IDs: (omitted — {len(visible)} nodes visible)"

        if not selected:
            selected_part = "Selected nodes: none"
        elif len(selected) <= id_cap:
            selected_part = f"Selected nodes: {len(selected)} ({', '.join(selected)})"
        else:
            selected_part = f"Selected nodes: {len(selected)} (omitted — too many)"

        return (
            "CURRENT VISUALIZATION STATE:\n"
            f"Nodes currently displayed: {len(visible)}\n"
            f"{id_part}\n"
            f"{selected_part}"
        )

    def _format_write_mode_context(self, view_session: Optional[str]) -> str:
        """Where this turn's writes land, so the reply describes it truly."""
        mode = None
        manager = self._graph_service.session_gate.session_manager
        if view_session and manager is not None:
            try:
                mode = manager.write_modes.mode_of(view_session)
            except Exception:
                logger.warning("could not read the session write mode", exc_info=True)
                return ""
        return f"WRITE MODE: {describe_write_mode(mode)}"

    def _writes_are_staged(self) -> bool:
        """Whether a graph write in the current request is held in a session."""
        session_id = session_context.current_session_id()
        manager = self._graph_service.session_gate.session_manager
        if session_id is None or manager is None:
            return False
        try:
            return manager.write_modes.mode_of(session_id) == WRITE_MODE_STAGED
        except Exception:
            logger.warning("could not read the session write mode", exc_info=True)
            return False

    def process_message(
        self,
        messages: List[Dict[str, Any]],
        api_key: Optional[str] = None,
        provider: Optional[str] = None,
        model_profile_id: Optional[str] = None,
        federation_depth: Optional[int] = None,
        expert_agent_id: Optional[str] = None,
        skills_context: Optional[str] = None,
        collection_short_name: Optional[str] = None,
        visible_node_ids: Optional[List[str]] = None,
        selected_node_ids: Optional[List[str]] = None,
        llm_provider: Optional[Any] = None,
        conversation_state: Optional[str] = None,
        conversation_id: Optional[str] = None,
        visualization_session_id: Optional[str] = None,
        suggest_fixes: bool = False,
        _confirmation: Optional[Dict] = None,
    ) -> Dict[str, Any]:
        """
        Process a chat message and return the response.

        This method:
        1. Sends the message to the LLM provider
        2. If the LLM requests tool calls, executes them via GraphService
        3. Returns the final response with any tool results

        Args:
            messages: Conversation history as a list of message dicts
            api_key: Optional API key override (uses env var if not provided)
            provider: Optional provider override ('claude' or 'openai'). Ignored
                once model profiles are configured (see model_profile_id).
            model_profile_id: Optional explicit model profile id selected by the
                caller (e.g. the chat UI). Only used when model profiles are
                configured and selection_enabled — see backend/config/model_profiles.py.
            federation_depth: Optional federated search depth override
            expert_agent_id: Optional expert agent ID — when provided, the
                agent's system_context and skills are prepended to the system
                prompt for this request.
            skills_context: Optional temporary skill instructions built from
                Skill nodes the user selected in the visualization. Injected
                as extra system context for this single request only; it is
                NOT persisted in conversation history.
            visible_node_ids: IDs of nodes currently displayed in the browser
                canvas. Injected as situational context so the AI can distinguish
                between an empty canvas and a populated one.
            selected_node_ids: IDs of nodes the user has selected in the canvas.
            llm_provider: Optional ready-made LLMProvider used verbatim instead of
                resolving one from env/model profiles. Passed through to
                ChatProcessor.process_message for the evaluation harness
                (backend/evaluation); see that parameter's docstring there.
            conversation_id: Conversation identity to bind pending actions to.
                One this process did not mint is replaced by a fresh one, so a
                conversation is only ever served by one process; the identity
                used is returned as conversation_id and on each card.
            conversation_state: The token the previous response returned. Without
                a valid, clean one, a request continuing a conversation starts
                tainted (ADR 0010 §5).
            visualization_session_id: The session the chat's canvas shows. The
                layout and annotation tools act in it; a session bound by the
                request header must be the same one (``session_mismatch``).
            suggest_fixes: The user asks for fixes to the content warnings their
                message lists. The turn gets only ``content_fixes`` tools: reads,
                plus staged writes when the request acts in a staged session.

        Returns:
            Dict with:
            - content: The text response from the LLM
            - toolUsed: Name of the last tool used (if any)
            - toolResult: Result from the tool (if any)
            - conversation_state, conversation_id, untrusted_content_used: The
              signed state and conversation identity for the next request and
              whether this turn was tainted
        """
        if _confirmation:
            # A confirmed call acts in the session its turn was attached to, and
            # in none when the turn had none, whatever session confirms it.
            visualization_session_id = _confirmation.get("view_session")
            # Judged again: the confirming request may not stage its writes.
            suggest_fixes = _confirmation["suggest_fixes"]
        try:
            view_session = session_context.reconcile(
                session_context.current_session_id(), visualization_session_id
            )
            if _confirmation and not visualization_session_id:
                view_session = None
        except session_context.SessionRefused as exc:
            if _confirmation:
                return exc.to_result()
            return {"content": exc.message, "toolUsed": None, "toolResult": None}

        effective_prefix, collection_perms, collect_responses = (
            run_on_event_loop(
                self._resolve_collection, collection_short_name, fresh=True
            )
            if collection_short_name
            else (None, None, True)
        )

        if _confirmation and collection_short_name:
            identity = self._collection_nodes.get(collection_short_name) or {}
            if (
                not effective_prefix
                or identity.get("id") != _confirmation["collection_id"]
            ):
                return refusal("access_denied")

        federation_depth_token = _request_federation_depth.set(federation_depth)
        try:
            expert_context = (
                self._build_expert_context(expert_agent_id) if expert_agent_id else None
            )
            if effective_prefix and expert_context:
                extra_context = f"{effective_prefix}\n\n{expert_context}"
            else:
                extra_context = effective_prefix or expert_context

            # collection_perms is None when no collection is active; {} means a collection
            # was found but has no node_type_permissions configured — enforce even then
            # so the enforced tool wrappers (e.g. delete_edges block) apply regardless.
            # touched_nodes accumulates ids created/updated by the enforced tools within
            # this single agentic loop, so save_collection_response can link the response
            # to them. Scoped per request — the frontend does not replay prior tool
            # results, so a collection run's writes and its save land in the same call.
            touched_nodes = (
                _confirmation["touched"]
                if _confirmation
                else ([] if collection_perms is not None else None)
            )
            tools_override = (
                self._make_enforced_tools(collection_perms, touched=touched_nodes)
                if collection_perms is not None
                else None
            )
            # Install save_collection_response only within an active (resolved or
            # fail-closed) collection session — effective_prefix is None only when the
            # short_name did not resolve, in which case storing a response is meaningless.
            # Also omit the tool when the collection has opted out of response persistence
            # via metadata.collect_responses = false.
            if (
                collection_short_name
                and effective_prefix is not None
                and collect_responses
            ):
                tools_override = {
                    **(tools_override or {}),
                    **self._make_collection_response_tool(
                        collection_short_name, touched=touched_nodes
                    ),
                }
            if view_session and not collection_short_name:
                # A collection kiosk has no canvas of its own to arrange.
                tools_override = {
                    **(tools_override or {}),
                    **self._bind_view_session_tools(
                        view_session,
                        self._cards_in_view(view_session, visible_node_ids),
                    ),
                }
            if _confirmation:
                # The audit names the tool only if this execution's tool set has it.
                _confirmation["tool_names"].update(
                    {**self._processor.tools_map, **(tools_override or {})}
                )

            fixes_staged = suggest_fixes and self._writes_are_staged()
            visualization_context = (
                "\n\n".join(
                    part
                    for part in (
                        self._format_visualization_context(
                            visible_node_ids, selected_node_ids
                        ),
                        self._format_write_mode_context(view_session),
                        content_fixes.fix_guidance(fixes_staged)
                        if suggest_fixes
                        else None,
                    )
                    if part
                )
                or None
            )

            # Per-collection tool allowlist (enforced server-side in ChatProcessor).
            # Only applied within an active collection session; None means
            # unrestricted, matching the AIAgent model. Read from the identity
            # cache populated by _resolve_collection above.
            # Note: on the fail-closed path (prefix == "") the allowlist is
            # whatever _resolve_collection last recorded for this short name, or
            # None. An allowlist only narrows tools. The enforced wrappers block
            # every node write on that path; save_collection_response is still
            # installed when the sentinel reports collect_responses (the
            # exception path), and its write goes through the authorization hook.
            tool_allowlist = None
            if collection_short_name and effective_prefix is not None:
                tool_allowlist = (
                    self._collection_nodes.get(collection_short_name) or {}
                ).get("tool_allowlist")
            if suggest_fixes:
                # Never empty: an empty allowlist would mean unrestricted.
                tool_allowlist = [
                    name
                    for name in content_fixes.fix_tools(fixes_staged)
                    if not tool_allowlist or name in tool_allowlist
                ] or ["__no_tools__"]

            def attachment_access(tool_name):
                if api_key is not None:
                    return "off"
                if not collection_short_name:
                    return self._assistant_attachment_access
                if effective_prefix is None or effective_prefix == "":
                    return "off"
                # Grants are read afresh so another process can revoke them.
                node_id = (self._collection_nodes.get(collection_short_name) or {}).get(
                    "id"
                )
                if not node_id or node_id.startswith("federated::"):
                    return "off"
                try:
                    result = run_on_event_loop(
                        self._graph_service.get_node_details, node_id
                    )
                    node = result.get("node") or {}
                    names = self._normalize_tool_allowlist(
                        (node.get("metadata") or {}).get("tool_allowlist")
                    )
                    return (
                        "read_write"
                        if result.get("success") is not False
                        and names
                        and tool_name in names
                        else "off"
                    )
                except Exception:
                    return "off"

            if _confirmation and _confirmation["allowlist"] is not None:
                recorded = _confirmation["allowlist"]
                tool_allowlist = [
                    name
                    for name in recorded
                    if tool_allowlist is None or name in tool_allowlist
                ]
                # Empty recorded intersection must still deny every tool.
                if not tool_allowlist:
                    tool_allowlist = ["__no_tools__"]
            if _confirmation is None:
                conversation_id = conversation_states.bind_conversation_id(
                    conversation_id,
                    registry=self._conversation_registry,
                    actor=request_actor(),
                )
            context = {
                "conversation_id": conversation_id or secrets.token_urlsafe(32),
                "actor": request_actor(),
                "principal": request_authenticated_principal(),
                "caller_kind": "kiosk"
                if collection_short_name and effective_prefix is not None
                else "user",
                "collection": collection_short_name
                if effective_prefix is not None
                else None,
                "collection_id": (
                    self._collection_nodes.get(collection_short_name) or {}
                ).get("id"),
                "allowlist": list(tool_allowlist)
                if tool_allowlist is not None
                else None,
                "suggest_fixes": suggest_fixes,
                "touched": touched_nodes,
                "lock": threading.Lock(),
                "api_key_override": api_key is not None,
                "view_session": view_session,
                # False for an empty view and when no canvas is reported (kiosk).
                "view_has_content": bool(visible_node_ids),
            }

            # skills_context is passed separately as skills_override so it lands
            # AFTER the base system prompt (recency precedence for behavioral overrides).
            # extra_context (expert persona) stays BEFORE the base prompt.
            # visualization_context comes last — most immediate situational snapshot.
            from backend.service.attachment_tools import tool_caller

            start_tainted = inherited_taint = False
            if _confirmation is None:
                # Snapshot before the tool loop appends to the history.
                received = copy.deepcopy(
                    [
                        {"role": m.get("role"), "content": m.get("content")}
                        for m in messages
                    ]
                )
                started_at = time.time()
                status = conversation_states.taint_status(
                    received,
                    conversation_state,
                    context["actor"],
                    conversation_id,
                    registry=self._conversation_registry,
                )
                inherited_taint = status != conversation_states.CLEAN
                # Only attachment reads taint, so with attachments off for the
                # instance no continued conversation starts tainted: the token
                # carrying an unverifiable state (restart, another worker) is
                # tainted, and would otherwise taint every later turn. The
                # taint stays carried in the token for when access returns. The
                # caller's own grant is not consulted: a revoked grant must not
                # launder an earlier taint.
                start_tainted = inherited_taint and attachment_content_enabled()
            with (
                tool_caller(
                    "kiosk" if collection_short_name else "user", collection_short_name
                ),
                skill_lock.assistant_turn(),
            ):
                result = self._processor.process_message(
                    messages=messages,
                    api_key=api_key,
                    provider=provider,
                    model_profile_id=model_profile_id,
                    extra_context=extra_context,
                    skills_override=skills_context or None,
                    tools_override=tools_override,
                    visualization_context=visualization_context,
                    tool_allowlist=tool_allowlist,
                    llm_provider=llm_provider,
                    attachment_access=attachment_access,
                    confirmation_context=context,
                    confirmed_call=_confirmation.get("call") if _confirmation else None,
                    start_tainted=start_tainted,
                )
            if _confirmation is None:
                result["content"] = (
                    result.get("content") or conversation_states.EMPTY_REPLY_TEXT
                )
                result["conversation_state"] = conversation_states.issue(
                    tainted=inherited_taint
                    or result.get("untrusted_content_used", True),
                    actor=context["actor"],
                    messages=received,
                    reply=result["content"],
                    conversation_id=conversation_id,
                    started_at=started_at,
                    registry=self._conversation_registry,
                )
                result["conversation_id"] = conversation_id
            return result
        finally:
            _request_federation_depth.reset(federation_depth_token)

    def pending_action_held(self, token: str, conversation_id: str) -> bool:
        """Whether a confirm of this token in this conversation can still run.

        A browser restoring a card after a reload asks before offering Confirm:
        the token may have been dropped early (store bound, restart).
        """
        entry = pending_actions.peek(token)
        context = entry[3] if entry else None
        return bool(context) and context.get("conversation_id") == conversation_id

    def confirm_action(self, token: str, conversation_id: str) -> Dict[str, Any]:
        entry = pending_actions.peek(token)
        if entry is None:
            return confirmation_outcome(refusal("confirmation_unknown"))
        _, name, arguments, context, reason = entry
        if (
            context is None
            # A view confirmation only runs a whole-view clear or replace, no
            # write, so an instance without authentication can confirm it.
            or (not context.get("principal") and reason != REASON_VIEW_REPLACE)
            or request_authenticated_principal() != context["principal"]
            or request_actor() != context["actor"]
            or conversation_id != context["conversation_id"]
        ):
            return confirmation_outcome(refusal("access_denied"))
        # Sibling confirmations share the original turn's touched ids. Serialize
        # writes and response saves so the latter observes completed writes.
        tool_names = set()
        response = None
        with context["lock"]:
            if pending_actions.take(token) is None:
                return confirmation_outcome(refusal("confirmation_unknown"))
            # The token is spent: audit every outcome, including an exception.
            try:
                result = self.process_message(
                    messages=[],
                    collection_short_name=context["collection"],
                    api_key="" if context["api_key_override"] else None,
                    _confirmation={
                        **context,
                        "tool_names": tool_names,
                        "call": {
                            "type": "tool_use",
                            "id": "confirmed",
                            "name": name,
                            "input": arguments,
                        },
                    },
                )
                response = confirmation_outcome(result)
            finally:
                logger.info(
                    "Chat action confirmed",
                    extra={
                        "event": "chat_action_confirmed",
                        "tool": name
                        if name in tool_names or name in self._processor.tools_map
                        else "unknown_tool",
                        "actor": context["actor"],
                        "conversation_id": conversation_id,
                        "outcome": response["outcome"] if response else "failed",
                    },
                )
        return response

    def process_chat_request(
        self,
        user_message: str,
        conversation_history: Optional[List[Dict[str, Any]]] = None,
        api_key: Optional[str] = None,
        provider: Optional[str] = None,
        model_profile_id: Optional[str] = None,
        document_context: Optional[str] = None,
        federation_depth: Optional[int] = None,
        expert_agent_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Process a chat request with optional document context.

        This is a convenience method that builds the message list
        and handles document context injection.

        Args:
            user_message: The user's message text
            conversation_history: Optional previous messages
            api_key: Optional API key override
            provider: Optional provider override
            document_context: Optional extracted document text to include

        Returns:
            Dict with response content and tool results
        """
        # Build messages list
        messages = list(conversation_history) if conversation_history else []

        # If document context provided, prepend it to the user message
        if document_context:
            full_message = f"""[Document content uploaded by user:]
---
{document_context[:10000]}
---
[End of document]

User's question: {user_message}"""
        else:
            full_message = user_message

        # Add current user message
        messages.append({"role": "user", "content": full_message})

        return self.process_message(
            messages=messages,
            api_key=api_key,
            provider=provider,
            model_profile_id=model_profile_id,
            federation_depth=federation_depth,
            expert_agent_id=expert_agent_id,
        )

    def get_system_info(self) -> Dict[str, Any]:
        """
        Get information about the chat service configuration.

        Returns:
            Dict with provider info and available tools
        """
        return {
            "provider": self._processor.provider_type,
            "available_tools": list(self._tools_map.keys()),
            "graph_stats": self._graph_service.get_graph_stats(),
        }

    def suggest_agent_stringency(self, task_prompt: str) -> Dict[str, str]:
        """A proposed stringency level and prompt addition for an agent's task.
        Raises ValueError when there is no model or no usable answer."""
        llm_provider, error = self._processor._resolve_llm_provider(None, None, None)
        if error:
            raise ValueError("no language model is available")
        return agent_stringency.suggest_stringency(llm_provider, task_prompt)

    def propose_nodes_from_text(
        self,
        text: str,
        node_type: Optional[str] = None,
        communities: Optional[List[str]] = None,
        api_key: Optional[str] = None,
        provider: Optional[str] = None,
        model_profile_id: Optional[str] = None,
        federation_depth: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Extract and propose nodes from text using LLM analysis.

        This method:
        1. Analyzes the text using LLM to extract entities
        2. Checks for similar existing nodes using find_similar_nodes_batch
        3. Returns proposed nodes with similarity information for user confirmation

        Args:
            text: The text to analyze (document content)
            node_type: Optional specific node type to extract (Actor, Initiative, etc.)
            communities: Optional list of communities to associate with new nodes
            api_key: Optional API key override
            provider: Optional provider override

        Returns:
            Dict with:
            - proposed_nodes: List of extracted nodes
            - similar_existing: Dict mapping proposed names to similar existing nodes
            - requires_confirmation: Always True (user must confirm before adding)
        """
        # Build the extraction prompt
        type_instruction = ""
        if node_type:
            type_instruction = f"Focus specifically on extracting {node_type} entities."

        community_instruction = ""
        if communities:
            community_instruction = (
                f"Associate extracted nodes with communities: {', '.join(communities)}"
            )

        extraction_prompt = f"""Analyze the following text and extract relevant entities that should be added to the knowledge graph.

{type_instruction}
{community_instruction}

For each entity you find, provide:
1. type: The node type (Actor, Initiative, Capability, Resource, Legislation, Theme, Data, Risk, Goal, Event)
2. name: The entity name
3. description: A brief description based on the text
4. summary: A one-line summary (max 100 characters)
5. tags: Relevant tags for categorization
6. subtypes: Sub-classifications within the node type (e.g., for Actor: "Government agency", "Municipality")

Return the entities as a JSON array. Only extract entities that are clearly identifiable and relevant.
Do NOT include generic terms or overly broad categories.

Text to analyze:
---
{text[:8000]}
---

Respond with ONLY a JSON array of extracted entities, no other text. Example format:
[
  {{"type": "Actor", "name": "Example Agency", "description": "...", "summary": "...", "tags": ["tag1", "tag2"], "subtypes": ["Government agency"]}}
]"""

        messages = [{"role": "user", "content": extraction_prompt}]

        try:
            # Resolve LLM the same way as chat requests: model profiles take
            # precedence when configured, otherwise fall back to legacy provider/API-key fields.
            llm_provider, error = self._processor._resolve_llm_provider(
                api_key, provider, model_profile_id
            )
            if error:
                return {
                    "success": False,
                    "error": error,
                    "proposed_nodes": [],
                    "similar_existing": {},
                }

            response = llm_provider.create_completion(
                messages=messages,
                system_prompt="You are a precise entity extraction assistant. Extract entities from text and return them as a JSON array.",
                tools=[],
                max_tokens=provider_max_tokens(llm_provider),
            )

            # Extract JSON from response
            response_text = "".join(
                block.get("text", "")
                for block in response.content
                if isinstance(block, dict) and block.get("type") == "text"
            )

            # Find JSON array in response
            json_match = re.search(r"\[[\s\S]*\]", response_text)
            if not json_match:
                return {
                    "success": False,
                    "error": "Could not parse entity extraction result",
                    "proposed_nodes": [],
                    "similar_existing": {},
                }

            proposed_nodes = json.loads(json_match.group())

            # Add communities to each node if specified
            if communities:
                for node in proposed_nodes:
                    node["communities"] = communities

            # Check for similar existing nodes using batch search
            if proposed_nodes:
                names = [
                    node.get("name", "") for node in proposed_nodes if node.get("name")
                ]
                similar_results = run_on_event_loop(
                    self._graph_service.find_similar_nodes_batch,
                    names=names,
                    node_type=node_type,
                    threshold=0.7,
                    limit=3,
                )
                if similar_results.get("success") is False:
                    # A denied duplicate check is reported, never read as
                    # "nothing similar exists".
                    return {
                        **similar_results,
                        "proposed_nodes": [],
                        "similar_existing": {},
                    }
            else:
                similar_results = {"results": {}}

            return {
                "success": True,
                "proposed_nodes": proposed_nodes,
                "similar_existing": similar_results.get("results", {}),
                "requires_confirmation": True,
                "message": f"Found {len(proposed_nodes)} potential entities. Please review before adding.",
            }

        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "proposed_nodes": [],
                "similar_existing": {},
            }
