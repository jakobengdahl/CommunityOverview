"""Operator routes over function controls and running runs."""

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from backend.agents.run_history import function_run_to_dict
from backend.functions.controls import MAX_REASON_CHARS
from backend.functions.routes import authorize_function_admin, request_binding


class ReasonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(default="", max_length=MAX_REASON_CHARS)


class ControlsRequest(ReasonRequest):
    disabled: bool


def register_control_routes(router, service):
    controls = service.controls

    def authorize(function_id, request, target):
        authorize_function_admin(service, request, function_id, target)

    def administer(function_id, request, target):
        authorize(function_id, request, target)
        if function_id not in service.enabled:
            raise HTTPException(status_code=404, detail="Function not found")
        return request_binding(request).get("actor_id")

    @router.get("/functions/{function_id}/controls")
    def read_controls(function_id: str, request: Request):
        administer(function_id, request, "read_function_controls")
        return controls.describe(function_id)

    @router.put("/functions/{function_id}/controls")
    def set_controls(function_id: str, body: ControlsRequest, request: Request):
        actor_id = administer(function_id, request, "configure_function_controls")
        service.set_disabled(
            function_id, body.disabled, reason=body.reason, actor_id=actor_id
        )
        return controls.describe(function_id)

    @router.post("/functions/{function_id}/circuit/reset")
    def reset_circuit(function_id: str, body: ReasonRequest, request: Request):
        actor_id = administer(function_id, request, "configure_function_controls")
        controls.reset_circuit(function_id, reason=body.reason, actor_id=actor_id)
        return controls.describe(function_id)

    @router.post("/functions/{function_id}/runs/{run_id}/cancel", status_code=202)
    def cancel_run(
        function_id: str, run_id: str, body: ReasonRequest, request: Request
    ):
        binding = request_binding(request)
        job = service.function_run(function_id, run_id)
        # Whoever started a run may stop it; anyone else needs admin, and
        # learns that a run does not exist only after passing that check.
        if job is None or not service.started_by(job, binding):
            authorize(function_id, request, "cancel_function_run")
        if job is None:
            raise HTTPException(status_code=404, detail="Run not found")
        if not service.cancel(
            function_id, run_id, reason=body.reason, actor_id=binding.get("actor_id")
        ):
            raise HTTPException(
                status_code=409, detail="The run is not running in this process"
            )
        return function_run_to_dict(service.function_run(function_id, run_id))
