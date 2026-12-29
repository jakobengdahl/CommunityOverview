"""Application scheduler for enabled, graph-bound function packages."""

import hashlib
import json
import logging
import threading
from datetime import datetime, timezone

from backend.functions.invocation import load_manifest
from backend.runtime.extensions import bind_runtime_extensions, get_runtime_extensions

logger = logging.getLogger(__name__)


def _trigger_fingerprint(trigger):
    return hashlib.sha256(
        json.dumps(trigger, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _disabled(service, function_id):
    controls = getattr(service, "controls", None)
    return controls is not None and controls.disabled(function_id)


class FunctionScheduler:
    def __init__(
        self,
        service,
        slots,
        graph_bindings,
        *,
        local_graph_id=None,
        sensitive_fields=None,
    ):
        self.service = service
        service.scheduler = self
        self.slots = slots
        self.graph_bindings = graph_bindings
        self.local_graph_id = local_graph_id
        self.sensitive_fields = sensitive_fields or {}
        self.extensions = get_runtime_extensions()
        self.stop_event = threading.Event()
        self.thread = None
        self.slots.reconcile(self.service)

    def on_graph_event(self, event):
        from backend.agents.execution import RetryPolicy
        from backend.functions.graph_change import (
            filtered_entity,
            matches,
            valid_trigger,
        )

        origin = event.origin.event_origin or ""
        # External refreshes can combine multiple writes and carry no reliable
        # causation. Treating them as root events would bypass loop prevention.
        if origin == "external-change":
            return
        entity = event.to_webhook_payload()["entity"]
        data = entity["data"]
        # The broker denies untagged nodes to graph-bound functions.
        graph_ids = [
            (snapshot.get("metadata") or {}).get("origin_graph_id")
            for snapshot in (data["before"], data["after"])
            if snapshot is not None
        ]
        for function_id, bound_graph in self.graph_bindings.items():
            if (
                function_id not in self.service.enabled
                or not graph_ids
                or any(graph_id != bound_graph for graph_id in graph_ids)
                or origin.startswith(f"function:{function_id}@")
            ):
                continue
            try:
                manifest, _ = load_manifest(self.service.root, function_id)
                types = {entity["type"]}
                types.update(
                    snapshot.get("type")
                    for snapshot in (data["before"], data["after"])
                    if isinstance(snapshot, dict)
                    and isinstance(snapshot.get("type"), str)
                )
                schema = (
                    self.sensitive_fields()
                    if callable(self.sensitive_fields)
                    else self.sensitive_fields
                )
                sensitive = {
                    path for node_type in types for path in schema.get(node_type, [])
                }
                matching = [
                    t
                    for t in manifest["triggers"]
                    if t["kind"] == "graph_change"
                    and valid_trigger(
                        t,
                        sensitive
                        | {
                            path
                            for node_type in t.get("node_types", [])
                            for path in schema.get(node_type, [])
                        },
                    )
                    and matches(t, event)
                ]
                if matching and not _disabled(self.service, function_id):
                    fields = {
                        field
                        for t in matching
                        for field in (
                            t["fields"]
                            + list(t.get("before", {}))
                            + list(t.get("after", {}))
                        )
                    }
                    projected = filtered_entity(entity, fields, sensitive)
                    if "debounce_seconds" in matching[0]:
                        projected["changed_fields"] = [
                            path
                            for path in projected["changed_fields"]
                            if not any(
                                path == secret or path.startswith(secret + ".")
                                for secret in sensitive
                            )
                        ]
                    retry = manifest.get("retry")
                    self.slots.enqueue_event(
                        function_id,
                        event,
                        projected,
                        RetryPolicy(**retry) if retry else None,
                        graph_id=bound_graph,
                        node_types=sorted(types),
                        matched_triggers=[_trigger_fingerprint(t) for t in matching],
                        projection={
                            "fields": sorted(fields),
                            "sensitive": sorted(sensitive),
                        },
                        batching=matching[0]
                        if "debounce_seconds" in matching[0]
                        else None,
                    )
            except (OSError, ValueError, TypeError):
                logger.warning(
                    "Cannot enqueue graph event for function %s",
                    function_id,
                    exc_info=True,
                )

    def tick(self, now):
        self.slots.reconcile(self.service)
        self.slots.purge_graph_deliveries(now)
        # Epoch-aligned slots make discovery deterministic across restarts. Only
        # the latest slot is generated, regardless of the length of downtime.
        for function_id, graph_id in self.graph_bindings.items():
            if function_id not in self.service.enabled or _disabled(
                self.service, function_id
            ):
                continue
            try:
                manifest, _ = load_manifest(self.service.root, function_id)
                for trigger in manifest["triggers"]:
                    if trigger["kind"] == "schedule":
                        interval = trigger["interval_seconds"]
                        fire = datetime.fromtimestamp(
                            int(now.timestamp()) // interval * interval, timezone.utc
                        )
                        self.slots.enqueue_manifest(
                            self.service.root, function_id, fire
                        )
            except (OSError, ValueError, TypeError):
                logger.warning(
                    "Cannot schedule function %s", function_id, exc_info=True
                )
        # Bound each pass, including when skipped slots or revoked retries occur.
        for _ in range(max(1, len(self.graph_bindings) * 2)):
            self.slots.dispatch(
                self.service,
                "function-scheduler",
                now=datetime.now(timezone.utc),
                lease_seconds=3600,
                graph_event_filter=self._filter_graph_event,
                actor_binding=lambda function_id: (
                    {
                        "actor_id": f"function_schedule:{function_id}",
                        "actor_type": "function_schedule",
                        "auth_source": "schedule",
                        "graph_id": self.graph_bindings.get(function_id),
                    }
                    if function_id in self.graph_bindings
                    and function_id in self.service.enabled
                    else None
                ),
            )

    def captured_entity(self, delivery):
        """What the delivery would hand the function now, or None."""
        return self.slots.captured_entity(delivery, self._filter_graph_event)

    def _filter_graph_event(self, job):
        from types import SimpleNamespace
        from backend.functions.graph_change import (
            filtered_entity,
            matches,
            projection_covers,
            valid_trigger,
        )

        entity = job.payload["entity"]
        event = SimpleNamespace(to_webhook_payload=lambda: {"entity": entity})
        try:
            manifest, _ = load_manifest(self.service.root, job.agent_id)
            schema = (
                self.sensitive_fields()
                if callable(self.sensitive_fields)
                else self.sensitive_fields
            )
            sensitive = {
                field
                for node_type in (job.payload.get("node_types") or [entity["type"]])
                for field in schema.get(node_type, [])
            }
            matching = [
                trigger
                for trigger in manifest["triggers"]
                if trigger["kind"] == "graph_change"
                and valid_trigger(
                    trigger,
                    sensitive
                    | {
                        path
                        for node_type in trigger.get("node_types", [])
                        for path in schema.get(node_type, [])
                    },
                )
                and (
                    _trigger_fingerprint(trigger)
                    in job.payload.get("matched_triggers", [])
                    or (
                        projection_covers(trigger, job.payload.get("projection"))
                        and matches(trigger, event)
                    )
                )
            ]
            if not matching:
                return None
            fields = {
                field
                for trigger in matching
                for field in (
                    trigger["fields"]
                    + list(trigger.get("before", {}))
                    + list(trigger.get("after", {}))
                )
            }
            projected = filtered_entity(entity, fields, sensitive)
            projected["changed_fields"] = sorted(
                {
                    min(
                        (
                            secret
                            for secret in sensitive
                            if path == secret or path.startswith(secret + ".")
                        ),
                        default=path,
                        key=len,
                    )
                    for path in entity["changed_fields"]
                }
            )
            if "entries" in job.payload:
                projected["changed_fields"] = [
                    path
                    for path in projected["changed_fields"]
                    if not any(
                        path == secret or path.startswith(secret + ".")
                        for secret in sensitive
                    )
                ]
            return projected
        except (OSError, ValueError, TypeError, KeyError):
            logger.warning(
                "Cannot filter graph event for function %s", job.agent_id, exc_info=True
            )
            return None

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(
            target=self._run, name="function-scheduler", daemon=True
        )
        self.thread.start()

    def _run(self):
        while not self.stop_event.is_set():
            try:
                with bind_runtime_extensions(self.extensions):
                    self.tick(datetime.now(timezone.utc))
            except Exception:
                logger.exception("Function scheduler pass failed")
            self.stop_event.wait(1)

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join()
        self.slots.close()
