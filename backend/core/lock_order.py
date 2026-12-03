"""Ordered in-process locks and the instrumentation that checks their order.

docs/design/session-template-postgres-store-locking.md, "Lock order": every
path takes ``SessionStore._lock`` (1), the session store lock (2), then the
graph's ``node_lifecycle_lock`` and write lock (3), before any pooled
connection; the shape library's lock (9) only after the advisory keys its
path takes, or holding nothing. The locks are ``OrderedRLock``s, which behave
as ``threading.RLock`` and report to a ``Recorder`` while one is installed
(tests only). With none installed the cost is one global read per first
acquisition.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Callable, Iterator, List, Optional, Set

SESSION_STORE = 1
STORE = 2
LIFECYCLE = 3
WRITE = 4  # lock 3's second half: the graph write lock, after the lifecycle lock
LIBRARY = 9

_ORDERED = (SESSION_STORE, STORE, LIFECYCLE, WRITE)


class OrderedRLock:
    """A reentrant lock with a place in the lock order."""

    def __init__(self, level: int, name: str) -> None:
        self.level = level
        self.name = name
        self._lock = threading.RLock()
        self._owner: Optional[int] = None
        self._count = 0
        # Called on the releasing thread once its last hold is released.
        self.on_released: Optional[Callable[[], None]] = None

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        me = threading.get_ident()
        if self._owner == me:
            self._lock.acquire()
            self._count += 1
            return True
        recorder = _recorder
        if recorder is not None:
            recorder.waiting(self)
        if not self._lock.acquire(blocking, timeout):
            return False
        self._owner = me
        self._count = 1
        if recorder is not None:
            recorder.acquired(self)
        return True

    def release(self) -> None:
        if self._owner != threading.get_ident():
            raise RuntimeError("cannot release un-acquired lock")
        self._count -= 1
        if self._count:
            self._lock.release()
            return
        self._owner = None
        recorder = _recorder
        if recorder is not None:
            recorder.released(self)
        self._lock.release()
        if self.on_released is not None:
            self.on_released()

    __enter__ = acquire

    def __exit__(self, *exc) -> None:
        self.release()

    def held_by_me(self) -> bool:
        return self._owner == threading.get_ident()

    # threading.RLock's name, which callers of the locks this replaces use.
    _is_owned = held_by_me


class _ThreadState:
    def __init__(self) -> None:
        self.held: List[OrderedRLock] = []
        self.connections = 0
        self.keys: Set[str] = set()
        self.open_kinds: List[str] = []


class Recorder:
    """Collects every breach of the lock order; ``violations`` lists them."""

    def __init__(self) -> None:
        self.violations: List[str] = []
        self._local = threading.local()
        self._lock = threading.Lock()

    def _state(self) -> _ThreadState:
        state = getattr(self._local, "state", None)
        if state is None:
            state = self._local.state = _ThreadState()
        return state

    def _breach(self, what: str) -> None:
        with self._lock:
            self.violations.append(f"{threading.current_thread().name}: {what}")

    def _holds(self, state: _ThreadState, level: int) -> bool:
        return any(lock.level == level for lock in state.held)

    def waiting(self, lock: OrderedRLock) -> None:
        state = self._state()
        if lock.level in _ORDERED and state.connections:
            self._breach(f"waited on {lock.name} holding a connection")
        if lock.level == SESSION_STORE and self._holds(state, STORE):
            self._breach(f"took {lock.name} holding the store lock")
        if lock.level in (SESSION_STORE, STORE) and (
            self._holds(state, LIFECYCLE) or self._holds(state, WRITE)
        ):
            self._breach(f"took {lock.name} holding the graph locks")
        if lock.level == LIFECYCLE and self._holds(state, WRITE):
            self._breach(f"took {lock.name} holding the write lock")
        if lock.level == LIBRARY:
            holds_nothing = (
                not state.connections
                and not state.keys
                and not any(held.level in _ORDERED for held in state.held)
            )
            keyed = "session" in state.keys and (
                "template" not in state.open_kinds or "template" in state.keys
            )
            if not (holds_nothing or keyed):
                self._breach(f"took {lock.name} without its advisory keys")

    def acquired(self, lock: OrderedRLock) -> None:
        self._state().held.append(lock)

    def released(self, lock: OrderedRLock) -> None:
        held = self._state().held
        if lock in held:
            held.remove(lock)

    def checkout(self) -> None:
        state = self._state()
        if state.connections and self._holds(state, STORE):
            self._breach("the store-lock holder checked out a second connection")
        state.connections += 1

    def checkin(self) -> None:
        state = self._state()
        state.connections = max(0, state.connections - 1)

    def keys_taken(self, keys: Set[str]) -> None:
        self._state().keys = set(keys)

    def kinds_open(self, kinds: List[str]) -> None:
        self._state().open_kinds = list(kinds)

    def worker_wait(self) -> None:
        if self._state().connections:
            self._breach("waited on the I/O worker holding a connection")

    def note(self, what: str) -> None:
        self._breach(what)


_recorder: Optional[Recorder] = None


def recorder() -> Optional[Recorder]:
    return _recorder


@contextmanager
def recording() -> Iterator[Recorder]:
    """Install a recorder for the block (tests)."""
    global _recorder
    previous, _recorder = _recorder, Recorder()
    try:
        yield _recorder
    finally:
        _recorder = previous
