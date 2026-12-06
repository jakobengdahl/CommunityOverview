#!/usr/bin/env python3
"""Give every Agent node in a graph file an explicit ``metadata.agent_mode``.

Agent nodes written before the field existed read as ``manual``, so this is a
normalisation, not a repair: it stores ``manual`` where the field is absent,
which is how the runtime already treats them. A node with a value outside the
known modes is reported and left as is; it reads as unavailable and never
runs until a person sets a valid mode. A node whose metadata is present but
not an object (``null`` included) is reported and left as is too: replacing it
would lose or overrule what is stored, so the operator fixes it by hand.

Usage: migrate_agent_modes.py <graph.json> [--write]
"""

import json
import sys
from typing import Any, Dict, List, Tuple

AGENT_MODES = ("manual", "built_in", "external")


def migrate(graph: Dict[str, Any]) -> Tuple[List[str], List[str], List[str]]:
    """Set ``agent_mode`` in place; return (migrated ids, invalid-mode ids,
    non-object-metadata ids)."""
    migrated, invalid, unusable = [], [], []
    for node in graph.get("nodes", []):
        if node.get("type") != "Agent":
            continue
        if "metadata" not in node:
            node["metadata"] = {}
        metadata = node["metadata"]
        if not isinstance(metadata, dict):
            unusable.append(node["id"])
            continue
        if "agent_mode" not in metadata:
            metadata["agent_mode"] = "manual"
            migrated.append(node["id"])
        elif metadata["agent_mode"] not in AGENT_MODES:
            invalid.append(node["id"])
    return migrated, invalid, unusable


def main(argv: List[str]) -> int:
    if len(argv) < 2:
        sys.exit(__doc__)
    path = argv[1]
    with open(path, encoding="utf-8") as f:
        graph = json.load(f)
    migrated, invalid, unusable = migrate(graph)
    sys.stdout.write(f"{path}: {len(migrated)} Agent node(s) set to manual\n")
    if invalid:
        sys.stdout.write(
            f"{len(invalid)} Agent node(s) with an unknown agent_mode left "
            f"unchanged: {', '.join(invalid)}\n"
        )
    if unusable:
        sys.stdout.write(
            f"{len(unusable)} Agent node(s) with null or non-object metadata "
            f"left unchanged; fix by hand: {', '.join(unusable)}\n"
        )
    if "--write" in argv and migrated:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(graph, f, ensure_ascii=False, indent=2)
            f.write("\n")
    elif migrated:
        sys.stdout.write("dry run; pass --write to save\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
