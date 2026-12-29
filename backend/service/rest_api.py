"""
REST API router for graph operations.

Provides FastAPI routes that expose GraphService methods via HTTP endpoints.
This module handles HTTP-specific concerns like request/response formatting,
error handling, and route definitions.

Usage:
    from fastapi import FastAPI
    from backend.service import GraphService, create_rest_router
    from backend.core import GraphStorage

    app = FastAPI()
    storage = GraphStorage("graph.json")
    service = GraphService(storage)
    router = create_rest_router(service)
    app.include_router(router, prefix="/api")
"""

import asyncio
import json
import logging
import threading
from typing import (
    TYPE_CHECKING,
    Annotated,
    BinaryIO,
    Callable,
    List,
    Literal,
    Optional,
    Dict,
    Any,
    Union,
)
from urllib.parse import quote
from fastapi import (
    APIRouter,
    File,
    HTTPException,
    Query,
    Body,
    Request,
    Path,
    UploadFile,
)
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send
from pydantic import BaseModel, Field, RootModel, field_validator
from pydantic import ValidationError as PydanticValidationError

from backend.config.config_loader import (
    RestInterfaceConfig,
    get_export_file_stem,
    get_public_base_url,
    get_rest_interfaces,
)
from backend.core.attachment_store import copy_stream
from backend.core.attachment_types import TEXT_TYPES
from backend.core.image_ingest import (
    DEFAULT_MAX_SOURCE_IMAGE_BYTES,
    ImageFetchError,
    InvalidImageData,
    OptimizedImageTooLarge,
    SourceImageTooLarge,
    UnsupportedImageType,
    decode_image_data,
    fetch_image_bytes,
    optimize_image,
)
from backend.core.session_annotations import (
    annotation_type_of,
    build_annotation,
    is_generic_annotation,
)
from backend.core.storage_search import MATCH_MODE_SUBSTRING, validate_match_mode
from backend.runtime.authorization import use_request_authorization

from . import attachments as attachment_ops
from . import content_warnings, session_capture, templates
from .json_response import GraphJSONRoute
from .mutations import VALIDATION_ERROR_CODE
from .service import GraphService
from .staging import refusal_result, session_storage_error

if TYPE_CHECKING:
    from backend.agents.execution import ExecutionStore

logger = logging.getLogger(__name__)


def _lookup_rate_key(http_request: Request) -> str:
    """Return the real client IP to key the lookup rate limit on.

    Directly reached (``trusted_proxy_hops == 0``): the socket peer. Behind
    ``N`` trusted proxies: the ``N``-th entry from the right of
    ``X-Forwarded-For`` — the address the outermost trusted proxy recorded.
    Client-supplied entries sit further left and are ignored, so the key
    cannot be spoofed to mint a fresh per-source budget.
    """
    direct = http_request.client.host if http_request.client else "unknown"
    config = getattr(http_request.app.state, "config", None)
    trusted_hops = getattr(config, "trusted_proxy_hops", 0) or 0
    if trusted_hops <= 0:
        return direct
    forwarded = http_request.headers.get("x-forwarded-for")
    if not forwarded:
        return direct
    parts = [p.strip() for p in forwarded.split(",") if p.strip()]
    if not parts:
        return direct
    idx = max(0, len(parts) - trusted_hops)
    return parts[idx]


# ==================== Request/Response Models ====================


class ShapeLibraryCreateRequest(BaseModel):
    """A new saved shape; an owner or identity field is ignored."""

    key: str
    name: str
    definition: Dict[str, Any]


class UserPreferencesUpdateRequest(BaseModel):
    """Preferences to change; omitted keys keep their saved value."""

    hideClassicSurfaces: Optional[bool] = None


class ShapeLibraryEditRequest(BaseModel):
    """An edit of the reviewed revision, whose usage the user was warned of."""

    name: str
    definition: Dict[str, Any]
    expected_revision: int
    expected_usage: int
    expected_template_usage: int = 0
    expected_template_usage_token: Optional[str] = None


class SearchRequest(BaseModel):
    """Request model for search operations."""

    query: str = Field(..., description="Search text")
    node_types: Optional[List[str]] = Field(None, description="Filter by node types")
    limit: int = Field(50, ge=1, le=500, description="Max results")
    federation_depth: Optional[int] = Field(
        None, ge=1, le=9, description="Optional federated search depth"
    )
    tags_any: Optional[List[str]] = Field(
        None, description="Keep nodes carrying at least one of these tags (OR)"
    )
    tags_all: Optional[List[str]] = Field(
        None, description="Keep nodes carrying every one of these tags (AND)"
    )
    tags_none: Optional[List[str]] = Field(
        None, description="Drop nodes carrying any of these tags (exclude)"
    )
    metadata_filters: Optional[List[Dict[str, Any]]] = Field(
        None,
        description=(
            "Generic metadata filters, each "
            '{"key": str, "values": [...], "match": "any"|"all"|"none"}'
        ),
    )
    include_archived: bool = Field(
        False,
        description="When false (default) archived nodes and edges are excluded",
    )
    semantic: bool = Field(
        False,
        description=(
            "When true, rank results by embedding meaning instead of lexical "
            "substring matching. A query other than '' or '*' that matches no "
            "local node of the requested types (archived nodes count only with "
            "include_archived) falls back to semantic ranking for local results. "
            "The check runs before tag, metadata and access filters, so a match "
            "those filters remove gets no fallback."
        ),
    )
    match_mode: str = Field(
        MATCH_MODE_SUBSTRING,
        description=(
            "Lexical match mode: 'substring' (default) requires the whole query "
            "verbatim; 'any_term' matches nodes containing any of the query's "
            "distinct whitespace-separated terms, and a repeated term counts "
            "once. Applies to local and federated results alike; semantic=true "
            "replaces it for local results only, since federated results are "
            "always matched lexically."
        ),
    )

    @field_validator("match_mode")
    @classmethod
    def _validate_match_mode(cls, value: str) -> str:
        """Reject an unsupported mode as a 422 rather than a 500 from the core."""
        return validate_match_mode(value)


class RelatedNodesRequest(BaseModel):
    """Request model for related nodes query."""

    node_id: str = Field(..., description="Starting node ID")
    relationship_types: Optional[List[str]] = Field(
        None, description="Filter by relationship types"
    )
    depth: int = Field(1, ge=1, le=5, description="Traversal depth")
    include_archived: bool = Field(
        False,
        description="When false (default) archived edges and neighbour nodes are excluded",
    )


class SimilarNodesRequest(BaseModel):
    """Request model for similarity search."""

    name: str = Field(..., description="Name to search for")
    node_type: Optional[str] = Field(None, description="Filter by node type")
    threshold: float = Field(0.7, ge=0.0, le=1.0, description="Similarity threshold")
    limit: int = Field(5, ge=1, le=50, description="Max results")


class SimilarNodesBatchRequest(BaseModel):
    """Request model for batch similarity search."""

    names: List[str] = Field(..., description="Names to search for")
    node_type: Optional[str] = Field(None, description="Filter by node type")
    threshold: float = Field(0.7, ge=0.0, le=1.0, description="Similarity threshold")
    limit: int = Field(5, ge=1, le=50, description="Max results per name")


class AddNodesRequest(BaseModel):
    """Request model for adding nodes."""

    nodes: List[Dict[str, Any]] = Field(..., description="Nodes to add")
    edges: List[Dict[str, Any]] = Field(
        default_factory=list, description="Edges to add"
    )
    expect_absent: bool = Field(
        False,
        description=(
            "Every create expects no entity with its id to exist; otherwise "
            "nothing is added and the request fails with 409 "
            "entity_revision_conflict."
        ),
    )
    # Event context (optional, for webhooks/loop prevention)
    event_origin: Optional[str] = Field(
        None, description="Source of mutation (web-ui, mcp, system, agent:<id>)"
    )
    event_session_id: Optional[str] = Field(
        None, description="Session ID for loop prevention"
    )
    event_correlation_id: Optional[str] = Field(
        None, description="Correlation ID for chaining events"
    )
    expected_session_seq: Optional[int] = Field(
        None,
        description=(
            "In a session (x-communityoverview-session-id): the session sequence "
            "number the write expects; a mismatch is session_seq_conflict"
        ),
    )


class UpdateNodeRequest(BaseModel):
    """Request model for updating a node."""

    updates: Dict[str, Any] = Field(..., description="Fields to update")
    metadata_merge: bool = Field(
        False,
        description=(
            "When True, merge the `metadata` object field-by-field onto the "
            "node's existing metadata (a null value removes a key) instead of "
            "replacing the whole object. Default False keeps replace semantics."
        ),
    )
    expected_updated_at: Optional[str] = Field(
        None,
        description=(
            "Optimistic-concurrency guard: the `updated_at` the caller last read. "
            "The update is rejected with 409 if the node changed since then."
        ),
    )
    expected_revision: Optional[int] = Field(
        None,
        ge=0,
        description=(
            "The node's `revision` as the caller last read it. The update is "
            "rejected with 409 entity_revision_conflict if it has moved."
        ),
    )
    # Event context (optional, for webhooks/loop prevention)
    event_origin: Optional[str] = Field(
        None, description="Source of mutation (web-ui, mcp, system, agent:<id>)"
    )
    event_session_id: Optional[str] = Field(
        None, description="Session ID for loop prevention"
    )
    event_correlation_id: Optional[str] = Field(
        None, description="Correlation ID for chaining events"
    )
    expected_session_seq: Optional[int] = Field(
        None,
        description=(
            "In a session (x-communityoverview-session-id): the session sequence "
            "number the write expects; a mismatch is session_seq_conflict"
        ),
    )


class DeleteNodesRequest(BaseModel):
    """Request model for deleting nodes."""

    node_ids: List[str] = Field(
        ..., max_length=10, description="Node IDs to delete (max 10)"
    )
    confirmed: bool = Field(False, description="Confirmation flag")
    expected_revisions: Optional[Dict[str, Annotated[int, Field(ge=0)]]] = Field(
        None,
        max_length=10,
        description=(
            "Node id -> the revision it must still have. Any mismatch deletes "
            "nothing and fails with 409 entity_revision_conflict."
        ),
    )
    # Event context (optional, for webhooks/loop prevention)
    event_origin: Optional[str] = Field(
        None, description="Source of mutation (web-ui, mcp, system, agent:<id>)"
    )
    event_session_id: Optional[str] = Field(
        None, description="Session ID for loop prevention"
    )
    event_correlation_id: Optional[str] = Field(
        None, description="Correlation ID for chaining events"
    )
    expected_session_seq: Optional[int] = Field(
        None,
        description=(
            "In a session (x-communityoverview-session-id): the session sequence "
            "number the write expects; a mismatch is session_seq_conflict"
        ),
    )


class ArchiveNodesRequest(BaseModel):
    """Request model for archiving/unarchiving nodes."""

    node_ids: List[str] = Field(..., description="Node IDs to archive/unarchive")
    archived: bool = Field(
        True, description="True to archive (hide), False to unarchive (restore)"
    )
    event_origin: Optional[str] = Field(None, description="Source of mutation")
    event_session_id: Optional[str] = Field(
        None, description="Session ID for loop prevention"
    )
    event_correlation_id: Optional[str] = Field(
        None, description="Correlation ID for chaining events"
    )
    expected_session_seq: Optional[int] = Field(
        None,
        description=(
            "In a session (x-communityoverview-session-id): the session sequence "
            "number the write expects; a mismatch is session_seq_conflict"
        ),
    )


class ArchiveEdgesRequest(BaseModel):
    """Request model for archiving/unarchiving edges."""

    edge_ids: List[str] = Field(..., description="Edge IDs to archive/unarchive")
    archived: bool = Field(
        True, description="True to archive (hide), False to unarchive (restore)"
    )
    event_origin: Optional[str] = Field(None, description="Source of mutation")
    event_session_id: Optional[str] = Field(
        None, description="Session ID for loop prevention"
    )
    event_correlation_id: Optional[str] = Field(
        None, description="Correlation ID for chaining events"
    )
    expected_session_seq: Optional[int] = Field(
        None,
        description=(
            "In a session (x-communityoverview-session-id): the session sequence "
            "number the write expects; a mismatch is session_seq_conflict"
        ),
    )


class AddEdgeRequest(BaseModel):
    """Request model for adding a single edge."""

    source: str = Field(..., description="Source node ID")
    target: str = Field(..., description="Target node ID")
    type: Optional[str] = Field(
        None, description="Relationship type (optional, defaults to RELATES_TO)"
    )
    label: Optional[str] = Field(None, description="Free-text label (optional)")
    event_origin: Optional[str] = Field(None, description="Source of mutation")
    event_session_id: Optional[str] = Field(
        None, description="Session ID for loop prevention"
    )
    event_correlation_id: Optional[str] = Field(
        None, description="Correlation ID for chaining events"
    )
    expected_session_seq: Optional[int] = Field(
        None,
        description=(
            "In a session (x-communityoverview-session-id): the session sequence "
            "number the write expects; a mismatch is session_seq_conflict"
        ),
    )


class UpdateEdgeRequest(BaseModel):
    """Request model for updating an edge."""

    updates: Dict[str, Any] = Field(
        ..., description="Fields to update (type, label, metadata)"
    )
    expected_revision: Optional[int] = Field(
        None,
        ge=0,
        description="The edge's `revision` as last read; 409 if it has moved.",
    )
    event_origin: Optional[str] = Field(None, description="Source of mutation")
    event_session_id: Optional[str] = Field(
        None, description="Session ID for loop prevention"
    )
    event_correlation_id: Optional[str] = Field(
        None, description="Correlation ID for chaining events"
    )
    expected_session_seq: Optional[int] = Field(
        None,
        description=(
            "In a session (x-communityoverview-session-id): the session sequence "
            "number the write expects; a mismatch is session_seq_conflict"
        ),
    )


class DeleteEdgeRequest(BaseModel):
    """Request model for deleting a single edge."""

    expected_revision: Optional[int] = Field(
        None,
        ge=0,
        description="The edge's `revision` as last read; 409 if it has moved.",
    )
    event_origin: Optional[str] = Field(None, description="Source of mutation")
    event_session_id: Optional[str] = Field(
        None, description="Session ID for loop prevention"
    )
    event_correlation_id: Optional[str] = Field(
        None, description="Correlation ID for chaining events"
    )
    expected_session_seq: Optional[int] = Field(
        None,
        description=(
            "In a session (x-communityoverview-session-id): the session sequence "
            "number the write expects; a mismatch is session_seq_conflict"
        ),
    )


class ResolveTeleportRequest(BaseModel):
    """Request model for resolving the route to a node's source graph."""

    node_id: str = Field(..., description="Local or federated node ID")
    session_id: Optional[str] = Field(
        None, description="Session to offer as the way back"
    )
    search_query: Optional[str] = Field(
        None, description="Search context to carry into the source graph"
    )


class AdoptFederatedNodeRequest(BaseModel):
    """Request model for adopting a federated cached node into local graph."""

    federated_node_id: str = Field(..., description="Federated cached node ID")
    local_name: Optional[str] = Field(None, description="Optional local name override")
    relationship_type: str = Field("ADOPTED_FROM", description="Lineage relation type")
    create_new_copy: bool = Field(
        False, description="Create a new local copy even if already adopted"
    )
    event_origin: Optional[str] = Field(None, description="Source of mutation")
    event_session_id: Optional[str] = Field(
        None, description="Session ID for loop prevention"
    )
    event_correlation_id: Optional[str] = Field(
        None, description="Correlation ID for chaining events"
    )
    expected_session_seq: Optional[int] = Field(
        None,
        description=(
            "In a session (x-communityoverview-session-id): the session sequence "
            "number the write expects; a mismatch is session_seq_conflict"
        ),
    )


class CreateSessionRequest(BaseModel):
    """Request model for creating a shared session."""

    name: Optional[str] = Field(
        None, max_length=200, description="Optional session name"
    )
    write_mode: Optional[str] = Field(
        None,
        description=(
            "direct or staged; omitted, the session takes the graph default "
            "(SESSION_WRITE_MODE_DEFAULT)"
        ),
    )


class CopySessionRequest(BaseModel):
    """Request model for copying a shared session."""

    name: Optional[str] = Field(
        None,
        min_length=1,
        max_length=200,
        description='Name for the copy; omitted, "Copy of <source name>"',
    )


class MergeStagedRequest(BaseModel):
    """Request model for merging a staged session's changes (§11)."""

    merge_id: str = Field(
        ...,
        min_length=1,
        max_length=512,
        description="Caller-chosen id; repeating it returns the first result",
    )
    entries: Union[Literal["all"], List[Dict[str, Any]]] = Field(
        "all", description="'all', or a list of {kind, entity_id}"
    )
    resolutions: Optional[List[Dict[str, Any]]] = Field(
        None,
        description=(
            "Per entry: {kind, entity_id, choice: take_session | keep_main | "
            "as_new | manual, values: {field: value} for manual}"
        ),
    )


# One recents panel's worth; each id costs one session-lookup token.
STAGED_COUNTS_MAX_SESSIONS = 20
# Lookup tokens a counts batch must leave behind, so badges never starve
# opening a session (GET /api/sessions/{id}, the stream handshake).
STAGED_COUNTS_LOOKUP_RESERVE = 20


class StagedCountsRequest(BaseModel):
    """Request model for the staged-change counts of named sessions (§10.1)."""

    session_ids: List[str] = Field(
        ...,
        max_length=STAGED_COUNTS_MAX_SESSIONS,
        description="Session ids the caller already holds (its recents)",
    )


class DiscardStagedRequest(BaseModel):
    """Request model for discarding a staged session's changes (§12)."""

    entries: Union[Literal["all"], List[Dict[str, Any]]] = Field(
        "all", description="'all', or a list of {kind, entity_id}"
    )


class RenameSessionRequest(BaseModel):
    """Request model for renaming a shared session."""

    name: Optional[str] = Field(
        None, max_length=200, description="New session name (or null to clear)"
    )
    client_id: Optional[str] = Field(
        None,
        max_length=100,
        description="Renaming client id (attributes the op; defaults server-side)",
    )
    write_mode: Optional[str] = Field(
        None,
        description=(
            "Switch the session to this write mode: only direct -> staged is "
            "allowed (staged -> direct is write_mode_irreversible)"
        ),
    )


class SessionOpsRequest(BaseModel):
    """Request model for a batch of session ops."""

    client_id: str = Field(
        ..., min_length=1, max_length=100, description="Originating client id"
    )
    base_seq: Optional[int] = Field(
        None, description="Client's last-known seq (informational)"
    )
    appearance_version: Optional[int] = Field(None, strict=True)
    ops: List[Dict[str, Any]] = Field(..., description="Ordered ops to apply")


class SummonViewportRequest(BaseModel):
    """Request model for summoning a session's clients to a model-space region."""

    client_id: str = Field(
        ..., min_length=1, max_length=100, description="Summoning client id"
    )
    # Any, not a dict type: the manager validates the shape, so a non-object
    # is the same 400 as any other invalid bounds rather than a 422.
    bounds: Any = Field(
        ...,
        description="Model-space region {x, y, width, height}; x/y is top-left",
    )


class UndoSessionActionRequest(BaseModel):
    """Request model for undoing a session actor's latest eligible action."""

    client_id: str = Field(
        ..., min_length=1, max_length=100, description="Requesting actor's client id"
    )
    appearance_version: Optional[int] = Field(None, strict=True)
    expected_revision: Optional[int] = Field(
        None, description="Client's last-known seq; conflicts if the session moved on"
    )
    activity_id: Optional[str] = Field(
        None,
        min_length=1,
        max_length=64,
        description="Undo this record (own or the assistant's) instead of the latest",
    )


class IngestSessionImageRequest(BaseModel):
    """Request model for the human clipboard-paste / file-upload image GUI.

    Mirrors the MCP ``create_image_annotation`` tool's inputs (same underlying
    ``image_ingest``/``upsert_image_annotation`` pipeline — see
    ``_register_session_endpoints``'s ``ingest_session_image`` handler), so a
    human pasting or dropping an image on the canvas goes through the same
    validated, budget-enforced ingest as an MCP agent.
    """

    client_id: str = Field(
        ..., min_length=1, max_length=100, description="Pasting browser's client id"
    )
    x: float
    y: float
    image_data: Optional[str] = Field(
        None, description="Image bytes as a data: URL or bare base64"
    )
    image_url: Optional[str] = Field(
        None, description="http(s) URL to fetch server-side, exactly once"
    )
    w: Optional[float] = None
    h: Optional[float] = None
    rotation: Optional[float] = None
    alt: Optional[str] = None
    style: Optional[Dict[str, Any]] = None
    z: Optional[float] = None
    locked: bool = False
    annotation_id: Optional[str] = None
    expected_revision: Optional[int] = None


async def _stream_library_revision(session_manager) -> Optional[int]:
    """Read the shape library revision off the event loop (catch_up carries it)."""
    if getattr(session_manager, "shape_library", None) is None:
        return None
    return await asyncio.to_thread(session_manager.library_revision)


def _resolve_stream_event(
    event: Dict[str, Any],
    session_manager,
    session_id: str,
    library_revision: Optional[int] = None,
) -> Dict[str, Any]:
    """Translate a slow-consumer resync sentinel into a fresh full snapshot.

    ``InProcessEventBus.publish`` drops a subscriber's backlog and enqueues a
    ``{"type": "resync"}`` sentinel when that subscriber's queue overflows
    (session_hub.py). Forwarding the sentinel verbatim left the client with no
    way to recover (design §8.1 R2); translating it into a real ``catch_up``
    snapshot here reuses the client's existing "second snapshot means resync"
    handling (`sessionSyncClient.js`), so no wire format or client change is
    needed.
    """
    if event.get("type") == "resync":
        return session_manager.catch_up(session_id, None, library_revision)
    return event


# Stable marker distinct from any real browser `graph_client_id` (see
# frontend/web/src/services/api.js's getClientId), attributing a human GUI
# image-ingest op's SSE broadcast the same way _MCP_LAYOUT_CLIENT_ID in
# mcp_tools.py attributes an MCP agent's writes. sessionSyncClient.js drops the
# SSE echo of an op carrying the sender's own client_id (standard "don't
# re-apply your own optimistic update" behaviour) — but this op is a server
# round-trip (validate/optimize/embed), so the pasting browser must see the
# server's actual outcome over the normal SSE channel, not a client-side
# guess. Sending the op back under the browser's own client_id would make
# that echo indistinguishable from a self-authored op and it would be
# silently dropped, so a distinct marker is required, not optional.
_HUMAN_IMAGE_INGEST_CLIENT_ID = "human-image-ingest"

# Sanity ceiling for the raw HTTP body of one ``POST .../annotations/image``
# request, checked from ``Content-Length`` (and, as a backstop, the actual
# buffered body) before any parsing happens — mirrors why
# ``apply_session_ops`` needs the same kind of pre-parse check just above: a
# typed Pydantic body parameter lets FastAPI/Starlette read and fully parse
# the request before this handler, or image_ingest's own size checks, ever
# run, so an oversized payload would be fully buffered regardless of what
# decode_image_data later rejects. The legitimate ceiling is a base64
# ``image_data`` payload of the largest accepted source image
# (``DEFAULT_MAX_SOURCE_IMAGE_BYTES``, 20MB): base64's 4/3 expansion plus the
# surrounding JSON puts a real request at roughly 27MB, so this cap uses a
# clean 2x multiple of the source limit for headroom — comfortably above
# that so this early, coarse check cannot itself reject a legitimate upload.
# ``decode_image_data`` still enforces the tight, exact bound once the body
# is parsed.
_MAX_IMAGE_INGEST_BODY_BYTES = 2 * DEFAULT_MAX_SOURCE_IMAGE_BYTES


def _fetch_and_optimize_image(image_data: Optional[str], image_url: Optional[str]):
    """Run the blocking fetch/decode/optimize steps of image ingest.

    Both a URL fetch (network I/O, up to the ingest module's own timeout) and
    Pillow's decode/re-encode (CPU-bound) are synchronous; the caller runs this
    via ``asyncio.to_thread`` so a slow or malicious ``image_url`` cannot stall
    the event loop for every other request. Mirrors the MCP
    ``create_image_annotation`` tool's ingest call exactly, so REST and MCP
    share one ingest path (backend/service/mcp_tools.py).
    """
    raw = (
        fetch_image_bytes(image_url)
        if image_url is not None
        else decode_image_data(image_data)
    )
    return optimize_image(raw)


# A direct write's refusal (docs/SESSION_OVERLAY_CONTRACT.md §16.3) and the
# status it is answered with.
_WRITE_ERROR_STATUS = {
    "entity_revision_conflict": 409,
    "write_failed": 502,
    "write_outcome_unknown": 503,
    "storage_error": 503,
    # A write made in a session (§9, §16.3).
    "session_not_found": 404,
    "session_not_supported": 400,
    "session_mismatch": 400,
    "session_seq_conflict": 409,
    "session_seq_without_session": 400,
    "layer_full": 422,
    "staged_unsupported": 422,
    "invalid_entity": 400,
    "busy": 409,
    attachment_ops.SKILL_LOCKED: 409,
}


# The refusals of the review, merge and discard routes (§16.3), beyond those of
# a write, and the status each is answered with.
_STAGED_REFUSAL_STATUS = {
    **_WRITE_ERROR_STATUS,
    "session_not_staged": 409,
    "merge_blocked": 409,
    "merge_raced": 409,
    "merge_incomplete": 422,
    "merge_id_taken": 409,
    "invalid_merge_request": 422,
    "validation_error": 422,
}


def _staged_answer(result: Dict[str, Any]) -> Dict[str, Any]:
    """A staged-changes route's result, or the HTTP refusal it stands for:
    the code, message and the data needed to act on it, under ``detail``."""
    _raise_for_access_denied(result)
    if result.get("success") is False:
        status = _STAGED_REFUSAL_STATUS.get(result.get("error"), 400)
        raise HTTPException(
            status_code=status,
            detail={k: v for k, v in result.items() if k != "success"},
        )
    return result


# The refusals of a request naming a session it cannot act in (§16.3).
_SESSION_REFUSALS = frozenset(
    {
        "session_not_found",
        "session_not_supported",
        "session_mismatch",
        "staged_unsupported",
    }
)


def _raise_for_access_denied(result: Dict[str, Any]) -> None:
    """Raise for a refusal the generic status checks would misreport: access
    denied, and a write refused by its expectation or by the store."""
    if result.get("error_code") == "access_denied":
        raise HTTPException(
            status_code=403, detail=result.get("message") or result.get("error")
        )
    status = _WRITE_ERROR_STATUS.get(result.get("error"))
    if status is not None and result.get("success") is False:
        detail = {
            key: result[key]
            for key in (
                "error",
                "message",
                "entity_kind",
                "entity_id",
                "current_revision",
                "expected_session_seq",
                "session_seq",
                "limit",
            )
            if key in result
        }
        raise HTTPException(status_code=status, detail=detail)


def _raise_for_invalid_update(result: Dict[str, Any]) -> None:
    """A refused update body is 422; only an absent entity stays 404. Runs after
    `_raise_for_access_denied`, and the mutation checks access before it looks
    the entity up, so the status never tells an unauthorized caller anything."""
    if result.get("success") is False and result.get("error_code") == (
        VALIDATION_ERROR_CODE
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                {
                    "message": result.get("error") or result.get("message"),
                    "agent_mode_error": result["agent_mode_error"],
                }
                if result.get("agent_mode_error")
                else result.get("error") or result.get("message")
            ),
        )


async def _read_body_within_cap(
    http_request: Request, max_bytes: int, oversized_detail: str
) -> bytes:
    """Read a request body, rejecting early once it is known to exceed ``max_bytes``.

    Used by routes that take their body as a raw ``Request`` instead of a typed
    Pydantic parameter specifically so this check can run *before* the request is
    buffered — a typed body parameter would let FastAPI/Starlette read and
    parse the whole thing first, defeating the point of a pre-parse cap.

    Checks the declared ``Content-Length`` header first, so a wildly
    oversized request is rejected without ever being read into memory; then
    checks the streamed length as a backstop for a request whose
    header is missing, absent, or understates the truth (e.g. chunked
    transfer-encoding, or a client that simply lies).
    """
    content_length = http_request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError:
            declared_length = None
        if declared_length is not None and declared_length > max_bytes:
            raise HTTPException(status_code=413, detail=oversized_detail)
    chunks = []
    size = 0
    async for chunk in http_request.stream():
        size += len(chunk)
        if size > max_bytes:
            raise HTTPException(status_code=413, detail=oversized_detail)
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_body_or_422(model_cls, body: bytes, *, include_input: bool = True):
    """Parse ``body`` as ``model_cls``, matching FastAPI's default 422 shape.

    Automatic body validation no longer runs once the route takes a raw
    ``Request`` (see ``_read_body_within_cap``), so this reproduces it: a
    list of error dicts, the same shape ``RequestValidationError`` produces.
    JSON decoding failures omit the uploaded body from the error response.
    """
    try:
        # Match FastAPI's JSON decoding before model validation. Pydantic's
        # JSON parser rejects escaped lone surrogates and caps nesting below
        # the graph service's metadata limit.
        decoded = json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(
            status_code=422,
            detail=[{"type": "json_invalid", "loc": [], "msg": f"Invalid JSON: {exc}"}],
        ) from exc
    try:
        return model_cls.model_validate(decoded)
    except PydanticValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=jsonable_encoder(exc.errors(include_input=include_input)),
        )


# ==================== Route Registration Helpers ====================


def _register_search_endpoints(router: APIRouter, service: GraphService) -> None:
    @router.post("/search")
    async def search_graph(
        request: SearchRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Search for nodes in the graph based on text query."""
        with use_request_authorization(headers=http_request.headers):
            result = service.search_graph(
                query=request.query,
                node_types=request.node_types,
                limit=request.limit,
                federation_depth=request.federation_depth,
                tags_any=request.tags_any,
                tags_all=request.tags_all,
                tags_none=request.tags_none,
                metadata_filters=request.metadata_filters,
                include_archived=request.include_archived,
                semantic=request.semantic,
                match_mode=request.match_mode,
            )
        _raise_for_access_denied(result)
        return result

    @router.get("/nodes/{node_id}")
    async def get_node_details(node_id: str, request: Request) -> Dict[str, Any]:
        """Get complete information about a specific node."""
        with use_request_authorization(headers=request.headers):
            result = service.get_node_details(node_id)
        _raise_for_access_denied(result)
        if not result.get("success", True):
            status_code = 404 if result.get("error") else 400
            raise HTTPException(
                status_code=status_code,
                detail=result.get("error") or result.get("message"),
            )
        return result

    @router.post("/nodes/{node_id}/related")
    async def get_related_nodes(
        node_id: str,
        request: Request,
        relationship_types: Optional[List[str]] = Body(None),
        depth: int = Body(1, ge=1, le=5),
        include_archived: bool = Body(False),
    ) -> Dict[str, Any]:
        """Get nodes connected to the given node."""
        with use_request_authorization(headers=request.headers):
            result = service.get_related_nodes(
                node_id=node_id,
                relationship_types=relationship_types,
                depth=depth,
                include_archived=include_archived,
            )
        _raise_for_access_denied(result)
        return result


def _register_similarity_endpoints(router: APIRouter, service: GraphService) -> None:
    @router.post("/similar")
    async def find_similar_nodes(
        request: SimilarNodesRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Find similar nodes based on name (for duplicate detection)."""
        with use_request_authorization(headers=http_request.headers):
            result = service.find_similar_nodes(
                name=request.name,
                node_type=request.node_type,
                threshold=request.threshold,
                limit=request.limit,
            )
        _raise_for_access_denied(result)
        return result

    @router.post("/similar/batch")
    async def find_similar_nodes_batch(
        request: SimilarNodesBatchRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Find similar nodes for multiple names at once."""
        with use_request_authorization(headers=http_request.headers):
            result = service.find_similar_nodes_batch(
                names=request.names,
                node_type=request.node_type,
                threshold=request.threshold,
                limit=request.limit,
            )
        _raise_for_access_denied(result)
        return result

    @router.post("/federation/teleport")
    async def resolve_teleport(
        request: ResolveTeleportRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Resolve the canonical route from a node to its source graph."""
        with use_request_authorization(headers=http_request.headers):
            result = service.resolve_teleport(
                node_id=request.node_id,
                session_id=request.session_id or "",
                search_query=request.search_query or "",
                local_gui_url=get_public_base_url(),
            )
        _raise_for_access_denied(result)
        return result

    @router.post("/federation/adopt")
    async def adopt_federated_node(
        request: AdoptFederatedNodeRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Adopt (clone) a federated cached node into local graph."""
        with use_request_authorization(headers=http_request.headers):
            result = service.adopt_federated_node(
                federated_node_id=request.federated_node_id,
                local_name=request.local_name,
                relationship_type=request.relationship_type,
                create_new_copy=request.create_new_copy,
                event_origin=request.event_origin,
                event_session_id=request.event_session_id,
                event_correlation_id=request.event_correlation_id,
                expected_session_seq=request.expected_session_seq,
            )
        _raise_for_access_denied(result)
        if not result.get("success", True):
            raise HTTPException(
                status_code=400, detail=result.get("message", "Adoption failed")
            )
        return result


def _register_node_crud_endpoints(router: APIRouter, service: GraphService) -> None:
    @router.post("/nodes")
    async def add_nodes(
        request: AddNodesRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Add new nodes and edges to the graph."""
        with use_request_authorization(headers=http_request.headers):
            result = service.add_nodes(
                nodes=request.nodes,
                edges=request.edges,
                event_origin=request.event_origin,
                event_session_id=request.event_session_id,
                event_correlation_id=request.event_correlation_id,
                expected_session_seq=request.expected_session_seq,
                expect_absent=request.expect_absent,
            )
        _raise_for_access_denied(result)
        if not result.get("success", True):
            raise HTTPException(
                status_code=400,
                detail=(
                    {
                        "message": result.get("message"),
                        "agent_mode_error": result["agent_mode_error"],
                    }
                    if result.get("agent_mode_error")
                    else result.get("message")
                ),
            )
        return result

    @router.patch("/nodes/{node_id}")
    async def update_node(
        node_id: str, request: UpdateNodeRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Update an existing node."""
        with use_request_authorization(headers=http_request.headers):
            result = service.update_node(
                node_id,
                request.updates,
                event_origin=request.event_origin,
                event_session_id=request.event_session_id,
                event_correlation_id=request.event_correlation_id,
                expected_session_seq=request.expected_session_seq,
                metadata_merge=request.metadata_merge,
                expected_updated_at=request.expected_updated_at,
                expected_revision=request.expected_revision,
            )
        _raise_for_access_denied(result)
        if result.get("conflict"):
            raise HTTPException(status_code=409, detail=result.get("error"))
        _raise_for_invalid_update(result)
        if not result.get("success", True):
            raise HTTPException(status_code=404, detail=result.get("error"))
        return result

    @router.delete("/nodes")
    async def delete_nodes(
        request: DeleteNodesRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Delete nodes from the graph (max 10 at a time)."""
        with use_request_authorization(headers=http_request.headers):
            result = service.delete_nodes(
                node_ids=request.node_ids,
                confirmed=request.confirmed,
                event_origin=request.event_origin,
                event_session_id=request.event_session_id,
                event_correlation_id=request.event_correlation_id,
                expected_session_seq=request.expected_session_seq,
                expected_revisions=request.expected_revisions,
            )
        _raise_for_access_denied(result)
        if not result.get("success", True):
            raise HTTPException(status_code=400, detail=result.get("message"))
        return result

    @router.post("/nodes/archive")
    async def archive_nodes(
        request: ArchiveNodesRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Archive or unarchive nodes (hide-by-default vs. permanent delete)."""
        with use_request_authorization(headers=http_request.headers):
            archive = (
                service.archive_nodes if request.archived else service.unarchive_nodes
            )
            result = archive(
                node_ids=request.node_ids,
                event_origin=request.event_origin,
                event_session_id=request.event_session_id,
                event_correlation_id=request.event_correlation_id,
                expected_session_seq=request.expected_session_seq,
            )
        _raise_for_access_denied(result)
        if not result.get("success", True):
            raise HTTPException(status_code=400, detail=result.get("message"))
        return result


def _register_edge_crud_endpoints(router: APIRouter, service: GraphService) -> None:
    @router.post("/edges")
    async def add_edge(
        request: AddEdgeRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Add a single edge between existing nodes. Type is optional (defaults to RELATES_TO)."""
        with use_request_authorization(headers=http_request.headers):
            result = service.add_edge(
                source=request.source,
                target=request.target,
                type=request.type,
                label=request.label,
                event_origin=request.event_origin,
                event_session_id=request.event_session_id,
                event_correlation_id=request.event_correlation_id,
                expected_session_seq=request.expected_session_seq,
            )
        _raise_for_access_denied(result)
        if not result.get("success", True):
            raise HTTPException(status_code=400, detail=result.get("message"))
        return result

    @router.patch("/edges/{edge_id}")
    async def update_edge(
        edge_id: str, request: UpdateEdgeRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Update an existing edge (type, label, metadata)."""
        with use_request_authorization(headers=http_request.headers):
            result = service.update_edge(
                edge_id,
                request.updates,
                event_origin=request.event_origin,
                event_session_id=request.event_session_id,
                event_correlation_id=request.event_correlation_id,
                expected_session_seq=request.expected_session_seq,
                expected_revision=request.expected_revision,
            )
        _raise_for_access_denied(result)
        _raise_for_invalid_update(result)
        if not result.get("success", True):
            raise HTTPException(status_code=404, detail=result.get("error"))
        return result

    @router.delete("/edges/{edge_id}")
    async def delete_edge(
        edge_id: str,
        http_request: Request,
        request: Optional[DeleteEdgeRequest] = Body(None),
    ) -> Dict[str, Any]:
        """Delete a single edge."""
        with use_request_authorization(headers=http_request.headers):
            result = service.delete_edge(
                edge_id,
                event_origin=request.event_origin if request else None,
                event_session_id=request.event_session_id if request else None,
                event_correlation_id=request.event_correlation_id if request else None,
                expected_session_seq=(
                    request.expected_session_seq if request else None
                ),
                expected_revision=request.expected_revision if request else None,
            )
        _raise_for_access_denied(result)
        if not result.get("success", True):
            raise HTTPException(status_code=404, detail=result.get("error"))
        return result

    @router.post("/edges/archive")
    async def archive_edges(
        request: ArchiveEdgesRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Archive or unarchive edges (hide-by-default vs. permanent delete)."""
        with use_request_authorization(headers=http_request.headers):
            archive = (
                service.archive_edges if request.archived else service.unarchive_edges
            )
            result = archive(
                edge_ids=request.edge_ids,
                event_origin=request.event_origin,
                event_session_id=request.event_session_id,
                event_correlation_id=request.event_correlation_id,
                expected_session_seq=request.expected_session_seq,
            )
        _raise_for_access_denied(result)
        if not result.get("success", True):
            raise HTTPException(status_code=400, detail=result.get("message"))
        return result


def _register_history_endpoints(router: APIRouter, service: GraphService) -> None:
    @router.get("/history")
    async def get_graph_history(
        request: Request,
        limit: int = Query(50, ge=1, le=500, description="Max entries to return"),
        offset: int = Query(0, ge=0, description="Number of entries to skip"),
    ) -> Dict[str, Any]:
        """Get recent graph mutation history (newest first)."""
        with use_request_authorization(headers=request.headers):
            result = service.get_graph_history(limit=limit, offset=offset)
        _raise_for_access_denied(result)
        return result

    @router.get("/nodes/{node_id}/history")
    async def get_node_history(
        node_id: str,
        request: Request,
        limit: int = Query(50, ge=1, le=500, description="Max entries to return"),
        offset: int = Query(0, ge=0, description="Number of entries to skip"),
    ) -> Dict[str, Any]:
        """Get mutation history for a single node (newest first)."""
        with use_request_authorization(headers=request.headers):
            result = service.get_node_history(node_id, limit=limit, offset=offset)
        _raise_for_access_denied(result)
        return result

    @router.get("/edges/{edge_id}/history")
    async def get_edge_history(
        edge_id: str,
        request: Request,
        limit: int = Query(50, ge=1, le=500, description="Max entries to return"),
        offset: int = Query(0, ge=0, description="Number of entries to skip"),
    ) -> Dict[str, Any]:
        """Get mutation history for a single edge (newest first)."""
        with use_request_authorization(headers=request.headers):
            result = service.get_edge_history(edge_id, limit=limit, offset=offset)
        _raise_for_access_denied(result)
        return result


def _register_metadata_endpoints(router: APIRouter, service: GraphService) -> None:
    @router.get("/stats")
    async def get_graph_stats(request: Request) -> Dict[str, Any]:
        """Get statistics for the graph."""
        with use_request_authorization(headers=request.headers):
            result = service.get_graph_stats()
        _raise_for_access_denied(result)
        return result

    @router.get("/meta/node-types")
    async def list_node_types() -> Dict[str, Any]:
        """List all allowed node types according to the schema config."""
        return service.list_node_types()

    @router.get("/meta/relationship-types")
    async def list_relationship_types() -> Dict[str, Any]:
        """List all allowed relationship types according to schema config."""
        return service.list_relationship_types()

    @router.get("/meta/relationship-applicability/audit")
    async def audit_relationship_applicability(request: Request) -> Dict[str, Any]:
        """Report existing edges that violate relationship applicability rules."""
        with use_request_authorization(headers=request.headers):
            result = service.audit_relationship_applicability()
        _raise_for_access_denied(result)
        return result

    @router.get("/meta/content-warnings")
    async def list_content_warnings(
        request: Request,
        limit: int = Query(
            content_warnings.DEFAULT_LIMIT,
            ge=1,
            le=content_warnings.MAX_LIMIT,
            description="Items listed per check",
        ),
    ) -> Dict[str, Any]:
        """List content that breaks the schema or looks unfinished."""
        with use_request_authorization(headers=request.headers):
            result = service.list_content_warnings(limit)
        _raise_for_access_denied(result)
        return result

    @router.get("/meta/subtypes")
    async def get_subtypes(
        request: Request,
        node_type: Optional[str] = Query(None, description="Filter by node type"),
    ) -> Dict[str, Any]:
        """Get existing subtypes used in the graph, grouped by node type."""
        with use_request_authorization(headers=request.headers):
            result = service.get_subtypes(node_type)
        _raise_for_access_denied(result)
        return result

    @router.get("/meta/type-conventions")
    async def get_type_conventions(
        request: Request,
        node_type: Optional[str] = Query(None, description="Limit to one node type"),
    ) -> Dict[str, Any]:
        """Get the conventions digest per node type: schema rules, authored
        rules and the common patterns of the graph the caller can see."""
        with use_request_authorization(headers=request.headers):
            result = service.get_type_conventions(node_type)
        _raise_for_access_denied(result)
        if result.get("error") == "unknown_node_type":
            raise HTTPException(status_code=404, detail=result["message"])
        return result

    @router.get("/schema")
    async def get_schema() -> Dict[str, Any]:
        """Get the complete schema configuration (node types, relationship types)."""
        return service.get_schema()

    @router.get("/presentation")
    async def get_presentation() -> Dict[str, Any]:
        """Get the presentation configuration (colors, prompts, introduction text)."""
        return service.get_presentation()

    @router.get("/capabilities")
    async def get_capabilities() -> Dict[str, Any]:
        """Get the public capability manifest for client discovery."""
        return service.get_capabilities()

    @router.get("/runtime")
    async def get_runtime_info() -> Dict[str, Any]:
        """Get the public runtime metadata for deployment introspection."""
        return service.get_runtime_info()

    @router.get("/tenant-context")
    async def get_tenant_context() -> Dict[str, Any]:
        """Get the tenant/deployment context metadata."""
        return service.get_tenant_context()

    @router.get("/config-context")
    async def get_config_context() -> Dict[str, Any]:
        """Get the effective public config scope and non-sensitive source metadata."""
        return service.get_config_context()

    @router.get("/request-actor")
    async def get_request_actor(request: Request) -> Dict[str, Any]:
        """Get the public request actor context derived from safe env/request inputs."""
        return service.get_request_actor_info(headers=request.headers)

    @router.get("/request-scope")
    async def get_request_scope(request: Request) -> Dict[str, Any]:
        """Get the public workspace/graph scope context derived from safe env/request inputs."""
        return service.get_request_scope_info(headers=request.headers)

    @router.get("/request-selection")
    async def get_request_selection(request: Request) -> Dict[str, Any]:
        """Get the public graph/workspace selection summary derived from safe env/request inputs."""
        return service.get_request_graph_selection_info(headers=request.headers)


def _register_session_endpoints(
    router: APIRouter, service: GraphService, session_manager
) -> None:
    """Register the server-side shared-session REST + SSE endpoints.

    Only wired when a ``session_manager`` is supplied. These live alongside the
    legacy ``/sessions/{id}/state|stream`` MCP-push channel, which is unchanged.
    """
    from backend.core.session_manager import (
        AnnotationRecentlyDeleted,
        ImageBudgetExceeded,
        LayoutBusy,
        LeaseConflict,
        NoUndoableAction,
        OpBatchTooLarge,
        RateLimited,
        RevisionConflict,
        SessionLimitReached,
        SessionNotFound,
        UndoConflict,
    )
    from backend.core.session_store import (
        AppearanceVersionRequired,
        ShapeRevisionConflict,
        AnnotationFieldConflict,
        OpError,
        is_valid_session_id,
    )
    from backend.core.layer_store import LayerFull, LayerNotEmpty, StagedSessionRetired
    from backend.core.write_modes import WRITE_MODE_STAGED, WriteModeRefused
    from backend.runtime.authorization import GRAPH_ACTION_MUTATE, GRAPH_ACTION_READ

    from . import access

    def _session_refusal(code: str, message: str, status: int) -> HTTPException:
        return HTTPException(
            status_code=status, detail={"error": code, "message": message}
        )

    def _authorize_session_change(
        http_request: Request, target: str, session_id: Optional[str], operation=""
    ) -> None:
        """§14: a session route that sets a write mode or changes a layer asks
        the hook, under the name of its MCP twin."""
        with use_request_authorization(headers=http_request.headers):
            denied = access.authorize_graph_access(
                service.authorization_hook,
                action=GRAPH_ACTION_MUTATE,
                target=target,
                graph_operation=operation,
                session_id=session_id,
            )
        if denied:
            raise HTTPException(status_code=403, detail=denied.get("message"))

    def _rate_limit_lookup(
        http_request: Request, lookups: int = 1, reserve: int = 0
    ) -> None:
        """Throttle auth-bypassed session-id lookups by client address.

        Guards the enumeration oracle these endpoints expose (200/404 for
        get, session creation for the stream handshake) against brute force.
        """
        try:
            session_manager.check_lookup_rate(
                _lookup_rate_key(http_request), lookups, reserve
            )
        except RateLimited:
            raise HTTPException(status_code=429, detail="rate limit exceeded")

    def _can_read_session(http_request: Request, session_id: str) -> bool:
        with use_request_authorization(headers=http_request.headers):
            return not access.authorize_graph_access(
                service.authorization_hook,
                action=GRAPH_ACTION_READ,
                target="get_visualization_session",
                session_id=session_id,
            )

    def _session_payload(
        session, *, resolve: bool, manager, http_request: Optional[Request] = None
    ) -> Dict[str, Any]:
        from backend.config.config_loader import build_session_url

        payload = manager.describe(session)
        payload["session_url"] = (
            build_session_url(session.id)
            if _can_read_session(http_request, session.id)
            else None
        )
        payload["roster"] = manager.roster(session.id)
        if resolve:
            authorization = (
                use_request_authorization(headers=http_request.headers)
                if http_request is not None
                else use_request_authorization()
            )
            with authorization, service.reading_in(session.id):
                resolved = service.resolve_session_nodes(
                    session.state.get("node_refs", [])
                )
            if resolved.get("error") in _SESSION_REFUSALS:
                _raise_for_access_denied(resolved)
            payload["resolved"] = {
                "nodes": resolved.get("nodes", []),
                "edges": resolved.get("edges", []),
            }
        return payload

    @router.post("/sessions")
    async def create_session(
        request: CreateSessionRequest, http_request: Request
    ) -> Dict[str, Any]:
        try:
            mode, _source = session_manager.write_modes.choose(request.write_mode)
        except WriteModeRefused as exc:
            raise _session_refusal(exc.code, exc.message, exc.status)
        if mode == WRITE_MODE_STAGED:
            _authorize_session_change(
                http_request, "create_visualization_session", None
            )
        try:
            session = session_manager.create_session(request.name, request.write_mode)
        except OSError:
            _staged_answer(session_storage_error())
        except SessionLimitReached:
            raise HTTPException(status_code=503, detail="too many sessions")
        except WriteModeRefused as exc:
            raise _session_refusal(exc.code, exc.message, exc.status)
        return _session_payload(
            session, resolve=False, manager=session_manager, http_request=http_request
        )

    @router.post("/sessions/{session_id}/copy")
    async def copy_session(
        session_id: str,
        http_request: Request,
        request: Optional[CopySessionRequest] = None,
    ) -> Dict[str, Any]:
        from backend.runtime.authorization import GRAPH_ACTION_READ

        if not is_valid_session_id(session_id):
            raise HTTPException(status_code=400, detail="invalid session_id format")
        _authorize_session_change(http_request, "create_visualization_session", None)
        with use_request_authorization(headers=http_request.headers):
            denied = access.authorize_graph_access(
                service.authorization_hook,
                action=GRAPH_ACTION_READ,
                target="get_visualization_session",
                session_id=session_id,
            )
        if denied:
            raise HTTPException(status_code=403, detail=denied.get("message"))
        _rate_limit_lookup(http_request)
        try:
            with use_request_authorization(headers=http_request.headers):
                session = await session_manager.copy_session_async(
                    session_id,
                    request.name if request else None,
                    staged_by=access.build_mutation_actor_id(
                        target="copy_visualization_session"
                    ),
                    staged_by_name=access.build_mutation_actor_name(
                        target="copy_visualization_session"
                    ),
                    authorize=True,
                )
        except access.SessionAccessDenied as exc:
            raise HTTPException(status_code=403, detail=exc.result.get("message"))
        except SessionNotFound:
            raise HTTPException(status_code=404, detail="session not found")
        except OSError:
            _staged_answer(session_storage_error())
        except SessionLimitReached:
            raise HTTPException(status_code=503, detail="too many sessions")
        except OpBatchTooLarge:
            raise HTTPException(status_code=413, detail="session too large")
        except LayerFull as exc:
            # The source holds more staged entries than the current cap;
            # raises the 422 layer_full refusal.
            _staged_answer(refusal_result(exc))
        except OpError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except WriteModeRefused as exc:
            raise _session_refusal(exc.code, exc.message, exc.status)
        return _session_payload(
            session, resolve=False, manager=session_manager, http_request=http_request
        )

    def template_response(result):
        return JSONResponse(
            result,
            status_code=200
            if result["success"]
            else templates.ERROR_STATUS.get(result["error"], 400),
        )

    async def template_body(request):
        try:
            body = await request.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    @router.post("/sessions/{session_id}/insert-template")
    async def insert_template_route(session_id: str, http_request: Request):
        body = await template_body(http_request)
        with use_request_authorization(headers=http_request.headers):
            result = templates.insert_template(
                service,
                session_manager,
                session_id,
                body.get("template_id"),
                body.get("mode", "copy"),
                body.get("x"),
                body.get("y"),
                body.get("expected_revision"),
                body.get("template_revision"),
                body.get("expected_session_seq"),
            )
        return template_response(result)

    @router.post("/sessions/{session_id}/templates")
    async def create_template_route(session_id: str, http_request: Request):
        body = await template_body(http_request)
        with use_request_authorization(headers=http_request.headers):
            result = templates.save_template(
                service,
                session_manager,
                session_id,
                body.get("name"),
                body.get("expected_revision"),
                body.get("node_ids"),
                body.get("annotation_ids"),
                body.get("description", ""),
                body.get("tags"),
            )
        return template_response(result)

    def template_integer(value):
        if value is None:
            return None
        try:
            return int(value)
        except ValueError:
            return value  # Service validation supplies the invalid_request envelope.

    @router.get("/templates")
    async def list_template_route(
        http_request: Request,
        query: Optional[str] = None,
        tags: Optional[List[str]] = Query(None),
        limit: Optional[str] = None,
    ):
        with use_request_authorization(headers=http_request.headers):
            result = templates.list_templates(
                service, session_manager, query, tags, template_integer(limit)
            )
        return template_response(result)

    @router.get("/templates/{template_id}")
    async def get_template_route(template_id: str, http_request: Request):
        with use_request_authorization(headers=http_request.headers):
            result = templates.get_template(service, session_manager, template_id)
        return template_response(result)

    @router.patch("/templates/{template_id}")
    async def update_template_route(template_id: str, http_request: Request):
        body = await template_body(http_request)
        with use_request_authorization(headers=http_request.headers):
            result = templates.update_template(
                service,
                session_manager,
                template_id,
                body.get("expected_revision"),
                body.get("name"),
                body.get("description"),
                body.get("tags"),
                body.get("replace_from"),
            )
        return template_response(result)

    @router.delete("/templates/{template_id}")
    async def delete_template_route(
        template_id: str, http_request: Request, expected_revision: Optional[str] = None
    ):
        with use_request_authorization(headers=http_request.headers):
            result = templates.delete_template(
                service,
                session_manager,
                template_id,
                template_integer(expected_revision),
            )
        return template_response(result)

    @router.post("/sessions/{session_id}/save-view")
    async def save_session_view(session_id: str, http_request: Request) -> Response:
        """MCP twin: ``save_session_view``; the body is validated raw there."""
        try:
            body = await http_request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            body = {}
        with use_request_authorization(headers=http_request.headers):
            result = session_capture.save_session_view(
                service,
                session_manager,
                session_id,
                body.get("name"),
                body.get("expected_revision"),
            )
        status = (
            200 if result["success"] else session_capture.ERROR_STATUS[result["error"]]
        )
        return JSONResponse(result, status_code=status)

    @router.get("/shape-library")
    def get_shape_library() -> Dict[str, Any]:
        """Current saved shapes; tombstoned entries and owners are withheld."""
        library = session_manager.shape_library
        if library is None:
            return {"revision": 0, "entries": {}}
        snapshot = library.snapshot()
        return {
            "revision": snapshot["revision"],
            "entries": {
                key: {
                    "name": entry["name"],
                    "definition": entry["definition"],
                    "revision": entry["revision"],
                }
                for key, entry in snapshot["entries"].items()
            },
        }

    def _library():
        if session_manager.shape_library is None:
            raise HTTPException(status_code=404, detail="no shape library")
        return session_manager.shape_library

    def _library_write(
        http_request: Request, target: str, key: str, write
    ) -> Dict[str, Any]:
        """Run ``write(identity)`` as the request's authenticated identity.

        A saved shape restyles every session referencing it, so the graph
        authorization hook must allow the mutation as for any session change.
        The identity is only ever the principal the auth middleware recorded in
        the request scope; with none, the library refuses the write.
        """
        from backend.api_host.middleware import AUTHENTICATED_PRINCIPAL_SCOPE_KEY
        from backend.core.shape_library import (
            LibraryConflict,
            LibraryForbidden,
            library_identity,
        )

        library = _library()
        _authorize_session_change(http_request, target, None)
        identity = library_identity(
            http_request.scope.get(AUTHENTICATED_PRINCIPAL_SCOPE_KEY)
        )
        try:
            entry = write(library, identity)
        except LibraryForbidden:
            raise _session_refusal(
                "library_forbidden", "Saving shapes needs a signed-in user.", 403
            )
        except LibraryConflict:
            # The current revision and usage let the client show the review.
            current = library.snapshot()["entries"].get(key)
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "library_conflict",
                    "message": "The saved shape or its usage has changed.",
                    "revision": current["revision"] if current else None,
                    "usage": library.usage(key) if current else None,
                    "template_usage": library.template_usage(key) if current else None,
                },
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {
            "key": entry["key"],
            "name": entry["name"],
            "definition": entry["definition"],
            "revision": entry["revision"],
            "deleted": entry["deleted"],
        }

    @router.get("/shape-library/{key}/usage")
    def get_shape_library_usage(key: str) -> Dict[str, Any]:
        """Count persisted sessions and live templates, without identifying them."""
        library = _library()
        usage = library.usage_snapshot(key)
        if usage is None:
            raise HTTPException(status_code=404, detail="saved shape not found")
        return usage

    @router.post("/shape-library", status_code=201)
    def create_shape_library_entry(
        request: ShapeLibraryCreateRequest, http_request: Request
    ) -> Dict[str, Any]:
        return _library_write(
            http_request,
            "create_shape_library_entry",
            request.key,
            lambda library, identity: library.put(
                request.key, request.name, request.definition, identity=identity
            ),
        )

    @router.put("/shape-library/{key}")
    def update_shape_library_entry(
        key: str, request: ShapeLibraryEditRequest, http_request: Request
    ) -> Dict[str, Any]:
        return _library_write(
            http_request,
            "update_shape_library_entry",
            key,
            lambda library, identity: library.put(
                key,
                request.name,
                request.definition,
                identity=identity,
                expected_revision=request.expected_revision,
                expected_usage=request.expected_usage,
                expected_template_usage=request.expected_template_usage,
                expected_template_usage_token=request.expected_template_usage_token,
            ),
        )

    @router.delete("/shape-library/{key}")
    def delete_shape_library_entry(
        key: str,
        http_request: Request,
        expected_revision: int = Query(...),
        expected_usage: int = Query(...),
        expected_template_usage: int = Query(0),
        expected_template_usage_token: Optional[str] = Query(None),
    ) -> Dict[str, Any]:
        """Tombstone the entry; references resolve to the built-in card."""
        return _library_write(
            http_request,
            "delete_shape_library_entry",
            key,
            lambda library, identity: library.delete(
                key,
                identity=identity,
                expected_revision=expected_revision,
                expected_usage=expected_usage,
                expected_template_usage=expected_template_usage,
                expected_template_usage_token=expected_template_usage_token,
            ),
        )

    @router.get("/sessions")
    async def list_sessions(http_request: Request) -> Dict[str, Any]:
        from backend.config.config_loader import build_session_url

        with use_request_authorization(headers=http_request.headers):
            denied = access.authorize_graph_access(
                service.authorization_hook,
                action=GRAPH_ACTION_READ,
                target="list_visualization_sessions",
            )
        if denied:
            raise HTTPException(status_code=403, detail=denied.get("message"))

        return {
            "sessions": [
                {**meta, "session_url": build_session_url(meta["id"])}
                for meta in session_manager.list_sessions()
                if _can_read_session(http_request, meta["id"])
            ]
        }

    def _mark_opened(session_id: str) -> None:
        # Opening restarts empty-session cleanup's idle clock. Best effort:
        # a mark that fails is retried by the next open and never fails it.
        try:
            session_manager.mark_opened(session_id)
        except Exception:
            logger.warning("could not mark session %s opened", session_id)

    @router.get("/sessions/{session_id}")
    async def get_session(
        http_request: Request,
        session_id: str,
        resolve: bool = Query(
            False, description="Resolve node references to node objects"
        ),
    ) -> Dict[str, Any]:
        if not is_valid_session_id(session_id):
            raise HTTPException(status_code=400, detail="invalid session_id format")
        _rate_limit_lookup(http_request)
        session = session_manager.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="session not found")
        _mark_opened(session_id)
        return _session_payload(
            session,
            resolve=resolve,
            manager=session_manager,
            http_request=http_request,
        )

    @router.patch("/sessions/{session_id}")
    async def rename_session(
        session_id: str, request: RenameSessionRequest, http_request: Request
    ) -> Dict[str, Any]:
        if not is_valid_session_id(session_id):
            raise HTTPException(status_code=400, detail="invalid session_id format")
        if request.write_mode is not None:
            # The mode first, so a rename riding along never materialises a
            # session the mode change would then refuse.
            _authorize_session_change(
                http_request, "set_session_write_mode", session_id
            )
            try:
                await session_manager.set_write_mode(
                    session_id, request.write_mode, request.client_id
                )
            except WriteModeRefused as exc:
                raise _session_refusal(exc.code, exc.message, exc.status)
            except (SessionNotFound, StagedSessionRetired):
                raise _session_refusal("session_not_found", "session not found", 404)
            if "name" not in request.model_fields_set:
                session = session_manager.get_session(session_id)
                if session is None:
                    raise HTTPException(status_code=404, detail="session not found")
                return _session_payload(
                    session,
                    resolve=False,
                    manager=session_manager,
                    http_request=http_request,
                )
        try:
            # get-or-create (R7): a rename for an id that only exists in the
            # browser's URL/recents (never saved server-side) must materialise
            # it rather than 404 — otherwise the name is lost the moment the
            # session later saves with a null server name.
            await session_manager.rename_session(
                session_id, request.name, request.client_id
            )
        except OSError:
            _staged_answer(session_storage_error())
        except SessionLimitReached:
            raise _session_refusal("too_many_sessions", "too many sessions", 503)
        except OpBatchTooLarge:
            raise _session_refusal("session_too_large", "session too large", 413)
        except SessionNotFound:
            raise HTTPException(status_code=404, detail="session not found")
        except RateLimited:
            # Routing the rename through apply_ops (R8) means it now shares
            # the op token bucket, same as /ops — mirror that endpoint's 429
            # instead of letting bucket exhaustion surface as an unhandled 500.
            raise HTTPException(status_code=429, detail="rate limit exceeded")
        session = session_manager.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="session not found")
        return _session_payload(
            session, resolve=False, manager=session_manager, http_request=http_request
        )

    @router.delete("/sessions/{session_id}")
    async def delete_session(
        session_id: str,
        http_request: Request,
        client_id: Optional[str] = Query(
            None, description="Deleting client id (for the notice)"
        ),
        discard_staged: bool = Query(
            False,
            description=(
                "Staged session only: drop its staged changes with it. Without "
                "it, a session with staged changes is not deleted (layer_not_empty)"
            ),
        ),
    ) -> Dict[str, Any]:
        if not is_valid_session_id(session_id):
            raise HTTPException(status_code=400, detail="invalid session_id format")
        try:
            with use_request_authorization(headers=http_request.headers):
                existed = await session_manager.delete_session(
                    session_id,
                    deleted_by=client_id,
                    discard_staged=discard_staged,
                    authorize_staged=True,
                )
        except access.SessionAccessDenied as exc:
            raise HTTPException(status_code=403, detail=exc.result.get("message"))
        except LayerNotEmpty as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "error": exc.code,
                    "message": (
                        f"the session holds {exc.entries} staged changes; merge "
                        "or discard them, or delete with discard_staged=true"
                    ),
                    "entries": exc.entries,
                },
            )
        if not existed:
            raise HTTPException(status_code=404, detail="session not found")
        # The mode the session was deleted in, so the deleting client replaces
        # a staged session with a staged one even before its notice arrives.
        # Read after the delete, which judged the mode under the session lock:
        # only a staged session's delete retires its id.
        retired = session_manager.write_modes.is_retired(session_id)
        return {
            "deleted": True,
            "id": session_id,
            "write_mode": WRITE_MODE_STAGED if retired else "direct",
        }

    @router.get("/sessions/{session_id}/staged")
    async def get_staged_changes(
        session_id: str, http_request: Request
    ) -> Dict[str, Any]:
        """The diff of a staged session's changes (§10), as far as the
        caller's view covers them."""
        with use_request_authorization(headers=http_request.headers):
            result = service.get_staged_changes(session_id)
        return _staged_answer(result)

    @router.post("/sessions/staged-counts")
    async def get_staged_change_counts(
        request: StagedCountsRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Pending staged changes per session the caller names (§10.1): only
        those, never a list of others, so a session's id stays what gives
        access to it."""
        if not all(is_valid_session_id(sid) for sid in request.session_ids):
            raise HTTPException(status_code=400, detail="invalid session_id format")
        if request.session_ids:
            _rate_limit_lookup(
                http_request,
                len(set(request.session_ids)),
                reserve=STAGED_COUNTS_LOOKUP_RESERVE,
            )
        with use_request_authorization(headers=http_request.headers):
            counts = service.staged_change_counts(request.session_ids)
        return {"counts": counts}

    @router.post("/sessions/{session_id}/staged/merge")
    async def merge_staged_changes(
        session_id: str, request: MergeStagedRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Merge staged changes into the graph as one unit (§11)."""
        if not is_valid_session_id(session_id):
            raise HTTPException(status_code=400, detail="invalid session_id format")
        with use_request_authorization(headers=http_request.headers):
            result = service.merge_staged_changes(
                session_id,
                request.merge_id,
                entries=request.entries,
                resolutions=request.resolutions,
            )
        return _staged_answer(result)

    @router.post("/sessions/{session_id}/staged/discard")
    async def discard_staged_changes(
        session_id: str, request: DiscardStagedRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Drop staged changes; the graph does not change (§12)."""
        if not is_valid_session_id(session_id):
            raise HTTPException(status_code=400, detail="invalid session_id format")
        with use_request_authorization(headers=http_request.headers):
            result = service.discard_staged_changes(session_id, entries=request.entries)
        return _staged_answer(result)

    @router.post("/sessions/{session_id}/ops")
    async def apply_session_ops(
        session_id: str, http_request: Request
    ) -> Dict[str, Any]:
        # Reject an oversized batch from the Content-Length header alone, before
        # buffering the body — the per-op accounting in apply_ops only catches
        # this after FastAPI has already read and parsed the whole body. This
        # pre-parse check cannot yet tell an ordinary batch from one carrying a
        # validated embedded image (that requires decoding the JSON), so it
        # admits the larger `max_request_body_bytes` ceiling; apply_ops applies
        # the tighter, per-case cap once it has parsed the ops.
        max_body_bytes = session_manager.max_request_body_bytes
        body = await _read_body_within_cap(
            http_request, max_body_bytes, "op batch too large"
        )
        request = _parse_body_or_422(SessionOpsRequest, body)
        try:
            with use_request_authorization(headers=http_request.headers):
                return await session_manager.apply_ops(
                    session_id,
                    request.client_id,
                    request.base_seq,
                    request.ops,
                    appearance_version=request.appearance_version,
                    authorize_appearance=True,
                )
        except access.SessionAccessDenied as exc:
            raise HTTPException(status_code=403, detail=exc.result.get("message"))
        except SessionNotFound:
            raise HTTPException(status_code=404, detail="session not found")
        except RateLimited:
            raise HTTPException(status_code=429, detail="rate limit exceeded")
        except OpBatchTooLarge:
            raise HTTPException(status_code=413, detail="op batch too large")
        except LeaseConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except AppearanceVersionRequired:
            raise HTTPException(
                status_code=409, detail={"error": "appearance_version_required"}
            )
        except ShapeRevisionConflict as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "shape_revision_conflict",
                    "target": exc.target,
                    "revision": exc.revision,
                },
            )
        except AnnotationFieldConflict as exc:
            # Same 409 status as LeaseConflict (both mean "this write raced a
            # concurrent edit, don't retry it as-is" — sessionSyncClient.js's
            # terminal-rejection handling is shared for the whole class), but
            # a structured `detail` object rather than a bare string: the
            # browser distinguishes the two causes (a live edit lease vs. a
            # genuine field-version race) to show an accurate notice instead
            # of always claiming "someone else is editing this" — see
            # App.jsx's onDropped.
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "field_conflict",
                    "annotation_id": exc.annotation_id,
                    "conflicting_fields": exc.conflicts,
                    "server_version": exc.server_version,
                    "message": str(exc),
                },
            )
        except OpError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/sessions/{session_id}/summon")
    async def summon_session_viewport(
        session_id: str, request: SummonViewportRequest, http_request: Request
    ) -> Dict[str, Any]:
        """Move every client connected to the session to ``bounds`` (ephemeral).

        Asks the hook under the name of its MCP twin, like the other session
        changes; the summoner's display name comes from its presence entry.
        """
        if not is_valid_session_id(session_id):
            raise HTTPException(status_code=400, detail="invalid session_id format")
        _authorize_session_change(http_request, "summon_session_viewport", session_id)
        try:
            return session_manager.summon_viewport(
                session_id, request.client_id, request.bounds
            )
        except SessionNotFound:
            raise HTTPException(status_code=404, detail="session not found")
        except RateLimited:
            raise HTTPException(status_code=429, detail="rate limit exceeded")
        except OpError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.post("/sessions/{session_id}/annotations/image")
    async def ingest_session_image(
        session_id: str, http_request: Request
    ) -> Dict[str, Any]:
        """Human GUI clipboard-paste / file-upload image ingest.

        Shares the exact validate/optimize/embed pipeline the MCP
        ``create_image_annotation`` tool uses (``image_ingest.py`` +
        ``SessionManager.upsert_image_annotation`` — see that tool in
        mcp_tools.py for the sibling error-mapping), so a pasted/uploaded image
        goes through the same server-side ingest, budgets and SSRF protections
        as an MCP agent's. It never persists the raw ``image_url``/``image_data``
        the caller sent, only the optimized embedded copy.

        The annotation is attributed to `_HUMAN_IMAGE_INGEST_CLIENT_ID` rather
        than `request.client_id` (see that constant's docstring for why the
        echo would otherwise be dropped) so the pasting browser's own SSE
        subscription (`GET .../stream`) still receives it — this response is
        no longer the *only* path to seeing it, though: the pasting browser
        (frontend/web/src/App.jsx's handleImageIngest) applies this response
        to its canvas immediately, and treats the later SSE echo as a
        delivery confirmation rather than the sole signal that the upload
        succeeded. Other collaborators watching the same session still learn
        of it only via that echo.

        Takes the body as raw ``Request`` rather than a typed Pydantic
        parameter — same reason as ``apply_session_ops`` above — so
        ``_read_body_within_cap``'s Content-Length pre-check runs before
        FastAPI/Starlette buffers and parses the whole request; a typed body
        parameter would have already done both by the time any size check
        could run.
        """
        if not is_valid_session_id(session_id):
            raise HTTPException(status_code=400, detail="invalid session_id format")

        body = await _read_body_within_cap(
            http_request, _MAX_IMAGE_INGEST_BODY_BYTES, "image upload too large"
        )
        request = _parse_body_or_422(IngestSessionImageRequest, body)

        if bool(request.image_data) == bool(request.image_url):
            raise HTTPException(
                status_code=400,
                detail="Give exactly one of image_data or image_url.",
            )

        if request.annotation_id is not None:
            session = session_manager.get_session(session_id)
            if session is not None:
                existing = next(
                    (
                        a
                        for a in session.state.get("annotations", [])
                        if a.get("id") == request.annotation_id
                    ),
                    None,
                )
                if existing is not None and (
                    not is_generic_annotation(existing)
                    or annotation_type_of(existing) != "image"
                ):
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            f"Annotation id {request.annotation_id!r} already "
                            "exists as a different type; image upload will not "
                            "silently convert it."
                        ),
                    )
                # This replaces an existing annotation directly (not through
                # apply_ops, so LeaseMap enforcement there never sees it) — the
                # pasting browser's own client_id is known here (unlike the op
                # sent to upsert_image_annotation below, which is always
                # attributed to the shared _HUMAN_IMAGE_INGEST_CLIENT_ID for SSE
                # echo purposes — see that constant's docstring), so check it
                # against the same live-lease snapshot apply_ops uses, before
                # paying for the fetch/optimize below.
                if existing is not None:
                    holder = session_manager.lease_holder(
                        session_id, request.annotation_id
                    )
                    if holder is not None and holder != request.client_id:
                        raise HTTPException(
                            status_code=409,
                            detail=str(LeaseConflict(request.annotation_id, holder)),
                        )

        try:
            optimized = await asyncio.to_thread(
                _fetch_and_optimize_image, request.image_data, request.image_url
            )
        except SourceImageTooLarge as exc:
            raise HTTPException(status_code=413, detail=str(exc))
        except ImageFetchError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        except InvalidImageData as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except UnsupportedImageType as exc:
            raise HTTPException(status_code=415, detail=str(exc))
        except OptimizedImageTooLarge as exc:
            raise HTTPException(status_code=413, detail=str(exc))

        content = {
            "image": {
                "url": optimized.data_url,
                "width": optimized.width,
                "height": optimized.height,
            },
            "alt": request.alt or "",
        }
        try:
            annotation = build_annotation(
                type="image",
                x=request.x,
                y=request.y,
                w=request.w if request.w is not None else optimized.width,
                h=request.h if request.h is not None else optimized.height,
                rotation=request.rotation,
                content=content,
                style=request.style,
                z=request.z,
                locked=request.locked,
                annotation_id=request.annotation_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        # Preserve the pasting browser's real identity as the annotation's
        # human-visible creator; only the op's attribution (SSE broadcast +
        # activity actor, passed as the second arg below) uses the dedicated
        # marker. `SessionStore.apply_state_op` only defaults `created_by` from
        # the op's client_id when the annotation doesn't already carry one, so
        # setting it here keeps both facts distinct and correct.
        annotation["created_by"] = request.client_id

        try:
            result = session_manager.upsert_image_annotation(
                session_id,
                _HUMAN_IMAGE_INGEST_CLIENT_ID,
                annotation,
                optimized_image_bytes=len(optimized.data),
                # The lease check inside upsert_image_annotation must judge
                # this against the real posting browser's identity, not the
                # marker above — see lease_client_id's docstring. Without
                # this, a browser replacing an image it holds its own lease
                # on would be rejected as if a stranger held it.
                lease_client_id=request.client_id,
                # Throttle by request source, not by the marker above (which is
                # the same string for every human upload server-wide, so it
                # would put every user in one bucket) and not by the caller's
                # `client_id` either: that is a browser-chosen localStorage
                # value, so a caller could rotate it to mint an unlimited
                # supply of fresh buckets. `_lookup_rate_key` is the same
                # spoof-resistant source key the lookup throttle already uses,
                # and so shares its precondition: behind a reverse proxy this
                # separates users only if `trusted_proxy_hops` is configured
                # for the deployment.
                rate_limit_key=_lookup_rate_key(http_request),
                expected_revision=request.expected_revision,
            )
        except RevisionConflict as exc:
            raise HTTPException(
                status_code=409,
                detail=f"expected revision {exc.expected}, session is at {exc.actual}",
            )
        except AnnotationRecentlyDeleted:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Annotation id {request.annotation_id!r} was just deleted "
                    "by another collaborator; retry with a different id."
                ),
            )
        except LeaseConflict as exc:
            # The pre-check above (before the fetch/optimize step) is a
            # fail-fast UX nicety only; this is the authoritative check
            # inside upsert_image_annotation itself, closing the race where a
            # lease is acquired by someone else during the awaited
            # fetch/optimize step — see LeaseConflict's docstring. Same 409
            # shape as apply_session_ops/undo_session_action use for this
            # exception, so the browser's shared terminal-rejection handling
            # (sessionSyncClient.js) applies uniformly.
            raise HTTPException(status_code=409, detail=str(exc))
        except LayoutBusy:
            raise HTTPException(status_code=409, detail="session busy, retry")
        except RateLimited:
            raise HTTPException(status_code=429, detail="rate limit exceeded")
        except ImageBudgetExceeded as exc:
            raise HTTPException(status_code=413, detail=str(exc))
        except SessionNotFound:
            raise HTTPException(status_code=404, detail="session not found")
        except OpError as exc:
            # A same-id collision with a different type slipped past the
            # pre-check above (a concurrent write landed in the window between
            # that read and this write — the pre-check is a fast-path UX
            # nicety, not the enforcement point); SessionStore.apply_state_op
            # is the actual authority and raises OpError here instead of
            # silently retyping the annotation.
            raise HTTPException(status_code=409, detail=str(exc))

        return {
            "annotation": result.get("annotation"),
            "revision": result.get("revision"),
        }

    @router.get("/sessions/{session_id}/activity")
    async def get_session_activity(
        session_id: str,
        actor: Optional[str] = Query(
            None, description="Restrict to activity by this client id"
        ),
        limit: int = Query(50, ge=1, le=500, description="Max records to return"),
    ) -> Dict[str, Any]:
        if not is_valid_session_id(session_id):
            raise HTTPException(status_code=400, detail="invalid session_id format")
        try:
            records = session_manager.list_activity(
                session_id, actor=actor, limit=limit
            )
        except SessionNotFound:
            raise HTTPException(status_code=404, detail="session not found")
        return {"session_id": session_id, "activity": records}

    @router.post("/sessions/{session_id}/redo")
    @router.post("/sessions/{session_id}/undo")
    async def undo_session_action(
        session_id: str, request: UndoSessionActionRequest, http_request: Request
    ) -> Dict[str, Any]:
        if not is_valid_session_id(session_id):
            raise HTTPException(status_code=400, detail="invalid session_id format")
        session = session_manager.get_session(session_id)
        if session and (
            session.state.get("shape_overrides")
            or session.state.get("type_shapes")
            or session.state.get("shape_operation_ids")
            or any(
                r.get("op") in {"node_shape_set", "type_shape_set"}
                for r in session.activity_log
            )
        ):
            if request.appearance_version != 1:
                raise HTTPException(
                    status_code=409, detail={"error": "appearance_version_required"}
                )
            _authorize_session_change(http_request, "apply_session_ops", session_id)
        redo = http_request.url.path.endswith("/redo")
        if redo and request.activity_id is not None:
            raise HTTPException(status_code=400, detail="activity_id is undo-only")
        try:
            if redo:
                return session_manager.redo_last_action(
                    session_id,
                    request.client_id,
                    expected_revision=request.expected_revision,
                )
            return session_manager.undo_last_action(
                session_id,
                request.client_id,
                expected_revision=request.expected_revision,
                activity_id=request.activity_id,
            )
        except SessionNotFound:
            raise HTTPException(status_code=404, detail="session not found")
        except NoUndoableAction:
            raise HTTPException(status_code=404, detail="no undoable action")
        except UndoConflict as exc:
            raise HTTPException(status_code=409, detail=exc.reason)
        except LeaseConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except RevisionConflict as exc:
            raise HTTPException(
                status_code=409,
                detail=f"expected revision {exc.expected}, session is at {exc.actual}",
            )
        except LayoutBusy:
            raise HTTPException(status_code=409, detail="session busy, retry")
        except RateLimited:
            raise HTTPException(status_code=429, detail="rate limit exceeded")
        except ImageBudgetExceeded as exc:
            raise HTTPException(status_code=413, detail=str(exc))
        except OpError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/sessions/{session_id}/stream")
    async def stream_session(
        session_id: str,
        request: Request,
        client_id: str = Query(..., min_length=1, max_length=100),
        name: Optional[str] = Query(None, max_length=100),
        since_seq: Optional[int] = Query(None),
    ):
        if not is_valid_session_id(session_id):
            raise HTTPException(status_code=400, detail="invalid session_id format")
        _rate_limit_lookup(request)
        try:
            session_manager.get_or_create(session_id)
        except OSError:
            _staged_answer(session_storage_error())
        except SessionLimitReached:
            raise HTTPException(status_code=503, detail="too many sessions")
        except SessionNotFound:
            # Retired after the binding middleware looked.
            raise HTTPException(status_code=404, detail="session not found")
        _mark_opened(session_id)

        subscription, _member = session_manager.connect(session_id, client_id, name)
        disconnected = False

        def release() -> None:
            # Runs from the generator's finally and from the response's, so
            # it must count once: a second presence leave would drop a sibling
            # connection of the same client_id.
            nonlocal disconnected
            if disconnected:
                return
            disconnected = True
            session_manager.disconnect(session_id, client_id, subscription)

        session_deleted = (
            f"data: {json.dumps({'type': 'session_deleted', 'deleted_by': None})}\n\n"
        )

        def queued_session_deleted() -> Optional[str]:
            # The subscription predates the delete, so delete_session's own
            # notice (with deleted_by and write_mode, §13) is already queued.
            while True:
                try:
                    event = subscription.queue.get_nowait()
                except asyncio.QueueEmpty:
                    return None
                if event.get("type") == "session_deleted":
                    return f"data: {json.dumps(event)}\n\n"

        async def event_generator():
            try:
                try:
                    catch_up = session_manager.catch_up(
                        session_id,
                        since_seq,
                        await _stream_library_revision(session_manager),
                    )
                except SessionNotFound:
                    # Deleted between the handshake above and the first body
                    # iteration. Without the notice a direct-mode client's
                    # EventSource reconnect would silently re-materialise an
                    # empty session under the same id. The stream then stays
                    # open, as after a mid-stream delete, so the browser does
                    # not reconnect before the client has moved off the id.
                    yield queued_session_deleted() or session_deleted
                else:
                    yield f"data: {json.dumps(catch_up)}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await asyncio.wait_for(subscription.get(), timeout=25.0)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    library_revision = (
                        await _stream_library_revision(session_manager)
                        if event.get("type") == "resync"
                        else None
                    )
                    try:
                        event = _resolve_stream_event(
                            event, session_manager, session_id, library_revision
                        )
                    except SessionNotFound:
                        # The session was deleted in the window between this
                        # subscriber's queue overflowing and the resync
                        # translation running catch_up. The overflow drain may
                        # have discarded delete_session's notice, or it may
                        # still be queued behind the resync sentinel. As on
                        # the first catch_up, the stream stays open so the
                        # browser does not reconnect into an empty session.
                        yield queued_session_deleted() or session_deleted
                        continue
                    yield f"data: {json.dumps(event)}\n\n"
            except asyncio.CancelledError:
                pass
            finally:
                release()

        return _SessionStream(
            event_generator(),
            release,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )


class _SessionStream(StreamingResponse):
    """Release a session stream's subscription however the response ends.

    The generator's ``finally`` only runs once the body has been iterated: if
    sending the response start fails or is cancelled first, the subscription
    and presence entry taken before the response was built would leak.
    """

    def __init__(
        self, content: Any, release: Callable[[], None], **kwargs: Any
    ) -> None:
        super().__init__(content, **kwargs)
        self._release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._release()


def _register_export_endpoints(router: APIRouter, service: GraphService) -> None:
    @router.get("/export")
    async def export_graph(request: Request) -> Dict[str, Any]:
        """Export the entire graph (all nodes and edges)."""
        with use_request_authorization(headers=request.headers):
            result = service.export_graph()
        _raise_for_access_denied(result)
        return result

    @router.get("/export/archive")
    async def export_graph_archive(request: Request) -> Response:
        """
        Export the graph as a ZIP archive: ``graph.json`` (the same content
        ``GET /export`` returns), ``embeddings.bin`` (the live vector store's
        embeddings, in the same binary format as the on-disk sidecar — see
        ``backend/core/embedding_sidecar.py`` — omitted when the graph has no
        vectors), and ``manifest.json`` (schema version, embedding
        model/dimension, per-member SHA-256 checksums, node/edge counts).

        See docs/adr/0007-vector-aware-export-archive.md and
        docs/DATA_MANAGEMENT.md.
        """
        with use_request_authorization(headers=request.headers):
            result = service.export_graph_archive()
        _raise_for_access_denied(result)
        return Response(
            content=result["archive_bytes"],
            media_type="application/zip",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{get_export_file_stem()}.zip"'
                )
            },
        )


_IMPORT_ERROR_STATUS = {
    "validation_failed": 422,
    "import_requires_full_graph_access": 409,
    "backup_failed": 503,
    "replace_failed": 502,
    "archive_integrity_failed": 422,
    "invalid_parameters": 422,
    "provenance_not_supported": 422,
    "import_plan_unstable": 503,
    "import_preview_busy": 503,
    "plan_digest_required": 422,
    "import_merge_blocked": 422,
    "import_merge_too_large": 422,
    "import_plan_stale": 409,
    "import_merge_busy": 503,
    "import_merge_not_supported": 501,
    "write_failed": 502,
    "write_outcome_unknown": 503,
    attachment_ops.SKILL_LOCKED: 409,
}

# A generous cap on the whole multipart upload for POST /import/archive: a
# ZIP holding a graph.json at MAX_IMPORT_NODES/MAX_IMPORT_EDGES (see
# graph_import.py) plus its embedding sidecar, well above any graph this
# application runs against today. A request-size sanity backstop, not a
# product limit — the same role MAX_IMPORT_NODES/MAX_IMPORT_EDGES play for
# POST /import's JSON body.
_MAX_IMPORT_ARCHIVE_BYTES = 200 * 1024 * 1024
_MAX_IMPORT_JSON_BYTES = 200 * 1024 * 1024


class _ImportDocument(RootModel[Dict[str, Any]]):
    pass


def _register_import_endpoints(
    router: APIRouter,
    service: GraphService,
    import_job_store: "ExecutionStore",
) -> None:
    from backend.runtime.authorization import GRAPH_ACTION_READ

    from . import access

    def _authorize_import_job_read(target: str) -> None:
        decision = access.evaluate_graph_access(
            service.authorization_hook, action=GRAPH_ACTION_READ, target=target
        )
        if not decision.allowed:
            raise HTTPException(
                status_code=403,
                detail=access.build_access_denied_result(
                    action=GRAPH_ACTION_READ, target=target, decision=decision
                ),
            )
        # Job metadata covers whole-graph imports and cannot be scope-filtered.
        if decision.graph_access.enabled:
            raise HTTPException(
                status_code=409,
                detail={
                    "success": False,
                    "error_code": "import_requires_full_graph_access",
                    "message": "Reading import jobs requires full graph access.",
                },
            )

    @router.post(
        "/import",
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": _ImportDocument.model_json_schema()}
                },
            }
        },
    )
    async def import_graph(request: Request) -> Dict[str, Any]:
        """
        Replace the ENTIRE active graph with ``document`` (same shape as
        ``GET /export``: a ``nodes`` list and an ``edges`` list).

        The document is fully validated (types, duplicate ids, dangling
        references) before anything is written; a validation failure leaves
        the graph untouched. On success the graph has already been replaced
        and a durable background job (``job_id``) is (re)generating search
        embeddings — poll ``GET /import/{job_id}`` for its status. This is a
        REPLACE, not a merge: every node/edge id in ``document`` becomes the
        live graph exactly, and nothing from the previous graph survives
        unless it also appears in ``document``.
        """
        # Cookie-authenticated browsers can send simple content types from a
        # sibling origin without a CORS preflight. Require JSON before reading.
        media_type = (
            request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        )
        if not (
            media_type == "application/json"
            or (media_type.startswith("application/") and media_type.endswith("+json"))
        ):
            raise HTTPException(
                status_code=415, detail="Import requires a JSON content type"
            )
        body = await _read_body_within_cap(
            request,
            _MAX_IMPORT_JSON_BYTES,
            "Import document exceeds the request size limit",
        )
        # Parse errors must not echo an entire (potentially large) upload.
        document = _parse_body_or_422(_ImportDocument, body, include_input=False).root
        with use_request_authorization(headers=request.headers):
            result = service.import_graph(
                document,
                import_job_store,
                event_origin=request.headers.get("x-event-origin"),
                event_correlation_id=request.headers.get("x-correlation-id"),
            )
        _raise_for_access_denied(result)
        if not result.get("success", True):
            status_code = _IMPORT_ERROR_STATUS.get(result.get("error_code"), 400)
            raise HTTPException(status_code=status_code, detail=result)
        return result

    @router.post("/import/archive")
    async def import_graph_archive(
        request: Request, file: UploadFile = File(...)
    ) -> Dict[str, Any]:
        """
        Restore a ZIP archive produced by ``GET /export/archive`` (or a plain
        ``graph.json`` a user zipped themselves, with no ``embeddings.bin`` /
        ``manifest.json`` at all — a legitimate, gracefully-handled case, not
        an error).

        Runs the same validate -> backup -> replace pipeline ``POST /import``
        uses for the archive's ``graph.json`` member. What differs is where
        embeddings come from afterward:

        - manifest present, every checksum it declares verified,
          ``embedding_model`` matching this instance's live model, and
          ``embeddings.bin`` covering every node id in the imported graph:
          vectors are restored directly from ``embeddings.bin`` —
          bit-identical, no async job (``embeddings_status: "restored"``).
        - the same compatible archive, but ``embeddings.bin`` covers only
          SOME of the imported graph's node ids (the exporting instance had
          its own never-embedded nodes): the covered subset is restored the
          same way, synchronously, AND a background job is enqueued to
          (re)generate embeddings for the rest (``embeddings_status:
          "restored_partial"``, ``job_id`` set, ``embedded_count`` /
          ``pending_node_ids`` / ``pending_count`` describing the split).
        - manifest missing/unreadable, a model mismatch, or no
          ``embeddings.bin`` at all: the graph still imports, and embeddings
          are (re)generated by the same background job ``POST /import`` uses
          (``embeddings_status: "queued"``, with ``embeddings_message``
          explaining why).
        - a corrupt ZIP, or any archive member whose bytes disagree with the
          checksum ``manifest.json`` declares for it: rejected with
          ``archive_integrity_failed`` before anything is written to the live
          graph.

        See docs/adr/0007-vector-aware-export-archive.md.
        """
        archive_bytes = await file.read()
        if len(archive_bytes) > _MAX_IMPORT_ARCHIVE_BYTES:
            raise HTTPException(status_code=413, detail="import archive too large")
        with use_request_authorization(headers=request.headers):
            result = service.import_graph_archive(
                archive_bytes,
                import_job_store,
                event_origin=request.headers.get("x-event-origin"),
                event_correlation_id=request.headers.get("x-correlation-id"),
            )
        _raise_for_access_denied(result)
        if not result.get("success", True):
            status_code = _IMPORT_ERROR_STATUS.get(result.get("error_code"), 400)
            raise HTTPException(status_code=status_code, detail=result)
        return result

    @router.post("/import/merge/preview")
    async def preview_merge_import(
        request: Request, body: Dict[str, Any] = Body(...)
    ) -> Dict[str, Any]:
        """
        Plan merging ``body.document`` into the live graph without writing
        anything (ADR 0013, slice 1). Returns the per-entity plan and a
        ``plan_digest`` a later merge commit will be bound to. Requires graph
        mutation and read access, both with full graph scope.
        """
        # Planning is CPU-bound and linear in the document (up to the v1
        # caps), so it runs in a worker thread rather than on the event loop.
        with use_request_authorization(headers=request.headers):
            result = await run_in_threadpool(service.preview_merge_import, body)
        _raise_for_access_denied(result)
        if not result.get("success", True):
            status_code = _IMPORT_ERROR_STATUS.get(result.get("error_code"), 400)
            raise HTTPException(status_code=status_code, detail=result)
        return result

    @router.post("/import/merge")
    async def commit_merge_import(
        request: Request, body: Dict[str, Any] = Body(...)
    ) -> Dict[str, Any]:
        """
        Merge ``body.document`` into the live graph (ADR 0013, slice 2):
        the request of a preview plus its ``plan_digest``. The plan is
        recomputed and must still have that digest (409
        ``import_plan_stale`` with the current plan otherwise); the whole
        graph is backed up first; the merge then applies all-or-nothing.
        Same access as the preview.
        """
        # Plans twice and writes a whole-graph backup: off the event loop.
        with use_request_authorization(headers=request.headers):
            result = await run_in_threadpool(
                service.commit_merge_import,
                body,
                import_job_store,
                event_origin=request.headers.get("x-event-origin"),
                event_correlation_id=request.headers.get("x-correlation-id"),
            )
        _raise_for_access_denied(result)
        if not result.get("success", True):
            status_code = _IMPORT_ERROR_STATUS.get(result.get("error_code"), 400)
            raise HTTPException(status_code=status_code, detail=result)
        return result

    @router.get("/import/{job_id}")
    async def get_import_job(request: Request, job_id: str) -> Dict[str, Any]:
        """Get the status of one import's background embedding job."""
        with use_request_authorization(headers=request.headers):
            _authorize_import_job_read("get_import_job")
            job = service.get_import_job(import_job_store, job_id)
        if job is None:
            raise HTTPException(
                status_code=404, detail=f"Import job '{job_id}' not found"
            )
        return job

    @router.get("/import")
    async def list_import_jobs(
        request: Request,
        limit: int = Query(100, ge=1, le=500),
    ) -> List[Dict[str, Any]]:
        """List import jobs, newest first."""
        with use_request_authorization(headers=request.headers):
            _authorize_import_job_read("list_import_jobs")
            return service.list_import_jobs(import_job_store, limit=limit)


def _register_custom_interface_endpoints(
    router: APIRouter,
    service: GraphService,
    interfaces: List[RestInterfaceConfig],
) -> None:
    """Register config-driven dedicated REST interfaces per node/edge type.

    Each enabled interface gets its own ``GET /{path}`` route that bypasses the
    generic node/edge interface and returns only entities of the configured
    type, narrowed by the configured tag/subtype filters. The routes delegate to
    ``GraphService.list_typed_nodes`` / ``list_typed_edges``, which apply the
    same read authorization and graph-scope narrowing as the generic interface,
    so a dedicated endpoint never exposes more than a generic search would.
    """
    seen_paths: set = set()
    for interface in interfaces:
        if not interface.enabled:
            continue
        if interface.path in seen_paths:
            logger.warning(
                "Duplicate rest_interfaces path '%s' — skipping the later entry",
                interface.path,
            )
            continue

        if interface.entity == "node":
            if not interface.node_type:
                logger.warning(
                    "rest_interfaces entry for path '%s' has entity 'node' but no "
                    "node_type — skipping",
                    interface.path,
                )
                continue
        else:  # edge
            if not interface.edge_type:
                logger.warning(
                    "rest_interfaces entry for path '%s' has entity 'edge' but no "
                    "edge_type — skipping",
                    interface.path,
                )
                continue

        seen_paths.add(interface.path)
        _register_single_custom_interface(router, service, interface)


def _register_single_custom_interface(
    router: APIRouter,
    service: GraphService,
    interface: RestInterfaceConfig,
) -> None:
    """Register one dedicated interface route.

    A dedicated factory (rather than an inline closure in the loop) binds
    ``interface`` per route, avoiding the late-binding pitfall where every
    handler would otherwise close over the loop's final value.
    """
    filters = interface.filters

    if interface.entity == "node":

        @router.get(f"/{interface.path}", name=f"custom_interface_{interface.path}")
        async def custom_node_interface(
            request: Request, include_archived: bool = False
        ) -> Dict[str, Any]:
            with use_request_authorization(headers=request.headers):
                result = service.list_typed_nodes(
                    node_type=interface.node_type,
                    tags_all=filters.tags_all,
                    tags_any=filters.tags_any,
                    subtypes_any=filters.subtypes_any,
                    limit=interface.limit,
                    include_archived=include_archived,
                )
            _raise_for_access_denied(result)
            return result

    else:

        @router.get(f"/{interface.path}", name=f"custom_interface_{interface.path}")
        async def custom_edge_interface(
            request: Request, include_archived: bool = False
        ) -> Dict[str, Any]:
            with use_request_authorization(headers=request.headers):
                result = service.list_typed_edges(
                    edge_type=interface.edge_type,
                    tags_all=filters.tags_all,
                    tags_any=filters.tags_any,
                    limit=interface.limit,
                    include_archived=include_archived,
                )
            _raise_for_access_denied(result)
            return result


# ==================== Node Attachments ====================
# ADR 0008 section 7. Authorization and every per-route check live in
# backend/service/attachments.py; these routes only translate HTTP.

_ATTACHMENT_ERROR_STATUS = {
    attachment_ops.ATTACHMENT_ERROR_NOT_FOUND: 404,
    attachment_ops.ATTACHMENT_ERROR_UNAVAILABLE: 503,
    attachment_ops.ATTACHMENT_ERROR_FEDERATED: 422,
    attachment_ops.ATTACHMENT_ERROR_NOT_ALLOWED: 422,
    attachment_ops.ATTACHMENT_ERROR_ARCHIVED: 409,
    attachment_ops.ATTACHMENT_ERROR_TOO_LARGE: 413,
    attachment_ops.ATTACHMENT_ERROR_NODE_LIMIT: 409,
    attachment_ops.ATTACHMENT_ERROR_UNSUPPORTED_TYPE: 415,
    attachment_ops.ATTACHMENT_ERROR_INDEX_CORRUPT: 500,
    attachment_ops.SKILL_LOCKED: 409,
}


def _raise_for_attachment_error(result: Dict[str, Any]) -> None:
    _raise_for_access_denied(result)
    if result.get("success"):
        return
    code = result.get("error_code") or ""
    raise HTTPException(
        status_code=_ATTACHMENT_ERROR_STATUS.get(code, 500),
        detail={"error": code, "message": result.get("error") or ""},
    )


def _declared_content_length(http_request: Request) -> Optional[int]:
    raw = http_request.headers.get("content-length")
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


def _content_disposition(filename: str) -> str:
    """Always ``attachment``, with an ASCII fallback and an RFC 5987 name."""
    fallback = "".join(
        "_" if (ord(ch) > 126 or ch in '"\\' or ord(ch) < 32) else ch for ch in filename
    )
    encoded = quote(filename, safe="")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


def _attachment_download_headers(record: Dict[str, Any]) -> Dict[str, str]:
    return {
        "Content-Disposition": _content_disposition(record["filename"]),
        "Content-Length": str(record["size"]),
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Cache-Control": "private, no-store",
    }


class _CloseAfterRead:
    """Defer a close that arrives during a read until that read returns.

    Reads run on a worker thread. anyio waits for one when it cancels the
    response itself, but a native cancel of the request task (a server
    dropping the request) does not, so the response's ``finally`` can run
    while the read is still in flight. Closing then would race the read, or,
    for a buffered file, block the event loop on the reader's lock until it
    returns; instead the reading thread closes once its read is done.
    """

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream
        self._lock = threading.Lock()
        self._reading = False
        self._close_requested = False

    def read(self, size: int = -1) -> bytes:
        with self._lock:
            if self._close_requested:
                return b""
            self._reading = True
        try:
            return self._stream.read(size)
        finally:
            with self._lock:
                self._reading = False
                close_now = self._close_requested
            if close_now:
                self._stream.close()

    def close(self) -> None:
        with self._lock:
            # The body iterator closes its source too, so this runs twice.
            if self._close_requested:
                return
            self._close_requested = True
            if self._reading:
                return
        self._stream.close()


class _AttachmentDownload(StreamingResponse):
    """Stream an open attachment and close it however the response ends.

    A ``background`` task cannot do the closing: under ASGI spec 2.4+ a client
    disconnect raises out of the response before background tasks run, which
    would leave the handle to be closed whenever garbage collection frees the
    body iterator.
    """

    def __init__(self, stream: BinaryIO, **kwargs: Any) -> None:
        guarded = _CloseAfterRead(stream)
        super().__init__(copy_stream(guarded), **kwargs)
        self._stream = guarded

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._stream.close()


def _register_attachment_endpoints(router: APIRouter, service: GraphService) -> None:
    # The store reads files and takes OS locks, so its calls run off the event
    # loop. asyncio.to_thread copies the context, so the request authorization
    # bound below reaches the service call.
    @router.get("/nodes/{node_id}/attachments")
    async def list_node_attachments(node_id: str, request: Request) -> Dict[str, Any]:
        """List a node's attachments, the limits, and whether uploads are allowed."""
        with use_request_authorization(headers=request.headers):
            result = await asyncio.to_thread(service.list_node_attachments, node_id)
        _raise_for_attachment_error(result)
        return {
            "attachments": result["attachments"],
            "limits": result["limits"],
            "uploads_allowed": result["uploads_allowed"],
        }

    @router.post("/nodes/{node_id}/attachments", status_code=201)
    async def add_node_attachment(
        node_id: str,
        request: Request,
        filename: str = Query("", max_length=4096),
    ) -> Dict[str, Any]:
        """Attach one file to a node.

        The body is the raw file bytes, not multipart: a multipart body is
        spooled by the framework before the handler runs, which would defeat
        the size checks. The name comes from ``filename``; the declared type
        from ``Content-Type`` and is kept for diagnosis only.
        """
        with use_request_authorization(headers=request.headers):
            result = await service.add_node_attachment(
                node_id,
                filename=filename,
                declared_content_type=request.headers.get("content-type"),
                content=request.stream(),
                content_length=_declared_content_length(request),
            )
        _raise_for_attachment_error(result)
        return result["attachment"]

    @router.get("/nodes/{node_id}/attachments/{attachment_id}")
    async def download_node_attachment(
        node_id: str, attachment_id: str, request: Request
    ) -> StreamingResponse:
        """Stream one attachment back, always as a download."""
        with use_request_authorization(headers=request.headers):
            result = await asyncio.to_thread(
                service.open_node_attachment, node_id, attachment_id
            )
        _raise_for_attachment_error(result)
        record = result["attachment"]
        stream = result["stream"]
        media_type = record["content_type"]
        if media_type in TEXT_TYPES:
            media_type = f"{media_type}; charset=utf-8"
        return _AttachmentDownload(
            stream,
            media_type=media_type,
            headers=_attachment_download_headers(record),
        )

    @router.delete("/nodes/{node_id}/attachments/{attachment_id}")
    async def delete_node_attachment(
        node_id: str, attachment_id: str, request: Request
    ) -> Dict[str, Any]:
        """Delete one attachment from a node."""
        with use_request_authorization(headers=request.headers):
            result = await asyncio.to_thread(
                service.delete_node_attachment, node_id, attachment_id
            )
        _raise_for_attachment_error(result)
        return {"success": True}


# ==================== Router Factory ====================


def _register_user_preference_endpoints(router: APIRouter, store) -> None:
    """The signed-in user's remembered interface preferences.

    The identity is only ever the user principal the auth middleware recorded;
    without one (anonymous, or the shared instance token) the defaults are
    returned and nothing is saved, so no request reads another user's values.
    """
    from backend.api_host.middleware import AUTHENTICATED_PRINCIPAL_SCOPE_KEY
    from backend.core.shape_library import library_identity
    from backend.core.user_preferences import PREFERENCE_DEFAULTS

    def _identity(http_request: Request) -> Optional[str]:
        principal = http_request.scope.get(AUTHENTICATED_PRINCIPAL_SCOPE_KEY)
        if store is None or not isinstance(principal, dict):
            return None
        if principal.get("kind") != "user":
            return None
        return library_identity(principal)

    @router.get("/user-preferences")
    def get_user_preferences(http_request: Request) -> Dict[str, Any]:
        identity = _identity(http_request)
        if identity is None:
            return {"signed_in": False, "preferences": dict(PREFERENCE_DEFAULTS)}
        return {"signed_in": True, "preferences": store.get(identity)}

    @router.put("/user-preferences")
    def put_user_preferences(
        request: UserPreferencesUpdateRequest, http_request: Request
    ) -> Dict[str, Any]:
        identity = _identity(http_request)
        if identity is None:
            raise HTTPException(
                status_code=403, detail="Saving preferences needs a signed-in user."
            )
        try:
            preferences = store.update(identity, request.model_dump(exclude_none=True))
        except OSError:
            logger.exception("Saving user preferences failed")
            raise HTTPException(status_code=503, detail="preferences not saved")
        return {"signed_in": True, "preferences": preferences}


def create_rest_router(
    service: GraphService,
    prefix: str = "",
    session_manager=None,
    rest_interfaces: Optional[List[RestInterfaceConfig]] = None,
    import_job_store: Optional["ExecutionStore"] = None,
    function_invocation_service=None,
    user_preferences=None,
) -> APIRouter:
    """
    Create a FastAPI router with all graph operation endpoints.

    Args:
        service: GraphService instance to use for operations
        prefix: Optional URL prefix for all routes
        session_manager: Optional SessionManager enabling shared-session
            endpoints (/sessions CRUD + ops + stream). When None, those routes
            are not registered.
        rest_interfaces: Optional explicit list of config-driven dedicated REST
            interfaces. When None, they are read from the loaded schema config
            (``config_loader.get_rest_interfaces()``).
        import_job_store: Durable store backing ``/import``'s background
            embedding jobs. When None, an ``InMemoryExecutionStore`` is used —
            fine for tests and standalone runs, but import jobs then do NOT
            survive a restart; production wiring (``backend/api_host/server.py``)
            passes a durable ``SqliteExecutionStore``.
        user_preferences: Optional ``UserPreferencesStore``. Without one,
            every request reads the defaults and saving is refused.

    Returns:
        Configured APIRouter
    """
    router = APIRouter(
        prefix=prefix,
        tags=["graph"],
        route_class=GraphJSONRoute,
    )

    if import_job_store is None:
        from backend.agents.execution import InMemoryExecutionStore

        import_job_store = InMemoryExecutionStore()

    if function_invocation_service is not None:
        from backend.functions.routes import register_function_routes

        register_function_routes(router, function_invocation_service)
        if getattr(function_invocation_service, "controls", None) is not None:
            from backend.functions.control_routes import register_control_routes

            register_control_routes(router, function_invocation_service)
        from backend.functions.operation_routes import register_operation_routes

        register_operation_routes(router, function_invocation_service)
        if hasattr(function_invocation_service, "webhook_token_store"):
            from backend.functions.routes import register_token_routes

            register_token_routes(
                router,
                function_invocation_service,
                function_invocation_service.webhook_token_store,
            )

    _register_search_endpoints(router, service)
    _register_similarity_endpoints(router, service)
    _register_node_crud_endpoints(router, service)
    _register_edge_crud_endpoints(router, service)
    _register_history_endpoints(router, service)
    _register_metadata_endpoints(router, service)
    _register_export_endpoints(router, service)
    _register_attachment_endpoints(router, service)
    _register_import_endpoints(router, service, import_job_store)
    if session_manager is not None:
        _register_session_endpoints(router, service, session_manager)
    _register_user_preference_endpoints(router, user_preferences)

    @router.get("/collect/{short_name}")
    async def get_collect_config(
        short_name: str = Path(
            ..., pattern=r"^[a-z0-9][a-z0-9-]{0,98}[a-z0-9]$|^[a-z0-9]$"
        ),
    ) -> Dict[str, Any]:
        """Get Active Knowledge Collection public config by short name.

        The AI prompt is intentionally excluded to prevent exposure of
        operator-configured instructions. The prompt is resolved server-side
        when the chat endpoint receives collection_short_name.
        """
        try:
            result = service.search_graph(
                query="", node_types=["ActiveKnowledgeCollection"], limit=500
            )
            nodes = result.get("nodes", [])
            for node in nodes:
                metadata = node.get("metadata") or {}
                if metadata.get("short_name") == short_name:
                    return {
                        "found": True,
                        "name": node.get("name", ""),
                        "short_name": short_name,
                        "introduction_text": metadata.get("introduction_text", ""),
                        "node_type_permissions": metadata.get(
                            "node_type_permissions", {}
                        ),
                    }
            raise HTTPException(
                status_code=404,
                detail=f"No Active Knowledge Collection found with short_name '{short_name}'",
            )
        except HTTPException:
            raise
        except Exception:
            logger.exception("Error in /collect/%s endpoint", short_name)
            raise HTTPException(status_code=500, detail="Internal server error")

    # Register config-driven dedicated interfaces last, after every fixed route
    # (including /collect/{short_name}), so a fixed route always wins if an
    # operator picks a colliding path.
    if rest_interfaces is None:
        rest_interfaces = get_rest_interfaces()
    _register_custom_interface_endpoints(router, service, rest_interfaces)

    return router
