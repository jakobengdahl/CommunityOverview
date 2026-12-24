"""
Orchestration for shared sessions: the op protocol, conflict rules and catch-up.

``SessionManager`` ties the persistent ``SessionStore`` to the ephemeral
``session_hub`` (event bus + presence + selection claims + edit leases). It is
the single entry point used by the REST/SSE endpoints and by MCP pushes:

* ``apply_ops`` — validates a batch, applies each op under a per-session lock in
  arrival order (server-ordered last-write-wins, no CRDT — design D2), assigns a
  monotonic ``seq`` to each state op, persists once per batch, and broadcasts
  every applied op to all subscribers including the originator. It also rejects
  (``LeaseConflict``) a batch op that would mutate an annotation another client
  currently holds a live *edit lease* on — one of three gated browser write
  paths, alongside ``undo_last_action`` and the image-ingest endpoint;
  see ``LeaseConflict`` for the full picture and for what stays out of scope.
  It also handles edit-lease acquisition/renewal/release itself
  (``edit_lease_acquired``/``edit_lease_released``) — see ``LEASE_OPS``.
* selection claims (``selection_claimed`` / ``selection_released``) are handled
  inline but stay ephemeral — broadcast, never persisted, never sequenced, and
  (since ``dec-mcp-agent-ops-vs-annotation-claimmap``) purely a cosmetic "who
  has this selected" presence marker — they never gate a write. Edit leases
  (``LEASE_OPS``) are the ones that do.
* ``connect`` / ``disconnect`` manage presence and release a departing client's
  claims and leases.
* ``catch_up`` returns either the missed ops (from the store ring buffer) or a
  full-state snapshot when the ring cannot prove continuity.
* a per-client token bucket bounds op throughput (429 on exhaustion).
* ``summon_viewport`` broadcasts a ``viewport_summoned`` event asking every
  connected client to frame a model-space region. Like claims it is ephemeral —
  never persisted, sequenced or replayed — so it moves only the clients
  connected when it is sent.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import functools
import json
import logging
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from .image_ingest import (
    DEFAULT_MAX_OPTIMIZED_IMAGE_BYTES,
    DEFAULT_MAX_SESSION_DOCUMENT_BYTES,
    DEFAULT_MAX_SESSION_IMAGE_BYTES,
    data_url_byte_length,
)
from .session_annotations import (
    IMAGE_TYPE,
    annotation_type_of,
    group_member_origins,
    image_annotation_error,
    is_embedded_image_url,
    reference_annotation_error,
    sanitize_saved_view_metadata,
    _validate_generic_content,
)
from .session_routing import (
    READ,
    WRITE,
    LocalSessionRouter,
    SessionAccess,
    SessionCall,
    SessionRouter,
    current_caller,
    dispatch,
    dispatch_async,
    execute,
    execute_async,
    local_callback,
    routed,
)
from .session_hub import (
    ClaimMap,
    InProcessEventBus,
    LeaseMap,
    PresenceRegistry,
    SessionEventBus,
    Subscription,
)
from .session_store import (
    MAX_SESSION_DESCRIPTION_CHARS,
    SERVER_ONLY_OPS,
    STATE_OPS,
    AppearanceVersionRequired,
    OpError,
    Session,
    SessionEpochRejected,
    SessionRetired,
    SessionLimitReached as SessionLimitReached,
    SessionStore,
    _empty_state,
    _now_iso,
    _validate_annotation,
    is_valid_session_id,
)
from .write_modes import (
    WRITE_MODE_DIRECT,
    WRITE_MODE_IRREVERSIBLE,
    WRITE_MODE_STAGED,
    WriteModeRefused,
    WriteModes,
    check_write_mode,
)
from . import layer_store

logger = logging.getLogger(__name__)

# How often opening a session may rewrite its opened_at: the cleanup clock is
# hours long, so a finer mark buys nothing and costs a write per open.
OPENED_MARK_INTERVAL_SECONDS = 300

_deferred_staging = contextvars.ContextVar("deferred_staging", default=None)
# The pushing request's continuation, in a one-slot list a push executing
# here takes it from.
_on_published = contextvars.ContextVar("push_on_published", default=None)
# What a push accepted for later publication returns. One from another
# instance that follows it gets ``_PUSH_QUEUED:<ticket>`` instead, which the
# routed ``push_published`` resolves once the push publishes or fails.
_PUSH_QUEUED = "queued"
# Tickets kept for followers that never ask, oldest dropped first.
_MAX_PUSH_FOLLOWS = 1024


class _PushFollow:
    """The publish of a push queued here that another instance follows: the
    queued push's continuation, settled ``False`` once nothing still holding
    it can publish it."""

    def __init__(self) -> None:
        self.published: Optional[bool] = None
        self.holders = 0
        self.settled = asyncio.Event()

    def __call__(self) -> None:
        self._settle(True)

    def _settle(self, published: bool) -> None:
        if self.published is None:
            self.published = published
            self.settled.set()


def _hold(on_published: Optional[Callable[[], None]]) -> None:
    if isinstance(on_published, _PushFollow):
        on_published.holders += 1


def _release(on_published: Optional[Callable[[], None]]) -> None:
    if isinstance(on_published, _PushFollow):
        on_published.holders -= 1
        if on_published.holders <= 0:
            on_published._settle(False)


# AnnotationFieldConflict is raised by SessionStore.apply_state_op and
# propagates through this module's write paths unchanged; callers import it
# straight from session_store (`from backend.core.session_store import
# AnnotationFieldConflict, OpError`), matching how OpError itself is already
# imported there rather than re-exported here.

CLAIM_OPS = {"selection_claimed", "selection_released"}
# Edit-lease acquisition/release — task-annotation-exclusive-edit-leases. Kept
# distinct from CLAIM_OPS: claim ops are LWW and never fail, while an acquire
# here can be (partially) denied, so apply_ops handles the two differently
# (see the LEASE_OPS branch there for how a denial is reported without
# aborting the rest of the batch).
LEASE_OPS = {"edit_lease_acquired", "edit_lease_released"}

# Ops carry node **references** + layout + annotations, never node copies, so
# these bounds are generous for the real op cadence (drag-end, D9): a single
# `layout_applied` op collapses a bulk re-layout, and normal editing produces a
# few ops/second. The token bucket (200 burst, 100/s refill) absorbs a big
# multi-select layout while a runaway client is throttled to 429 + backoff; the
# byte cap (§3.9) bounds a single oversized batch (e.g. a `layout_applied` with
# tens of thousands of positions) independently of the op *count* cap.
_DEFAULT_MAX_OPS_PER_BATCH = 500
_DEFAULT_MAX_SESSIONS = 10_000
_DEFAULT_BUCKET_CAPACITY = 200.0
_DEFAULT_BUCKET_REFILL_PER_SEC = 100.0
_DEFAULT_MAX_OP_BATCH_BYTES = 256 * 1024

# The session-lookup endpoints (GET /api/sessions/{id} and the SSE stream
# handshake) bypass Basic Auth and are guarded only by the session id, whose
# DDDD-DDDD shape is a 10^8 space (~26.6 bits — below credential strength). A
# per-source token bucket bounds guess throughput so brute-forcing that space is
# infeasible, while normal open/reconnect traffic (a few lookups per session)
# stays well under budget. 60 burst + 2/s sustained caps an attacker at ~2
# guesses/second, turning a full enumeration into years of effort.
_DEFAULT_LOOKUP_BUCKET_CAPACITY = 60.0
_DEFAULT_LOOKUP_REFILL_PER_SEC = 2.0

# Human image ingest is keyed by request source, not by the browser-declared
# op client id. Keep its default ceiling with the other source-keyed guard
# instead of granting a second full high-frequency op lane.
_DEFAULT_IMAGE_BUCKET_CAPACITY = _DEFAULT_LOOKUP_BUCKET_CAPACITY
_DEFAULT_IMAGE_BUCKET_REFILL_PER_SEC = _DEFAULT_LOOKUP_REFILL_PER_SEC

# Stable marker distinct from any real browser `graph_client_id`, used only for
# the *broadcast* attribution of an undo's replayed inverse op — see
# `_HUMAN_IMAGE_INGEST_CLIENT_ID` in rest_api.py for the identical trap this
# mirrors. `undo_last_action` replays the inverse op under the requesting
# actor's own `client_id` for every check leading up to the replay (rate
# limit, claim conflict, `find_latest_undoable`'s actor scoping); if that same
# real `client_id` were also used to attribute the op handed to
# `_apply_op_sync`, the undoing browser's own SSE subscription would receive
# an op carrying its own client_id, and sessionSyncClient.js's "echo of our
# own op" check (the same one genuine self-authored echoes correctly rely on)
# would drop it before it ever reached the canvas — even though the undo
# genuinely changed server-side state and every *other* client sees it. A
# distinct marker for this one attribution is required, not optional.
_UNDO_REPLAY_CLIENT_ID = "undo-replay"
# Actors whose entries any session participant may undo by activity id: the
# assistant writes for whoever asked it, so its changes are the user's to undo.
ASSISTANT_ACTORS = frozenset({"mcp-agent"})
_STREAM_WITHHELD = frozenset({"base", "staged_by", "staged_by_name"})


class SessionServiceBound(RuntimeError):
    """A second service tried to bind a manager another service is bound to."""


class SessionNotFound(Exception):
    pass


class SessionSeqConflict(Exception):
    """``expected_session_seq`` on a graph write did not hold (§9.2:
    ``session_seq_conflict``). Another participant staged in the session
    since the caller read it."""

    code = "session_seq_conflict"

    def __init__(self, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"expected session sequence {expected}, but the session is at {actual}"
        )


# The client id a staged graph change is fanned out under. Distinct from any
# browser's, so no participant drops it as the echo of its own op.
GRAPH_STAGING_CLIENT_ID = "graph-staging"


class RateLimited(Exception):
    pass


class OpBatchTooLarge(Exception):
    pass


class AnnotationNotFound(Exception):
    """No annotation with the given id exists in this session (or it was just deleted)."""

    def __init__(self, annotation_id: str) -> None:
        super().__init__(f"annotation not found: {annotation_id!r}")
        self.annotation_id = annotation_id


class AnnotationRecentlyDeleted(Exception):
    """A create used an id another collaborator deleted moments ago.

    Mirrors the D-table rule in ``SessionStore.apply_state_op``: a create-op
    retry for an id still in the session's short deleted-ids memory must not
    resurrect it, so the write is refused rather than silently reviving stale
    state a collaborator just removed.
    """

    def __init__(self, annotation_id: Optional[str]) -> None:
        super().__init__(f"annotation was recently deleted: {annotation_id!r}")
        self.annotation_id = annotation_id


class ImageBudgetExceeded(OpBatchTooLarge):
    """Embedding this image would exceed a configured image/document byte budget.

    Raised before the write is attempted, so a rejected image never touches
    the store. A subclass of ``OpBatchTooLarge`` (not a sibling) so every
    existing caller that already catches ``OpBatchTooLarge`` to mean "this
    write was too big, tell the caller `too_large`" — the REST ops endpoint,
    ``duplicate_annotation`` — keeps doing the right thing for an embedded
    image without change; a caller that wants the more specific budget
    message can catch ``ImageBudgetExceeded`` first. See
    ``_check_image_budgets`` for the shared enforcement every path that can
    persist an already-embedded image (create, duplicate, a raw ops-batch
    write) now routes through, instead of each guarding a different cap
    (``smallfix-duplicate-image-annotation-op-cap``,
    ``smallfix-embedded-image-over-op-batch-cap-immovable``).
    """


class NoUndoableAction(Exception):
    """The requesting actor has no undoable activity in this session."""

    def __init__(self, actor: str) -> None:
        super().__init__(f"no undoable action for actor {actor!r}")
        self.actor = actor


class UndoConflict(Exception):
    """The actor's latest undoable action can no longer be safely reverted.

    Raised when the state it touched has changed since it was recorded (by
    the same actor or another collaborator) — replaying the stored inverse op
    would silently clobber that later change.
    """

    def __init__(self, activity_id: str, reason: str) -> None:
        super().__init__(f"undo conflict for activity {activity_id!r}: {reason}")
        self.activity_id = activity_id
        self.reason = reason


class LayoutBusy(Exception):
    """A concurrent op batch holds the session lock; a layout write should retry.

    ``apply_layout`` refuses rather than assigning a seq an in-flight ``apply_ops``
    batch has not broadcast yet — broadcasting a higher seq first would make
    seq-gating clients drop the batch's lower-seq ops permanently.
    """


class RevisionConflict(Exception):
    """The caller's ``expected_revision`` no longer matches the session seq."""

    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(f"expected revision {expected}, session is at {actual}")
        self.expected = expected
        self.actual = actual


class CaptureRefused(Exception):
    """A saved-view capture refused before anything was published; ``code``
    is its stable error code (``staged_changes``, ``invalid_presentation``)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# The presentation a saved-view capture keeps. Everything else in the state
# (appearance receipts and other bookkeeping) starts empty.
_CAPTURED_STATE = (
    "node_refs",
    "annotations",
    "positions",
    "hidden_node_ids",
    "hidden_edge_ids",
    "dimmed_node_ids",
    "dimmed_edge_ids",
    "edge_intensity",
    "shape_overrides",
    "type_shapes",
    "shape_revisions",
)


class LeaseConflict(Exception):
    """A browser write tried to mutate an annotation another client currently
    holds a live edit lease on (first-actual-editor-wins —
    ``dec-mcp-agent-ops-vs-annotation-claimmap``,
    ``task-annotation-exclusive-edit-leases``).

    Raised from the ``SessionManager`` paths that check live leases: the
    ``apply_ops`` batch (the REST ``/ops`` endpoint — this also covers a
    denied ``edit_lease_acquired`` attempt targeting an id another client
    already holds, reported in that op's own ``denied`` result rather than by
    raising, since an acquire denial must not abort the rest of the batch),
    ``undo_last_action`` (``/undo``), which replays a stored inverse op and
    is reachable from the browser only — no MCP tool calls it — and, since
    ``task-mcp-annotation-human-edit-guard``, every synchronous MCP write
    method whose op targets an annotation directly: ``upsert_annotation``,
    ``upsert_image_annotation``, ``update_annotation``, ``delete_annotation``
    and ``set_group_members`` (all keyed to the shared ``mcp-agent`` client
    id — see ``mcp_tools.py``). Each of those five checks
    ``self.leases.snapshot(session_id)`` against ``_claimed_annotation_target``
    of the op it is about to hand to ``_apply_op_sync`` — the same pattern
    ``undo_last_action`` uses — immediately before that call and after every
    other precondition (revision check, existence check, budget check), so a
    conflict is raised before anything is mutated and closes the same
    preflight-vs-mutation race the image-ingest endpoint's own pre-check
    (below) does not fully close on its own. None of the five ever calls
    ``self.leases.acquire`` — an MCP write only ever checks against a lease,
    it never takes, renews or releases one; agents do not hold edit leases in
    v1 (``dec-mcp-agent-ops-vs-annotation-claimmap``). This is a
    collaboration-courtesy refusal, not an authorization or identity
    mechanism: ``client_id`` is caller-supplied and unauthenticated, so
    ``held_by`` names who currently holds the lease, not a verified identity.
    A fourth, purely-browser write path is gated too without raising this
    class as its check's own outcome: the image-ingest endpoint
    (``POST /sessions/{id}/annotations/image``) replaces an annotation
    directly rather than through ``apply_ops``, so it checks the same lease
    snapshot itself *before* the (awaited) fetch/optimize step as a
    fail-fast UX nicety and only borrows this class to format that 409's
    detail — the authoritative check is the one inside
    ``upsert_image_annotation`` itself, below, which both the REST endpoint
    and the MCP ``create_image_annotation`` tool ultimately call.
    ``apply_layout``, ``add_node_refs``, ``rename_session_sync`` and
    ``delete_session_sync`` stay unguarded: none of their ops
    (``layout_applied``/``nodes_added``/``session_renamed``, or no op at all)
    can mutate an annotation, so ``_claimed_annotation_target`` always
    reports no target for them — out of scope by construction, not merely
    unaddressed. ``remove_node_refs`` stays unguarded too, though its
    ``nodes_removed`` op does prune the removed ids from group annotations'
    ``member_node_ids``: that is a side effect of the node leaving the canvas,
    not an edit of the group, and it is the same op the browser sends through
    ``apply_ops`` without a lease check.
    """

    def __init__(self, annotation_id: str, held_by: str) -> None:
        super().__init__(
            f"annotation {annotation_id!r} is being edited by another client "
            f"({held_by!r}); wait for the lease to release or expire before "
            "editing it"
        )
        self.annotation_id = annotation_id
        self.held_by = held_by


_DEFAULT_BUCKET_IDLE_TTL = 3600.0  # evict a key after 1 h of silence
_DEFAULT_BUCKET_SWEEP_INTERVAL = 300.0  # run the eviction sweep at most every 5 min


class _TokenBucket:
    """Per-client token bucket bounding ops/second.

    Idle entries (no consume() call for ``idle_ttl`` seconds) are evicted in a
    periodic sweep so the internal dicts don't grow without bound under rotating
    client keys (e.g. the per-IP lookup bucket).
    """

    def __init__(
        self,
        capacity: float,
        refill_per_sec: float,
        *,
        time_fn=time.monotonic,
        idle_ttl: float = _DEFAULT_BUCKET_IDLE_TTL,
        sweep_interval: float = _DEFAULT_BUCKET_SWEEP_INTERVAL,
    ) -> None:
        self._capacity = capacity
        self._refill = refill_per_sec
        self._time = time_fn
        self._tokens: Dict[str, float] = {}
        self._last: Dict[str, float] = {}
        self._idle_ttl = idle_ttl
        self._sweep_interval = sweep_interval
        self._last_sweep: float = 0.0

    @property
    def capacity(self) -> float:
        return self._capacity

    def consume(self, client_id: str, amount: float, reserve: float = 0.0) -> bool:
        """Take ``amount`` tokens if at least ``reserve`` would remain."""
        now = self._time()
        if now - self._last_sweep >= self._sweep_interval:
            self._evict(now)
        tokens = self._tokens.get(client_id, self._capacity)
        last = self._last.get(client_id, now)
        tokens = min(self._capacity, tokens + (now - last) * self._refill)
        self._last[client_id] = now
        if tokens < amount + reserve:
            self._tokens[client_id] = tokens
            return False
        self._tokens[client_id] = tokens - amount
        return True

    def _evict(self, now: float) -> None:
        cutoff = now - self._idle_ttl
        stale = [k for k, t in self._last.items() if t < cutoff]
        for k in stale:
            del self._tokens[k]
            del self._last[k]
        self._last_sweep = now


def _detached_snapshot(session: Session) -> Dict[str, Any]:
    """``session.to_dict()`` detached from live session objects, for a worker.

    Everything is deep-copied except the activity log, which gets one shallow
    copy per record: a record's nested values are deep copies taken when it
    was built and never edited afterwards, and only ``undo_last_action`` sets
    its top-level ``undone`` flags. That keeps the copy at the default
    500-record cap in microseconds rather than tens of milliseconds.
    """
    snapshot = copy.deepcopy({**session.to_dict(), "activity_log": []})
    snapshot["activity_log"] = [dict(record) for record in session.activity_log]
    return snapshot


def _restore_deleted_ids(session: Session, saved: List[str]) -> None:
    """Put back the store's "recently deleted" ids after a rollback: a
    delete appends to them, an undone delete removes from them, and neither
    is part of the persisted document the other rollback copies cover."""
    session._deleted_annotation_ids.clear()
    session._deleted_annotation_ids.extend(saved)


_ABSENT = object()


def _document_bytes(snapshot: Dict[str, Any], session: Session) -> int:
    """``len(json.dumps(snapshot))`` for a ``_detached_snapshot`` of ``session``,
    taken with no await in between.

    Re-encoding the whole activity log on every batch was most of apply_ops'
    event-loop time at the default 500-record cap. A record is never edited
    after it is built except for its top-level ``undone``/``undone_at`` flags
    (the same invariant ``_detached_snapshot`` relies on), so each record's
    encoded length is cached against the record object and those two values.
    The sum is exact, not an estimate: with the default separators a
    non-empty list encodes as ``[`` + items joined by ``", "`` + ``]``.
    """
    log = session.activity_log
    total = len(json.dumps({**snapshot, "activity_log": []}))
    if not log:
        session._activity_record_bytes = {}
        return total
    cached = session._activity_record_bytes
    fresh: Dict[int, Any] = {}
    total += 2 * (len(log) - 1)
    for record in log:
        # A missing key and None, or False and 0, encode differently: hence
        # the sentinel and the identity check (undone_at is a str or None).
        undone = record.get("undone", _ABSENT)
        undone_at = record.get("undone_at", _ABSENT)
        hit = cached.get(id(record))
        if (
            hit is not None
            and hit[0] is record
            and hit[1] is undone
            and hit[2] == undone_at
        ):
            size = hit[3]
        else:
            size = len(json.dumps(record))
        # Holding the record keeps its id from being reused while cached.
        fresh[id(record)] = (record, undone, undone_at, size)
        total += size
    session._activity_record_bytes = fresh
    return total


def _pushed_view(result: Dict[str, Any]) -> Dict[str, Any]:
    """The layout a pushed result carries, as a ``nodes_replaced`` view.

    Passed through unfiltered, so the store validates it exactly as it does a
    browser's replace and refuses the whole load when any part is malformed.
    Only a result in the session's annotation format (``annotation_document``)
    replaces the annotations; a legacy-only view leaves them as they are.
    """
    view = {
        key: result[key]
        for key in ("positions", "hidden_node_ids")
        if result.get(key) is not None
    }
    document = result.get("annotation_document")
    if isinstance(document, dict):
        document = document.get("annotations")
    if document is not None:
        view["annotations"] = document
    return view


def _claimed_annotation_target(op: Dict[str, Any], session: Session) -> Optional[str]:
    """Return the id of the *existing* annotation ``op`` would mutate, if any.

    Used to check an op against the live edit-lease snapshot before applying
    it — a batch op in ``apply_ops``, the stored inverse op
    ``undo_last_action`` is about to replay, or the op one of the synchronous
    MCP write methods (``upsert_annotation``/``upsert_image_annotation``/
    ``update_annotation``/``delete_annotation``/``set_group_members``) is
    about to hand to ``_apply_op_sync``. Only ``annotation_updated``/
    ``annotation_deleted``/``group_membership_changed`` always target an
    existing annotation; ``annotation_created`` targets one only when its id
    already exists in the session (the upsert-as-replace case) — a genuinely
    new id has no prior lease to protect. Every other state op type (node/
    edge/layout/rename ops) is out of scope for this check — see
    ``LeaseConflict``'s docstring for why annotations only, for now.
    """
    op_type = op.get("op")
    if op_type == "annotation_updated":
        annotation = op.get("annotation")
        ann_id = annotation.get("id") if isinstance(annotation, dict) else None
    elif op_type == "annotation_deleted":
        ann_id = op.get("annotation_id") or op.get("id")
    elif op_type == "annotation_created":
        annotation = op.get("annotation")
        ann_id = annotation.get("id") if isinstance(annotation, dict) else None
    elif op_type == "group_membership_changed":
        # The group annotation itself is the thing being mutated (its
        # `member_node_ids`), not the member nodes it references — a live
        # lease on the group protects this the same way one on a note
        # protects `annotation_updated` against it.
        ann_id = op.get("group_id")
    else:
        return None
    if not isinstance(ann_id, str):
        return None
    exists = any(a.get("id") == ann_id for a in session.state.get("annotations", []))
    return ann_id if exists else None


def _image_annotation_bytes(annotation: Dict[str, Any]) -> int:
    """Decoded byte size of an `image` annotation's embedded data URI, else 0."""
    if annotation.get("type") != "image":
        return 0
    image = annotation.get("image")
    if not isinstance(image, dict):
        return 0
    return data_url_byte_length(image.get("url"))


def _session_image_bytes(
    session: "Session", *, exclude_id: Optional[str] = None
) -> int:
    """Total embedded-image bytes across a session's annotations.

    ``exclude_id`` omits one annotation (the one about to be replaced) so a
    same-id upsert is budgeted against the *replacement*, not double-counted
    against both the old and new copy.
    """
    total = 0
    for annotation in session.state.get("annotations", []):
        if exclude_id is not None and annotation.get("id") == exclude_id:
            continue
        total += _image_annotation_bytes(annotation)
    return total


def _annotation_embedded_image_bytes(annotation: Any) -> int:
    """Decoded bytes of a *validated-shape* embedded image *annotation*
    carries, else 0.

    Gated on the exact ``is_embedded_image_url`` prefix — stricter than
    ``_image_annotation_bytes``'s ";base64," sniff — so only a payload the
    server itself could have produced (server-side ingest's own optimized
    content type) is routed through the larger image budgets
    (``_check_image_budgets``) instead of the flat op-batch cap. A
    same-shaped but forged payload (e.g. a raw ``apply_ops`` call carrying an
    ``image`` type with an arbitrary ";base64," string) still falls under the
    flat cap and is rejected there, before the store's own image-shape
    validation (``session_annotations.image_annotation_error``) ever runs.
    """
    if not isinstance(annotation, dict) or annotation_type_of(annotation) != IMAGE_TYPE:
        return 0
    image = annotation.get("image")
    if not isinstance(image, dict):
        return 0
    url = image.get("url")
    if not is_embedded_image_url(url):
        return 0
    return data_url_byte_length(url)


def _check_op_image_sizes(op: Dict[str, Any]) -> int:
    """Raise ``ImageBudgetExceeded`` if an embedded image *op* carries is over
    the per-image limit; else return the JSON length of their data URLs.

    ``annotation_created``/``annotation_updated`` carry one annotation and
    ``nodes_replaced`` a loaded view's whole list, so a view load is held to
    the per-image limit whether a browser batch or a push applies it.
    """
    if op.get("op") in ("annotation_created", "annotation_updated"):
        annotations = [op.get("annotation")]
    elif op.get("op") == "nodes_replaced" and isinstance(op.get("annotations"), list):
        annotations = op["annotations"]
    else:
        return 0
    url_bytes = 0
    for annotation in annotations:
        image_bytes = _annotation_embedded_image_bytes(annotation)
        if not image_bytes:
            continue
        if image_bytes > DEFAULT_MAX_OPTIMIZED_IMAGE_BYTES:
            raise ImageBudgetExceeded(
                f"embedded image is {image_bytes} bytes, exceeding "
                f"the {DEFAULT_MAX_OPTIMIZED_IMAGE_BYTES}-byte "
                "per-image limit"
            )
        url_bytes += len(json.dumps(annotation["image"]["url"]))
    return url_bytes


def _check_image_budgets(
    session: "Session",
    *,
    annotation_id: Optional[str],
    existing: Optional[Dict[str, Any]],
    new_annotation: Dict[str, Any],
    image_bytes: int,
    max_session_image_bytes: int,
    max_session_document_bytes: int,
    max_optimized_image_bytes: int = DEFAULT_MAX_OPTIMIZED_IMAGE_BYTES,
) -> None:
    """Raise ``ImageBudgetExceeded`` if persisting *new_annotation* (whose
    embedded image is *image_bytes* decoded bytes) here would exceed the
    per-image, per-session or per-document budget.

    Shared by every path that can persist an already-embedded image payload
    — dedicated ingest (``upsert_image_annotation``), the generic create/
    duplicate path (``upsert_annotation``), and a raw ops-batch write
    (``apply_ops``) — so all three enforce the one regime instead of each
    guarding a different, uncoordinated cap.

    The per-image check is redundant for ``upsert_image_annotation`` (its
    caller already downsized the image with ``image_ingest.optimize_image``
    before calling in), but not for the other two paths: neither goes
    through the optimizer, so without this check here a caller could submit
    an oversized but correctly-prefixed payload directly and have it
    budgeted as if it were a validated single image.
    """
    if image_bytes > max_optimized_image_bytes:
        raise ImageBudgetExceeded(
            f"embedded image is {image_bytes} bytes, exceeding the "
            f"{max_optimized_image_bytes}-byte per-image limit"
        )
    other_image_bytes = _session_image_bytes(session, exclude_id=annotation_id)
    if other_image_bytes + image_bytes > max_session_image_bytes:
        raise ImageBudgetExceeded(
            f"embedding this image would bring the session's total "
            f"embedded image data to {other_image_bytes + image_bytes} "
            f"bytes, over the {max_session_image_bytes}-byte session limit"
        )
    current_doc_bytes = len(json.dumps(session.to_dict()))
    existing_bytes = len(json.dumps(existing)) if existing is not None else 0
    new_annotation_bytes = len(json.dumps(new_annotation))
    projected_doc_bytes = current_doc_bytes - existing_bytes + new_annotation_bytes
    if projected_doc_bytes > max_session_document_bytes:
        raise ImageBudgetExceeded(
            f"embedding this image would bring the session document to "
            f"{projected_doc_bytes} bytes, over the "
            f"{max_session_document_bytes}-byte document limit"
        )


def _check_session_totals(
    session: "Session",
    snapshot: Dict[str, Any],
    *,
    max_session_image_bytes: int,
    max_session_document_bytes: int,
) -> None:
    """Raise ``ImageBudgetExceeded`` if the session, with its ops already
    applied in memory (``snapshot`` from ``_detached_snapshot``), is over the
    session image or document budget.

    Shared by a browser batch (``apply_ops``) and a pushed result's membership
    op, so the same view load is admitted or refused on both paths; both
    check each image against the per-image limit first
    (``_check_op_image_sizes``).
    """
    total_image_bytes = _session_image_bytes(session)
    if total_image_bytes > max_session_image_bytes:
        raise ImageBudgetExceeded(
            f"this batch would bring the session's total "
            f"embedded image data to {total_image_bytes} "
            f"bytes, over the {max_session_image_bytes}-byte "
            "session limit"
        )
    total_doc_bytes = _document_bytes(snapshot, session)
    if total_doc_bytes > max_session_document_bytes:
        raise ImageBudgetExceeded(
            f"this batch would bring the session document to "
            f"{total_doc_bytes} bytes, over the "
            f"{max_session_document_bytes}-byte document limit"
        )


# Push actions whose nodes a browser renders as the whole view, and those it
# merges into the view (``update_in_visualization`` appends unknown nodes).
_REPLACING_ACTIONS = frozenset(
    {"load_visualization", "replace_visualization", "clear_visualization"}
)
_ADDITIVE_ACTIONS = frozenset({"add_to_visualization", "update_in_visualization"})
# Activity actor for an auto-add agent's pushes: the prefix plus its agent id.
AUTO_ADD_ACTOR_PREFIX = "auto-add-agent:"


def _refresh_annotation_ids(
    state: Dict[str, Any], *, relink: bool = True
) -> Dict[str, str]:
    """Give every annotation a fresh id; returns source id to fresh id.
    ``relink=False`` leaves references to annotations for the caller."""
    ids = {a["id"]: str(uuid.uuid4()) for a in state["annotations"]}

    # Untyped attachments and the canvas's startAnchor/endAnchor snaps are
    # resolved by id alone, so any reference naming a copied annotation
    # follows it; a node-typed one keeps the shared node id.
    def remap_attachment(value):
        if isinstance(value, dict):
            if value.get("target_type") in (None, "annotation"):
                target = value.get("target_id")
                if isinstance(target, str) and target in ids:
                    value["target_id"] = ids[target]
            for child in value.values():
                remap_attachment(child)
        elif isinstance(value, list):
            for child in value:
                remap_attachment(child)

    # Every copied annotation lands on a fresh id, so it is a new write as
    # duplicate_annotation's is: a legacy non-embedded image URL or an
    # unsafe reference target refuses the whole copy before anything
    # is allocated.
    for annotation in state["annotations"]:
        error = image_annotation_error(annotation) or reference_annotation_error(
            annotation, require_complete=True
        )
        if error:
            raise OpError(error)
    for annotation in state["annotations"]:
        annotation["id"] = ids[annotation["id"]]
        annotation["version"] = 1
        annotation["field_versions"] = {}
        annotation.pop("created_by", None)
        annotation.pop("updated_by", None)
        if relink:
            for key in ("startAnchor", "endAnchor"):
                anchor = annotation.get(key)
                if isinstance(anchor, str) and anchor in ids:
                    annotation[key] = ids[anchor]
            remap_attachment(annotation)
    return ids


def validate_captured_annotations(state: Dict[str, Any], max_annotations: int) -> None:
    annotations = state["annotations"]
    if not isinstance(annotations, list):
        raise CaptureRefused("invalid_presentation")
    if len(annotations) > max_annotations:
        raise OpBatchTooLarge()
    try:
        seen = set()
        for annotation in annotations:
            validated = _validate_annotation(annotation, require_id=True)
            ann_id = validated["id"]
            if not ann_id or ann_id in seen:
                raise OpError("invalid annotation id")
            seen.add(ann_id)
            members = annotation.get("member_node_ids", [])
            if not isinstance(members, list) or any(
                not isinstance(member, str) for member in members
            ):
                raise OpError("invalid group members")
            if _validate_generic_content(validated["type"], annotation):
                raise OpError("invalid annotation content")
            content = annotation.get("content")
            if isinstance(content, dict) and validated["type"] != "reference":
                if _validate_generic_content(validated["type"], content):
                    raise OpError("invalid annotation content")
        metadata = {"annotations": annotations}
        if sanitize_saved_view_metadata(metadata) != metadata:
            raise OpError("unsafe annotation")
        _check_op_image_sizes({"op": "nodes_replaced", "annotations": annotations})
        if (
            sum(_annotation_embedded_image_bytes(a) for a in annotations)
            > DEFAULT_MAX_SESSION_IMAGE_BYTES
        ):
            raise OpBatchTooLarge()
    except (OpError, TypeError, ValueError) as exc:
        raise CaptureRefused("invalid_presentation") from exc


class SessionManager:
    """High-level façade over the session store, event bus, presence, selection
    claims and edit leases."""

    def __init__(
        self,
        store: SessionStore,
        *,
        event_bus: Optional[SessionEventBus] = None,
        presence: Optional[PresenceRegistry] = None,
        claims: Optional[ClaimMap] = None,
        leases: Optional[LeaseMap] = None,
        max_ops_per_batch: int = _DEFAULT_MAX_OPS_PER_BATCH,
        max_sessions: int = _DEFAULT_MAX_SESSIONS,
        max_op_batch_bytes: int = _DEFAULT_MAX_OP_BATCH_BYTES,
        bucket_capacity: float = _DEFAULT_BUCKET_CAPACITY,
        bucket_refill_per_sec: float = _DEFAULT_BUCKET_REFILL_PER_SEC,
        lookup_bucket_capacity: float = _DEFAULT_LOOKUP_BUCKET_CAPACITY,
        lookup_refill_per_sec: float = _DEFAULT_LOOKUP_REFILL_PER_SEC,
        image_bucket_capacity: float = _DEFAULT_IMAGE_BUCKET_CAPACITY,
        image_refill_per_sec: float = _DEFAULT_IMAGE_BUCKET_REFILL_PER_SEC,
        write_modes: Optional[WriteModes] = None,
        router: Optional[SessionRouter] = None,
    ) -> None:
        self.store = store
        # Where each session's operations run (session_routing.py), what a
        # routed call can name, and the request-local checks it re-derives.
        self.router = router if router is not None else LocalSessionRouter()
        self.operations: Dict[str, Callable[..., Any]] = {}
        for name in dir(type(self)):
            method = getattr(type(self), name)
            if getattr(method, "session_route", None) and hasattr(
                method, "__wrapped__"
            ):
                self.operations[name] = functools.partial(method.__wrapped__, self)
        self.operations["publish_library_invalidation"] = (
            self._publish_library_invalidation
        )
        self.operations["push_command"] = self._push_command
        self.operations["push_published"] = self._push_published
        self.access: Optional[SessionAccess] = None
        # The one service whose operations and access checks this manager
        # runs (bind_service); the registry never changes after that.
        self.bound_service: Any = None
        from backend.core.session_store import InMemorySessionPersistenceBackend
        from backend.core.template_store import TemplateStore

        self.template_store = TemplateStore(InMemorySessionPersistenceBackend())
        # A template id never names a session; creation holds the template
        # store's transaction (see _creating_session) so the check is atomic
        # with save_template's, which takes the same locks in the same order.
        store.id_reserved = self._template_holds
        # Every session is direct without one (docs/SESSION_OVERLAY_CONTRACT.md
        # §5): nothing can be staged, nothing is ever retired.
        self.write_modes = write_modes or WriteModes()
        self.bus = event_bus or InProcessEventBus()
        # An evicted session's subscribers take a full snapshot, as a slow
        # consumer does: its op ring is gone with it.
        store.on_evict = self._resync_evicted
        store.on_resync = self._resync_evicted
        store.on_epoch_rejected = self._deposed
        self.presence = presence or PresenceRegistry()
        self.claims = claims or ClaimMap()
        self.leases = leases or LeaseMap()
        self._max_ops = max_ops_per_batch
        self._max_sessions = max_sessions
        self._max_op_batch_bytes = max_op_batch_bytes
        self._bucket = _TokenBucket(bucket_capacity, bucket_refill_per_sec)
        self._lookup_bucket = _TokenBucket(
            lookup_bucket_capacity, lookup_refill_per_sec
        )
        # Separate keyspace with a source-keyed ceiling. The human image
        # ingest endpoint keys this on the request source rather than on a
        # client-declared id (see ``upsert_image_annotation``'s
        # ``rate_limit_key``); mixing source-derived keys into ``_bucket``
        # would let a client pick a ``client_id`` equal to a victim's source
        # key and drain that victim's image budget through ``/ops``. It also
        # must not be sized like the high-frequency op bucket by default, or
        # image ingest becomes an additional full write lane for the same
        # source-keyed actor.
        self._image_bucket = _TokenBucket(image_bucket_capacity, image_refill_per_sec)
        # Separate keyspace again, same sizing. Synchronous MCP write methods
        # can attribute their broadcasts to one visible agent marker while
        # passing a tool label so unrelated tools do not spend the same key.
        # Callers that omit a label keep the historical client-id key.
        # (``mcp_tools.py``). ``POST /api/sessions/{id}/ops`` takes an
        # unauthenticated, caller-chosen ``client_id`` and consumes from
        # ``_bucket`` under that exact string — so keeping the MCP marker in
        # ``_bucket`` too would let any browser post ``client_id: "mcp-agent"``
        # and drain the budget every MCP agent on this instance shares
        # (smallfix-ops-client-id-can-collide-with-mcp-agent-marker). Routing
        # every MCP-marker consume through this dedicated bucket instead makes
        # it unreachable from ``/ops`` or any other browser-facing endpoint,
        # regardless of what ``client_id`` a browser declares. Tool labels split
        # this keyspace inside the MCP path without changing unlabelled callers.
        self._mcp_bucket = _TokenBucket(bucket_capacity, bucket_refill_per_sec)
        self._locks: Dict[str, asyncio.Lock] = {}
        # Sessions a viewer left while a write held them; empty-session
        # cleanup records the open before judging them (delete_if_unused).
        self._deferred_opens: set[str] = set()
        self._pending_pushes: set[asyncio.Task] = set()
        # Queued pushes another instance follows, by ticket, and the tasks
        # following this instance's pushes queued on their owner.
        self._push_follows: Dict[str, _PushFollow] = {}
        self._push_follows_lock = threading.Lock()
        self._push_followers: set = set()
        # The app's loop, so a push from a worker thread is applied there.
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        # The ShapeLibrary whose revision catch-up carries, when one is wired.
        self.shape_library = None

    def set_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    @property
    def event_loop(self) -> Optional[asyncio.AbstractEventLoop]:
        return self._loop

    def bind_service(
        self,
        service: Any,
        operations: Dict[str, Callable[..., Any]],
        access: SessionAccess,
    ) -> None:
        """Register ``service``'s session operations and request checks, once:
        binding the same service again is a no-op, another one is refused."""
        if self.bound_service is not None:
            if self.bound_service is service:
                return
            raise SessionServiceBound()
        self.operations.update(operations)
        self.access = access
        self.bound_service = service

    def route(
        self,
        operation: str,
        kind: str,
        session_id: Optional[str],
        arguments: Dict[str, Any],
    ) -> Any:
        """Run a registered session-scoped operation where the router says:
        the one interception point for session writes and in-process session
        reads. ``arguments`` must be plain JSON values (session_routing.py)."""
        call = SessionCall(operation, kind, session_id, current_caller(), arguments)
        return dispatch(self.router, self.operations, call)

    async def route_async(
        self,
        operation: str,
        kind: str,
        session_id: Optional[str],
        arguments: Dict[str, Any],
    ) -> Any:
        call = SessionCall(operation, kind, session_id, current_caller(), arguments)
        return await dispatch_async(self.router, self.operations, call)

    def execute(self, call: SessionCall) -> Any:
        """Run a call routed here from another instance, as its owner."""
        return execute(self.operations, call)

    async def execute_async(self, call: SessionCall) -> Any:
        return await execute_async(self.operations, call)

    @staticmethod
    def _mcp_rate_limit_key(client_id: str, rate_limit_label: Optional[str]) -> str:
        if rate_limit_label is None:
            return client_id
        if not isinstance(rate_limit_label, str) or not rate_limit_label:
            raise OpError("'rate_limit_label' must be a non-empty string")
        return f"{client_id}:{rate_limit_label}"

    def _consume_mcp_budget(self, key: str, amount: float) -> None:
        # A cost above the full bucket can never be admitted, however long the
        # caller waits, so it is a request to change (too large), not a
        # retryable rate limit.
        if amount > self._mcp_bucket.capacity:
            raise OpBatchTooLarge()
        if not self._mcp_bucket.consume(key, amount):
            raise RateLimited()

    def consume_mcp_rate_budget(
        self,
        client_id: str,
        amount: float,
        *,
        rate_limit_label: Optional[str] = None,
    ) -> None:
        """Charge ``amount`` tokens to ``_mcp_bucket`` ahead of a write.

        For an MCP tool that must pay for work it does before the write itself —
        ``add_nodes_to_session`` resolves every id first, so a call where none
        resolves would otherwise be free. The key is the one the write would
        charge, ``_mcp_rate_limit_key(client_id, rate_limit_label)``; pass
        ``precharged=True`` to the write so it is not charged twice. Raises
        ``RateLimited`` when the budget is spent, and ``OpBatchTooLarge``
        without charging when ``amount`` exceeds the bucket's capacity.
        """
        if not isinstance(client_id, str) or not client_id:
            raise OpError("'client_id' is required")
        self._consume_mcp_budget(
            self._mcp_rate_limit_key(client_id, rate_limit_label), amount
        )

    def check_lookup_rate(
        self, client_key: str, lookups: int = 1, reserve: int = 0
    ) -> None:
        """Throttle unauthenticated session-id lookups by source.

        Consumes one token per looked-up id from ``client_key``'s bucket,
        raising ``RateLimited`` when the source has exhausted its budget.
        Called by the auth-bypassed ``GET /api/sessions/{id}`` and SSE
        stream-handshake endpoints, and once per id by the staged-counts batch,
        so the short session id cannot be brute-forced (see the bucket sizing
        note). ``reserve`` refuses a lookup that would leave fewer tokens, so
        a batch never spends what single lookups still need.
        """
        if not self._lookup_bucket.consume(client_key, float(lookups), float(reserve)):
            raise RateLimited()

    @property
    def max_op_batch_bytes(self) -> int:
        """Byte cap enforced on a single *non-image* ops batch (§3.9)."""
        return self._max_op_batch_bytes

    @property
    def max_request_body_bytes(self) -> int:
        """Sanity ceiling for the raw HTTP body of one ``POST .../ops`` request.

        ``apply_ops`` itself now applies two different caps depending on what
        each op carries (the flat ``max_op_batch_bytes`` for everything else,
        the larger image/session/document budgets for a validated embedded
        image), so the REST layer's pre-parse size check — which runs before
        the body is even JSON-decoded, and so cannot tell which case applies
        — has to admit the *larger* of the two: the full session document
        budget, since no legitimate batch can need to carry more than the
        document it is writing into could ever hold. ``apply_ops``'s own
        checks still enforce the tighter, per-case bound once the body is
        parsed.
        """
        return max(self._max_op_batch_bytes, DEFAULT_MAX_SESSION_DOCUMENT_BYTES)

    @property
    def max_ops_per_batch(self) -> int:
        """Op-count cap enforced on a single ops batch (§3.9).

        Exposed so a caller that does per-item work *before* handing the batch
        over (resolving node ids, say) can reject an oversized request first
        instead of paying for it and failing the cap afterwards.
        """
        return self._max_ops

    @property
    def mcp_rate_budget_capacity(self) -> float:
        """Full size of an MCP tool's rate budget: the most one call can cost.

        A call costing more is refused as ``OpBatchTooLarge``, not
        ``RateLimited``, since no amount of waiting would admit it.
        """
        return self._mcp_bucket.capacity

    def _lock(self, session_id: str) -> asyncio.Lock:
        lock = self._locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[session_id] = lock
        return lock

    # ---------------- session CRUD ----------------

    def _resync_evicted(self, session_id: str) -> None:
        self.bus.publish(session_id, {"type": "resync"})

    def _deposed(self, session_id: str) -> None:
        """A newer owner holds ``session_id``: drop the presence, claims and
        leases served from here, as the store dropped its cached copy. The
        next access reloads from storage."""
        self.presence.forget(session_id)
        self.claims.forget(session_id)
        self.leases.forget(session_id)

    def _creation_compensates(self) -> bool:
        """Whether a failed create retires its staged record itself. Not when
        the creation transaction joins the layer store: the record and entries
        then roll back with the document, and a retire would insert a retired
        record for an id that never existed, or retire a session whose commit
        landed unseen."""
        return not self.store.joins(self.write_modes.layer_store)

    def _template_holds(self, session_id: str) -> bool:
        return self.template_store.holds(session_id)

    @contextmanager
    def _creating_session(self):
        # Match template mutations and shape writes: sessions before templates.
        with (
            self.store._lock,
            self.store._backend.transaction(),
            self.template_store._backend.transaction(),
        ):
            yield

    @routed(WRITE, creates=True)
    def create_session(
        self, name: Optional[str] = None, write_mode: Optional[str] = None
    ) -> Session:
        """Create a session in ``write_mode``, else in the graph default (§5.1).

        A staged session's record is written before its document, so no
        instance ever sees the document of a staged session as direct.
        Raises WriteModeRefused for a mode this deployment cannot hold.
        """
        mode, source = self.write_modes.choose(write_mode)
        with self._creating_session():
            return self.store.create_with_capacity(
                name,
                max_sessions=self._max_sessions,
                write_mode=mode,
                write_mode_source=source,
                on_allocate=(
                    self.write_modes.record_staged
                    if mode == WRITE_MODE_STAGED
                    else None
                ),
            )[0]

    @routed(
        WRITE,
        callbacks={"authorize_staging": "authorize", "assign_access": "authorize"},
    )
    def copy_session(
        self,
        session_id: str,
        name: Optional[str] = None,
        authorize_staging: Optional[Callable[[], None]] = None,
        staged_by: str = "anonymous",
        assign_access: Optional[Callable[[str], None]] = None,
        *,
        authorize: bool = False,
        staged_by_name: str = "",
    ) -> Session:
        """Copy a session: its canvas, write mode and staged graph changes.

        The copy is named ``name``, else "Copy of <source name>". Staged
        entries are copied into the copy's own layer, so a copy never changes
        the graph. ``authorize_staging`` runs first when there are any, and
        refuses by raising. The copied entries are staged by ``staged_by``, the
        copier (display name ``staged_by_name``), at the copy time.
        ``assign_access`` runs with the copy's id before it is saved, so access
        assignments exist before the copy does; if it raises, nothing is
        saved. ``authorize`` asks both of
        ``SessionAccess`` instead (``authorize_copy_staging`` and
        ``assign_copy_access``), as a call routed to another instance does for
        the callbacks it cannot carry. Synchronous callers refuse an in-flight state
        batch. REST holds the same source lock, then calls the internal method
        without yielding. Like create_session, copying allocates through
        store.create without consuming an MCP rate-limit bucket; the session
        limit still applies.
        """
        if self._lock(session_id).locked():
            raise LayoutBusy()
        return self._copy_session(
            session_id,
            name,
            staged_by,
            *self._copy_checks("copy_session", session_id, authorize),
            staged_by_name=staged_by_name,
        )

    @routed(
        WRITE,
        callbacks={"authorize_staging": "authorize", "assign_access": "authorize"},
    )
    async def copy_session_async(
        self,
        session_id: str,
        name: Optional[str] = None,
        authorize_staging: Optional[Callable[[], None]] = None,
        staged_by: str = "anonymous",
        assign_access: Optional[Callable[[str], None]] = None,
        *,
        authorize: bool = False,
        staged_by_name: str = "",
    ) -> Session:
        async with self._lock(session_id):
            return self._copy_session(
                session_id,
                name,
                staged_by,
                *self._copy_checks("copy_session_async", session_id, authorize),
                staged_by_name=staged_by_name,
            )

    def _require_access(self) -> SessionAccess:
        """The access checks a flagged operation re-derives here; refuses
        rather than skipping them when none are installed."""
        if self.access is None:
            raise RuntimeError("no SessionAccess installed")
        return self.access

    def _copy_checks(
        self, operation: str, session_id: str, authorize: bool
    ) -> Tuple[Optional[Callable[[], None]], Optional[Callable[[str], None]]]:
        passed = (
            local_callback(operation, "authorize_staging"),
            local_callback(operation, "assign_access"),
        )
        if not authorize or any(passed):
            return passed
        access = self._require_access()
        return (
            functools.partial(access.authorize_copy_staging, session_id),
            functools.partial(access.assign_copy_access, session_id),
        )

    def _copy_session(
        self,
        session_id: str,
        name: Optional[str],
        staged_by: str,
        authorize_staging: Optional[Callable[[], None]],
        assign_access: Optional[Callable[[str], None]],
        *,
        staged_by_name: str = "",
    ) -> Session:
        source = self.get_session(session_id)
        if source is None or self.write_modes.is_retired(session_id):
            raise SessionNotFound()
        self.store.check_capacity(self._max_sessions)
        # Check before allocating an id or cloning embedded images. History is
        # deliberately excluded from both the copy and its document budget.
        # Measured as apply_ops measures the document (ASCII-escaped), so a
        # copy that fits here still accepts later op batches.
        name = name or f"Copy of {source.name or 'Untitled session'}"
        document = {
            "state": source.state,
            "name": name,
            "description": source.description,
        }
        if len(json.dumps(document)) > DEFAULT_MAX_SESSION_DOCUMENT_BYTES - 1024:
            raise OpBatchTooLarge()
        mode, _ = self.write_modes.choose(self.write_mode_of(source)["write_mode"])
        entries = (
            self.write_modes.layer_store.load_layer(session_id)
            if mode == WRITE_MODE_STAGED
            else []
        )
        if entries and authorize_staging is not None:
            authorize_staging()
        state = copy.deepcopy(source.state)
        # Appearance receipts deduplicate the source's own op retries.
        state["shape_operation_ids"] = {}
        _refresh_annotation_ids(state)
        document["state"] = state
        if len(json.dumps(document)) > DEFAULT_MAX_SESSION_DOCUMENT_BYTES - 1024:
            raise OpBatchTooLarge()

        return self.create_copy(
            session_id,
            name,
            source.description,
            state,
            mode,
            entries,
            staged_by,
            assign_access,
            staged_by_name=staged_by_name,
        )

    @routed(WRITE, creates=True, callbacks={"assign_access": "authorize"})
    def create_copy(
        self,
        source_session_id: str,
        name: str,
        description: Optional[str],
        state: Dict[str, Any],
        write_mode: str,
        entries: Optional[List[Dict[str, Any]]] = None,
        staged_by: str = "anonymous",
        assign_access: Optional[Callable[[str], None]] = None,
        *,
        authorize: bool = False,
        staged_by_name: str = "",
    ) -> Session:
        """Create the new session a copy or saved view of
        ``source_session_id`` prepared where its source runs: routed as a
        session creation, so the router chooses the new session's owner.

        A staged copy gets its record and ``entries``, restaged by
        ``staged_by`` (display name ``staged_by_name``), before its document.
        ``assign_access`` runs with the new id before the document is saved;
        ``authorize`` asks ``SessionAccess.assign_copy_access`` instead.
        """
        mode = write_mode
        entries = entries or []
        assign_access = local_callback("create_copy", "assign_access") or (
            functools.partial(
                self._require_access().assign_copy_access, source_session_id
            )
            if authorize
            else None
        )
        staged_copies = []

        def allocate(copy_id: str) -> None:
            if mode == WRITE_MODE_STAGED:
                allocate_staged(copy_id)
            if assign_access is not None:
                try:
                    assign_access(copy_id)
                except BaseException:
                    if mode == WRITE_MODE_STAGED and self._creation_compensates():
                        self.write_modes.retire(copy_id, require_empty=False)
                    raise
            if mode == WRITE_MODE_STAGED:
                staged_copies.append(copy_id)

        def allocate_staged(copy_id: str) -> None:
            self.write_modes.record_staged(copy_id)
            if not entries:
                return
            # The copy's own versions of the source's entries: they belong to
            # its layer, predate its first op and are staged by the copier.
            token = uuid.uuid4().hex
            staged_at = datetime.now(timezone.utc).isoformat()
            try:
                self.write_modes.layer_store.stage(
                    copy_id,
                    [
                        {
                            **entry,
                            "session_id": copy_id,
                            "session_seq": 0,
                            "stage_token": token,
                            "staged_by": staged_by,
                            "staged_by_name": staged_by_name,
                            "staged_at": staged_at,
                        }
                        for entry in entries
                    ],
                    max_entries=self.write_modes.max_entries,
                )
            except Exception:
                if self._creation_compensates():
                    self.write_modes.retire(copy_id, require_empty=False)
                raise

        try:
            with self._creating_session():
                return self.store.create_with_capacity(
                    name,
                    max_sessions=self._max_sessions,
                    description=description,
                    state=state,
                    write_mode=mode,
                    write_mode_source="explicit",
                    on_allocate=allocate,
                )[0]
        except BaseException:
            # The document save failed after allocation: the staged record and
            # copied entries must not outlive the copy that was never published.
            if self._creation_compensates():
                for copy_id in staged_copies:
                    self.write_modes.retire(copy_id, require_empty=False)
            raise

    @routed(READ)
    def capture_source(
        self, session_id: str, expected_revision: int
    ) -> Tuple[Session, str]:
        """Check a source at the shared session capture boundary."""
        if self._lock(session_id).locked():
            raise LayoutBusy()
        source = self.get_session(session_id)
        if source is None or self.write_modes.is_retired(session_id):
            raise SessionNotFound()
        if source.seq != expected_revision:
            raise RevisionConflict(expected_revision, source.seq)
        try:
            mode, _ = self.write_modes.choose(self.write_mode_of(source)["write_mode"])
        except WriteModeRefused:
            # A staged source whose layer this deployment cannot read.
            raise CaptureRefused("staged_changes")
        if mode == WRITE_MODE_STAGED and self.write_modes.layer_store.load_layer(
            session_id
        ):
            raise CaptureRefused("staged_changes")
        return source, mode

    def save_session_view(
        self,
        session_id: str,
        name: str,
        expected_revision: int,
        *,
        authorize_capture: Callable[[Dict[str, Any]], List[str]],
        relink_capture: Callable[[Dict[str, Any], Dict[str, str]], None],
        assign_access: Callable[[str], None],
        revoke_access: Callable[[str], None],
    ) -> Tuple[Session, List[str]]:
        """Capture a session's presentation at ``expected_revision`` into a
        new session named ``name``; returns it and the missing node ids
        ``authorize_capture`` reported for the captured state.
        ``relink_capture`` points the copied annotations' links at their fresh
        ids.

        Runs without yielding and refuses an in-flight state batch, so the
        checks, snapshot and publication see one revision. Access is assigned
        only after publication; if that fails, ``revoke_access`` runs and the
        copy is removed before the failure propagates.
        """
        source, mode = self.capture_source(session_id, expected_revision)
        self.store.check_capacity(self._max_sessions)
        state = _empty_state()
        state.update(
            copy.deepcopy(
                {k: source.state[k] for k in _CAPTURED_STATE if k in source.state}
            )
        )
        validate_captured_annotations(state, self.store._max_annotations)
        annotations = state["annotations"]
        # A removed node's revision outlives it; copying it would carry an id
        # the capture neither authorizes nor reports.
        on_canvas = {"node:" + n for n in state["node_refs"] if isinstance(n, str)}
        state["shape_revisions"] = {
            k: v
            for k, v in state["shape_revisions"].items()
            if k.startswith("type:") or k in on_canvas
        }
        document = {"state": state, "name": name, "description": source.description}
        if len(json.dumps(document)) > DEFAULT_MAX_SESSION_DOCUMENT_BYTES - 1024:
            raise OpBatchTooLarge()
        # Authorize the original references before filtering group membership.
        missing = authorize_capture(state)
        try:
            ids = _refresh_annotation_ids(state, relink=False)
        except OpError as exc:
            raise CaptureRefused("invalid_presentation") from exc
        relink_capture(state, ids)
        for annotation in annotations:
            annotation["updated_at"] = _now_iso()
        # Fresh annotation ids and timestamps can grow the document: checked again.
        if len(json.dumps(document)) > DEFAULT_MAX_SESSION_DOCUMENT_BYTES - 1024:
            raise OpBatchTooLarge()
        session = self.create_copy(session_id, name, source.description, state, mode)
        try:
            assign_access(session.id)
        except BaseException:
            try:
                revoke_access(session.id)
            finally:
                self.discard_copy(session.id, mode == WRITE_MODE_STAGED)
            raise
        return session, missing

    @routed(WRITE)
    def discard_copy(self, session_id: str, staged: bool) -> None:
        """Remove a new copy whose access could not be assigned, where it runs:
        its document, and its staged record when ``staged``, under one fence."""
        with self.store.fenced(session_id):
            self.store.delete(session_id)
            if staged:
                self.write_modes.retire(session_id, require_empty=False)

    @routed(WRITE)
    def get_or_create(
        self, session_id: str, *, initial_op: Optional[Dict[str, Any]] = None
    ) -> Tuple[Session, bool]:
        session = self.store.get(session_id)
        if session is not None:
            return session, False
        # Materialising a session the browser already holds is never a create
        # request, so it is direct whatever the graph default (§5.1): a staged
        # session is created explicitly, where the hook is asked.
        applied = []

        def prepare(session: Session) -> None:
            if initial_op is not None:
                op = self.store.apply_state_op(session, initial_op)
                _check_session_totals(
                    session,
                    _detached_snapshot(session),
                    max_session_image_bytes=DEFAULT_MAX_SESSION_IMAGE_BYTES,
                    max_session_document_bytes=DEFAULT_MAX_SESSION_DOCUMENT_BYTES,
                )
                if op is not None:
                    applied.append(op)

        def publish_initial(session: Session) -> None:
            if applied:
                self.bus.publish(
                    session.id,
                    {
                        "type": "op",
                        "client_id": initial_op["client_id"],
                        "op": applied[0],
                        "seq": applied[0]["seq"],
                    },
                )

        try:
            with self._creating_session():
                session, created = self.store.get_or_create(
                    session_id,
                    prepare=prepare,
                    on_publish=publish_initial,
                    max_sessions=self._max_sessions,
                    write_mode_source=(
                        "explicit"
                        if self.write_modes.default_mode == WRITE_MODE_STAGED
                        else "inherited"
                    ),
                )
        except SessionRetired:
            raise SessionNotFound() from None
        return session, created

    def write_mode_of(self, session: Session) -> Dict[str, str]:
        """The write mode a response describing ``session`` reports (§5.1).

        Read from the staged-session record, which decides; the source comes
        from the document's mirror.
        """
        mode = self.write_modes.mode_of(session.id)
        source = session.write_mode_source
        if mode == WRITE_MODE_STAGED and session.write_mode != WRITE_MODE_STAGED:
            source = "explicit"
        return {"write_mode": mode, "write_mode_source": source}

    def describe(self, session: Session) -> Dict[str, Any]:
        """``session.to_dict()`` with the write mode the record decides."""
        return {**session.to_dict(), **self.write_mode_of(session)}

    # ---------------- write modes ----------------

    @routed(WRITE)
    async def set_write_mode(
        self, session_id: str, write_mode: Any, client_id: Optional[str] = None
    ) -> Session:
        """Switch a session to ``write_mode`` (§5.2), under the session's lock."""
        mode = check_write_mode(write_mode)
        async with self._lock(session_id):
            return self._set_write_mode(session_id, mode, client_id or "rest")

    @routed(WRITE)
    def set_write_mode_sync(
        self,
        session_id: str,
        write_mode: Any,
        client_id: Optional[str] = None,
        *,
        rate_limit_label: Optional[str] = None,
    ) -> Session:
        """``set_write_mode`` for a synchronous caller (the MCP tool path).

        Like ``apply_layout``, it refuses with ``LayoutBusy`` while an
        ``apply_ops`` batch holds the session's lock, so the op it emits is
        never sequenced ahead of a batch that has not broadcast yet. Charges
        one token to ``_mcp_bucket``, like every other synchronous MCP write.
        """
        mode = check_write_mode(write_mode)
        self._consume_mcp_budget(
            self._mcp_rate_limit_key(client_id or "rest", rate_limit_label), 1.0
        )
        if self._lock(session_id).locked():
            raise LayoutBusy()
        return self._set_write_mode(session_id, mode, client_id or "rest")

    def _set_write_mode(
        self, session_id: str, mode: Optional[str], client_id: str
    ) -> Session:
        if mode is None:
            raise WriteModeRefused(
                "invalid_write_mode", "write_mode must be one of direct, staged"
            )
        session = (
            self.store.get(session_id) if is_valid_session_id(session_id) else None
        )
        status = self.write_modes.staged_status(session_id)
        if session is None or status == layer_store.STATUS_RETIRED:
            raise SessionNotFound()
        if status == layer_store.STATUS_ACTIVE:
            if mode == WRITE_MODE_DIRECT:
                # Once one participant has merged, another switching to
                # direct would land the first one's next write in the graph.
                raise WriteModeRefused(
                    WRITE_MODE_IRREVERSIBLE,
                    "a staged session never becomes direct; start a new session "
                    "to edit the graph directly",
                )
            return session
        if mode == WRITE_MODE_DIRECT:
            return session
        # The record first: from that moment every instance stages this
        # session's writes. The op only mirrors and fans it out. Both under
        # one fence, so a newer owner never sees the record without the op.
        with self.store.fenced(session_id):
            self.write_modes.record_staged(session_id)
            try:
                self._apply_op_sync(
                    session,
                    session_id,
                    client_id,
                    {"op": "write_mode_changed", "write_mode": WRITE_MODE_STAGED},
                    record_activity=False,
                )
            except SessionEpochRejected:
                raise
            except Exception:
                logger.exception(
                    "session %s is staged, but its write_mode_changed op failed",
                    session_id,
                )
        return session

    def _retire_for_delete(
        self,
        session_id: str,
        discard_staged: bool,
        authorize_staged: Optional[Callable[[], None]] = None,
    ) -> str:
        """Retire a staged session's record before its document goes (§13).

        Returns the write mode the session had. A layer holding entries
        without ``discard_staged`` raises ``LayerNotEmpty``, judged in the
        unit that would retire, and nothing is deleted. Callers run it and the
        document's delete under one ``store.fenced``.
        """
        if self.write_modes.staged_status(session_id) != layer_store.STATUS_ACTIVE:
            return WRITE_MODE_DIRECT
        if authorize_staged is not None:
            authorize_staged()
        self.write_modes.retire(session_id, require_empty=not discard_staged)
        return WRITE_MODE_STAGED

    # ---------------- staged graph changes ----------------

    @routed(READ)
    def check_session_seq(
        self, session_id: str, expected_session_seq: Optional[int]
    ) -> int:
        """The session's sequence number; ``SessionSeqConflict`` when
        ``expected_session_seq`` is given and differs."""
        session = (
            self.store.get(session_id) if is_valid_session_id(session_id) else None
        )
        if session is None:
            raise SessionNotFound()
        if expected_session_seq is not None and expected_session_seq != session.seq:
            raise SessionSeqConflict(expected_session_seq, session.seq)
        return session.seq

    @contextmanager
    def defer_staged_events(self, session_id: str):
        """Collect staged versions and notifications until the caller succeeds."""
        pending = {"session_id": session_id, "entries": [], "events": []}
        token = _deferred_staging.set(pending)
        try:
            yield pending
        finally:
            _deferred_staging.reset(token)

    def publish_staged_events(self, pending: Dict[str, Any]) -> None:
        for event in pending["events"]:
            self.bus.publish(pending["session_id"], event)

    def stage_graph_change(
        self,
        session_id: str,
        *,
        expected_session_seq: Optional[int],
        commit: Callable[[int], Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Stage a graph change and fan it out as one session op (§9, §15).

        ``commit(seq)`` writes the layer, stamping each entry with ``seq`` -
        the sequence number the op takes - and returns the op's payload:
        ``{"entries": [...], "removals": [...]}``. It is the commit point:
        if it raises, nothing changed. After it, the op is applied, persisted
        and broadcast. A session persistence failure propagates to the caller.

        Synchronous like ``apply_layout``: refuses with ``LayoutBusy`` while
        an ``apply_ops`` batch holds the session's lock.
        """
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if self._lock(session_id).locked():
            raise LayoutBusy()
        # The marker is taken before the commit point, so failing to take it
        # leaves the layer untouched; the seq check, the commit stamped with
        # the next seq and the op that takes that seq are one live write, the
        # layer commit and the op's persist under one fence.
        with self.store.writing(session_id), self.store.fenced(session_id):
            session = self.store.get(session_id)
            if session is None:
                raise SessionNotFound()
            if expected_session_seq is not None and expected_session_seq != session.seq:
                raise SessionSeqConflict(expected_session_seq, session.seq)
            payload = commit(session.seq + 1)
            versions = [
                {
                    "kind": e["kind"],
                    "entity_id": e["entity_id"],
                    "version": layer_store.entry_version(e),
                }
                for e in payload.get("entries", [])
            ]
            pending = _deferred_staging.get()
            if pending is not None and pending["session_id"] == session_id:
                pending["entries"].extend(versions)
            op = {
                "op": "graph_change_staged",
                # What changed, not the main-graph snapshot each entry keeps as
                # its base nor the writer's resolved actor id: the stream reaches
                # anyone holding the session id, and those are the diff's, read
                # with authorization.
                "entries": [
                    {k: v for k, v in entry.items() if k not in _STREAM_WITHHELD}
                    for entry in payload.get("entries", [])
                ],
                "removals": payload.get("removals", []),
                "client_id": GRAPH_STAGING_CLIENT_ID,
            }
            applied = self.store.apply_state_op(session, op, record_activity=False)
            self.store.persist(session)
        event = {
            "type": "op",
            "client_id": GRAPH_STAGING_CLIENT_ID,
            "op": applied,
            "seq": applied["seq"],
        }
        if pending is not None and pending["session_id"] == session_id:
            pending["events"].append(event)
        else:
            self.store.after_commit(
                lambda: self.bus.publish(session_id, event), session_id
            )
        return {**applied, "entry_versions": versions}

    @routed(READ)
    def check_layer_op(self, session_id: str) -> None:
        """Refuse a discard or merge up front, as a staging op is refused:
        ``SessionNotFound`` without the session's document, ``LayoutBusy``
        while an ``apply_ops`` batch holds its lock, ``SessionEpochRejected``
        once a newer owner holds it - so the op that follows the layer change
        can always be applied."""
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if self.store.get(session_id) is None:
            raise SessionNotFound()
        if self._lock(session_id).locked():
            raise LayoutBusy()
        self.store.check_epoch(session_id)

    @routed(WRITE)
    def announce_layer_change(
        self, session_id: str, op: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Fan out a change the layer store has already made (§12, §15):
        ``graph_changes_discarded`` or ``graph_changes_merged``, carrying keys
        only. The layer change is the commit point; this follows it, and any
        other failure here is logged, never undoes it. Records a session activity
        entry with no inverse. Returns the applied op, or None when there was
        no document left to apply it to or the session lock was held. Raises
        ``SessionEpochRejected`` when a newer owner holds the session: the
        caller runs the layer change and this under one ``store.fenced``, so
        the change rolls back with it where the layer store joins."""
        session = (
            self.store.get(session_id) if is_valid_session_id(session_id) else None
        )
        if session is None:
            logger.warning(
                "layer of session %s changed; its document is gone, so no op fans out",
                session_id,
            )
            return None
        # Callers run check_layer_op first with no await in between, so the
        # lock is free here. One that awaited in between could find an
        # apply_ops batch holding it across its persist (the one holder that
        # awaits under it) and interleave this op with that write. Withheld
        # rather than raised: the layer change has already committed.
        if self._lock(session_id).locked():
            logger.warning(
                "layer of session %s changed while its lock was held; no op fans out",
                session_id,
            )
            return None
        # The commit point is behind us, so a failure to take the marker is
        # caught and logged like a failed op, never raised.
        try:
            with self.store.writing(session_id):
                applied = self.store.apply_state_op(
                    session,
                    {**op, "client_id": GRAPH_STAGING_CLIENT_ID},
                    record_activity=True,
                )
                try:
                    self.store.persist(session)
                except SessionEpochRejected:
                    raise
                except Exception:
                    logger.exception(
                        "layer of session %s changed; persisting its seq failed",
                        session_id,
                    )
        except SessionEpochRejected:
            raise
        except Exception:
            logger.exception("layer of session %s changed; its op failed", session_id)
            return None
        self.bus.publish(
            session_id,
            {
                "type": "op",
                "client_id": GRAPH_STAGING_CLIENT_ID,
                "op": applied,
                "seq": applied["seq"],
            },
        )
        return applied

    @routed(READ)
    def get_session(self, session_id: str) -> Optional[Session]:
        return self.store.get(session_id)

    def list_sessions(self) -> List[Dict[str, Any]]:
        return self.store.list_meta()

    @routed(WRITE)
    async def rename_session(
        self, session_id: str, name: Optional[str], client_id: Optional[str] = None
    ) -> Session:
        """Rename a session, materialising it if it only exists client-side.

        Routed through ``apply_ops`` as a ``session_renamed`` state op (R8)
        instead of writing the store directly: this gives the rename a
        ``seq`` and a ring-buffer entry, so a client reconnecting via the
        ``since_seq`` catch-up path (not just a full snapshot) observes it —
        previously the op was a documented-but-unreachable STATE_OP with no
        emitter. Routing through the same locked/rollback-safe path as any
        other op also closes the rename-vs-in-flight-batch race (R10).
        ``get_or_create`` first (R7): a PATCH for a session id that only
        exists in the browser's URL/recents (never saved server-side) must
        still take effect rather than 404, or the name is lost the moment the
        session later materialises with a null server name.
        """
        actor = client_id or "rest"
        rename_op = {"op": "session_renamed", "name": name}
        op = {**rename_op, "client_id": actor}
        if self.store.get(session_id) is None:
            # Charge and validate before publishing, as apply_ops does.
            if (
                1 > self._max_ops
                or len(json.dumps(rename_op)) > self._max_op_batch_bytes
            ):
                raise OpBatchTooLarge()
            if not isinstance(actor, str) or not actor:
                raise OpError("client_id is required")
            if 1 > self._bucket.capacity:
                raise OpBatchTooLarge()
            if not self._bucket.consume(actor, 1):
                raise RateLimited()
            session, created = self.get_or_create(session_id, initial_op=op)
            if created:
                return session
            precharged = True
        else:
            precharged = False
        await self.apply_ops(
            session_id,
            actor,
            None,
            [
                {"op": "session_renamed", "name": name},
            ],
            precharged=precharged,
        )
        return self.store.get(session_id)

    @routed(WRITE, callbacks={"authorize_staged": "authorize_staged"})
    async def delete_session(
        self,
        session_id: str,
        deleted_by: Optional[str] = None,
        *,
        discard_staged: bool = False,
        authorize_staged: Union[bool, Callable[[], None]] = False,
    ) -> bool:
        """``authorize_staged`` runs, when the session is staged, under the
        session lock: a callable as passed, ``True`` as
        ``SessionAccess.authorize_staged_delete``."""
        # Same per-session lock apply_ops uses (R10): without it, an in-flight
        # apply_ops batch that already holds a `Session` reference can persist()
        # after this delete, resurrecting the file on disk.
        #
        # The lock object is deliberately *not* popped from `self._locks` here
        # (unlike the pre-R10 code): popping it right after release would let a
        # concurrent waiter that already holds a reference to this exact lock
        # object (obtained via `_lock()` before the pop) go on to acquire it
        # after a *different*, newly created lock has taken over serialising
        # this session_id (e.g. a rename that recreated the session in between)
        # — two coroutines then mutate the same session under two different
        # locks, defeating mutual exclusion. Leaving stale lock objects behind
        # is a bounded, harmless memory cost (one small `asyncio.Lock` per
        # session_id ever deleted); `max_sessions` already bounds how many
        # sessions can exist at once.
        async with self._lock(session_id):
            with self.store.fenced(session_id):
                write_mode = self._retire_for_delete(
                    session_id,
                    discard_staged,
                    (
                        local_callback("delete_session", "authorize_staged")
                        or functools.partial(
                            self._require_access().authorize_staged_delete,
                            session_id,
                            discard_staged,
                        )
                    )
                    if authorize_staged
                    else None,
                )
                existed = (
                    self.store.delete(session_id) or write_mode == WRITE_MODE_STAGED
                )
        if existed:
            # Broadcast before tearing down so connected clients get the notice.
            # It carries the write mode, so a client leaving a staged session
            # creates its replacement staged too (§13).
            self.bus.publish(
                session_id,
                {
                    "type": "session_deleted",
                    "deleted_by": deleted_by,
                    "write_mode": write_mode,
                },
            )
        return existed

    @routed(WRITE)
    def mark_opened(self, session_id: str) -> bool:
        """Restart the idle clock of empty-session cleanup for ``session_id``
        (it was loaded or its stream connected). Written at most once per
        ``OPENED_MARK_INTERVAL_SECONDS``, and only for a session cleanup could
        remove. Deferred to cleanup while a write holds the session: saving
        its half-applied state would store a seq nobody was sent."""
        return self._mark_opened(session_id, OPENED_MARK_INTERVAL_SECONDS)

    def _mark_opened(self, session_id: str, every_seconds: float) -> bool:
        if self._lock(session_id).locked() or self.store.is_writing(session_id):
            # Nothing retries the mark, and the write may roll back its
            # updated_at, so cleanup records it before judging the session.
            session = self.store.get(session_id)
            if session is not None and not session.content_seen:
                self._deferred_opens.add(session_id)
            return False
        return self.store.mark_opened(session_id, every_seconds=every_seconds)

    @routed(WRITE)
    async def delete_if_unused(self, session_id: str, idle_before: str) -> bool:
        """Delete ``session_id`` if it never held content, holds no staged
        changes, has no one connected and was neither changed nor opened
        since ``idle_before``; return whether it was deleted.

        Empty-session cleanup's delete (session_cleanup.py). It takes the
        lock ``delete_session`` takes, and the store judges the session on
        its stored document in the transaction that deletes it, so a
        concurrent write, open or staged change keeps the session.
        """
        if not is_valid_session_id(session_id):
            return False
        async with self._lock(session_id):
            if self.presence.count(session_id):
                return False
            if session_id in self._deferred_opens:
                # An open or disconnect during a write left its mark here.
                if self.store.is_writing(session_id):
                    return False
                self._deferred_opens.discard(session_id)
                self.store.mark_opened(session_id)
                return False
            with self.store.fenced(session_id):
                retired = []

                def retire() -> None:
                    retired.append(self._retire_for_delete(session_id, False))

                try:
                    deleted = self.store.delete_if_unused(
                        session_id, idle_before, before_delete=retire
                    )
                except layer_store.LayerNotEmpty:
                    return False
        if deleted:
            self.bus.publish(
                session_id,
                {
                    "type": "session_deleted",
                    "deleted_by": None,
                    "write_mode": retired[0] if retired else WRITE_MODE_DIRECT,
                },
            )
        return deleted

    @routed(WRITE)
    def rename_session_sync(
        self,
        session_id: str,
        name: Optional[str],
        client_id: Optional[str] = None,
        *,
        rate_limit_label: Optional[str] = None,
    ) -> Session:
        """Rename a session **synchronously** (the MCP tool path).

        The async ``rename_session`` routes through ``apply_ops`` so the rename
        gets a ``seq`` + ring entry and reaches a client reconnecting via
        ``since_seq`` catch-up (R8). MCP tools are synchronous — they cannot
        await — so this mirrors ``apply_layout`` instead: it emits the same
        ``session_renamed`` state op inline on the event-loop thread (atomic
        w.r.t. every coroutine on a single-threaded loop) and refuses with
        ``LayoutBusy`` when an ``apply_ops`` batch holds the lock, so it never
        assigns a ``seq`` that batch has not broadcast yet (the same seq-ordering
        rule ``apply_layout`` documents).

        ``get_or_create`` first (R7): a rename for an id that only exists in a
        browser URL/recents must materialise it rather than raise, matching the
        async path and the REST ``PATCH``. The rate check comes before it, so a
        refused rename materialises nothing.

        Charges one token to ``_mcp_bucket`` under the key
        ``_mcp_rate_limit_key(client_id or "rest", rate_limit_label)``, like
        every other synchronous MCP write.
        """
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if name is not None and not isinstance(name, str):
            raise OpError("'name' must be a string or null")
        actor = client_id or "rest"
        if not self._mcp_bucket.consume(
            self._mcp_rate_limit_key(actor, rate_limit_label), 1.0
        ):
            raise RateLimited()
        if self._lock(session_id).locked():
            raise LayoutBusy()
        op = {"op": "session_renamed", "name": name, "client_id": actor}
        session, created = self.get_or_create(session_id, initial_op=op)
        if created:
            return session
        self._apply_op_sync(session, session_id, actor, op)
        return session

    @routed(WRITE)
    def describe_session_sync(
        self,
        session_id: str,
        description: Optional[str],
        client_id: Optional[str] = None,
        *,
        rate_limit_label: Optional[str] = None,
    ) -> Session:
        """Set or clear a session's description, as ``rename_session_sync``
        sets its name: a ``session_described`` op applied inline, refused with
        ``LayoutBusy`` while an ``apply_ops`` batch holds the lock. The
        description is checked before the rate token and ``get_or_create``, so
        a refused call spends nothing and materialises no session.
        """
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if description is not None and not isinstance(description, str):
            raise OpError("'description' must be a string or null")
        if description is not None and len(description) > MAX_SESSION_DESCRIPTION_CHARS:
            raise OpError(
                f"session description exceeds {MAX_SESSION_DESCRIPTION_CHARS} characters"
            )
        actor = client_id or "rest"
        if not self._mcp_bucket.consume(
            self._mcp_rate_limit_key(actor, rate_limit_label), 1.0
        ):
            raise RateLimited()
        if self._lock(session_id).locked():
            raise LayoutBusy()
        op = {"op": "session_described", "description": description, "client_id": actor}
        session, created = self.get_or_create(session_id, initial_op=op)
        if created:
            return session
        self._apply_op_sync(session, session_id, actor, op)
        return session

    @routed(WRITE)
    def delete_session_sync(
        self,
        session_id: str,
        deleted_by: Optional[str] = None,
        *,
        rate_limit_label: Optional[str] = None,
        discard_staged: bool = False,
    ) -> bool:
        """Delete a session **synchronously** (the MCP tool path).

        The async ``delete_session`` takes the per-session lock to stop an
        in-flight ``apply_ops`` batch from resurrecting the file via ``persist()``
        after the delete. A sync tool cannot await that lock, so — like
        ``apply_layout`` — it refuses with ``LayoutBusy`` when the lock is held and
        otherwise deletes inline on the event-loop thread, where no coroutine can
        interleave. Stale lock objects are left in ``self._locks`` for the same
        reason ``delete_session`` documents.

        Charges one token to ``_mcp_bucket`` under the key
        ``_mcp_rate_limit_key(deleted_by or "rest", rate_limit_label)``, like
        every other synchronous MCP write. A malformed id is reported as not
        found before that charge, as ``rename_session_sync`` does, so a direct
        caller that skipped the tool's own id check spends nothing on it.
        """
        if not is_valid_session_id(session_id):
            return False
        if not self._mcp_bucket.consume(
            self._mcp_rate_limit_key(deleted_by or "rest", rate_limit_label), 1.0
        ):
            raise RateLimited()
        if self._lock(session_id).locked():
            raise LayoutBusy()
        with self.store.fenced(session_id):
            write_mode = self._retire_for_delete(session_id, discard_staged)
            existed = self.store.delete(session_id) or write_mode == WRITE_MODE_STAGED
        if existed:
            self.bus.publish(
                session_id,
                {
                    "type": "session_deleted",
                    "deleted_by": deleted_by,
                    "write_mode": write_mode,
                },
            )
        return existed

    @routed(READ)
    def roster(self, session_id: str) -> List[Dict[str, Any]]:
        return self.presence.roster(session_id)

    @routed(READ)
    def connected_count(self, session_id: str) -> int:
        return self.presence.count(session_id)

    @routed(READ)
    def lease_holder(self, session_id: str, annotation_id: str) -> Optional[str]:
        """The client holding a live edit lease on ``annotation_id``, if any."""
        return self.leases.snapshot(session_id).get(annotation_id)

    @routed(READ)
    def claimed_elements(self, session_id: str) -> List[str]:
        """Element ids with a live selection claim (advisory soft-locks, D3).

        The current per-user selection is expressed as claims, so this is the
        source the MCP query tools read now that the browser no longer uploads
        its selection (design §3.8). These are *element* ids: a claim may be
        taken on an edge as well as a node, which is why the tools reporting a
        ``selected_node_ids`` field narrow this to the session's nodes first.
        """
        return list(self.claims.snapshot(session_id).keys())

    # ---------------- ops ----------------

    @routed(WRITE, callbacks={"authorize_appearance": "authorize_appearance"})
    async def apply_ops(
        self,
        session_id: str,
        client_id: str,
        base_seq: Optional[int],
        ops: List[Dict[str, Any]],
        *,
        max_session_image_bytes: int = DEFAULT_MAX_SESSION_IMAGE_BYTES,
        max_session_document_bytes: int = DEFAULT_MAX_SESSION_DOCUMENT_BYTES,
        appearance_version: Optional[int] = None,
        authorize_appearance: Union[bool, Callable[[], None]] = False,
        precharged: bool = False,
        acting_identity: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if not isinstance(ops, list):
            raise OpError("'ops' must be a list")
        if len(ops) > self._max_ops:
            raise OpBatchTooLarge()
        # Bound the batch by *size* as well as *count* (§3.9): a single op such
        # as `layout_applied` can carry a large positions map that the op-count
        # cap alone would not catch. An op carrying a validated-shape embedded
        # image (the browser echoing a whole `image` annotation back on every
        # move/resize/relayer/lock, per sessionSyncClient.js) is charged
        # against the image budgets below instead of this flat cap — sized for
        # reference-only ops, not a multi-hundred-KB picture
        # (smallfix-embedded-image-over-op-batch-cap-immovable) — so it is
        # excluded from this sum rather than making every non-image op share a
        # cap wide enough to admit one. A `nodes_replaced` view load is
        # charged for everything but its embedded images' data URLs.
        non_image_bytes = 0
        for op in ops:
            if not isinstance(op, dict):
                continue
            image_url_bytes = _check_op_image_sizes(op)
            if image_url_bytes and op.get("op") != "nodes_replaced":
                continue
            non_image_bytes += len(json.dumps(op)) - image_url_bytes
        if non_image_bytes > self._max_op_batch_bytes:
            raise OpBatchTooLarge()
        if not isinstance(client_id, str) or not client_id:
            raise OpError("'client_id' is required")
        cost = max(1, len(ops))
        # A batch costing more than the full bucket can never be admitted,
        # however long the client backs off, so it is too large rather than a
        # retryable rate limit — the same rule as ``_consume_mcp_budget``.
        if cost > self._bucket.capacity:
            raise OpBatchTooLarge()
        if not precharged and not self._bucket.consume(client_id, cost):
            raise RateLimited()

        if self.store.get(session_id) is None:
            raise SessionNotFound()

        # Reject a malformed batch up front, before any op is applied or
        # broadcast: op envelopes and claim payloads are structurally validated
        # here, and state ops in ``apply_state_op`` always validate before they
        # mutate. Combined with the rollback below, a batch is all-or-nothing —
        # a mid-batch failure never leaves a partial prefix applied, persisted or
        # broadcast (which would diverge subscribers and duplicate non-idempotent
        # ops such as annotation_created on client retry).
        for op in ops:
            if not isinstance(op, dict):
                raise OpError("each op must be an object")
            op_type = op.get("op")
            if op_type in CLAIM_OPS or op_type in LEASE_OPS:
                self._validate_claim_op(op)
            elif op_type not in STATE_OPS or op_type in SERVER_ONLY_OPS:
                raise OpError(f"unknown op: {op_type!r}")

        async with self._lock(session_id):
            # Re-fetch inside the lock rather than reusing the check above
            # (R10): `delete_session` takes this same per-session lock, so if
            # it ran between that check and here, the session is gone and this
            # batch must not resurrect it via persist() below.
            session = self.store.get(session_id)
            if session is None:
                raise SessionNotFound()

            has_appearance = (
                session.state.get("shape_overrides")
                or session.state.get("type_shapes")
                or session.state.get("shape_operation_ids")
                or any(
                    op["op"] in {"node_shape_set", "type_shape_set"}
                    or (
                        op["op"] == "nodes_replaced"
                        and op.get("inserted_shape_overrides")
                    )
                    for op in ops
                )
            )
            if authorize_appearance and has_appearance:
                check = local_callback("apply_ops", "authorize_appearance")
                if check is None:
                    check = functools.partial(
                        self._require_access().authorize_appearance, session_id
                    )
                check()

            if has_appearance and (
                type(appearance_version) is not int or appearance_version != 1
            ):
                raise AppearanceVersionRequired("appearance version 1 required")

            cancelled = False
            # One live write from the rollback snapshot to the persist or the
            # rollback (docs/design/node-shapes/live-writers.md), held until the
            # save thread has finished even if this task is cancelled meanwhile.
            with self.store.writing(session_id):
                # Snapshot for rollback. persist() is inside the protected region so
                # a persistence-layer failure (disk full, IO error) rolls back too —
                # otherwise in-memory state/seq/ring would advance while disk and all
                # subscribers stayed behind, duplicating non-idempotent ops on retry.
                # The activity log is copied shallowly: inside this region it is
                # only appended to and pruned (``apply_state_op``), never edited in
                # place, so a list copy restores it exactly. Deep-copying it here
                # and again in the snapshot below cost ~28 ms of event-loop time
                # per batch at the default 500-record cap.
                saved_state = copy.deepcopy(session.state)
                saved_seq = session.seq
                saved_name = session.name
                saved_description = session.description
                saved_updated_at = session.updated_at
                saved_activity_log = list(session.activity_log)
                saved_deleted_ids = list(session._deleted_annotation_ids)
                ring = self.store.ring(session_id)
                saved_ring = list(ring) if ring is not None else None

                # Read once, before this batch applies anything: acquire()/release()
                # for this session only ever commit to the real map later in this
                # same critical section (below, under this same lock; see the
                # "commit succeeded" block) — so a fresh copy taken here is a
                # consistent view of who held what when the batch started, matching
                # apply_ops' own all-or-nothing semantics (see LeaseConflict's
                # docstring for what this does not cover yet). Walked as a mutable
                # working copy (not re-read) so that an `edit_lease_acquired`/
                # `edit_lease_released` op earlier in *this* batch is visible to a
                # mutating op — or another lease op — later in the same batch,
                # exactly the way `self.store.apply_state_op` below sees each
                # state op's effect on `session.state` as it walks the same list.
                working_leases: Dict[str, str] = dict(self.leases.snapshot(session_id))

                # ("state", applied) | ("claim", op_type, element_ids)
                # | ("lease_acquire", granted, denied) | ("lease_release", element_ids),
                # in arrival order
                pending: List[Tuple[Any, ...]] = []
                state_changed = False
                try:
                    for op in ops:
                        op_type = op["op"]
                        if op_type in CLAIM_OPS:
                            pending.append(("claim", op_type, list(op["element_ids"])))
                        elif op_type == "edit_lease_acquired":
                            granted: List[str] = []
                            denied: Dict[str, str] = {}
                            # De-duplicated so a caller listing the same id twice in
                            # one request cannot inflate `granted`/broadcast it twice.
                            for eid in dict.fromkeys(op["element_ids"]):
                                holder = working_leases.get(eid)
                                if holder is not None and holder != client_id:
                                    denied[eid] = holder
                                else:
                                    working_leases[eid] = client_id
                                    granted.append(eid)
                            pending.append(("lease_acquire", granted, denied))
                        elif op_type == "edit_lease_released":
                            released: List[str] = []
                            for eid in dict.fromkeys(op["element_ids"]):
                                if working_leases.get(eid) == client_id:
                                    del working_leases[eid]
                                    released.append(eid)
                            pending.append(("lease_release", released))
                        else:
                            conflict_id = _claimed_annotation_target(op, session)
                            if conflict_id is not None:
                                holder = working_leases.get(conflict_id)
                                if holder is not None and holder != client_id:
                                    raise LeaseConflict(conflict_id, holder)
                            for target in self.store.replaced_annotation_targets(
                                session, op
                            ):
                                holder = working_leases.get(target)
                                if holder is not None and holder != client_id:
                                    raise LeaseConflict(target, holder)
                            result = self.store.apply_state_op(
                                session,
                                {**op, "client_id": client_id},
                                acting_identity=acting_identity,
                            )
                            if result is None:
                                continue  # legitimate no-op (e.g. update on deleted annotation)
                            state_changed = True
                            pending.append(("state", result))
                    if state_changed:
                        # Snapshot on the loop thread, persist the copy off-thread:
                        # the worker must never read ``session.state`` while a
                        # loop-thread writer (the synchronous ``apply_layout`` path)
                        # may be mutating it during this await. See persist_snapshot.
                        snapshot = _detached_snapshot(session)

                        # Cumulative budget check (smallfix-session-ops-path-ignores-
                        # image-budgets): the per-batch caps above only bound *one*
                        # request. Without this, many small batches — each legally
                        # under the flat cap, or each carrying one budget-legal
                        # image — can still walk the session's total document size
                        # (and total embedded-image bytes) arbitrarily far past the
                        # configured budgets over time. Checked against the
                        # *resulting* state (the snapshot, after every op in this
                        # batch has been applied in-memory) rather than the
                        # arriving ops, so it catches growth from any op type —
                        # not just images — before that snapshot is persisted; the
                        # `except Exception` below rolls it back like any other
                        # mid-batch failure.
                        _check_session_totals(
                            session,
                            snapshot,
                            max_session_image_bytes=max_session_image_bytes,
                            max_session_document_bytes=max_session_document_bytes,
                        )
                        cancelled = await self._persist_uncancellable(snapshot, session)
                except Exception:
                    session.state = saved_state
                    session.seq = saved_seq
                    session.name = saved_name
                    session.description = saved_description
                    session.updated_at = saved_updated_at
                    session.activity_log = saved_activity_log
                    _restore_deleted_ids(session, saved_deleted_ids)
                    self.store.restore_ring(session_id, saved_ring, source=session)
                    raise

            # Commit succeeded: apply ephemeral claim/lease effects and broadcast
            # every op in arrival order (originator included; clients apply
            # idempotently). Lease grants/releases are committed to the real
            # `self.leases` map only here — nothing else can have touched it
            # since the snapshot above, this whole method still holding the
            # per-session lock, so committing exactly what `working_leases`
            # simulation already decided cannot itself be refused.
            applied: List[Dict[str, Any]] = []
            for entry in pending:
                kind = entry[0]
                if kind == "state":
                    result = entry[1]
                    self.bus.publish(
                        session_id,
                        {
                            "type": "op",
                            "client_id": client_id,
                            "op": result,
                            "seq": result["seq"],
                        },
                    )
                    applied.append(result)
                elif kind == "claim":
                    _, op_type, element_ids = entry
                    if op_type == "selection_claimed":
                        self.claims.claim(session_id, client_id, element_ids)
                    else:
                        element_ids = self.claims.release(
                            session_id, client_id, element_ids
                        )
                    self.bus.publish(
                        session_id,
                        {
                            "type": "op",
                            "client_id": client_id,
                            "op": {
                                "op": op_type,
                                "client_id": client_id,
                                "element_ids": element_ids,
                            },
                        },
                    )
                    applied.append({"op": op_type, "element_ids": element_ids})
                elif kind == "lease_acquire":
                    _, granted, denied = entry
                    if granted:
                        self.leases.acquire(session_id, client_id, granted)
                        # Only the ids this client now actually holds are
                        # broadcast — a denial is meaningful only to the
                        # requester, which learns it from `applied` below, not
                        # from the fan-out other clients receive.
                        self.bus.publish(
                            session_id,
                            {
                                "type": "op",
                                "client_id": client_id,
                                "op": {
                                    "op": "edit_lease_acquired",
                                    "client_id": client_id,
                                    "element_ids": granted,
                                },
                            },
                        )
                    applied.append(
                        {
                            "op": "edit_lease_acquired",
                            "element_ids": granted,
                            "denied": denied,
                        }
                    )
                else:  # "lease_release"
                    _, element_ids = entry
                    if element_ids:
                        self.leases.release(session_id, client_id, element_ids)
                        self.bus.publish(
                            session_id,
                            {
                                "type": "op",
                                "client_id": client_id,
                                "op": {
                                    "op": "edit_lease_released",
                                    "client_id": client_id,
                                    "element_ids": element_ids,
                                },
                            },
                        )
                    applied.append(
                        {"op": "edit_lease_released", "element_ids": element_ids}
                    )

        if cancelled:
            # The batch is committed and broadcast like any other; only now
            # does the caller see its cancellation.
            raise asyncio.CancelledError()
        return {"applied": applied, "seq": session.seq}

    async def _persist_uncancellable(
        self, snapshot: Dict[str, Any], source: Session
    ) -> bool:
        """Persist ``snapshot`` off-thread and wait for the save to finish even
        if the awaiting task is cancelled meanwhile; return whether it was.

        A save thread cannot be stopped, so releasing the writing marker and
        the per-session lock while it still runs would let a library commit
        or another batch interleave with a write whose outcome is unknown,
        and rolling back memory could contradict a save that then lands.
        Waiting keeps memory, disk and the marker in step; a failed save
        still raises and rolls back as before. The save is a bare executor
        future rather than a Task, so loop teardown (``asyncio.run`` cancelling
        every task) cannot mark it done while its thread still writes.
        """
        loop = asyncio.get_running_loop()
        save = loop.run_in_executor(
            None,
            functools.partial(
                contextvars.copy_context().run,
                self.store.persist_snapshot,
                snapshot,
                source,
            ),
        )
        cancelled = False
        while not save.done():
            try:
                await asyncio.shield(save)
            except asyncio.CancelledError:
                cancelled = True
        save.result()
        return cancelled

    @routed(WRITE)
    def apply_layout(
        self,
        session_id: str,
        client_id: str,
        *,
        positions: Optional[Dict[str, Any]] = None,
        deltas: Optional[Dict[str, Any]] = None,
        expected_revision: Optional[int] = None,
        animation: Optional[Dict[str, Any]] = None,
        rate_limit_label: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Apply one ``layout_applied`` op **synchronously** (the MCP write path).

        Unlike ``apply_ops`` this never awaits: it runs to completion on the event
        loop thread, so on a single-threaded loop it is atomic with respect to
        every coroutine. That atomicity is what makes it safe without the async
        per-session lock — but only while no ``apply_ops`` batch is mid-flight for
        this session. Such a batch holds the lock across its seq-assign→persist→
        broadcast region and may have assigned seqs it has not broadcast yet;
        assigning a higher seq here and broadcasting it first would make
        seq-gating clients (sessionSyncClient R15) drop the batch's lower-seq ops
        permanently. So a held lock ⇒ ``LayoutBusy`` and the caller retries.

        Exactly one of ``positions`` (absolute targets) or ``deltas`` (dx/dy from
        the current server-owned position, unknown ⇒ origin) must be given.

        Persistence is synchronous here (not offloaded like apply_ops): a
        file-backend fsync briefly stalls the loop. That is the deliberate price
        of lock-free atomicity, and layout writes are infrequent (agent-driven).
        """
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if not isinstance(client_id, str) or not client_id:
            raise OpError("'client_id' is required")
        if (positions is None) == (deltas is None):
            raise OpError("provide exactly one of 'positions' or 'deltas'")
        moves = positions if positions is not None else deltas
        if not isinstance(moves, dict) or not moves:
            raise OpError("'positions'/'deltas' must be a non-empty object")
        if len(moves) > self._max_ops:
            raise OpBatchTooLarge()
        if len(json.dumps(moves)) > self._max_op_batch_bytes:
            raise OpBatchTooLarge()
        self._consume_mcp_budget(
            self._mcp_rate_limit_key(client_id, rate_limit_label), max(1, len(moves))
        )

        # A held lock means an apply_ops batch is mid-flight for this session
        # (see the seq-ordering rationale in this method's docstring).
        if self._lock(session_id).locked():
            raise LayoutBusy()

        session = self.store.get(session_id)
        if session is None:
            raise SessionNotFound()
        if expected_revision is not None and expected_revision != session.seq:
            raise RevisionConflict(expected_revision, session.seq)

        if deltas is not None:
            current = session.state.get("positions", {})
            target: Dict[str, Dict[str, float]] = {}
            for node_id, d in deltas.items():
                if (
                    not isinstance(d, dict)
                    or not isinstance(d.get("dx"), (int, float))
                    or not isinstance(d.get("dy"), (int, float))
                ):
                    raise OpError("each delta must be an object with numeric dx and dy")
                base = current.get(node_id) or {"x": 0.0, "y": 0.0}
                target[node_id] = {
                    "x": float(base["x"]) + float(d["dx"]),
                    "y": float(base["y"]) + float(d["dy"]),
                }
        else:
            # Targets are absolute; a group member is stored relative to its
            # group, as the canvas keeps it (a delta is the same in both).
            origins = group_member_origins(session.state.get("annotations"))
            target = {}
            for node_id, pos in positions.items():
                origin = origins.get(node_id)
                if (
                    origin is not None
                    and isinstance(pos, dict)
                    and isinstance(pos.get("x"), (int, float))
                    and isinstance(pos.get("y"), (int, float))
                ):
                    pos = {"x": pos["x"] - origin[1], "y": pos["y"] - origin[2]}
                target[node_id] = pos

        op: Dict[str, Any] = {
            "op": "layout_applied",
            "positions": target,
            "client_id": client_id,
        }
        if animation is not None:
            op["animation"] = animation

        applied = self._apply_op_sync(session, session_id, client_id, op)
        return {"applied": applied, "revision": session.seq, "moved": len(target)}

    @routed(WRITE)
    def add_node_refs(
        self,
        session_id: str,
        client_id: str,
        node_ids: List[str],
        *,
        expected_revision: Optional[int] = None,
        rate_limit_label: Optional[str] = None,
        precharged: bool = False,
    ) -> Dict[str, Any]:
        """Add node references to a session **synchronously** (the MCP write path).

        Places a known set of nodes on the canvas directly, instead of having to
        craft a search that happens to return exactly that set. State is
        server-owned (design §3.8), so the resulting ``nodes_added`` op is what
        every connected browser converges on — a client that is not connected
        yet picks the nodes up from the session state on join.

        Shares ``apply_layout``'s atomicity contract: it never awaits, so it is
        atomic on a single-threaded loop, and a held per-session lock (an
        ``apply_ops`` batch mid-flight) means ``LayoutBusy`` rather than a seq
        assigned out of broadcast order.

        Ids already in the session are not re-added and do not advance the
        session's revision: when the set adds nothing new the call is a no-op
        that broadcasts nothing.

        Charges ``len(node_ids)`` to ``_mcp_bucket`` unless
        ``precharged`` says the caller already paid through
        ``consume_mcp_rate_budget``; a charge above the bucket's capacity is
        ``OpBatchTooLarge``.
        """
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if not isinstance(client_id, str) or not client_id:
            raise OpError("'client_id' is required")
        if not isinstance(node_ids, list) or not node_ids:
            raise OpError("'node_ids' must be a non-empty list")
        if len(node_ids) > self._max_ops:
            raise OpBatchTooLarge()
        if len(json.dumps(node_ids)) > self._max_op_batch_bytes:
            raise OpBatchTooLarge()
        if not precharged:
            self._consume_mcp_budget(
                self._mcp_rate_limit_key(client_id, rate_limit_label),
                len(node_ids),
            )

        # A held lock means an apply_ops batch is mid-flight for this session
        # (see apply_layout's docstring for the seq-ordering rationale).
        if self._lock(session_id).locked():
            raise LayoutBusy()

        session = self.store.get(session_id)
        if session is None:
            raise SessionNotFound()
        if expected_revision is not None and expected_revision != session.seq:
            raise RevisionConflict(expected_revision, session.seq)

        return self._add_node_refs(session, client_id, node_ids)

    def _add_node_refs(
        self,
        session: Session,
        client_id: str,
        node_ids: List[str],
        *,
        positions: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Commit one membership change after the caller has serialized access.

        Request caps belong to the public MCP method; trusted visualization
        results may contain more ids and still represent a single activity.
        """
        session_id = session.id
        # Dedupe against the session *and* against the rest of this call, in
        # order: a repeated id would otherwise be reported as added twice and
        # ride the broadcast twice, while the stored state (a union) holds it
        # once.
        present = set(session.state.get("node_refs", []))
        added: List[str] = []
        for node_id in node_ids:
            if not isinstance(node_id, str) or node_id in present:
                continue
            present.add(node_id)
            added.append(node_id)
        if not added:
            return {
                "applied": None,
                "revision": session.seq,
                "added": [],
                "node_count": len(session.state.get("node_refs", [])),
            }

        op: Dict[str, Any] = {
            "op": "nodes_added",
            "node_ids": added,
            "client_id": client_id,
        }
        if positions is not None:
            op["positions"] = positions
        applied = self._apply_op_sync(session, session_id, client_id, op)
        return {
            "applied": applied,
            "revision": session.seq,
            "added": added,
            "node_count": len(session.state.get("node_refs", [])),
        }

    @routed(WRITE)
    def remove_node_refs(
        self,
        session_id: str,
        client_id: str,
        node_ids: List[str],
        *,
        expected_revision: Optional[int] = None,
        rate_limit_label: Optional[str] = None,
        precharged: bool = False,
    ) -> Dict[str, Any]:
        """Remove node references from a session **synchronously** (MCP write path).

        The complement of ``add_node_refs``, with the same atomicity, cap and
        rate-budget contract. It broadcasts the same ``nodes_removed`` op a
        browser sends, so the stored state drops each removed node's position,
        hidden/dimmed flags and group membership with it, and a later
        ``add_node_refs`` of that id starts from a clean slate.

        Ids not in the session are not removed and do not advance the revision:
        when none of them is present the call is a no-op that broadcasts nothing.
        """
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if not isinstance(client_id, str) or not client_id:
            raise OpError("'client_id' is required")
        if not isinstance(node_ids, list) or not node_ids:
            raise OpError("'node_ids' must be a non-empty list")
        if len(node_ids) > self._max_ops:
            raise OpBatchTooLarge()
        if len(json.dumps(node_ids)) > self._max_op_batch_bytes:
            raise OpBatchTooLarge()
        if not precharged:
            self._consume_mcp_budget(
                self._mcp_rate_limit_key(client_id, rate_limit_label),
                len(node_ids),
            )

        if self._lock(session_id).locked():
            raise LayoutBusy()

        session = self.store.get(session_id)
        if session is None:
            raise SessionNotFound()
        if expected_revision is not None and expected_revision != session.seq:
            raise RevisionConflict(expected_revision, session.seq)

        return self._remove_node_refs(session, client_id, node_ids)

    def _remove_node_refs(
        self, session: Session, client_id: str, node_ids: List[str]
    ) -> Dict[str, Any]:
        """Apply trusted removals without the public MCP request caps or charge."""
        session_id = session.id
        present = set(session.state.get("node_refs", []))
        removed: List[str] = []
        for node_id in node_ids:
            if not isinstance(node_id, str) or node_id not in present:
                continue
            present.discard(node_id)
            removed.append(node_id)
        if not removed:
            return {
                "applied": None,
                "revision": session.seq,
                "removed": [],
                "node_count": len(session.state.get("node_refs", [])),
            }

        op: Dict[str, Any] = {
            "op": "nodes_removed",
            "node_ids": removed,
            "client_id": client_id,
        }
        applied = self._apply_op_sync(
            session, session_id, client_id, op, enforce_session_budgets=True
        )
        return {
            "applied": applied,
            "revision": session.seq,
            "removed": removed,
            "node_count": len(session.state.get("node_refs", [])),
        }

    @routed(WRITE)
    def upsert_annotation(
        self,
        session_id: str,
        client_id: str,
        annotation: Dict[str, Any],
        *,
        expected_revision: Optional[int] = None,
        max_session_image_bytes: int = DEFAULT_MAX_SESSION_IMAGE_BYTES,
        max_session_document_bytes: int = DEFAULT_MAX_SESSION_DOCUMENT_BYTES,
        rate_limit_label: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create, or replace by id, one annotation **synchronously** (MCP write path).

        Shares ``apply_layout``/``add_node_refs``' atomicity contract: it never
        awaits, so it is atomic on a single-threaded loop, and a held per-session
        lock (an ``apply_ops`` batch mid-flight) means ``LayoutBusy`` rather than a
        seq assigned out of broadcast order.

        When ``annotation["id"]`` matches an existing annotation (the
        upsert-as-replace case), a live human edit lease on that id blocks
        this write with ``LeaseConflict`` — see ``_reject_if_leased`` and
        ``LeaseConflict``'s docstring. A genuinely new id has no prior lease
        to protect.

        ``annotation_created`` is already an upsert in ``SessionStore`` when
        ``annotation["id"]`` matches one already in the session (idempotent
        client retries), so create and upsert share this one op and this one
        method. Omit ``annotation["id"]`` to have the store mint one.

        This is also the path ``duplicate_annotation`` copies an image
        annotation through. An annotation carrying a validated-shape embedded
        image (``_annotation_embedded_image_bytes``) is routed through the
        same image/session/document budgets ``upsert_image_annotation``
        enforces, instead of the small flat op-batch cap every other
        annotation still uses — otherwise a duplicate of a realistic image
        (larger than 256KB but well inside the per-image budget) fails with
        ``too_large`` even though creating that same image succeeded
        (``smallfix-duplicate-image-annotation-op-cap``).
        """
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if not isinstance(client_id, str) or not client_id:
            raise OpError("'client_id' is required")
        if not isinstance(annotation, dict):
            raise OpError("'annotation' must be an object")
        if not self._mcp_bucket.consume(
            self._mcp_rate_limit_key(client_id, rate_limit_label), 1
        ):
            raise RateLimited()

        # A held lock means an apply_ops batch is mid-flight for this session
        # (see apply_layout's docstring for the seq-ordering rationale).
        if self._lock(session_id).locked():
            raise LayoutBusy()

        session = self.store.get(session_id)
        if session is None:
            raise SessionNotFound()
        if expected_revision is not None and expected_revision != session.seq:
            raise RevisionConflict(expected_revision, session.seq)

        image_bytes = _annotation_embedded_image_bytes(annotation)
        if image_bytes:
            annotation_id = annotation.get("id")
            existing = (
                next(
                    (
                        a
                        for a in session.state.get("annotations", [])
                        if a.get("id") == annotation_id
                    ),
                    None,
                )
                if isinstance(annotation_id, str)
                else None
            )
            _check_image_budgets(
                session,
                annotation_id=annotation_id if isinstance(annotation_id, str) else None,
                existing=existing,
                new_annotation=annotation,
                image_bytes=image_bytes,
                max_session_image_bytes=max_session_image_bytes,
                max_session_document_bytes=max_session_document_bytes,
            )
        elif len(json.dumps(annotation)) > self._max_op_batch_bytes:
            raise OpBatchTooLarge()

        op: Dict[str, Any] = {
            "op": "annotation_created",
            "annotation": annotation,
            "client_id": client_id,
            # A group adopting nodes keeps them where they are drawn.
            "rebase_member_positions": True,
        }
        self._reject_if_leased(session, session_id, client_id, op)
        applied = self._apply_op_sync(session, session_id, client_id, op)
        if applied is None:
            raise AnnotationRecentlyDeleted(annotation.get("id"))
        return {
            "applied": applied,
            "revision": session.seq,
            "annotation": applied.get("annotation"),
        }

    @routed(WRITE)
    def upsert_image_annotation(
        self,
        session_id: str,
        client_id: str,
        annotation: Dict[str, Any],
        *,
        optimized_image_bytes: int,
        rate_limit_key: Optional[str] = None,
        lease_client_id: Optional[str] = None,
        max_session_image_bytes: int = DEFAULT_MAX_SESSION_IMAGE_BYTES,
        max_session_document_bytes: int = DEFAULT_MAX_SESSION_DOCUMENT_BYTES,
        expected_revision: Optional[int] = None,
        rate_limit_label: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create, or replace by id, one `image` annotation (MCP write path).

        Shares ``upsert_annotation``'s shape, atomicity contract and lease
        check: a replace-by-id targeting an annotation another client
        currently holds a live edit lease on raises ``LeaseConflict`` — see
        ``_reject_if_leased``. This is the *authoritative* lease check for
        both this method's callers (the REST image-ingest endpoint and the
        MCP ``create_image_annotation`` tool); the REST endpoint's own
        earlier pre-check exists only to fail fast before the (awaited)
        fetch/optimize step and does not substitute for the check here.

        ``lease_client_id`` separates *whose lease this checks against* from
        *who the op is attributed to* (``client_id``) — the same split
        ``rate_limit_key`` already makes for throttling, and for the same
        underlying reason: the REST image-ingest endpoint always attributes
        the op to the shared ``_HUMAN_IMAGE_INGEST_CLIENT_ID`` marker (so the
        posting browser's own SSE subscription does not drop it as a
        self-echo — see that constant's docstring), but the *lease* check
        must use the posting browser's real ``client_id`` or that browser
        would be unable to replace an image it holds its own lease on. When
        omitted (the MCP path, where attribution and identity are the same
        fixed marker) the lease check falls back to ``client_id``.

        A single optimized image (up to a few MB by default — see
        ``image_ingest.py``) is already far bigger than
        ``_max_op_batch_bytes`` (256KB, sized for reference-only ops — see
        its definition above), so this method does not apply that cap at
        all. Instead it enforces two image-specific budgets before writing
        anything: the session's total embedded-image bytes
        (`max_session_image_bytes`) and the full persisted document size
        (`max_session_document_bytes`), both raising ``ImageBudgetExceeded``.
        Every other annotation type still goes through ``upsert_annotation``
        and its small generic cap.

        ``optimized_image_bytes`` is the caller's already-computed decoded
        size of the image being embedded (``len(OptimizedImage.data)`` from
        ``image_ingest.optimize_image``) — passed in rather than re-derived
        from ``annotation`` so the budget check reflects the exact bytes that
        were validated, not a re-parse of the data URI.

        ``rate_limit_key`` separates *who is throttled* from *who the op is
        attributed to*. Callers that attribute their ops to a fixed marker
        rather than to the originating caller must pass it, or every such op
        server-wide would draw from that one marker's bucket and one caller
        could lock out everyone else. The REST ingest endpoint passes the
        request's source key for exactly that reason.

        When it is omitted the throttle falls back to ``client_id`` in
        ``_mcp_bucket`` (the same dedicated bucket every other synchronous MCP
        write method uses — see its definition in ``__init__``), not in the
        browser-reachable ``_bucket`` ``/ops`` draws from. That is the MCP
        path, and every MCP tool still passes one fixed agent marker, so all
        MCP callers still share one bucket *key* — that is a separate, broader
        question (what an MCP caller should be keyed on, with no request
        source at those call sites) tracked and left open elsewhere; only the
        bucket's reachability from an unauthenticated ``client_id`` is settled
        here.
        """
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if not isinstance(client_id, str) or not client_id:
            raise OpError("'client_id' is required")
        if not isinstance(annotation, dict):
            raise OpError("'annotation' must be an object")
        if self._lock(session_id).locked():
            raise LayoutBusy()

        session = self.store.get(session_id)
        if session is None:
            raise SessionNotFound()
        if expected_revision is not None and expected_revision != session.seq:
            raise RevisionConflict(expected_revision, session.seq)

        annotation_id = annotation.get("id")
        existing = (
            next(
                (
                    a
                    for a in session.state.get("annotations", [])
                    if a.get("id") == annotation_id
                ),
                None,
            )
            if isinstance(annotation_id, str)
            else None
        )

        _check_image_budgets(
            session,
            annotation_id=annotation_id if isinstance(annotation_id, str) else None,
            existing=existing,
            new_annotation=annotation,
            image_bytes=optimized_image_bytes,
            max_session_image_bytes=max_session_image_bytes,
            max_session_document_bytes=max_session_document_bytes,
        )

        op: Dict[str, Any] = {
            "op": "annotation_created",
            "annotation": annotation,
            "client_id": client_id,
        }
        # Checked here, not by the caller (rest_api.py's own pre-check runs
        # earlier, before the awaited fetch/optimize step, purely as a
        # fail-fast UX nicety) — this is the authoritative check, taken fresh
        # and immediately before the mutation, so a lease acquired during
        # that earlier await cannot slip through. See _reject_if_leased and
        # lease_client_id's docstring for why the identity checked here can
        # differ from client_id (the op's broadcast attribution).
        self._reject_if_leased(
            session,
            session_id,
            lease_client_id if lease_client_id is not None else client_id,
            op,
        )

        if rate_limit_key is not None:
            if not self._image_bucket.consume(rate_limit_key, 1):
                raise RateLimited()
        elif not self._mcp_bucket.consume(
            self._mcp_rate_limit_key(client_id, rate_limit_label), 1
        ):
            raise RateLimited()

        applied = self._apply_op_sync(session, session_id, client_id, op)
        if applied is None:
            raise AnnotationRecentlyDeleted(annotation.get("id"))
        return {
            "applied": applied,
            "revision": session.seq,
            "annotation": applied.get("annotation"),
        }

    @routed(WRITE)
    def update_annotation(
        self,
        session_id: str,
        client_id: str,
        patch: Dict[str, Any],
        *,
        expected_revision: Optional[int] = None,
        base_version: Optional[int] = None,
        rate_limit_label: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Patch one existing annotation **synchronously** (MCP write path).

        ``patch`` is merged onto the stored annotation with a shallow
        ``dict.update`` in ``SessionStore`` — only the keys present in ``patch``
        change, so a caller wanting to touch just one field (e.g. ``text``) must
        still carry forward any nested field (e.g. ``geometry``) it does not
        want overwritten with a partial value. Shares ``apply_layout``'s
        atomicity contract; see its docstring for the ``LayoutBusy`` rationale.
        A live human edit lease on ``patch["id"]`` blocks this write with
        ``LeaseConflict``, checked immediately before the mutation — see
        ``_reject_if_leased``.

        ``base_version`` is the field-level counterpart of ``expected_revision``
        (dec-annotation-field-patches-and-conflicts): where ``expected_revision``
        rejects the whole write the instant *anything* in the session has
        changed, ``base_version`` only rejects it when a field this ``patch``
        actually changes has itself changed server-side since the caller last
        read this annotation — a concurrent edit to an unrelated field on the
        same annotation still merges silently. Give the annotation's current
        ``version`` (from a prior read/write's ``annotation.version``) to opt
        in; omitted, this write applies unconditionally the same way it always
        has (see ``AnnotationFieldConflict`` for exactly what that trades
        away). Raises ``AnnotationFieldConflict`` — a 409 in every HTTP-facing
        caller, alongside ``LeaseConflict`` — when the check fails.
        """
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if not isinstance(client_id, str) or not client_id:
            raise OpError("'client_id' is required")
        if not isinstance(patch, dict) or not isinstance(patch.get("id"), str):
            raise OpError("'patch' must be an object with a string 'id'")
        if len(json.dumps(patch)) > self._max_op_batch_bytes:
            raise OpBatchTooLarge()
        if not self._mcp_bucket.consume(
            self._mcp_rate_limit_key(client_id, rate_limit_label), 1
        ):
            raise RateLimited()

        if self._lock(session_id).locked():
            raise LayoutBusy()

        session = self.store.get(session_id)
        if session is None:
            raise SessionNotFound()
        if expected_revision is not None and expected_revision != session.seq:
            raise RevisionConflict(expected_revision, session.seq)

        op: Dict[str, Any] = {
            "op": "annotation_updated",
            "annotation": patch,
            "client_id": client_id,
        }
        if base_version is not None:
            op["base_version"] = base_version
        self._reject_if_leased(session, session_id, client_id, op)
        applied = self._apply_op_sync(session, session_id, client_id, op)
        if applied is None:
            raise AnnotationNotFound(patch["id"])
        return {
            "applied": applied,
            "revision": session.seq,
            "annotation": applied.get("annotation"),
        }

    @routed(WRITE)
    def delete_annotation(
        self,
        session_id: str,
        client_id: str,
        annotation_id: str,
        *,
        expected_revision: Optional[int] = None,
        rate_limit_label: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Delete one annotation by id **synchronously** (MCP write path).

        Unlike the store's raw ``annotation_deleted`` op (which removes an id
        unconditionally, present or not), this checks existence first so a
        delete of an id that is not there is reported to the caller rather than
        silently advancing the revision. Shares ``apply_layout``'s atomicity
        contract; see its docstring for the ``LayoutBusy`` rationale. A live
        human edit lease on ``annotation_id`` blocks this write with
        ``LeaseConflict``, checked immediately before the mutation — see
        ``_reject_if_leased``.
        """
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if not isinstance(client_id, str) or not client_id:
            raise OpError("'client_id' is required")
        if not isinstance(annotation_id, str) or not annotation_id:
            raise OpError("'annotation_id' is required")
        if not self._mcp_bucket.consume(
            self._mcp_rate_limit_key(client_id, rate_limit_label), 1
        ):
            raise RateLimited()

        if self._lock(session_id).locked():
            raise LayoutBusy()

        session = self.store.get(session_id)
        if session is None:
            raise SessionNotFound()
        if expected_revision is not None and expected_revision != session.seq:
            raise RevisionConflict(expected_revision, session.seq)

        existing = next(
            (
                a
                for a in session.state.get("annotations", [])
                if a.get("id") == annotation_id
            ),
            None,
        )
        if existing is None:
            raise AnnotationNotFound(annotation_id)

        op: Dict[str, Any] = {
            "op": "annotation_deleted",
            "annotation_id": annotation_id,
            "client_id": client_id,
            # A deleted group's members go back to absolute positions.
            "rebase_member_positions": True,
        }
        self._reject_if_leased(session, session_id, client_id, op)
        applied = self._apply_op_sync(session, session_id, client_id, op)
        return {"applied": applied, "revision": session.seq}

    @routed(WRITE)
    def set_group_members(
        self,
        session_id: str,
        client_id: str,
        group_id: str,
        member_node_ids: List[str],
        *,
        expected_revision: Optional[int] = None,
        rate_limit_label: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Replace a ``group`` annotation's ``member_node_ids`` **synchronously**
        (the MCP write path for group membership).

        Applies the same ``group_membership_changed`` op the browser's own
        add/remove-from-group actions use. ``SessionStore.apply_state_op``
        requires the op to name an id that already exists as a ``group``
        annotation and raises ``OpError`` otherwise — this method does not
        pre-check that itself, matching how ``update_annotation``/
        ``delete_annotation`` above let the store be the single place that
        judges existence. Shares ``apply_layout``'s atomicity contract; see
        its docstring for the ``LayoutBusy`` rationale. A live human edit
        lease on ``group_id`` blocks this write with ``LeaseConflict``,
        checked immediately before the mutation (and, since a missing
        ``group_id`` has no lease to protect, only after existence is
        implicitly established) — see ``_reject_if_leased``.

        Unlike the annotation write methods above, ``group_membership_changed``
        is deliberately outside ``session_activity.UNDOABLE_OPS`` (see that
        module's docstring), so this write is not undoable through
        ``undo_last_action``.
        """
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if not isinstance(client_id, str) or not client_id:
            raise OpError("'client_id' is required")
        if not isinstance(group_id, str) or not group_id:
            raise OpError("'group_id' is required")
        if not isinstance(member_node_ids, list) or not all(
            isinstance(m, str) for m in member_node_ids
        ):
            raise OpError("'member_node_ids' must be a list of strings")
        if len(json.dumps(member_node_ids)) > self._max_op_batch_bytes:
            raise OpBatchTooLarge()
        if not self._mcp_bucket.consume(
            self._mcp_rate_limit_key(client_id, rate_limit_label), 1
        ):
            raise RateLimited()

        if self._lock(session_id).locked():
            raise LayoutBusy()

        session = self.store.get(session_id)
        if session is None:
            raise SessionNotFound()
        if expected_revision is not None and expected_revision != session.seq:
            raise RevisionConflict(expected_revision, session.seq)

        op: Dict[str, Any] = {
            "op": "group_membership_changed",
            "group_id": group_id,
            "member_node_ids": member_node_ids,
            "client_id": client_id,
            "rebase_member_positions": True,
        }
        self._reject_if_leased(session, session_id, client_id, op)
        applied = self._apply_op_sync(session, session_id, client_id, op)
        group = next(
            (
                a
                for a in session.state.get("annotations", [])
                if a.get("id") == group_id
            ),
            None,
        )
        return {"applied": applied, "revision": session.seq, "annotation": group}

    @routed(READ)
    def list_activity(
        self, session_id: str, actor: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """Recent per-session activity records, newest first (MCP/REST read path)."""
        session = self.store.get(session_id)
        if session is None:
            raise SessionNotFound()
        return self.store.list_activity(session, actor=actor, limit=limit)

    @routed(WRITE)
    def undo_last_action(
        self,
        session_id: str,
        client_id: str,
        *,
        expected_revision: Optional[int] = None,
        activity_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Revert the requesting actor's latest eligible session action, or
        the record ``activity_id`` names: the actor's own or an assistant's."""
        return self._replay_action(
            session_id,
            client_id,
            expected_revision=expected_revision,
            activity_id=activity_id,
        )

    @routed(WRITE)
    def redo_last_action(
        self,
        session_id: str,
        client_id: str,
        *,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Reapply the actor's most recently undone action through session sync."""
        return self._replay_action(
            session_id, client_id, expected_revision=expected_revision, redo=True
        )

    def _replay_action(
        self,
        session_id: str,
        client_id: str,
        *,
        expected_revision: Optional[int] = None,
        redo: bool = False,
        activity_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Revert the requesting actor's latest eligible action **synchronously**.

        "Eligible" means: the actor's most recent not-yet-undone activity
        record with an inverse op (``NoUndoableAction`` if there is none), and
        the state it touched has not changed since (``UndoConflict`` if it
        has — see ``session_activity.undo_conflict_reason``). Only the single
        latest record is considered; a conflicted latest action is reported
        rather than silently falling back to an older one, so the caller
        decides whether to retry. With ``activity_id`` (undo only) that record
        is the one considered, under the same conflict check; it must be the
        actor's own or an assistant's (``ASSISTANT_ACTORS``).

        Replays the record's stored ``inverse_op`` through the same
        synchronous, lock-guarded path as ``delete_annotation``/``apply_layout``
        (``LayoutBusy`` while an ``apply_ops`` batch is mid-flight), with
        ``record_activity=False`` so the undo itself is not appended as a new
        undoable action. Deleting an annotation records the id in the store's
        short-lived "recently deleted" memory (so a stale create retry cannot
        resurrect it) — undoing that delete replays an ``annotation_created``
        for the same id, so that memory is cleared first here, or the store
        would otherwise refuse to recreate it.

        The replay's *broadcast* attribution uses ``_UNDO_REPLAY_CLIENT_ID``,
        not ``client_id`` — see that constant's docstring for why. Every check
        above this (rate limit, claim conflict, actor-scoped
        ``find_latest_undoable``) still uses the real ``client_id``; only the
        inverse op handed to ``_apply_op_sync`` is re-attributed, right before
        it is applied.
        """
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if not isinstance(client_id, str) or not client_id:
            raise OpError("'client_id' is required")
        if not self._bucket.consume(client_id, 1):
            raise RateLimited()

        if self._lock(session_id).locked():
            raise LayoutBusy()

        # The whole lookup-check-mutate-restore span is one live write: the
        # record flags, history revisions and deleted-id memory change here,
        # before and after the nested _apply_op_sync section.
        with self.store.writing(session_id):
            session = self.store.get(session_id)
            if session is None:
                raise SessionNotFound()
            if expected_revision is not None and expected_revision != session.seq:
                raise RevisionConflict(expected_revision, session.seq)

            if redo:
                record = max(
                    (
                        r
                        for r in session.activity_log
                        if r.get("actor") == client_id
                        and r.get("undone")
                        and r.get("redo_seq")
                        and r.get("forward_op")
                    ),
                    key=lambda r: r["redo_seq"],
                    default=None,
                )
            elif activity_id is not None:
                record = next(
                    (
                        r
                        for r in session.activity_log
                        if r.get("id") == activity_id
                        and (
                            r.get("actor") == client_id
                            or r.get("actor") in ASSISTANT_ACTORS
                        )
                        and not r.get("undone")
                        and r.get("inverse_op")
                    ),
                    None,
                )
            else:
                record = self.store.find_latest_undoable(session, client_id)
            if record is None:
                raise NoUndoableAction(client_id)
            expected_record = record
            if redo:
                expected_record = {**record, "after": record["before"]}
                if record["affected"].get("kind") == "node_position":
                    expected_record["after"] = record["inverse_op"]["position"]
                elif record["affected"].get("kind") == "layout":
                    expected_record["after"] = record["inverse_op"]["positions"]
            conflict_reason = self.store.undo_conflict_reason(session, expected_record)
            if conflict_reason is not None:
                raise UndoConflict(record["id"], conflict_reason)

            # Deep, so the replay never shares objects with the record: state an
            # op later edits in place must not reach back into the activity log,
            # whose rollback copies are shallow.
            inverse_op = copy.deepcopy(record["forward_op" if redo else "inverse_op"])
            # Undo is a browser write like any other, so it answers to the same
            # edit-lease rule apply_ops does. Actor-scoping is not a substitute:
            # undo reverts *your own* past action, but the annotation it touches
            # may be under someone else's live edit lease since you made it —
            # participating in the *new* lease semantics rather than the old
            # advisory ClaimMap is exactly the point of this check (PR #456
            # originally gated undo on the claim map; the mechanism underneath
            # changed, not this call site's intent). Placed ahead of every
            # mutation below so a refusal leaves the session as it found it; the
            # two do not actually overlap today (the _deleted_annotation_ids
            # branch runs only for an annotation_created inverse, whose id
            # undo_conflict_reason has already rejected if it still exists), but
            # the ordering should not rely on that.
            conflict_id = _claimed_annotation_target(inverse_op, session)
            if conflict_id is not None:
                holder = self.leases.snapshot(session_id).get(conflict_id)
                if holder is not None and holder != client_id:
                    raise LeaseConflict(conflict_id, holder)

            saved_deleted_ids = list(session._deleted_annotation_ids)
            if inverse_op.get("op") == "annotation_created":
                ann_id = (inverse_op.get("annotation") or {}).get("id")
                if isinstance(ann_id, str):
                    try:
                        session._deleted_annotation_ids.remove(ann_id)
                    except ValueError:
                        pass
            # Attribution for the broadcast only — see _UNDO_REPLAY_CLIENT_ID's
            # docstring. Every check above (claim conflict included) has already
            # used the real client_id; only the op that goes to _apply_op_sync
            # (and therefore the SSE event's client_id) is re-attributed here, so
            # the requesting browser's own subscription does not drop it as a
            # self-echo.
            inverse_op["client_id"] = _UNDO_REPLAY_CLIENT_ID

            # Marked before the replay so its one persist writes the reverted state
            # and the flag together; a second write afterwards could fail and leave
            # the record undone in memory but not on disk. ``_apply_op_sync`` rolls
            # back the state on failure; the record is not part of its (shallow)
            # log copy, so its flags are restored here — but only while seq shows
            # nothing was committed: a broadcast that fails after the persist
            # landed must leave memory matching what is now on disk.
            flag_keys = ("undone", "undone_at", "redo_seq")
            saved_flags = {k: record[k] for k in flag_keys if k in record}
            seq_before = session.seq
            record["undone"] = not redo
            record["undone_at"] = (
                None if redo else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            )
            record["redo_seq"] = None if redo else session.seq + 1
            # Replays create fresh target revisions. Carry those revisions into
            # history snapshots that describe the restored version, so successive
            # undo/redo remains possible without accepting a collaborator's write.
            saved_appearance_snapshots = []
            if record["affected"].get("kind") == "appearance":
                destination = record["after" if redo else "before"].get("revisions", {})
                fresh = {
                    k: session.state["shape_revisions"].get(k, 0) + 1
                    for k in destination
                }
                for history in session.activity_log:
                    for field in ("before", "after"):
                        snapshot = history.get(field)
                        if (
                            not isinstance(snapshot, dict)
                            or "revisions" not in snapshot
                        ):
                            continue
                        updated = {
                            k: fresh[k]
                            if k in destination and v == destination[k]
                            else v
                            for k, v in snapshot["revisions"].items()
                        }
                        saved_appearance_snapshots.append((history, field, snapshot))
                        session._activity_record_bytes.pop(id(history), None)
                        history[field] = {**snapshot, "revisions": updated}
            applied = None
            try:
                applied = self._apply_op_sync(
                    session,
                    session_id,
                    _UNDO_REPLAY_CLIENT_ID,
                    inverse_op,
                    record_activity=False,
                    trusted_replay=True,
                    enforce_session_budgets=True,
                )
            finally:
                if session.seq == seq_before:
                    for history, field, snapshot in saved_appearance_snapshots:
                        history[field] = snapshot
                        session._activity_record_bytes.pop(id(history), None)
                    session._activity_record_bytes.pop(id(record), None)
                    for key in flag_keys:
                        record.pop(key, None)
                    record.update(saved_flags)
                    _restore_deleted_ids(session, saved_deleted_ids)
            if applied is None:
                # The conflict check above passed but the replay still turned out
                # to be a no-op (e.g. the store dropped it as an update on a
                # since-deleted annotation) — surface it the same way any other
                # unsafe-to-undo state does, rather than marking the record undone.
                raise UndoConflict(record["id"], "action could not be reverted")

            return {
                ("redone_activity_id" if redo else "undone_activity_id"): record["id"],
                ("redone_op" if redo else "undone_op"): record["op"],
                "applied": applied,
                "revision": session.seq,
            }

    def _reject_if_leased(
        self, session: Session, session_id: str, client_id: str, op: Dict[str, Any]
    ) -> None:
        """Raise ``LeaseConflict`` if ``op`` would mutate an annotation a
        *different* client currently holds a live edit lease on.

        Shared by every synchronous MCP write method whose op targets an
        annotation directly (``upsert_annotation``/``upsert_image_annotation``/
        ``update_annotation``/``delete_annotation``/``set_group_members``) —
        each calls this immediately before its own ``_apply_op_sync``, after
        every other precondition (revision/existence/budget checks), so a
        conflict is raised before anything is mutated. Reads
        ``self.leases.snapshot`` fresh at call time rather than an
        earlier-cached view, and this method's caller never awaits between
        that read and the ``_apply_op_sync`` call that follows it — on the
        single-threaded event loop, no other coroutine can interleave a
        lease acquisition into that gap, closing the same race a
        preflight-only check (e.g. one run before an ``await``ed fetch) would
        leave open. Mirrors the check ``undo_last_action`` and ``apply_ops``
        already do — see ``LeaseConflict``'s docstring for the full picture,
        including why an MCP caller never *acquires* a lease here.
        """
        conflict_id = _claimed_annotation_target(op, session)
        if conflict_id is not None:
            holder = self.leases.snapshot(session_id).get(conflict_id)
            if holder is not None and holder != client_id:
                raise LeaseConflict(conflict_id, holder)

    def _apply_op_sync(
        self,
        session: Session,
        session_id: str,
        client_id: str,
        op: Dict[str, Any],
        *,
        record_activity: bool = True,
        trusted_replay: bool = False,
        server_created_by: bool = True,
        enforce_session_budgets: bool = False,
        before_broadcast: Optional[Callable[[], None]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Apply, persist and broadcast one state op on the calling thread.

        Snapshots for rollback so a persistence failure leaves in-memory state,
        name, seq and ring untouched — mirroring apply_ops' all-or-nothing
        guarantee (``session_renamed``/``session_described`` write the session's
        name/description, not the state).
        Returns ``None`` when ``apply_state_op`` reports a legitimate no-op (e.g.
        an update on an already-deleted annotation, or a create retry for an id
        another collaborator just deleted) — nothing is persisted or broadcast,
        and the caller decides how to surface that (the two annotation callers
        above raise a typed exception; ``apply_layout``, ``add_node_refs``,
        ``remove_node_refs`` and ``rename_session_sync`` never hit this branch,
        since their ops always apply). ``record_activity=False``
        is passed through to ``apply_state_op`` by ``undo_last_action`` so
        replaying an inverse op does not itself become a new undoable action,
        together with ``trusted_replay=True`` so restoring the session's own
        prior state is not re-judged as fresh caller input.
        ``enforce_session_budgets`` applies apply_ops' session image/document
        budgets to the result, for an op that can carry embedded images.
        """
        with self.store.writing(session_id):
            saved_state = copy.deepcopy(session.state)
            saved_seq = session.seq
            saved_name = session.name
            saved_description = session.description
            saved_updated_at = session.updated_at
            # Shallow, as in apply_ops: an op only appends to and prunes the log.
            saved_activity_log = list(session.activity_log)
            saved_deleted_ids = list(session._deleted_annotation_ids)
            ring = self.store.ring(session_id)
            saved_ring = list(ring) if ring is not None else None
            try:
                applied = self.store.apply_state_op(
                    session,
                    op,
                    record_activity=record_activity,
                    trusted_replay=trusted_replay,
                    server_created_by=server_created_by,
                )
                if applied is not None:
                    if enforce_session_budgets:
                        _check_session_totals(
                            session,
                            _detached_snapshot(session),
                            max_session_image_bytes=DEFAULT_MAX_SESSION_IMAGE_BYTES,
                            max_session_document_bytes=DEFAULT_MAX_SESSION_DOCUMENT_BYTES,
                        )
                    self.store.persist(session)
            except Exception:
                session.state = saved_state
                session.seq = saved_seq
                session.name = saved_name
                session.description = saved_description
                session.updated_at = saved_updated_at
                session.activity_log = saved_activity_log
                _restore_deleted_ids(session, saved_deleted_ids)
                self.store.restore_ring(session_id, saved_ring, source=session)
                raise

        if applied is None:
            return None

        def broadcast() -> None:
            if before_broadcast is not None:
                before_broadcast()
            self.bus.publish(
                session_id,
                {
                    "type": "op",
                    "client_id": client_id,
                    "op": applied,
                    "seq": applied["seq"],
                },
            )

        # Inside a caller's session transaction, only once it commits.
        self.store.after_commit(broadcast, session_id)
        return applied

    @staticmethod
    def _validate_claim_op(op: Dict[str, Any]) -> None:
        """Shared shape check for CLAIM_OPS and LEASE_OPS: both carry only an
        ``element_ids`` list of strings, so one validator covers both."""
        element_ids = op.get("element_ids")
        if not isinstance(element_ids, list) or not all(
            isinstance(e, str) for e in element_ids
        ):
            raise OpError(f"{op.get('op')}: 'element_ids' must be a list of strings")

    # ---------------- realtime connect / catch-up ----------------

    # connect and disconnect are not routed: a stream is served by the
    # instance holding it, from the events the owner fans out over the bus.
    # The presence, claims and leases they change are the owner's, so that
    # part is routed (join_presence, leave_presence).
    def connect(
        self, session_id: str, client_id: str, display_name: Optional[str]
    ) -> Tuple[Subscription, Dict[str, Any]]:
        """Register presence, subscribe to the bus and return the join event.

        The subscription is created *before* the join is broadcast so the new
        client's own ``presence_joined`` echo is captured too, keeping every
        client's roster convergent.
        """
        subscription = self.bus.subscribe(session_id)
        try:
            member = self.join_presence(session_id, client_id, display_name)
        except Exception:
            self.bus.unsubscribe(subscription)
            raise
        return subscription, member

    @routed(WRITE)
    def join_presence(
        self, session_id: str, client_id: str, display_name: Optional[str]
    ) -> Dict[str, Any]:
        member = self.presence.join(session_id, client_id, display_name)
        self.bus.publish(session_id, {"type": "presence_joined", "member": member})
        return member

    def disconnect(
        self, session_id: str, client_id: str, subscription: Subscription
    ) -> None:
        self.bus.unsubscribe(subscription)
        self.leave_presence(session_id, client_id)

    @routed(WRITE)
    def leave_presence(self, session_id: str, client_id: str) -> None:
        # presence.leave() returns the member only when the *last* live
        # connection for this client_id has closed.  On a fast reconnect the
        # old SSE closes while the new one is already open; in that case leave()
        # returns None and we must not release claims/leases or broadcast
        # presence_left, because the still-open sibling connection owns both.
        member = self.presence.leave(session_id, client_id)
        if member is not None:
            released = self.claims.release_all(session_id, client_id)
            if released:
                self.bus.publish(
                    session_id,
                    {
                        "type": "op",
                        "client_id": client_id,
                        "op": {
                            "op": "selection_released",
                            "client_id": client_id,
                            "element_ids": released,
                        },
                    },
                )
            released_leases = self.leases.release_all(session_id, client_id)
            if released_leases:
                self.bus.publish(
                    session_id,
                    {
                        "type": "op",
                        "client_id": client_id,
                        "op": {
                            "op": "edit_lease_released",
                            "client_id": client_id,
                            "element_ids": released_leases,
                        },
                    },
                )
            self.bus.publish(
                session_id, {"type": "presence_left", "client_id": client_id}
            )
        # Presence protects a session only while someone is connected, so a
        # viewer leaving restarts the idle clock of empty-session cleanup.
        # Best effort: a failed mark never fails the disconnect.
        try:
            self._mark_opened(session_id, 0)
        except Exception:
            logger.warning("could not mark session %s opened", session_id)

    def library_revision(self) -> Optional[int]:
        """The shape library revision, or ``None`` when it cannot be read.

        Blocks on the library lock and disk, so the stream reads it off the
        event loop; a client receiving ``None`` fetches the library anyway.
        """
        if self.shape_library is None:
            return None
        try:
            return self.shape_library.revision()
        except Exception:
            logger.exception("shape library revision unreadable")
            return None

    @routed(READ)
    def catch_up(
        self,
        session_id: str,
        since_seq: Optional[int],
        library_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Return the initial payload for a (re)connecting stream.

        With a usable ``since_seq`` and an intact ring buffer, returns the missed
        ops; otherwise returns a full snapshot the client applies wholesale.
        ``library_revision`` comes from ``library_revision()``, read by the
        caller before this call so no library I/O runs here.
        """
        session = self.store.get(session_id)
        if session is None:
            raise SessionNotFound()
        roster = self.presence.roster(session_id)
        claims = self.claims.snapshot(session_id)
        leases = self.leases.snapshot(session_id)
        missed = None
        if since_seq is not None:
            missed = self.store.ops_since(session_id, since_seq)
        if missed is not None:
            payload: Dict[str, Any] = {
                "type": "catch_up",
                "seq": session.seq,
                "ops": missed,
                "roster": roster,
                "claims": claims,
                "leases": leases,
            }
        else:
            payload = {
                "type": "snapshot",
                "seq": session.seq,
                "session": session.to_dict(),
                "roster": roster,
                "claims": claims,
                "leases": leases,
            }
        if self.shape_library is not None:
            # The client fetches the library at this revision before it
            # resolves the session state, so saved references never render a
            # definition an edit or delete missed while it was disconnected.
            payload["library_revision"] = library_revision
        return payload

    def publish_library_invalidation(
        self, key: str, revision: int, session_ids: List[str]
    ) -> None:
        """Tell each session referencing library entry ``key`` it changed.

        Ephemeral like a summon: never sequenced or replayed, since catch-up
        carries the library revision instead. The event names only the entry
        and revision, never the definition or the other sessions using it.
        """
        for session_id in session_ids:
            # Routed per session: its subscribers are where it runs.
            self.route(
                "publish_library_invalidation",
                WRITE,
                session_id,
                {"session_id": session_id, "key": key, "revision": revision},
            )

    def _publish_library_invalidation(
        self, session_id: str, key: str, revision: int
    ) -> None:
        self.bus.publish(
            session_id,
            {"type": "library_invalidated", "key": key, "revision": revision},
        )

    # ---------------- MCP push ----------------

    @routed(WRITE)
    def materialize_command(self, session_id: str, command: Dict[str, Any]) -> bool:
        """Publish a missing session with the pushed membership already applied."""
        result = command.get("result") or {}
        action = result.get("action")
        node_ids = list(
            dict.fromkeys(
                node["id"]
                for node in result.get("nodes") or []
                if isinstance(node, dict)
                and isinstance(node.get("id"), str)
                and node.get("type") != "Community"
                and (node.get("data") or {}).get("type") != "Community"
            )
        )
        agent_id = result.get("agent_id")
        actor = (
            f"{AUTO_ADD_ACTOR_PREFIX}{agent_id}"
            if command.get("tool") == "session_auto_add_agent"
            and isinstance(agent_id, str)
            and agent_id
            else "mcp-agent"
        )
        op = None
        if action in _REPLACING_ACTIONS:
            op = {
                "op": "nodes_replaced",
                "node_ids": node_ids,
                "client_id": actor,
                **_pushed_view(result),
            }
            _check_op_image_sizes(op)
        elif action in _ADDITIVE_ACTIONS and node_ids:
            op = {
                "op": "nodes_added",
                "node_ids": node_ids,
                "client_id": actor,
                "positions": _pushed_view(result).get("positions") or {},
            }
        return self.get_or_create(session_id, initial_op=op)[1]

    def push_command(
        self,
        session_id: str,
        command: Dict[str, Any],
        on_published: Optional[Callable[[], None]] = None,
        *,
        membership_applied: bool = False,
        on_withheld: Optional[Callable[[], None]] = None,
    ) -> bool:
        """Apply server-owned membership once, then broadcast the command.

        Pushed results bypass MCP request caps; see _apply_command_membership.
        During an in-flight batch, acceptance queues delivery behind its lock;
        otherwise delivery completes inline. ``on_published`` runs only once
        the membership is applied and the command broadcast, inline or queued.
        It is this request's own continuation, never part of the routed call:
        when the router runs the push on another instance, it runs here once
        that instance reports the push published, inline or, for a push it
        queued, through the routed ``push_published``. Only when no event
        loop here can follow a queued push does ``on_withheld`` run instead,
        and ``on_published`` never does. Returns ``False`` when the session
        is unknown so callers can fall back to the legacy registry.
        """
        pending = [on_published] if on_published is not None else []
        token = _on_published.set(pending)
        try:
            accepted = self.route(
                "push_command",
                WRITE,
                session_id,
                {
                    "session_id": session_id,
                    "command": command,
                    "membership_applied": membership_applied,
                    "follow": bool(pending),
                },
            )
        finally:
            _on_published.reset(token)
        # A continuation still pending was not taken by a push executing here.
        if pending and accepted is True:
            pending.pop()()
        elif pending and isinstance(accepted, str) and accepted != _PUSH_QUEUED:
            self._follow_push(session_id, accepted, pending.pop(), on_withheld)
        elif pending and accepted and on_withheld is not None:
            on_withheld()
        return bool(accepted)

    # Routed by hand, to keep on_published out of the call.
    push_command.session_route = WRITE

    def _follow_push(
        self,
        session_id: str,
        ticket: str,
        on_published: Callable[[], None],
        on_withheld: Optional[Callable[[], None]],
    ) -> None:
        """Run ``on_published`` once the owner that queued this push reports
        it published."""

        async def follow() -> None:
            try:
                if await self.route_async(
                    "push_published",
                    READ,
                    session_id,
                    {"session_id": session_id, "ticket": ticket},
                ):
                    on_published()
            except Exception:
                logger.exception("following push failed for session %s", session_id)
            finally:
                _release(on_published)

        try:
            running: Optional[asyncio.AbstractEventLoop] = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        loop = self._loop
        if running is None and (loop is None or not loop.is_running()):
            if on_withheld is not None:
                on_withheld()
            return
        _hold(on_published)
        if running is not None:
            task = running.create_task(follow())
            self._push_followers.add(task)
            task.add_done_callback(self._push_followers.discard)
        else:
            asyncio.run_coroutine_threadsafe(follow(), loop)

    async def _push_published(self, session_id: str, ticket: str) -> bool:
        """Whether the push queued here under ``ticket`` published."""
        with self._push_follows_lock:
            follow = self._push_follows.pop(ticket, None)
        if follow is None:
            return False
        await follow.settled.wait()
        return bool(follow.published)

    def _queue_follow(
        self, on_published: Optional[Callable[[], None]], follow: bool
    ) -> Tuple[Optional[Callable[[], None]], str]:
        """The continuation a push queued here carries, and what accepting
        it returns: a ticket when another instance follows it."""
        if not follow:
            _hold(on_published)
            return on_published, _PUSH_QUEUED
        ticket = f"{_PUSH_QUEUED}:{uuid.uuid4().hex}"
        queued = _PushFollow()
        _hold(queued)
        with self._push_follows_lock:
            self._push_follows[ticket] = queued
            while len(self._push_follows) > _MAX_PUSH_FOLLOWS:
                del self._push_follows[next(iter(self._push_follows))]
        return queued, ticket

    def _push_command(
        self,
        session_id: str,
        command: Dict[str, Any],
        membership_applied: bool = False,
        follow: bool = False,
    ) -> Union[bool, str]:
        """``True`` once published, ``_PUSH_QUEUED`` (or a ticket for a push
        another instance ``follow``s) when accepted for later."""
        pending = _on_published.get()
        on_published = pending.pop() if pending else None
        # A follower's continuation is not here: the push came from elsewhere.
        follow = follow and pending is None
        if self.store.get(session_id) is None:
            return False
        try:
            running: Optional[asyncio.AbstractEventLoop] = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        loop = self._loop
        if loop is not None and loop.is_running() and running is not loop:
            # A producer off the loop (a node-create listener in a worker
            # thread) must not touch session state or the lock concurrently
            # with apply_ops: the push is accepted and applied on the loop.
            command = copy.deepcopy(command)
            on_published, accepted = self._queue_follow(on_published, follow)
            loop.call_soon_threadsafe(
                self._push_command_on_loop,
                session_id,
                command,
                on_published,
                membership_applied,
            )
            return accepted
        queue_name = f"session-push:{session_id}"
        if self._lock(session_id).locked() or any(
            task.get_name() == queue_name for task in self._pending_pushes
        ):
            # A synchronous producer cannot await the batch's persistence. Keep
            # the command alive and deliver it only after that batch commits or
            # rolls back, preserving op/command order for every subscriber.
            command = copy.deepcopy(command)
            on_published, accepted = self._queue_follow(on_published, follow)
            task = asyncio.get_running_loop().create_task(
                self._push_command_after_batch(
                    session_id, command, on_published, membership_applied
                ),
                name=queue_name,
            )
            self._pending_pushes.add(task)
            task.add_done_callback(self._pending_pushes.discard)
            return accepted
        return self._publish_command(
            session_id, command, on_published, membership_applied
        )

    def _push_command_on_loop(
        self,
        session_id: str,
        command: Dict[str, Any],
        on_published: Optional[Callable[[], None]],
        membership_applied: bool,
    ) -> None:
        try:
            self.push_command(
                session_id, command, on_published, membership_applied=membership_applied
            )
        except Exception:
            logger.exception("queued command failed for session %s", session_id)
        finally:
            _release(on_published)

    async def _push_command_after_batch(
        self,
        session_id: str,
        command: Dict[str, Any],
        on_published: Optional[Callable[[], None]] = None,
        membership_applied: bool = False,
    ) -> None:
        try:
            async with self._lock(session_id):
                self._publish_command(
                    session_id, command, on_published, membership_applied
                )
        except Exception:
            logger.exception("queued command failed for session %s", session_id)
        finally:
            _release(on_published)

    def _publish_command(
        self,
        session_id: str,
        command: Dict[str, Any],
        on_published: Optional[Callable[[], None]] = None,
        membership_applied: bool = False,
    ) -> bool:
        session = self.store.get(session_id)
        if session is None:
            return False
        if not membership_applied:
            self._apply_command_membership(session, command)
        self.bus.publish(session_id, {"type": "command", "command": command})
        if on_published is not None:
            on_published()
        return True

    def _apply_command_membership(
        self, session: Session, command: Dict[str, Any]
    ) -> None:
        """Apply a push's node membership here, so browsers only render it.

        The server is the only writer of membership: the resulting op reaches
        every subscriber before the command, and browsers never send
        membership back for what they render. A change is one activity record,
        attributed to the pusher.
        """
        result = command.get("result")
        if not isinstance(result, dict):
            return
        action = result.get("action")
        node_ids = [
            node["id"]
            for node in result.get("nodes") or []
            if isinstance(node, dict)
            and isinstance(node.get("id"), str)
            and node.get("type") != "Community"
            and (node.get("data") or {}).get("type") != "Community"
        ]
        agent_id = result.get("agent_id")
        actor = (
            f"{AUTO_ADD_ACTOR_PREFIX}{agent_id}"
            if command.get("tool") == "session_auto_add_agent"
            and isinstance(agent_id, str)
            and agent_id
            else "mcp-agent"
        )
        if action == "clear_visualization" and not node_ids:
            # A plain clear is recorded as what it removed, not as an empty
            # replace; a clear carrying nodes is a replace.
            self._remove_node_refs(
                session, actor, list(session.state.get("node_refs", []))
            )
        elif action in _REPLACING_ACTIONS:
            # Browsers swap the whole view for the result's nodes: one op,
            # carrying a loaded view's layout, applied all-or-nothing.
            op: Dict[str, Any] = {
                "op": "nodes_replaced",
                "node_ids": node_ids,
                "client_id": actor,
                **_pushed_view(result),
            }
            _check_op_image_sizes(op)
            for target in self.store.replaced_annotation_targets(session, op):
                holder = self.leases.snapshot(session.id).get(target)
                if holder is not None and holder != actor:
                    raise LeaseConflict(target, holder)
            self._apply_op_sync(
                session, session.id, actor, op, enforce_session_budgets=True
            )
        elif action in _ADDITIVE_ACTIONS and node_ids:
            self._add_node_refs(
                session,
                actor,
                node_ids,
                positions=_pushed_view(result).get("positions") or {},
            )

    # ---------------- summon to viewport ----------------

    @routed(WRITE)
    def summon_viewport(
        self, session_id: str, client_id: str, bounds: Any
    ) -> Dict[str, Any]:
        """Ask every client connected to ``session_id`` to frame ``bounds``.

        The browser path (REST ``/summon``): charged to the op bucket under the
        caller's ``client_id`` like ``/ops``, so summoning cannot be used to
        flood collaborators' cameras. The summoner is named by the display name
        its ``client_id`` joined the session's presence with; the request
        carries no free-text name. ``client_id`` is self-asserted, as it is for
        ``/ops``, so the name is a courtesy label, not an authenticated
        identity.

        Ephemeral by design: the event goes straight to the bus — no state
        change, no ``seq``, no ring entry — so a client joining later is not
        moved and a catch-up never replays it.

        Raises ``OpError`` for an invalid target, ``SessionNotFound`` for an
        unknown session (a summon never creates one) and ``RateLimited``.
        """
        target = self._check_summon(session_id, client_id, bounds)
        if not self._bucket.consume(client_id, 1.0):
            raise RateLimited()
        member = next(
            (
                m
                for m in self.presence.roster(session_id)
                if m.get("client_id") == client_id
            ),
            None,
        )
        return self._publish_summon(
            session_id,
            client_id,
            target,
            member.get("display_name") if member else None,
        )

    @routed(WRITE)
    def summon_viewport_sync(
        self,
        session_id: str,
        client_id: str,
        bounds: Any,
        *,
        display_name: Optional[str],
        rate_limit_label: Optional[str] = None,
    ) -> Dict[str, Any]:
        """``summon_viewport`` for the MCP tool path: charges ``_mcp_bucket``
        like every other synchronous MCP write, and names the summoner with the
        ``display_name`` the tool resolved."""
        target = self._check_summon(session_id, client_id, bounds)
        self._consume_mcp_budget(
            self._mcp_rate_limit_key(client_id, rate_limit_label), 1.0
        )
        return self._publish_summon(session_id, client_id, target, display_name)

    def _check_summon(
        self, session_id: str, client_id: str, bounds: Any
    ) -> Dict[str, float]:
        if not is_valid_session_id(session_id):
            raise SessionNotFound()
        if not isinstance(client_id, str) or not client_id:
            raise OpError("'client_id' is required")
        target = validate_summon_bounds(bounds)
        if self.store.get(session_id) is None:
            raise SessionNotFound()
        return target

    def _publish_summon(
        self,
        session_id: str,
        client_id: str,
        target: Dict[str, float],
        display_name: Optional[str],
    ) -> Dict[str, Any]:
        # Only the target and the summoner's name, plus the originating
        # client_id envelope every broadcast carries (the summoner's own
        # browser uses it to ignore its echo).
        self.bus.publish(
            session_id,
            {
                "type": "viewport_summoned",
                "client_id": client_id,
                "summoned_by": display_name,
                "bounds": target,
            },
        )
        return {
            "bounds": target,
            "connected_clients": self.presence.count(session_id),
        }


# Model-space coordinates are pixels at zoom 1; anything this far out is a
# caller error, not a region a canvas could usefully frame.
_SUMMON_MAX_COORDINATE = 1e7


def validate_summon_bounds(bounds: Any) -> Dict[str, float]:
    """Normalise a summon target ``{x, y, width, height}`` in model space.

    ``x``/``y`` is the region's top-left corner, the same convention as node
    positions in the layout contract. Every value must be a finite number
    within ``±_SUMMON_MAX_COORDINATE`` and the extent strictly positive, so
    every client — whatever its screen size — can fit the same region.
    """
    if not isinstance(bounds, dict):
        raise OpError("'bounds' must be an object with x, y, width and height")
    normalised: Dict[str, float] = {}
    for key in ("x", "y", "width", "height"):
        value = bounds.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise OpError(f"bounds.{key} must be a number")
        # Range-checked before float(): a JSON integer beyond float range
        # parses to a Python int that float() would refuse with OverflowError.
        if value != value or abs(value) > _SUMMON_MAX_COORDINATE:
            raise OpError(f"bounds.{key} must be a finite number")
        normalised[key] = float(value)
    if normalised["width"] <= 0 or normalised["height"] <= 0:
        raise OpError("bounds.width and bounds.height must be positive")
    return normalised
