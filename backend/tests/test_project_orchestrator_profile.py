# covers: scripts/strip_profile_runtime_nodes.py, backend/config/config_loader.py, backend/skills/loader.py
"""Integrity and worked-scenario checks for the project-orchestrator profile."""

import asyncio
import hashlib
import json
import re
import shutil
from pathlib import Path, PurePosixPath

import pytest

from backend.config import config_loader
from backend.core.storage import GraphStorage
from backend.core.template_store import ALLOWED_METADATA, validate_template
from backend.skills.loader import SkillsLoader
from scripts.strip_profile_runtime_nodes import strip

REPO_ROOT = Path(__file__).resolve().parents[2]
PROFILE_DIR = REPO_ROOT / "config" / "project-orchestrator"
# CustomNode.css max-width: nodes in one lane closer than this overlap.
NODE_MAX_WIDTH = 250
MANIFEST_ROLES = {"schema", "seed", "skill", "agent", "view", "prompt", "documentation"}
CRITICAL_PATH = [
    "task-profile-legacy-data",
    "task-define-field-mapping",
    "ms-architecture-signoff",
    "task-build-customer-api",
    "task-build-portal-frontend",
    "task-train-support-staff",
    "task-hypercare-rota",
    "ms-go-live",
]
SCHEDULING_FIELDS = {"duration_days", "status", "percent_complete", "target_date"}


def _load(name):
    return json.loads((PROFILE_DIR / name).read_text(encoding="utf-8"))


def _finishes(graph, delays=None):
    """Earliest finish (days from start) of every Task and Milestone."""
    nodes = {n["id"]: n for n in graph["nodes"]}
    deps = {}
    for e in graph["edges"]:
        if e["type"] == "DEPENDS_ON":
            deps.setdefault(e["source"], []).append(e["target"])
    finish = {}

    def visit(node_id, trail=()):
        assert node_id not in trail, f"DEPENDS_ON cycle through {node_id}"
        if node_id not in finish:
            start = max(
                (visit(d, (*trail, node_id)) for d in deps.get(node_id, [])), default=0
            )
            own = nodes[node_id]["metadata"].get("duration_days", 0)
            finish[node_id] = start + own + (delays or {}).get(node_id, 0)
        return finish[node_id]

    for node_id, node in nodes.items():
        if node["type"] in ("Task", "Milestone"):
            visit(node_id)
    return finish, deps


@pytest.fixture
def profile_schema(monkeypatch):
    monkeypatch.setenv("SCHEMA_FILE", str(PROFILE_DIR / "schema_config.json"))
    config_loader.reset_loader()
    yield config_loader.get_schema()
    config_loader.reset_loader()


def test_profile_schema_agents_and_skills_load(profile_schema):
    declared = _load("schema_config.json")
    agent_ids = {d.id for d in config_loader.get_agent_modes_config().built_in}
    skills = asyncio.run(
        SkillsLoader().load_from_dir(
            str(REPO_ROOT / config_loader.get_skills_config().skills_dir)
        )
    )

    assert set(declared["schema"]["node_types"]) <= set(profile_schema["node_types"])
    assert set(declared["schema"]["relationship_types"]) <= set(
        profile_schema["relationship_types"]
    )
    assert agent_ids == {"dependency-checker", "status-digest"}
    assert len(skills) == len(list((PROFILE_DIR / "skills").glob("*/SKILL.md"))) == 3


def test_seed_loads_matches_schema_and_carries_no_runtime_state(
    profile_schema, tmp_path
):
    graph = _load("graph.json")
    nodes = {n["id"]: n for n in graph["nodes"]}
    shutil.copy(PROFILE_DIR / "graph.json", tmp_path / "graph.json")
    loaded = GraphStorage(json_path=str(tmp_path / "graph.json"))

    violations = []
    for node in graph["nodes"]:
        fields = profile_schema["node_types"][node["type"]]["fields"]
        violations += [(node["id"], k) for k in node["metadata"] if k not in fields]
    for edge in graph["edges"]:
        rule = profile_schema["relationship_types"][edge["type"]]
        source, target = nodes[edge["source"]]["type"], nodes[edge["target"]]["type"]
        if source not in rule.get("source_types", [source]) or target not in rule.get(
            "target_types", [target]
        ):
            violations.append(edge["id"])

    assert violations == []
    assert len(loaded.get_all_nodes()) == len(nodes)
    assert not strip(graph)


@pytest.mark.parametrize(
    "delays, expected",
    [
        ({}, {"ms-pilot-launch": 73, "ms-go-live": 77}),
        ({"task-build-customer-api": 5}, {"ms-pilot-launch": 78, "ms-go-live": 82}),
        ({"task-performance-testing": 4}, {"ms-pilot-launch": 75, "ms-go-live": 78}),
    ],
)
def test_worked_scenario_critical_path_and_slips(delays, expected):
    graph = _load("graph.json")
    finish, deps = _finishes(graph, delays)
    workstream = {
        e["source"]: e["target"]
        for e in graph["edges"]
        if e["type"] == "PART_OF" and e["target"].startswith("ws-")
    }

    assert {m: finish[m] for m in expected} == expected
    if not delays:
        path = ["ms-go-live"]
        while deps.get(path[-1]):
            path.append(max(deps[path[-1]], key=finish.__getitem__))
        assert path[::-1] == CRITICAL_PATH
        assert len({workstream[n] for n in CRITICAL_PATH if n in workstream}) >= 3


def test_views_are_valid_templates_of_seed_nodes_without_scheduling_data_or_lane_overlap():
    graph = _load("graph.json")
    nodes = {n["id"]: n for n in graph["nodes"]}
    templates = {
        p.name: validate_template(json.loads(p.read_text(encoding="utf-8")))
        for p in sorted((PROFILE_DIR / "templates").glob("*.json"))
    }

    for doc in templates.values():
        for node in doc["nodes"]:
            seed = nodes[node["source_node_id"]]
            assert (node["snapshot"]["type"], node["snapshot"]["name"]) == (
                seed["type"],
                seed["name"],
            )
            # WALKTHROUGH.md: copy insertion carries no scheduling data.
            assert not set(node["snapshot"]["metadata"]) & SCHEDULING_FIELDS
            assert SCHEDULING_FIELDS & set(seed["metadata"])
    assert not ALLOWED_METADATA & SCHEDULING_FIELDS
    assert [n["source_node_id"] for n in templates["critical-path.json"]["nodes"]] == (
        CRITICAL_PATH
    )
    for doc in templates.values():
        lanes = {}
        for node in doc["nodes"]:
            lanes.setdefault(node["position"]["y"], []).append(node["position"]["x"])
        xs = [sorted(lane) for lane in lanes.values()]
        assert min(b - a for lane in xs for a, b in zip(lane, lane[1:])) >= (
            NODE_MAX_WIDTH
        ), doc["name"]
    assert len({d["template_id"] for d in templates.values()}) == len(templates) == 2


def test_manifest_lists_every_file_with_its_digest_and_doc_links_resolve():
    manifest = _load("profile-package.json")
    on_disk = {
        p.relative_to(PROFILE_DIR).as_posix()
        for p in PROFILE_DIR.rglob("*")
        if p.is_file() and p.name != "profile-package.json"
    }
    listed = [f["path"] for f in manifest["files"]]

    assert manifest["contract_version"] == 1
    assert sorted(listed) == sorted(on_disk)
    for entry in manifest["files"]:
        path = PurePosixPath(entry["path"])
        assert not path.is_absolute() and ".." not in path.parts
        assert not (PROFILE_DIR / path).is_symlink()
        digest = hashlib.sha256((PROFILE_DIR / path).read_bytes()).hexdigest()
        assert entry["sha256"] == digest, entry["path"]
    roles = {f["role"] for f in manifest["files"]}
    assert {"schema", "documentation"} <= roles <= MANIFEST_ROLES
    for entry in manifest["files"]:
        if entry["path"].endswith(".md"):
            doc = PROFILE_DIR / entry["path"]
            for target in re.findall(r"\]\(([^)#\s]+)", doc.read_text("utf-8")):
                if "://" not in target:
                    assert (doc.parent / target).is_file(), (entry["path"], target)
