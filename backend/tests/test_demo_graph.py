# covers: scripts/demo_graph.py
"""Resetting, saving and recreating demo graphs (scripts/demo_graph.py)."""

import json
import subprocess
import sys

import pytest

from backend.core.storage_backends import FileGraphPersistenceBackend
from scripts import demo_graph
from scripts.demo_graph import DemoError, DemoWorkspace


@pytest.fixture
def demo(tmp_path):
    workspace = DemoWorkspace(tmp_path / "demo")
    with workspace.locked():
        workspace.reset()
        yield workspace


def _nodes(root):
    graph = json.loads((root / "graph" / "graph.json").read_text(encoding="utf-8"))
    return {n["id"] for n in graph["nodes"]}


def _add_node(demo, node_id):
    """Write as the server does, leaving the change in the journal."""
    backend = FileGraphPersistenceBackend(demo.live / "graph" / "graph.json")
    backend.load_graph_data()
    backend.upsert_node({"id": node_id, "type": "Actor", "name": node_id})


def test_a_saved_version_recreates_graph_sessions_schema_and_attachments(demo):
    seed = _nodes(demo.live)
    _add_node(demo, "amir")
    extras = {
        "sessions/tour.json": "{}",
        "attachments/file": "bytes",
        "config/schema_config.json": "{}",
    }
    for name, content in extras.items():
        (demo.live / name).write_text(content)

    manifest = demo.save("tour-1", note="n")
    assert (manifest["nodes"], manifest["sessions"]) == (len(seed) + 1, 1)
    assert demo.reset() is None  # saved work needs no autosave
    assert _nodes(demo.live) == seed
    assert not (demo.live / "sessions" / "tour.json").exists()

    demo.reset("tour-1")
    assert _nodes(demo.live) == seed | {"amir"}
    assert {n: (demo.live / n).read_text() for n in extras} == extras
    assert demo.current()["source"] == "tour-1" and not demo.current()["changed"]


def test_reset_keeps_unsaved_changes_as_an_autosave(demo):
    _add_node(demo, "unsaved")
    name = demo.reset()
    assert "unsaved" not in _nodes(demo.live)
    assert "unsaved" in _nodes(demo.versions_dir / name)


def test_a_version_is_never_overwritten(demo):
    demo.save("v1")
    _add_node(demo, "later")
    with pytest.raises(DemoError):
        demo.save("v1")
    assert "later" not in _nodes(demo.versions_dir / "v1")


@pytest.mark.parametrize("name", ["../x", "a/b", "", ".", "Upper", "seed"])
def test_version_names_cannot_leave_the_versions_directory(demo, name):
    with pytest.raises(DemoError):
        demo.save(name)


def test_a_directory_that_is_not_a_demo_workspace_is_refused_untouched(tmp_path):
    graph = tmp_path / "graph.json"
    graph.write_text("real data")
    with pytest.raises(DemoError), DemoWorkspace(tmp_path).locked():
        pass
    assert [p.name for p in tmp_path.iterdir()] == ["graph.json"]
    assert graph.read_text() == "real data"


@pytest.mark.parametrize("versions", [".", "live/versions", "state"])
def test_versions_cannot_be_kept_where_a_reset_deletes(tmp_path, versions):
    with pytest.raises(DemoError):
        DemoWorkspace(tmp_path, tmp_path / versions)


def test_a_loaded_graph_keeps_no_webhook_subscription(demo, tmp_path):
    nodes = [{"id": "hook", "type": "EventSubscription"}, {"id": "a", "type": "Actor"}]
    edges = [{"id": "e", "source": "a", "target": "hook"}]
    export = tmp_path / "export.json"
    export.write_text(json.dumps({"nodes": nodes, "edges": edges}))
    demo.reset(graph=export)
    manifest = demo.save("loaded")
    assert _nodes(demo.live) == {"a"} and manifest["edges"] == 0


def test_a_failed_reset_leaves_the_live_state(demo, tmp_path):
    _add_node(demo, "kept")
    broken = tmp_path / "broken.json"
    broken.write_text('{"nodes": []}')
    for source in ({"source": "missing"}, {"graph": broken}):
        with pytest.raises(DemoError):
            demo.reset(**source)
    demo.save("after")
    assert "kept" in _nodes(demo.versions_dir / "after")


def test_an_interrupted_swap_is_undone(tmp_path):
    demo = DemoWorkspace(tmp_path / "demo")
    with demo.locked():
        demo.reset()
    demo.live.rename(demo.root / "live.old")
    with demo.locked():
        assert demo.current()["source"] == demo_graph.SEED


def test_the_lock_outlives_start_for_as_long_as_its_server(tmp_path):
    demo, other = (DemoWorkspace(tmp_path / "demo") for _ in range(2))
    with demo.locked():
        server = subprocess.Popen(
            [sys.executable, "-c", "input()"],
            stdin=subprocess.PIPE,
            pass_fds=(demo._lock_fd,),
        )
    try:
        with pytest.raises(DemoError), other.locked():
            pass
    finally:
        server.communicate(b"\n")
    with other.locked():
        pass


def test_the_server_sees_no_storage_setting_from_the_shell(demo, monkeypatch):
    for key in ("GRAPH_FILE", "SESSIONS_DIR", "ATTACHMENT_DIR", "SCHEMA_FILE"):
        monkeypatch.setenv(key, "/real/data")
    monkeypatch.setenv("GRAPH_BACKEND", "postgres")
    monkeypatch.setenv("GRAPH_POSTGRES_DSN", "postgresql://real")
    env = demo_graph.server_env(demo.live, demo.state)
    assert env["GRAPH_BACKEND"] == "file" and not env["GRAPH_POSTGRES_DSN"]
    for key in ("GRAPH_FILE", "SESSIONS_DIR", "ATTACHMENT_DIR", "SCHEMA_FILE"):
        assert env[key].startswith(str(demo.live))


def test_the_server_does_not_load_a_dotenv_file(tmp_path):
    (tmp_path / ".env").write_text("DEMO_PROBE=leaked")
    probe = (
        "import os; from dotenv import load_dotenv; "
        f"load_dotenv({str(tmp_path / '.env')!r}); "
        "raise SystemExit('DEMO_PROBE' in os.environ)"
    )
    program = demo_graph.SERVER.replace("uvicorn.main()", probe)
    assert subprocess.run([sys.executable, "-c", program]).returncode == 0


def test_list_ignores_other_manifests_in_a_shared_directory(tmp_path):
    demo = DemoWorkspace(tmp_path / "demo", tmp_path / "repo")
    (demo.versions_dir / "web").mkdir(parents=True)
    (demo.versions_dir / "web" / "manifest.json").write_text('{"name": "app"}')
    with demo.locked():
        demo.reset()
        demo.save("v1")
    assert [m["name"] for m in demo.versions()] == ["v1"]
