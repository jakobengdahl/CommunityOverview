# covers: scripts/migrate_agent_modes.py
"""scripts/migrate_agent_modes.py stores manual on Agent nodes without a mode."""

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
from scripts.migrate_agent_modes import main, migrate  # noqa: E402


def test_migration_sets_manual_only_where_absent_and_is_idempotent(tmp_path):
    graph = {
        "nodes": [
            {"id": "legacy", "type": "Agent", "metadata": {"enabled": True}},
            {"id": "bare", "type": "Agent"},
            {"id": "ext", "type": "Agent", "metadata": {"agent_mode": "external"}},
            {"id": "odd", "type": "Agent", "metadata": {"agent_mode": "robot"}},
            {"id": "scalar", "type": "Agent", "metadata": "kept"},
            {"id": "null", "type": "Agent", "metadata": None},
            {"id": "actor", "type": "Actor", "metadata": {}},
        ],
        "edges": [],
    }
    path = tmp_path / "graph.json"
    path.write_text(json.dumps(graph))

    main(["migrate", str(path)])
    assert json.loads(path.read_text()) == graph

    main(["migrate", str(path), "--write"])
    once = json.loads(path.read_text())
    modes = {
        n["id"]: n.get("metadata", {}).get("agent_mode")
        for n in once["nodes"]
        if n["id"] not in ("scalar", "null")
    }
    assert modes == {
        "legacy": "manual",
        "bare": "manual",
        "ext": "external",
        "odd": "robot",
        "actor": None,
    }
    assert once["nodes"][0]["metadata"]["enabled"] is True
    # Null or non-object metadata is reported, never replaced.
    assert once["nodes"][4]["metadata"] == "kept"
    assert once["nodes"][5]["metadata"] is None
    assert migrate(once) == ([], ["odd"], ["scalar", "null"])

    main(["migrate", str(path), "--write"])
    assert json.loads(path.read_text()) == once


def test_store_migration_writes_only_migrated_nodes_at_their_read_revision(
    tmp_path, monkeypatch
):
    from backend.core.storage_backends import (
        BackendCapabilities,
        FileGraphPersistenceBackend,
    )
    from scripts import migrate_agent_modes

    class EnforcingStore(FileGraphPersistenceBackend):
        """Stands in for PostgreSQL: a store that enforces revisions."""

        batches = []

        def capabilities(self):
            return BackendCapabilities(
                incremental_writes=True, transactions=True, revision_enforcement=True
            )

        def read_write_evidence(self, *args, **kwargs):
            return None

        def apply_batch(self, operations, *args, **kwargs):
            self.batches.append(list(operations))
            super().apply_batch(operations)

    path = tmp_path / "graph.json"
    path.write_text(
        json.dumps(
            {
                "nodes": [
                    {"id": "legacy", "type": "Agent", "metadata": {}, "revision": 7},
                    {
                        "id": "done",
                        "type": "Agent",
                        "metadata": {"agent_mode": "manual"},
                    },
                    {"id": "actor", "type": "Actor", "metadata": {}},
                ],
                "edges": [],
            }
        )
    )
    monkeypatch.setattr(
        migrate_agent_modes,
        "_configured_backend",
        lambda: ("store", EnforcingStore(path)),
    )

    main(["migrate", "--store"])
    assert EnforcingStore.batches == []

    main(["migrate", "--store", "--write"])
    [batch] = EnforcingStore.batches
    assert [(op.entity_id, op.expected_revision) for op in batch] == [("legacy", 7)]
    stored = {n["id"]: n for n in EnforcingStore(path).load_graph_data()["nodes"]}
    assert stored["legacy"]["metadata"] == {"agent_mode": "manual"}
    assert "agent_mode" not in stored["actor"]["metadata"]
