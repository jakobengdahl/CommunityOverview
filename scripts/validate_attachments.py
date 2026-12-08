#!/usr/bin/env python3
"""Validate one file attachment namespace against graph exports (ADR 0008)."""

import argparse
import hashlib
import json
import shutil
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.core.attachment_store import (  # noqa: E402
    INDEX_SCHEMA_VERSION,
    AttachmentIndexCorrupt,
    _record_from_json,
    hashed_key,
)
from backend.core.storage_backends import _lock_file, _unlock_file  # noqa: E402


@contextmanager
def node_lock(namespace_dir, key):
    lock_dir = namespace_dir / ".locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    with (lock_dir / f"{key}.lock").open("a+b") as handle:
        _lock_file(handle, exclusive=True)
        try:
            yield
        finally:
            _unlock_file(handle)


def read_index(node_dir):
    data = json.loads((node_dir / "index.json").read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or type(data.get("schema_version")) is not int
        or data["schema_version"] != INDEX_SCHEMA_VERSION
        or not isinstance(data.get("namespace"), str)
        or not isinstance(data.get("node_id"), str)
        or not isinstance(data.get("attachments"), list)
    ):
        raise AttachmentIndexCorrupt("index document is not schema-valid")
    node_id = data["node_id"]
    records = [_record_from_json(node_id, item) for item in data["attachments"]]
    if len({r.id for r in records}) != len(records):
        raise AttachmentIndexCorrupt("duplicate attachment id")
    return node_id, records


def valid_blobs(node_dir, records):
    for record in records:
        try:
            digest = hashlib.sha256()
            size = 0
            with (node_dir / "blobs" / record.id).open("rb") as handle:
                while chunk := handle.read(1024 * 1024):
                    size += len(chunk)
                    digest.update(chunk)
            if size != record.size or digest.hexdigest() != record.sha256:
                return False
        except OSError:
            return False
    return True


def old_files(path, cutoff):
    return all(p.stat().st_mtime < cutoff for p in path.rglob("*") if p.is_file())


def validate(namespace_dir, graph_ids, prune, orphan_cutoff):
    errors = warnings = 0

    def finding(level, message):
        nonlocal errors, warnings
        print(f"{level}: {message}")
        if level == "ERROR":
            errors += 1
        else:
            warnings += 1

    if not namespace_dir.exists():
        return errors, warnings
    for node_dir in sorted(namespace_dir.iterdir()):
        if not node_dir.is_dir() or node_dir.name in {".locks", ".quarantine"}:
            continue
        key = node_dir.name
        index = node_dir / "index.json"
        if not index.exists() and not index.is_symlink():
            finding("WARNING", f"unindexed node directory {key}")
            if prune:
                with node_lock(namespace_dir, key):
                    if (
                        node_dir.exists()
                        and not index.exists()
                        and not index.is_symlink()
                        and old_files(node_dir, time.time() - 3600)
                    ):
                        shutil.rmtree(node_dir)
            continue
        try:
            node_id, records = read_index(node_dir)
            if hashed_key(node_id) != key:
                raise AttachmentIndexCorrupt("node id does not match directory")
        except (OSError, ValueError, UnicodeError, AttachmentIndexCorrupt) as exc:
            finding("ERROR", f"invalid index {key}: {exc}")
            continue
        node_error = False
        blobs = node_dir / "blobs"
        for record in records:
            blob = blobs / record.id
            try:
                digest = hashlib.sha256()
                size = 0
                with blob.open("rb") as handle:
                    while chunk := handle.read(1024 * 1024):
                        size += len(chunk)
                        digest.update(chunk)
                if size != record.size or digest.hexdigest() != record.sha256:
                    raise ValueError("size or SHA-256 mismatch")
            except (OSError, ValueError) as exc:
                node_error = True
                finding("ERROR", f"blob {key}/{record.id}: {exc}")
        if node_id not in graph_ids:
            finding("WARNING", f"orphan node {node_id} ({key})")
        if blobs.is_dir():
            indexed = {r.id for r in records}
            for blob in sorted(blobs.iterdir()):
                if not blob.is_file() or blob.name in indexed:
                    continue
                finding("WARNING", f"unindexed blob {key}/{blob.name}")
                if prune:
                    with node_lock(namespace_dir, key):
                        try:
                            current_id, current = read_index(node_dir)
                            if (
                                current_id == node_id
                                and blob.name not in {r.id for r in current}
                                and blob.stat().st_mtime < time.time() - 3600
                            ):
                                blob.unlink()
                        except (
                            OSError,
                            ValueError,
                            UnicodeError,
                            AttachmentIndexCorrupt,
                        ):
                            pass
        if node_id not in graph_ids and orphan_cutoff is not None and not node_error:
            with node_lock(namespace_dir, key):
                try:
                    current_id, current_records = read_index(node_dir)
                    if (
                        current_id == node_id
                        and current_records == records
                        and valid_blobs(node_dir, current_records)
                        and index.stat().st_mtime < orphan_cutoff
                    ):
                        shutil.rmtree(node_dir)
                        continue
                except (OSError, ValueError, UnicodeError, AttachmentIndexCorrupt):
                    pass
    return errors, warnings


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--attachments", required=True, type=Path)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--graph", required=True, action="append", type=Path)
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--prune", action="store_true")
    parser.add_argument("--prune-orphan-nodes", action="store_true")
    args = parser.parse_args(argv)
    graph_ids, dates = set(), []
    for path in args.graph:
        try:
            graph = json.loads(path.read_text(encoding="utf-8"))
            nodes = graph["nodes"]
            if not isinstance(nodes, list):
                raise ValueError("nodes must be a list")
            for node in nodes:
                if not isinstance(node, dict) or not isinstance(node.get("id"), str):
                    raise ValueError("node must have a string id")
                graph_ids.add(node["id"])
            if args.prune_orphan_nodes:
                date = datetime.fromisoformat(
                    graph["exportDate"].replace("Z", "+00:00")
                )
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                dates.append(date.timestamp())
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            parser.error(f"invalid graph {path}: {exc}")
    errors, warnings = validate(
        args.attachments / hashed_key(args.namespace),
        graph_ids,
        args.prune or args.prune_orphan_nodes,
        min(dates) if dates else None,
    )
    print(f"Summary: {errors} error(s), {warnings} warning(s)")
    return int(bool(errors or (args.strict and warnings)))


if __name__ == "__main__":
    sys.exit(main())
