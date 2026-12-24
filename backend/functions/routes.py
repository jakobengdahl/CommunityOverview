"""Manual REST invocation; all admission belongs to the shared service."""

from typing import Any

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.agents.run_history import function_run_to_dict
from backend.runtime.session_context import SessionRefused


class InvocationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: dict[str, Any] = Field(default_factory=dict)
    correlation_id: str | None = None


def request_binding(request):
    """The authenticated actor binding; never taken from headers or the body."""
    from backend.api_host.middleware import (
        AUTHENTICATED_ACTOR_SCOPE_KEY,
        AUTHENTICATED_PRINCIPAL_SCOPE_KEY,
    )

    actor = request.scope.get(AUTHENTICATED_ACTOR_SCOPE_KEY) or {}
    # Only authorization inputs: the scope also carries display fields.
    binding = {
        key: actor[key]
        for key in (
            "actor_id",
            "actor_type",
            "auth_source",
            "workspace_id",
            "workspace_kind",
            "graph_id",
        )
        if key in actor
    }
    binding["authenticated_principal"] = request.scope.get(
        AUTHENTICATED_PRINCIPAL_SCOPE_KEY
    )
    return binding


def authorize_graph_admin(service, request, graph_id, target, *, scope_headers=True):
    """Refuse with 403 unless the caller administers ``graph_id``."""
    from backend.runtime.authorization import (
        GRAPH_ACTION_ADMIN,
        use_request_authorization,
    )
    from backend.runtime.request_context import (
        GRAPH_SCOPE_ID_HEADER,
        WORKSPACE_ID_HEADER,
        WORKSPACE_KIND_HEADER,
    )
    from backend.service.access import evaluate_graph_access

    dropped = (
        ()
        if scope_headers
        else (GRAPH_SCOPE_ID_HEADER, WORKSPACE_ID_HEADER, WORKSPACE_KIND_HEADER)
    )
    binding = request_binding(request)
    binding["graph_id"] = graph_id
    binding["headers"] = {
        name: value for name, value in request.headers.items() if name not in dropped
    }
    with use_request_authorization(**binding):
        decision = evaluate_graph_access(
            service.graph_service.authorization_hook,
            action=GRAPH_ACTION_ADMIN,
            target=target,
        )
    if not decision.allowed or not decision.graph_access.matches(graph_id=graph_id):
        raise HTTPException(status_code=403, detail="Access denied")


def bound_graphs(service, function_id):
    """The graphs the function's triggers act on, by trigger kind."""
    webhook = getattr(service, "webhook_graph_bindings", {}).get(function_id)
    # A webhook runs on its token's graph, also after the setting changed.
    tokens = getattr(service, "webhook_token_store", None)
    token = tokens.get(function_id) if tokens is not None else None
    schedule = getattr(service, "schedule_graph_bindings", {}).get(function_id)
    return {
        "configured_webhook": webhook,
        "webhook": token["graph_id"] if token else webhook,
        "schedule": schedule,
        "graph_change": schedule,
    }


def authorize_function_admin(service, request, function_id, target):
    """Refuse with 403 unless the caller administers every graph the function is
    bound to.

    A function without a binding acts on whichever graph its invoker names, so
    administering it takes admin on the instance's own graph.
    """
    bound = {g for g in bound_graphs(service, function_id).values() if g is not None}
    if not bound:
        # An empty graph id falls back to the scope headers, which would let the
        # caller choose the graph the decision is about.
        authorize_graph_admin(service, request, "", target, scope_headers=False)
    for graph_id in bound:
        authorize_graph_admin(service, request, graph_id, target)


def register_function_routes(router, service):
    @router.post("/functions/{function_id}/invoke")
    def invoke_function(function_id: str, body: InvocationRequest, request: Request):
        binding = request_binding(request)
        try:
            job = service.invoke(
                function_id,
                body.input,
                trigger="manual",
                actor_binding=binding,
                idempotency_key=request.headers.get("Idempotency-Key"),
                correlation_id=body.correlation_id,
            )
        except SessionRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.to_result())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        except PermissionError:
            raise HTTPException(status_code=403, detail="Access denied")
        return function_run_to_dict(job)


class TokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    graph_id: str = Field(min_length=1, max_length=256)
    label: Any


def register_token_routes(router, service, store):
    import re
    import sqlite3

    def authorize(request, graph_id, target):
        authorize_graph_admin(service, request, graph_id, target)

    def existing(function_id):
        row = store.get(function_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Token not found")
        return row

    @router.post("/functions/{function_id}/webhook-token", status_code=201)
    def mint(
        function_id: str, body: TokenRequest, request: Request, response: Response
    ):
        if not isinstance(body.label, str) or not re.fullmatch(
            r"[a-z0-9][a-z0-9-]{0,31}", body.label
        ):
            raise HTTPException(
                status_code=400,
                detail="Label must be a lowercase slug of 1 to 32 characters",
            )
        if (
            not re.fullmatch(r"[a-z0-9-]{3,64}", function_id)
            or not body.graph_id.strip()
        ):
            raise HTTPException(status_code=422, detail="Invalid token binding")
        authorize(request, body.graph_id, "mint_webhook_token")
        from backend.functions.invocation import load_manifest

        if (
            getattr(service, "webhook_graph_bindings", {}).get(function_id)
            != body.graph_id
        ):
            raise HTTPException(status_code=404, detail="Function not found")
        try:
            load_manifest(service.root, function_id)
        except (OSError, ValueError):
            raise HTTPException(status_code=404, detail="Function not found")
        try:
            token = store.mint(function_id, body.graph_id, body.label)
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="Token already exists")
        response.headers["Cache-Control"] = "no-store"
        return {"token": token}

    @router.post("/functions/{function_id}/webhook-token/rotate")
    def rotate(function_id: str, request: Request, response: Response):
        row = existing(function_id)
        authorize(request, row["graph_id"], "rotate_webhook_token")
        token = store.rotate(function_id, row["graph_id"], row["id"])
        if token is None:
            raise HTTPException(status_code=404, detail="Token not found")
        response.headers["Cache-Control"] = "no-store"
        return {"token": token}

    @router.delete("/functions/{function_id}/webhook-token", status_code=204)
    def revoke(function_id: str, request: Request):
        row = existing(function_id)
        authorize(request, row["graph_id"], "revoke_webhook_token")
        if not store.revoke(function_id, row["graph_id"], row["id"]):
            raise HTTPException(status_code=404, detail="Token not found")

    from backend.functions.webhook import register_webhook_routes

    register_webhook_routes(router, service, store, authorize, existing)
