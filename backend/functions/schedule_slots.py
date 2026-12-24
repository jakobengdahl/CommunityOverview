"""Persistent schedule-slot identities, separate from purgable run history.

The ledger stores graph event snapshots needed for delivery, but no function output. An uncertain running attempt is
never automatically reclaimed: the caller must establish that it has stopped
and failed before reporting failure. This favors at-most-once execution over
recovery after a crash with an unknown outcome.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.agents.execution import (
    ExecutionJob,
    ExecutionKind,
    ExecutionState,
    RetryPolicy,
    SqliteExecutionStore,
)
from backend.agents.execution.store import JobNotFoundError
from backend.agents.execution.models import ABANDONED_REASON
from backend.core.actor_attribution import preflight_sqlite, validate_erasure

logger = logging.getLogger(__name__)


def _valid_retry_policy(policy: RetryPolicy) -> bool:
    return (
        type(policy.max_attempts) is int
        and 1 <= policy.max_attempts <= 10
        and 0 <= policy.base_seconds <= 86400
        and 1 <= policy.factor <= 10
        and 0 <= policy.max_seconds <= 86400
        and all(
            math.isfinite(value)
            for value in (policy.base_seconds, policy.factor, policy.max_seconds)
        )
    )


def _retry_at(policy: RetryPolicy, attempts: int, ts: float) -> float:
    delay = min(policy.base_seconds, policy.max_seconds)
    for _ in range(attempts - 1):
        delay = min(delay * policy.factor, policy.max_seconds)
    run_at = ts + delay
    # The store converts this timestamp back to a datetime when reading it.
    datetime.fromtimestamp(run_at, timezone.utc)
    return run_at


# Graph events are delivered once from the in-process listener; an identity only
# has to outlive redelivery of the same event, not run history. A replay counts
# from the capture of the delivery it repeats, so replays cannot extend it.
GRAPH_DELIVERY_RETENTION_SECONDS = 30 * 86400
GRAPH_PURGE_INTERVAL = 3600

# A released graph change yields to newer deliveries only this long after it
# came due; then it runs in due order, so new work at the rate limit cannot
# starve it.
HELD_YIELD_SECONDS = 15 * 60


def _drop_captured_content(conn, job_id, payload):
    """Keep a delivery's identity but none of the graph content it captured."""
    payload["entity"] = None
    for entry in payload.get("entries") or []:
        entry["entity"] = None
    payload["erased"] = True
    conn.execute(
        "UPDATE schedule_jobs SET payload = ? WHERE id = ?",
        (json.dumps(payload), job_id),
    )


REPLAYABLE_STATES = frozenset({ExecutionState.DEAD_LETTER, ExecutionState.CANCELLED})


def delivery_to_dict(job):
    """A graph-change delivery as an operator sees it: no graph content."""
    return {
        "id": job.id,
        "function_id": job.agent_id,
        "state": job.state.value,
        "reason": job.dead_letter_reason,
        "attempts": job.attempts,
        "event_count": len(job.payload.get("entries") or [None]),
        "correlation_id": job.correlation_id,
        "replay_of": job.payload.get("replay_of"),
        "created_at": job.created_at.isoformat(),
        "run_at": job.run_at.isoformat() if job.run_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


class _LedgerStore:
    """Private persistence for schedule jobs, never the execution queue."""

    def __init__(self, path: str | Path):
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), timeout=5, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        # Purged and erased graph content must not survive in free pages.
        self._conn.execute("PRAGMA secure_delete=ON")
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            if self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'execution_jobs' "
                "AND type IN ('table', 'view')"
            ).fetchone():
                raise ValueError(
                    "Schedule ledger cannot use an execution store database"
                )
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS schedule_jobs (
                    id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, kind TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE, payload TEXT NOT NULL,
                    state TEXT NOT NULL, attempts INTEGER NOT NULL, run_at REAL NOT NULL,
                    lease_owner TEXT, lease_expiry REAL, correlation_id TEXT,
                    session_id TEXT, origin TEXT, last_error TEXT, dead_letter_reason TEXT,
                    result TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL,
                    started_at REAL, finished_at REAL, redacted_at REAL
                )
            """)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schedule_watermarks "
                "(function_id TEXT PRIMARY KEY, fire_time REAL NOT NULL)"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schedule_rate "
                "(function_id TEXT NOT NULL, admitted_at REAL NOT NULL)"
            )
            # Unfinished jobs delayed by an open circuit or by the backlog it left,
            # and their part of schedule_rate. Tables of their own leave the ledger
            # usable by a version from before them.
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schedule_held (job_id TEXT PRIMARY KEY)"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schedule_rate_held "
                "(function_id TEXT NOT NULL, admitted_at REAL NOT NULL)"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS graph_batch_members "
                "(function_id TEXT NOT NULL, event_id TEXT NOT NULL, job_id TEXT NOT NULL, "
                "refusal_reason TEXT, PRIMARY KEY (function_id, event_id))"
            )
            if "refusal_reason" not in {
                row[1]
                for row in self._conn.execute("PRAGMA table_info(graph_batch_members)")
            }:
                self._conn.execute(
                    "ALTER TABLE graph_batch_members ADD COLUMN refusal_reason TEXT"
                )
            # A row once the file has been rewritten with secure_delete on.
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schedule_scrubbed (at REAL NOT NULL)"
            )
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            self._conn.close()
            raise
        try:
            self.scrub()
        except sqlite3.OperationalError:
            # Busy elsewhere: the next open, or an erasure, scrubs instead.
            logger.warning("Schedule ledger free space not yet scrubbed")

    def scrub(self):
        """Rewrite the file once, so no free space predates secure_delete.

        secure_delete only zeroes space freed after it is on; a ledger from
        before it may still hold purged or rewritten payloads in free pages.
        """
        with self._lock:
            if self._conn.execute("SELECT 1 FROM schedule_scrubbed").fetchone():
                return
            self._conn.execute("VACUUM")
            self._conn.execute(
                "INSERT INTO schedule_scrubbed VALUES (?)",
                (datetime.now(timezone.utc).timestamp(),),
            )
            self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    def enqueue(self, job: ExecutionJob) -> ExecutionJob:
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO schedule_jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(idempotency_key) DO NOTHING",
                    SqliteExecutionStore._to_row(job),
                )
                row = self._conn.execute(
                    "SELECT * FROM schedule_jobs WHERE idempotency_key = ?",
                    (job.idempotency_key,),
                ).fetchone()
                self._conn.commit()
                return SqliteExecutionStore._row_to_job(row)
            except Exception:
                self._conn.rollback()
                raise

    def _get_by_id(self, job_id: str):
        row = self._conn.execute(
            "SELECT * FROM schedule_jobs WHERE id = ?", (job_id,)
        ).fetchone()
        return SqliteExecutionStore._row_to_job(row) if row is not None else None


class ScheduleSlots:
    """Durable slot queue with at most one initial claim per recovery window.

    Of the slots already queued, the latest due slot wins. A claim also closes
    the window through its claim time, skipping slots enqueued later for that
    window. Pending retries are independent of catch-up selection.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        rate_limit: int = 60,
        graph_retention_seconds: int = GRAPH_DELIVERY_RETENTION_SECONDS,
    ):
        if str(path) in ("", ":memory:"):
            raise ValueError("Schedule slots require a file-backed database")
        if type(rate_limit) is not int or rate_limit < 1:
            raise ValueError("Invalid rate limit")
        if type(graph_retention_seconds) is not int or graph_retention_seconds < 1:
            raise ValueError("Invalid graph delivery retention")
        self.rate_limit = rate_limit
        self.graph_retention_seconds = graph_retention_seconds
        self._purged_at = None
        self._store = _LedgerStore(path)

    def close(self):
        self._store.close()

    @staticmethod
    def preflight(path):
        """Erasure preflight: False if absent, raise unless a writable ledger."""
        return preflight_sqlite(path, "schedule_jobs", 0)

    def erase_actor(self, actor_id, replacement_token):
        """Drop the captured graph content of every delivery holding the actor id.

        The content is graph data, not attribution, so it is removed rather than
        rewritten. Such a delivery is skipped if still due and cannot be replayed.
        """
        validate_erasure(actor_id, replacement_token)

        def mentions(value):
            if isinstance(value, dict):
                return any(mentions(item) for item in value.values())
            if isinstance(value, list):
                return any(mentions(item) for item in value)
            return value == actor_id

        count = 0
        with self._store._lock:
            conn = self._store._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    "SELECT id, payload FROM schedule_jobs "
                    "WHERE idempotency_key GLOB 'function-graph:*'"
                ).fetchall()
                for row in rows:
                    payload = json.loads(row["payload"])
                    captured = [payload.get("entity")] + [
                        entry.get("entity") for entry in payload.get("entries") or []
                    ]
                    if not mentions(captured):
                        continue
                    _drop_captured_content(conn, row["id"], payload)
                    count += 1
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            self._store.scrub()
        return count

    def purge_graph_deliveries(self, now: datetime):
        """Delete finished graph deliveries, with their event identities, past retention.

        Retention runs from finishing, or for a replay from the capture of the
        delivery it repeats; a replay still pending past that is deleted too,
        and one still running, possibly uncertain, keeps only its identity, as
        after an erasure. Other pending, running and uncertain deliveries are
        kept so retry and recovery still find them. Runs at most once per purge
        interval.
        """
        ts = now.timestamp()
        if self._purged_at is not None and ts - self._purged_at < GRAPH_PURGE_INTERVAL:
            return 0
        self._purged_at = ts
        terminal = [
            ExecutionState.SUCCEEDED.value,
            ExecutionState.DEAD_LETTER.value,
            ExecutionState.CANCELLED.value,
        ]
        cutoff = ts - self.graph_retention_seconds
        # A replay queued before replays carried captured_at counts from its
        # own creation, which follows the capture it repeats: the captured
        # time below is COALESCE($.captured_at, created_at for a replay). The
        # queries are literal SQL so nothing is formatted into them.
        with self._store._lock:
            conn = self._store._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                ids = [
                    (row[0],)
                    for row in conn.execute(
                        "SELECT id FROM schedule_jobs WHERE idempotency_key GLOB 'function-graph:*' "
                        "AND ((state IN (?, ?, ?) "
                        "AND COALESCE(json_extract(payload, '$.captured_at'), CASE WHEN "
                        "json_extract(payload, '$.replay_of') IS NOT NULL THEN created_at END, "
                        "finished_at) <= ?) "
                        "OR (state = ? AND COALESCE(json_extract(payload, '$.captured_at'), "
                        "CASE WHEN json_extract(payload, '$.replay_of') IS NOT NULL "
                        "THEN created_at END) <= ?))",
                        (*terminal, cutoff, ExecutionState.PENDING.value, cutoff),
                    )
                ]
                conn.executemany(
                    "DELETE FROM graph_batch_members WHERE job_id = ?", ids
                )
                conn.executemany("DELETE FROM schedule_jobs WHERE id = ?", ids)
                running = conn.execute(
                    "SELECT id, payload FROM schedule_jobs "
                    "WHERE idempotency_key GLOB 'function-graph:*' AND state = ? "
                    "AND COALESCE(json_extract(payload, '$.captured_at'), CASE WHEN "
                    "json_extract(payload, '$.replay_of') IS NOT NULL THEN created_at END) <= ? "
                    "AND json_extract(payload, '$.erased') IS NOT 1",
                    (ExecutionState.RUNNING.value, cutoff),
                ).fetchall()
                for row in running:
                    _drop_captured_content(conn, row[0], json.loads(row[1]))
                conn.commit()
                return len(ids)
            except Exception:
                conn.rollback()
                raise

    def enqueue_manifest(self, root, function_id: str, fire_time: datetime):
        """Validate the package and persist its declared schedule retry policy."""
        from backend.functions.invocation import load_manifest

        manifest, _ = load_manifest(root, function_id)
        if not any(t["kind"] == "schedule" for t in manifest["triggers"]):
            raise ValueError("Schedule trigger not declared")
        retry = manifest.get("retry")
        return self.enqueue(
            function_id, fire_time, retry_policy=RetryPolicy(**retry) if retry else None
        )

    def enqueue(
        self,
        function_id: str,
        fire_time: datetime,
        *,
        retry_policy: RetryPolicy | None = None,
    ) -> ExecutionJob:
        if not isinstance(function_id, str) or not function_id:
            raise ValueError("Invalid function id")
        if not isinstance(fire_time, datetime) or fire_time.utcoffset() is None:
            raise ValueError("Fire time must be timezone-aware")
        if retry_policy is not None and (
            not isinstance(retry_policy, RetryPolicy)
            or not _valid_retry_policy(retry_policy)
        ):
            raise ValueError("Invalid retry policy")
        fire_time = fire_time.astimezone(timezone.utc)
        identity = json.dumps(
            [function_id, fire_time.isoformat()], separators=(",", ":")
        )
        key = "function-schedule:" + hashlib.sha256(identity.encode()).hexdigest()
        policy = retry_policy or RetryPolicy(max_attempts=1)
        return self._store.enqueue(
            ExecutionJob(
                agent_id=function_id,
                kind=ExecutionKind.SCHEDULED,
                idempotency_key=key,
                correlation_id=key,
                run_at=fire_time,
                payload={"retry_policy": policy.to_dict()},
            )
        )

    def enqueue_event(
        self,
        function_id,
        event,
        entity,
        retry_policy=None,
        *,
        graph_id=None,
        node_types=None,
        matched_triggers=None,
        batching=None,
        projection=None,
    ):
        payload = event.to_webhook_payload()
        identity = json.dumps([function_id, payload["event_id"]], separators=(",", ":"))
        key = "function-graph:" + hashlib.sha256(identity.encode()).hexdigest()
        origin = payload["origin"]
        caused = (origin.get("event_origin") or "").startswith(("function:", "agent:"))
        depth = origin.get("event_causation_depth", 0) + 1 if caused else 0
        policy = retry_policy or RetryPolicy(max_attempts=1)
        correlation = origin.get("event_correlation_id") or payload["event_id"]
        now = datetime.now(timezone.utc)
        job = ExecutionJob(
            agent_id=function_id,
            kind=ExecutionKind.SCHEDULED,
            idempotency_key=key,
            correlation_id=correlation,
            run_at=now,
            payload={
                "retry_policy": policy.to_dict(),
                "entity": entity,
                "chain_depth": depth,
                "graph_id": graph_id,
                "node_types": node_types,
                "matched_triggers": matched_triggers or [],
                "projection": projection,
            },
        )
        return self._enqueue_graph(job, payload["event_id"], batching)

    def _enqueue_graph(self, job, event_id, batching):
        store = self._store
        with store._lock:
            conn = store._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                now = datetime.now(timezone.utc)
                member = conn.execute(
                    "SELECT job_id FROM graph_batch_members WHERE function_id = ? AND event_id = ?",
                    (job.agent_id, event_id),
                ).fetchone()
                if member:
                    result = store._get_by_id(member[0])
                    conn.commit()
                    return result
                old = conn.execute(
                    "SELECT * FROM schedule_jobs WHERE idempotency_key = ?",
                    (job.idempotency_key,),
                ).fetchone()
                if old:
                    existing = SqliteExecutionStore._row_to_job(old)
                    conn.execute(
                        "INSERT INTO graph_batch_members (function_id, event_id, job_id) VALUES (?, ?, ?)",
                        (job.agent_id, event_id, existing.id),
                    )
                    conn.commit()
                    return existing
                if batching:
                    fingerprint = job.payload["matched_triggers"]
                    rows = conn.execute(
                        "SELECT * FROM schedule_jobs WHERE agent_id = ? AND state = ? "
                        "AND attempts = 0 AND run_at > ? AND idempotency_key GLOB 'function-graph:*' "
                        "ORDER BY created_at",
                        (job.agent_id, ExecutionState.PENDING.value, now.timestamp()),
                    ).fetchall()
                    existing = next(
                        (
                            SqliteExecutionStore._row_to_job(row)
                            for row in rows
                            # An erased batch is skipped; later events must not join it.
                            if not json.loads(row["payload"]).get("erased")
                            and json.loads(row["payload"]).get("batch_fingerprint")
                            == fingerprint
                            and json.loads(row["payload"]).get("graph_id")
                            == job.payload["graph_id"]
                            and json.loads(row["payload"]).get("retry_policy")
                            == job.payload["retry_policy"]
                            and len(json.loads(row["payload"]).get("entries", []))
                            < batching["batch_size"]
                        ),
                        None,
                    )
                    entry = {
                        "entity": job.payload["entity"],
                        "correlation_id": job.correlation_id,
                        "event_id": event_id,
                        "chain_depth": job.payload["chain_depth"],
                        "node_types": job.payload["node_types"],
                        "projection": job.payload["projection"],
                    }
                    if existing:
                        job = existing
                        job.payload["entries"].append(entry)
                        job.payload["chain_depth"] = max(
                            job.payload["chain_depth"], entry["chain_depth"]
                        )
                        run_at = (
                            now.timestamp()
                            if len(job.payload["entries"]) >= batching["batch_size"]
                            else job.run_at.timestamp()
                        )
                        conn.execute(
                            "UPDATE schedule_jobs SET payload = ?, run_at = ?, updated_at = ? WHERE id = ?",
                            (json.dumps(job.payload), run_at, now.timestamp(), job.id),
                        )
                    else:
                        job.payload["entries"] = [entry]
                        job.payload["batch_fingerprint"] = fingerprint
                        job.run_at = (
                            now
                            if batching["batch_size"] == 1
                            else now + timedelta(seconds=batching["debounce_seconds"])
                        )
                        conn.execute(
                            "INSERT INTO schedule_jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            SqliteExecutionStore._to_row(job),
                        )
                else:
                    conn.execute(
                        "INSERT INTO schedule_jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(idempotency_key) DO NOTHING",
                        SqliteExecutionStore._to_row(job),
                    )
                    job = SqliteExecutionStore._row_to_job(
                        conn.execute(
                            "SELECT * FROM schedule_jobs WHERE idempotency_key = ?",
                            (job.idempotency_key,),
                        ).fetchone()
                    )
                conn.execute(
                    "INSERT INTO graph_batch_members (function_id, event_id, job_id) VALUES (?, ?, ?)",
                    (job.agent_id, event_id, job.id),
                )
                conn.commit()
                return job
            except Exception:
                conn.rollback()
                raise

    def claim_next(
        self, worker_id: str, *, now: datetime, lease_seconds: float, held=()
    ):
        """Claim the next due slot, leaving ``held`` (function id, trigger) pairs pending."""
        if not isinstance(worker_id, str) or not worker_id:
            raise ValueError("Worker id is required")
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise ValueError("Claim time must be timezone-aware")
        if not 0 < lease_seconds <= 3600:
            raise ValueError("Invalid lease duration")
        ts = now.timestamp()
        store = self._store
        with store._lock:
            conn = store._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                # Initial slots superseded by another due slot or the durable
                # watermark are recorded as skipped; retries are never skipped.
                conn.execute(
                    """
                    UPDATE schedule_jobs AS j SET state = ?,
                        dead_letter_reason = 'superseded schedule slot',
                        finished_at = ?, updated_at = ?
                    WHERE j.kind = ? AND j.idempotency_key GLOB 'function-schedule:*'
                      AND j.state = ? AND j.attempts = 0 AND j.run_at <= ?
                      AND (EXISTS (SELECT 1 FROM schedule_jobs AS newer
                            WHERE newer.kind = ?
                              AND newer.idempotency_key GLOB 'function-schedule:*'
                              AND newer.agent_id = j.agent_id AND newer.attempts = 0
                              AND newer.run_at <= ? AND newer.run_at > j.run_at)
                           OR EXISTS (SELECT 1 FROM schedule_watermarks AS w
                            WHERE w.function_id = j.agent_id AND w.fire_time >= j.run_at))
                """,
                    (
                        ExecutionState.CANCELLED.value,
                        ts,
                        ts,
                        ExecutionKind.SCHEDULED.value,
                        ExecutionState.PENDING.value,
                        ts,
                        ExecutionKind.SCHEDULED.value,
                        ts,
                    ),
                )
                conn.execute(
                    "DELETE FROM schedule_rate WHERE admitted_at <= ?", (ts - 60,)
                )
                conn.execute(
                    "DELETE FROM schedule_rate_held WHERE admitted_at <= ?", (ts - 60,)
                )
                conn.execute(
                    "DELETE FROM schedule_held WHERE NOT EXISTS (SELECT 1 "
                    "FROM schedule_jobs AS j WHERE j.id = job_id AND j.state IN (?, ?))",
                    (ExecutionState.PENDING.value, ExecutionState.RUNNING.value),
                )
                held_pairs = json.dumps(
                    [json.dumps(pair, separators=(",", ":")) for pair in held]
                )
                # A hold builds a backlog. What it held back later waits for rate
                # budget, as a retry does, instead of being skipped; first attempts
                # of graph changes, which can be many, also run last until they
                # have waited HELD_YIELD_SECONDS.
                # A new delivery finding the budget used up by that backlog joins
                # it: admitted later as new, it would push others over the limit.
                conn.execute(
                    """
                    INSERT OR IGNORE INTO schedule_held SELECT id FROM schedule_jobs
                    WHERE kind = ? AND state = ? AND run_at <= ?
                      -- the row's (function id, trigger) pair as compact JSON
                      AND (json_array(agent_id, CASE WHEN idempotency_key GLOB 'function-graph:*'
                                      THEN 'graph_change' ELSE 'schedule' END)
                               IN (SELECT value FROM json_each(?))
                           OR ((SELECT COUNT(*) FROM schedule_rate AS r
                                WHERE r.function_id = schedule_jobs.agent_id) >= ?
                               AND (SELECT COUNT(*) FROM schedule_rate AS r
                                    WHERE r.function_id = schedule_jobs.agent_id)
                                 - (SELECT COUNT(*) FROM schedule_rate_held AS h
                                    WHERE h.function_id = schedule_jobs.agent_id) < ?))
                """,
                    (
                        ExecutionKind.SCHEDULED.value,
                        ExecutionState.PENDING.value,
                        ts,
                        held_pairs,
                        self.rate_limit,
                        self.rate_limit,
                    ),
                )
                # Over budget, a new delivery is picked only to be skipped.
                row = conn.execute(
                    """
                    SELECT * FROM schedule_jobs WHERE kind = ?
                      AND (idempotency_key GLOB 'function-schedule:*' OR idempotency_key GLOB 'function-graph:*')
                      AND state = ? AND run_at <= ?
                      AND ((SELECT COUNT(*) FROM schedule_rate AS r
                            WHERE r.function_id = schedule_jobs.agent_id
                              AND r.admitted_at > ?) < ?
                           OR (attempts = 0 AND id NOT IN (SELECT job_id FROM schedule_held)))
                      -- the row's (function id, trigger) pair as compact JSON
                      AND json_array(agent_id, CASE WHEN idempotency_key GLOB 'function-graph:*'
                                     THEN 'graph_change' ELSE 'schedule' END)
                          NOT IN (SELECT value FROM json_each(?))
                    ORDER BY (attempts = 0 AND idempotency_key GLOB 'function-graph:*'
                              AND id IN (SELECT job_id FROM schedule_held)
                              AND run_at > ?),
                             run_at, created_at LIMIT 1
                """,
                    (
                        ExecutionKind.SCHEDULED.value,
                        ExecutionState.PENDING.value,
                        ts,
                        ts - 60,
                        self.rate_limit,
                        held_pairs,
                        ts - HELD_YIELD_SECONDS,
                    ),
                ).fetchone()
                if row is None:
                    conn.commit()
                    return None
                if row["attempts"] == 0 and row["idempotency_key"].startswith(
                    "function-schedule:"
                ):
                    conn.execute(
                        """
                        INSERT INTO schedule_watermarks VALUES (?, ?)
                        ON CONFLICT(function_id) DO UPDATE SET fire_time =
                            MAX(fire_time, excluded.fire_time)
                    """,
                        (row["agent_id"], ts),
                    )
                if row["attempts"] == 0:
                    count = conn.execute(
                        "SELECT COUNT(*) FROM schedule_rate WHERE function_id = ? AND admitted_at > ?",
                        (row["agent_id"], ts - 60),
                    ).fetchone()[0]
                    if count >= self.rate_limit:
                        conn.execute(
                            "UPDATE schedule_jobs SET state = ?, dead_letter_reason = ?, "
                            "finished_at = ?, updated_at = ? WHERE id = ?",
                            (
                                ExecutionState.CANCELLED.value,
                                "rate limited",
                                ts,
                                ts,
                                row["id"],
                            ),
                        )
                        conn.commit()
                        return None
                admission = conn.execute(
                    "INSERT INTO schedule_rate VALUES (?, ?)", (row["agent_id"], ts)
                )
                if conn.execute(
                    "SELECT 1 FROM schedule_held WHERE job_id = ?", (row["id"],)
                ).fetchone():
                    conn.execute(
                        "INSERT INTO schedule_rate_held VALUES (?, ?)",
                        (row["agent_id"], ts),
                    )
                conn.execute(
                    """
                    UPDATE schedule_jobs SET state = ?, attempts = attempts + 1,
                        lease_owner = ?, lease_expiry = ?,
                        started_at = COALESCE(started_at, ?), updated_at = ?
                    WHERE id = ?
                """,
                    (
                        ExecutionState.RUNNING.value,
                        worker_id,
                        ts + lease_seconds,
                        ts,
                        ts,
                        row["id"],
                    ),
                )
                job = store._get_by_id(row["id"])
                job._previous_update = row["updated_at"]
                job._admission_id = admission.lastrowid
                conn.commit()
                return job
            except Exception:
                conn.rollback()
                raise

    def complete(self, job_id: str, *, attempt: int, now: datetime):
        return self._finish(job_id, attempt=attempt, now=now, success=True)

    def fail(self, job_id: str, *, attempt: int, now: datetime):
        """Report a confirmed stopped failure, never an uncertain lease expiry."""
        return self._finish(job_id, attempt=attempt, now=now, success=False)

    def reconcile(self, service):
        """Finish running slots whose exact invocation has a durable outcome."""
        with self._store._lock:
            rows = self._store._conn.execute(
                "SELECT * FROM schedule_jobs WHERE state = ?",
                (ExecutionState.RUNNING.value,),
            ).fetchall()
            jobs = [SqliteExecutionStore._row_to_job(row) for row in rows]
        for job in jobs:
            suffix = f"{job.agent_id}:{job.idempotency_key}:attempt:{job.attempts}"
            key = f"schedule-fn:{suffix}"
            legacy_key = f"fn:{suffix}"
            runs = service.store.list_jobs(
                agent_id=job.agent_id, kind=ExecutionKind.FUNCTION
            )
            run = next(
                (
                    run
                    for run in runs
                    if run.idempotency_key == key
                    or (
                        run.idempotency_key == legacy_key
                        and (run.payload or {}).get("trigger") == "schedule"
                    )
                ),
                None,
            )
            if run is None:
                lookup = getattr(service.store, "schedule_attempt_outcome", None)
                outcome = lookup(key) if lookup else None
                if outcome is not None:
                    from types import SimpleNamespace

                    state, uncertain, finished = outcome
                    run = SimpleNamespace(
                        state=state,
                        finished_at=finished,
                        updated_at=finished,
                        dead_letter_reason=(ABANDONED_REASON if uncertain else None),
                    )
            if run is not None and run.state.is_terminal:
                self._finish_result(
                    service, job, run, run.finished_at or run.updated_at
                )

    def _finish_result(self, service, job, result, finished):
        if getattr(result, "dead_letter_reason", None) == ABANDONED_REASON:
            # Retention cannot prove the worker stopped; never retry uncertainty.
            return
        if result.state == ExecutionState.SUCCEEDED:
            self.complete(job.id, attempt=job.attempts, now=finished)
        elif result.state == ExecutionState.DEAD_LETTER:
            retry = self._retry_declared(service, job)
            self._finish(
                job.id, attempt=job.attempts, now=finished, success=False, retry=retry
            )
        else:
            self._finish(
                job.id, attempt=job.attempts, now=finished, success=False, retry=False
            )

    def dispatch(
        self,
        service,
        worker_id: str,
        *,
        actor_binding,
        now: datetime,
        lease_seconds: float,
        graph_event_filter=None,
    ):
        """Claim one slot and invoke it through the shared admission service.

        An exception leaves the attempt running: its outcome may be uncertain.
        """
        self._refresh_pending_retries(service, now)
        # Deliveries behind an open circuit wait; rejecting them would lose them.
        controls = getattr(service, "controls", None)
        held = controls.open_circuits(now.timestamp()) if controls else ()
        job = self.claim_next(
            worker_id, now=now, lease_seconds=lease_seconds, held=held
        )
        if job is None:
            return None
        graph_event = job.idempotency_key.startswith("function-graph:")
        if callable(actor_binding):
            actor_binding = actor_binding(job.agent_id)
        if graph_event and (
            actor_binding is None
            or not job.payload.get("graph_id")
            or job.payload["graph_id"] != actor_binding.get("graph_id")
        ):
            self._skip(job, now, "binding_changed")
            return None
        if job.attempts > 1:
            policy = self._retry_declared(service, job)
            if not policy or job.attempts > policy.max_attempts:
                self._finish(
                    job.id, attempt=job.attempts, now=now, success=False, retry=False
                )
                return None
            try:
                run_at = _retry_at(policy, job.attempts - 1, job._previous_update)
            except (OverflowError, ValueError, OSError):
                self._finish(
                    job.id, attempt=job.attempts, now=now, success=False, retry=False
                )
                return None
            if run_at > now.timestamp():
                self._defer_retry(job, run_at, now)
                return None
        if actor_binding is None:
            self._finish(
                job.id, attempt=job.attempts, now=now, success=False, retry=False
            )
            return None
        if graph_event:
            if job.payload.get("erased"):
                self._skip(job, now, "erased")
                return None
            entity, newly_refused = self._graph_entity(job, graph_event_filter)
            if newly_refused:
                with self._store._lock:
                    self._store._conn.executemany(
                        "UPDATE graph_batch_members SET refusal_reason = 'trigger_changed' WHERE job_id = ? AND event_id = ?",
                        [(job.id, event_id) for event_id in newly_refused],
                    )
                    self._store._conn.commit()
            if entity is None:
                self._skip(job, now, "trigger_changed")
                return None
            extra = {"entity": entity}
            if "entries" in job.payload:
                extra["correlation_ids"] = [
                    entry["correlation_id"] for entry in job.payload["entries"]
                ]
        else:
            extra = {}
        result = service.invoke(
            job.agent_id,
            {},
            trigger="graph_change" if graph_event else "schedule",
            actor_binding=actor_binding,
            idempotency_key=f"{job.idempotency_key}:attempt:{job.attempts}",
            correlation_id=job.correlation_id,
            chain_depth=job.payload.get("chain_depth", 0),
            **extra,
        )
        self._finish_result(service, job, result, datetime.now(timezone.utc))
        return result

    def _graph_entity(self, job, graph_event_filter):
        """A delivery's entity as the current manifest and schema allow it, with
        the batch members now refused; None when nothing is left to deliver."""
        if graph_event_filter is None or job.payload.get("erased"):
            return None, []
        if "entries" not in job.payload:
            return graph_event_filter(job), []
        from types import SimpleNamespace

        refused = set()
        # A finished delivery's events count again for its replay, so they do
        # for a dry run of it.
        if job.state not in REPLAYABLE_STATES:
            with self._store._lock:
                refused = {
                    row[0]
                    for row in self._store._conn.execute(
                        "SELECT event_id FROM graph_batch_members WHERE job_id = ? AND refusal_reason IS NOT NULL",
                        (job.id,),
                    )
                }
        entries, newly_refused = [], []
        for entry in job.payload["entries"]:
            if entry["event_id"] in refused:
                continue
            payload = {
                **job.payload,
                "entity": entry["entity"],
                "node_types": entry["node_types"],
                "projection": entry.get("projection"),
            }
            filtered = graph_event_filter(
                SimpleNamespace(agent_id=job.agent_id, payload=payload)
            )
            if filtered is None:
                newly_refused.append(entry["event_id"])
            else:
                entries.append(
                    {
                        "event_id": entry["event_id"],
                        "correlation_id": entry["correlation_id"],
                        "entity": filtered,
                    }
                )
        return ({"events": entries} if entries else None), newly_refused

    # -- operator access to graph-change deliveries ------------------------

    def graph_delivery(self, function_id, graph_id, delivery_id):
        """One delivery of the function for the graph, or None."""
        with self._store._lock:
            job = self._store._get_by_id(delivery_id)
        if (
            job is None
            or job.agent_id != function_id
            or not job.idempotency_key.startswith("function-graph:")
            or job.payload.get("graph_id") != graph_id
        ):
            return None
        return job

    def graph_deliveries(self, function_id, graph_id, *, state=None, limit=100):
        """The latest deliveries, without the graph content they captured."""
        with self._store._lock:
            rows = self._store._conn.execute(
                "SELECT * FROM schedule_jobs WHERE agent_id = ? "
                "AND idempotency_key GLOB 'function-graph:*' "
                "AND json_extract(payload, '$.graph_id') = ? "
                "AND (? IS NULL OR state = ?) ORDER BY created_at DESC LIMIT ?",
                (function_id, graph_id, state, state, limit),
            ).fetchall()
        return [delivery_to_dict(SqliteExecutionStore._row_to_job(row)) for row in rows]

    def replay_graph_delivery(self, function_id, graph_id, delivery_id, now):
        """Queue a failed or skipped delivery once more, as a new delivery;
        that delivery and whether this call made it, or None when not found.

        The original stays as it is, and repeating the call returns the same
        replay, so a repeated request cannot repeat side effects.
        """
        job = self.graph_delivery(function_id, graph_id, delivery_id)
        if job is None:
            return None
        if job.state not in REPLAYABLE_STATES:
            raise ValueError("Only a failed or skipped delivery can be replayed")
        if job.payload.get("erased"):
            raise ValueError("The delivery's captured content was erased")
        replay = ExecutionJob(
            agent_id=function_id,
            kind=ExecutionKind.SCHEDULED,
            idempotency_key=f"{job.idempotency_key}:replay",
            correlation_id=job.correlation_id,
            run_at=now,
            payload={
                **job.payload,
                "replay_of": job.id,
                # A replay of a replay keeps the first capture time.
                "captured_at": job.payload.get(
                    "captured_at", job.created_at.timestamp()
                ),
            },
        )
        with self._store._lock:
            queued = self._store.enqueue(replay)
            # As with a held delivery, the rate limit delays a replay and never
            # skips it.
            self._store._conn.execute(
                "INSERT OR IGNORE INTO schedule_held VALUES (?)", (queued.id,)
            )
            self._store._conn.commit()
        return queued, queued.id == replay.id

    def captured_entity(self, job, graph_event_filter):
        return self._graph_entity(job, graph_event_filter)[0]

    def _defer_retry(self, job, run_at, now):
        with self._store._lock:
            conn = self._store._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                updated = conn.execute(
                    "UPDATE schedule_jobs SET state = ?, attempts = attempts - 1, "
                    "run_at = ?, updated_at = ?, lease_owner = NULL, lease_expiry = NULL "
                    "WHERE id = ? AND state = ? AND attempts = ? AND lease_owner = ?",
                    (
                        ExecutionState.PENDING.value,
                        run_at,
                        job._previous_update,
                        job.id,
                        ExecutionState.RUNNING.value,
                        job.attempts,
                        job.lease_owner,
                    ),
                )
                if updated.rowcount:
                    conn.execute(
                        "DELETE FROM schedule_rate WHERE rowid = ? AND function_id = ? AND admitted_at = ?",
                        (job._admission_id, job.agent_id, now.timestamp()),
                    )
                    conn.execute(
                        "DELETE FROM schedule_rate_held WHERE rowid = "
                        "(SELECT h.rowid FROM schedule_rate_held AS h "
                        "JOIN schedule_held AS s ON s.job_id = ? "
                        "WHERE h.function_id = ? AND h.admitted_at = ? LIMIT 1)",
                        (job.id, job.agent_id, now.timestamp()),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def _skip(self, job, now, reason):
        with self._store._lock:
            self._store._conn.execute(
                "UPDATE schedule_jobs SET state = ?, dead_letter_reason = ?, "
                "lease_owner = NULL, lease_expiry = NULL, updated_at = ?, finished_at = ? "
                "WHERE id = ? AND state = ? AND attempts = ?",
                (
                    ExecutionState.CANCELLED.value,
                    reason,
                    now.timestamp(),
                    now.timestamp(),
                    job.id,
                    ExecutionState.RUNNING.value,
                    job.attempts,
                ),
            )
            self._store._conn.commit()

    @staticmethod
    def _read_retry_policy(service, job):
        from backend.functions.invocation import load_manifest

        try:
            manifest, _ = load_manifest(service.root, job.agent_id)
        except Exception:
            return None
        try:
            declared = manifest.get("retry")
            if (
                not isinstance(declared, dict)
                or set(declared)
                != {"max_attempts", "base_seconds", "factor", "max_seconds"}
                or any(type(value) not in (int, float) for value in declared.values())
            ):
                return None
            policy = RetryPolicy(**declared)
            if not _valid_retry_policy(policy):
                return None
            return policy
        except (OSError, ValueError, TypeError, OverflowError):
            return None

    def _retry_declared(self, service, job):
        policy = self._read_retry_policy(service, job)
        if policy is not None:
            with self._store._lock:
                conn = self._store._conn
                # The payload is rewritten whole, so no other process (an
                # erasure) may change it between this read and that write.
                conn.execute("BEGIN IMMEDIATE")
                try:
                    current = self._store._get_by_id(job.id)
                    if (
                        current is None
                        or current.state != ExecutionState.RUNNING
                        or current.attempts != job.attempts
                    ):
                        conn.commit()
                        return None
                    current.payload["retry_policy"] = policy.to_dict()
                    conn.execute(
                        "UPDATE schedule_jobs SET payload = ? WHERE id = ?",
                        (json.dumps(current.payload), job.id),
                    )
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
        return policy

    def _refresh_pending_retries(self, service, now):
        store = self._store
        with store._lock:
            conn = store._conn
            ids = conn.execute(
                "SELECT id FROM schedule_jobs WHERE state = ? AND attempts > 0",
                (ExecutionState.PENDING.value,),
            ).fetchall()
            for item in ids:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    row = conn.execute(
                        "SELECT * FROM schedule_jobs WHERE id = ? AND state = ? AND attempts > 0",
                        (item["id"], ExecutionState.PENDING.value),
                    ).fetchone()
                    if row is None:
                        conn.commit()
                        continue
                    job = SqliteExecutionStore._row_to_job(row)
                    policy = self._read_retry_policy(service, job)
                    try:
                        run_at = (
                            _retry_at(policy, job.attempts, job.updated_at.timestamp())
                            if policy
                            else None
                        )
                    except (OverflowError, ValueError, OSError):
                        run_at = None
                    if policy is not None:
                        job.payload["retry_policy"] = policy.to_dict()
                    if (
                        policy is None
                        or run_at is None
                        or job.attempts >= policy.max_attempts
                    ):
                        conn.execute(
                            "UPDATE schedule_jobs SET state = ?, payload = ?, dead_letter_reason = ?, finished_at = ? WHERE id = ?",
                            (
                                ExecutionState.DEAD_LETTER.value,
                                json.dumps(job.payload),
                                "attempts exhausted",
                                now.timestamp(),
                                job.id,
                            ),
                        )
                    else:
                        conn.execute(
                            "UPDATE schedule_jobs SET payload = ?, run_at = ? WHERE id = ?",
                            (json.dumps(job.payload), run_at, job.id),
                        )
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise

    def _finish(
        self,
        job_id: str,
        *,
        attempt: int,
        now: datetime,
        success: bool,
        retry: bool = True,
    ):
        if type(attempt) is not int or attempt < 1:
            raise ValueError("Attempt must be a positive integer")
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise ValueError("Completion time must be timezone-aware")
        store = self._store
        ts = now.timestamp()
        with store._lock:
            conn = store._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                job = store._get_by_id(job_id)
                if (
                    job is None
                    or job.kind != ExecutionKind.SCHEDULED
                    or not job.idempotency_key.startswith(
                        ("function-schedule:", "function-graph:")
                    )
                ):
                    raise JobNotFoundError(job_id)
                if job.state != ExecutionState.RUNNING or job.attempts != attempt:
                    conn.commit()
                    return job
                # Old ledger rows have no declared retry and therefore fail closed.
                try:
                    policy = (
                        RetryPolicy.from_dict(job.payload["retry_policy"])
                        if "retry_policy" in job.payload
                        else RetryPolicy(max_attempts=1)
                    )
                    if not _valid_retry_policy(policy):
                        raise ValueError("Invalid retry policy")
                except (ValueError, TypeError, OverflowError):
                    policy = None
                if success:
                    state, run_at, reason = (
                        ExecutionState.SUCCEEDED,
                        job.run_at.timestamp(),
                        None,
                    )
                elif policy is None:
                    state, run_at, reason = (
                        ExecutionState.DEAD_LETTER,
                        job.run_at.timestamp(),
                        "invalid retry policy",
                    )
                elif not retry or job.attempts >= policy.max_attempts:
                    state, run_at, reason = (
                        ExecutionState.DEAD_LETTER,
                        job.run_at.timestamp(),
                        "attempts exhausted",
                    )
                else:
                    try:
                        run_at = _retry_at(policy, job.attempts, ts)
                        state, reason = ExecutionState.PENDING, None
                    except (OverflowError, ValueError, OSError):
                        state, run_at, reason = (
                            ExecutionState.DEAD_LETTER,
                            job.run_at.timestamp(),
                            "invalid retry policy",
                        )
                conn.execute(
                    """
                    UPDATE schedule_jobs SET state = ?, run_at = ?,
                        last_error = ?, dead_letter_reason = ?, lease_owner = NULL,
                        lease_expiry = NULL, updated_at = ?, finished_at = ?
                    WHERE id = ?
                """,
                    (
                        state.value,
                        run_at,
                        None if success else "attempt failed",
                        reason,
                        ts,
                        ts if state.is_terminal else None,
                        job_id,
                    ),
                )
                result = store._get_by_id(job_id)
                conn.commit()
                return result
            except Exception:
                conn.rollback()
                raise
