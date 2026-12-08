# covers: scripts/validate_attachments.py
"""Restore validator findings and conservative pruning."""

import json
import os
import time
from datetime import datetime, timezone

import pytest

from backend.core.attachment_store import hashed_key
from backend.core.tests.test_attachment_store import NS, _upload
from backend.core.attachment_store import FileAttachmentStore
from scripts.validate_attachments import main


@pytest.fixture
def world(tmp_path):
    store = FileAttachmentStore(tmp_path / "attachments")
    graph = tmp_path / "graph.json"
    graph.write_text(json.dumps({"nodes": [{"id": "live"}]}))
    return store, graph


def run(world, *flags):
    store, graph = world
    return main(
        [
            "--attachments",
            str(store.root),
            "--namespace",
            NS,
            "--graph",
            str(graph),
            *flags,
        ]
    )


def test_findings_and_reserved_directories(world, capsys):
    store, _ = world
    record = _upload(store, "live")
    _upload(store, "orphan")
    namespace = store.root / hashed_key(NS)
    unindexed = namespace / "unindexed"
    unindexed.mkdir()
    (unindexed / "leftover").write_bytes(b"old")
    (namespace / ".quarantine" / "junk").mkdir(parents=True)
    (namespace / ".locks" / "junk").mkdir()
    blobs = store._node_dir(NS, "live") / "blobs"
    (blobs / "extra").write_bytes(b"extra")
    assert run(world) == 0
    assert run(world, "--strict") == 1
    output = capsys.readouterr().out
    assert "orphan node orphan" in output
    assert "unindexed node directory unindexed" in output
    assert "unindexed blob" in output
    assert ".quarantine" not in output and ".locks" not in output
    (blobs / record.id).write_bytes(b"corrupt")
    assert run(world) == 1
    assert "mismatch" in capsys.readouterr().out
    (blobs / record.id).unlink()
    assert run(world) == 1


def test_invalid_index_and_mismatched_node_key(world, capsys):
    store, _ = world
    _upload(store, "live")
    index = store._index_path(NS, "live")
    data = json.loads(index.read_text())
    data["node_id"] = "different"
    index.write_text(json.dumps(data))
    assert run(world) == 1
    assert "does not match" in capsys.readouterr().out
    index.write_text("{")
    assert run(world, "--prune") == 1
    assert index.exists()
    index.unlink()
    index.symlink_to("missing")
    assert run(world) == 1
    assert run(world, "--prune") == 1
    assert "invalid index" in capsys.readouterr().out
    assert index.is_symlink() and index.parent.exists()


@pytest.mark.parametrize(
    "present,namespace",
    [(False, None), (True, None), (True, 42), (True, False), (True, []), (True, {})],
)
def test_invalid_index_namespace(world, capsys, present, namespace):
    store, _ = world
    _upload(store, "live")
    index = store._index_path(NS, "live")
    data = json.loads(index.read_text())
    if not present:
        del data["namespace"]
    else:
        data["namespace"] = namespace
    index.write_text(json.dumps(data))
    assert run(world, "--prune") == 1
    assert "invalid index" in capsys.readouterr().out
    assert index.exists()


def test_pruning_requires_age_and_export_date(world, tmp_path):
    store, graph = world
    _upload(store, "orphan")
    node_dir = store._node_dir(NS, "orphan")
    extra = node_dir / "blobs" / "extra"
    extra.write_bytes(b"extra")
    unindexed = store.root / hashed_key(NS) / "unindexed"
    unindexed.mkdir()
    old = unindexed / "old"
    old.write_bytes(b"old")
    timestamp = time.time() - 7200
    for path in (old, extra, node_dir / "index.json"):
        os.utime(path, (timestamp, timestamp))
    assert run(world, "--prune") == 0
    assert not old.exists() and not extra.exists() and node_dir.exists()
    with pytest.raises(SystemExit) as exc:
        run(world, "--prune-orphan-nodes")
    assert exc.value.code == 2
    graph.write_text(
        json.dumps({"nodes": [], "exportDate": datetime.now(timezone.utc).isoformat()})
    )
    assert run(world, "--prune-orphan-nodes") == 0
    assert not node_dir.exists()


def test_pruned_orphan_reports_unindexed_blobs(world, capsys):
    store, graph = world
    _upload(store, "orphan")
    node_dir = store._node_dir(NS, "orphan")
    old_blob = node_dir / "blobs" / "old-extra"
    old_blob.write_bytes(b"old")
    (node_dir / "blobs" / "recent-extra").write_bytes(b"recent")
    old = time.time() - 7200
    for path in (old_blob, node_dir / "index.json"):
        os.utime(path, (old, old))
    graph.write_text(
        json.dumps({"nodes": [], "exportDate": datetime.now(timezone.utc).isoformat()})
    )

    assert run(world, "--prune-orphan-nodes") == 0
    output = capsys.readouterr().out
    assert f"orphan node orphan ({node_dir.name})" in output
    assert f"unindexed blob {node_dir.name}/old-extra" in output
    assert f"unindexed blob {node_dir.name}/recent-extra" in output
    assert "Summary: 0 error(s), 3 warning(s)" in output
    assert not node_dir.exists()


def test_graph_union_and_errors_never_pruned(world, tmp_path):
    store, graph = world
    record = _upload(store, "orphan")
    node_dir = store._node_dir(NS, "orphan")
    (node_dir / "blobs" / record.id).unlink()
    date = datetime.now(timezone.utc).isoformat()
    graph.write_text(json.dumps({"nodes": [], "exportDate": date}))
    second = tmp_path / "second.json"
    second.write_text(json.dumps({"nodes": [{"id": "orphan"}], "exportDate": date}))
    assert run(world, "--graph", str(second), "--prune-orphan-nodes") == 1
    assert node_dir.exists()
    assert run(world, "--prune-orphan-nodes") == 1
    assert node_dir.exists()


def test_prune_rechecks_index_under_node_lock(world, monkeypatch):
    from contextlib import contextmanager

    from scripts import validate_attachments

    store, _ = world
    _upload(store, "live")
    node_dir = store._node_dir(NS, "live")
    extra = node_dir / "blobs" / "extra"
    extra.write_bytes(b"old")
    old = time.time() - 7200
    os.utime(extra, (old, old))
    actual_lock = validate_attachments.node_lock

    @contextmanager
    def changed_before_lock(namespace, key):
        with actual_lock(namespace, key):
            os.utime(extra, None)
            yield

    monkeypatch.setattr(validate_attachments, "node_lock", changed_before_lock)
    assert run(world, "--prune") == 0
    assert extra.exists()

    unindexed = store.root / hashed_key(NS) / "unindexed"
    unindexed.mkdir()

    @contextmanager
    def index_appears_before_lock(namespace, key):
        with actual_lock(namespace, key):
            if key == "unindexed":
                (unindexed / "index.json").symlink_to("missing")
            yield

    monkeypatch.setattr(validate_attachments, "node_lock", index_appears_before_lock)
    assert run(world, "--prune") == 0
    assert (unindexed / "index.json").is_symlink()


def test_prune_orphans_uses_earliest_export_date(world, tmp_path):
    store, graph = world
    _upload(store, "orphan")
    node_dir = store._node_dir(NS, "orphan")
    now = time.time()
    os.utime(node_dir / "index.json", (now - 100, now - 100))
    graph.write_text(
        json.dumps(
            {
                "nodes": [],
                "exportDate": datetime.fromtimestamp(now, timezone.utc).isoformat(),
            }
        )
    )
    second = tmp_path / "earlier.json"
    second.write_text(
        json.dumps(
            {
                "nodes": [],
                "exportDate": datetime.fromtimestamp(
                    now - 200, timezone.utc
                ).isoformat(),
            }
        )
    )
    assert run(world, "--graph", str(second), "--prune-orphan-nodes") == 0
    assert node_dir.exists()
