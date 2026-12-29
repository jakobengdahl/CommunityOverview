"""Durable operator controls over user functions: kill switch, circuit, audit.

The controls are host state, not manifest state: a function cannot read or
change them, and they hold across restarts (docs/USER_FUNCTION_CONTRACT.md §11.1).
"""

import argparse
import json
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from backend.core.actor_attribution import preflight_sqlite, validate_erasure

# A manual run is an operator's way to test a failing function, so it neither
# counts towards a circuit nor is held by one.
AUTOMATIC_TRIGGERS = frozenset({"webhook", "schedule", "graph_change"})
DEFAULT_FAILURE_THRESHOLD = 5
DEFAULT_COOLDOWN_SECONDS = 300
MAX_REASON_CHARS = 500
MAX_EVENTS_PER_ACTION = 50
_SCHEMA_VERSION = 1


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


class FunctionControls:
    """One private SQLite file, shared by the admission service and scheduler."""

    def __init__(
        self,
        path,
        *,
        failure_threshold=DEFAULT_FAILURE_THRESHOLD,
        cooldown_seconds=DEFAULT_COOLDOWN_SECONDS,
    ):
        if type(failure_threshold) is not int or failure_threshold < 0:
            raise ValueError("Invalid circuit failure threshold")
        if type(cooldown_seconds) is not int or cooldown_seconds < 1:
            raise ValueError("Invalid circuit cooldown")
        # 0 turns the circuit breaker off.
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        with self._lock, self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS function_disabled "
                "(function_id TEXT PRIMARY KEY, reason TEXT NOT NULL, since REAL NOT NULL)"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS function_circuit (function_id TEXT NOT NULL, "
                "trigger TEXT NOT NULL, failures INTEGER NOT NULL, open_until REAL, "
                "PRIMARY KEY (function_id, trigger))"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS function_control_events "
                "(id INTEGER PRIMARY KEY AUTOINCREMENT, function_id TEXT NOT NULL, "
                "action TEXT NOT NULL, run_id TEXT, reason TEXT NOT NULL, "
                "actor_id TEXT, at REAL NOT NULL)"
            )
            self._db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    @staticmethod
    def preflight(path):
        """Erasure preflight: False if absent, raise unless a writable current store."""
        return preflight_sqlite(path, "function_control_events", _SCHEMA_VERSION)

    def close(self):
        with self._lock:
            self._db.close()

    # -- kill switch -------------------------------------------------------

    def disabled(self, function_id):
        with self._lock:
            return (
                self._db.execute(
                    "SELECT 1 FROM function_disabled WHERE function_id = ?",
                    (function_id,),
                ).fetchone()
                is not None
            )

    def set_disabled(self, function_id, disabled, *, reason="", actor_id=None):
        with self._lock, self._db:
            if disabled:
                self._db.execute(
                    "INSERT INTO function_disabled VALUES (?, ?, ?) "
                    "ON CONFLICT(function_id) DO UPDATE SET reason = excluded.reason",
                    (function_id, reason[:MAX_REASON_CHARS], time.time()),
                )
            else:
                self._db.execute(
                    "DELETE FROM function_disabled WHERE function_id = ?",
                    (function_id,),
                )
            self._event(
                function_id, "disable" if disabled else "enable", reason, actor_id
            )

    # -- circuit breaker ---------------------------------------------------

    def record_outcome(self, function_id, trigger, succeeded):
        """Count a finished automatic run; enough failures in a row open the circuit."""
        if trigger not in AUTOMATIC_TRIGGERS or not self.failure_threshold:
            return
        with self._lock, self._db:
            if succeeded:
                self._db.execute(
                    "DELETE FROM function_circuit WHERE function_id = ? AND trigger = ?",
                    (function_id, trigger),
                )
                return
            self._db.execute(
                "INSERT INTO function_circuit VALUES (?, ?, 1, NULL) "
                "ON CONFLICT(function_id, trigger) DO UPDATE SET failures = failures + 1",
                (function_id, trigger),
            )
            # Failures keep counting while open or on trial, so one failed
            # trial run after the cooldown opens the circuit again.
            self._db.execute(
                "UPDATE function_circuit SET open_until = ? "
                "WHERE function_id = ? AND trigger = ? AND failures >= ?",
                (
                    time.time() + self.cooldown_seconds,
                    function_id,
                    trigger,
                    self.failure_threshold,
                ),
            )

    def open_circuits(self, now=None):
        """The (function id, trigger) pairs whose automatic runs are held."""
        if not self.failure_threshold:
            return set()
        with self._lock:
            return set(
                self._db.execute(
                    "SELECT function_id, trigger FROM function_circuit WHERE open_until > ?",
                    (time.time() if now is None else now,),
                )
            )

    def reset_circuit(self, function_id, *, reason="", actor_id=None):
        with self._lock, self._db:
            self._db.execute(
                "DELETE FROM function_circuit WHERE function_id = ?", (function_id,)
            )
            self._event(function_id, "reset_circuit", reason, actor_id)

    # -- audit -------------------------------------------------------------

    def record_cancel(self, function_id, run_id, *, reason="", actor_id=None):
        with self._lock, self._db:
            self._event(function_id, "cancel", reason, actor_id, run_id)

    def record_replay(self, function_id, delivery_id, *, actor_id=None):
        with self._lock, self._db:
            self._event(function_id, "replay", "", actor_id, delivery_id)

    def _event(self, function_id, action, reason, actor_id, run_id=None):
        self._db.execute(
            "INSERT INTO function_control_events "
            "(function_id, action, run_id, reason, actor_id, at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                function_id,
                action,
                run_id,
                reason[:MAX_REASON_CHARS],
                actor_id,
                time.time(),
            ),
        )
        self._db.execute(
            # Per action: invokers cancelling their own runs must not push an
            # administrator's actions out.
            "DELETE FROM function_control_events WHERE function_id = ? AND action = ? "
            "AND id NOT IN (SELECT id FROM function_control_events "
            "WHERE function_id = ? AND action = ? ORDER BY id DESC LIMIT ?)",
            (function_id, action, function_id, action, MAX_EVENTS_PER_ACTION),
        )

    def describe(self, function_id):
        now = time.time()
        with self._lock:
            disabled = self._db.execute(
                "SELECT reason, since FROM function_disabled WHERE function_id = ?",
                (function_id,),
            ).fetchone()
            circuits = self._db.execute(
                "SELECT trigger, failures, open_until FROM function_circuit "
                "WHERE function_id = ? ORDER BY trigger",
                (function_id,),
            ).fetchall()
            events = self._db.execute(
                "SELECT action, run_id, reason, actor_id, at FROM function_control_events "
                "WHERE function_id = ? ORDER BY id DESC",
                (function_id,),
            ).fetchall()
        return {
            "function_id": function_id,
            "disabled": disabled is not None,
            "disabled_reason": disabled[0] if disabled else None,
            "disabled_since": _iso(disabled[1]) if disabled else None,
            "circuits": [
                {
                    "trigger": trigger,
                    "consecutive_failures": failures,
                    "open": bool(
                        self.failure_threshold and open_until and open_until > now
                    ),
                    "open_until": _iso(open_until) if open_until else None,
                }
                for trigger, failures, open_until in circuits
            ],
            "events": [
                {
                    "action": action,
                    "run_id": run_id,
                    "reason": reason,
                    "actor_id": actor_id,
                    "at": _iso(at),
                }
                for action, run_id, reason, actor_id, at in events
            ],
        }

    def erase_actor(self, actor_id, replacement_token):
        validate_erasure(actor_id, replacement_token)
        with self._lock, self._db:
            return self._db.execute(
                "UPDATE function_control_events SET actor_id = ? WHERE actor_id = ?",
                (replacement_token, actor_id),
            ).rowcount


def main(argv=None):
    """Operator CLI on the host; the running application sees changes at once."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("action", choices=("status", "disable", "enable", "reset"))
    parser.add_argument("function_id")
    parser.add_argument("--db", required=True, help="Function controls database")
    parser.add_argument("--reason", default="")
    args = parser.parse_args(argv)
    # The constructor would create its tables in whatever file it is given.
    try:
        found = FunctionControls.preflight(args.db)
    except (OSError, ValueError, sqlite3.Error):
        found = False
    if not found:
        parser.error("no function controls database at --db")
    controls = FunctionControls(args.db)
    try:
        if args.action == "reset":
            controls.reset_circuit(args.function_id, reason=args.reason)
        elif args.action != "status":
            controls.set_disabled(
                args.function_id, args.action == "disable", reason=args.reason
            )
        sys.stdout.write(
            json.dumps(controls.describe(args.function_id), indent=2) + "\n"
        )
    finally:
        controls.close()


if __name__ == "__main__":
    main()
