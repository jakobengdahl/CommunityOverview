"""Real health probes backing hc-02, hc-03, hc-07, and hc-13.

Each function returns a small JSON-serializable result dict with a "status"
key ("ok", "degraded", or "skipped") and never raises — failures are caught
and reported as a degraded result so the calling route can turn them into an
HTTP status code without a try/except of its own.
"""

from __future__ import annotations

import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# A client-side deadline on a backend's own health_check: a server-side
# statement timeout cannot bound a connection whose responses are lost. One
# worker, so a probe stuck past the deadline cannot pile up threads; probes
# queued behind it are cancelled and report degraded.
_BACKEND_PROBE_DEADLINE_SECONDS = 10.0
_backend_probe_executor = ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="hc07-probe"
)


def check_deep(**startup_diagnostics_kwargs: Any) -> Dict[str, Any]:
    """hc-03: live end-to-end smoke check (config, graph storage, LLM key).

    Re-runs the same checks build_startup_diagnostics performs at startup
    rather than relying on the value cached in app.state.startup_diagnostics
    at process start. This function does no caching of its own; the
    /healthz/deep route wraps it in `_cached_probe`, so a request can see a
    result up to `_HEALTHZ_CACHE_SECONDS` (5 s) old.
    """
    from backend.api_host.diagnostics import build_startup_diagnostics

    try:
        diagnostics = build_startup_diagnostics(**startup_diagnostics_kwargs)
    except Exception:  # pragma: no cover - defensive, probes must not raise
        logger.exception("hc-03 deep probe raised")
        return {"status": "degraded", "detail": "deep probe raised an exception"}

    if diagnostics["status"] != "ready":
        return {"status": "degraded", "detail": diagnostics["checks"]}
    return {"status": "ok", "detail": diagnostics["checks"]}


def check_storage(graph_storage: Any) -> Dict[str, Any]:
    """hc-07: probe the configured persistence backend.

    The file backend gets a write+read+delete round-trip next to its graph
    file. A backend with its own `health_check()` (PostgreSQL) runs that
    read-only probe instead, since its login may hold row DML and nothing more.
    """
    backend = getattr(graph_storage, "_persistence_backend", None)
    json_path = getattr(backend, "json_path", None)
    if json_path is not None:
        return _check_file_storage(Path(json_path))
    health_check = getattr(backend, "health_check", None)
    if callable(health_check):
        future = _backend_probe_executor.submit(health_check)
        try:
            problems = future.result(timeout=_BACKEND_PROBE_DEADLINE_SECONDS)
        except FutureTimeout:
            future.cancel()
            logger.error("hc-07 storage probe exceeded its deadline")
            return {"status": "degraded", "detail": "storage probe timed out"}
        except Exception:
            logger.exception("hc-07 storage probe failed")
            return {
                "status": "degraded",
                "detail": "storage probe raised an exception",
            }
        if problems:
            return {"status": "degraded", "detail": "; ".join(problems)}
        return {"status": "ok", "detail": None}
    return {
        "status": "degraded",
        "detail": "no probeable persistence backend configured",
    }


def _check_file_storage(json_path: Path) -> Dict[str, Any]:
    """Write, read back and delete a probe file beside the graph file."""
    probe_path = json_path.parent / f".health-probe-{uuid.uuid4().hex}"
    probe_value = uuid.uuid4().hex

    try:
        probe_path.parent.mkdir(parents=True, exist_ok=True)
        probe_path.write_text(probe_value, encoding="utf-8")
        read_back = probe_path.read_text(encoding="utf-8")
        if read_back != probe_value:
            return {
                "status": "degraded",
                "detail": "storage round-trip content mismatch",
            }
        return {"status": "ok", "detail": None}
    except Exception:
        logger.exception("hc-07 storage probe failed")
        return {"status": "degraded", "detail": "storage probe raised an exception"}
    finally:
        try:
            probe_path.unlink(missing_ok=True)
        except OSError:
            logger.warning("hc-07 storage probe failed to clean up %s", probe_path)


def check_secret_store(secret_id: Optional[str]) -> Dict[str, Any]:
    """hc-13: confirms Secret Manager is reachable for one known secret.

    Uses GetSecret (metadata only), not AccessSecretVersion — one of the two
    baseline secrets (prod's cw-saas-db-password) intentionally has zero
    versions today, so an access-version call would report unhealthy even
    when Secret Manager itself is fine.
    """
    if not secret_id:
        return {
            "status": "skipped",
            "detail": "SECRET_STORE_HEALTH_CHECK_SECRET_ID not configured",
        }

    try:
        import google.auth
        from google.cloud import secretmanager

        _, project_id = google.auth.default()
        client = secretmanager.SecretManagerServiceClient()
        client.get_secret(name=f"projects/{project_id}/secrets/{secret_id}")
        return {"status": "ok", "detail": None}
    except Exception:
        logger.exception("hc-13 secret store probe failed")
        return {
            "status": "degraded",
            "detail": "secret store probe raised an exception",
        }
