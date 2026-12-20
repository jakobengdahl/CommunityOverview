"""Empty-session cleanup: delete sessions that never held content and sit idle.

The web app stores a session as soon as it creates one, so a visit that never
adds anything leaves an empty session behind. A session that has never held
nodes, annotations or staged changes, and that nobody has changed or opened
for the retention period, is deleted; one that ever held content is never
deleted here. This module only finds the candidates in the session listing:
``SessionManager.delete_if_unused`` decides each one again on the stored
document in the transaction that deletes it, so concurrent activity, on this
instance or another sharing the store, keeps the session.

Runs every interval, the first one after start included, on a daemon thread; each delete runs
on the app's event loop, where every other session write runs. A run that
fails is logged and the loop carries on; what it did not reach is deleted by a
later run.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
import time
from datetime import timedelta
from typing import Any, Optional

from .session_store import unused_before

logger = logging.getLogger(__name__)

DEFAULT_EMPTY_SESSION_RETENTION_HOURS = 24
CLEANUP_INTERVAL_SECONDS = 3600
# Deletes per run; a backlog beyond it is left to the next run.
CLEANUP_MAX_PER_RUN = 500
_DELETE_TIMEOUT_SECONDS = 30


def delete_unused_sessions(
    manager: Any,
    retention: timedelta,
    loop: asyncio.AbstractEventLoop,
    *,
    now: Optional[float] = None,
    limit: int = CLEANUP_MAX_PER_RUN,
    stopped: Optional[threading.Event] = None,
) -> int:
    """Delete, on ``loop``, the sessions unused for ``retention``; return
    how many went."""
    current = time.time() if now is None else now
    idle_before = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(current - retention.total_seconds())
    )
    candidates = [
        meta["id"]
        for meta in manager.list_sessions()
        if unused_before(meta, idle_before)
    ][:limit]
    deleted = 0
    for session_id in candidates:
        if stopped is not None and stopped.is_set():
            break
        future = asyncio.run_coroutine_threadsafe(
            manager.delete_if_unused(session_id, idle_before), loop
        )
        try:
            if future.result(_DELETE_TIMEOUT_SECONDS):
                deleted += 1
        except concurrent.futures.TimeoutError:
            future.cancel()
            logger.warning("empty-session cleanup timed out on %s", session_id)
        except Exception:
            logger.exception("empty-session cleanup failed on %s", session_id)
    return deleted


class EmptySessionCleanup:
    """Runs ``delete_unused_sessions`` on a daemon thread; started once the
    manager has the app's event loop."""

    def __init__(
        self,
        manager: Any,
        retention: timedelta,
        *,
        interval_seconds: float = CLEANUP_INTERVAL_SECONDS,
    ) -> None:
        self._manager = manager
        self._retention = retention
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def run_once(self) -> Optional[int]:
        """Clean up once; the count, or None if there is no loop yet or the
        run raised."""
        loop = self._manager.event_loop
        if loop is None or loop.is_closed():
            return None
        try:
            deleted = delete_unused_sessions(
                self._manager, self._retention, loop, stopped=self._stop
            )
        except Exception:
            logger.exception("Empty-session cleanup failed")
            return None
        if deleted:
            logger.info(
                "empty-session cleanup deleted %d sessions unused for %s",
                deleted,
                self._retention,
            )
        return deleted

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="empty-session-cleanup", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def _loop(self) -> None:
        # The first run waits an interval too: presence is in memory, so
        # right after a restart no browser has reconnected to the sessions
        # it holds open.
        while not self._stop.wait(self._interval):
            self.run_once()
