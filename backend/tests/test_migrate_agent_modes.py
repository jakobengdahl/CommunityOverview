# covers: scripts/migrate_agent_modes.py
"""scripts/migrate_agent_modes.py stores manual on Agent nodes without a mode."""

import json
import sys
from pathlib import Path

import pytest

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

    args = [
        "migrate",
        str(path),
        "--journal-path",
        str(tmp_path / "graph.journal.ndjson"),
    ]
    main(args)
    assert json.loads(path.read_text()) == graph

    main(args + ["--write"])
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

    main(args + ["--write"])
    assert json.loads(path.read_text()) == once


@pytest.mark.parametrize("write", [False, True])
@pytest.mark.parametrize("kind", ["default", "symlink", "custom"])
def test_file_mode_refuses_pending_store_journal(tmp_path, write, kind):
    from backend.core.storage_backends import FileGraphPersistenceBackend

    path = tmp_path / "custom.graph.json"
    alias = tmp_path / "alias.json"
    journal = tmp_path / (
        "elsewhere.ndjson" if kind == "custom" else "custom.graph.journal.ndjson"
    )
    backend = FileGraphPersistenceBackend(path, journal_path=journal)
    backend.save_graph_data(
        {"nodes": [{"id": "existing", "type": "Agent", "metadata": {}}], "edges": []}
    )
    backend.upsert_node({"id": "existing", "type": "Agent", "metadata": {}})
    backend.upsert_node({"id": "journal-only", "type": "Agent", "metadata": {}})
    if kind == "symlink":
        alias.symlink_to(path)
    target = alias if kind == "symlink" else path
    actual = tmp_path / "alias.journal.ndjson" if kind == "symlink" else journal
    args = ["migrate", str(target), "--journal-path", str(actual)]
    snapshot_before = path.read_bytes()
    journal_before = journal.read_bytes()

    with pytest.raises(SystemExit, match="stop the service and drain"):
        main(args + (["--write"] if write else []))

    assert path.read_bytes() == snapshot_before
    assert journal.read_bytes() == journal_before
    backend.checkpoint()
    main(args + ["--write"])
    nodes = FileGraphPersistenceBackend(path, journal_path=journal).load_graph_data()[
        "nodes"
    ]
    assert {node["id"]: node["metadata"]["agent_mode"] for node in nodes} == {
        "existing": "manual",
        "journal-only": "manual",
    }


def test_file_mode_refuses_incomplete_journal_without_repairing_it(tmp_path):
    path = tmp_path / "graph.json"
    path.write_text('{"nodes": [], "edges": []}')
    journal = tmp_path / "graph.journal.ndjson"
    journal.write_bytes(b'{"partial":')

    with pytest.raises(SystemExit, match="--journal-path.*stop the service and drain"):
        main(["migrate", str(path), "--write"])
    with pytest.raises(SystemExit, match="journal.ndjson is not empty"):
        main(["migrate", str(path), "--journal-path", str(journal)])
    assert journal.read_bytes() == b'{"partial":'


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
