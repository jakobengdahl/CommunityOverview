"""Manifest admission and durable, at-most-once user-function invocation."""

from __future__ import annotations

import json
import hashlib
import fcntl
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from jsonschema import validators
from jsonschema.exceptions import ValidationError

from backend.agents.execution import (
    ExecutionJob,
    ExecutionKind,
    ExecutionState,
    SqliteExecutionStore,
    utcnow,
)
from backend.functions.broker import BrokerContext, FunctionBroker, valid_grant
from backend.functions.protocol import MAX_ERROR_CODE, MAX_ERROR_TEXT
from backend.functions.redaction import Redactor, host_secrets
from backend.functions.runner import (
    HardenedSubprocessRunner,
    RunCancellation,
    RunSpec,
    RunnerUnavailable,
    run_function,
    safe_relative_path,
)
from backend.runtime.authorization import (
    GRAPH_OPERATION_STAGE,
    use_request_authorization,
)
from backend.runtime.session_context import current_session_id, not_supported
from backend.service.access import evaluate_graph_access

# The local host uses one process with threads. Share admission across service
# instances too; the durable RUNNING records also block runs after a crash.
_ADMISSION_LOCK = threading.RLock()
logger = logging.getLogger(__name__)


@contextmanager
def _admission(root):
    # A directory lock serializes admission in local processes sharing packages,
    # without creating lock files. It is released as soon as history is durable.
    with _ADMISSION_LOCK:
        descriptor = None
        try:
            try:
                descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            except FileNotFoundError:
                pass  # No package can run until the configured root exists.
            if descriptor is not None:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            if descriptor is not None:
                os.close(descriptor)


RunRecord = ExecutionJob
_ID = re.compile(r"[a-z0-9-]{3,64}\Z")
_VERSION = re.compile(
    r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?\Z"
)
_LIMITS = {"timeout_seconds": 120, "memory_mib": 256, "max_tool_calls": 200}
_FAILURE_CODES = frozenset(
    {
        "function_error",
        "runner_lost",
        "no_result",
        "protocol_error",
        "memory_exceeded",
        "disk_exceeded",
        "disk_check_failed",
        "output_too_large",
        "invalid_output",
        "timeout",
    }
)


def _schema(schema):
    validator = validators.validator_for(schema)
    validator.check_schema(schema)

    # Validation must never retrieve a schema over the network or filesystem.
    def check(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"$ref", "$dynamicRef", "$recursiveRef"} and (
                    not isinstance(item, str) or not item.startswith("#")
                ):
                    raise ValueError("External schema references are unsupported")
                if key == "$id" and isinstance(item, str) and not item.startswith("#"):
                    raise ValueError("External schema identifiers are unsupported")
                check(item)
        elif isinstance(value, list):
            for item in value:
                check(item)

    check(schema)
    return validator(schema)


# ``precheck`` validates everything but the input, which is not read yet.
_UNCHECKED = object()


def _binding_digest(write_target, session_id):
    return hashlib.sha256(json.dumps([write_target, session_id]).encode()).hexdigest()


def _bind(actor_binding):
    return {
        key: actor_binding.get(key)
        for key in (
            "actor_id",
            "actor_type",
            "auth_source",
            "workspace_id",
            "workspace_kind",
            "graph_id",
            "authenticated_principal",
        )
    }


@dataclass
class Admission:
    """A claimed RUNNING record and what its run needs."""

    job: ExecutionJob
    started: float
    binding: dict = None
    trigger: str = "manual"
    idempotency_key: str = None
    manifest: dict = None
    package: dict = None
    probe: object = None
    cancellation: object = None
    dry_run: bool = False
    # Filled by a dry run: the write calls answered without being made.
    proposed_writes: list = field(default_factory=list)


def _valid_input(manifest, input):
    try:
        if not isinstance(input, dict):
            raise ValueError("Input must be an object")
        if "input_schema" in manifest:
            _schema(manifest["input_schema"]).validate(input)
        elif input:
            raise ValueError("Input must be empty")
    except (ValidationError, ValueError):
        return False
    return True


def _valid_schedule_retry(manifest):
    retry = manifest.get("retry")
    if (
        manifest.get("contract_version") not in {"5", "6", "7", "8"}
        or not isinstance(retry, dict)
        or set(retry) != {"max_attempts", "base_seconds", "factor", "max_seconds"}
        or not any(
            isinstance(item, dict) and item.get("kind") in {"schedule", "graph_change"}
            for item in manifest.get("triggers", [])
        )
    ):
        return False
    if any(type(value) not in (int, float) for value in retry.values()):
        return False
    from backend.agents.execution import RetryPolicy
    from backend.functions.schedule_slots import _valid_retry_policy

    try:
        return _valid_retry_policy(RetryPolicy(**retry))
    except (TypeError, ValueError, OverflowError):
        return False


def _valid_triggers(manifest):
    triggers = manifest.get("triggers")
    if manifest.get("contract_version") == "1":
        return triggers == [{"kind": "manual"}]

    def valid(item):
        if item in ({"kind": "manual"}, {"kind": "webhook"}):
            return True
        if isinstance(item, dict) and item.get("kind") == "graph_change":
            from backend.functions.graph_change import valid_trigger

            return (
                manifest.get("contract_version") in {"6", "7", "8"}
                and (
                    manifest.get("contract_version") in {"7", "8"}
                    or "debounce_seconds" not in item
                    and "batch_size" not in item
                )
                and "graph:read" in manifest.get("grants", [])
                and valid_trigger(item)
            )
        return (
            manifest.get("contract_version") in {"5", "6", "7", "8"}
            and isinstance(item, dict)
            and set(item) == {"kind", "interval_seconds"}
            and item["kind"] == "schedule"
            and type(item["interval_seconds"]) is int
            and 1 <= item["interval_seconds"] <= 86400
        )

    return (
        isinstance(triggers, list)
        and bool(triggers)
        and all(valid(item) for item in triggers)
        and len({item["kind"] for item in triggers}) == len(triggers)
    )


def _read_manifest(root, function_id):
    """Read the declared manifest without following paths outside its directory."""
    if not isinstance(function_id, str) or not _ID.fullmatch(function_id):
        raise ValueError("Invalid function id")
    root_real = os.path.realpath(root)
    root_prefix = root_real.rstrip(os.sep)
    root = Path(root_real)
    directory_real = os.path.realpath(os.path.join(root_real, function_id))
    directory = Path(directory_real)
    if (
        not directory_real.startswith(root_prefix + os.sep)
        or not directory.is_relative_to(root)
        or directory.parent != root
        or directory.name != function_id
    ):
        raise ValueError("Invalid function directory")
    manifest_real = os.path.realpath(os.path.join(directory_real, "function.json"))
    manifest_path = Path(manifest_real)
    if not manifest_real.startswith(
        directory_real + os.sep
    ) or not manifest_path.is_relative_to(directory):
        raise ValueError("Invalid manifest path")
    manifest = json.loads(Path(manifest_real).read_text())
    if not isinstance(manifest, dict):
        raise ValueError("Manifest must be an object")
    return manifest, root_prefix, directory_real, directory


def load_manifest(root, function_id):
    """Read and validate a package without following paths outside its directory."""
    manifest, root_prefix, directory_real, directory = _read_manifest(root, function_id)
    for key in ("contract_version", "id", "version", "name", "runtime", "entry_point"):
        if not isinstance(manifest.get(key), str) or not manifest[key]:
            raise ValueError("Missing or invalid required field")
    prerelease = manifest["version"].split("+", 1)[0].partition("-")[2]
    if any(
        part.isdigit() and len(part) > 1 and part.startswith("0")
        for part in prerelease.split(".")
    ):
        raise ValueError("Invalid semantic version")
    if (
        manifest["contract_version"] not in {"1", "2", "3", "4", "5", "6", "7", "8"}
        or manifest["id"] != function_id
        or not _VERSION.fullmatch(manifest["version"])
        or manifest["runtime"] != "python"
        or not _valid_triggers(manifest)
        or (
            manifest.get("write_target", "graph") == "session"
            and any(
                t["kind"] in {"schedule", "graph_change"} for t in manifest["triggers"]
            )
        )
        or manifest.get("write_target", "graph")
        not in (
            ("graph", "session")
            if manifest["contract_version"] in {"4", "5", "6", "7", "8"}
            else ("graph",)
        )
        or any(key in manifest for key in ("secrets", "egress"))
        or ("retry" in manifest and not _valid_schedule_retry(manifest))
        or ("description" in manifest and not isinstance(manifest["description"], str))
    ):
        raise ValueError("Unsupported manifest")
    grants = manifest.get("grants")
    if not isinstance(grants, list) or any(
        not isinstance(grant, str)
        or not valid_grant(grant, manifest["contract_version"])
        for grant in grants
    ):
        raise ValueError("Invalid grants")
    limits = manifest.get("limits", {})
    if not isinstance(limits, dict) or any(
        key not in _LIMITS or type(value) is not int or not 0 < value <= _LIMITS[key]
        for key, value in limits.items()
    ):
        raise ValueError("Invalid limits")
    for key in ("input_schema", "output_schema"):
        if key in manifest:
            _schema(manifest[key])
    entry_real = os.path.realpath(
        os.path.join(directory_real, safe_relative_path(manifest["entry_point"]))
    )
    entry = Path(entry_real)
    if (
        not entry_real.startswith(directory_real + os.sep)
        or not entry.is_relative_to(directory)
        or not Path(entry_real).is_file()
    ):
        raise ValueError("Invalid entry point")
    files = {}
    if not directory_real.startswith(root_prefix + os.sep):
        raise ValueError("Invalid function directory")
    for path in Path(directory_real).rglob("*"):
        resolved_real = os.path.realpath(
            os.path.join(directory_real, path.relative_to(directory))
        )
        resolved_path = Path(resolved_real)
        if not resolved_real.startswith(
            directory_real + os.sep
        ) or not resolved_path.is_relative_to(directory):
            raise ValueError("Invalid package path")
        if path.is_symlink():
            raise ValueError("Package symlinks are unsupported")
        if not resolved_real.startswith(directory_real + os.sep):
            raise ValueError("Invalid package path")
        if Path(resolved_real).is_file():
            if not resolved_real.startswith(directory_real + os.sep):
                raise ValueError("Invalid package path")
            with open(resolved_real, "rb") as package_file:
                files[path.relative_to(directory).as_posix()] = package_file.read()
    return manifest, files


class FunctionInvocationService:
    """The shared admission boundary for all function triggers.

    ``enabled`` maps operator-enabled ids to their enabled grants. The supplied
    store must be the one-attempt run-history store, never a delivery queue.
    Actor bindings are trusted authentication-boundary inputs, never headers.
    """

    def __init__(
        self,
        graph_service,
        store,
        *,
        root="config/functions",
        enabled=None,
        runner=None,
        isolation_minimum="degraded",
        chain_depth_limit=3,
        host_tools=None,
        controls=None,
    ):
        if type(chain_depth_limit) is not int or chain_depth_limit < 0:
            raise ValueError("Invalid chain depth limit")
        self.chain_depth_limit = chain_depth_limit
        if isolation_minimum not in {"degraded", "full"}:
            raise ValueError("Invalid isolation minimum")
        policy = getattr(store, "_retry", None)
        if policy is not None and policy.max_attempts != 1:
            raise ValueError("Function history requires a one-attempt store")
        self.graph_service = graph_service
        self.store = store
        self.root = root
        self.enabled = enabled if enabled is not None else {}
        if not isinstance(self.enabled, dict) or any(
            not isinstance(key, str)
            or not _ID.fullmatch(key)
            or not isinstance(grants, list)
            or any(
                not isinstance(grant, str) or not valid_grant(grant, "8")
                for grant in grants
            )
            for key, grants in self.enabled.items()
        ):
            raise ValueError("Invalid function enablement configuration")
        if self.enabled:
            self._require_durable_history()
        self.runner = runner or HardenedSubprocessRunner()
        self.isolation_minimum = isolation_minimum
        self.host_tools = host_tools
        # Functions held by an unclaimed webhook upload, by function id.
        self._reserved = {}
        # backend.functions.controls.FunctionControls, or None for no controls.
        self.controls = controls
        # Runs this process has claimed and not finished: run id to
        # (function id, RunCancellation).
        self._active = {}
        # backend.functions.scheduler.FunctionScheduler, when one runs.
        self.scheduler = None

    def _disabled(self, function_id):
        return self.controls is not None and self.controls.disabled(function_id)

    def set_disabled(self, function_id, disabled, *, reason="", actor_id=None):
        """Flip the kill switch; disabling also stops the function's runs here."""
        # Under the admission lock every claimed run is either in _active
        # already or will see the switch when it is admitted.
        with _admission(self.root):
            self.controls.set_disabled(
                function_id, disabled, reason=reason, actor_id=actor_id
            )
            active = [
                run_id
                for run_id, (owner, _) in list(self._active.items())
                if disabled and owner == function_id
            ]
        for run_id in active:
            self.cancel(function_id, run_id, reason=reason, actor_id=actor_id)

    def function_run(self, function_id, run_id):
        job = self.store.get(run_id)
        if (
            job is None
            or job.kind != ExecutionKind.FUNCTION
            or job.agent_id != function_id
        ):
            return None
        return job

    def cancel(self, function_id, run_id, *, reason="", actor_id=None):
        """Ask a run to stop; False when it is not running in this process."""
        owner, cancellation = self._active.get(run_id, (None, None))
        if cancellation is None or owner != function_id:
            return False
        if cancellation.request() and self.controls is not None:
            self.controls.record_cancel(
                function_id, run_id, reason=reason, actor_id=actor_id
            )
        return True

    @staticmethod
    def started_by(job, binding):
        """Whether the run's recorded actor and scope are the caller's."""
        attribution = job.payload.get("attribution") or {}
        actor = attribution.get("actor") or {}
        scope = attribution.get("scope") or {}
        return (
            bool(binding.get("actor_id"))
            and actor.get("actor_id") == binding["actor_id"]
            and actor.get("actor_type") == binding.get("actor_type")
            and all(
                scope.get(key) == binding.get(key)
                for key in ("workspace_id", "workspace_kind", "graph_id")
            )
        )

    def _in_progress(self, function_id, idempotency_key, reservation=None):
        # Another delivery of this key holds the function and will record the
        # key; any record stored here would be replayed to it instead.
        held = self._reserved.get(function_id)
        return (
            idempotency_key is not None
            and held is not None
            and held is not reservation
            and held.key == idempotency_key
        )

    def _busy(self, function_id, previous, reservation=None):
        return any(job.state == ExecutionState.RUNNING for job in previous) or (
            self._reserved.get(function_id, reservation) is not reservation
        )

    def reserve(self, function_id, idempotency_key=None):
        """Hold an idle function for a call that stores files before admit.

        Other admissions see it as busy until ``release``, and store nothing
        under its ``idempotency_key``; None if it is busy.
        """
        with _admission(self.root):
            previous = self.store.list_jobs(
                agent_id=function_id, kind=ExecutionKind.FUNCTION
            )
            if self._busy(function_id, previous):
                return None
            reservation = self._reserved[function_id] = SimpleNamespace(
                key=idempotency_key
            )
        return reservation

    def release(self, function_id, reservation):
        with _admission(self.root):
            if self._reserved.get(function_id) is reservation:
                del self._reserved[function_id]

    def _require_durable_history(self):
        # Enabled functions must share persistent history across host restarts
        # and processes. The registry's default volatile adapter is insufficient.
        if not isinstance(self.store, SqliteExecutionStore) or self.store.db_path in {
            "",
            ":memory:",
        }:
            raise ValueError(
                "Function invocation requires file-backed SQLite run history; "
                "configure run_history_db"
            )

    def _replay(self, existing, binding, write_target="graph", session_id=None):
        digest = existing.payload.get("function_binding_digest")
        if digest is not None and digest != _binding_digest(write_target, session_id):
            raise PermissionError("Conflicting invocation binding")
        if digest is None and (
            existing.payload.get("write_target", "graph") != write_target
            or existing.payload.get("session_id") != session_id
        ):
            raise PermissionError("Conflicting invocation binding")
        # Authentication transport is not identity. Redacted records have no
        # attribution or content left; current graph access gates their replay.
        if not binding.get("actor_id"):
            raise PermissionError("Access denied")
        if existing.redacted_at is None and not self.started_by(existing, binding):
            raise PermissionError("Run belongs to another actor")
        with use_request_authorization(**binding):
            decision = evaluate_graph_access(
                self.graph_service.authorization_hook,
                action="read",
                target="invoke_function",
            )
            if not decision.allowed or (
                binding.get("actor_type") == "function_webhook"
                and not decision.graph_access.matches(graph_id=binding["graph_id"])
            ):
                raise PermissionError("Access denied")
        return existing

    def replay_webhook(self, function_id, idempotency_key, actor_binding):
        binding = _bind(actor_binding)
        try:
            manifest, _, _, _ = _read_manifest(self.root, function_id)
        except (OSError, ValueError):
            manifest = None
        if manifest and manifest.get("write_target", "graph") == "session":
            raise PermissionError("A staged session is required")
        with _admission(self.root):
            previous = self.store.list_jobs(
                agent_id=function_id, kind=ExecutionKind.FUNCTION
            )
            for existing in previous:
                if (
                    idempotency_key is not None
                    and existing.idempotency_key
                    == f"fn:{function_id}:{idempotency_key}"
                ):
                    target = (manifest or {}).get("write_target", "graph")
                    return self._replay(existing, binding, target)
            if self._busy(function_id, previous) and not self._in_progress(
                function_id, idempotency_key
            ):
                return self._rejected(function_id, binding, idempotency_key, "busy")
        return None

    def precheck(self, function_id, *, trigger, actor_binding):
        """The rejection code ``admit`` would record before validating input."""
        code = self._refusal(function_id, _bind(actor_binding), trigger, _UNCHECKED)[0]
        if code is None:
            try:
                code = self._isolation()[0]
            except Exception:  # Fail closed, as admit does.
                code = "invalid_manifest"
        return code

    def _isolation(self):
        """``isolation_below_minimum`` or None, with the runner probe."""
        try:
            probe = self.runner.probe()
        except RunnerUnavailable:
            return "isolation_below_minimum", None
        if self.isolation_minimum == "full" and probe.level != "full":
            return "isolation_below_minimum", probe
        return None, probe

    def refuse(self, function_id, code, *, actor_binding, idempotency_key=None):
        """Record a webhook call refused before admission, or replay its key."""
        binding = _bind(actor_binding)
        with _admission(self.root):
            for existing in self.store.list_jobs(
                agent_id=function_id, kind=ExecutionKind.FUNCTION
            ):
                if (
                    idempotency_key is not None
                    and existing.idempotency_key
                    == f"fn:{function_id}:{idempotency_key}"
                ):
                    try:
                        manifest, _, _, _ = _read_manifest(self.root, function_id)
                    except (OSError, ValueError):
                        manifest = None
                    target = (manifest or {}).get("write_target", "graph")
                    if target == "session":
                        raise PermissionError("A staged session is required")
                    return self._replay(existing, binding, target)
            return self._rejected(function_id, binding, idempotency_key, code)

    def _rejected(self, function_id, binding, idempotency_key, code):
        job = ExecutionJob(
            agent_id=function_id,
            kind=ExecutionKind.FUNCTION,
            idempotency_key=f"fn:{function_id}:{idempotency_key if idempotency_key is not None else uuid.uuid4()}",
            state=ExecutionState.RUNNING,
            payload={
                "function_id": function_id,
                "trigger": "webhook",
                "attribution": {
                    "actor": {
                        key: binding[key]
                        for key in ("actor_id", "actor_type", "auth_source")
                    },
                    "scope": {
                        key: binding[key]
                        for key in ("workspace_id", "workspace_kind", "graph_id")
                    },
                },
            },
        )
        self.store.enqueue(job)
        self.store.cancel(
            job.id,
            result={
                "status": "rejected",
                "error": {"code": code, "message": "Invocation rejected."},
                "duration_ms": 0,
            },
        )
        return self.store.get(job.id)

    def _refusal(self, function_id, binding, trigger, input, dry_run=False):
        """A rejection code, or None, with the manifest and package it loaded."""
        manifest = package = None
        try:
            if function_id not in self.enabled:
                return "not_enabled", manifest, package
            if self._disabled(function_id):
                return "disabled", manifest, package
            manifest, package = load_manifest(self.root, function_id)
            if not set(manifest["grants"]).issubset(self.enabled[function_id]):
                return "not_enabled", manifest, package
            if not any(item["kind"] == trigger for item in manifest["triggers"]):
                return "invalid_manifest", manifest, package
            if not binding.get("actor_id"):
                return "access_denied", manifest, package
            with use_request_authorization(**binding):
                actions = ["read"] + (
                    ["mutate"]
                    if "graph:write" in manifest["grants"]
                    and (
                        trigger != "webhook"
                        or dry_run
                        or self.webhook_policy.get(function_id, binding["graph_id"])[1]
                    )
                    else []
                )
                for action in actions:
                    decision = evaluate_graph_access(
                        self.graph_service.authorization_hook,
                        action=action,
                        target="invoke_function",
                    )
                    if not decision.allowed or (
                        trigger in {"webhook", "schedule", "graph_change"}
                        and not decision.graph_access.matches(
                            graph_id=binding["graph_id"]
                        )
                    ):
                        return "access_denied", manifest, package
            if (
                self.controls is not None
                and not dry_run
                and (function_id, trigger) in self.controls.open_circuits()
            ):
                return "circuit_open", manifest, package
            if input is not _UNCHECKED and not _valid_input(manifest, input):
                return "invalid_input", manifest, package
        except Exception:  # Fail closed, including unresolvable schema references.
            return "invalid_manifest", manifest, package
        return None, manifest, package

    def invoke(
        self,
        function_id,
        input,
        *,
        trigger="manual",
        actor_binding,
        idempotency_key=None,
        correlation_id=None,
        chain_depth=0,
        entity=None,
        correlation_ids=None,
    ) -> RunRecord:
        admitted = self.admit(
            function_id,
            input,
            trigger=trigger,
            actor_binding=actor_binding,
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
            chain_depth=chain_depth,
            correlation_ids=correlation_ids,
        )
        if not isinstance(admitted, Admission):
            return admitted
        return self.execute(admitted, input, entity=entity)

    def dry_run(
        self,
        function_id,
        input,
        *,
        trigger,
        actor_binding,
        entity=None,
        chain_depth=0,
    ):
        """Run the function without making its writes; the run record and the
        write calls it would have made.

        The calls are returned and not recorded, because reading a run record
        does not require access to the graph they concern.
        """
        admitted = self.admit(
            function_id,
            input,
            trigger=trigger,
            actor_binding=actor_binding,
            chain_depth=chain_depth,
            dry_run=True,
        )
        if not isinstance(admitted, Admission):
            return admitted, []
        job = self.execute(admitted, input, entity=entity)
        return job, admitted.proposed_writes

    def admit(
        self,
        function_id,
        input,
        *,
        trigger="manual",
        actor_binding,
        idempotency_key=None,
        correlation_id=None,
        chain_depth=0,
        reservation=None,
        correlation_ids=None,
        dry_run=False,
    ):
        """Claim the run record, or return the replayed or rejected record.

        An ``Admission`` must end in ``execute``. ``reservation`` is the
        caller's own ``reserve`` hold, which does not make it busy. A
        ``dry_run`` runs the function but makes none of its writes.
        """
        if not isinstance(function_id, str) or not _ID.fullmatch(function_id):
            raise ValueError("Invalid function id")
        if type(chain_depth) is not int or chain_depth < 0:
            raise ValueError("Invalid chain depth")
        if trigger in {"manual", "webhook"} and chain_depth != 0:
            raise ValueError("Manual and webhook invocations have depth zero")
        self._require_durable_history()
        started = time.monotonic()
        # Only the trusted binding supplies identity and scope. In particular,
        # never carry its headers through the authorization helper.
        binding = _bind(actor_binding)
        session_id = current_session_id()
        try:
            current_manifest, _, _, _ = _read_manifest(self.root, function_id)
        except (OSError, ValueError):
            current_manifest = None
        declared_target = (current_manifest or {}).get("write_target", "graph")
        old_session_target = declared_target == "session" and (
            current_manifest or {}
        ).get("contract_version") in ("1", "2", "3")
        # Scheduled invocations have no staged session. Treat a changed or
        # invalid session target as graph-bound so admission records its refusal.
        write_target = (
            "graph"
            if old_session_target or dry_run or trigger in {"schedule", "graph_change"}
            else declared_target
        )
        if write_target == "graph" and session_id is not None:
            raise not_supported("Function invocation")
        if write_target == "session":
            if session_id is None:
                raise ValueError("A staged session is required")
            try:
                if self.graph_service.session_gate.named_mode(session_id) != "staged":
                    raise ValueError("A staged session is required")
                with use_request_authorization(**binding):
                    decision = evaluate_graph_access(
                        self.graph_service.authorization_hook,
                        action="mutate",
                        target="invoke_function",
                        graph_operation=GRAPH_OPERATION_STAGE,
                        session_id=session_id,
                    )
                if not binding.get("actor_id") or not decision.allowed:
                    raise PermissionError("Access denied")
            except PermissionError:
                raise
            except Exception as exc:
                raise ValueError("Invalid staged session") from exc
        key_prefix = "schedule-fn" if trigger in {"schedule", "graph_change"} else "fn"
        job = ExecutionJob(
            agent_id=function_id,
            kind=ExecutionKind.FUNCTION,
            idempotency_key=f"{key_prefix}:{function_id}:{idempotency_key if idempotency_key is not None else uuid.uuid4()}",
            state=ExecutionState.RUNNING,
            attempts=1,
            correlation_id=correlation_id or str(uuid.uuid4()),
            payload={
                "function_id": function_id,
                "write_target": write_target,
                "session_id": session_id,
                "function_binding_digest": _binding_digest(write_target, session_id),
                "trigger": trigger,
                "chain_depth": chain_depth,
                **({"dry_run": True} if dry_run else {}),
                **(
                    {"correlation_ids": correlation_ids}
                    if correlation_ids is not None
                    else {}
                ),
                "attribution": {
                    "actor": {
                        key: binding[key]
                        for key in ("actor_id", "actor_type", "auth_source")
                    },
                    "scope": {
                        key: binding[key]
                        for key in ("workspace_id", "workspace_kind", "graph_id")
                    },
                },
            },
        )
        job.started_at = utcnow()
        probe = None
        with _admission(self.root):
            # Enqueue's UNIQUE constraint is the authority for delivery deduplication.
            previous = self.store.list_jobs(
                agent_id=function_id, kind=ExecutionKind.FUNCTION
            )
            for existing in previous:
                if existing.idempotency_key == job.idempotency_key:
                    if old_session_target:
                        raise PermissionError("Invalid manifest binding")
                    return self._replay(existing, binding, write_target, session_id)
            if self._in_progress(function_id, idempotency_key, reservation):
                job.state, job.started_at = ExecutionState.CANCELLED, None
                job.result = {
                    "status": "rejected",
                    "error": {"code": "busy", "message": "Invocation rejected."},
                    "duration_ms": 0,
                }
                return job  # Unrecorded: a retry replays the holder's record.
            code, manifest, package = self._refusal(
                function_id, binding, trigger, input, dry_run
            )
            if (
                manifest is not None
                and not (dry_run and trigger == "manual")
                and manifest.get("write_target", "graph") != write_target
                and not (trigger in {"schedule", "graph_change"} and code is not None)
            ):
                raise PermissionError("Invocation binding changed")
            if code is None and chain_depth > self.chain_depth_limit:
                code = "chain_depth_exceeded"
            if manifest is not None:
                job.payload["function_version"] = manifest["version"]
                job.origin = f"function:{function_id}@{manifest['version']}"
            try:
                if code is None and self._busy(function_id, previous, reservation):
                    code = "busy"
                if code is None:
                    code, probe = self._isolation()
                    if probe is not None and probe.level == "degraded":
                        logger.warning(
                            "User function isolation is degraded; missing controls: %s",
                            probe.missing,
                        )
            except Exception:  # Fail closed.
                code = "invalid_manifest"
            if code:
                job.started_at = None
            else:
                job.started_at = utcnow()
            stored = self.store.enqueue(job)
            if stored.id != job.id:
                if old_session_target:
                    raise PermissionError("Invalid manifest binding")
                if (
                    stored.kind != ExecutionKind.FUNCTION
                    or stored.agent_id != function_id
                    or stored.idempotency_key != job.idempotency_key
                ):
                    raise PermissionError("Conflicting run identity")
                return self._replay(stored, binding, write_target, session_id)
            if code:
                return self.reject(Admission(job, started), code)
            cancellation = RunCancellation()
            self._active[job.id] = (function_id, cancellation)
        return Admission(
            job,
            started,
            binding,
            trigger,
            idempotency_key,
            manifest,
            package,
            probe,
            cancellation,
            dry_run,
        )

    def reject(self, admission, code):
        """Record a claimed run as rejected; it never started."""
        self.store.cancel(
            admission.job.id,
            result={
                "status": "rejected",
                "error": {"code": code, "message": "Invocation rejected."},
                "duration_ms": int((time.monotonic() - admission.started) * 1000),
            },
        )
        return self.store.get(admission.job.id)

    def execute(self, admission, input, run_files=None, entity=None) -> RunRecord:
        """Run an admitted invocation; run files are deleted when it ends."""
        try:
            return self._execute(admission, input, run_files, entity)
        finally:
            self._active.pop(admission.job.id, None)
            if run_files is not None:
                run_files.close()

    def _record_outcome(self, function_id, trigger, succeeded):
        if self.controls is None:
            return
        try:
            self.controls.record_outcome(function_id, trigger, succeeded)
        except sqlite3.Error:
            # The run is over; its own record must still be written.
            logger.exception("Cannot count the outcome of function %s", function_id)

    def _execute(self, admission, input, run_files, entity):
        job, started, binding, trigger = (
            admission.job,
            admission.started,
            admission.binding,
            admission.trigger,
        )
        function_id, manifest, probe = job.agent_id, admission.manifest, admission.probe
        idempotency_key = admission.idempotency_key
        try:
            limits = manifest.get("limits", {})
            spec = RunSpec(
                job.id,
                manifest["runtime"],
                manifest["entry_point"],
                admission.package,
                timeout_seconds=limits.get("timeout_seconds", 120),
                memory_mib=limits.get("memory_mib", 256),
            )
            context = BrokerContext(
                job.id,
                function_id,
                manifest["version"],
                frozenset(manifest["grants"]),
                job.correlation_id,
                binding,
                lambda grant: (
                    function_id in self.enabled
                    and not self._disabled(function_id)
                    and grant in self.enabled[function_id]
                    and (
                        trigger != "webhook"
                        or admission.dry_run
                        or (
                            self.webhook_policy.get(function_id, binding["graph_id"])[0]
                            and (
                                (
                                    grant != "graph:write"
                                    and not grant.startswith("host:")
                                )
                                or self.webhook_policy.get(
                                    function_id, binding["graph_id"]
                                )[1]
                            )
                        )
                    )
                ),
                max_tool_calls=limits.get("max_tool_calls", 200),
                run_files=run_files,
                contract_version=manifest["contract_version"],
                session_id=job.payload.get("session_id"),
                chain_depth=job.payload["chain_depth"],
                isolation_level=probe.level,
                cancellation=admission.cancellation,
                proposed_writes=(
                    admission.proposed_writes if admission.dry_run else None
                ),
                graph_bound=admission.dry_run and trigger != "manual",
            )
            envelope = {
                "schema_version": "1.0",
                "event_id": f"evt-{uuid.uuid4()}",
                "event_type": "function.invoke",
                "occurred_at": job.started_at.isoformat(),
                "entity": entity,
                "origin": {
                    "event_origin": trigger,
                    "event_session_id": None,
                    "event_correlation_id": job.correlation_id,
                    "attribution": job.payload["attribution"],
                },
                "invocation": {
                    "contract_version": manifest["contract_version"],
                    "run_id": job.id,
                    "function_id": function_id,
                    "function_version": manifest["version"],
                    "trigger": trigger,
                    "input": input,
                    "idempotency_key": idempotency_key,
                    "chain_depth": job.payload["chain_depth"],
                    "deadline": (
                        job.started_at + timedelta(seconds=spec.timeout_seconds)
                    ).isoformat(),
                },
            }
            outcome = run_function(
                self.runner,
                spec,
                FunctionBroker(self.graph_service, context, self.host_tools),
                envelope,
            )
            if outcome.status == "succeeded" and "output_schema" in manifest:
                try:
                    _schema(manifest["output_schema"]).validate(outcome.output)
                except ValidationError:
                    outcome.status, outcome.code = "failed", "invalid_output"
                    outcome.output = None
            if outcome.status not in {"succeeded", "failed", "timed_out", "cancelled"}:
                outcome.status, outcome.code = "failed", "runner_lost"
            if outcome.code is not None and outcome.code not in _FAILURE_CODES:
                outcome.status, outcome.code = "failed", "runner_lost"
            redact = Redactor(host_secrets())
            result = {
                "status": outcome.status,
                "output": redact.value(outcome.output),
                "error": {
                    "code": outcome.code,
                    "message": redact.text(
                        outcome.message, cut=len(outcome.message) >= MAX_ERROR_TEXT
                    )[:500]
                    or "Function run failed.",
                    "function_code": redact.text(
                        outcome.function_error_code,
                        cut=len(outcome.function_error_code) >= MAX_ERROR_CODE,
                    )[:200],
                }
                if outcome.code
                else None,
                "tool_calls": [asdict(call) for call in outcome.tool_calls],
                "usage": {
                    "wall_ms": outcome.wall_ms,
                    "peak_memory_kib": outcome.peak_memory_kib,
                },
                "isolation": {"level": probe.level, "missing": list(probe.missing)},
                "log": redact.text(outcome.log, cut=outcome.log_truncated),
                "log_truncated": outcome.log_truncated,
            }
        except Exception:
            result = {
                "status": "failed",
                "error": {"code": "runner_lost", "message": "Function runner failed."},
            }
        result["duration_ms"] = int((time.monotonic() - started) * 1000)
        if result["status"] == "cancelled":
            self.store.cancel(job.id, result=result)
            return self.store.get(job.id)
        if not admission.dry_run:
            self._record_outcome(function_id, trigger, result["status"] == "succeeded")
        if result["status"] == "succeeded":
            return self.store.complete(job.id, result=result)
        # fail has no result argument; keep the structured failure after the
        # contract's code prefix so the unchanged store seam retains diagnostics.
        code = (result.get("error") or {}).get("code") or "runner_lost"
        return self.store.fail(job.id, error=f"{code}: {json.dumps(result)}")
