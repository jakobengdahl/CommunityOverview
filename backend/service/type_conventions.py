"""Per-node-type conventions digest: what the schema allows for a type and
how the graph, as the requesting actor sees it, actually uses that type.

Each entry has three parts:

- ``schema``: the type's description, fields and the relationships its
  source/target applicability allows.
- ``usage``: aggregates over visible, non-archived nodes and edges.
- ``hints``: a few compact suggestions derived from ``usage``, each with a
  ``kind``, a ``key`` and ``source: "generated"``.

A type with authored conventions in the schema also has ``authored``: its
non-empty rule lists, placed before ``hints``. Authored rules win on
conflict: authored ``naming`` drops the generated ``name_pattern`` hint and
authored ``preferred_relationships`` the generated ``relationship`` hints.
"""

import copy
import re
import time
from collections import Counter, defaultdict, namedtuple
from contextlib import nullcontext
from threading import Lock

from backend.core.models import Node
from backend.runtime.authorization import GRAPH_ACTION_READ

from . import access
from .graph_profile import MAX_ITEMS, bounded

TARGET = "get_type_conventions"
# The digest also follows other replicas' writes, which raise no local event.
CACHE_TTL_SECONDS = 60.0
TOP_N = 5
# A usage hint needs this share of the type's nodes and at least two of them.
HINT_MIN_SHARE = 0.3
MAX_HINTS = 4

_ACRONYM = r"[A-Z][A-Z0-9&]*[A-Z0-9](?:\.[A-Z0-9]+)*"
# Ordered: the first pattern a name matches is its pattern.
NAME_PATTERNS = (
    ("acronym_dash_name", re.compile(rf"^{_ACRONYM}\s+[-–—:]\s+\S")),
    ("name_paren_acronym", re.compile(rf"^.*\S\s+\({_ACRONYM}\)$")),
    ("acronym_only", re.compile(rf"^{_ACRONYM}$")),
    ("name_dash_qualifier", re.compile(r"^\S.*\s[-–—:]\s+\S")),
)
PLAIN = "plain"

_MODEL_FIELDS = frozenset(Node.model_fields)

_Node = namedtuple("_Node", "id name type subtypes present graph_id")
_Edge = namedtuple("_Edge", "source type target label")


def name_pattern(name):
    for pattern, regex in NAME_PATTERNS:
        if regex.match(name):
            return pattern
    return PLAIN


def _present(node, fields):
    """The schema fields that hold a value on ``node``; extra fields live in
    metadata."""
    metadata = node.metadata or {}
    return frozenset(
        f
        for f in fields
        if (getattr(node, f, None) if f in _MODEL_FIELDS else metadata.get(f))
        not in (None, "", [], {})
    )


def snapshot(storage, schema):
    """Copy the fields ``aggregate`` reads, under the storage write lock."""
    fields = {
        name: tuple(cfg.get("fields", ()))
        for name, cfg in schema.get("node_types", {}).items()
    }
    with getattr(storage, "write_lock", nullcontext()):
        nodes = [
            _Node(
                n.id,
                n.name,
                n.type_str,
                tuple(dict.fromkeys(n.subtypes)),
                _present(n, fields.get(n.type_str, ())),
                access.node_graph_id(n),
            )
            for n in storage.get_all_nodes()
            if not n.archived
        ]
        edges = [
            _Edge(e.source, e.type_str, e.target, (e.label or "").strip())
            for e in storage.get_all_edges()
            if not e.archived
        ]
    return nodes, edges


def _shares(counter, total, key, limit=TOP_N):
    return [
        {key: bounded(k), "count": v, "share": round(v / total, 3)}
        for k, v in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    ]


def _patterns(names):
    counts = Counter()
    examples = {}
    for name in names:
        pattern = name_pattern(name)
        counts[pattern] += 1
        examples.setdefault(pattern, name)
    result = _shares(counts, len(names), "pattern")
    for item in result:
        item["example"] = bounded(examples[item["pattern"]])
    return result


def aggregate(graph, graph_access):
    """Usage per node type over the part of ``graph`` ``graph_access`` sees."""
    nodes = [n for n in graph[0] if graph_access.matches(graph_id=n.graph_id)]
    by_id = {n.id: n for n in nodes}
    # As ``access.filter_nodes_and_edges``: an edge needs both endpoints visible.
    edges = [e for e in graph[1] if e.source in by_id and e.target in by_id]

    by_type = defaultdict(list)
    for node in nodes:
        by_type[node.type].append(node)
    pairs = defaultdict(lambda: (Counter(), Counter()))
    # (type, direction, relationship type, other type) -> node ids with one.
    linked = defaultdict(set)
    for edge in edges:
        source, target = by_id[edge.source], by_id[edge.target]
        types, labels = pairs[(source.type, target.type)]
        types[edge.type] += 1
        if edge.label:
            labels[edge.label] += 1
        linked[(source.type, "outgoing", edge.type, target.type)].add(source.id)
        linked[(target.type, "incoming", edge.type, source.type)].add(target.id)

    coverage = defaultdict(list)
    for (node_type, direction, rel, other), ids in linked.items():
        coverage[node_type].append((direction, rel, other, len(ids)))

    usage = {}
    for node_type, members in by_type.items():
        total = len(members)
        subtype_members = defaultdict(list)
        for node in members:
            for subtype in node.subtypes:
                subtype_members[subtype].append(node.name)
        subtypes = sorted(subtype_members.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        fields = Counter(f for node in members for f in node.present)
        usage[node_type] = {
            "node_count": total,
            "subtypes": [
                {
                    "subtype": bounded(subtype),
                    "count": len(names),
                    "name_patterns": _patterns(names),
                }
                for subtype, names in subtypes[:MAX_ITEMS]
            ],
            "name_patterns": _patterns([n.name for n in members]),
            "field_completeness": {
                bounded(f): round(v / total, 3) for f, v in sorted(fields.items())
            },
            "relationships": [
                {
                    "direction": direction,
                    "relationship_type": bounded(rel),
                    "other_type": bounded(other),
                    "node_count": count,
                    "node_share": round(count / total, 3),
                }
                for direction, rel, other, count in sorted(
                    coverage[node_type], key=lambda c: (-c[3], c[:3])
                )[:MAX_ITEMS]
            ],
            "pairs": [],
        }
    for (source_type, target_type), (types, labels) in sorted(pairs.items()):
        total = sum(types.values())
        pair = {
            "source_type": bounded(source_type),
            "target_type": bounded(target_type),
            "edge_count": total,
            "relationship_types": _shares(types, total, "relationship_type"),
            "labels": _shares(labels, total, "label"),
        }
        usage[source_type]["pairs"].append(pair)
        if target_type != source_type:
            usage[target_type]["pairs"].append(pair)
    for entry in usage.values():
        entry["pairs"] = sorted(entry["pairs"], key=lambda p: -p["edge_count"])[
            :MAX_ITEMS
        ]
    return usage


def _allows(rules, node_type):
    return not rules or "*" in rules or node_type in rules


def schema_conventions(schema, node_type):
    """What the schema says about ``node_type``; empty rule lists allow any."""
    config = schema.get("node_types", {}).get(node_type, {})
    outgoing, incoming = [], []
    for rel, rel_config in sorted(schema.get("relationship_types", {}).items()):
        sources = list(rel_config.get("source_types") or [])
        targets = list(rel_config.get("target_types") or [])
        if _allows(sources, node_type):
            outgoing.append(
                {
                    "relationship_type": rel,
                    "target_types": targets or ["*"],
                    "description": rel_config.get("description", ""),
                }
            )
        if _allows(targets, node_type):
            incoming.append(
                {
                    "relationship_type": rel,
                    "source_types": sources or ["*"],
                    "description": rel_config.get("description", ""),
                }
            )
    return {
        "description": config.get("description", ""),
        "fields": list(config.get("fields", [])),
        "relationships": {"outgoing": outgoing, "incoming": incoming},
    }


def generated_hints(usage):
    """At most ``MAX_HINTS`` suggestions a person or assistant can act on."""
    if not usage:
        return []
    hints = []
    for rel in usage["relationships"]:
        if len(hints) == 2:
            break
        if rel["node_share"] >= HINT_MIN_SHARE and rel["node_count"] >= 2:
            hints.append(
                {
                    "kind": "relationship",
                    "key": f"{rel['direction']}:{rel['relationship_type']}:"
                    f"{rel['other_type']}",
                    "direction": rel["direction"],
                    "relationship_type": rel["relationship_type"],
                    "other_type": rel["other_type"],
                    "share": rel["node_share"],
                }
            )
    if usage["subtypes"]:
        hints.append(
            {
                "kind": "subtypes",
                "key": "subtypes",
                "subtypes": [
                    {"subtype": s["subtype"], "count": s["count"]}
                    for s in usage["subtypes"][:3]
                ],
            }
        )
    top = usage["name_patterns"][0] if usage["name_patterns"] else None
    if (
        top
        and top["pattern"] != PLAIN
        and top["share"] >= HINT_MIN_SHARE
        and top["count"] >= 2
    ):
        hints.append(
            {
                "kind": "name_pattern",
                "key": "name_pattern",
                "pattern": top["pattern"],
                "share": top["share"],
                "example": top["example"],
            }
        )
    for hint in hints:
        hint["source"] = "generated"
    return hints[:MAX_HINTS]


# Generated hint kinds an authored rule list replaces.
AUTHORED_OVERRIDES = {
    "naming": "name_pattern",
    "preferred_relationships": "relationship",
}


def conventions_for_type(schema, usage, node_type):
    entry_usage = usage.get(node_type)
    config = schema.get("node_types", {}).get(node_type, {})
    authored = copy.deepcopy(config.get("conventions") or {})
    replaced = {AUTHORED_OVERRIDES[k] for k in authored if k in AUTHORED_OVERRIDES}
    entry = {
        "node_type": node_type,
        "schema": schema_conventions(schema, node_type),
        # A copy: ``usage`` may be the cache's, shared by every caller.
        "usage": copy.deepcopy(entry_usage) if entry_usage else {"node_count": 0},
    }
    if authored:
        entry["authored"] = authored
    entry["hints"] = [
        h for h in generated_hints(entry_usage) if h["kind"] not in replaced
    ]
    return entry


def digest(schema, usage, node_type=None):
    if node_type is not None:
        if node_type not in schema.get("node_types", {}) and node_type not in usage:
            return {
                "success": False,
                "error": "unknown_node_type",
                "message": f"Unknown node type: {node_type}",
            }
        names = [node_type]
    else:
        names = sorted(set(schema.get("node_types", {})) | set(usage))
    return {
        "node_types": [conventions_for_type(schema, usage, n) for n in names],
    }


class TypeConventionsCache:
    """Usage per access scope, dropped on every graph write or reload and
    after ``ttl`` seconds.

    ``invalidate`` runs under the storage write lock, so this lock is never
    held while the snapshot takes that lock.
    """

    def __init__(self, ttl=CACHE_TTL_SECONDS, clock=time.monotonic):
        self.ttl, self.clock = ttl, clock
        self.lock = Lock()
        self.epoch = 0
        self.graph = None  # (epoch, taken_at, snapshot)
        self.usage = {}  # scope -> usage, for ``self.graph``

    def invalidate(self, event=None):
        with self.lock:
            self.epoch += 1
            self.graph = None
            self.usage = {}

    def get(self, storage, schema, graph_access):
        with self.lock:
            epoch, graph = self.epoch, self.graph
            if graph is not None and self.clock() - graph[1] < self.ttl:
                try:
                    return self.usage[graph_access]
                except (KeyError, TypeError):
                    pass
            else:
                graph = None
        if graph is None:
            graph = (epoch, self.clock(), snapshot(storage, schema))
        usage = aggregate(graph[2], graph_access)
        with self.lock:
            if self.epoch == epoch:
                if self.graph is not graph:
                    self.graph, self.usage = graph, {}
                try:
                    self.usage[graph_access] = usage
                except TypeError:  # A hook's unhashable scope is not shared.
                    pass
        return usage


def get_type_conventions(storage, hook, schema, node_type=None, cache=None):
    """The digest as the hook lets the caller see the graph. ``cache`` is
    used only for the main graph, never for a session's composed view."""
    decision = access.evaluate_graph_access(
        hook, action=GRAPH_ACTION_READ, target=TARGET
    )
    if not decision.allowed:
        return access.build_access_denied_result(
            action=GRAPH_ACTION_READ, target=TARGET, decision=decision
        )
    if cache is None:
        usage = aggregate(snapshot(storage, schema), decision.graph_access)
    else:
        usage = cache.get(storage, schema, decision.graph_access)
    return digest(schema, usage, node_type)
