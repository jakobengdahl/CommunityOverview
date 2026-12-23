"""What in the graph deviates from its schema or looks unfinished: read-only
checks, computed per call over what the caller may see.

A profile switches a check off with ``schema.content_checks``. System nodes
(agents, skills, saved views) are the app's own and are not judged.
"""

from collections import defaultdict
from contextlib import nullcontext

from backend.config.config_loader import CONTENT_CHECKS, SYSTEM_NODE_TYPES
from backend.core.storage import edge_applicability_error
from backend.runtime.authorization import GRAPH_ACTION_READ

from . import access
from .graph_profile import bounded

TARGET = "list_content_warnings"
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
# Nodes listed on one duplicate_name item; ``node_count`` holds the total.
MAX_GROUP_NODES = 10


def _ref(node, node_id):
    if node is None:
        return {"id": node_id, "name": None, "type": None}
    return {"id": node.id, "name": bounded(node.name), "type": bounded(node.type_str)}


def _edge_item(edge, source, target, **extra):
    return {
        "edge_id": edge.id,
        "relationship_type": bounded(edge.type_str),
        "nodes": [_ref(source, edge.source), _ref(target, edge.target)],
        **extra,
    }


def _name_key(name):
    return " ".join((name or "").split()).casefold()


def _duplicate_items(nodes):
    """Nodes of one type that share a name or alias, one item per group."""
    groups = defaultdict(dict)
    for node in nodes:
        for name in (node.name, *(node.aliases or [])):
            if key := _name_key(name):
                groups[(node.type_str, key)][node.id] = node
    # Nodes sharing both a name and an alias are one group, not two.
    distinct = {
        frozenset(members): list(members.values())
        for members in groups.values()
        if len(members) > 1
    }
    return [
        {
            "nodes": [_ref(n, n.id) for n in members[:MAX_GROUP_NODES]],
            "node_count": len(members),
        }
        for members in distinct.values()
    ]


def find_warnings(storage, schema, graph_access):
    """Every check's items, by check code."""
    with getattr(storage, "write_lock", nullcontext()):
        all_nodes = {n.id: n for n in storage.get_all_nodes()}
        edges = [e for e in storage.get_all_edges() if not e.archived]
    nodes = {
        node_id: n
        for node_id, n in all_nodes.items()
        if not n.archived and access.is_node_visible(n, graph_access)
    }
    node_types = schema.get("node_types", {})
    relationship_types = schema.get("relationship_types", {})
    system = set(SYSTEM_NODE_TYPES) | {
        name for name, cfg in node_types.items() if cfg.get("category") == "system"
    }

    found = {code: [] for code in CONTENT_CHECKS}
    connected = set()
    for edge in edges:
        source, target = nodes.get(edge.source), nodes.get(edge.target)
        if source is None or target is None:
            # Under a narrowed view a missing endpoint cannot be told apart
            # from a hidden one without saying that something is hidden.
            if not graph_access.enabled and (
                edge.source not in all_nodes or edge.target not in all_nodes
            ):
                found["missing_node"].append(_edge_item(edge, source, target))
            continue
        connected.update((source.id, target.id))
        if source.type_str in system or target.type_str in system:
            continue
        if edge.type_str not in relationship_types:
            found["unknown_relationship_type"].append(_edge_item(edge, source, target))
        elif message := edge_applicability_error(edge.type_str, source, target):
            found["relationship_rule"].append(
                _edge_item(edge, source, target, message=message)
            )

    content = [n for n in nodes.values() if n.type_str not in system]
    found["duplicate_name"] = _duplicate_items(content)
    for node in content:
        item = {"nodes": [_ref(node, node.id)]}
        if node.type_str not in node_types:
            found["unknown_node_type"].append(item)
        if not (node.description or "").strip():
            found["missing_description"].append(item)
        if node.id not in connected:
            found["no_connections"].append(item)
    return found


def _order(item):
    first = item["nodes"][0]
    return (first["name"] or "").casefold(), first["id"], item.get("edge_id", "")


def list_content_warnings(storage, hook, schema, limit=DEFAULT_LIMIT):
    """The enabled checks in ``CONTENT_CHECKS`` order, each with its ``count``
    and at most ``limit`` items."""
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target=TARGET
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target=TARGET, decision=decision
        )
    limit = max(1, min(limit, MAX_LIMIT))
    enabled = schema.get("content_checks", {})
    found = find_warnings(storage, schema, decision.graph_access)
    checks = [
        {
            "code": code,
            "level": level,
            "count": len(found[code]),
            "items": sorted(found[code], key=_order)[:limit],
        }
        for code, level in CONTENT_CHECKS.items()
        if enabled.get(code, True)
    ]
    return {
        "success": True,
        "warning_count": sum(c["count"] for c in checks),
        "checks": checks,
    }
