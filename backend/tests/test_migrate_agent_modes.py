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
