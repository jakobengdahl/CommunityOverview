"""
File-backed append-only history for graph mutations.

History is persisted next to graph.json as a sidecar NDJSON file
(``graph.history.ndjson``) so that the current graph snapshot in graph.json
stays small while an auditable trail of every mutation is retained durably.

Each line is one self-contained JSON record derived from a mutation
:class:`~backend.core.events.models.Event`. Records are appended in
chronological order; queries return them newest-first.

This helper is intentionally database-free and safe for standalone file mode:
writes are append-only under an exclusive OS file lock plus an in-process lock,
so concurrent writers never interleave a single record.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
import tempfile
import threading
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, TYPE_CHECKING

from .actor_attribution import (
    preflight_directory,
    preflight_file,
    replace_attribution,
    validate_erasure,
)
from .storage_backends import _lock_file, _unlock_file, dumps_storable

if TYPE_CHECKING:
    from .events.models import Event


# Origins that unambiguously indicate an autonomous/agent-driven mutation.
_AI_ORIGIN_PREFIXES = ("agent:",)
_AI_ORIGIN_EXACT = ("mcp",)
_AI_ACTOR_TYPES = ("agent", "ai")

logger = logging.getLogger(__name__)

# Stand-in for "how many records the last pass kept" before any pass has run
# and there is no count cap to borrow from. A tenth of it is the resulting
# interval, so this is 256 appends' worth of grace on a sidecar whose size is
# not yet known.
_UNMEASURED_BASIS_RECORDS = 2560

# Size of the window used to walk the sidecar backwards. Large enough that a
# page of history is usually one read, small enough that memory stays flat
# however large the file grows.
_REVERSE_CHUNK_BYTES = 64 * 1024

# The fields the history views read off a snapshot rather than off the patch:
# an entity's display name, which is `name` for a node and `label` for an edge.
# Kept in a trimmed payload so a record still renders under its own name
# instead of its raw id.
_HISTORY_DISPLAY_KEYS = frozenset({"name", "label"})

# Moves on every write, so it is in every update's patch, and says nothing a
# reader of the history wants to see as a change. Kept in create and delete
# snapshots; left out of an update's patch, and so out of its projection.
_HISTORY_PATCH_SILENT_KEYS = frozenset({"revision"})

# Never durable in history, at any size. Vectors belong in the embedding
# sidecar; a copy here would put them back into every mutation record.
_HISTORY_EXCLUDED_KEYS = frozenset({"embedding"})


def _without_excluded(payload: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Drop the fields history never retains, leaving everything else."""
    if not isinstance(payload, dict):
        return payload
    if _HISTORY_EXCLUDED_KEYS.isdisjoint(payload):
        return payload
    return {k: v for k, v in payload.items() if k not in _HISTORY_EXCLUDED_KEYS}


def _project(
    payload: Optional[Dict[str, Any]], keys: frozenset
) -> Optional[Dict[str, Any]]:
    """Narrow a payload to ``keys``, preserving None (absent) as None."""
    if not isinstance(payload, dict):
        return payload
    return {k: v for k, v in payload.items() if k in keys}


def _iter_lines_reverse(f) -> Iterator[bytes]:
    """Yield a binary file's lines last-first, reading fixed-size chunks.

    The leading fragment of each chunk is held back rather than yielded: bytes
    earlier in the file may continue it. Only complete lines are ever handed
    out, so a multi-byte character split across a chunk boundary is reassembled
    before anyone tries to decode it.
    """
    f.seek(0, os.SEEK_END)
    position = f.tell()
    pending = b""

    while position > 0:
        read_size = min(_REVERSE_CHUNK_BYTES, position)
        position -= read_size
        f.seek(position)
        parts = (f.read(read_size) + pending).split(b"\n")
        pending = parts.pop(0)
        for part in reversed(parts):
            yield part

    if pending:
        yield pending


def derive_is_ai_action(
    event_origin: Optional[str],
    attribution: Optional[Any] = None,
) -> bool:
    """Return whether an event looks like an AI/agent-driven action.

    Signals, in order: an ``agent:<id>`` or ``mcp`` origin, or an attribution
    whose ``actor.actor_type`` is an agent/AI. ``attribution`` may be an
    :class:`EventAttribution` object or its dict form.
    """
    if event_origin:
        if event_origin.startswith(_AI_ORIGIN_PREFIXES):
            return True
        if event_origin in _AI_ORIGIN_EXACT:
            return True

    actor_type = ""
    if attribution is not None:
        actor = getattr(attribution, "actor", None)
        if actor is not None:
            actor_type = getattr(actor, "actor_type", "") or ""
        elif isinstance(attribution, dict):
            actor_type = (attribution.get("actor") or {}).get("actor_type", "") or ""

    return actor_type.lower() in _AI_ACTOR_TYPES


def event_to_history_record(event: "Event") -> Dict[str, Any]:
    """Flatten a mutation event into a durable, UI-friendly history record."""
    origin = event.origin
    attribution = origin.attribution if origin else None

    before = _without_excluded(event.entity.before)
    after = _without_excluded(event.entity.after)
    patch = _without_excluded(event.entity.patch)
    # Whether the event carried a patch at all, before the silent keys go: a
    # write that changed nothing but its revision leaves an empty patch, and
    # must still be projected, or its snapshots would show the revision as
    # the change.
    projected = bool(patch)
    if isinstance(patch, dict) and _HISTORY_PATCH_SILENT_KEYS.intersection(patch):
        patch = {k: v for k, v in patch.items() if k not in _HISTORY_PATCH_SILENT_KEYS}

    # An update's patch already names every field that changed, and the history
    # views read only those fields plus the display name off the snapshots. The
    # rest of a full before/after pair is bulk no reader looks at, so keep the
    # projection and drop it. Creates and deletes carry no patch and keep their
    # whole snapshot: it is the only description of what appeared or vanished.
    if projected:
        retained = frozenset(patch) | _HISTORY_DISPLAY_KEYS
        before = _project(before, retained)
        after = _project(after, retained)

    record = {
        "event_id": event.event_id,
        "event_type": event.event_type.value,
        "occurred_at": event.occurred_at.isoformat().replace("+00:00", "Z"),
        "entity_kind": event.entity.kind.value,
        "entity_id": event.entity.id,
        "entity_type": event.entity.type,
        "before": before,
        "after": after,
        "patch": patch,
        "event_origin": origin.event_origin if origin else None,
        "event_session_id": origin.event_session_id if origin else None,
        "event_correlation_id": origin.event_correlation_id if origin else None,
        "attribution": attribution.to_dict() if attribution else None,
        "is_ai_action": derive_is_ai_action(
            origin.event_origin if origin else None,
            attribution,
        ),
    }
    if origin is not None and origin.staged_by is not None:
        # A merged write: who staged it, beside the merging actor in attribution.
        record["staged_by"] = origin.staged_by
        if origin.staged_by_name:
            record["staged_by_name"] = origin.staged_by_name
    return record


# Windows refuses to rename over, or delete, a file another process holds open
# (no FILE_SHARE_DELETE), so a handle kept between appends would stall another
# process's compaction there. The directory is still created once per open.
_RELEASE_HANDLE_AFTER_APPEND = sys.platform == "win32"


class GraphHistoryStore:
    """Append-only NDJSON history sidecar for graph mutations.

    History is unbounded by default. Optional retention caps
    (``max_events`` and/or ``max_age_days``) trim the sidecar during a
    lazily-triggered compaction pass so it does not grow without bound in
    long-running standalone deployments. Compaction rewrites the file via a
    temp file + atomic rename (mirroring the graph.json save path), so a
    failure can never leave a truncated or corrupt sidecar.
    """

    def __init__(
        self,
        history_path: str | Path,
        *,
        max_events: Optional[int] = None,
        max_age_days: Optional[float] = None,
        compaction_interval: Optional[int] = None,
    ):
        self.history_path = Path(history_path)
        self._lock = threading.Lock()

        # Retention is opt-in: a cap counts only when it is a positive value.
        self.max_events = (
            max_events if (max_events is not None and max_events > 0) else None
        )
        self.max_age_days = (
            max_age_days if (max_age_days is not None and max_age_days > 0) else None
        )
        self._retention_enabled = (
            self.max_events is not None or self.max_age_days is not None
        )

        self._explicit_compaction_interval = compaction_interval
        # How many records the last pass left behind. The throttle is derived
        # from this rather than from max_events, because a pass costs whatever
        # the FILE costs - and with age-based retention alone there is no count
        # cap to derive it from, so a constant interval would put the
        # per-mutation cost back in proportion to the history.
        self._records_after_last_pass: Optional[int] = None
        self._appends_since_compaction = 0

        # Append handle kept open between records: a mutation that touches many
        # entities emits one record each, under the caller's storage lock, and
        # a mkdir plus open/close per record dominated that hold. The handle
        # is checked against the file at history_path before every append (see
        # _handle_is_current), which also covers a changed history_path.
        self._append_handle: Optional[Any] = None
        # Size the file had when our last write finished, None on a fresh
        # handle. Any other size under the lock means someone else wrote (a
        # second process, or a failed write of ours), so the tail is checked
        # for a torn line before appending (see _tail_is_torn).
        self._size_after_append: Optional[int] = None

    def close(self) -> None:
        """Release the append handle. Safe to call repeatedly; appends reopen."""
        with self._lock:
            self._close_append_handle()

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self._close_append_handle()

    def _close_append_handle(self) -> None:
        handle, self._append_handle = self._append_handle, None
        if handle is not None:
            with contextlib.suppress(OSError):
                handle.close()

    def _handle_is_current(self) -> bool:
        """True while the open handle is still the file at ``history_path``.

        Compaction (here or in another process) replaces the file by rename and
        an operator may delete it; either leaves the handle writing to an
        unlinked inode, so identity is checked before every append. One stat
        is far cheaper than the open it saves.
        """
        if self._append_handle is None:
            return False
        try:
            on_disk = os.stat(self.history_path)
            held = os.fstat(self._append_handle.fileno())
        except (OSError, ValueError):
            return False
        return (on_disk.st_dev, on_disk.st_ino) == (held.st_dev, held.st_ino)

    def _open_append_handle(self) -> Any:
        if not self._handle_is_current():
            self._close_append_handle()
            self.history_path.parent.mkdir(parents=True, exist_ok=True)
            self._append_handle = open(self.history_path, "a", encoding="utf-8")
            self._size_after_append = None
        return self._append_handle

    def _tail_is_torn(self) -> bool:
        """True when the sidecar is non-empty and does not end on a newline.

        That is what a write that failed partway (ENOSPC, EFBIG) or a crash
        mid-append leaves behind. Appending straight after it would glue the
        next record onto the fragment and lose both. Unreadable counts as torn:
        a spare newline is harmless, readers skip blank lines. Read through
        os.open rather than open() so it is not mistaken for an append handle.
        """
        try:
            fd = os.open(self.history_path, os.O_RDONLY)
            try:
                size = os.fstat(fd).st_size
                if size == 0:
                    return False
                os.lseek(fd, size - 1, os.SEEK_SET)
                return os.read(fd, 1) != b"\n"
            finally:
                os.close(fd)
        except OSError:
            return True

    @property
    def _compaction_interval(self) -> int:
        """Appends between compaction passes.

        A pass reads and rewrites the whole sidecar while holding the lock, so
        the interval has to grow with the file or the work per mutation grows
        instead. A tenth of what the last pass left on disk amortises it to about
        twenty records read per append at any size (a pass makes two forward
        passes plus the rewrite), and bounds the overshoot: between passes the
        sidecar holds what retention keeps plus at most one interval, i.e. about
        110%. A small enough basis gives an interval of 1, which trims on every
        append - cheap, because the file is then small.

        Before the first pass there is nothing measured to go on, so it falls
        back to the count cap, and to a constant when there is not one.
        """
        if self._explicit_compaction_interval is not None:
            return max(1, self._explicit_compaction_interval)

        basis = self._records_after_last_pass
        if basis is None:
            basis = (
                self.max_events
                if self.max_events is not None
                else _UNMEASURED_BASIS_RECORDS
            )
        return max(1, basis // 10)

    def append_event(self, event: "Event") -> None:
        """Persist one mutation event as a history record."""
        self.append_record(event_to_history_record(event))

    def append_record(self, record: Dict[str, Any]) -> None:
        """Append a single pre-built record as one NDJSON line."""
        line = dumps_storable(record)
        with self._lock:
            f = self._open_append_handle()
            try:
                _lock_file(f, exclusive=True)
                if not self._handle_is_current():
                    # Another process's compaction renamed over the sidecar
                    # while this one waited for the lock (or between the
                    # identity check in _open_append_handle and the lock):
                    # the held handle is an unlinked inode and a write to it
                    # would be lost. Follow the live file, once.
                    with contextlib.suppress(OSError, ValueError):
                        _unlock_file(f)
                    self._close_append_handle()
                    f = self._open_append_handle()
                    _lock_file(f, exclusive=True)
                guard = None
                try:
                    # Checked under the OS lock so another process cannot
                    # append between the check and the write.
                    unchanged = os.fstat(f.fileno()).st_size == self._size_after_append
                    prefix = "\n" if not unchanged and self._tail_is_torn() else ""
                    f.write(prefix + line + "\n")
                    f.flush()
                    self._size_after_append = os.fstat(f.fileno()).st_size
                except BaseException:
                    # Close while still locked: close() flushes whatever the
                    # failed write left in the buffer, and that late flush
                    # must not land after another writer has taken the lock.
                    # A dup keeps the lock held across the close and lets it
                    # be released explicitly: closing alone would not release
                    # it while a forked child shares the open file description.
                    # If the dup itself fails (fd limit) the lock is released by
                    # the close alone, which such a child would outlast.
                    with contextlib.suppress(OSError, ValueError):
                        guard = os.dup(f.fileno())
                    self._close_append_handle()
                    raise
                finally:
                    if guard is not None:
                        with contextlib.suppress(OSError, ValueError):
                            _unlock_file(types.SimpleNamespace(fileno=lambda: guard))
                        with contextlib.suppress(OSError):
                            os.close(guard)
                    elif not f.closed:
                        _unlock_file(f)
            except BaseException:
                # Do not reuse a handle that failed mid-write.
                self._close_append_handle()
                raise
            if _RELEASE_HANDLE_AFTER_APPEND:
                self._close_append_handle()

            if self._retention_enabled:
                self._appends_since_compaction += 1
                if self._appends_since_compaction >= self._compaction_interval:
                    # The record is already durably written above; a compaction
                    # failure is best-effort maintenance and must not surface as
                    # a failed mutation. It self-heals on the next interval.
                    try:
                        self._compact_locked()
                    except Exception:
                        logger.warning(
                            "Graph history compaction failed; retrying next interval",
                            exc_info=True,
                        )

    def compact(self) -> None:
        """Force a retention pass now. No-op when retention is disabled."""
        if not self._retention_enabled:
            return
        with self._lock:
            self._compact_locked()

    def get_recent(self, limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
        """Return recent history records, newest first."""
        with self._lock:
            with contextlib.closing(self._iter_records_reverse()) as stream:
                return self._take_page(stream, limit, offset)

    def get_entity_history(
        self,
        entity_id: str,
        kind: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """Return history for a single node or edge id, newest first.

        ``kind`` optionally restricts matches to ``"node"`` or ``"edge"`` so a
        node and an edge that happen to share an id do not collide.
        """
        with self._lock:
            with contextlib.closing(self._iter_records_reverse()) as stream:
                matches = (
                    record
                    for record in stream
                    if record.get("entity_id") == entity_id
                    and (kind is None or record.get("entity_kind") == kind)
                )
                return self._take_page(matches, limit, offset)

    def _iter_records_reverse(self) -> Iterator[Dict[str, Any]]:
        """Yield records newest-first, reading the file backwards.

        Memory stays bounded by the chunk size and by whatever the caller
        keeps, however large the sidecar is. Malformed lines are skipped, as
        on every other read path.
        """
        if not self.history_path.exists():
            return

        with open(self.history_path, "rb") as f:
            _lock_file(f, exclusive=False)
            try:
                for raw in _iter_lines_reverse(f):
                    if not raw.strip():
                        continue
                    try:
                        yield json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        continue
            finally:
                _unlock_file(f)

    @staticmethod
    def preflight(history_path: str | Path) -> bool:
        """Erasure preflight: False if absent, raise if erase_actor cannot run.

        The sidecar is only read; its replacement is renamed in beside it.
        """
        if not Path(history_path).exists():
            return False
        preflight_file(history_path)
        preflight_directory(Path(history_path).parent, replaces=[history_path])
        return True

    def erase_actor(self, actor_id: str, replacement_token: str) -> int:
        """Atomically replace attribution, streaming without loading the sidecar."""
        validate_erasure(actor_id, replacement_token)
        with self._lock:
            if not self.history_path.exists():
                return 0
            self._close_append_handle()
            temp_fd, temp_path = tempfile.mkstemp(
                suffix=".ndjson", prefix="graph_history_", dir=self.history_path.parent
            )
            count = 0
            try:
                with os.fdopen(temp_fd, "wb") as out:
                    with open(self.history_path, "rb") as source:
                        _lock_file(source, exclusive=True)
                        try:
                            for raw in source:
                                if not raw.strip():
                                    out.write(raw)
                                    continue
                                # Fail closed on damaged records: never report success
                                # while leaving unreadable attribution behind.
                                record = json.loads(raw)
                                changed = replace_attribution(
                                    record, actor_id, replacement_token
                                )
                                if changed != record:
                                    out.write(
                                        (dumps_storable(changed) + "\n").encode("utf-8")
                                    )
                                    count += 1
                                else:
                                    out.write(raw)
                            out.flush()
                            os.fsync(out.fileno())
                        finally:
                            _unlock_file(source)
                if count:
                    os.replace(temp_path, self.history_path)
            finally:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)
            return count

    def _compact_locked(self) -> None:
        """Trim the sidecar to the retention policy. Caller holds ``self._lock``.

        Two streaming passes rather than one in-memory list: the first counts
        what survives the age filter, the second copies the tail of that
        through to a temp file. Loading every record to trim them would put the
        whole sidecar in memory at exactly the moment it has grown large enough
        to need trimming. Every record on disk is considered, including any
        that arrived since the last pass, so nothing is lost across trims. The
        rewrite is atomic (temp file + rename), so a failure leaves the
        existing sidecar untouched rather than truncated.
        """
        self._appends_since_compaction = 0
        if not self.history_path.exists():
            return

        # The rewrite renames over the sidecar; a held handle would keep
        # pointing at the old file (and blocks the rename on Windows).
        self._close_append_handle()

        cutoff = None
        if self.max_age_days is not None:
            cutoff = datetime.now(timezone.utc) - timedelta(days=self.max_age_days)

        lines_on_disk = 0
        total = 0
        surviving = 0
        for raw in self._iter_raw_lines():
            lines_on_disk += 1
            try:
                record = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            total += 1
            if cutoff is None or self._within_age(record, cutoff):
                surviving += 1

        skip = 0
        if self.max_events is not None and surviving > self.max_events:
            skip = surviving - self.max_events

        if skip == 0 and surviving == total:
            # Nothing to drop. The next pass still has to read every line that
            # is there, including any unparseable ones this pass counted but
            # would not have kept - so the basis is the file, not the records.
            self._records_after_last_pass = lines_on_disk
            return

        self._rewrite_streaming(cutoff, skip)

        # Only now is this true of the file. Recorded before the rewrite it is
        # a claim about a write that may not have happened: a rewrite that
        # keeps failing (ENOSPC, EROFS, EACCES, EXDEV) would leave the throttle
        # sized from a file that never existed, collapsing the interval to 1 and
        # running a full compaction on every single mutation.
        self._records_after_last_pass = surviving - skip

    def _iter_raw_lines(self) -> Iterator[bytes]:
        """Yield every non-blank line as bytes, malformed ones included.

        The count pass needs to see the lines a rewrite would drop: they are
        still bytes the next pass has to read, so they belong in the number the
        throttle is sized from.
        """
        if not self.history_path.exists():
            return

        with open(self.history_path, "rb") as f:
            _lock_file(f, exclusive=False)
            try:
                for raw in f:
                    stripped = raw.strip()
                    if stripped:
                        yield stripped
            finally:
                _unlock_file(f)

    def _iter_lines_forward(self) -> Iterator[tuple]:
        """Yield ``(raw_line, record)`` oldest-first, skipping malformed lines.

        Read as bytes and decoded per line: a line torn mid-character — what a
        crash during an append leaves behind — would otherwise raise
        UnicodeDecodeError out of compaction, where append_record swallows it
        and retries every interval, silently disabling retention for good.
        """
        for raw in self._iter_raw_lines():
            try:
                line = raw.decode("utf-8")
                yield line, json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue

    def _rewrite_streaming(self, cutoff: Optional[datetime], skip: int) -> None:
        """Copy the records retention keeps into a fresh sidecar, atomically.

        The line read from disk is written back as-is rather than being
        re-serialised from the parsed record, so a trim cannot quietly alter a
        record it is only supposed to keep or drop. (The text is decoded and
        re-encoded as UTF-8 on the way through, which round-trips losslessly
        for every line that survived the decode; only the line terminator is
        normalised.)
        """
        self.history_path.parent.mkdir(parents=True, exist_ok=True)
        temp_fd, temp_path = tempfile.mkstemp(
            suffix=".ndjson",
            prefix="graph_history_",
            # Same directory as the sidecar, not TMPDIR: os.rename below is
            # only atomic within a filesystem, and the graph directory is a
            # mounted volume while TMPDIR is the container's own disk. Across
            # them rename raises EXDEV, append_record swallows it, and
            # retention stops running for good.
            dir=self.history_path.parent,
        )
        try:
            with os.fdopen(temp_fd, "w", encoding="utf-8") as out:
                _lock_file(out, exclusive=True)
                try:
                    skipped = 0
                    for raw, record in self._iter_lines_forward():
                        if cutoff is not None and not self._within_age(record, cutoff):
                            continue
                        if skipped < skip:
                            skipped += 1
                            continue
                        out.write(raw + "\n")
                    out.flush()
                    os.fsync(out.fileno())
                finally:
                    _unlock_file(out)

            if sys.platform == "win32" and self.history_path.exists():
                os.replace(temp_path, self.history_path)
            else:
                os.rename(temp_path, self.history_path)
        except Exception:
            if os.path.exists(temp_path):
                os.unlink(temp_path)
            raise

    @staticmethod
    def _within_age(record: Dict[str, Any], cutoff: datetime) -> bool:
        raw = record.get("occurred_at")
        if not isinstance(raw, str):
            return True
        try:
            ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return True
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return ts >= cutoff

    @staticmethod
    def _take_page(
        records: Iterator[Dict[str, Any]], limit: int, offset: int
    ) -> List[Dict[str, Any]]:
        """Consume just enough of a newest-first stream to answer one page.

        Stopping at offset+limit is what keeps a query's cost proportional to
        the page rather than to the history.
        """
        if offset < 0:
            offset = 0
        if limit < 0:
            limit = 0
        if limit == 0:
            return []

        page: List[Dict[str, Any]] = []
        for index, record in enumerate(records):
            if index < offset:
                continue
            page.append(record)
            if len(page) >= limit:
                break
        return page
