# covers: backend/config/config_loader.py, scripts/strip_profile_runtime_nodes.py
"""Integrity checks for the demo profile's seed graph and session-layer example."""

import json
import shutil
from pathlib import Path

import pytest

from backend.config import config_loader
from backend.core import GraphStorage, layer_store
from backend.core.session_manager import SessionManager
from backend.core.session_store import InMemorySessionPersistenceBackend, SessionStore
from backend.core.storage_backends import FileGraphPersistenceBackend
from backend.core.system_node_rules import metadata_error
from backend.core.write_modes import WriteModes
from backend.runtime.session_context import bind_session
from backend.service import GraphService
from scripts.strip_profile_runtime_nodes import strip

PROFILE_DIR = Path(__file__).resolve().parents[2] / "config" / "demo"
SYSTEM_EXAMPLES = {"ActiveKnowledgeCollection", "CollectionResponse"}


def _load(name):
    return json.loads((PROFILE_DIR / name).read_text(encoding="utf-8"))


def _violations(schema, nodes, edges):
    """Seed-rule breaches: unknown types, metadata outside the type's fields,
    edges whose endpoint types the relationship does not allow."""
    found = []
    for node in nodes.values():
        node_type = schema["node_types"].get(node["type"])
        if node_type is None:
            found.append((node["id"], node["type"]))
        elif node["type"] in SYSTEM_EXAMPLES:
            if metadata_error(node["type"], node["metadata"]):
                found.append(node["id"])
        else:
            fields = node_type["fields"]
            found += [(node["id"], k) for k in node["metadata"] if k not in fields]
    for edge in edges:
        rule = schema["relationship_types"].get(edge["type"])
        source, target = nodes[edge["source"]]["type"], nodes[edge["target"]]["type"]
        # An empty rule list allows any type.
        if (
            rule is None
            or source not in (rule.get("source_types") or [source])
            or target not in (rule.get("target_types") or [target])
        ):
            found.append(edge["id"])
    return found


@pytest.fixture
def profile_schema(monkeypatch):
    monkeypatch.setenv("SCHEMA_FILE", str(PROFILE_DIR / "schema_config.json"))
    config_loader.reset_loader()
    yield config_loader.get_schema()
    config_loader.reset_loader()


def test_seed_loads_validates_and_covers_every_node_and_relationship_type(
    profile_schema, tmp_path
):
    graph = _load("graph.json")
    declared = _load("schema_config.json")["schema"]
    nodes = {n["id"]: n for n in graph["nodes"]}
    shutil.copy(PROFILE_DIR / "graph.json", tmp_path / "graph.json")
    loaded = GraphStorage(json_path=str(tmp_path / "graph.json"))

    assert _violations(profile_schema, nodes, graph["edges"]) == []
    assert {n["type"] for n in nodes.values()} == (
        set(declared["node_types"]) | SYSTEM_EXAMPLES
    )
    # USES_SKILL links Agent to Skill, runtime state a seed must not carry.
    assert {e["type"] for e in graph["edges"]} == (
        set(declared["relationship_types"]) - {"USES_SKILL"}
    )
    assert len(loaded.get_all_nodes()) == len(nodes)
    assert not strip(graph)


def test_session_layer_example_stages_on_the_seed_without_touching_it(
    profile_schema, tmp_path
):
    layer = _load("session_layer.json")
    shutil.copy(PROFILE_DIR / "graph.json", tmp_path / "graph.json")
    backend = FileGraphPersistenceBackend(tmp_path / "graph.json", staged_sessions=True)
    storage = GraphStorage(str(tmp_path / "graph.json"), persistence_backend=backend)
    write_modes = WriteModes(storage.layer_store, max_entries=1000)
    manager = SessionManager(
        SessionStore(
            InMemorySessionPersistenceBackend(),
            staged_status=write_modes.staged_status,
        ),
        write_modes=write_modes,
    )
    service = GraphService(storage)
    service.attach_sessions(manager)
    before = {nid: n.to_dict() for nid, n in storage.nodes.items()}
    session_id = manager.create_session("demo", "staged").id

    with bind_session(session_id):
        added = service.add_nodes(**layer["add_nodes"])
        updated = [service.update_node(**u) for u in layer["update_node"]]

    assert added["staged"] and all(u["staged"] for u in updated)
    assert {nid: n.to_dict() for nid, n in storage.nodes.items()} == before
    entries = storage.layer_store.load_layer(session_id)
    assert {(e["kind"], e["entity_id"]) for e in entries} == {
        *(("node", n["id"]) for n in layer["add_nodes"]["nodes"]),
        *(("edge", e["id"]) for e in layer["add_nodes"]["edges"]),
        *(("node", u["node_id"]) for u in layer["update_node"]),
    }
    assert layer_store.STATUS_ACTIVE == storage.layer_store.staged_status(session_id)
    storage.shutdown_events()
