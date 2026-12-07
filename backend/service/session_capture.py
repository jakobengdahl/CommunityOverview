"""``save_session_view``: capture a session's presentation as a new session.

The MCP tool and the REST route both answer through ``save_session_view`` here,
so the same input gives the same result on either surface
(docs/SESSION_SAVEDVIEW_COMPAT_CONTRACT.md, "Identity and capture").
"""

import functools
import logging
from typing import Any, Callable, Collection, Dict, Iterator, List, Optional, Tuple

from backend.config.config_loader import build_session_url
from backend.core.session_annotations import (
    ATTACHMENT_ID_KEYS,
    ATTACHMENT_TYPE_KEYS,
    annotation_link_fields,
    annotation_type_of,
)
from backend.core.session_manager import (
    CaptureRefused,
    LayoutBusy,
    OpBatchTooLarge,
    RevisionConflict,
    SessionLimitReached,
    SessionNotFound,
)
from backend.core.session_routing import WRITE
from backend.core.session_store import is_valid_session_id
from backend.runtime import session_context
from backend.runtime.authorization import GRAPH_ACTION_MUTATE, GRAPH_ACTION_READ

from . import access
from .staging import HookFailed

logger = logging.getLogger(__name__)

INVALID_SESSION_ID_MESSAGE = (
    "Invalid session ID format — expected DDDD-DDDD-DDDD-DDDD "
    "(the older DDDD-DDDD form is also accepted)"
)
TARGET = "save_session_view"
MAX_NAME_CHARS = 200

# Every error the operation answers with, and its REST status.
ERROR_STATUS = {
    "invalid_request": 400,
    "access_denied": 403,
    "session_not_found": 404,
    "revision_conflict": 409,
    "session_busy": 409,
    "staged_changes": 409,
    "invalid_presentation": 422,
    "session_too_large": 413,
    "too_many_sessions": 503,
    "storage_error": 503,
}

_REFUSALS = {
    SessionNotFound: "session_not_found",
    LayoutBusy: "session_busy",
    OpBatchTooLarge: "session_too_large",
    SessionLimitReached: "too_many_sessions",
}


class _Denied(Exception):
    pass


def _refused(code: str, **extra: Any) -> Dict[str, Any]:
    return {"success": False, "error": code, **extra}


# Before groups became annotations, the canvas stored them as nodes keyed
# "group-<n>"; such a canvas key names no graph node.
_LEGACY_GROUP_PREFIX = "group-"
_JS_MAX_SAFE_INTEGER = 2**53 - 1


def _annotation_ids(state: Dict[str, Any]) -> set:
    return {
        a["id"]
        for a in state.get("annotations") or []
        if isinstance(a, dict) and isinstance(a.get("id"), str)
    }


def _link_id(value: Any) -> Optional[str]:
    """The id the canvas resolves ``value`` to, ``None`` for no link.

    The canvas skips falsy values and stringifies the rest; an integer in
    the JS safe range stringifies alike in both languages, any other value
    (beyond it JS loses precision or switches to exponent form) is refused.
    """
    if not value:
        return None
    if isinstance(value, str):
        return value
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and abs(value) <= _JS_MAX_SAFE_INTEGER
    ):
        return str(value)
    raise CaptureRefused("invalid_presentation")


def _annotation_links(
    annotation: Dict[str, Any],
    annotation_ids: Collection[str],
    *,
    include_legacy_groups: bool = False,
) -> Iterator[Tuple[Any, Any, str, str]]:
    """``(holder, key, id, kind)`` for every id ``holder[key]`` an annotation
    links to, ``kind`` being ``"node"`` or ``"annotation"``.

    Every field the canvas resolves is read: a resource reference's
    ``target``, each attachment form and id alias (see
    ``annotation_link_fields``), the
    untyped canvas links and group members. An id other than a resource
    target counts as an annotation whenever the source stores an annotation
    under it, whatever type an attachment declares: the canvas resolves
    attachments by id alone. An annotation-typed link to no stored annotation
    is skipped, as is an untyped legacy ``group-`` canvas key. Raises
    CaptureRefused for a link value the canvas would not resolve as Python
    does.
    """
    for holder, key, declared in annotation_link_fields(annotation):
        value = _link_id(holder[key] if isinstance(holder, list) else holder.get(key))
        if value is None:
            continue
        resource = holder is annotation and key == "target"
        if not resource and value in annotation_ids:
            yield holder, key, value, "annotation"
        elif (
            declared is None
            and value.startswith(_LEGACY_GROUP_PREFIX)
            and not include_legacy_groups
        ):
            continue
        elif declared != "annotation":
            yield holder, key, value, "node"


def captured_node_ids(
    state: Dict[str, Any], *, include_legacy_groups: bool = False
) -> List[str]:
    """Every graph node id the captured canvas names, first use first.

    ``shape_revisions`` keys are not read: they outlive a node's removal from
    the canvas, so a removed node would be checked and reported missing.
    Position keys always name nodes; a shape override keyed by an annotation
    id belongs to that annotation.
    """
    annotation_ids = _annotation_ids(state)
    ids: Dict[str, None] = {}
    for key in ("node_refs", "hidden_node_ids", "dimmed_node_ids", "positions"):
        ids.update(dict.fromkeys(state.get(key) or []))
    ids.update(
        dict.fromkeys(
            i for i in (state.get("shape_overrides") or {}) if i not in annotation_ids
        )
    )
    canvas = [
        i
        for i in ids
        if isinstance(i, str)
        and (include_legacy_groups or not i.startswith(_LEGACY_GROUP_PREFIX))
    ]
    linked = [
        value
        for annotation in state.get("annotations") or []
        if isinstance(annotation, dict)
        for _, _, value, kind in _annotation_links(
            annotation, annotation_ids, include_legacy_groups=include_legacy_groups
        )
        if kind == "node"
    ]
    return list(dict.fromkeys(canvas + linked))


def backup_node_ids(state: Dict[str, Any]) -> List[str]:
    """Collect stored references conservatively, including stale shape history.

    Ambiguous canvas ids can name both an annotation and a graph node. Only
    explicitly annotation-typed attachments to existing annotations are local.
    """
    ids = captured_node_ids(state, include_legacy_groups=True)
    ids.extend(i for i in (state.get("shape_overrides") or {}) if isinstance(i, str))
    annotation_ids = _annotation_ids(state)
    for annotation in state.get("annotations") or []:
        if not isinstance(annotation, dict):
            continue
        members = annotation.get("member_node_ids")
        for holder, key, declared in annotation_link_fields(annotation):
            value = _link_id(
                holder[key] if isinstance(holder, list) else holder.get(key)
            )
            if value is not None and (
                declared != "annotation"
                or value not in annotation_ids
                or holder is members
            ):
                ids.append(value)
    ids.extend(
        key[5:]
        for key in (state.get("shape_revisions") or {})
        if isinstance(key, str) and key.startswith("node:")
    )
    return list(dict.fromkeys(ids))


def captured_session_ids(state: Dict[str, Any]) -> List[str]:
    """Session targets named by reference annotations."""
    ids: Dict[str, None] = {}
    for annotation in state.get("annotations") or []:
        if (
            isinstance(annotation, dict)
            and annotation_type_of(annotation) == "reference"
            and annotation.get("target_kind") == "session"
        ):
            target = annotation.get("target")
            if not isinstance(target, str) or not target:
                raise CaptureRefused("invalid_presentation")
            ids[target] = None
    return list(ids)


def _relink_nested(value: Any, fresh_ids: Dict[str, str]) -> None:
    """Point every attachment-shaped object nested anywhere in ``value`` that
    names a copied annotation at its fresh id, as session copy does."""
    if isinstance(value, dict):
        declared = next((value[k] for k in ATTACHMENT_TYPE_KEYS if value.get(k)), None)
        if declared in (None, "annotation"):
            for key in ATTACHMENT_ID_KEYS:
                target = value.get(key)
                if isinstance(target, (str, int)) and str(target) in fresh_ids:
                    value[key] = fresh_ids[str(target)]
        for child in value.values():
            _relink_nested(child, fresh_ids)
    elif isinstance(value, list):
        for child in value:
            _relink_nested(child, fresh_ids)


def relink_capture(state: Dict[str, Any], fresh_ids: Dict[str, str]) -> None:
    """Point every annotation link and shape override that names a copied
    annotation at its fresh id (``fresh_ids``: source id to copy id), and
    drop group members that are graph nodes off the captured canvas."""
    on_canvas = {i for i in state.get("node_refs") or [] if isinstance(i, str)}
    for annotation in state["annotations"]:
        links = list(_annotation_links(annotation, fresh_ids))
        for holder, key, value, kind in links:
            if kind == "annotation":
                holder[key] = fresh_ids[value]
        _relink_nested(annotation, fresh_ids)
        members = annotation.get("member_node_ids")
        if isinstance(members, list):
            graph = {i for h, i, _, kind in links if h is members and kind == "node"}
            annotation["member_node_ids"] = [
                m for i, m in enumerate(members) if i not in graph or m in on_canvas
            ]
    state["shape_overrides"] = {
        fresh_ids.get(k, k): v for k, v in (state.get("shape_overrides") or {}).items()
    }


def captured_edge_ids(state: Dict[str, Any]) -> List[str]:
    """Every graph edge id the captured presentation names, first use first."""
    ids: Dict[str, None] = {}
    for key in ("hidden_edge_ids", "dimmed_edge_ids"):
        ids.update(dict.fromkeys(state.get(key) or []))
    return [i for i in ids if isinstance(i, str)]


def _hook_call(callback: Callable[..., Any]) -> Callable[..., Any]:
    """``callback`` with anything it raises re-raised as HookFailed: a hook
    that could not answer has not authorized the capture."""

    def call(*args: Any, **kwargs: Any) -> Any:
        try:
            return callback(*args, **kwargs)
        except Exception as exc:
            raise HookFailed() from exc

    return call


def _valid(name: Any, expected_revision: Any) -> bool:
    return (
        isinstance(name, str)
        and bool(name.strip())
        and len(name) <= MAX_NAME_CHARS
        and type(expected_revision) is int
        and expected_revision >= 0
    )


def save_session_view(
    service: Any,
    session_manager: Any,
    session_id: Any,
    name: Any,
    expected_revision: Any,
) -> Dict[str, Any]:
    """Save ``session_id`` at ``expected_revision`` as a new session.

    Arguments arrive raw from either surface and are validated here. Errors
    carry only a code from ``ERROR_STATUS`` (plus ``current_revision`` on a
    conflict, after the source read was authorized, and the fixed id-format
    hint for a malformed session id): never hook reasons,
    exception text, referenced ids or the destination id.
    """
    if session_manager is None:
        return _refused("storage_error")
    if not isinstance(session_id, str) or not is_valid_session_id(session_id):
        return _refused("invalid_request", message=INVALID_SESSION_ID_MESSAGE)
    if not _valid(name, expected_revision):
        return _refused("invalid_request")
    # Run here by this caller's service; attach_sessions registers the
    # instance's own for a call routed in.
    session_manager.operations["save_session_view"] = functools.partial(
        _save_session_view, service, session_manager
    )
    return session_manager.route(
        "save_session_view",
        WRITE,
        session_id,
        {
            "session_id": session_id,
            "name": name.strip(),
            "expected_revision": expected_revision,
        },
    )


def _save_session_view(
    service: Any,
    session_manager: Any,
    session_id: str,
    name: str,
    expected_revision: int,
) -> Dict[str, Any]:
    """``save_session_view`` where its source session runs: the
    request-local checks are built here, from the request bound here."""
    hook = service.authorization_hook
    authorize = _hook_call(access.authorize_graph_access)

    authorize_refs = _hook_call(service.authorize_capture_refs)

    def authorize_capture(state: Dict[str, Any]) -> List[str]:
        # An unresolvable link is invalid_presentation, not a hook failure.
        result = authorize_refs(captured_node_ids(state), captured_edge_ids(state))
        if not result.get("success"):
            raise _Denied()
        return result["missing_node_ids"]

    def assign_access(copy_id: str) -> None:
        if access.assign_copied_session_access(
            hook,
            source_session_id=session_id,
            copy_session_id=copy_id,
            target=TARGET,
        ):
            raise _Denied()

    def revoke_access(copy_id: str) -> None:
        # The assignment failure is what the caller is answered with; a revoke
        # that also fails must not replace it.
        try:
            access.revoke_copied_session_access(
                hook,
                source_session_id=session_id,
                copy_session_id=copy_id,
                target=TARGET,
            )
        except Exception:
            logger.exception("Revoking access to a failed saved-view copy failed")

    # Graph reads for the capture run outside any session the caller is in.
    with session_context.bind_session(None):
        try:
            # A source the caller may not read is concealed as missing.
            if authorize(
                hook,
                action=GRAPH_ACTION_READ,
                target="get_visualization_session",
                session_id=session_id,
            ):
                return _refused("session_not_found")
            if authorize(
                hook, action=GRAPH_ACTION_MUTATE, target="create_visualization_session"
            ):
                return _refused("access_denied")
            session, missing = session_manager.save_session_view(
                session_id,
                name,
                expected_revision,
                authorize_capture=authorize_capture,
                relink_capture=relink_capture,
                assign_access=_hook_call(assign_access),
                revoke_access=revoke_access,
            )
        except (_Denied, HookFailed):
            return _refused("access_denied")
        except RevisionConflict as exc:
            return _refused("revision_conflict", current_revision=exc.actual)
        except CaptureRefused as exc:
            return _refused(exc.code)
        except tuple(_REFUSALS) as exc:
            return _refused(
                next(code for kind, code in _REFUSALS.items() if isinstance(exc, kind))
            )
        except Exception:
            # Document and staged-layer stores raise their own types (OSError,
            # LayerStoreError, database driver errors); none may escape as a 500.
            logger.exception("Saving a session view failed in storage")
            return _refused("storage_error")
    # Report only the references the copy kept: relink_capture drops group
    # members that are graph nodes off the captured canvas.
    kept = set(captured_node_ids(session.state))
    return {
        "success": True,
        "kind": "saved_session",
        "source_session_id": session_id,
        "source_revision": expected_revision,
        "session_id": session.id,
        "revision": session.seq,
        "session_url": build_session_url(session.id),
        "missing_node_ids": [i for i in missing if i in kept],
    }
