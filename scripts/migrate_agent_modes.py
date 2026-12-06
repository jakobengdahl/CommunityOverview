#!/usr/bin/env python3
"""Give every Agent node in a graph file an explicit ``metadata.agent_mode``.

Agent nodes written before the field existed read as ``manual``, so this is a
normalisation, not a repair: it stores ``manual`` where the field is absent,
which is how the runtime already treats them. A node with a value outside the
known modes is reported and left as is; it reads as unavailable and never
runs until a person sets a valid mode. A node whose metadata is present but
not an object (``null`` included) is reported and left as is too: replacing it
would lose or overrule what is stored, so the operator fixes it by hand.

Usage: migrate_agent_modes.py <graph.json> --journal-path <path> [--write]
       migrate_agent_modes.py --store [--write]

``--store`` migrates the graph store the deployment's environment selects
(``GRAPH_BACKEND``, PostgreSQL included), as the application would open it.
Only the migrated nodes are written, in one batch; where the store enforces
revisions, a node changed since it was read fails the batch and nothing is
written.

For file mode, stop the service and specify the journal path used by its file
store, including any custom path or path derived from a symlink. A non-empty
journal must first be drained by the file store.
"""

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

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


def migrate_store(backend: Any, write: bool) -> Tuple[List[str], List[str], List[str]]:
    """Migrate a persistence backend's graph; with ``write``, store only the
    migrated nodes, each expected at the revision it was read at."""
    from backend.core.storage_backends import EntityOperation, capabilities_of

    graph = backend.load_graph_data()
    result = migrate(graph)
    if write and result[0]:
        enforced = capabilities_of(backend).revision_enforcement
        by_id = {node["id"]: node for node in graph["nodes"]}
        backend.apply_batch(
            [
                EntityOperation(
                    "node",
                    "upsert",
                    node_id,
                    by_id[node_id],
                    expected_revision=(
                        by_id[node_id].get("revision", 0) if enforced else None
                    ),
                )
                for node_id in result[0]
            ]
        )
    return result


def _configured_backend() -> Tuple[str, Any]:
    from backend.api_host.config import AppConfig
    from backend.api_host.persistence import build_persistence_backend
    from backend.core.storage_backends import FileGraphPersistenceBackend

    config = AppConfig.from_env()
    backend = build_persistence_backend(config)
    if backend is None:
        backend = FileGraphPersistenceBackend(config.get_graph_path())
    return f"GRAPH_BACKEND={config.graph_backend}", backend


def main(argv: List[str]) -> int:
    if len(argv) < 2:
        sys.exit(__doc__)
    write = "--write" in argv
    if argv[1] == "--store":
        path, backend = _configured_backend()
        try:
            migrated, invalid, unusable = migrate_store(backend, write)
        finally:
            close = getattr(backend, "close", None)
            if close:
                close()
    else:
        path = argv[1]
        graph_path = Path(path)
        if argv.count("--journal-path") != 1:
            sys.exit(
                "Specify the service's actual file-store journal with --journal-path; stop the service and drain the journal before running this migration."
            )
        index = argv.index("--journal-path")
        if index + 1 >= len(argv) or argv[index + 1].startswith("--"):
            sys.exit(
                "--journal-path requires the service's actual journal path; stop the service and drain the journal before running this migration."
            )
        # A backend may derive its journal from either spelling or use a custom
        # path. The operator must supply the actual path; check both defaults too.
        paths = {Path(argv[index + 1])}
        for candidate in (graph_path, graph_path.resolve()):
            paths.add(candidate.with_name(candidate.stem + ".journal.ndjson"))
        for journal_path in paths:
            try:
                journal_size = journal_path.stat().st_size
            except FileNotFoundError:
                continue
            except OSError as exc:
                sys.exit(
                    f"Cannot inspect {journal_path}: {exc}; stop the service and drain the file-store journal before running this migration."
                )
            if journal_size or not journal_path.is_file():
                sys.exit(
                    f"{journal_path} is not empty or is not a file; stop the service and drain the "
                    "file-store journal before running this migration."
                )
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
    if migrated and not write:
        sys.stdout.write("dry run; pass --write to save\n")
    elif migrated and argv[1] != "--store":
        with open(path, "w", encoding="utf-8") as f:
            json.dump(graph, f, ensure_ascii=False, indent=2)
            f.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
