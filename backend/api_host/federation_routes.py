"""The federation read route: the published graph, read-only, for other instances."""

import inspect
import logging
from typing import Any, Dict, List, Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.requests import Request

from backend.config.config_loader import SYSTEM_NODE_TYPES, get_schema
from backend.federation.config import FederationSettings
from backend.federation.publish import (
    FEDERATION_GRAPH_PATH,
    OUTCOME_ERROR,
    REFUSED,
    FederationAuthResult,
    FederationKeyProvider,
    log_fetch,
    presented_key,
)
from backend.service.serializers import serialize_edges, serialize_nodes

logger = logging.getLogger(__name__)

# One fixed body for every refusal, so it never says whether a key was
# unknown, disabled or expired.
_REFUSED_BODY = {"detail": "Federation access refused"}


def _strip_path(data: Dict[str, Any], path: List[str]) -> None:
    """Remove ``path`` from ``data``; a non-dict on the way is removed whole."""
    head, rest = path[0], path[1:]
    if head not in data:
        return
    if rest and isinstance(data[head], dict):
        _strip_path(data[head], rest)
    else:
        data.pop(head)


def published_graph(graph_storage) -> Dict[str, Any]:
    """The graph as an external reader sees it; the one place a filter belongs.

    System-category nodes are instance configuration, not shared content, so
    they and their edges are withheld; declared sensitive fields are stripped
    from every node that is served.
    """
    node_types = get_schema()["node_types"]
    # A system type disabled in config is absent from the live schema, but its
    # stored nodes remain; the code-defined set keeps them withheld too.
    system = set(SYSTEM_NODE_TYPES) | {
        name for name, cfg in node_types.items() if cfg.get("category") == "system"
    }
    sensitive: Dict[str, set] = {}
    for types in (SYSTEM_NODE_TYPES, node_types):
        for name, cfg in types.items():
            sensitive.setdefault(name, set()).update(cfg.get("sensitive_fields", []))
    nodes, withheld = [], set()
    for node in graph_storage.get_all_nodes():
        if node.type_str in system:
            withheld.add(node.id)
        else:
            nodes.append(node)
    edges = [
        e
        for e in graph_storage.get_all_edges()
        if e.source not in withheld and e.target not in withheld
    ]
    serialized = serialize_nodes(nodes)
    for data in serialized:
        for path in sensitive.get(data.get("type"), ()):
            _strip_path(data, path.split("."))
    return {"nodes": serialized, "edges": serialize_edges(edges)}


def register_federation_routes(
    app: FastAPI,
    graph_storage,
    settings: FederationSettings,
    key_provider: Optional[FederationKeyProvider],
) -> None:
    """Register the federation read route, only when publishing is on.

    Without a provider the route does not exist, so it answers like any unknown
    path. Only GET and HEAD are registered: nothing reachable here writes.
    """
    if key_provider is None:
        return
    # The auth middleware lets exactly this route through to its own key check.
    app.state.federation_route_active = True
    graph_id = settings.publish.graph_id

    @app.api_route(FEDERATION_GRAPH_PATH, methods=["GET", "HEAD"])
    async def federation_graph(request: Request) -> JSONResponse:
        request_id = request.headers.get("x-request-id", "")
        presented, consistent = presented_key(request.headers)
        result = REFUSED
        if consistent:
            try:
                result = key_provider.authenticate(presented)
            except Exception:
                # A failing (external) provider admits nothing.
                logger.exception("Federation key provider failed")
                result = REFUSED
            if not isinstance(result, FederationAuthResult):
                # e.g. an async authenticate handing back a coroutine.
                logger.error(
                    "Federation key provider returned %s, not a "
                    "FederationAuthResult; refusing",
                    type(result).__name__,
                )
                if inspect.iscoroutine(result):
                    result.close()
                result = REFUSED
        if not result.served:
            log_fetch(result, graph_id=graph_id, request_id=request_id)
            return JSONResponse(status_code=401, content=_REFUSED_BODY)
        try:
            payload = published_graph(graph_storage)
        except Exception:
            logger.exception("Federation graph could not be read")
            log_fetch(
                FederationAuthResult(result.consumer_id, OUTCOME_ERROR),
                graph_id=graph_id,
                request_id=request_id,
            )
            return JSONResponse(
                status_code=500, content={"detail": "Federation read failed"}
            )
        log_fetch(
            result,
            graph_id=graph_id,
            request_id=request_id,
            nodes=len(payload["nodes"]),
            edges=len(payload["edges"]),
        )
        return JSONResponse(payload)
