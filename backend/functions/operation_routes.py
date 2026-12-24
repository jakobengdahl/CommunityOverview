"""Operator routes that inspect, try out and redeliver user functions (§11.2)."""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from backend.agents.run_history import function_run_to_dict
from backend.functions.invocation import _schema, load_manifest
from backend.functions.routes import (
    authorize_function_admin,
    bound_graphs,
    request_binding,
)
from backend.functions.schedule_slots import delivery_to_dict
from backend.runtime.session_context import SessionRefused

MAX_DRY_RUN_BYTES = 64 * 1024


class DryRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trigger: Literal["manual", "webhook", "schedule", "graph_change"] = "manual"
    input: dict[str, Any] = Field(default_factory=dict)
    # For graph_change: an entity written by hand, or a captured delivery's.
    entity: dict[str, Any] | None = None
    delivery_id: str | None = None


def _resolve_references(schema):
    """Raise when a reference has no target, which fails every run that reaches it."""
    validator = _schema(schema)

    def check(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"$ref", "$dynamicRef", "$recursiveRef"}:
                    validator.evolve(schema={key: item}).is_valid(None)
                check(item)
        elif isinstance(value, list):
            for item in value:
                check(item)

    check(schema)


def validation_state(service, function_id):
    """Why the function can or cannot run, as an operator needs to know it."""
    grants = service.enabled.get(function_id)
    controls = service.controls
    disabled = controls is not None and controls.disabled(function_id)
    state = {
        "id": function_id,
        "enabled": grants is not None,
        "disabled": disabled,
        "open_circuits": sorted(
            trigger
            for owner, trigger in (controls.open_circuits() if controls else ())
            if owner == function_id
        ),
        "missing_grants": [],
        "error": None,
    }
    try:
        manifest, _ = load_manifest(service.root, function_id)
        for schema in ("input_schema", "output_schema"):
            _resolve_references(manifest.get(schema, {}))
    except json.JSONDecodeError:
        return {**state, "state": "invalid", "error": "function.json is not JSON"}
    except OSError:
        return {**state, "state": "invalid", "error": "The package cannot be read"}
    except ValueError as exc:
        return {**state, "state": "invalid", "error": str(exc)}
    except Exception:  # A schema the validator rejects; its text quotes the schema.
        return {**state, "state": "invalid", "error": "Invalid JSON schema"}
    missing = sorted(set(manifest["grants"]) - set(grants or ()))
    if grants is None or missing:
        code = "not_enabled"
    else:
        code = "disabled" if disabled else "ready"
    return {
        **state,
        "state": code,
        "missing_grants": missing,
        "name": manifest["name"],
        "version": manifest["version"],
        "contract_version": manifest["contract_version"],
        "triggers": [trigger["kind"] for trigger in manifest["triggers"]],
        "grants": manifest["grants"],
        "write_target": manifest.get("write_target", "graph"),
    }


def register_operation_routes(router, service):
    def deliveries(function_id, request, target):
        """The delivery ledger and graph of a function the caller administers."""
        authorize_function_admin(service, request, function_id, target)
        scheduler = service.scheduler
        graph_id = scheduler and scheduler.graph_bindings.get(function_id)
        if not graph_id:
            raise HTTPException(status_code=404, detail="Function has no deliveries")
        return scheduler, graph_id

    @router.get("/functions")
    def list_functions(request: Request):
        """Every installed or enabled function the caller administers."""
        ids = set(service.enabled)
        try:
            ids |= {
                path.name
                for path in Path(service.root).iterdir()
                if path.is_dir() and not path.name.startswith((".", "_"))
            }
        except OSError:
            pass
        functions = []
        for function_id in sorted(ids):
            try:
                authorize_function_admin(
                    service, request, function_id, "list_functions"
                )
            except HTTPException:
                continue
            functions.append(validation_state(service, function_id))
        return {"functions": functions}

    @router.post("/functions/{function_id}/dry-run")
    def dry_run(function_id: str, body: DryRunRequest, request: Request):
        binding = request_binding(request)
        entity, chain_depth = body.entity, 0
        if len(json.dumps([body.input, entity])) > MAX_DRY_RUN_BYTES:
            raise HTTPException(status_code=413, detail="Dry-run input too large")
        if body.trigger != "graph_change" and (entity or body.delivery_id):
            raise HTTPException(
                status_code=422, detail="Only a graph_change dry run takes an event"
            )
        if body.trigger != "manual":
            # It acts on the trigger's graph instead of the caller's.
            authorize_function_admin(service, request, function_id, "dry_run_function")
            binding["graph_id"] = bound_graphs(service, function_id)[body.trigger]
            if not binding["graph_id"]:
                raise HTTPException(
                    status_code=409, detail="The trigger is not bound to a graph"
                )
        if body.trigger == "graph_change":
            if body.input or (entity is None) == (body.delivery_id is None):
                raise HTTPException(
                    status_code=422,
                    detail="A graph_change dry run takes an entity or a delivery_id",
                )
            if body.delivery_id is not None:
                scheduler, graph_id = deliveries(
                    function_id, request, "dry_run_function"
                )
                delivery = scheduler.slots.graph_delivery(
                    function_id, graph_id, body.delivery_id
                )
                if delivery is None:
                    raise HTTPException(status_code=404, detail="Delivery not found")
                entity = scheduler.captured_entity(delivery)
                if entity is None:
                    raise HTTPException(
                        status_code=409,
                        detail="The delivery no longer matches the function's trigger",
                    )
                chain_depth = delivery.payload.get("chain_depth", 0)
        try:
            job, proposed = service.dry_run(
                function_id,
                body.input,
                trigger=body.trigger,
                actor_binding=binding,
                entity=entity,
                chain_depth=chain_depth,
            )
        except SessionRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.to_result())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        except PermissionError:
            raise HTTPException(status_code=403, detail="Access denied")
        return {**function_run_to_dict(job), "proposed_writes": proposed}

    @router.get("/functions/{function_id}/deliveries")
    def list_deliveries(
        function_id: str,
        request: Request,
        state: Literal["pending", "running", "succeeded", "dead_letter", "cancelled"]
        | None = None,
        limit: int = Query(default=100, ge=1, le=500),
    ):
        scheduler, graph_id = deliveries(function_id, request, "read_deliveries")
        return {
            "deliveries": scheduler.slots.graph_deliveries(
                function_id, graph_id, state=state, limit=limit
            )
        }

    @router.post(
        "/functions/{function_id}/deliveries/{delivery_id}/replay", status_code=202
    )
    def replay(function_id: str, delivery_id: str, request: Request):
        scheduler, graph_id = deliveries(function_id, request, "replay_delivery")
        if validation_state(service, function_id)["state"] != "ready":
            # Its delivery would be rejected, which is final.
            raise HTTPException(status_code=409, detail="The function cannot run now")
        try:
            replayed = scheduler.slots.replay_graph_delivery(
                function_id, graph_id, delivery_id, datetime.now(timezone.utc)
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        if replayed is None:
            raise HTTPException(status_code=404, detail="Delivery not found")
        queued, created = replayed
        if created and service.controls is not None:
            service.controls.record_replay(
                function_id,
                delivery_id,
                actor_id=request_binding(request).get("actor_id"),
            )
        return delivery_to_dict(queued)
