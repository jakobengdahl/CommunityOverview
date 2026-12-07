"""Capture a session as a validated, self-contained template document."""

import copy
import logging
import math
from datetime import datetime, timezone

from backend.config.config_loader import SYSTEM_NODE_TYPES, ConfigLoader
from backend.config.node_shapes import resolve_shape
from backend.core.layer_store import LayerRaced
from backend.core.session_annotations import (
    ATTACHMENT_ID_KEYS,
    annotation_link_fields,
    annotation_type_of,
)
from backend.core.session_manager import (
    CaptureRefused,
    LayoutBusy,
    RevisionConflict,
    SessionNotFound,
)
from backend.core.session_routing import WRITE
from backend.core.session_store import _DEFAULT_MAX_ANNOTATIONS, is_valid_session_id
from backend.core.template_store import (
    ALLOWED_METADATA,
    TemplateError,
    validate_template,
)
from backend.runtime import session_context
from backend.runtime.authorization import GRAPH_ACTION_READ

from . import access
from .session_capture import (
    _annotation_links,
    _hook_call,
    _LEGACY_GROUP_PREFIX,
    _link_id,
    INVALID_SESSION_ID_MESSAGE,
)
from .staging import HookFailed

logger = logging.getLogger(__name__)


def _line_points(annotation):
    """Explicit line coordinates, including legacy and nested endpoints."""
    if annotation_type_of(annotation) != "line":
        return []
    points = []
    for payload in (annotation, annotation.get("content")):
        if not isinstance(payload, dict):
            continue
        points.extend(payload.get(k) for k in ("from", "to"))
        for field in ("start", "end", "startEndpoint", "endEndpoint"):
            endpoint = payload.get(field)
            if isinstance(endpoint, dict):
                point = endpoint.get("point") or endpoint.get("position") or endpoint
                if isinstance(point, dict) and ("x" in point or "y" in point):
                    points.append(point)
    return [p for p in points if isinstance(p, dict)]


def _freehand_points(annotation):
    if annotation_type_of(annotation) != "freehand":
        return []
    points = []
    for payload in (annotation, annotation.get("content")):
        if isinstance(payload, dict) and isinstance(payload.get("points"), list):
            points.extend(p for p in payload["points"] if isinstance(p, dict))
    return points


def _rendered_bounds(positions, annotations, *, legacy=False):
    """Canvas-space bounds, including fallback geometry and point-based marks."""
    boxes = []
    # Placement sizes are specified in docs/TEMPLATES_CONTRACT.md.
    bases = {
        "rectangle": (200, 120),
        "rectangle-flat": (240, 96),
        "triangle-up": (240, 180),
        "triangle-down": (240, 180),
    }
    for position, definition in positions:
        p = position or {}
        px, py = p.get("x", 0), p.get("y", 0)
        base = (definition or {}).get("base")
        scale = (definition or {}).get("scale", 1)
        width, height = bases.get(base, (200, 100))
        label = 28 * scale if base in ("triangle-up", "triangle-down") else 0
        boxes.append((px, py - label, px + width * scale, py + height * scale))
    for annotation in annotations:
        points = _line_points(annotation)
        points += _freehand_points(annotation)
        if annotation_type_of(annotation) == "line":
            if not legacy:
                points = []
            # The canvas derives absent endpoints from position and dx/dy.
            start = (
                annotation.get("from")
                or annotation.get("position")
                or annotation.get("geometry")
                or {}
            )
            end = annotation.get("to") or {
                "x": start.get("x", 0) + annotation.get("dx", 160),
                "y": start.get("y", 0) + annotation.get("dy", 0),
            }
            points.extend((start, end))
        if not legacy and annotation_type_of(annotation) == "freehand" and not points:
            points = [annotation.get("position") or annotation.get("geometry") or {}]
        if points:
            boxes.extend(
                (p.get("x", 0), p.get("y", 0), p.get("x", 0), p.get("y", 0))
                for p in points
            )
            continue
        position = annotation.get("position") or annotation.get("geometry") or {}
        geometry = annotation.get("geometry") or {}
        size = annotation.get("size") or geometry
        kind = annotation_type_of(annotation)
        default = (
            (220, 72)
            if kind == "reference"
            else (160, 160)
            if kind == "heatmap"
            else (160, 96)
        )
        px, py = (
            geometry.get("x", position.get("x", 0)),
            geometry.get("y", position.get("y", 0)),
        )
        width = geometry.get(
            "w", geometry.get("width", size.get("w", size.get("width", default[0])))
        )
        height = geometry.get(
            "h", geometry.get("height", size.get("h", size.get("height", default[1])))
        )
        width, height = max(0, width), max(0, height)
        rotation = geometry.get("rotation", annotation.get("rotation", 0))
        if rotation is None:
            rotation = 0
        if not legacy:
            angle = math.radians(_placement_number(rotation) % 360)
            rotated_width = abs(width * math.cos(angle)) + abs(height * math.sin(angle))
            rotated_height = abs(width * math.sin(angle)) + abs(
                height * math.cos(angle)
            )
            px -= (rotated_width - width) / 2
            py -= (rotated_height - height) / 2
            width, height = rotated_width, rotated_height
        boxes.append((px, py, px + width, py + height))
    if not boxes:
        return None
    for box in boxes:
        for value in box:
            _placement_number(value)
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


class _InvalidPlacement(Exception):
    pass


def _placement_number(value):
    try:
        if type(value) not in (int, float) or not math.isfinite(value):
            raise _InvalidPlacement
    except OverflowError:
        raise _InvalidPlacement from None
    return value


def _shape(node, state, config, saved):
    overrides = state.get("shape_overrides") or {}
    defaults = state.get("type_shapes") or {}
    selection = overrides.get(node.id, defaults.get(node.type_str))
    result = resolve_shape(
        node.id,
        node.type_str,
        shape_overrides=overrides,
        type_shapes=defaults,
        node_types=config["types"],
        config_shapes=config["shapes"],
        saved_shapes=saved,
    )
    definition = result["definition"]
    if definition is None:
        return {"ref": None, "inline": None, "builtin": True}
    if selection is None:
        name = config["types"].get(node.type_str, {}).get("shape")
        ref = f"config:{name}" if name else None
    else:
        ref = selection.get("ref")
    return {"ref": ref, "inline": definition, "builtin": False}


def _annotations(source, selected, node_keys):
    annotations = copy.deepcopy(selected)
    all_ids = {a.get("id") for a in source if isinstance(a, dict)}
    # Resolve and authorize links even on references whose targets cannot be
    # represented in the template. A reference without its resource target
    # is invalid, so omit that annotation and links to it from the document.
    linked = []
    kept = []
    for annotation in annotations:
        content = annotation.get("content")
        merged = {**annotation, **(content if isinstance(content, dict) else {})}
        for payload in (annotation, content):
            if isinstance(payload, dict):
                resolved_payload = {
                    **payload,
                    "type": annotation.get("type"),
                    "kind": annotation.get("kind"),
                    "target_kind": merged.get("target_kind"),
                }
                linked.extend(
                    v
                    for _, _, v, kind in _annotation_links(resolved_payload, all_ids)
                    if kind == "node"
                )
        target = merged.get("target")
        if (
            annotation_type_of(annotation) == "reference"
            and merged.get("target_kind") == "resource"
            and target
            and _link_id(target) not in node_keys
        ):
            continue
        kept.append(annotation)
    annotations = kept
    ids = {a.get("id") for a in annotations if isinstance(a, dict)}
    for annotation in annotations:
        content = annotation.get("content")
        target_kind = annotation.get("target_kind")
        if isinstance(content, dict):
            target_kind = content.get("target_kind", target_kind)
        for payload in (annotation, content):
            if not isinstance(payload, dict):
                continue
            resolved_payload = {
                **payload,
                "type": annotation.get("type"),
                "kind": annotation.get("kind"),
                "target_kind": target_kind,
            }
            resolved = {
                (id(h), k): (v, kind)
                for h, k, v, kind in _annotation_links(resolved_payload, all_ids)
            }
            # The attachment dicts a link can sit in, by identity, with the
            # dict and key holding each; endpoint dicts are not containers,
            # their point stays valid once a link is dropped.
            containers = {}
            for field in ("attachment", "anchor"):
                if isinstance(payload.get(field), dict):
                    containers[id(payload[field])] = (payload, field)
            for field in ("start", "startEndpoint", "end", "endEndpoint"):
                endpoint = payload.get(field)
                if isinstance(endpoint, dict) and isinstance(
                    endpoint.get("attachment"), dict
                ):
                    containers[id(endpoint["attachment"])] = (endpoint, "attachment")
            removals = []
            for holder, key, declared in annotation_link_fields(resolved_payload):
                value = _link_id(
                    holder[key] if isinstance(holder, list) else holder.get(key)
                )
                if value is None:
                    continue
                link = resolved.get((id(holder), key))
                if holder is resolved_payload:
                    holder = payload
                # The canvas resolves an id naming an annotation as one even
                # in a node-only field; the template format cannot hold that.
                node_only = isinstance(holder, list) or declared == "node"
                target = (
                    node_keys.get(value)
                    if link and link[1] == "node"
                    else value
                    if link and value in ids and not node_only
                    else None
                )
                if target is None:
                    removals.append((holder, key))
                else:
                    holder[key] = target
            for holder, key in reversed(removals):
                if isinstance(holder, list):
                    del holder[key]
                else:
                    holder.pop(key, None)
            # An attachment left without an id is invalid; drop it whole.
            for holder, _ in removals:
                parent = containers.get(id(holder))
                if parent and not any(holder.get(k) for k in ATTACHMENT_ID_KEYS):
                    parent[0].pop(parent[1], None)
    return annotations, linked


def capture_template(
    service,
    session_manager,
    session_id,
    *,
    template_id,
    name,
    created_by,
    expected_revision,
    description="",
    tags=None,
    node_ids=None,
    annotation_ids=None,
):
    """Return a v1 document or a stable error; this function never persists it."""
    if (
        not isinstance(session_id, str)
        or not is_valid_session_id(session_id)
        or not isinstance(template_id, str)
        or not is_valid_session_id(template_id)
        or not isinstance(name, str)
        or not name.strip()
        or not isinstance(created_by, str)
        or not created_by
        or type(expected_revision) is not int
        or expected_revision < 0
        or any(
            v is not None
            and (not isinstance(v, list) or any(not isinstance(i, str) for i in v))
            for v in (node_ids, annotation_ids)
        )
    ):
        return {"success": False, "error": "invalid_request"}
    try:
        with (
            session_context.bind_session(None),
            session_manager.store._lock,
            session_manager.store._backend.transaction(),
        ):
            if _hook_call(access.authorize_graph_access)(
                service.authorization_hook,
                action=GRAPH_ACTION_READ,
                target="get_visualization_session",
                session_id=session_id,
            ):
                return {"success": False, "error": "session_not_found"}
            source, _ = session_manager.capture_source(session_id, expected_revision)
            state = copy.deepcopy(source.state)
            all_annotations = state.get("annotations") or []
            whole = node_ids is None and annotation_ids is None
            membership = state.get("node_refs") or []
            requested = membership if whole else (node_ids or [])
            # Like annotation_ids, explicit node_ids select from the session only.
            requested = list(
                dict.fromkeys(
                    i
                    for i in requested
                    if isinstance(i, str)
                    and i in membership
                    and not i.startswith(_LEGACY_GROUP_PREFIX)
                )
            )
            annotations = (
                all_annotations
                if whole
                else [
                    a
                    for a in all_annotations
                    if isinstance(a, dict) and a.get("id") in (annotation_ids or [])
                ]
            )
            storage = service._storage
            decision = _hook_call(access.evaluate_graph_access)(
                service.authorization_hook,
                action=GRAPH_ACTION_READ,
                target="save_session_view",
            )
            if not decision.allowed:
                return {"success": False, "error": "access_denied"}
            existing = {i: storage.get_node(i) for i in requested}
            nodes = {
                i: n
                for i, n in existing.items()
                if n is not None and n.type_str not in SYSTEM_NODE_TYPES
            }
            used = {a.get("id") for a in annotations if isinstance(a, dict)}
            keys = {}
            for index, node_id in enumerate(nodes):
                key = f"node-{index}"
                while key in used:
                    key += "-"
                used.add(key)
                keys[node_id] = key
            selected_count = len(annotations)
            annotations, linked = _annotations(all_annotations, annotations, keys)
            # As on the save path: under narrowing a missing ref is denied too.
            refs = _hook_call(service.authorize_capture_refs)(
                list(dict.fromkeys(requested + linked)), []
            )
            if not refs.get("success"):
                return {"success": False, "error": "access_denied"}
            # After authorization so a denial wins; counted before omitted
            # references were dropped so they cannot bypass the limit.
            if selected_count > _DEFAULT_MAX_ANNOTATIONS:
                return {"success": False, "error": "annotations_limit"}
            config = ConfigLoader().config
            shapes = {k: v.model_dump() for k, v in config.node_shapes.items()}
            types = {k: v.model_dump() for k, v in config.schema_.node_types.items()}
            library = session_manager.shape_library
            saved = (
                {k: v["definition"] for k, v in library.snapshot()["entries"].items()}
                if library
                else {}
            )
            positions = state.get("positions") or {}
            captured = []
            for i, node in nodes.items():
                snapshot = node.to_dict()
                snapshot = {
                    k: snapshot[k]
                    for k in (
                        "type",
                        "name",
                        "description",
                        "summary",
                        "tags",
                        "subtypes",
                        "metadata",
                    )
                }
                snapshot["metadata"] = {
                    k: v
                    for k, v in snapshot["metadata"].items()
                    if k in ALLOWED_METADATA
                }
                captured.append(
                    {
                        "key": keys[i],
                        "source_node_id": i,
                        "snapshot": snapshot,
                        "position": positions.get(i, {"x": 0, "y": 0}),
                        "hidden": i in (state.get("hidden_node_ids") or []),
                        "shape": _shape(
                            node, state, {"types": types, "shapes": shapes}, saved
                        ),
                    }
                )
            edges = []
            for edge in storage.get_edges_between_nodes(list(nodes)):
                if not access.is_edge_visible(edge, storage, decision.graph_access):
                    continue
                edges.append(
                    {
                        "source_edge_id": edge.id,
                        "type": edge.type_str,
                        "source": keys[edge.source],
                        "target": keys[edge.target],
                        "label": edge.label,
                    }
                )
            points = [n["position"] for n in captured]
            points += [
                a.get("position") or a.get("geometry")
                for a in annotations
                if isinstance(a, dict) and (a.get("position") or a.get("geometry"))
            ]
            # Geometry is not validated on write; a resize-only update can
            # store a size without a position, which the canvas reads as 0.
            xs = [p.get("x", 0) for p in points]
            ys = [p.get("y", 0) for p in points]
            bounds = {
                "x": min(xs, default=0),
                "y": min(ys, default=0),
                "width": max(xs, default=0) - min(xs, default=0),
                "height": max(ys, default=0) - min(ys, default=0),
            }
            doc = {
                "schema_version": 1,
                "template_id": template_id,
                "name": name.strip(),
                "description": description,
                "tags": tags if tags is not None else [],
                "revision": 0,
                "created_by": created_by,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "source_session_id": session_id,
                "source_session_revision": source.seq,
                "nodes": captured,
                "edges": edges,
                "annotation_document": {
                    "schema_version": 1,
                    "annotations": annotations,
                },
                "bounds": bounds,
                "thumbnail": None,
            }
            return {"success": True, "document": validate_template(doc)}
    except TemplateError as exc:
        return {"success": False, "error": exc.code}
    except CaptureRefused as exc:
        return {"success": False, "error": exc.code}
    except HookFailed:
        # As on the save path: a hook that could not answer has not authorized.
        return {"success": False, "error": "access_denied"}
    except RevisionConflict:
        return {"success": False, "error": "revision_conflict"}
    except (LayoutBusy, SessionNotFound) as exc:
        return {
            "success": False,
            "error": "session_busy"
            if isinstance(exc, LayoutBusy)
            else "session_not_found",
        }
    except (TypeError, ValueError, KeyError, AttributeError):
        return {"success": False, "error": "invalid_presentation"}

    except Exception:
        return {"success": False, "error": "storage_error"}


# The session authorization seam also governs templates in open core.
ERROR_STATUS = {
    "unsupported_mode": 400,
    "schema_mismatch": 422,
    "layer_full": 422,
    "session_seq_conflict": 409,
    "invalid_request": 400,
    "access_denied": 403,
    "read_only": 403,
    "template_not_found": 404,
    "session_not_found": 404,
    "revision_conflict": 409,
    "session_busy": 409,
    "staged_changes": 409,
    "invalid_presentation": 422,
    "nodes_limit": 413,
    "edges_limit": 413,
    "annotations_limit": 413,
    "session_too_large": 413,
    "storage_error": 503,
}


def _authorize(service, action, target, session_id=None):
    from backend.runtime.session_context import bind_session

    try:
        # Collection operations have no session target, regardless of any MCP binding.
        with bind_session(None):
            denied = access.authorize_graph_access(
                service.authorization_hook,
                action=action,
                target=target,
                session_id=session_id,
            )
        return denied is None
    except Exception:
        return False


def _failure(code, **extra):
    return {"success": False, "error": code, **extra}


def _conflict(store, template_id):
    # The CAS lost to a concurrent writer; answer with what it wrote.
    try:
        doc = store.get(template_id)
    except Exception:
        return _failure("storage_error")
    if doc is None:
        return _failure("template_not_found")
    return _failure("revision_conflict", current_revision=doc["revision"])


def _metadata(name, description, tags):
    return (
        isinstance(name, str)
        and bool(name.strip())
        and len(name) <= 200
        and isinstance(description, str)
        and isinstance(tags, list)
        and all(isinstance(tag, str) for tag in tags)
    )


def save_template(
    service,
    manager,
    session_id,
    name,
    expected_revision,
    node_ids=None,
    annotation_ids=None,
    description="",
    tags=None,
):
    import secrets
    from backend.runtime.authorization import GRAPH_ACTION_MUTATE

    if manager is None:
        return _failure("storage_error")
    if not isinstance(session_id, str) or not is_valid_session_id(session_id):
        return _failure("invalid_request", message=INVALID_SESSION_ID_MESSAGE)
    tags = [] if tags is None else tags
    if not _metadata(name, description, tags):
        return _failure("invalid_request")
    if not _authorize(service, GRAPH_ACTION_MUTATE, "create_visualization_session"):
        return _failure("access_denied")
    try:
        store = manager.template_store
        with (
            manager.store._lock,
            manager.store._backend.transaction(),
            store._backend.transaction(),
        ):
            for _ in range(100):
                template_id = "-".join(
                    f"{secrets.randbelow(10000):04d}" for _ in range(4)
                )
                # Templates authorize as sessions by id, so a template id
                # must never name a session, live or retired.
                if (
                    not store.holds(template_id)
                    and not manager.store.exists(template_id)
                    and manager.write_modes.staged_status(template_id) == "none"
                ):
                    break
            else:
                return _failure("storage_error")
            result = capture_template(
                service,
                manager,
                session_id,
                template_id=template_id,
                name=name,
                created_by=access.build_mutation_actor_id(
                    target="create_visualization_session"
                ),
                expected_revision=expected_revision,
                description=description,
                tags=tags,
                node_ids=node_ids,
                annotation_ids=annotation_ids,
            )
            if not result["success"]:
                if result["error"] == "invalid_document":
                    result["error"] = "invalid_presentation"
                return result
            hook = service.authorization_hook
            try:
                with session_context.bind_session(None):
                    denied = access.assign_copied_session_access(
                        hook,
                        source_session_id=session_id,
                        copy_session_id=template_id,
                        target="save_template",
                    )
            except Exception:
                denied = True
            if denied:
                # A refusing or raising hook may still have granted something.
                try:
                    with session_context.bind_session(None):
                        access.revoke_copied_session_access(
                            hook,
                            source_session_id=session_id,
                            copy_session_id=template_id,
                            target="save_template",
                        )
                except Exception:
                    logger.exception("Revoking access to an unsaved template failed")
                return _failure("access_denied")
            try:
                saved = store.save(result["document"], 0)
            except Exception:
                with session_context.bind_session(None):
                    access.revoke_copied_session_access(
                        hook,
                        source_session_id=session_id,
                        copy_session_id=template_id,
                        target="save_template",
                    )
                raise
            return {"success": True, "template": saved}
    except Exception:
        return _failure("storage_error")


def list_templates(service, manager, query=None, tags=None, limit=None):
    if manager is None:
        return _failure("storage_error")
    if (
        (query is not None and not isinstance(query, str))
        or (
            tags is not None
            and (
                not isinstance(tags, list) or any(not isinstance(t, str) for t in tags)
            )
        )
        or (limit is not None and (type(limit) is not int or limit < 1))
    ):
        return _failure("invalid_request")
    if not _authorize(service, GRAPH_ACTION_READ, "list_visualization_sessions"):
        return _failure("access_denied")
    try:
        docs = [
            (
                {**doc, "source": "profile"}
                if manager.template_store.is_profile(doc["template_id"])
                else doc
            )
            for doc in manager.template_store.list()
            if _authorize(
                service,
                GRAPH_ACTION_READ,
                "get_visualization_session",
                doc["template_id"],
            )
            and (
                not query
                or query.casefold()
                in (doc["name"] + " " + doc["description"]).casefold()
            )
            and (not tags or set(tags) <= set(doc["tags"]))
        ]
        return {"success": True, "templates": docs[:limit], "count": len(docs[:limit])}
    except Exception:
        return _failure("storage_error")


def get_template(service, manager, template_id):
    if manager is None:
        return _failure("storage_error")
    if not isinstance(template_id, str) or not is_valid_session_id(template_id):
        return _failure("invalid_request")
    if not _authorize(
        service, GRAPH_ACTION_READ, "get_visualization_session", template_id
    ):
        return _failure("access_denied")
    try:
        doc = manager.template_store.get(template_id)
        return (
            {
                "success": True,
                "template": (
                    {**doc, "source": "profile"}
                    if manager.template_store.is_profile(template_id)
                    else doc
                ),
            }
            if doc
            else _failure("template_not_found")
        )
    except Exception:
        return _failure("storage_error")


def update_template(
    service,
    manager,
    template_id,
    expected_revision,
    name=None,
    description=None,
    tags=None,
    replace_from=None,
):
    from backend.runtime.authorization import GRAPH_ACTION_MUTATE

    if manager is None:
        return _failure("storage_error")
    if (
        not isinstance(template_id, str)
        or not is_valid_session_id(template_id)
        or type(expected_revision) is not int
        or expected_revision < 0
    ):
        return _failure("invalid_request")
    if not _authorize(
        service, GRAPH_ACTION_MUTATE, "visualization_session", template_id
    ):
        return _failure("access_denied")
    try:
        store = manager.template_store
        with (
            manager.store._lock,
            manager.store._backend.transaction(),
            store._backend.transaction(),
        ):
            try:
                doc = store.get(template_id)
            except TemplateError:
                # An unreadable stored document, as get_template answers it.
                return _failure("storage_error")
            if doc is None:
                return _failure("template_not_found")
            if store.is_profile(template_id):
                return _failure("read_only")
            if doc["revision"] != expected_revision:
                return _failure("revision_conflict", current_revision=doc["revision"])
            new_name = doc["name"] if name is None else name
            new_description = doc["description"] if description is None else description
            new_tags = doc["tags"] if tags is None else tags
            if not _metadata(new_name, new_description, new_tags):
                return _failure("invalid_request")
            if replace_from is not None:
                if not isinstance(replace_from, dict) or set(replace_from) - {
                    "session_id",
                    "expected_revision",
                    "node_ids",
                    "annotation_ids",
                }:
                    return _failure("invalid_request", field="replace_from")
                result = capture_template(
                    service,
                    manager,
                    replace_from.get("session_id"),
                    template_id=template_id,
                    name=new_name,
                    created_by=doc["created_by"],
                    expected_revision=replace_from.get("expected_revision"),
                    description=new_description,
                    tags=new_tags,
                    node_ids=replace_from.get("node_ids"),
                    annotation_ids=replace_from.get("annotation_ids"),
                )
                if not result["success"]:
                    if result["error"] == "invalid_document":
                        result["error"] = "invalid_presentation"
                    return {**result, "field": "replace_from"}
                fresh = result["document"]
                for key in (
                    "source_session_id",
                    "source_session_revision",
                    "nodes",
                    "edges",
                    "annotation_document",
                    "bounds",
                    "thumbnail",
                ):
                    doc[key] = fresh[key]
            doc.update(
                name=new_name.strip(), description=new_description, tags=new_tags
            )
            return {"success": True, "template": store.save(doc, expected_revision)}
    except TemplateError as exc:
        if exc.code == "revision_conflict":
            return _conflict(store, template_id)
        return _failure("invalid_request")
    except Exception:
        return _failure("storage_error")


def delete_template(service, manager, template_id, expected_revision):
    from backend.runtime.authorization import GRAPH_ACTION_MUTATE

    if manager is None:
        return _failure("storage_error")
    if (
        not isinstance(template_id, str)
        or not is_valid_session_id(template_id)
        or type(expected_revision) is not int
        or expected_revision < 0
    ):
        return _failure("invalid_request")
    if not _authorize(
        service, GRAPH_ACTION_MUTATE, "delete_visualization_session", template_id
    ):
        return _failure("access_denied")
    try:
        manager.template_store.delete(template_id, expected_revision)
        return {"success": True, "deleted": True}
    except TemplateError as exc:
        if exc.code == "not_found":
            return _failure("template_not_found")
        if exc.code == "read_only":
            return _failure("read_only")
        return _conflict(manager.template_store, template_id)
    except Exception:
        return _failure("storage_error")


class _CopyRefused(Exception):
    pass


class _RollbackIncomplete(Exception):
    """A failed copy whose undo left graph, layer or session changes behind."""

    def __init__(self, residue):
        super().__init__("template insertion rollback incomplete")
        self.residue = residue


def insert_template(
    service,
    manager,
    session_id,
    template_id,
    mode="copy",
    x=None,
    y=None,
    expected_revision=None,
    template_revision=None,
    expected_session_seq=None,
):
    """Insert a template snapshot or its source nodes into a session, where
    the session runs (backend/core/session_routing.py)."""
    if manager is None:
        return _failure("storage_error")
    if not isinstance(session_id, str) or not is_valid_session_id(session_id):
        return _failure("invalid_request", message=INVALID_SESSION_ID_MESSAGE)
    arguments = {
        "session_id": session_id,
        "template_id": template_id,
        "mode": mode,
        "x": x,
        "y": y,
        "expected_revision": expected_revision,
        "template_revision": template_revision,
        "expected_session_seq": expected_session_seq,
    }
    if manager.bound_service is None:
        # No service registered the operation to route to: run it here.
        return _insert_template(service, manager, **arguments)
    return manager.route("insert_template", WRITE, session_id, arguments)


def _insert_template(
    service,
    manager,
    session_id,
    template_id,
    mode="copy",
    x=None,
    y=None,
    expected_revision=None,
    template_revision=None,
    expected_session_seq=None,
):
    import math
    import secrets
    from backend.runtime.authorization import GRAPH_ACTION_MUTATE
    from backend.core.session_store import OpError, AnnotationLimitReached
    from backend.core.session_manager import OpBatchTooLarge, _check_op_image_sizes
    from .session_capture import relink_capture

    def valid_coordinate(value):
        if type(value) not in (int, float):
            return False
        try:
            return math.isfinite(value)
        except OverflowError:
            return False

    if manager is None:
        return _failure("storage_error")
    if not isinstance(session_id, str) or not is_valid_session_id(session_id):
        return _failure("invalid_request", message=INVALID_SESSION_ID_MESSAGE)
    if (
        not isinstance(template_id, str)
        or not is_valid_session_id(template_id)
        or any(
            v is not None and (type(v) is not int or v < 0)
            for v in (expected_revision, template_revision, expected_session_seq)
        )
        or (x is None) != (y is None)
        or (x is not None and not all(valid_coordinate(v) for v in (x, y)))
    ):
        return _failure("invalid_request")
    if mode not in ("reference", "copy"):
        return _failure("invalid_request")
    if not _authorize(service, GRAPH_ACTION_MUTATE, "add_nodes_to_session", session_id):
        return _failure("access_denied")
    try:
        # Staged writes take the session store before graph locks, as staging does.
        from contextlib import ExitStack

        with ExitStack() as locks:
            locks.enter_context(manager.store._lock)
            locks.enter_context(manager.store._backend.transaction())
            if mode == "copy":
                locks.enter_context(service._storage.node_lifecycle_lock)
                locks.enter_context(service._storage.write_lock)
            locks.enter_context(manager.template_store._backend.transaction())
            # A copy whose session store joins the graph's transactions writes
            # the graph, layers and session in one unit: all commit or none.
            in_unit = mode == "copy" and manager.store.joins(
                service._storage.persistence_backend
            )
            # Keys before the shape library's lock (read below): a profile
            # template and a cached session issue no statement first.
            checkout = getattr(manager.store._backend, "checkout", None)
            if in_unit:
                locks.enter_context(service._storage.unit_of_work())
            elif checkout is not None:
                checkout()
            result = get_template(service, manager, template_id)
            if not result["success"]:
                return result
            doc = result["template"]
            if template_revision is not None and template_revision != doc["revision"]:
                return _failure("revision_conflict", current_revision=doc["revision"])
            if manager._lock(session_id).locked():
                return _failure("session_busy")
            session = manager.get_session(session_id)
            if session is None or manager.write_modes.is_retired(session_id):
                return _failure("session_not_found")
            # Before any graph or layer write a copy makes for the session.
            manager.store.check_epoch(session_id)
            if expected_revision is not None and session.seq != expected_revision:
                return _failure("revision_conflict", current_revision=session.seq)
            if expected_session_seq is not None and session.seq != expected_session_seq:
                return _failure(
                    "session_seq_conflict",
                    expected_session_seq=expected_session_seq,
                    session_seq=session.seq,
                )
            staged_target = mode == "copy" and (
                session.write_mode == "staged"
                or manager.write_modes.staged_status(session_id) != "none"
            )
            if mode == "copy":
                attached = service.session_gate.session_manager
                if attached is not None and attached is not manager:
                    return _failure("storage_error")
                if attached is None:
                    # Keep the shared service unchanged while routing this write
                    # through the explicitly supplied manager's session gate;
                    # the copy reads through it, never binds it.
                    service = copy.copy(service)
                    service.use_session_gate(manager)
            known = {}
            if mode == "reference":
                ids = list(dict.fromkeys(n["source_node_id"] for n in doc["nodes"]))
                with service.reading_in(session_id):
                    resolved = service.resolve_session_node_semantics(
                        ids, action=GRAPH_ACTION_MUTATE, target="add_nodes_to_session"
                    )
                if not resolved.get("success"):
                    return _failure("access_denied")
                known = resolved.get("nodes") or {}
            present = set(session.state.get("node_refs", []))
            added, skipped, keys = [], [], {}
            positions, overrides = {}, {}
            hidden = list(session.state.get("hidden_node_ids", []))
            config_data = ConfigLoader().config
            if mode == "copy":
                from backend.core import Node

                missing = sorted(
                    {n["snapshot"]["type"] for n in doc["nodes"]}
                    - set(config_data.schema_.node_types)
                )
                if missing:
                    return _failure("schema_mismatch", types=missing)
                copies = []
                for node in doc["nodes"]:
                    snapshot = copy.deepcopy(node["snapshot"])
                    snapshot["metadata"]["template"] = {
                        "id": template_id,
                        "revision": doc["revision"],
                        "key": node["key"],
                    }
                    copies.append(Node(**snapshot))
                copy_ids = {
                    node["key"]: new.id for node, new in zip(doc["nodes"], copies)
                }
                copies_by_key = dict(
                    zip((node["key"] for node in doc["nodes"]), copies)
                )
            shape_config = {
                "types": {
                    k: v.model_dump() for k, v in config_data.schema_.node_types.items()
                },
                "shapes": {
                    k: v.model_dump() for k, v in config_data.node_shapes.items()
                },
            }
            library = manager.shape_library
            entries = library.backend.read()["entries"] if library else {}
            saved = {
                k: v["definition"]
                for k, v in entries.items()
                if v and not v.get("deleted") and "definition" in v
            }

            def source_definition(node):
                shape = node.get("shape") or {}
                ref = shape.get("ref")
                if shape.get("builtin"):
                    return None
                if ref:
                    namespace, name = ref.split(":", 1)
                    if namespace == "saved" and entries.get(name, {}).get("deleted"):
                        return None
                    return (
                        saved if namespace == "saved" else shape_config["shapes"]
                    ).get(name) or shape.get("inline")
                return shape.get("inline")

            default_placement = x is None
            if not default_placement:
                source_bounds = _rendered_bounds(
                    (
                        (node["position"], source_definition(node))
                        for node in doc["nodes"]
                    ),
                    doc["annotation_document"]["annotations"],
                    legacy=True,
                ) or (0, 0, 0, 0)
                dx = _placement_number(x - source_bounds[0])
                dy = _placement_number(y - source_bounds[1])
            else:
                dx = dy = 0
            config = config_data.node_shapes
            shape_report = []
            for node in doc["nodes"]:
                node_id = (
                    copy_ids[node["key"]] if mode == "copy" else node["source_node_id"]
                )
                if mode == "reference":
                    graph_node = service._storage.get_node(node_id)
                    if (
                        node_id not in known
                        or graph_node is None
                        or getattr(graph_node, "archived", False)
                    ):
                        skipped.append({"node_id": node_id, "reason": "missing"})
                        continue
                keys[node["key"]] = node_id
                if node_id in present:
                    skipped.append({"node_id": node_id, "reason": "already_present"})
                    continue
                present.add(node_id)
                added.append(node_id)
                p = node["position"]
                positions[node_id] = {
                    "x": _placement_number(p["x"] + dx),
                    "y": _placement_number(p["y"] + dy),
                }
                if node["hidden"]:
                    hidden.append(node_id)
                shape = node["shape"]
                if shape is None:
                    continue
                ref = shape["ref"]
                if shape["builtin"]:
                    selection = {"builtin": True}
                elif ref:
                    namespace, name = ref.split(":", 1)
                    entry = entries.get(name) if namespace == "saved" else None
                    if entry and entry.get("deleted"):
                        selection = {"builtin": True}
                        shape_report.append(
                            {"node_id": node_id, "ref": ref, "reason": "tombstoned"}
                        )
                    elif (entry and not entry.get("deleted")) or (
                        namespace == "config" and name in config
                    ):
                        selection = {"ref": ref}
                    else:
                        selection = {"inline": shape["inline"]}
                        shape_report.append(
                            {"node_id": node_id, "ref": ref, "reason": "missing_shape"}
                        )
                else:
                    selection = {"inline": shape["inline"]}
                overrides[node_id] = selection
            source = copy.deepcopy(doc["annotation_document"]["annotations"])
            occupied = (
                present
                | {a.get("id") for a in session.state.get("annotations", [])}
                | set(session._deleted_annotation_ids)
                | {a["id"] for a in source}
                | {n["key"] for n in doc["nodes"]}
            )
            fresh = {}
            for a in source:
                new_id = secrets.token_hex(16)
                while new_id in occupied:
                    new_id = secrets.token_hex(16)
                occupied.add(new_id)
                fresh[a["id"]] = new_id
            for a in source:
                content = a.get("content")
                if isinstance(content, dict):
                    for holder, key, value, kind in _annotation_links(content, fresh):
                        if kind == "annotation":
                            holder[key] = fresh[value]
            relink_capture(
                {
                    "annotations": source,
                    "node_refs": [n["key"] for n in doc["nodes"]],
                    "shape_overrides": {},
                },
                fresh,
            )
            for a in source:
                a["id"] = fresh[a["id"]]
            annotations, _ = _annotations(source, source, keys)
            kept = {a["id"] for a in annotations}
            skipped.extend(
                {"annotation_id": old, "reason": "missing_target"}
                for old, new in fresh.items()
                if new not in kept
            )
            fresh = {old: new for old, new in fresh.items() if new in kept}
            if default_placement:
                source_bounds = _rendered_bounds(
                    (
                        (
                            node["position"],
                            _shape(
                                copies_by_key[node["key"]]
                                if mode == "copy"
                                else service._storage.get_node(node["source_node_id"]),
                                session.state,
                                shape_config,
                                saved,
                            )["inline"]
                            if node["shape"] is None
                            else source_definition(node),
                        )
                        for node in doc["nodes"]
                        if (
                            copy_ids[node["key"]]
                            if mode == "copy"
                            else node["source_node_id"]
                        )
                        in added
                    ),
                    annotations,
                ) or (0, 0, 0, 0)
                state = session.state
                existing_positions = state.get("positions") or {}

                def existing_node_bounds():
                    for node_id in state.get("node_refs", []):
                        position = existing_positions.get(node_id)
                        node = service._storage.get_node(node_id) if position else None
                        shape = (
                            _shape(node, state, shape_config, saved) if node else None
                        )
                        yield position, shape.get("inline") if shape else None

                existing_bounds = _rendered_bounds(
                    existing_node_bounds(), state.get("annotations") or []
                )
                x, y = (
                    (existing_bounds[2] + 80, existing_bounds[1])
                    if existing_bounds
                    else (0, 0)
                )
                dx = _placement_number(x - source_bounds[0])
                dy = _placement_number(y - source_bounds[1])
                for position in positions.values():
                    position["x"] = _placement_number(position["x"] + dx)
                    position["y"] = _placement_number(position["y"] + dy)
            for a in annotations:
                # The canvas defaults absent coordinates to zero. Materialize them
                # before translating, including resize-only geometry records.
                position = a.get("position") or a.get("geometry") or {}
                if not isinstance(a.get("position"), dict):
                    a["position"] = {
                        "x": position.get("x", 0),
                        "y": position.get("y", 0),
                    }
                else:
                    a["position"].setdefault("x", 0)
                    a["position"].setdefault("y", 0)
                if isinstance(a.get("geometry"), dict):
                    a["geometry"].setdefault("x", position.get("x", 0))
                    a["geometry"].setdefault("y", position.get("y", 0))
                points = [
                    a.get("position"),
                    a.get("geometry"),
                    *_line_points(a),
                    *_freehand_points(a),
                ]
                seen = set()
                for p in points:
                    if isinstance(p, dict) and id(p) not in seen:
                        seen.add(id(p))
                        p["x"] = _placement_number(p.get("x", 0) + dx)
                        p["y"] = _placement_number(p.get("y", 0) + dy)
            _rendered_bounds(
                ((p, None) for p in positions.values()),
                annotations,
                legacy=not default_placement,
            )
            op = {
                "op": "nodes_replaced",
                "client_id": "mcp-agent",
                "node_ids": session.state.get("node_refs", []) + added,
                "positions": positions,
                "hidden_node_ids": hidden,
                "annotations": session.state.get("annotations", []) + annotations,
                "inserted_shape_overrides": overrides,
            }
            _check_op_image_sizes(op)
            if mode == "copy":
                edges = [
                    {
                        "source": copy_ids[e["source"]],
                        "target": copy_ids[e["target"]],
                        "type": e["type"],
                        "label": e["label"],
                    }
                    for e in doc["edges"]
                ]
                saved_session = copy.deepcopy(session.__dict__)
                ring = manager.store.ring(session_id)
                saved_ring = list(ring) if ring is not None else None
                existing = set(service._storage.nodes)
                from backend.runtime.session_context import bind_session

                pending = None
                try:
                    with (
                        manager.defer_staged_events(session_id) as pending,
                        bind_session(session_id),
                    ):
                        created = service.add_nodes(
                            [n.model_dump() for n in copies],
                            edges,
                            expect_absent=True,
                            allow_federated_endpoints=False,
                        )
                    if not created.get("success"):
                        error = created.get("error_code") or created.get("error")
                        if error in ("write_failed", "write_outcome_unknown"):
                            error = "storage_error"
                        elif error == "busy":
                            error = "session_busy"
                        raise _CopyRefused(
                            error if error in ERROR_STATUS else "invalid_request"
                        )
                    manager._apply_op_sync(
                        session,
                        session_id,
                        "mcp-agent",
                        op,
                        enforce_session_budgets=True,
                        before_broadcast=(
                            lambda: manager.publish_staged_events(pending)
                        )
                        if staged_target
                        else None,
                    )
                except Exception:
                    # Attempt every undo and preserve the insertion's original
                    # error, unless an undo step fails.
                    failed = []

                    def undo(name, action):
                        try:
                            action()
                            return True
                        except Exception:
                            logger.error("Template insertion rollback failed: %s", name)
                            failed.append(name)
                            return False

                    def restore_session():
                        session.__dict__.clear()
                        session.__dict__.update(saved_session)

                    undo("restore session", restore_session)
                    undo(
                        "restore session ring",
                        lambda: manager.store.restore_ring(
                            session_id, saved_ring, source=session
                        ),
                    )
                    if in_unit:
                        # The unit rolls back every write it joined; a
                        # statement here would run on its aborted transaction.
                        raise

                    def persist_restored():
                        # An evicted session is not saved: its record is the
                        # one the rolled-back session transaction leaves.
                        if manager.store._sessions.get(session_id) is session:
                            manager.store.persist(session)

                    undo("persist restored session", persist_restored)
                    ids = [
                        node_id
                        for node_id in copy_ids.values()
                        if node_id not in existing
                    ]

                    def delete_batch(batch):
                        result = service._storage.delete_nodes(batch, confirmed=True)
                        if not result.success:
                            raise RuntimeError(result.message)

                    def discard_entry(key, version):
                        try:
                            manager.write_modes.layer_store.discard(
                                session_id, [key], expected={key: version}
                            )
                        except LayerRaced:
                            pass  # a later write owns the entry: not residue

                    kept_keys = []
                    if staged_target:
                        for entry in reversed(pending["entries"] if pending else []):
                            key = (entry["kind"], entry["entity_id"])
                            if not undo(
                                "discard staged entry",
                                lambda: discard_entry(key, entry["version"]),
                            ):
                                kept_keys.append(list(key))
                    else:
                        for i in reversed(range(0, len(ids), 10)):
                            batch = ids[i : i + 10]
                            undo("delete created nodes", lambda: delete_batch(batch))
                    if failed:
                        created_ids = set(ids)
                        graph = service._storage
                        raise _RollbackIncomplete(
                            {
                                "node_ids": [i for i in ids if i in graph.nodes],
                                "edge_ids": sorted(
                                    edge_id
                                    for edge_id, edge in list(graph.edges.items())
                                    if edge.source in created_ids
                                    or edge.target in created_ids
                                ),
                                "staged_keys": kept_keys,
                                "session_restored": not set(failed)
                                & {
                                    "restore session",
                                    "restore session ring",
                                    "persist restored session",
                                },
                            }
                        )
                    raise
            else:
                manager._apply_op_sync(
                    session, session_id, "mcp-agent", op, enforce_session_budgets=True
                )
            return {
                "success": True,
                "added": added,
                **({"node_id_map": copy_ids} if mode == "copy" else {}),
                "annotation_id_map": fresh,
                "skipped": skipped,
                "shapes": shape_report,
                "revision": session.seq,
            }
    except _CopyRefused as exc:
        return _failure(exc.args[0])
    except _RollbackIncomplete as exc:
        # Replaces the original error: changes the caller did not get remain.
        logger.error(
            "Template insertion left residue",
            extra={"rollback_incomplete": True, "residue": exc.residue},
        )
        return _failure("storage_error", rollback_incomplete=True, residue=exc.residue)
    except (_InvalidPlacement, OverflowError):
        return _failure("invalid_request")
    except AnnotationLimitReached:
        return _failure("annotations_limit")
    except OpBatchTooLarge:
        return _failure("session_too_large")
    except (OpError, TypeError, ValueError, KeyError):
        return _failure("invalid_presentation")
    except Exception:
        logger.exception("Template insertion failed")
        return _failure("storage_error")
