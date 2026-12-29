"""
Read-only query operations for GraphService.

All functions are standalone; they receive storage, the authorization hook,
and the federation manager as explicit parameters.
"""

from typing import TYPE_CHECKING, Any, Dict, List, Optional

from backend.core import NodeType, RelationshipType, storage_search
from backend.core.storage_search import MATCH_MODE_SUBSTRING, validate_match_mode
from backend.federation import teleport
from backend.runtime.authorization import GRAPH_ACTION_READ

from . import access
from .composed import subtypes_by_node_type
from .relationship_rules import applicability_violations
from .serializers import (
    serialize_edges,
    serialize_graph_stats,
    serialize_node,
    serialize_nodes,
    serialize_similar_nodes,
)

if TYPE_CHECKING:
    from backend.core import GraphStorage
    from backend.federation import FederationManager
    from backend.runtime.authorization import GraphAuthorizationHook

import logging

from backend.runtime.content_logging import is_tainted

logger = logging.getLogger(__name__)


def _is_archived(obj: Any) -> bool:
    """True when a node/edge carries a truthy ``archived`` flag.

    Uses getattr so federated or legacy objects without the field are treated as
    not archived.
    """
    return bool(getattr(obj, "archived", False))


def search_graph(
    storage: "GraphStorage",
    federation_manager: Optional["FederationManager"],
    hook: "GraphAuthorizationHook",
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
) -> Dict[str, Any]:
    # Validated before anything else runs: the semantic path never reaches the
    # lexical matcher, so an unsupported mode would otherwise pass unnoticed.
    validate_match_mode(match_mode)

    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target="search_graph"
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target="search_graph", decision=decision
        )

    if is_tainted():
        logger.info("SEARCH: query_length=%s", len(query))
    else:
        logger.info(
            "SEARCH: query='%s' node_types=%s limit=%s semantic=%s",
            query,
            node_types,
            limit,
            semantic,
        )

    type_filters = None
    if node_types:
        type_filters = [NodeType.from_string(t) for t in node_types]

    # Accept the documented list-of-filters shape; tolerate a single bare dict by
    # normalising it once here so matching and the echoed `filters` agree.
    if isinstance(metadata_filters, dict):
        metadata_filters = [metadata_filters]

    has_generic_filters = bool(tags_all or tags_any or tags_none or metadata_filters)

    def _passes_filters(node) -> bool:
        return _node_matches_search_filters(
            node,
            tags_all=tags_all,
            tags_any=tags_any,
            tags_none=tags_none,
            metadata_filters=metadata_filters,
        )

    # Widen the text-search window when a graph-scope narrowing or a generic
    # tag/metadata filter is active, so post-fetch filtering sees the full
    # candidate set instead of dropping matches that fell outside a `limit`-sized
    # text window.
    search_limit = (
        max(limit, storage.get_node_count())
        if decision.graph_access.enabled or has_generic_filters
        else limit
    )

    def _visible_local(candidates) -> List:
        return [
            node
            for node in candidates
            if access.is_node_visible(node, decision.graph_access)
            and _passes_filters(node)
        ][:limit]

    def _semantic_candidates():
        return storage.semantic_search_nodes(
            query=query,
            node_types=type_filters,
            limit=search_limit,
            include_archived=include_archived,
        )

    # A match-all query ("" or "*") has no text to rank by meaning, so semantic
    # ranking is meaningless: fall through to the lexical match-all behaviour even
    # when semantic is requested.
    query_is_match_all = not query or query.strip() in ("", "*")

    semantic_applied = False
    if semantic and not query_is_match_all:
        # Explicit opt-in: rank local results by embedding meaning.
        visible_local_results = _visible_local(_semantic_candidates())
        semantic_applied = True
    else:
        local_results = storage.search_nodes(
            query=query,
            node_types=type_filters,
            limit=search_limit,
            include_archived=include_archived,
            match_mode=match_mode,
        )
        visible_local_results = _visible_local(local_results)

        # Auto-fallback: a real (non match-all) query that the lexical text
        # search could not match at all retries with semantic ranking. Gate on
        # the raw lexical candidates, not the access/filter-narrowed set, so a
        # query that *did* match locally but was then narrowed away by
        # authorization or by tag/metadata filters is left to the federation path
        # instead of being widened by meaning.
        if not semantic and not local_results and not query_is_match_all:
            fallback = _visible_local(_semantic_candidates())
            if fallback:
                visible_local_results = fallback
                semantic_applied = True

    logger.info(f"SEARCH: Found {len(visible_local_results)} visible local results")

    result_node_ids = set(node.id for node in visible_local_results)
    connecting_edges = storage.get_incident_edges(list(result_node_ids))
    if not include_archived:
        # Drop archived edges, and edges whose other endpoint is an archived
        # node — an archived node is hidden, so its incident edges must not leak
        # it back into results. Mirrors get_related_nodes' _neighbor_blocked.
        def _local_endpoint_archived(edge) -> bool:
            for nid in (edge.source, edge.target):
                if _is_archived(storage.get_node(nid)):
                    return True
            return False

        connecting_edges = [
            edge
            for edge in connecting_edges
            if not _is_archived(edge) and not _local_endpoint_archived(edge)
        ]

    federated_nodes: List = []
    federated_edges: List = []
    if federation_manager and federation_manager.enabled:
        remaining = max(0, limit - len(visible_local_results))
        if remaining > 0:
            # An adopted node's reference stub shares its id with the cached
            # federated node, so the fetched window can repeat local ids that the
            # dedup pass below drops. Widen the window by that overlap so those
            # slots are refilled instead of left empty.
            local_ids_in_cache = sum(
                1
                for node_id in result_node_ids
                if federation_manager.get_cached_node(node_id) is not None
            )
            federated = federation_manager.search_nodes(
                query=query,
                node_types=node_types,
                limit=access.get_federated_search_limit(
                    federation_manager,
                    remaining + local_ids_in_cache,
                    decision.graph_access,
                    widen=has_generic_filters,
                ),
                max_depth=federation_depth,
                include_archived=include_archived,
                type_searchable_text=getattr(storage, "_type_searchable_text", None),
                match_mode=match_mode,
            )
            if include_archived:
                federated_nodes = [
                    node for node in federated["nodes"] if _passes_filters(node)
                ]
                federated_edges = federated["edges"]
            else:
                archived_fed_ids = {
                    node.id for node in federated["nodes"] if _is_archived(node)
                }
                federated_nodes = [
                    node
                    for node in federated["nodes"]
                    if _passes_filters(node) and node.id not in archived_fed_ids
                ]
                federated_edges = [
                    edge
                    for edge in federated["edges"]
                    if not _is_archived(edge)
                    and edge.source not in archived_fed_ids
                    and edge.target not in archived_fed_ids
                ]

    all_nodes = visible_local_results + federated_nodes
    all_edges = connecting_edges + federated_edges

    # A federated node adopted via adopt_federated_node gets a local reference
    # stub keyed by the same id it has in the federation cache (see
    # mutations.adopt_federated_node), so the id can legitimately appear in
    # both visible_local_results and federated_nodes. Dedup here — before the
    # limit trim and the federated/total counts below — the same way edges are
    # deduped further down; local results come first in the list above, so the
    # local copy wins.
    deduped_all_nodes = []
    seen_node_ids: set = set()
    for node in all_nodes:
        if node.id in seen_node_ids:
            continue
        seen_node_ids.add(node.id)
        deduped_all_nodes.append(node)
    all_nodes = deduped_all_nodes

    visible_nodes, visible_edges = access.filter_nodes_and_edges(
        nodes=all_nodes,
        edges=all_edges,
        graph_access=decision.graph_access,
    )
    if len(visible_nodes) > limit:
        visible_nodes = visible_nodes[:limit]
        visible_node_ids = {node.id for node in visible_nodes}
        visible_edges = [
            edge
            for edge in visible_edges
            if edge.source in visible_node_ids and edge.target in visible_node_ids
        ]

    deduped_edges = []
    seen_edge_ids: set = set()
    for edge in visible_edges:
        if edge.id in seen_edge_ids:
            continue
        seen_edge_ids.add(edge.id)
        deduped_edges.append(edge)

    visible_federated_nodes = [
        node for node in visible_nodes if access.node_graph_id(node)
    ]

    result: Dict[str, Any] = {
        "nodes": serialize_nodes(visible_nodes),
        "edges": serialize_edges(deduped_edges),
        "total": len(visible_nodes),
        "query": query,
        "semantic": semantic_applied,
        "match_mode": match_mode,
        "filters": {
            "node_types": node_types,
            "tags_any": list(tags_any or []),
            "tags_all": list(tags_all or []),
            "tags_none": list(tags_none or []),
            "metadata_filters": list(metadata_filters or []),
            "include_archived": bool(include_archived),
        },
        "federation": {
            "included": bool(federation_manager and federation_manager.enabled),
            "federated_nodes": len(visible_federated_nodes),
            "federated_edges": len(
                [
                    edge
                    for edge in deduped_edges
                    if (edge.metadata or {}).get("origin_graph_id")
                ]
            ),
            "depth": federation_depth,
        },
    }
    if action:
        result["action"] = action
    return result


def resolve_teleport(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    federation_manager: Optional["FederationManager"],
    node_id: str,
    *,
    session_id: str = "",
    search_query: str = "",
    local_gui_url: str = "",
) -> Dict[str, Any]:
    """Resolve the canonical route from ``node_id`` to its source graph.

    Looks the node up locally first and then in the federation cache, so the
    same id resolves whether or not it has been adopted. Authorization is the
    request's existing graph-access narrowing — this function hands that
    narrowing to ``teleport.resolve_teleport_target`` and does not decide
    visibility itself.
    """
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target="resolve_teleport"
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target="resolve_teleport", decision=decision
        )

    node = storage.get_node(node_id)
    if node is None and federation_manager is not None:
        node = federation_manager.get_cached_node(node_id)

    graph_config = None
    cache_status = ""
    # Only a found node's own provenance; a missing node skips the lookup block
    # below regardless, and the resolver reads the graph out of node_id itself.
    origin_graph_id = access.node_graph_id(node) if node is not None else ""
    if (
        origin_graph_id
        and federation_manager is not None
        # Every other federation path gates on the global flag — search_graph,
        # get_graph_stats via access.get_visible_federation_graph_display_names,
        # and adopt_federated_node, which refuses outright. A cache can be left
        # healthy from before the flag was turned off, so without this the one
        # path that ignored it would still route.
        and federation_manager.enabled
        # Read nothing about the graph for a caller the narrowing excludes, so
        # G1's ordering holds at this layer too and not only inside the pure
        # resolver, which would discard these values anyway.
        and decision.graph_access.matches(graph_id=origin_graph_id)
    ):
        # Both keyed on origin_graph_id, the provenance field the local path
        # narrows on. Resolving the config from the node's cache entry instead
        # would report a configured, healthy graph as unavailable for any node
        # that carries provenance without being cached — an adopted node's
        # local reference stub (mutations.adopt_federated_node) above all.
        graph_config = federation_manager.get_graph_config(origin_graph_id)
        cache_status = federation_manager.get_cache_status(origin_graph_id)

    target = teleport.resolve_teleport_target(
        node_metadata=(node.metadata if node is not None else None),
        node_exists=node is not None,
        graph_access_matches=decision.graph_access.matches,
        # Passed so the graph id can be read back out of the id itself when the
        # node is not found and has no metadata to classify it by.
        node_id=node_id,
        graph_config=graph_config,
        cache_status=cache_status,
        session_id=session_id,
        search_query=search_query,
        # This deployment's configured public URL is the only origin compared
        # against. The request's own base_url is derived from the Host header,
        # so trusting it would let a caller claim the target's origin and
        # suppress the UI's cross-deployment confirmation.
        local_gui_url=local_gui_url,
        local_graph_name=storage.get_graph_name(),
    )
    return target.to_dict()


def get_node_details(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    node_id: str,
) -> Dict[str, Any]:
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target="get_node_details"
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target="get_node_details", decision=decision
        )

    node = storage.get_node(node_id)
    if not node or not access.is_node_visible(node, decision.graph_access):
        return {"success": False, "error": f"Node with ID {node_id} not found"}

    # A client that just received this node's id over the live session op
    # stream (a `nodes_added` op — see App.jsx's applyRemoteOp) has no other
    # way to learn which already-visible nodes it connects to: it calls this
    # endpoint per newly-arrived id, one node at a time. resolve_session_nodes
    # only recovers edges among a *whole* node_ref set on (re)join/reload, not
    # incrementally per node, so this is the one hydration path a live push —
    # MCP's add_nodes_to_session included — actually goes through. Mirrors
    # search_graph's archived/visibility filtering for incident edges.
    def _archived_endpoint(edge) -> bool:
        # The anchor is always part of the result (get_node_details returns an
        # archived node on a direct lookup — see the docstring/DEVELOPMENT.md
        # note above), so an edge back to it must not be dropped just because
        # the anchor itself is archived. Mirrors get_related_nodes'
        # `_neighbor_blocked` anchor exemption in storage_search.py.
        for endpoint_id in (edge.source, edge.target):
            if endpoint_id == node_id:
                continue
            if _is_archived(storage.get_node(endpoint_id)):
                return True
        return False

    incident_edges = [
        edge
        for edge in storage.get_incident_edges([node_id])
        if not _is_archived(edge)
        and not _archived_endpoint(edge)
        and access.is_edge_visible(edge, storage, decision.graph_access)
    ]

    return {
        "success": True,
        "node": serialize_node(node),
        "edges": serialize_edges(incident_edges),
    }


def get_related_nodes(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    node_id: str,
    relationship_types: Optional[List[str]] = None,
    depth: int = 1,
    include_archived: bool = False,
) -> Dict[str, Any]:
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target="get_related_nodes"
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target="get_related_nodes", decision=decision
        )

    node = storage.get_node(node_id)
    if not access.is_node_visible(node, decision.graph_access):
        return {"success": False, "error": f"Node with ID {node_id} not found"}

    rel_filters = None
    if relationship_types:
        rel_filters = [RelationshipType(r) for r in relationship_types]

    if decision.graph_access.enabled:
        # Filter each hop: filtering only the answer leaks connectivity through
        # hidden nodes. A backend traversal cannot enforce this reader's view.
        result = storage_search.get_related_nodes(
            storage.nodes,
            storage.edges,
            storage.graph,
            node_id=node_id,
            relationship_types=rel_filters,
            depth=depth,
            include_archived=include_archived,
            node_visible=lambda node: access.is_node_visible(
                node, decision.graph_access
            ),
        )
    else:
        result = storage.get_related_nodes(
            node_id=node_id,
            relationship_types=rel_filters,
            depth=depth,
            include_archived=include_archived,
        )

    visible_nodes, visible_edges = access.filter_nodes_and_edges(
        nodes=result["nodes"],
        edges=result["edges"],
        graph_access=decision.graph_access,
    )

    return {
        "nodes": serialize_nodes(visible_nodes),
        "edges": serialize_edges(visible_edges),
        "total_nodes": len(visible_nodes),
        "total_edges": len(visible_edges),
        "depth": depth,
    }


def _matches_tag_filters(
    values: List[str],
    *,
    tags_all: Optional[List[str]] = None,
    tags_any: Optional[List[str]] = None,
    tags_none: Optional[List[str]] = None,
) -> bool:
    """Return True when ``values`` satisfies the AND/OR/NONE tag filter.

    ``tags_all`` (AND): every listed tag must be present.
    ``tags_any`` (OR): at least one listed tag must be present.
    ``tags_none`` (NONE): none of the listed tags may be present.
    Empty/omitted lists disable that dimension. All empty → always True.
    The dimensions combine with AND (a value set must pass every configured one).
    """
    present = set(values or [])
    if tags_all and not set(tags_all).issubset(present):
        return False
    if tags_any and present.isdisjoint(set(tags_any)):
        return False
    if tags_none and not present.isdisjoint(set(tags_none)):
        return False
    return True


def _as_value_set(raw: Any) -> set:
    """Normalize a metadata value or a filter's requested values to a set of
    strings, so config-neutral JSON scalars (str/int/bool) compare uniformly.

    A list/tuple/set contributes each of its items; a scalar contributes itself;
    ``None`` contributes nothing.
    """
    if raw is None:
        return set()
    if isinstance(raw, (list, tuple, set)):
        return {str(v) for v in raw}
    return {str(raw)}


def _matches_metadata_filters(
    metadata: Optional[Dict[str, Any]],
    metadata_filters: Optional[List[Dict[str, Any]]],
) -> bool:
    """Return True when ``metadata`` satisfies every generic metadata filter.

    Each filter is ``{"key": str, "values": [...], "match": "any"|"all"|"none"}``:
      - ``any`` (default): the node's value(s) at ``key`` intersect the requested
        values.
      - ``all``: every requested value is present in the node's value(s) at
        ``key`` (meaningful when the stored value is itself a list).
      - ``none``: the node's value(s) at ``key`` share nothing with the requested
        values (exclusion).

    Values compare as strings so heterogeneous scalar types match uniformly. A
    filter with no ``key`` or no ``values`` is ignored. Filters combine with AND
    (the node must satisfy all of them). The mechanism is deliberately
    key-agnostic — it hardcodes no field names or values.
    """
    if not metadata_filters:
        return True
    if isinstance(metadata_filters, dict):
        metadata_filters = [metadata_filters]
    meta = metadata or {}
    for spec in metadata_filters:
        if not isinstance(spec, dict):
            continue
        key = spec.get("key")
        requested = _as_value_set(spec.get("values"))
        if not key or not requested:
            continue
        match = str(spec.get("match") or "any").lower()
        present = _as_value_set(meta.get(key))
        if match == "all":
            if not requested.issubset(present):
                return False
        elif match == "none":
            if requested & present:
                return False
        else:  # "any" (and any unrecognised mode)
            if present.isdisjoint(requested):
                return False
    return True


def _node_matches_search_filters(
    node: Any,
    *,
    tags_all: Optional[List[str]] = None,
    tags_any: Optional[List[str]] = None,
    tags_none: Optional[List[str]] = None,
    metadata_filters: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """Combined generic tag + metadata predicate for a single node."""
    return _matches_tag_filters(
        node.tags, tags_all=tags_all, tags_any=tags_any, tags_none=tags_none
    ) and _matches_metadata_filters(node.metadata, metadata_filters)


def list_typed_nodes(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    *,
    node_type: str,
    tags_all: Optional[List[str]] = None,
    tags_any: Optional[List[str]] = None,
    subtypes_any: Optional[List[str]] = None,
    limit: int = 500,
    include_archived: bool = False,
) -> Dict[str, Any]:
    """List local nodes of one type, filtered by tag/subtype, for a dedicated
    REST interface.

    Applies the same read authorization and graph-scope narrowing as
    ``search_graph`` so a dedicated endpoint never returns more than the generic
    interface would — including excluding archived nodes/edges by default (pass
    ``include_archived`` to include them). Federated nodes are out of scope for
    these endpoints — they expose the local graph's own configured types only.
    """
    target = f"list_typed_nodes:{node_type}"
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target=target
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target=target, decision=decision
        )

    matched = [
        node
        for node in storage.get_all_nodes()
        if node.type_str == node_type
        and access.is_node_visible(node, decision.graph_access)
        and (include_archived or not _is_archived(node))
        and _matches_tag_filters(node.tags, tags_all=tags_all, tags_any=tags_any)
        and (not subtypes_any or not set(node.subtypes).isdisjoint(set(subtypes_any)))
    ]
    matched = matched[:limit]

    matched_ids = {node.id for node in matched}
    incident = storage.get_incident_edges(list(matched_ids))
    connecting_edges = [
        edge
        for edge in incident
        if edge.source in matched_ids
        and edge.target in matched_ids
        and (include_archived or not _is_archived(edge))
    ]

    return {
        "nodes": serialize_nodes(matched),
        "edges": serialize_edges(connecting_edges),
        "total": len(matched),
        "node_type": node_type,
        "filters": {
            "tags_all": list(tags_all or []),
            "tags_any": list(tags_any or []),
            "subtypes_any": list(subtypes_any or []),
            "include_archived": bool(include_archived),
        },
    }


def list_typed_edges(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    *,
    edge_type: str,
    tags_all: Optional[List[str]] = None,
    tags_any: Optional[List[str]] = None,
    limit: int = 500,
    include_archived: bool = False,
) -> Dict[str, Any]:
    """List local edges of one type for a dedicated REST interface.

    An edge is only returned when *both* of its endpoint nodes are visible under
    the request's graph-scope narrowing — the same rule the generic search path
    applies (``access.filter_nodes_and_edges``) — so a dedicated edge endpoint
    cannot leak an edge into or out of a graph the caller may not see. Archived
    edges, and edges whose endpoint node is archived, are excluded by default
    (pass ``include_archived`` to include them), matching ``search_graph``.

    Edges carry no ``tags`` field; when tag filters are configured they are
    matched against ``edge.metadata['tags']`` (a list, if present), so operators
    can tag edges through metadata without a schema change.
    """
    target = f"list_typed_edges:{edge_type}"
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target=target
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target=target, decision=decision
        )

    matched_edges = []
    endpoint_ids: set = set()
    for edge in storage.get_all_edges():
        if edge.type_str != edge_type:
            continue
        if not include_archived and _is_archived(edge):
            continue
        source = storage.get_node(edge.source)
        targ = storage.get_node(edge.target)
        if not access.is_node_visible(source, decision.graph_access):
            continue
        if not access.is_node_visible(targ, decision.graph_access):
            continue
        if not include_archived and (_is_archived(source) or _is_archived(targ)):
            continue
        edge_tags = (edge.metadata or {}).get("tags") or []
        if not isinstance(edge_tags, list):
            edge_tags = []
        if not _matches_tag_filters(edge_tags, tags_all=tags_all, tags_any=tags_any):
            continue
        matched_edges.append(edge)
        endpoint_ids.add(edge.source)
        endpoint_ids.add(edge.target)
        if len(matched_edges) >= limit:
            break

    endpoint_nodes = [
        node for node in (storage.get_node(nid) for nid in endpoint_ids) if node
    ]

    return {
        "edges": serialize_edges(matched_edges),
        "nodes": serialize_nodes(endpoint_nodes),
        "total": len(matched_edges),
        "edge_type": edge_type,
        "filters": {
            "tags_all": list(tags_all or []),
            "tags_any": list(tags_any or []),
            "include_archived": bool(include_archived),
        },
    }


class _NarrowedVectors:
    """A vector index answering only for ``visible`` ids: it asks the index
    for as many more hits as there are hidden nodes, so hidden ones never
    take a visible one's place, and drops them."""

    def __init__(self, vector_store: Any, visible: Dict[str, Any], hidden: int):
        self._vector_store = vector_store
        self._visible = visible
        self._hidden = hidden

    def search(self, query_text=None, query_node=None, limit=5, threshold=0.0):
        if limit <= 0:
            return []
        hits = self._vector_store.search(
            query_text=query_text,
            query_node=query_node,
            limit=limit + self._hidden,
            threshold=threshold,
        )
        return [hit for hit in hits if hit[0] in self._visible][:limit]


def _similarity_scope(storage: "GraphStorage", hook: "GraphAuthorizationHook", target):
    """``(decision, nodes, vectors)`` a similarity read scores against: the
    whole graph, or under graph-access narrowing only the nodes the caller may
    see - as ``search_graph`` narrows - so a hidden node never shows up, nor
    takes the place of a visible one, nor lends its score."""
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target=target
    )
    if not decision.allowed or not decision.graph_access.enabled:
        return decision, None, None
    all_nodes = storage.get_all_nodes()
    visible = {
        node.id: node
        for node in all_nodes
        if access.is_node_visible(node, decision.graph_access)
    }
    vectors = _NarrowedVectors(
        storage.vector_store, visible, len(all_nodes) - len(visible)
    )
    return decision, visible, vectors


def find_similar_nodes(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    name: str,
    node_type: Optional[str] = None,
    threshold: float = 0.7,
    limit: int = 5,
) -> Dict[str, Any]:
    decision, visible, vectors = _similarity_scope(storage, hook, "find_similar_nodes")
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target="find_similar_nodes", decision=decision
        )
    type_filter = NodeType.from_string(node_type) if node_type else None
    if visible is None:
        similar = storage.find_similar_nodes(
            name=name, node_type=type_filter, threshold=threshold, limit=limit
        )
    else:
        similar = storage_search.find_similar_nodes(
            visible, vectors, name, type_filter, threshold, limit
        )
    return {
        "similar_nodes": serialize_similar_nodes(similar),
        "total": len(similar),
        "search_name": name,
    }


def find_similar_nodes_batch(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    names: List[str],
    node_type: Optional[str] = None,
    threshold: float = 0.7,
    limit: int = 5,
) -> Dict[str, Any]:
    decision, visible, vectors = _similarity_scope(
        storage, hook, "find_similar_nodes_batch"
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ,
            target="find_similar_nodes_batch",
            decision=decision,
        )
    type_filter = NodeType.from_string(node_type) if node_type else None
    if visible is None:
        results = storage.find_similar_nodes_batch(
            names=names, node_type=type_filter, threshold=threshold, limit=limit
        )
    else:
        results = storage_search.find_similar_nodes_batch(
            visible, vectors, names, type_filter, threshold, limit
        )
    formatted: Dict[str, Any] = {}
    for name, similar_list in results.items():
        formatted[name] = {
            "similar_nodes": serialize_similar_nodes(similar_list),
            "total": len(similar_list),
        }
    return {
        "results": formatted,
        "total_searched": len(names),
        "message": f"Searched for {len(names)} names",
    }


def get_graph_stats(
    storage: "GraphStorage",
    federation_manager: Optional["FederationManager"],
    hook: "GraphAuthorizationHook",
) -> Dict[str, Any]:
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target="get_graph_stats"
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target="get_graph_stats", decision=decision
        )

    stats = serialize_graph_stats(
        access.get_visible_local_graph_stats(storage, decision.graph_access)
        if decision.graph_access.enabled
        else storage.get_stats()
    )

    local_graph_name = storage.get_graph_name()
    visible_graph_display_names = access.get_visible_federation_graph_display_names(
        storage, federation_manager, decision.graph_access
    )
    federation_info: Dict[str, Any] = {
        "local_graph_name": local_graph_name
        if "local" in visible_graph_display_names
        else "",
        "max_selectable_depth": 1,
        "selectable_depth_levels": [1],
        "search_has_multiple_graphs": False,
        "graph_display_names": visible_graph_display_names,
    }

    if federation_manager and federation_manager.enabled:
        total_graph_count = len(visible_graph_display_names)
        federation_info = {
            "local_graph_name": local_graph_name
            if "local" in visible_graph_display_names
            else "",
            "max_selectable_depth": federation_manager.get_max_selectable_depth(),
            "selectable_depth_levels": federation_manager.get_selectable_depth_levels(),
            "search_has_multiple_graphs": total_graph_count > 1,
            "graph_display_names": visible_graph_display_names,
        }

    stats["federation"] = federation_info
    return stats


def get_graph_history(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target="get_graph_history"
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target="get_graph_history", decision=decision
        )
    entries = storage.get_recent_history(limit=limit, offset=offset)
    return {
        "success": True,
        "entries": entries,
        "count": len(entries),
        "limit": limit,
        "offset": offset,
    }


def get_node_history(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    node_id: str,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target="get_node_history"
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target="get_node_history", decision=decision
        )
    entries = storage.get_node_history(node_id, limit=limit, offset=offset)
    return {
        "success": True,
        "node_id": node_id,
        "entries": entries,
        "count": len(entries),
        "limit": limit,
        "offset": offset,
    }


def get_edge_history(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    edge_id: str,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target="get_edge_history"
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target="get_edge_history", decision=decision
        )
    entries = storage.get_edge_history(edge_id, limit=limit, offset=offset)
    return {
        "success": True,
        "edge_id": edge_id,
        "entries": entries,
        "count": len(entries),
        "limit": limit,
        "offset": offset,
    }


def list_node_types() -> Dict[str, Any]:
    from backend.config import config_loader

    schema = config_loader.get_schema()
    node_types = []
    for type_name, type_config in schema.get("node_types", {}).items():
        node_types.append(
            {
                "type": type_name,
                "color": type_config.get("color", "#9CA3AF"),
                "description": type_config.get("description", ""),
                "fields": type_config.get("fields", []),
                "static": type_config.get("static", False),
            }
        )
    return {"node_types": node_types}


def get_subtypes(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    node_type: Optional[str] = None,
) -> Dict[str, Any]:
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target="get_subtypes"
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target="get_subtypes", decision=decision
        )
    if not decision.graph_access.enabled:
        return {"subtypes": storage.get_subtypes_by_node_type(node_type)}
    visible = [
        node
        for node in storage.get_all_nodes()
        if access.is_node_visible(node, decision.graph_access)
    ]
    return {"subtypes": subtypes_by_node_type(visible, node_type)}


def list_relationship_types() -> Dict[str, Any]:
    from backend.config import config_loader

    schema = config_loader.get_schema()
    relationship_types = []
    for type_name, type_config in schema.get("relationship_types", {}).items():
        relationship_types.append(
            {
                "type": type_name,
                "description": type_config.get("description", ""),
                "source_types": type_config.get("source_types", []),
                "target_types": type_config.get("target_types", []),
            }
        )
    return {"relationship_types": relationship_types}


def audit_relationship_applicability(
    storage: "GraphStorage", hook: "GraphAuthorizationHook"
) -> Dict[str, Any]:
    target = "audit_relationship_applicability"
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target=target
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target=target, decision=decision
        )
    if not decision.graph_access.enabled:
        violations = storage.audit_relationship_applicability()
    else:
        # Only edges between nodes the caller may see; an edge to a node
        # missing from the graph has no endpoint to judge and is left out.
        def get_visible(node_id: str):
            node = storage.get_node(node_id)
            return node if access.is_node_visible(node, decision.graph_access) else None

        violations = applicability_violations(
            [
                edge
                for edge in storage.get_all_edges()
                if get_visible(edge.source) and get_visible(edge.target)
            ],
            get_visible,
        )
    return {
        "success": True,
        "violation_count": len(violations),
        "violations": violations,
    }


def get_schema() -> Dict[str, Any]:
    from backend.config import config_loader

    return config_loader.get_schema()


def get_presentation() -> Dict[str, Any]:
    from backend.config import config_loader

    return config_loader.get_presentation()


def get_capabilities() -> Dict[str, Any]:
    from backend.config import config_loader

    return config_loader.get_capabilities()


def get_runtime_info() -> Dict[str, Any]:
    from backend.config import config_loader

    return config_loader.get_runtime_info()


def get_tenant_context() -> Dict[str, Any]:
    from backend.config import config_loader

    return config_loader.get_tenant_context()


def get_config_context() -> Dict[str, Any]:
    from backend.config import config_loader

    return config_loader.get_config_context()


def get_request_actor_info(
    *,
    headers: Optional[Dict[str, Any]] = None,
    actor_id: Optional[str] = None,
    actor_type: Optional[str] = None,
    auth_source: Optional[str] = None,
) -> Dict[str, Any]:
    from backend.config import config_loader

    if not any([headers, actor_id, actor_type, auth_source]):
        return config_loader.get_request_actor_info()
    return config_loader.get_public_request_actor_context(
        headers=headers,
        actor_id=actor_id,
        actor_type=actor_type,
        auth_source=auth_source,
    )


def get_request_scope_info(
    *,
    headers: Optional[Dict[str, Any]] = None,
    workspace_id: Optional[str] = None,
    workspace_kind: Optional[str] = None,
    graph_id: Optional[str] = None,
) -> Dict[str, Any]:
    from backend.config import config_loader

    if not any([headers, workspace_id, workspace_kind, graph_id]):
        return config_loader.get_request_scope_info()
    return config_loader.get_public_request_scope_context(
        headers=headers,
        workspace_id=workspace_id,
        workspace_kind=workspace_kind,
        graph_id=graph_id,
    )


def get_request_graph_selection_info(
    *,
    headers: Optional[Dict[str, Any]] = None,
    workspace_id: Optional[str] = None,
    workspace_kind: Optional[str] = None,
    graph_id: Optional[str] = None,
) -> Dict[str, Any]:
    from backend.config import config_loader

    if not any([headers, workspace_id, workspace_kind, graph_id]):
        return config_loader.get_request_graph_selection_info()
    return config_loader.get_public_request_graph_selection_context(
        headers=headers,
        workspace_id=workspace_id,
        workspace_kind=workspace_kind,
        graph_id=graph_id,
    )
