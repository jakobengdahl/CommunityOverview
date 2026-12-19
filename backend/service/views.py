"""
Saved-view and export operations for GraphService.

All functions are standalone; they receive storage and the authorization hook
as explicit parameters.
"""

from typing import TYPE_CHECKING, Any, Dict, List

from backend.core import NodeType
from backend.core.session_annotations import sanitize_saved_view_metadata
from backend.runtime.authorization import GRAPH_ACTION_ADMIN, GRAPH_ACTION_READ

from . import access, graph_archive
from .serializers import serialize_edges, serialize_node

if TYPE_CHECKING:
    from backend.core import GraphStorage
    from backend.runtime.authorization import GraphAuthorizationHook


def _annotation_document_to_legacy_metadata(
    annotation_document: Dict[str, Any] | None,
) -> Dict[str, Any]:
    if not isinstance(annotation_document, dict):
        return {"groups": [], "annotations": [], "parentIds": {}}

    groups: List[Dict[str, Any]] = []
    annotations: List[Dict[str, Any]] = []
    parent_ids: Dict[str, str] = {}
    for annotation in annotation_document.get("annotations", []):
        if not isinstance(annotation, dict):
            continue
        annotation_type = annotation.get("type") or annotation.get("kind")
        if annotation_type == "group":
            geometry = (
                annotation.get("geometry")
                if isinstance(annotation.get("geometry"), dict)
                else {}
            )
            position = (
                annotation.get("position")
                if isinstance(annotation.get("position"), dict)
                else {}
            )
            size = (
                annotation.get("size")
                if isinstance(annotation.get("size"), dict)
                else {}
            )
            # `z` and `locked` are part of the group envelope, so they are
            # carried here for the same reason the browser's own
            # annotationsToGroups carries them: this is the server-side twin of
            # that translator, and a saved view whose metadata has an
            # annotation_document but no legacy `groups` list is loaded through
            # this path. Dropping them here would hand back an unlocked group
            # at the base layer no matter what was stored.
            z_value = annotation.get("z")
            group: Dict[str, Any] = {
                "id": annotation.get("id"),
                "label": annotation.get("label", "Group"),
                "description": annotation.get("description", ""),
                "position": {
                    "x": geometry.get("x", position.get("x", 0)),
                    "y": geometry.get("y", position.get("y", 0)),
                },
                "z": z_value
                if isinstance(z_value, (int, float)) and not isinstance(z_value, bool)
                else 0,
                "locked": bool(annotation.get("locked")),
            }
            width = size.get("w", geometry.get("w", geometry.get("width")))
            height = size.get("h", geometry.get("h", geometry.get("height")))
            if width is not None and height is not None:
                group["style"] = {"width": width, "height": height}
            style = (
                annotation.get("style")
                if isinstance(annotation.get("style"), dict)
                else {}
            )
            color = annotation.get("color") or style.get("color")
            if color is not None:
                group["color"] = color
            groups.append(group)
            if isinstance(annotation.get("member_node_ids"), list):
                for node_id in annotation["member_node_ids"]:
                    if isinstance(node_id, str) and isinstance(
                        annotation.get("id"), str
                    ):
                        parent_ids[node_id] = annotation["id"]
        else:
            annotations.append(annotation)
    return {"groups": groups, "annotations": annotations, "parentIds": parent_ids}


def resolve_session_nodes(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    node_ids: List[str],
) -> Dict[str, Any]:
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target="resolve_session_nodes"
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ,
            target="resolve_session_nodes",
            decision=decision,
        )

    visible_node_ids: List[str] = []
    nodes = []
    for node_id in node_ids:
        if not isinstance(node_id, str) or node_id.startswith("group-"):
            continue
        node = storage.get_node(node_id)
        if node and access.is_node_visible(node, decision.graph_access):
            visible_node_ids.append(node_id)
            nodes.append(serialize_node(node))

    edges = serialize_edges(storage.get_edges_between_nodes(visible_node_ids))
    return {"success": True, "nodes": nodes, "edges": edges}


def authorize_capture_refs(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    node_ids: List[str],
    edge_ids: List[str],
    *,
    target: str = "save_session_view",
) -> Dict[str, Any]:
    """Whether a saved-view capture may keep every node and edge reference.

    One existing but invisible node or edge denies the whole capture. A
    missing node is reported only without graph narrowing: under narrowing its
    absence could stand for a node the caller may not see, so it is denied
    too. A missing edge is kept, unreported, on the same terms.
    """
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target=target
    )
    denied = access.build_access_denied_result(
        action=GRAPH_ACTION_READ, target=target, decision=decision
    )
    if not decision.allowed:
        return denied
    missing = []
    for node_id in node_ids:
        node = storage.get_node(node_id)
        if node is None:
            if decision.graph_access.enabled:
                return denied
            missing.append(node_id)
        elif not access.is_node_visible(node, decision.graph_access):
            return denied
    narrowed = decision.graph_access.enabled
    for edge_id in edge_ids:
        edge = storage.edges.get(edge_id)
        if narrowed and not access.is_edge_visible(
            edge, storage, decision.graph_access
        ):
            return denied
    return {"success": True, "missing_node_ids": missing}


def resolve_session_node_semantics(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    node_ids: List[str],
    *,
    action: str,
    target: str,
    with_edges: bool = False,
) -> Dict[str, Any]:
    """Resolve the *meaning* of session node references: type and status only.

    The layout tools need this projection so an agent can arrange a session by
    node type or status without parsing id strings or issuing one
    ``get_node_details`` call per node. It deliberately does not reuse
    ``resolve_session_nodes``, which serializes whole nodes. ``with_edges``
    adds the edges between the visible nodes as ``{id, source, target, type}``,
    so an arrangement can keep connected nodes together.

    ``status`` is not a schema field — it is whatever the deployment stores
    under ``metadata["status"]`` — so it is reported only when that value is a
    non-blank string, and is ``None`` otherwise. Blank normalises to ``None``
    (as ``node_graph_id`` does for its own metadata key) so an agent building
    status lanes never gets an unnamed one.

    ``action`` and ``target`` are required rather than defaulted, so the scope a
    caller gets is never one this helper picked for it. A caller that only reads
    the projection passes ``GRAPH_ACTION_READ``; one that turns it into a write
    must pass ``GRAPH_ACTION_MUTATE``, so the ids it keeps are the ones it may
    *write* and not merely the ones it may read — a hook is free to narrow the
    two differently. ``target`` names the operation the decision is really for:
    a caller that has already gated its own tool name passes that same name, so
    a target-aware hook is asked about the operation the user invoked rather than
    about this helper, and both evaluations of one call agree.
    """
    decision = access.evaluate_graph_access(hook, action=action, target=target)
    if not decision.allowed:
        return access.build_access_denied_result(
            action=action,
            target=target,
            decision=decision,
        )

    semantics: Dict[str, Dict[str, Any]] = {}
    for node_id in node_ids:
        if not isinstance(node_id, str):
            continue
        node = storage.get_node(node_id)
        if node is None or not access.is_node_visible(node, decision.graph_access):
            continue
        status = node.metadata.get("status")
        semantics[node_id] = {
            "type": node.type_str,
            "status": status.strip() or None if isinstance(status, str) else None,
        }

    result: Dict[str, Any] = {"success": True, "nodes": semantics}
    if with_edges:
        narrowed = decision.graph_access.enabled
        result["edges"] = [
            {
                "id": edge.id,
                "source": edge.source,
                "target": edge.target,
                "type": edge.type_str,
            }
            for edge in storage.get_edges_between_nodes(list(semantics))
            if not narrowed
            or access.is_edge_visible(edge, storage, decision.graph_access)
        ]
    return result


def get_saved_view(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    name: str,
) -> Dict[str, Any]:
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target="get_saved_view"
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target="get_saved_view", decision=decision
        )

    results = storage.search_nodes(
        query=name,
        node_types=[NodeType.SAVED_VIEW, NodeType.VISUALIZATION_VIEW],
        limit=max(100, storage.get_node_count())
        if decision.graph_access.enabled
        else 1,
    )

    visible_views = [
        view
        for view in results
        if view.name == name and access.is_node_visible(view, decision.graph_access)
    ]

    if not visible_views:
        return {"success": False, "error": f"View '{name}' not found."}

    view_node = visible_views[0]
    # Defense in depth: a view saved before saved_view_annotation_error existed
    # (or whose metadata reached storage by some other path) must not make a
    # viewer fetch a remote host merely by opening it — never read
    # view_node.metadata directly below, only this sanitized copy.
    safe_metadata = sanitize_saved_view_metadata(view_node.metadata)

    position_map: Dict[str, Any] = {}
    node_ids: List[str] = []
    hidden_node_ids: List[str] = []

    view_data = safe_metadata.get("view_data", {})
    if view_data and "nodes" in view_data:
        node_position_data = view_data.get("nodes", [])
        hidden_node_ids = view_data.get("hidden_nodes", [])
        position_map = {
            item["id"]: item.get("position")
            for item in node_position_data
            if isinstance(item, dict)
        }
        node_ids = list(position_map.keys())
    elif "node_ids" in safe_metadata:
        node_ids = safe_metadata.get("node_ids", [])
        position_map = safe_metadata.get("positions", {})
        hidden_node_ids = safe_metadata.get("hidden_nodes", [])
    else:
        return {"success": False, "error": f"View '{name}' contains no nodes."}

    actual_node_ids = [nid for nid in node_ids if not nid.startswith("group-")]
    group_ids = [nid for nid in node_ids if nid.startswith("group-")]

    visible_node_ids = []
    nodes = []
    for node_id in actual_node_ids:
        node = storage.get_node(node_id)
        if node and access.is_node_visible(node, decision.graph_access):
            visible_node_ids.append(node_id)
            nodes.append(serialize_node(node))

    if not nodes:
        return {
            "success": False,
            "error": f"No nodes could be loaded from view '{name}'. The referenced nodes may have been deleted.",
        }

    edges = serialize_edges(storage.get_edges_between_nodes(visible_node_ids))

    annotation_document = safe_metadata.get("annotation_document")
    legacy_from_document = _annotation_document_to_legacy_metadata(annotation_document)
    saved_groups = safe_metadata.get("groups", [])
    if annotation_document:
        group_data = saved_groups or legacy_from_document["groups"]
    elif saved_groups:
        group_data = saved_groups
    else:
        group_data = []
        for group_id in group_ids:
            group_position = position_map.get(group_id)
            if group_position:
                group_data.append({"id": group_id, "position": group_position})

    visible_node_id_set = set(visible_node_ids)
    filtered_position_map = {
        item_id: position
        for item_id, position in position_map.items()
        if item_id in visible_node_id_set or item_id.startswith("group-")
    }
    filtered_hidden_node_ids = [
        node_id for node_id in hidden_node_ids if node_id in visible_node_id_set
    ]
    legacy_parent_ids = (
        safe_metadata.get("parentIds", {}) or legacy_from_document["parentIds"]
    )
    parent_ids = {
        node_id: group_id
        for node_id, group_id in legacy_parent_ids.items()
        if node_id in visible_node_id_set
    }

    result = {
        "success": True,
        "nodes": nodes,
        "edges": edges,
        "positions": filtered_position_map,
        "hidden_node_ids": filtered_hidden_node_ids,
        "groups": group_data,
        "parentIds": parent_ids,
        "annotations": safe_metadata.get("annotations", [])
        or legacy_from_document["annotations"],
        "action": "load_visualization",
    }
    if annotation_document:
        result["annotation_schema_version"] = safe_metadata.get(
            "annotation_schema_version", 1
        )
        result["annotation_document"] = annotation_document
    return result


def list_saved_views(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
) -> Dict[str, Any]:
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target="list_saved_views"
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target="list_saved_views", decision=decision
        )

    views = storage.search_nodes(
        query="",
        node_types=[NodeType.SAVED_VIEW, NodeType.VISUALIZATION_VIEW],
        limit=100,
    )

    view_list = []
    for view in views:
        if not access.is_node_visible(view, decision.graph_access):
            continue

        if "node_ids" in view.metadata:
            referenced_node_ids = view.metadata.get("node_ids", [])
        else:
            referenced_node_ids = [
                item.get("id")
                for item in view.metadata.get("view_data", {}).get("nodes", [])
                if isinstance(item, dict)
            ]
        node_count = len(
            [
                node_id
                for node_id in referenced_node_ids
                if not str(node_id).startswith("group-")
                and access.is_node_visible(
                    storage.get_node(node_id), decision.graph_access
                )
            ]
        )
        view_list.append(
            {
                "id": view.id,
                "name": view.name,
                "description": view.description,
                "summary": view.summary,
                "created_at": view.created_at.isoformat() if view.created_at else None,
                "node_count": node_count,
            }
        )

    return {"success": True, "views": view_list, "total": len(view_list)}


def export_graph(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    *,
    requires_admin: bool = False,
) -> Dict[str, Any]:
    """The whole graph the caller may read; with ``requires_admin``
    (EXPORT_REQUIRES_ADMIN) the hook must also grant the admin action."""
    from datetime import datetime, timezone

    from .serializers import serialize_edges as ser_edges, serialize_nodes as ser_nodes

    if requires_admin:
        denied = access.authorize_graph_access(
            hook, action=GRAPH_ACTION_ADMIN, target="export_graph"
        )
        if denied is not None:
            return denied

    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target="export_graph"
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target="export_graph", decision=decision
        )

    source_nodes = storage.get_all_nodes()
    source_edges = storage.get_all_edges()
    # In a staged session the view leaves out layer entries the narrowing
    # does not cover; the boundary counts them as omitted, as on the graph.
    unnarrowed = getattr(storage, "unnarrowed", None)
    counted = unnarrowed() if unnarrowed is not None else None
    total_nodes = len(counted.get_all_nodes() if counted else source_nodes)
    total_edges = len(counted.get_all_edges() if counted else source_edges)
    visible_nodes, visible_edges = access.filter_nodes_and_edges(
        nodes=source_nodes,
        edges=source_edges,
        graph_access=decision.graph_access,
    )
    all_nodes = ser_nodes(visible_nodes)
    all_edges = ser_edges(visible_edges)
    export_boundary = access.build_export_boundary_summary(
        target="export_graph",
        decision=decision,
        visible_nodes=visible_nodes,
        visible_edges=visible_edges,
        total_nodes=total_nodes,
        total_edges=total_edges,
    )

    return {
        "version": "1.0",
        "exportDate": datetime.now(timezone.utc).isoformat(),
        "nodes": all_nodes,
        "edges": all_edges,
        "total_nodes": len(all_nodes),
        "total_edges": len(all_edges),
        "export_boundary": export_boundary,
    }


def export_graph_archive(
    storage: "GraphStorage",
    hook: "GraphAuthorizationHook",
    *,
    requires_admin: bool = False,
) -> Dict[str, Any]:
    """Build the ZIP archive for ``GET /export/archive``.

    Calls ``export_graph`` directly for the document itself, rather than
    re-evaluating access, so the plain export and the archive can never
    disagree about what a narrowed caller may see. The embeddings included
    are narrowed the same way: only vectors for node ids that made it into
    that document's ``nodes`` list, never a wider set — an archive must not
    leak a vector for a node the plain export would have excluded.

    Returns ``{"success": True, "archive_bytes": bytes}`` on success, or the
    same access-denied shape ``export_graph`` returns on denial (checked with
    ``result.get("error_code") == "access_denied"``, exactly like every other
    caller of this module).
    """
    document = export_graph(storage, hook, requires_admin=requires_admin)
    if document.get("error_code") == "access_denied":
        return document

    exported_ids = {node["id"] for node in document["nodes"]}
    embedding_vectors = {
        node_id: vector
        for node_id, vector in storage.vector_store.export_vectors().items()
        if node_id in exported_ids
    }

    archive_bytes = graph_archive.build_archive_bytes(
        document,
        embedding_vectors=embedding_vectors,
        embedding_model=storage.vector_store.model_name,
    )
    return {"success": True, "archive_bytes": archive_bytes}
