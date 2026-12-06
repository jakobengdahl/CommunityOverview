"""Where a collaboration session's operations run: the owner-routing seam.

Every session-scoped write and every read of in-process session state goes
through ``SessionManager.route`` / ``route_async``, which hand a
``SessionCall`` and a ``local`` callable to the installed router. The default
``LocalSessionRouter`` runs ``local`` and nothing else, so a single instance
behaves exactly as without the seam. An embedder that runs several instances,
one owning each session, installs a router that either runs ``local`` or
forwards the call to the owner and returns the owner's result.

The router decides once per session and operation: a routed call for a
session made while a call for the same session runs locally is part of that
operation and runs locally without asking again; one for another session is
asked. ``caller_context`` binds an opaque value - what the
embedder needs to forward a call on the caller's behalf - which core never
reads and hands to the router as ``SessionCall.caller``.

docs/SESSION_WRITE_PATH_INVENTORY.md §9 lists what is routed and what stays
local, and why.
"""

from __future__ import annotations

import functools
import inspect
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterator, Mapping, Optional, Protocol

WRITE = "write"
READ = "read"

_caller: ContextVar[Any] = ContextVar("session_caller", default=None)
# Sessions whose routed call is running locally in this context.
_running_locally: ContextVar[frozenset] = ContextVar(
    "sessions_running_locally", default=frozenset()
)


@dataclass(frozen=True)
class SessionCall:
    """One routed operation.

    ``operation`` names it (a ``SessionManager`` method, or a service
    operation such as ``graph_write``); ``session_id`` is the session it acts
    in, None for one that creates a session. ``args`` and ``kwargs`` are the
    call's arguments as given; some hold callables, which only the local
    instance can run.
    """

    operation: str
    kind: str
    session_id: Optional[str]
    caller: Any = None
    args: tuple = ()
    kwargs: Mapping[str, Any] = field(default_factory=dict)


class SessionRouter(Protocol):
    def run(self, call: SessionCall, local: Callable[[], Any]) -> Any: ...

    async def run_async(
        self, call: SessionCall, local: Callable[[], Awaitable[Any]]
    ) -> Any: ...


class LocalSessionRouter:
    """Every session is owned here."""

    def run(self, call: SessionCall, local: Callable[[], Any]) -> Any:
        return local()

    async def run_async(
        self, call: SessionCall, local: Callable[[], Awaitable[Any]]
    ) -> Any:
        return await local()


@contextmanager
def caller_context(caller: Any) -> Iterator[None]:
    """Hand ``caller`` to the router for every routed call made inside."""
    token = _caller.set(caller)
    try:
        yield
    finally:
        _caller.reset(token)


def current_caller() -> Any:
    return _caller.get()


def dispatch(
    router: SessionRouter,
    operation: str,
    kind: str,
    session_id: Optional[str],
    local: Callable[[], Any],
    args: tuple = (),
    kwargs: Optional[Mapping[str, Any]] = None,
) -> Any:
    running = _running_locally.get()
    if session_id in running:
        return local()

    def run_local() -> Any:
        token = _running_locally.set(running | {session_id})
        try:
            return local()
        finally:
            _running_locally.reset(token)

    call = SessionCall(operation, kind, session_id, _caller.get(), args, kwargs or {})
    return router.run(call, run_local)


async def dispatch_async(
    router: SessionRouter,
    operation: str,
    kind: str,
    session_id: Optional[str],
    local: Callable[[], Awaitable[Any]],
    args: tuple = (),
    kwargs: Optional[Mapping[str, Any]] = None,
) -> Any:
    running = _running_locally.get()
    if session_id in running:
        return await local()

    async def run_local() -> Any:
        token = _running_locally.set(running | {session_id})
        try:
            return await local()
        finally:
            _running_locally.reset(token)

    call = SessionCall(operation, kind, session_id, _caller.get(), args, kwargs or {})
    return await router.run_async(call, run_local)


def routed(kind: str, *, creates: bool = False):
    """Route a ``SessionManager`` method through ``self.route``.

    The session is the method's first argument (``session_id``), or none
    when ``creates`` is set.
    """

    def wrap(method):
        name = method.__name__

        def session_of(args, kwargs):
            if creates:
                return None
            return args[0] if args else kwargs.get("session_id")

        if inspect.iscoroutinefunction(method):

            @functools.wraps(method)
            async def call_async(self, *args, **kwargs):
                return await self.route_async(
                    name,
                    kind,
                    session_of(args, kwargs),
                    lambda: method(self, *args, **kwargs),
                    args=args,
                    kwargs=kwargs,
                )

            call_async.session_route = kind
            return call_async

        @functools.wraps(method)
        def call(self, *args, **kwargs):
            return self.route(
                name,
                kind,
                session_of(args, kwargs),
                lambda: method(self, *args, **kwargs),
                args=args,
                kwargs=kwargs,
            )

        call.session_route = kind
        return call

    return wrap
