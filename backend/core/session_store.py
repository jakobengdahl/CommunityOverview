"""
Server-side session store for multi-user shared sessions.

A *session* is stored **outside** the knowledge graph: it holds node
references + layout + annotations, never node copies (design decision D4 in
docs/MULTI_USER_SESSIONS_DESIGN.md). Core ships a file-per-session backend;
the SaaS layer swaps in a DB-backed one behind the ``SessionPersistenceBackend``
seam (D5). This module owns:

* the ``Session`` data model and its JSON (de)serialisation,
* the persistence protocol + a file implementation (atomic temp+rename writes,
  mirroring ``storage_backends.py``),
* the in-memory ``SessionStore`` (CRUD + applying state ops + a per-session
  ring buffer used for realtime catch-up).

Realtime fan-out, presence and selection claims live in ``session_hub`` and the
orchestration in ``session_manager`` — this module never imports either, so it
stays a pure state layer with no asyncio dependency.
"""

from __future__ import annotations

import copy
import errno
import functools
import json
import logging
import math
import os
import re
import secrets
import sys
import tempfile
import threading
import time
from collections import deque
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    Any,
    Callable,
    ContextManager,
    Deque,
    Dict,
    Iterator,
    List,
    Optional,
    Protocol,
)

from backend.config.node_shapes import ShapeSelection
from pydantic import ValidationError

from .actor_attribution import (
    preflight_directory,
    preflight_file,
    replace_attribution,
    validate_erasure,
)
from .lock_order import SESSION_STORE, OrderedRLock
from .session_routing import current_epoch, fencing_epoch
from .session_activity import (
    DEFAULT_ACTIVITY_MAX_AGE_DAYS,
    DEFAULT_MAX_ACTIVITY_RECORDS,
    RECORDED_ONLY_OPS,
    MEMBERSHIP_OPS,
    MAX_ACTIVITY_NODE_IDS,
    UNDOABLE_OPS,
    build_activity_record,
    find_latest_undoable as _find_latest_undoable,
    prune_activity_log,
    undo_conflict_reason as _undo_conflict_reason,
)
from .session_annotations import (
    group_member_origins,
    image_annotation_error,
    rebase_member_positions,
    reference_annotation_error,
)

logger = logging.getLogger(__name__)

# Session IDs use the grouped-digit shape DDDD-DDDD-DDDD-DDDD (four groups,
# ~10^16 address space) so an unauthenticated caller cannot feasibly enumerate
# live sessions. The two-group legacy form DDDD-DDDD is still accepted so
# previously-shared session URLs keep resolving; a new session never gets it.
SESSION_ID_RE = re.compile(r"^\d{4}-\d{4}(?:-\d{4}-\d{4})?$")
NEW_SESSION_ID_RE = re.compile(r"^\d{4}-\d{4}-\d{4}-\d{4}$")

_ANNOTATION_TYPES = {
    "group",
    "note",
    "text",
    "label",
    "line",
    "shape",
    "icon",
    "vote_dot",
    "image",
    "freehand",
    "heatmap",
    "reference",
}
_LEGACY_ANNOTATION_ALIASES = {"arrow": "line"}
_DEFAULT_MAX_ANNOTATIONS = 2000
_DEFAULT_RING_SIZE = 500
MAX_SESSION_DESCRIPTION_CHARS = 4000
# Saved session frames: a named, ordered model-space area a presenter steps
# through. Not an annotation, and not the retired "frame" annotation type.
MAX_SESSION_FRAMES = 100
MAX_FRAME_NAME_CHARS = 200
_MAX_FRAME_ID_CHARS = 64

# Per-annotation versioning (task-smallfix-whole-annotation-clobber-on-
# concurrent-different-field-edit / dec-annotation-field-patches-and-
# conflicts). "version" bumps by 1 on every applied annotation_created
# (upsert-in-place) or annotation_updated; "field_versions" records, per
# content field, the version at which that field's value last actually
# changed. Together they let a patch that names a `base_version` be checked
# per-field instead of whole-annotation: a field the patch does not touch,
# or touches with a value unchanged since base_version, can never conflict —
# only a field genuinely re-set to a different value *and* changed by someone
# else since base_version does. These are server-owned bookkeeping, not
# editable annotation content: any caller-supplied "version"/"field_versions"
# in an incoming payload is ignored and overwritten, never trusted as input.
_INITIAL_ANNOTATION_VERSION = 1
_ANNOTATION_META_FIELDS = frozenset(
    {
        "id",
        "type",
        "kind",
        "version",
        "field_versions",
        "created_by",
        "updated_by",
        "updated_at",
    }
)

# State-mutating ops that are persisted, sequenced and mirrored to catch-up.
STATE_OPS = {
    "node_shape_set",
    "type_shape_set",
    "nodes_added",
    "nodes_removed",
    "nodes_replaced",
    "node_moved",
    "nodes_hidden",
    "nodes_shown",
    "edges_added",
    "edges_removed",
    "edges_updated",
    "edges_hidden",
    "edges_shown",
    "nodes_dimmed",
    "nodes_undimmed",
    "edges_dimmed",
    "edges_undimmed",
    "edge_intensity_set",
    "annotation_created",
    "annotation_updated",
    "annotation_deleted",
    "group_membership_changed",
    "session_renamed",
    "session_described",
    "layout_applied",
    "frame_upserted",
    "frame_deleted",
    # docs/SESSION_OVERLAY_CONTRACT.md §15. Sequenced and fanned out like any
    # other op, but emitted only by the server, after the layer store or the
    # staged-session record has changed - never accepted from a client.
    "graph_change_staged",
    "graph_changes_discarded",
    "graph_changes_merged",
    "write_mode_changed",
}

# session_described is written only through the MCP describe tool
# (SessionManager.describe_session_sync); the browser /ops batch has no
# description editor, so it may not set one either.
SERVER_ONLY_OPS = frozenset(
    {
        "session_described",
        "graph_change_staged",
        "graph_changes_discarded",
        "graph_changes_merged",
        "write_mode_changed",
    }
)


def is_valid_session_id(session_id: str) -> bool:
    return bool(isinstance(session_id, str) and SESSION_ID_RE.fullmatch(session_id))


def is_valid_new_session_id(session_id: str) -> bool:
    """Whether a caller may create a session under ``session_id``."""
    return bool(isinstance(session_id, str) and NEW_SESSION_ID_RE.fullmatch(session_id))


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _has_content(state: Dict[str, Any]) -> bool:
    return bool(state.get("node_refs") or state.get("annotations"))


# Ops recording a staged change, a merge or a discard: the session held
# staged changes, which count as content for empty-session cleanup.
_STAGED_CONTENT_OPS = frozenset(
    {"graph_change_staged", "graph_changes_merged", "graph_changes_discarded"}
)


def unused_before(meta: Dict[str, Any], idle_before: str) -> bool:
    """Whether a session's listing entry shows one empty-session cleanup may
    remove: it never held content, and it was last created, changed or
    opened before ``idle_before`` (an ISO timestamp as ``_now_iso`` writes)."""
    if meta.get("content_seen") is not False:
        return False
    stamps = [
        value
        for value in (
            meta.get("created_at"),
            meta.get("updated_at"),
            meta.get("opened_at"),
        )
        if isinstance(value, str)
    ]
    return bool(stamps) and max(stamps) < idle_before


def _empty_state() -> Dict[str, Any]:
    return {
        "shape_overrides": {},
        "type_shapes": {},
        "shape_revisions": {},
        "shape_operation_ids": {},
        "node_refs": [],
        "positions": {},
        "hidden_node_ids": [],
        "hidden_edge_ids": [],
        # Session-local focus (task-session-focus-dimming-controls): dimmed
        # ids stay on the canvas (unlike hidden_*) but render at reduced
        # prominence. edge_intensity is the global baseline opacity every
        # non-dimmed edge composes with; per-object dimming always reduces
        # further from that baseline (see current_snapshot_for's "edge_dim"/
        # "node_dim"/"edge_intensity" kinds for the undo-conflict view of
        # this same state). Graph data itself is never touched by any of this.
        "dimmed_node_ids": [],
        "dimmed_edge_ids": [],
        "edge_intensity": 1.0,
        "annotation_schema_version": 1,
        "annotations": [],
        # Presentation frames, LWW per frame id; a document stored before
        # the key existed reads as none.
        "frames": [],
    }


# A new session draws its connections quiet until their node is selected or
# hovered. _empty_state keeps 1.0, so a stored document without the key is
# drawn at the full strength it was saved with.
NEW_SESSION_EDGE_INTENSITY = 0.4


def _new_session_state() -> Dict[str, Any]:
    return {**_empty_state(), "edge_intensity": NEW_SESSION_EDGE_INTENSITY}


class OpError(ValueError):
    """Raised when an op payload fails validation at the boundary."""


class AnnotationLimitReached(OpError):
    """The session cannot hold any more annotations."""


class AppearanceVersionRequired(OpError):
    """The writer has not declared support for appearance state."""


class ShapeRevisionConflict(Exception):
    """An appearance target changed since the caller read it."""

    def __init__(self, target, revision):
        self.target, self.revision = target, revision
        super().__init__("appearance revision conflict")


class SessionRetired(OpError):
    """The id belonged to a staged session that was deleted.

    A retired id is never created again, explicitly or implicitly
    (docs/SESSION_OVERLAY_CONTRACT.md §5.3): not by a stream reconnect, a
    rename or a share link.
    """

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        super().__init__(f"session {session_id!r} was deleted")


class AnnotationFieldConflict(Exception):
    """A field-level version conflict on ``annotation_updated``
    (dec-annotation-field-patches-and-conflicts): the incoming op named a
    ``base_version`` older than the last time one or more of the fields it is
    trying to change actually changed, so applying it as-is would silently
    clobber a concurrent edit to that same field.

    Deliberately **not** an ``OpError`` subclass: callers that blanket-catch
    ``OpError`` to mean "reject this op with a generic 400" must not also
    swallow this one — it needs its own structured 409 handling (see
    ``rest_api.py``'s ``/ops`` endpoint and the ``update_annotation`` MCP
    tool) so a client can tell "your patch was malformed" apart from "your
    patch raced a real concurrent edit, re-read and retry."

    Only raised when the incoming op supplies ``base_version`` at all — an op
    that omits it (an older/legacy full-object client, or an MCP caller that
    has not opted in) gets the unprotected pre-existing shallow-merge
    behaviour instead, same as before this task (see ``apply_state_op``'s
    ``annotation_updated`` branch, and docs/ANNOTATION_CONTRACT.md's note on
    legacy full-object writers). A field the patch does not actually change
    (its value already equals what is stored) is never conflict-checked
    either, so a client that happens to still resend an untouched field's
    *current* value cannot trip this — only a field it is trying to move to a
    genuinely different value can.

    A single ``annotation_updated`` op is all-or-nothing (no CRDT — D2): if
    *any* touched field conflicts, the whole op is refused rather than
    partially applied, even when other touched fields in the same patch do
    not conflict. The caller re-derives a smaller/fresher patch from
    ``server_annotation`` (this exception's own snapshot of current server
    state) rather than blindly retrying the same rejected content — see
    ``dec-annotation-field-patches-and-conflicts`` for why partial-apply
    inside one op was judged out of scope for this simpler, non-CRDT model.
    """

    def __init__(
        self,
        annotation_id: str,
        conflicts: Dict[str, int],
        server_annotation: Dict[str, Any],
    ) -> None:
        self.annotation_id = annotation_id
        self.conflicts = conflicts
        self.server_annotation = server_annotation
        self.server_version = server_annotation.get(
            "version", _INITIAL_ANNOTATION_VERSION
        )
        fields = ", ".join(sorted(conflicts))
        super().__init__(
            f"annotation {annotation_id!r} field(s) {fields} changed since "
            f"base_version; re-read the current annotation (version "
            f"{self.server_version}) and retry with a fresh patch"
        )


@dataclass
class Session:
    """A shared visualization session (node refs + layout + annotations)."""

    id: str
    name: Optional[str] = None
    # What the session is for and what the next participant should pick up.
    # Session metadata like the name, so clearing the canvas keeps it.
    description: Optional[str] = None
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    seq: int = 0
    state: Dict[str, Any] = field(default_factory=_empty_state)
    # A mirror, for display, of the write mode the staged-session record
    # decides (docs/SESSION_OVERLAY_CONTRACT.md §5.3). Neither graph content
    # nor layout; a document written before the field existed is direct.
    write_mode: str = "direct"
    write_mode_source: str = "inherited"
    # Persistent per-session activity log, including membership without an
    # inverse; see session_activity.py. Newest entries last; bounded by
    # retention applied on every append.
    activity_log: List[Dict[str, Any]] = field(default_factory=list)
    # Whether the session has ever held nodes, annotations or staged changes.
    # Only a session that never has is removed by empty-session cleanup
    # (session_cleanup.py). Never reset; a document written before the field
    # existed reads as True, so cleanup never touches an older session.
    content_seen: bool = True
    # When the session was last opened (loaded or its stream connected);
    # with updated_at, the idle clock of empty-session cleanup.
    opened_at: Optional[str] = None
    # Ephemeral (not persisted, not part of to_dict/from_dict): recently
    # deleted annotation ids, so a create-op retry for an id another
    # collaborator has since deleted is dropped instead of resurrecting it —
    # matching annotation_updated's existing "update on deleted is dropped"
    # rule. Bounded so a long-lived session's memory footprint stays flat.
    _deleted_annotation_ids: Deque[str] = field(
        default_factory=lambda: deque(maxlen=200)
    )
    # Ephemeral: each activity record's encoded length, for the document-size
    # budget (session_manager._document_bytes). Rebuilt from the live log on
    # every use; between uses it can still hold records since pruned or rolled
    # back, so it stays bounded by the log cap plus one batch.
    _activity_record_bytes: Dict[int, Any] = field(
        default_factory=dict, repr=False, compare=False
    )

    def to_dict(self) -> Dict[str, Any]:
        # Every save serialises here, so content reached by any path (an op,
        # a full-state replace, a restore) is recorded before it is stored.
        if not self.content_seen and _has_content(self.state):
            self.content_seen = True
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "seq": self.seq,
            "write_mode": self.write_mode,
            "write_mode_source": self.write_mode_source,
            "state": self.state,
            "activity_log": self.activity_log,
            "content_seen": self.content_seen,
            "opened_at": self.opened_at,
        }

    def meta(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "seq": self.seq,
            "write_mode": self.write_mode,
            "write_mode_source": self.write_mode_source,
            "content_seen": self.content_seen,
            "opened_at": self.opened_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Session":
        state = data.get("state") or {}
        merged = _empty_state()
        merged.update({k: v for k, v in state.items() if k in merged})
        activity_log = data.get("activity_log")
        return cls(
            id=data["id"],
            name=data.get("name"),
            description=(
                data.get("description")
                if isinstance(data.get("description"), str)
                else None
            ),
            created_at=data.get("created_at") or _now_iso(),
            updated_at=data.get("updated_at") or _now_iso(),
            seq=int(data.get("seq") or 0),
            state=merged,
            write_mode="staged" if data.get("write_mode") == "staged" else "direct",
            write_mode_source=(
                "explicit"
                if data.get("write_mode_source") == "explicit"
                else "inherited"
            ),
            activity_log=list(activity_log) if isinstance(activity_log, list) else [],
            content_seen=data.get("content_seen") is not False,
            opened_at=(
                data.get("opened_at")
                if isinstance(data.get("opened_at"), str)
                else None
            ),
        )


# ==================== Persistence seam (D5) ====================


class SessionPersistenceBackend(Protocol):
    """Storage seam for sessions. Core ships the file impl; SaaS swaps a DB."""

    def load(self, session_id: str) -> Optional[Dict[str, Any]]: ...

    def save(self, session: Dict[str, Any]) -> None: ...

    def delete(self, session_id: str) -> None: ...

    def list_meta(self) -> List[Dict[str, Any]]: ...

    def list_ids(self) -> List[str]: ...

    def transaction(self) -> ContextManager[None]:
        """Hold the backend's exclusive lock; reentrant within one thread.

        ``load``, ``save`` and ``delete`` each run inside one, so a caller that
        groups several of them in an outer transaction is never observed half
        done by a reader in another thread or process. A no-op context does
        not conform, even when each single call is atomic on its own.
        """
        ...

    def check_epoch(self, session_id: str, epoch: Any) -> None:
        """Optional: raise ``SessionEpochRejected`` when a newer owner than
        ``epoch`` holds ``session_id``. Called inside a ``transaction()``
        before each write made under a bound epoch (session_routing.py), so
        a backend that holds the fence in the same store commits or refuses
        both together. A backend without it accepts every epoch. One whose
        fence lives in the graph store may add ``check_epoch_in(session_id,
        epoch, handle)``, the same check on the handle a session merge's unit
        runs on (SessionStore.merge_fence)."""
        ...


# Cross-platform file locking mirrors storage_backends.py so session writes get
# the same guarantees as graph writes. msvcrt has no shared mode, so every
# Windows lock is exclusive, and no mode that waits indefinitely (LK_NBLCK
# fails at once, LK_LOCK gives up after about ten seconds), so LK_LOCK is
# retried until it succeeds, as flock would block.
if sys.platform == "win32":  # pragma: no cover - platform specific
    import msvcrt
else:
    import fcntl

    msvcrt = None


def _msvcrt_lock_byte_zero(fd: int, mode: int) -> None:
    # msvcrt.locking acts on the byte at the current file position. Handles
    # opened for append sit at EOF while readers sit at 0, so without pinning
    # the byte two contenders would lock different bytes and never wait for
    # each other, and an unlock after a write would target an unlocked byte.
    saved = os.lseek(fd, 0, os.SEEK_CUR)
    os.lseek(fd, 0, os.SEEK_SET)
    try:
        msvcrt.locking(fd, mode, 1)
    finally:
        os.lseek(fd, saved, os.SEEK_SET)


def _lock_file(f, exclusive: bool = True) -> None:
    if msvcrt is None:
        fcntl.flock(f, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        return
    while True:
        try:
            _msvcrt_lock_byte_zero(f.fileno(), msvcrt.LK_LOCK)
            return
        except OSError as exc:
            if exc.errno not in (errno.EDEADLOCK, errno.EACCES):
                raise


def _unlock_file(f) -> None:
    if msvcrt is None:
        fcntl.flock(f, fcntl.LOCK_UN)
    else:
        _msvcrt_lock_byte_zero(f.fileno(), msvcrt.LK_UNLCK)


def _fsync_directory(directory: str | Path) -> None:
    """Make the renames in ``directory`` durable.

    Windows cannot open a directory, and some filesystems refuse to fsync one;
    there the rename stands as before rather than failing a write it completed.
    """
    if sys.platform == "win32":  # pragma: no cover - platform specific
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP):
            raise
    finally:
        os.close(fd)


def _make_directory(directory: Path) -> None:
    """Create ``directory`` and make each new entry durable in its parent."""
    missing = []
    current = directory
    while not current.exists():
        missing.append(current)
        current = current.parent
    directory.mkdir(parents=True, exist_ok=True)
    for created in reversed(missing):
        _fsync_directory(created.parent)


class SessionStoreError(OSError):
    """A session or template store statement failed.

    An ``OSError``, so every caller that answers a failed file save answers a
    database-backed store's failures the same way (``storage_error``).
    """


class SessionWriteConflict(SessionStoreError):
    """The record changed or was deleted since this instance last saw it."""


class SessionEpochRejected(SessionWriteConflict):
    """A write carried an ownership epoch a newer owner of the session has
    superseded: this instance no longer owns it."""

    def __init__(self, session_id: str, epoch: Any) -> None:
        super().__init__(f"session {session_id}: epoch {epoch!r} was superseded")
        self.session_id = session_id
        self.epoch = epoch


class SessionIdTaken(SessionStoreError):
    """An insert found its key taken; ``kind`` is the holder's, or None when
    the holding row was deleted before it could be read."""

    def __init__(self, record_id: str, kind: Optional[str]) -> None:
        super().__init__(f"record id {record_id} is taken (kind {kind})")
        self.record_id = record_id
        self.kind = kind


class SessionLimitReached(Exception):
    pass


def _session_files(directory: Path) -> List[Path]:
    # A dangling symlink is no session, as load() treats it.
    return [
        p
        for p in directory.iterdir()
        if p.suffix == ".json" and is_valid_session_id(p.stem) and p.exists()
    ]


@contextmanager
def directory_lock(directory: str | Path) -> Iterator[None]:
    """The exclusive ``<directory>/.sessions.lock`` on a handle of its own,
    creating the directory: what ``transaction()`` takes, and what the
    session authority guard and the migration script take before it
    (docs/design/session-template-postgres-store-authority.md)."""
    directory = Path(directory)
    _make_directory(directory)
    with open(directory / ".sessions.lock", "a+") as lock:
        _lock_file(lock, exclusive=True)
        try:
            yield
        finally:
            _unlock_file(lock)


class FileSessionPersistenceBackend:
    """One JSON file per session under ``directory`` with atomic writes.

    Per-session files keep write amplification low under frequent op-driven
    saves (a large session never rewrites its neighbours). No retention or
    eviction (design D13): a session lives until explicitly deleted.
    """

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self._lock = threading.RLock()
        self._depth = 0
        with self.transaction():
            for path in self.directory.glob("session_*.json"):
                if path.is_file():
                    path.unlink()

    @staticmethod
    def preflight(directory: str | Path) -> bool:
        """Erasure preflight: False if absent, raise if erase_actor cannot run.

        Opens what an erasure opens: the lock file read-write and every
        session file it lists for reading; rewrites are renamed in, and the
        constructor removes leftover temp files, so the directory takes writes.
        """
        directory = Path(directory)
        if not directory.exists():
            return False
        sessions = _session_files(directory)
        leftovers = [p for p in directory.glob("session_*.json") if p.is_file()]
        preflight_directory(directory, replaces=sessions + leftovers)
        lock = directory / ".sessions.lock"
        if os.path.lexists(lock):
            preflight_file(lock, write=True)
        for path in sessions:
            preflight_file(path)
        return True

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            if self._depth:
                # flock and msvcrt locks are per handle: a second handle in the
                # same thread would wait on the lock it already holds.
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return
            with directory_lock(self.directory):
                self._depth = 1
                try:
                    yield
                finally:
                    self._depth = 0

    def _path(self, session_id: str) -> Path:
        # session_id is always validated before it reaches here, so it cannot
        # contain path separators — but guard anyway to keep this a hard boundary.
        if not is_valid_session_id(session_id):
            raise OpError(f"invalid session id: {session_id!r}")
        # Containment check in a form static analysis recognises as a path
        # sanitiser; the id regex above already rules out separators.
        base = os.path.normpath(os.path.abspath(self.directory))
        full = os.path.normpath(os.path.join(base, f"{session_id}.json"))
        if not full.startswith(base.rstrip(os.sep) + os.sep):
            raise OpError(f"invalid session id: {session_id!r}")
        return Path(full)

    def load(self, session_id: str) -> Optional[Dict[str, Any]]:
        path = self._path(session_id)
        with self.transaction():
            if not path.exists():
                return None
            with open(path, "r", encoding="utf-8") as f:
                _lock_file(f, exclusive=False)
                try:
                    return json.load(f)
                finally:
                    _unlock_file(f)

    def save(self, session: Dict[str, Any]) -> None:
        path = self._path(session["id"])
        with self.transaction():
            self._save_locked(path, session)

    def _save_locked(self, path: Path, session: Dict[str, Any]) -> None:
        # A failed save leaves the previous file in place, even when only the
        # directory fsync after the rename fails.
        previous = path.read_bytes() if path.exists() else None
        self._replace_locked(path, json.dumps(session, indent=2, ensure_ascii=False))
        try:
            _fsync_directory(self.directory)
        except Exception:
            if previous is None:
                os.unlink(path)
            else:
                self._replace_locked(path, previous.decode("utf-8"))
            raise

    def save_text(self, record_id: str, text: str) -> None:
        """Write ``text`` as the record's file, byte for byte: UTF-8 in binary
        mode, so no platform translates its newlines. The export from
        PostgreSQL writes each row's ``doc`` through this."""
        path = self._path(record_id)
        with self.transaction():
            previous = path.read_bytes() if path.exists() else None
            self._replace_locked(path, text.encode("utf-8"))
            try:
                _fsync_directory(self.directory)
            except Exception:
                if previous is None:
                    os.unlink(path)
                else:
                    self._replace_locked(path, previous)
                raise

    def remove(self, record_id: str) -> None:
        """``delete``, then a directory fsync, so the removal is durable."""
        path = self._path(record_id)
        with self.transaction():
            if path.exists():
                os.unlink(path)
                _fsync_directory(self.directory)

    def _replace_locked(self, path: Path, text: str | bytes) -> None:
        temp_fd, temp_path = tempfile.mkstemp(
            suffix=".json", prefix="session_", dir=self.directory
        )
        try:
            binary = isinstance(text, bytes)
            with (
                os.fdopen(temp_fd, "wb")
                if binary
                else os.fdopen(temp_fd, "w", encoding="utf-8")
            ) as f:
                _lock_file(f, exclusive=True)
                try:
                    f.write(text)
                    f.flush()
                    os.fsync(f.fileno())
                finally:
                    _unlock_file(f)
            if sys.platform == "win32" and path.exists():
                os.replace(temp_path, path)
            else:
                os.rename(temp_path, path)
        except Exception:
            if os.path.exists(temp_path):
                os.unlink(temp_path)
            raise

    def delete(self, session_id: str) -> None:
        path = self._path(session_id)
        with self.transaction():
            if path.exists():
                os.unlink(path)

    def list_ids(self) -> List[str]:
        # Enumerate without decoding so erasure cannot silently skip a damaged
        # session that the ordinary metadata listing tolerates.
        if not self.directory.exists():
            return []
        return [p.stem for p in _session_files(self.directory)]

    def list_meta(self) -> List[Dict[str, Any]]:
        if not self.directory.exists():
            return []
        metas: List[Dict[str, Any]] = []
        for path in self.directory.glob("*.json"):
            sid = path.stem
            if not is_valid_session_id(sid):
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    _lock_file(f, exclusive=False)
                    try:
                        data = json.load(f)
                    finally:
                        _unlock_file(f)
            except Exception:
                continue
            metas.append(Session.from_dict(data).meta())
        metas.sort(key=lambda m: m.get("updated_at") or "", reverse=True)
        return metas


class InMemorySessionPersistenceBackend:
    """Non-persistent backend for tests and ephemeral deployments."""

    def __init__(self) -> None:
        self._data: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.RLock()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            yield

    def load(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            raw = self._data.get(session_id)
            return json.loads(json.dumps(raw)) if raw is not None else None

    def save(self, session: Dict[str, Any]) -> None:
        with self._lock:
            self._data[session["id"]] = json.loads(json.dumps(session))

    def delete(self, session_id: str) -> None:
        with self._lock:
            self._data.pop(session_id, None)

    def list_ids(self) -> List[str]:
        return list(self._data)

    def list_meta(self) -> List[Dict[str, Any]]:
        metas = [Session.from_dict(d).meta() for d in self._data.values()]
        metas.sort(key=lambda m: m.get("updated_at") or "", reverse=True)
        return metas


# ==================== Op validation + application ====================


def _require_id_list(op: Dict[str, Any], key: str) -> List[str]:
    value = op.get(key)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise OpError(f"{op.get('op')}: '{key}' must be a list of strings")
    return value


def _validate_position(value: Any) -> Dict[str, float]:
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("x"), (int, float))
        or not isinstance(value.get("y"), (int, float))
    ):
        raise OpError("position must be an object with numeric x and y")
    return {"x": float(value["x"]), "y": float(value["y"])}


def _validate_intensity(value: Any) -> float:
    """Clamp ``edge_intensity_set``'s value into [0.0, 1.0].

    Clamping rather than rejecting an out-of-range number keeps a slightly
    stale client (a UI that permits e.g. 1.05 mid-drag) convergent with the
    server instead of dropping the whole batch on a cosmetic overshoot.
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise OpError("edge_intensity_set requires a numeric 'value'")
    return max(0.0, min(1.0, float(value)))


def _finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def validate_frame(value: Any) -> Dict[str, Any]:
    """A frame as stored: ``id``, ``name``, ``order`` and a model-space
    ``area``. Unknown keys are dropped."""
    if not isinstance(value, dict):
        raise OpError("frame must be an object")
    frame_id, name, order = value.get("id"), value.get("name"), value.get("order")
    if not isinstance(frame_id, str) or not 0 < len(frame_id) <= _MAX_FRAME_ID_CHARS:
        raise OpError("frame 'id' must be a non-empty string")
    if not isinstance(name, str) or len(name) > MAX_FRAME_NAME_CHARS:
        raise OpError(
            f"frame 'name' must be a string of at most {MAX_FRAME_NAME_CHARS}"
        )
    if not _finite_number(order):
        raise OpError("frame 'order' must be a finite number")
    area = value.get("area")
    keys = ("x", "y", "width", "height")
    if not isinstance(area, dict) or not all(_finite_number(area.get(k)) for k in keys):
        raise OpError("frame 'area' needs finite x, y, width and height")
    if area["width"] <= 0 or area["height"] <= 0:
        raise OpError("frame 'area' must have a positive width and height")
    return {
        "id": frame_id,
        "name": name,
        "order": order,
        "area": {k: float(area[k]) for k in keys},
    }


def _validate_annotation(value: Any, *, require_id: bool) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise OpError("annotation must be an object")
    annotation = dict(value)
    raw_type = annotation.get("type") or annotation.get("kind")
    ann_type = _LEGACY_ANNOTATION_ALIASES.get(raw_type, raw_type)
    if ann_type not in _ANNOTATION_TYPES:
        raise OpError(f"annotation type must be one of {sorted(_ANNOTATION_TYPES)}")
    annotation["type"] = ann_type
    # Keep kind for existing clients and persisted group checks; v1 uses type as canonical.
    annotation["kind"] = ann_type
    if require_id and not isinstance(annotation.get("id"), str):
        raise OpError("annotation update/delete requires a string 'id'")
    if "position" in annotation and annotation["position"] is not None:
        _validate_position(annotation["position"])
    # The unconditional floor for a `reference`'s payload: applied here, to
    # every annotation op, rather than alongside the image guard below,
    # because that guard is skipped for an undo's `trusted_replay` and this
    # one must not be. A replay carries a whole stored annotation, which is
    # therefore judged in full — and nothing unsafe can have been stored, so
    # an unconditional check can never refuse a legitimate replay. No
    # `existing` is available at this point, so a sparse patch that sets only
    # `target` is not resolvable against its stored target kind here; that
    # case is caught by `_require_safe_reference_target` below, which has it.
    reference_error = reference_annotation_error(annotation)
    if reference_error:
        raise OpError(reference_error)
    return annotation


def _require_ingested_image(
    annotation: Dict[str, Any], existing: Optional[Dict[str, Any]]
) -> None:
    """Refuse a write that would set an `image` annotation's pixel content to
    anything but a server-ingested embedded copy.

    Called from the `annotation_created`/`annotation_updated` branches rather
    than from ``_validate_annotation`` because the rule needs the annotation
    already stored under this id: re-sending the URL that is already there
    (which the browser does on every move) is allowed, introducing a new one
    is not.

    Every write of image pixel content reaches one of those two branches —
    MCP's generic tools, a browser's op batch, an undo replaying an inverse
    op — so between them they are the whole enforcement surface, rather than
    one check per entry point (which is how the generic tools came to bypass
    the hardened ingest path in the first place). Of those, the undo replay
    is the one deliberately let through: its caller passes
    ``trusted_replay=True`` and this function is not called at all, because
    the annotation it carries is a copy of state this session already held.
    """
    image_error = image_annotation_error(annotation, existing)
    if image_error:
        raise OpError(image_error)


def _require_safe_reference_target(
    annotation: Dict[str, Any], existing: Optional[Dict[str, Any]]
) -> None:
    """Refuse a write that would point a `reference` annotation at an unsafe
    URL, in the cases `_validate_annotation`'s unconditional check cannot
    decide on its own.

    Two of them, both needing the annotation already stored under this id:
    a sparse patch that sets only `target` (its target kind is on the stored
    annotation, not in the patch), and a genuine create, which must carry a
    complete payload rather than a half one whose missing target kind would
    skip the scheme gate.

    *existing* is never an exemption — unlike `_require_ingested_image`,
    where re-sending an already-stored URL is deliberately allowed. Nothing
    unsafe can ever have been persisted as a reference, so admitting a value
    because it matches a stored one could only ever admit something that got
    in by a path this gate does not cover. See
    `session_annotations.reference_url_error`.
    """
    error = reference_annotation_error(
        annotation, existing, require_complete=existing is None
    )
    if error:
        raise OpError(error)


def _union(existing: List[str], incoming: List[str]) -> List[str]:
    seen = set(existing)
    result = list(existing)
    for item in incoming:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _remove_all(existing: List[str], removals: List[str]) -> List[str]:
    drop = set(removals)
    return [item for item in existing if item not in drop]


def _drop_node_refs(state: Dict[str, Any], removals: List[str]) -> None:
    """Remove nodes from ``state`` with their position, flags and group slots."""
    drop = set(removals)
    for node_id in drop & set(state["node_refs"]):
        key = "node:" + node_id
        state["shape_revisions"][key] = state["shape_revisions"].get(key, 0) + 1
    state["shape_overrides"] = {
        k: v for k, v in state.get("shape_overrides", {}).items() if k not in drop
    }
    state["node_refs"] = _remove_all(state["node_refs"], removals)
    state["positions"] = {k: v for k, v in state["positions"].items() if k not in drop}
    state["hidden_node_ids"] = _remove_all(state["hidden_node_ids"], removals)
    state["dimmed_node_ids"] = _remove_all(state["dimmed_node_ids"], removals)
    for ann in state["annotations"]:
        members = ann.get("member_node_ids")
        if isinstance(members, list):
            ann["member_node_ids"] = [m for m in members if m not in drop]


_PLACEMENT_CELL_W = 280.0
_PLACEMENT_CELL_H = 180.0


def _given_positions(op: Dict[str, Any], node_ids: List[str]) -> Dict[str, Any]:
    """The op's ``positions`` for ``node_ids``; other keys and nulls are skipped."""
    positions = op.get("positions")
    if positions is None:
        return {}
    if not isinstance(positions, dict):
        raise OpError(f"{op.get('op')}: 'positions' must be an object")
    wanted = set(node_ids)
    return {
        node_id: _validate_position(position)
        for node_id, position in positions.items()
        if node_id in wanted and position is not None
    }


def _place_unplaced(state: Dict[str, Any], node_ids: List[str]) -> Dict[str, Any]:
    """Grid places for the members in ``node_ids`` that have no position yet.

    Right of the members already placed, so every browser draws a node a push,
    a replace or an add brought in without a position at the same place.
    """
    unplaced = [n for n in node_ids if n not in state["positions"]]
    if not unplaced:
        return {}
    placed = [
        state["positions"][n]
        for n in state["node_refs"]
        if n in state["positions"] and n not in unplaced
    ]
    cols = max(1, math.ceil(math.sqrt(len(unplaced))))
    if placed:
        x0 = max(p["x"] for p in placed) + _PLACEMENT_CELL_W
        y0 = min(p["y"] for p in placed)
    else:
        x0, y0 = 400.0, 300.0
    positions = {
        node_id: {
            "x": x0 + (i % cols) * _PLACEMENT_CELL_W,
            "y": y0 + (i // cols) * _PLACEMENT_CELL_H,
        }
        for i, node_id in enumerate(unplaced)
    }
    state["positions"].update(positions)
    return positions


class SessionStore:
    """In-memory registry of sessions backed by a persistence seam.

    Thread-safety: a single lock guards the in-memory map. State ops are applied
    while the caller (``SessionManager``) holds a per-session async lock, so op
    ordering is serialised upstream; this lock only protects the dict itself and
    the lazy load-through.
    """

    def __init__(
        self,
        backend: SessionPersistenceBackend,
        *,
        max_annotations: int = _DEFAULT_MAX_ANNOTATIONS,
        ring_size: int = _DEFAULT_RING_SIZE,
        max_activity_records: int = DEFAULT_MAX_ACTIVITY_RECORDS,
        activity_max_age_days: float = DEFAULT_ACTIVITY_MAX_AGE_DAYS,
        staged_status: Optional[Callable[[str], str]] = None,
    ) -> None:
        self._backend = backend
        # The staged-session status of an id (`active`, `retired`, `none`),
        # read from the graph backend's layer store (write_modes.py). None:
        # no session can ever have been staged, so no id is ever retired.
        self._staged_status = staged_status
        self._max_annotations = max_annotations
        self._ring_size = ring_size
        self._max_activity_records = max_activity_records
        self._activity_max_age_days = activity_max_age_days
        self._sessions: Dict[str, Session] = {}
        self._rings: Dict[str, Deque[Dict[str, Any]]] = {}
        # Lock 1 of the session store's lock order (lock_order.py).
        self._lock = OrderedRLock(SESSION_STORE, "SessionStore._lock")
        # Session id -> number of open ``writing`` sections.
        self._writers: Dict[str, int] = {}
        # Session id -> callbacks run once its outermost section exits.
        self._after_write: Dict[str, List[Callable[[Session], None]]] = {}
        self._writers_lock = threading.Lock()
        # Cache of the backend's persisted meta list (R13): a full disk scan
        # otherwise runs on every drawer-open GET /api/sessions *and* every
        # session_count() cap check, and session_count() previously counted
        # only the in-memory map — which starts empty on every restart while
        # session files persist (D13), letting the unauthenticated stream
        # endpoint grow data/sessions/ past max_sessions across restarts.
        # Invalidated on every backend.save()/delete() call.
        self._meta_cache: Optional[List[Dict[str, Any]]] = None
        # Ids another store holds (templates authorize as sessions by id), so
        # no session is ever created under one. Called under ``_lock``.
        self.id_reserved: Optional[Callable[[str], bool]] = None
        # Called with a session id after its cached copy is evicted, so
        # subscribers can be told to resync.
        self.on_evict: Optional[Callable[[str], None]] = None
        # Called with a session id whose after-commit publish raised, so its
        # subscribers re-snapshot instead of missing an op.
        self.on_resync: Optional[Callable[[str], None]] = None
        # Called with a session id whose write the backend refused for a
        # superseded epoch, once its cached copy is evicted.
        self.on_epoch_rejected: Optional[Callable[[str], None]] = None
        # A backend with conditional writes (PostgreSQL) remembers the row
        # version of each cached document and refuses a stale write; the
        # cache then evicts. The file backend has neither, and nothing below
        # gated on this changes its behaviour.
        self._evicting = callable(getattr(backend, "remember", None))
        if self._evicting:
            backend.on_transaction_end = self._backend_transaction_ended
            backend.report_lock = self._lock
            backend.on_peer_change = self._peer_changed
            backend.on_peers_unknown = self._peers_unknown

    # ---------------- lifecycle ----------------

    def _new_id(self) -> str:
        for _ in range(100):
            candidate = "-".join(f"{secrets.randbelow(10000):04d}" for _ in range(4))
            if (
                candidate not in self._sessions
                and self._backend.load(candidate) is None
                # A staged-session record, active or retired, is an id taken
                # on the graph whether or not a document exists for it.
                and (
                    self._staged_status is None
                    or self._staged_status(candidate) == "none"
                )
                and (self.id_reserved is None or not self.id_reserved(candidate))
            ):
                return candidate
        raise RuntimeError("could not allocate a free session id")

    def _refuse_retired(self, session_id: str) -> None:
        if self._staged_status is not None and self._staged_status(session_id) == (
            "retired"
        ):
            raise SessionRetired(session_id)

    def create(
        self,
        name: Optional[str] = None,
        *,
        write_mode: str = "direct",
        write_mode_source: str = "inherited",
        on_allocate: Optional[Callable[[str], None]] = None,
        state: Optional[Dict[str, Any]] = None,
        description: Optional[str] = None,
    ) -> Session:
        session, _ = self.create_with_capacity(
            name,
            write_mode=write_mode,
            write_mode_source=write_mode_source,
            on_allocate=on_allocate,
            state=state,
            description=description,
        )
        return session

    def create_with_capacity(
        self,
        name: Optional[str] = None,
        *,
        max_sessions: Optional[int] = None,
        session_id: Optional[str] = None,
        write_mode: str = "direct",
        write_mode_source: str = "inherited",
        on_allocate: Optional[Callable[[str], None]] = None,
        state: Optional[Dict[str, Any]] = None,
        description: Optional[str] = None,
        prepare: Optional[Callable[[Session], None]] = None,
        on_publish: Optional[Callable[[Session], None]] = None,
    ) -> "tuple[Session, bool]":
        """Check capacity and publish a new document under the store transaction."""
        if session_id is not None and not is_valid_session_id(session_id):
            raise OpError(f"invalid session id: {session_id!r}")
        with self._lock, self._backend.transaction():
            if session_id is not None:
                existing = self.get(session_id)
                if existing is not None:
                    return existing, False
                if not is_valid_new_session_id(session_id):
                    raise OpError(f"invalid session id: {session_id!r}")
                self._refuse_retired(session_id)
                if self.id_reserved is not None and self.id_reserved(session_id):
                    raise SessionRetired(session_id)
            self._check_capacity(max_sessions)
            session = Session(
                id=session_id if session_id is not None else self._new_id(),
                name=name,
                description=description,
                state=state if state is not None else _new_session_state(),
                write_mode=write_mode,
                write_mode_source=write_mode_source,
                content_seen=state is not None and _has_content(state),
            )
            # A router cannot know a generated id when it binds an epoch: the
            # one it bound for the session the call creates
            # (``fencing_epoch(None, epoch)``) is carried as the new id's.
            creating = current_epoch(None) if session_id is None else None
            with ExitStack() as bound:
                if creating is not None:
                    bound.enter_context(fencing_epoch(session.id, creating))
                try:
                    # Checked before any side effect starts, the fence held by
                    # this transaction until the document is saved.
                    self._check_epoch(session.id)
                    if on_allocate is not None:
                        on_allocate(session.id)
                    if prepare is not None:
                        prepare(session)
                    self._backend.save(session.to_dict())
                except SessionEpochRejected:
                    self._rings.pop(session.id, None)
                    self._rejected(session.id)
                    raise
                except SessionIdTaken as exc:
                    self._rings.pop(session.id, None)
                    # A generated id is never redrawn: a create that reached
                    # on_allocate must not continue under a different id.
                    if session_id is None:
                        raise RuntimeError(
                            "could not allocate a free session id"
                        ) from exc
                    if exc.kind is None:
                        raise SessionWriteConflict(str(exc)) from exc
                    if exc.kind != "session":
                        raise SessionRetired(session_id) from exc
                    existing = self.get(session_id)
                    if existing is None:
                        raise SessionWriteConflict(str(exc)) from exc
                    return existing, False
                except BaseException:
                    self._rings.pop(session.id, None)
                    raise
            self._remember(session.id)
            self._sessions[session.id] = session
            self._rings.setdefault(session.id, deque(maxlen=self._ring_size))
            self._meta_cache = None
            if on_publish is not None:
                self.after_commit(lambda: on_publish(session), session.id)
            return session, True

    def _check_capacity(self, max_sessions: Optional[int]) -> None:
        ids = set(self._backend.list_ids()) | self._sessions.keys()
        if max_sessions is not None and len(ids) >= max_sessions:
            raise SessionLimitReached()

    def check_capacity(self, max_sessions: int) -> None:
        """Refuse a full store before doing preparatory work for a create.

        Creation must still recheck under its own transaction.
        """
        with self._lock, self._backend.transaction():
            self._check_capacity(max_sessions)

    def get_or_create(
        self,
        session_id: str,
        *,
        max_sessions: Optional[int] = None,
        write_mode: str = "direct",
        write_mode_source: str = "inherited",
        on_allocate: Optional[Callable[[str], None]] = None,
        prepare: Optional[Callable[[Session], None]] = None,
        on_publish: Optional[Callable[[Session], None]] = None,
    ) -> "tuple[Session, bool]":
        return self.create_with_capacity(
            session_id=session_id,
            max_sessions=max_sessions,
            write_mode=write_mode,
            write_mode_source=write_mode_source,
            on_allocate=on_allocate,
            prepare=prepare,
            on_publish=on_publish,
        )

    def get(self, session_id: str) -> Optional[Session]:
        if not is_valid_session_id(session_id):
            return None
        with self._lock:
            session = self._sessions.get(session_id)
            if session is not None:
                return session
            # Decode under the backend's lock too, so the session cached here
            # is the one persisted before or after a concurrent transaction.
            # Cached inside it, so a fill the transaction's end discards is
            # already there to evict.
            with self._backend.transaction():
                raw = self._backend.load(session_id)
                if raw is None:
                    return None
                session = Session.from_dict(raw)
                self._remember(session_id)
                self._sessions[session_id] = session
                self._rings.setdefault(session_id, deque(maxlen=self._ring_size))
            return session

    def exists(self, session_id: str) -> bool:
        return self.get(session_id) is not None

    def _ensure_meta_cache(self) -> List[Dict[str, Any]]:
        if self._meta_cache is None:
            self._meta_cache = self._backend.list_meta()
        return self._meta_cache

    def list_meta(self) -> List[Dict[str, Any]]:
        with self._lock:
            metas = {m["id"]: m for m in self._ensure_meta_cache()}
            # In-memory sessions may hold unpersisted-but-saved newer meta.
            for session in self._sessions.values():
                metas[session.id] = session.meta()
        ordered = sorted(
            metas.values(), key=lambda m: m.get("updated_at") or "", reverse=True
        )
        return ordered

    def rename(self, session_id: str, name: Optional[str]) -> Optional[Session]:
        session = self.get(session_id)
        if session is None:
            return None
        with self._lock:
            self._refuse_detached(session)
            session.name = name
            session.updated_at = _now_iso()
            self._save(session.id, session.to_dict())
            return session

    def delete(self, session_id: str) -> bool:
        with self._lock:
            try:
                with self._backend.transaction():
                    existed = (
                        session_id in self._sessions
                        or self._backend.load(session_id) is not None
                    )
                    self._check_epoch(session_id)
                    self._backend.delete(session_id)
            except SessionWriteConflict as exc:
                self._evict(session_id)
                if isinstance(exc, SessionEpochRejected):
                    self._rejected(session_id)
                raise
            # Only once the delete committed: a failed one keeps the cached
            # session, matching the unchanged record.
            self._sessions.pop(session_id, None)
            self._rings.pop(session_id, None)
            self._meta_cache = None
            return existed

    def mark_opened(self, session_id: str, *, every_seconds: float = 0) -> bool:
        """Record that ``session_id`` was opened, restarting the idle clock of
        empty-session cleanup. Only a session cleanup could remove is
        written, at most once per ``every_seconds``, so opening any other
        session costs no write. Returns whether the session was written."""
        session = self.get(session_id)
        if session is None or session.content_seen or _has_content(session.state):
            return False
        threshold = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - every_seconds)
        )
        if session.opened_at is not None and session.opened_at > threshold:
            return False
        with self._lock:
            self._refuse_detached(session)
            session.opened_at = _now_iso()
            self._save(session.id, session.to_dict())
        return True

    def delete_if_unused(
        self,
        session_id: str,
        idle_before: str,
        before_delete: Optional[Callable[[], None]] = None,
    ) -> bool:
        """Delete ``session_id`` only if it is still ``unused_before``
        ``idle_before`` and holds no content.

        Judged on the stored document inside the backend transaction that
        deletes it, and on the cached copy, so a write or an open committed
        first - here or on another instance - keeps the session; one the
        backend saw after this read refuses the conditional delete, which
        keeps it too. ``before_delete`` runs in that transaction once the
        session qualifies; an exception from it keeps the session and
        propagates. Returns whether the session was deleted.
        """
        with self._lock:
            try:
                with self._backend.transaction():
                    raw = self._backend.load(session_id)
                    if raw is None:
                        return False
                    for session in (
                        Session.from_dict(raw),
                        self._sessions.get(session_id),
                    ):
                        if session is not None and (
                            _has_content(session.state)
                            or not unused_before(session.meta(), idle_before)
                        ):
                            return False
                    self._check_epoch(session_id)
                    if before_delete is not None:
                        before_delete()
                    self._backend.delete(session_id)
            except SessionWriteConflict as exc:
                self._evict(session_id)
                if isinstance(exc, SessionEpochRejected):
                    self._rejected(session_id)
                return False
            self._sessions.pop(session_id, None)
            self._rings.pop(session_id, None)
            self._meta_cache = None
            return True

    def persist(self, session: Session) -> None:
        with self._lock:
            self._refuse_detached(session)
            self._save(session.id, session.to_dict())

    def _save(self, session_id: str, document: Dict[str, Any]) -> None:
        try:
            with self._backend.transaction():
                self._check_epoch(session_id)
                self._backend.save(document)
        except SessionWriteConflict as exc:
            self._evict(session_id)
            if isinstance(exc, SessionEpochRejected):
                self._rejected(session_id)
            raise
        self._meta_cache = None

    def _check_epoch(self, session_id: str) -> None:
        """Ask the backend whether the epoch bound for ``session_id`` is
        still its owner's; inside the caller's backend transaction."""
        epoch = current_epoch(session_id)
        check = getattr(self._backend, "check_epoch", None)
        if epoch is not None and check is not None:
            check(session_id, epoch)

    def check_epoch(self, session_id: str) -> None:
        """Refuse a write as its document write would be refused, for a
        caller already in the backend transaction its side effect commits in:
        ``SessionEpochRejected``, the session evicted."""
        with self.fenced(session_id):
            pass

    @contextmanager
    def fenced(
        self,
        session_id: str,
        unit: Optional[Callable[[], ContextManager[Any]]] = None,
    ) -> Iterator[None]:
        """Run a side effect made on ``session_id``'s behalf (a layer,
        write-mode or graph write) under its epoch: checked first, as its
        document write would be, and the backend transaction that holds the
        fence kept open until the side effect is done, so a newer owner can
        raise the fence only before it starts or after it ends. ``unit``,
        entered inside that transaction before the check, opens one the side
        effect's own store joins. A rejection raises ``SessionEpochRejected``
        with the session evicted. Without a bound epoch or a checking
        backend, just runs the body."""
        if current_epoch(session_id) is None or not hasattr(
            self._backend, "check_epoch"
        ):
            yield
            return
        with self._lock:
            try:
                with ExitStack() as held:
                    held.enter_context(self._backend.transaction())
                    if unit is not None:
                        held.enter_context(unit())
                    self._check_epoch(session_id)
                    yield
            except SessionEpochRejected:
                self._evict(session_id)
                self._rejected(session_id)
                raise

    @contextmanager
    def merge_fence(self, session_id: str) -> Iterator[Optional[Callable[[Any], None]]]:
        """The ``fence`` a session merge hands the layer store, which calls it
        inside its merge unit with its handle on it: the backend's
        ``check_epoch_in`` on that handle where it has one, so the fence is
        held until the merge commits, else ``check_epoch``. None without a
        bound epoch or a checking backend. A rejection raised in the block
        evicts the session."""
        epoch = current_epoch(session_id)
        check = getattr(self._backend, "check_epoch", None)
        if epoch is None or check is None:
            yield None
            return
        check_in = getattr(self._backend, "check_epoch_in", None)
        try:
            if check_in is not None:
                yield functools.partial(check_in, session_id, epoch)
            else:
                yield lambda handle: check(session_id, epoch)
        except SessionEpochRejected:
            self._evict(session_id)
            self._rejected(session_id)
            raise

    def _rejected(self, session_id: str) -> None:
        if self.on_epoch_rejected is not None:
            try:
                self.on_epoch_rejected(session_id)
            except Exception:
                logger.exception("epoch rejection hook failed for %s", session_id)

    def _remember(self, session_id: str) -> None:
        if self._evicting:
            self._backend.remember(session_id)

    def _refuse_detached(self, session: Optional[Session]) -> None:
        """A session object evicted from the cache is never saved: after a
        reload the remembered version is the new row's, so its save would
        pass the version check and overwrite what the reload read."""
        if (
            self._evicting
            and session is not None
            and self._sessions.get(session.id) is not session
        ):
            raise SessionWriteConflict(f"session {session.id} was evicted")

    def _evict(self, session_id: str) -> None:
        """Drop the cached session, its ring and its remembered version, so
        the next ``get()`` reloads the record and starts an empty ring."""
        with self._lock:
            cached = self._sessions.pop(session_id, None) is not None
            self._rings.pop(session_id, None)
            if self._evicting:
                self._backend.forget(session_id)
            self._meta_cache = None
            if cached and self.on_evict is not None:
                try:
                    self.on_evict(session_id)
                except Exception:
                    logger.exception("eviction hook failed for %s", session_id)

    def after_commit(
        self, callback: Callable[[], None], session_id: Optional[str] = None
    ) -> None:
        """Run ``callback`` once the thread's open database transaction has
        committed, or now when none is open (always on the file backend).
        A held callback that raises is logged and, for ``session_id``,
        answered with a resync; it never turns the commit into an error."""
        hold = getattr(self._backend, "after_commit", None)

        def committed() -> None:
            try:
                callback()
            except Exception:
                logger.exception("after-commit publish failed for %s", session_id)
                if session_id is not None and self.on_resync is not None:
                    try:
                        self.on_resync(session_id)
                    except Exception:
                        logger.exception("resync failed for %s", session_id)

        if hold is None or not hold(committed, session_id):
            callback()

    def joins(self, layer_store: Any) -> bool:
        """Whether ``layer_store``'s writes commit and roll back with this
        store's transactions (the graph backend's cross_store_transactions)."""
        joins = getattr(self._backend, "joins", None)
        return bool(joins is not None and joins(layer_store))

    def _peer_changed(self, session_id: str, version: int, deleted: bool) -> None:
        """Another instance committed a write of ``session_id``: evict a
        cached copy it left behind, and drop the meta list either way, since
        a peer's create or delete changes it too."""
        with self._lock:
            self._meta_cache = None
            if self._backend.is_stale(session_id, version, deleted):
                self._evict(session_id)

    def _peers_unknown(self) -> None:
        """Peer notifications may have been lost: nothing cached is known to
        be current."""
        with self._lock:
            for session_id in list(self._sessions):
                self._evict(session_id)
            self._meta_cache = None

    def _backend_transaction_ended(
        self, outcome: str, remembered: set, saved: set, written: set
    ) -> None:
        """Evict what a transaction that did not commit left the cache ahead
        of: a cache fill whose remembered version was discarded, a session
        saved in it, and on an unknown outcome every record it wrote."""
        with self._lock:
            if outcome == "unknown":
                stale = remembered | written
            else:
                stale = {
                    sid
                    for sid in remembered
                    if sid in self._sessions and not self._backend.remembers(sid)
                } | {sid for sid in saved if sid in self._sessions}
            for session_id in stale:
                self._evict(session_id)

    def persist_snapshot(
        self, snapshot: Dict[str, Any], source: Optional[Session] = None
    ) -> None:
        """Persist a pre-serialised, fully-detached session dict.

        ``persist`` reads ``session.state`` lazily inside the call, so when the
        caller offloads it to a worker thread (``apply_ops`` does) the worker
        iterates live state the event loop may still be mutating — a cross-thread
        data race the moment a second, loop-thread writer (e.g. the synchronous
        MCP ``apply_layout`` path) touches the same session during the flush. A
        snapshot deep-copied on the loop thread hands the worker an immutable
        object, so the two writers never share mutable state. ``source`` is
        the session the snapshot was taken from; it must still be the cached
        one.
        """
        with self._lock:
            self._refuse_detached(source)
            self._save(snapshot["id"], snapshot)

    @contextmanager
    def writing(self, session_id: str) -> Iterator[None]:
        """Mark a live mutation of ``session_id`` that ends in persist or
        rollback, possibly after an await (docs/design/node-shapes/live-writers.md).

        Entry waits for a backend transaction in flight, so a shape library
        commit that checks ``is_writing`` under one never adopts state into a
        session whose rollback snapshot is already taken. Sections nest; the
        marker clears when the outermost one exits.
        """
        with self._backend.transaction(), self._writers_lock:
            self._writers[session_id] = self._writers.get(session_id, 0) + 1
        try:
            yield
        finally:
            callbacks: List[Callable[[Session], None]] = []
            with self._writers_lock:
                if self._writers[session_id] == 1:
                    del self._writers[session_id]
                    callbacks = self._after_write.pop(session_id, [])
                else:
                    self._writers[session_id] -= 1
            session = self._sessions.get(session_id) if callbacks else None
            for callback in callbacks:
                if session is None:
                    break
                try:
                    callback(session)
                except Exception:
                    logger.exception("after-write callback failed for %s", session_id)

    def is_writing(self, session_id: str) -> bool:
        with self._writers_lock:
            return session_id in self._writers

    def after_writes(self, callback: Callable[[Session], None]) -> None:
        """Run ``callback(session)`` once each session now being written has
        persisted or rolled back, on that writer's own thread.

        Its live state may differ from disk until then, so a reader of persisted
        sessions defers to this for those sessions instead of reading the state
        mid-write.
        """
        with self._writers_lock:
            for session_id in self._writers:
                self._after_write.setdefault(session_id, []).append(callback)

    def session_count(self) -> int:
        """Number of sessions that exist, on disk or in memory (R13).

        Counting only the in-memory map understates reality after a restart
        (D13: no eviction, session files outlive the process), which lets the
        unauthenticated stream endpoint's ``get_or_create`` grow
        ``data/sessions/`` past ``max_sessions`` indefinitely across restarts.
        """
        with self._lock:
            disk_ids = {m["id"] for m in self._ensure_meta_cache()}
            disk_ids.update(self._sessions.keys())
            return len(disk_ids)

    # ---------------- op application ----------------

    def _replaced_state(
        self,
        session: Session,
        op: Dict[str, Any],
        *,
        acting_identity: Optional[str] = None,
    ) -> Optional[tuple[Dict[str, Any], List[str], List[str]]]:
        """The state a ``nodes_replaced`` op leaves, built on a copy.

        Returns ``(state, tombstoned annotation ids, restored annotation ids)``,
        or ``None`` when nothing would change. Raises ``OpError`` before
        anything is touched when any part of the op cannot apply.

        Membership becomes exactly ``node_ids``. The optional view layout:
        ``positions`` (members only, nulls skipped), ``hidden_node_ids`` (the
        hidden set, members only) and ``annotations`` (the session's whole
        annotation list, by stable id; groups are annotations). A view's
        annotation is restored even when an earlier delete tombstoned its id.
        Every member left without a position is given one.
        """
        before = session.state
        kept = _union([], _require_id_list(op, "node_ids"))
        members = set(kept)
        given = _given_positions(op, kept)
        hidden = op.get("hidden_node_ids")
        if hidden is not None:
            hidden = _require_id_list(op, "hidden_node_ids")
        view_annotations = op.get("annotations")
        if view_annotations is not None and not isinstance(view_annotations, list):
            raise OpError("nodes_replaced: 'annotations' must be a list")

        state = copy.deepcopy(before)
        if members != set(before["node_refs"]):
            _drop_node_refs(state, [n for n in state["node_refs"] if n not in members])
            state["node_refs"] = kept
            if acting_identity is not None:
                for old, current in zip(before["annotations"], state["annotations"]):
                    if old.get("member_node_ids") != current.get("member_node_ids"):
                        current["updated_by"] = acting_identity
        state["positions"].update(given)
        _place_unplaced(state, state["node_refs"])
        if "inserted_shape_overrides" in op:
            for node_id in before["node_refs"]:
                if node_id not in before["positions"]:
                    state["positions"].pop(node_id, None)
        overrides = op.get("inserted_shape_overrides", {})
        if not isinstance(overrides, dict) or any(
            key not in members - set(before["node_refs"]) for key in overrides
        ):
            raise OpError("invalid inserted shape overrides")
        for key, selection in overrides.items():
            try:
                ShapeSelection.model_validate(selection)
            except (ValidationError, ValueError, TypeError) as exc:
                raise OpError("invalid inserted shape selection") from exc
            state["shape_overrides"][key] = copy.deepcopy(selection)
            rev_key = "node:" + key
            state["shape_revisions"][rev_key] = (
                state["shape_revisions"].get(rev_key, 0) + 1
            )
        if hidden is not None:
            state["hidden_node_ids"] = [h for h in _union([], hidden) if h in members]
        tombstoned: List[str] = []
        restored: List[str] = []
        if view_annotations is not None:
            held = {a.get("id"): a for a in state["annotations"]}
            annotations: List[Dict[str, Any]] = []
            # An id listed twice keeps its last entry, as a map by id would.
            last = {
                a.get("id"): i
                for i, a in enumerate(view_annotations)
                if isinstance(a, dict) and isinstance(a.get("id"), str)
            }
            for i, raw in enumerate(view_annotations):
                if isinstance(raw, dict) and last.get(raw.get("id"), i) != i:
                    continue
                annotation = _validate_annotation(raw, require_id=False)
                annotation.pop("created_by", None)
                annotation.pop("updated_by", None)
                if not isinstance(annotation.get("id"), str):
                    annotation["id"] = secrets.token_hex(8)
                if isinstance(annotation.get("member_node_ids"), list):
                    annotation["member_node_ids"] = [
                        m for m in annotation["member_node_ids"] if m in members
                    ]
                existing = held.pop(annotation["id"], None)
                if existing is not None and existing.get("type") != annotation["type"]:
                    existing = None
                _require_ingested_image(annotation, existing)
                _require_safe_reference_target(annotation, existing)
                changed = [
                    k
                    for k in annotation
                    if k not in _ANNOTATION_META_FIELDS
                    and annotation[k] != (existing or {}).get(k)
                ]
                removed = [
                    k
                    for k in existing or {}
                    if k not in _ANNOTATION_META_FIELDS and k not in annotation
                ]
                if existing is not None and not changed and not removed:
                    annotations.append(existing)
                    continue
                if existing is None:
                    annotation.setdefault("created_by", op.get("client_id"))
                    annotation["version"] = _INITIAL_ANNOTATION_VERSION
                    annotation["field_versions"] = {}
                else:
                    version = int(existing.get("version") or 1) + 1
                    field_versions = dict(existing.get("field_versions") or {})
                    field_versions.update({k: version for k in changed + removed})
                    annotation["created_by"] = existing.get("created_by")
                    if acting_identity is not None:
                        annotation["updated_by"] = acting_identity
                    elif "updated_by" in existing:
                        annotation["updated_by"] = existing["updated_by"]
                    annotation["version"] = version
                    annotation["field_versions"] = field_versions
                annotation["updated_at"] = _now_iso()
                annotations.append(annotation)
                if annotation["id"] in session._deleted_annotation_ids:
                    restored.append(annotation["id"])
            if len(annotations) > self._max_annotations:
                raise AnnotationLimitReached(
                    "annotation limit reached for this session"
                )
            state["annotations"] = annotations
            tombstoned = [a for a in held if isinstance(a, str)]

        if state == before:
            return None
        return state, tombstoned, restored

    def replaced_annotation_targets(
        self, session: Session, op: Dict[str, Any]
    ) -> List[str]:
        """Ids of the held annotations a ``nodes_replaced`` op would change or drop.

        Derived from the state the op would leave, so the edit-lease check
        sees exactly what applying it changes. Raises ``OpError`` when the op
        cannot apply.
        """
        if op.get("op") != "nodes_replaced" or op.get("annotations") is None:
            return []
        replaced = self._replaced_state(session, op)
        if replaced is None:
            return []
        after = {a.get("id"): a for a in replaced[0]["annotations"]}
        return [
            a.get("id")
            for a in session.state.get("annotations", [])
            if after.get(a.get("id")) != a
        ]

    def apply_state_op(
        self,
        session: Session,
        op: Dict[str, Any],
        *,
        record_activity: bool = True,
        trusted_replay: bool = False,
        acting_identity: Optional[str] = None,
        server_created_by: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Apply one persisted state op to ``session``.

        Mutates ``session.state`` in place, bumps ``session.seq``, appends the
        applied (normalised) op to the ring buffer and returns it tagged with
        its ``seq``. Returns ``None`` when the op is a legitimate no-op that must
        not advance the sequence (e.g. an update on an already-deleted
        annotation) so callers do not broadcast a phantom event.

        For ops in ``session_activity.UNDOABLE_OPS`` this also appends an
        activity record (actor, before/after, inverse op) to
        ``session.activity_log``, subject to the store's retention policy.
        ``record_activity=False`` suppresses that — used when replaying an
        undo's inverse op, so undoing an action does not itself become a new
        undoable action.

        ``trusted_replay=True`` is set by that same undo path: the annotation
        in an inverse op is a copy of state this session already held, not
        caller input, so restoring it is exempt from the image-ingest check
        (otherwise deleting an image annotation stored before that rule
        existed would be irreversible).
        """
        op_type = op.get("op")
        if op_type not in STATE_OPS:
            raise OpError(f"unknown state op: {op_type!r}")

        state = session.state
        applied: Optional[Dict[str, Any]] = dict(op)
        activity_kwargs: Optional[Dict[str, Any]] = None
        # A server-side group write keeps every node where it is drawn: one that
        # joins or leaves a group has its stored position rebased to the
        # group-relative form the canvas keeps (rebase_member_positions).
        rebase = bool(op.get("rebase_member_positions"))
        origins_before = group_member_origins(state["annotations"]) if rebase else {}

        membership_before = (
            set(state["node_refs"]) if op_type in MEMBERSHIP_OPS else set()
        )
        if op_type in {"node_shape_set", "type_shape_set"}:
            allowed = {
                "op",
                "version",
                "selection",
                "operation_id",
                "base_revision",
                "client_id",
            }
            node = op_type == "node_shape_set"
            allowed.update(
                {"node_id"}
                if node
                else {"type", "clear_node_id", "clear_base_revision"}
            )
            if trusted_replay:
                allowed.update({"restore_selection", "seq", "revisions"})
            if set(op) - allowed:
                raise OpError("unknown appearance operation fields")
            key = "node_id" if node else "type"
            target = op.get(key)
            if not isinstance(target, str) or not target or len(target) > 256:
                raise OpError("appearance target must be a nonempty string")
            if type(op.get("version")) is not int or op["version"] != 1:
                raise OpError("unsupported appearance operation version")
            if "selection" not in op:
                raise OpError("selection is required")
            selection = op["selection"]
            if selection is not None:
                try:
                    selection = ShapeSelection.model_validate(selection).model_dump(
                        exclude_unset=True
                    )
                except (ValidationError, TypeError, ValueError) as exc:
                    raise OpError("invalid appearance selection") from exc
            operation_id = op.get("operation_id")
            if not trusted_replay and (
                not isinstance(operation_id, str)
                or not operation_id
                or len(operation_id) > 100
            ):
                raise OpError("appearance operation_id is required")
            receipts = state["shape_operation_ids"]
            receipt = json.dumps([operation_id])
            # Older sessions stored receipts as [client_id, operation_id].
            legacy_suffix = ", " + json.dumps(operation_id) + "]"
            if not trusted_replay and (
                receipt in receipts or any(k.endswith(legacy_suffix) for k in receipts)
            ):
                return None
            if node and target not in state["node_refs"]:
                raise OpError("appearance node must belong to the session")
            clear = op.get("clear_node_id") if not node else None
            if clear is not None and (
                not isinstance(clear, str) or clear not in state["node_refs"]
            ):
                raise OpError("cleared node must belong to the session")
            revisions = state["shape_revisions"]
            revision_key = ("node:" if node else "type:") + target
            targets = [revision_key] + (["node:" + clear] if clear is not None else [])
            for rev_key, base in zip(
                targets, [op.get("base_revision"), op.get("clear_base_revision")]
            ):
                if not trusted_replay:
                    if type(base) is not int or base < 0:
                        raise OpError("base revision must be a nonnegative integer")
                    if base != revisions.get(rev_key, 0):
                        raise ShapeRevisionConflict(rev_key, revisions.get(rev_key, 0))
            mapping = state["shape_overrides" if node else "type_shapes"]
            before = {
                "selection": copy.deepcopy(mapping.get(target)),
                "revisions": {k: revisions.get(k, 0) for k in targets},
            }
            if clear is not None:
                before["cleared_selection"] = copy.deepcopy(
                    state["shape_overrides"].get(clear)
                )
            if selection is None:
                mapping.pop(target, None)
            else:
                mapping[target] = copy.deepcopy(selection)
            if clear is not None:
                state["shape_overrides"].pop(clear, None)
                if trusted_replay and op.get("restore_selection") is not None:
                    state["shape_overrides"][clear] = copy.deepcopy(
                        op["restore_selection"]
                    )
            for rev_key in targets:
                revisions[rev_key] = revisions.get(rev_key, 0) + 1
            if not trusted_replay:
                receipts[receipt] = {
                    "seq": session.seq + 1,
                    "client_id": op.get("client_id"),
                }
            applied.update(
                selection=selection, revisions={k: revisions[k] for k in targets}
            )
            after = {
                "selection": copy.deepcopy(mapping.get(target)),
                "revisions": {k: revisions[k] for k in targets},
            }
            if clear is not None:
                after["cleared_selection"] = copy.deepcopy(
                    state["shape_overrides"].get(clear)
                )
            activity_kwargs = {
                "affected": {
                    "kind": "appearance",
                    "map": "shape_overrides" if node else "type_shapes",
                    "id": target,
                    "clear_node_id": clear,
                },
                "before": before,
                "after": after,
                "inverse_op": {
                    "op": op_type,
                    "version": 1,
                    key: target,
                    "selection": before["selection"],
                    **(
                        {
                            "clear_node_id": clear,
                            "restore_selection": before.get("cleared_selection"),
                        }
                        if clear is not None
                        else {}
                    ),
                },
            }
        elif op_type == "nodes_added":
            node_ids = _require_id_list(op, "node_ids")
            added = [n for n in _union([], node_ids) if n not in membership_before]
            given = _given_positions(op, added)
            state["node_refs"] = _union(state["node_refs"], node_ids)
            # A node joins at the position it was sent with. An op carrying
            # positions (a push, a browser's add) has the server place the rest
            # in this same op; the MCP add leaves them for the agent to arrange.
            state["positions"].update(given)
            placed = dict(given)
            if op.get("positions") is not None:
                placed.update(_place_unplaced(state, added))
            # Only a replace carries a view's layout; a browser's add relayed
            # with those keys would have every receiver apply and save them.
            for key in (
                "positions",
                "hidden_node_ids",
                "annotations",
                "removed_annotation_ids",
            ):
                applied.pop(key, None)
            if placed:
                applied["positions"] = placed
        elif op_type == "nodes_removed":
            _drop_node_refs(state, _require_id_list(op, "node_ids"))
        elif op_type == "nodes_replaced":
            # One op for a whole-view swap (a saved-view load, a clear), so it
            # is one sequenced change and one activity record. A loaded view's
            # layout rides along and is applied all-or-nothing with it.
            replaced = self._replaced_state(
                session, op, acting_identity=acting_identity
            )
            if replaced is None:
                return None
            state, tombstoned, restored = replaced
            held_before = {a.get("id"): a for a in session.state["annotations"]}
            session.state = state
            for ann_id in restored:
                while ann_id in session._deleted_annotation_ids:
                    session._deleted_annotation_ids.remove(ann_id)
            session._deleted_annotation_ids.extend(tombstoned)
            applied["node_ids"] = list(state["node_refs"])
            applied["positions"] = {
                n: state["positions"][n]
                for n in state["node_refs"]
                if n in state["positions"]
            }
            applied["hidden_node_ids"] = list(state["hidden_node_ids"])
            applied.pop("inserted_shape_revisions", None)
            if op.get("inserted_shape_overrides"):
                applied["inserted_shape_overrides"] = copy.deepcopy(
                    op["inserted_shape_overrides"]
                )
                applied["inserted_shape_revisions"] = {
                    "node:" + key: state["shape_revisions"]["node:" + key]
                    for key in op["inserted_shape_overrides"]
                }
            if op.get("annotations") is not None or acting_identity is not None:
                # Only what this op changes: the op is kept in the ring and
                # sent to every subscriber and catch-up, so repeating unchanged
                # annotations (image data URLs included) on every load would
                # multiply payloads with nothing to show for it.
                changed_annotations = [
                    copy.deepcopy(a)
                    for a in state["annotations"]
                    if held_before.get(a.get("id")) != a
                ]
                if op.get("annotations") is not None or changed_annotations:
                    applied["annotations"] = changed_annotations
                    applied["removed_annotation_ids"] = tombstoned
        elif op_type == "node_moved":
            node_id = op.get("node_id")
            if not isinstance(node_id, str):
                raise OpError("node_moved requires a string 'node_id'")
            position = _validate_position(op.get("position"))
            before_position = copy.deepcopy(state["positions"].get(node_id))
            state["positions"][node_id] = position
            applied["position"] = position
            activity_kwargs = {
                "affected": {"kind": "node_position", "id": node_id},
                "before": before_position,
                "after": position,
                "inverse_op": {
                    "op": "node_moved",
                    "node_id": node_id,
                    "position": before_position or {"x": 0.0, "y": 0.0},
                },
            }
        elif op_type == "nodes_hidden":
            requested = _require_id_list(op, "node_ids")
            newly_hidden = sorted(
                {i for i in requested if i not in state["hidden_node_ids"]}
            )
            state["hidden_node_ids"] = _union(state["hidden_node_ids"], requested)
            if newly_hidden:
                activity_kwargs = {
                    "affected": {"kind": "node_visibility", "ids": newly_hidden},
                    "before": [],
                    "after": newly_hidden,
                    "inverse_op": {"op": "nodes_shown", "node_ids": newly_hidden},
                }
        elif op_type == "nodes_shown":
            requested = _require_id_list(op, "node_ids")
            newly_shown = sorted(
                {i for i in requested if i in state["hidden_node_ids"]}
            )
            state["hidden_node_ids"] = _remove_all(state["hidden_node_ids"], requested)
            if newly_shown:
                activity_kwargs = {
                    "affected": {"kind": "node_visibility", "ids": newly_shown},
                    "before": newly_shown,
                    "after": [],
                    "inverse_op": {"op": "nodes_hidden", "node_ids": newly_shown},
                }
        elif op_type == "edges_added":
            # Manually drawn edges live in the graph itself, not in session
            # state (R14): a fresh hydration of the referenced nodes recovers
            # them via get_node_details. This op therefore stores nothing — it
            # exists only to fan a live edge creation out to *already-connected*
            # clients, whose canvases would otherwise never re-render it because
            # no node was added (nothing triggers a re-hydration). The applied
            # op carries the edge payload straight through to subscribers.
            edges = op.get("edges")
            if not isinstance(edges, list):
                raise OpError("edges_added requires an 'edges' list")
            # Validate at the ingress boundary like every sibling op: each edge
            # must be an object with a string id (peers key/dedupe on it). Junk
            # here would otherwise be broadcast straight to every subscriber.
            for edge in edges:
                if not isinstance(edge, dict) or not isinstance(edge.get("id"), str):
                    raise OpError("each edge in edges_added requires a string 'id'")
            applied["edges"] = edges
        elif op_type == "edges_removed":
            # Symmetric to edges_added (R14): a manually deleted edge lives in the
            # graph, not in session state, so this op stores nothing — it exists
            # only to fan a live edge deletion out to *already-connected* clients,
            # whose canvases would otherwise keep the stale edge because no node
            # changed (nothing triggers a re-hydration). The applied op carries
            # the edge ids straight through to subscribers.
            edge_ids = _require_id_list(op, "edge_ids")
            applied["edge_ids"] = edge_ids
        elif op_type == "edges_updated":
            # Symmetric to edges_added (R14): an edge's changed attributes (e.g. a
            # new relationship type) live in the graph, not in session state, so
            # this op stores nothing — it fans the change out to already-connected
            # clients, who apply it in place rather than showing the stale edge
            # until reload. The applied op carries the edge payload through.
            edges = op.get("edges")
            if not isinstance(edges, list):
                raise OpError("edges_updated requires an 'edges' list")
            for edge in edges:
                if not isinstance(edge, dict) or not isinstance(edge.get("id"), str):
                    raise OpError("each edge in edges_updated requires a string 'id'")
            applied["edges"] = edges
        elif op_type == "edges_hidden":
            state["hidden_edge_ids"] = _union(
                state["hidden_edge_ids"], _require_id_list(op, "edge_ids")
            )
        elif op_type == "edges_shown":
            state["hidden_edge_ids"] = _remove_all(
                state["hidden_edge_ids"], _require_id_list(op, "edge_ids")
            )
        elif op_type == "nodes_dimmed":
            requested = _require_id_list(op, "node_ids")
            newly_dimmed = sorted(
                {i for i in requested if i not in state["dimmed_node_ids"]}
            )
            state["dimmed_node_ids"] = _union(state["dimmed_node_ids"], requested)
            if newly_dimmed:
                activity_kwargs = {
                    "affected": {"kind": "node_dim", "ids": newly_dimmed},
                    "before": [],
                    "after": newly_dimmed,
                    "inverse_op": {"op": "nodes_undimmed", "node_ids": newly_dimmed},
                }
        elif op_type == "nodes_undimmed":
            requested = _require_id_list(op, "node_ids")
            newly_restored = sorted(
                {i for i in requested if i in state["dimmed_node_ids"]}
            )
            state["dimmed_node_ids"] = _remove_all(state["dimmed_node_ids"], requested)
            if newly_restored:
                activity_kwargs = {
                    "affected": {"kind": "node_dim", "ids": newly_restored},
                    "before": newly_restored,
                    "after": [],
                    "inverse_op": {"op": "nodes_dimmed", "node_ids": newly_restored},
                }
        elif op_type == "edges_dimmed":
            requested = _require_id_list(op, "edge_ids")
            newly_dimmed = sorted(
                {i for i in requested if i not in state["dimmed_edge_ids"]}
            )
            state["dimmed_edge_ids"] = _union(state["dimmed_edge_ids"], requested)
            if newly_dimmed:
                activity_kwargs = {
                    "affected": {"kind": "edge_dim", "ids": newly_dimmed},
                    "before": [],
                    "after": newly_dimmed,
                    "inverse_op": {"op": "edges_undimmed", "edge_ids": newly_dimmed},
                }
        elif op_type == "edges_undimmed":
            requested = _require_id_list(op, "edge_ids")
            newly_restored = sorted(
                {i for i in requested if i in state["dimmed_edge_ids"]}
            )
            state["dimmed_edge_ids"] = _remove_all(state["dimmed_edge_ids"], requested)
            if newly_restored:
                activity_kwargs = {
                    "affected": {"kind": "edge_dim", "ids": newly_restored},
                    "before": newly_restored,
                    "after": [],
                    "inverse_op": {"op": "edges_dimmed", "edge_ids": newly_restored},
                }
        elif op_type == "edge_intensity_set":
            value = _validate_intensity(op.get("value"))
            before_value = state.get("edge_intensity", 1.0)
            state["edge_intensity"] = value
            applied["value"] = value
            if value != before_value:
                activity_kwargs = {
                    "affected": {"kind": "edge_intensity"},
                    "before": before_value,
                    "after": value,
                    "inverse_op": {"op": "edge_intensity_set", "value": before_value},
                }
        elif op_type == "annotation_created":
            annotation = dict(
                _validate_annotation(op.get("annotation"), require_id=False)
            )
            if not trusted_replay:
                # A server-side caller (e.g. image ingest, whose broadcast
                # client_id is a marker) may name the human creator itself.
                if not server_created_by:
                    annotation.pop("created_by", None)
                annotation.pop("updated_by", None)
            incoming_id = (
                annotation.get("id") if isinstance(annotation.get("id"), str) else None
            )
            if (
                incoming_id is not None
                and incoming_id in session._deleted_annotation_ids
            ):
                # A create-op retry for an id another collaborator has since
                # deleted must not resurrect it — same rule as an update
                # arriving after the delete, just below.
                return None
            existing = (
                next(
                    (a for a in state["annotations"] if a.get("id") == incoming_id),
                    None,
                )
                if incoming_id is not None
                else None
            )
            if not trusted_replay:
                _require_ingested_image(annotation, existing)
                _require_safe_reference_target(annotation, existing)
            if existing is not None:
                # A retried create (lost response, resent batch) carries the same
                # client-assigned id as the one already applied: upsert so the
                # retry is idempotent instead of appending a duplicate. But an
                # upsert must never be a covert retype — both `type` and
                # `kind` are already canonicalised by `_validate_annotation`,
                # so a straight comparison catches it regardless of which
                # field (or the legacy `arrow` alias) the caller used.
                if existing.get("type") != annotation.get("type"):
                    raise OpError(
                        f"annotation {incoming_id!r} already exists as type "
                        f"{existing.get('type')!r}; cannot change type via upsert"
                    )
                prior = copy.deepcopy(existing)
                # A same-id create is an idempotent-retry upsert, not a
                # field-scoped edit (no base_version protocol here — see
                # AnnotationFieldConflict's docstring) — but version/
                # field_versions bookkeeping still advances so a later
                # genuine annotation_updated from another client can compare
                # against it correctly.
                field_versions = dict(existing.get("field_versions") or {})
                changed_fields = [
                    k
                    for k in annotation
                    if k not in _ANNOTATION_META_FIELDS
                    and annotation[k] != existing.get(k)
                ]
                # Attribution on an upsert belongs to the server too.
                annotation.pop("created_by", None)
                annotation.pop("updated_by", None)
                existing.update(annotation)
                if acting_identity is not None:
                    existing["updated_by"] = acting_identity
                new_version = (
                    int(prior.get("version") or _INITIAL_ANNOTATION_VERSION) + 1
                )
                existing["version"] = new_version
                for field in changed_fields:
                    field_versions[field] = new_version
                existing["field_versions"] = field_versions
                existing["updated_at"] = _now_iso()
                applied["annotation"] = existing
                activity_kwargs = {
                    "affected": {
                        "kind": "annotation",
                        "id": incoming_id,
                    },
                    "before": prior,
                    "after": existing,
                    "inverse_op": {"op": "annotation_updated", "annotation": prior},
                }
            else:
                if len(state["annotations"]) >= self._max_annotations:
                    raise AnnotationLimitReached(
                        "annotation limit reached for this session"
                    )
                if not isinstance(annotation.get("id"), str):
                    annotation["id"] = secrets.token_hex(8)
                annotation.setdefault("created_by", op.get("client_id"))
                annotation["updated_at"] = _now_iso()
                # Server-owned bookkeeping (see AnnotationFieldConflict):
                # always (re)initialised here, never trusted from the
                # caller's payload.
                annotation["version"] = _INITIAL_ANNOTATION_VERSION
                annotation["field_versions"] = {}
                state["annotations"].append(annotation)
                applied["annotation"] = annotation
                activity_kwargs = {
                    "affected": {
                        "kind": "annotation",
                        "id": annotation["id"],
                    },
                    "before": None,
                    "after": annotation,
                    "inverse_op": {
                        "op": "annotation_deleted",
                        "annotation_id": annotation["id"],
                    },
                }
        elif op_type == "annotation_updated":
            incoming = _validate_annotation(op.get("annotation"), require_id=True)
            if not trusted_replay:
                incoming.pop("created_by", None)
                incoming.pop("updated_by", None)
            target = next(
                (a for a in state["annotations"] if a.get("id") == incoming["id"]), None
            )
            if target is None:
                return None  # update on deleted annotation is dropped (D-table rule)
            if target.get("type") != incoming.get("type"):
                raise OpError(
                    f"annotation {incoming['id']!r} is type {target.get('type')!r}; "
                    "cannot change type via update"
                )
            if not trusted_replay:
                _require_ingested_image(incoming, target)
                _require_safe_reference_target(incoming, target)

            # Field-level version check (dec-annotation-field-patches-and-
            # conflicts): computed by *value*, not by key presence, so a
            # patch that happens to resend a field's current value (a legacy
            # whole-object client, or an undo replay's full prior snapshot)
            # never counts as "touching" it — only a field genuinely moving
            # to a different value is checked or bumped. This is what lets
            # two clients editing different fields merge silently while a
            # true same-field race is still caught.
            field_versions = dict(target.get("field_versions") or {})
            changed_fields = [
                k
                for k in incoming
                if k not in _ANNOTATION_META_FIELDS and incoming[k] != target.get(k)
            ]
            # An undo replay carries the pre-update annotation *wholesale*
            # (only ``undo_last_action`` ever sets trusted_replay=True — see
            # apply_state_op's docstring): a sparse update (e.g. the MCP patch
            # path) that ADDED a content field has no counterpart key in that
            # prior snapshot, so a plain merge could restore/overwrite keys
            # the snapshot has but could never remove one it lacks — undoing
            # such an update would leave the added field in place
            # (smallfix-undo-of-a-field-adding-update-leaves-the-field).
            # Only the trusted undo-replay path replaces content wholesale; a
            # normal client update stays a merge, since a browser client
            # already sends the full annotation on every write (see
            # ``sessionSyncClient.js``'s ``computeOps``) and so never depended
            # on the merge to add a key back.
            removed_fields: List[str] = []
            if trusted_replay:
                removed_fields = [
                    k
                    for k in target
                    if k not in _ANNOTATION_META_FIELDS and k not in incoming
                ]
                changed_fields = list(changed_fields) + removed_fields
            base_version = op.get("base_version")
            if not trusted_replay and base_version is not None:
                if not isinstance(base_version, int) or isinstance(base_version, bool):
                    raise OpError(
                        "annotation_updated: 'base_version' must be an integer"
                    )
                conflicts = {
                    f: field_versions.get(f, _INITIAL_ANNOTATION_VERSION)
                    for f in changed_fields
                    if field_versions.get(f, _INITIAL_ANNOTATION_VERSION) > base_version
                }
                if conflicts:
                    raise AnnotationFieldConflict(
                        target["id"], conflicts, copy.deepcopy(target)
                    )

            prior = copy.deepcopy(target)
            for key in removed_fields:
                del target[key]
            target.update(incoming)
            if trusted_replay:
                # Undo/redo restores the snapshot's attribution exactly.
                if "updated_by" not in incoming:
                    target.pop("updated_by", None)
            elif acting_identity is not None:
                target["updated_by"] = acting_identity
            new_version = int(prior.get("version") or _INITIAL_ANNOTATION_VERSION) + 1
            target["version"] = new_version
            for field in changed_fields:
                field_versions[field] = new_version
            target["field_versions"] = field_versions
            target["updated_at"] = _now_iso()
            applied["annotation"] = target
            activity_kwargs = {
                "affected": {
                    "kind": "annotation",
                    "id": target["id"],
                },
                "before": prior,
                "after": target,
                "inverse_op": {"op": "annotation_updated", "annotation": prior},
            }
        elif op_type == "annotation_deleted":
            ann_id = op.get("annotation_id") or op.get("id")
            if not isinstance(ann_id, str):
                raise OpError("annotation_deleted requires a string 'annotation_id'")
            removed = next(
                (a for a in state["annotations"] if a.get("id") == ann_id), None
            )
            state["annotations"] = [
                a for a in state["annotations"] if a.get("id") != ann_id
            ]
            session._deleted_annotation_ids.append(ann_id)
            applied["annotation_id"] = ann_id
            if removed is not None:
                activity_kwargs = {
                    "affected": {"kind": "annotation", "id": ann_id},
                    "before": removed,
                    "after": None,
                    "inverse_op": {"op": "annotation_created", "annotation": removed},
                }
        elif op_type == "group_membership_changed":
            group_id = op.get("group_id")
            if not isinstance(group_id, str):
                raise OpError("group_membership_changed requires a string 'group_id'")
            members = _require_id_list(op, "member_node_ids")
            group = next(
                (
                    a
                    for a in state["annotations"]
                    if a.get("id") == group_id
                    and (a.get("type") or a.get("kind")) == "group"
                ),
                None,
            )
            if group is None:
                raise OpError(f"group annotation not found: {group_id}")
            group["member_node_ids"] = list(members)
            applied.pop("created_by", None)
            applied.pop("updated_by", None)
            if acting_identity is not None:
                group["updated_by"] = acting_identity
                applied["updated_by"] = acting_identity
            group["updated_at"] = _now_iso()
        elif op_type == "session_renamed":
            name = op.get("name")
            if name is not None and not isinstance(name, str):
                raise OpError("session_renamed 'name' must be a string or null")
            session.name = name
        elif op_type == "session_described":
            description = op.get("description")
            if description is not None and not isinstance(description, str):
                raise OpError(
                    "session_described 'description' must be a string or null"
                )
            if description is not None and len(description) > (
                MAX_SESSION_DESCRIPTION_CHARS
            ):
                raise OpError(
                    "session description exceeds "
                    f"{MAX_SESSION_DESCRIPTION_CHARS} characters"
                )
            session.description = description
        elif op_type == "graph_change_staged":
            # The layer itself lives in the graph backend; the op carries
            # what changed in it, for every participant's composed view.
            if not isinstance(op.get("entries"), list) or not isinstance(
                op.get("removals"), list
            ):
                raise OpError("graph_change_staged carries entries and removals")
        elif op_type in ("graph_changes_discarded", "graph_changes_merged"):
            removals = op.get("removals")
            if not isinstance(removals, list):
                raise OpError(f"{op_type} carries the removed keys")
            if op_type == "graph_changes_merged" and not isinstance(
                op.get("merge_id"), str
            ):
                raise OpError("graph_changes_merged carries its merge id")
            # Nodes the change took out of the graph (a discarded create, a
            # merged delete, a create merged under a new id) leave the session
            # with it, in this one op, so no browser has to remove them.
            members = set(state["node_refs"])
            dropped = [n for n in op.get("dropped_node_ids") or [] if n in members]
            _drop_node_refs(state, dropped)
            applied["dropped_node_ids"] = dropped
            activity_kwargs = {
                "affected": {"kind": "layer", "keys": copy.deepcopy(removals)},
                "before": None,
                "after": None,
                "inverse_op": None,
            }
        elif op_type == "write_mode_changed":
            if op.get("write_mode") != "staged":
                raise OpError("write_mode_changed only ever moves to staged")
            session.write_mode = "staged"
            session.write_mode_source = "explicit"
        elif op_type == "frame_upserted":
            frame = validate_frame(op.get("frame"))
            frames = list(state["frames"])
            ids = [f.get("id") for f in frames]
            if frame["id"] in ids:
                frames[ids.index(frame["id"])] = frame
            elif len(frames) >= MAX_SESSION_FRAMES:
                raise OpError(f"a session holds at most {MAX_SESSION_FRAMES} frames")
            else:
                frames.append(frame)
            state["frames"] = frames
            applied["frame"] = frame
        elif op_type == "frame_deleted":
            frame_id = op.get("frame_id")
            if not isinstance(frame_id, str):
                raise OpError("frame_deleted requires a string 'frame_id'")
            state["frames"] = [f for f in state["frames"] if f.get("id") != frame_id]
        elif op_type == "layout_applied":
            positions = op.get("positions")
            if not isinstance(positions, dict):
                raise OpError("layout_applied requires a 'positions' object")
            normalised = {
                nid: _validate_position(pos) for nid, pos in positions.items()
            }
            before_positions = {
                nid: copy.deepcopy(state["positions"].get(nid)) for nid in normalised
            }
            state["positions"].update(normalised)
            applied["positions"] = normalised
            activity_kwargs = {
                "affected": {
                    "kind": "layout",
                    "node_ids": sorted(normalised.keys()),
                },
                "before": before_positions,
                "after": normalised,
                "inverse_op": {
                    "op": "layout_applied",
                    "positions": {
                        nid: (before_positions[nid] or {"x": 0.0, "y": 0.0})
                        for nid in normalised
                    },
                },
            }

        if rebase:
            rebased = rebase_member_positions(
                state.get("positions", {}),
                origins_before,
                group_member_origins(state["annotations"]),
            )
            state.setdefault("positions", {}).update(rebased)
            # Broadcast: a browser folds them into its baseline, and draws a
            # deleted group's members at them (it rebases a node it re-parents
            # into or out of a group itself).
            if rebased:
                applied["member_positions"] = rebased
            # Its undo restores the membership, so it rebases back as well.
            inverse = (activity_kwargs or {}).get("inverse_op")
            if isinstance(inverse, dict):
                inverse["rebase_member_positions"] = True

        session.seq += 1
        session.updated_at = _now_iso()
        # Per op, not only at serialisation: a batch that adds and then
        # removes content before its one persist still held content.
        if op_type in _STAGED_CONTENT_OPS or _has_content(state):
            session.content_seen = True
        applied["op"] = op_type
        applied["seq"] = session.seq
        actor = applied.pop("client_id", None)
        self._rings.setdefault(session.id, deque(maxlen=self._ring_size)).append(
            applied
        )

        if op_type in MEMBERSHIP_OPS:
            membership_after = set(state["node_refs"])
            if op_type == "nodes_replaced":
                # A replace is described by the view it leaves behind.
                ids = list(state["node_refs"])
            else:
                changed = (
                    membership_after - membership_before
                    if op_type == "nodes_added"
                    else membership_before - membership_after
                )
                ids = list(dict.fromkeys(op["node_ids"]))
                ids = [node_id for node_id in ids if node_id in changed]
            if ids or op_type == "nodes_replaced":
                activity_kwargs = {
                    "affected": {
                        "kind": "nodes",
                        "count": len(ids),
                        "ids": ids[:MAX_ACTIVITY_NODE_IDS],
                    },
                    "before": None,
                    "after": None,
                    "inverse_op": None,
                }

        if (
            record_activity
            and activity_kwargs is not None
            and (
                op_type in UNDOABLE_OPS
                or op_type in RECORDED_ONLY_OPS
                or op_type in MEMBERSHIP_OPS
            )
            and isinstance(actor, str)
            and actor
        ):
            record = build_activity_record(
                op_type=op_type,
                actor=actor,
                session_id=session.id,
                seq=session.seq,
                correlation_id=op.get("correlation_id"),
                **activity_kwargs,
            )
            if op_type not in MEMBERSHIP_OPS:
                record["forward_op"] = copy.deepcopy(applied)
            # A fresh action invalidates only this actor's redo future. Replace
            # records so the manager's shallow rollback snapshot stays intact.
            session.activity_log[:] = [
                {**r, "redo_seq": None}
                if op_type not in MEMBERSHIP_OPS
                and r.get("actor") == actor
                and r.get("redo_seq")
                else r
                for r in session.activity_log
            ]
            session.activity_log.append(record)
            session.activity_log[:] = prune_activity_log(
                session.activity_log,
                max_records=self._max_activity_records,
                max_age_days=self._activity_max_age_days,
            )

        return applied

    def ring(self, session_id: str) -> Optional[Deque[Dict[str, Any]]]:
        """Return the per-session op ring buffer (or None), for batch rollback."""
        return self._rings.get(session_id)

    def restore_ring(
        self,
        session_id: str,
        saved: Optional[List[Dict[str, Any]]],
        source: Optional[Session] = None,
    ) -> None:
        """Roll the ring back to ``saved``, a ``list(ring)`` taken before an op.

        ``None`` means no ring existed then; ``apply_state_op`` creates one on
        demand, so the rollback drops it rather than leaving an entry for an op
        that never committed. With ``source``, the session the op mutated,
        nothing is restored once that session is no longer the cached one: an
        eviction dropped its ring, and a reload may have started a fresh one.
        """
        with self._lock:
            if source is not None and self._sessions.get(session_id) is not source:
                return
            if saved is None:
                self._rings.pop(session_id, None)
                return
            ring = self._rings.get(session_id)
            if ring is not None:
                ring.clear()
                ring.extend(saved)

    def ops_since(
        self, session_id: str, since_seq: int
    ) -> Optional[List[Dict[str, Any]]]:
        """Return applied ops with ``seq > since_seq`` from the ring buffer.

        Returns ``None`` when the ring cannot prove continuity (it was trimmed
        past ``since_seq``), signalling the caller to fall back to a full
        snapshot instead of replaying an incomplete op stream.
        """
        ring = self._rings.get(session_id)
        session = self._sessions.get(session_id)
        if session is None:
            return None
        if since_seq >= session.seq:
            return []
        if not ring:
            return None
        oldest = ring[0]["seq"]
        if oldest > since_seq + 1:
            return None  # gap: a needed op has already been evicted
        return [op for op in ring if op["seq"] > since_seq]

    # ---------------- activity log / undo ----------------

    def erase_actor(self, actor_id: str, replacement_token: str) -> int:
        """Replace activity attribution in loaded and persisted sessions."""
        validate_erasure(actor_id, replacement_token)
        count = 0
        with self._lock:
            ids = set(self._backend.list_ids())
            ids.update(self._sessions)
            for session_id in ids:
                try:
                    with self._backend.transaction():
                        count += self._erase_actor_in(
                            session_id, actor_id, replacement_token
                        )
                except SessionEpochRejected:
                    self._evict(session_id)
                    self._rejected(session_id)
                    raise
        return count

    def _erase_actor_in(
        self, session_id: str, actor_id: str, replacement_token: str
    ) -> int:
        """Scrub one session's record and cached copy; one transaction."""
        session = self._sessions.get(session_id)
        raw = self._backend.load(session_id)
        # Persisted and loaded copies can differ; scrub both without
        # saving unrelated in-memory state or normalising old documents.
        changed_ids = set()
        if raw is not None:
            activity = raw.get("activity_log", [])
            cleaned = replace_attribution(
                activity, actor_id, replacement_token, envelope="activity"
            )
            changed_ids.update(
                a.get("id", i)
                for i, (a, b) in enumerate(zip(activity, cleaned))
                if a != b
            )
            if changed_ids:
                raw["activity_log"] = cleaned
                self._check_epoch(session_id)
                try:
                    self._backend.save(raw)
                except SessionWriteConflict:
                    # Another instance wrote the record after this one cached
                    # it: the cached copy is stale, and the record just read
                    # is the one to scrub.
                    self._evict(session_id)
                    session = None
                    self._backend.save(raw)
        if session is not None:
            cleaned = replace_attribution(
                session.activity_log,
                actor_id,
                replacement_token,
                envelope="activity",
            )
            changed_ids.update(
                a.get("id", i)
                for i, (a, b) in enumerate(zip(session.activity_log, cleaned))
                if a != b
            )
            session.activity_log[:] = cleaned
        return len(changed_ids)

    def list_activity(
        self, session: Session, actor: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """Recent activity records, newest first, optionally filtered by actor."""
        records = session.activity_log
        if actor is not None:
            records = [r for r in records if r.get("actor") == actor]
        return list(reversed(records))[: max(0, limit)]

    def find_latest_undoable(
        self, session: Session, actor: str
    ) -> Optional[Dict[str, Any]]:
        """The most recent not-yet-undone, undoable record for ``actor``."""
        return _find_latest_undoable(session.activity_log, actor)

    def undo_conflict_reason(
        self, session: Session, record: Dict[str, Any]
    ) -> Optional[str]:
        """``None`` if ``record`` is still safe to undo, else a conflict reason."""
        return _undo_conflict_reason(session.state, record)
