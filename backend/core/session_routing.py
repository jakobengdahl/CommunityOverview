"""Where a collaboration session's operations run: the owner-routing seam.

Every session-scoped write and every read of in-process session state goes
through ``SessionManager.route`` / ``route_async``, which hand the installed
router a ``SessionCall``: a data-only descriptor (operation name, plain
JSON-serializable arguments, and the opaque caller) - and a ``local``
callable that executes it here. The default ``LocalSessionRouter`` runs
``local`` and nothing else, so a single instance behaves exactly as without
the seam. An embedder that runs several instances, one owning each session,
installs a router that either runs ``local`` or sends the descriptor to the
owner, which runs it with ``SessionManager.execute`` / ``execute_async`` -
the same path ``local`` takes - and returns the owner's result.

A descriptor holds no request-local callable. A check the request needs
(may this caller stage, change appearance, inherit the source's access?) is
a flag in the arguments, and the executing side re-derives it through the
manager's ``SessionAccess`` from the request context bound where it runs:
the request's own on the local path, the one the embedder binds from
``SessionCall.caller`` on the owner. A direct caller may still pass such a
check as a callable: the descriptor then carries the flag, and the callable
is used only when the call executes in the context that made it
(``local_callback``); elsewhere the flag's ``SessionAccess`` check runs.

The router decides once per session and operation: a routed call for a
session made while a call for the same session runs locally on the same
manager is part of that operation and runs locally without asking again; one
for another session, or through another manager, is asked. ``caller_context`` binds an opaque value - what the embedder needs to
forward a call on the caller's behalf - which core never reads and hands to
the router as ``SessionCall.caller``.

``fencing_epoch`` binds the ownership epoch under which this instance runs a
session's operations. A router that elects one owner per session binds it
around ``local`` (or ``execute`` on the owner); every persistence write and
transactional side effect for that session made inside carries it, and the
persistence backend may reject a write whose epoch a newer owner superseded
(``SessionEpochRejected``). For a call that creates a session
(``SessionCall.session_id`` None) the router binds it under None: the new
session's id is generated inside, and its writes carry that epoch; the
router learns the id from the result. Core never reads the epoch; without
one bound, nothing is fenced.

docs/SESSION_WRITE_PATH_INVENTORY.md §9 lists what is routed and what stays
local, and why.
"""

from __future__ import annotations

import functools
import inspect
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Awaitable, Callable, Dict, Iterator, Mapping, Optional
from typing import Protocol

WRITE = "write"
READ = "read"

_caller: ContextVar[Any] = ContextVar("session_caller", default=None)
# (operation registry, session) pairs whose routed call is running locally in
# this context: keyed by the manager's registry, so another manager's call for
# the same session still asks its own router.
_running_locally: ContextVar[frozenset] = ContextVar(
    "sessions_running_locally", default=frozenset()
)
# Callables a direct caller passed to a routed operation, by (operation,
# parameter), for the call executing in the caller's own context.
_local_callbacks: ContextVar[Mapping] = ContextVar(
    "session_local_callbacks", default=MappingProxyType({})
)
# Session id -> the ownership epoch its writes in this context carry.
_epochs: ContextVar[Mapping] = ContextVar(
    "session_epochs", default=MappingProxyType({})
)


@dataclass(frozen=True)
class SessionCall:
    """One routed operation, as data.

    ``operation`` names an entry in the manager's operation registry (a
    ``SessionManager`` method, or a service operation such as ``add_nodes``);
    ``session_id`` is the session it acts in, None for one that creates a
    session. ``arguments`` are its keyword arguments, plain JSON values only,
    so ``SessionCall(**json.loads(json.dumps(dataclasses.asdict(call))))``
    executes as ``call`` does.
    """

    operation: str
    kind: str
    session_id: Optional[str]
    caller: Any = None
    arguments: Mapping[str, Any] = field(default_factory=dict)


class SessionRouter(Protocol):
    def run(self, call: SessionCall, local: Callable[[], Any]) -> Any: ...

    async def run_async(
        self, call: SessionCall, local: Callable[[], Awaitable[Any]]
    ) -> Any: ...


class SessionAccess(Protocol):
    """Request-local checks a routed operation asks for by flag and runs
    where it executes, from the request context bound there. Each raises to
    refuse."""

    def authorize_copy_staging(self, source_session_id: str) -> None: ...

    def assign_copy_access(
        self, source_session_id: str, copy_session_id: str
    ) -> None: ...

    def authorize_appearance(self, session_id: str) -> None: ...

    def authorize_staged_delete(
        self, session_id: str, discard_staged: bool
    ) -> None: ...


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


@contextmanager
def fencing_epoch(session_id: str, epoch: Any) -> Iterator[None]:
    """Carry ``epoch`` on every write for ``session_id`` made inside, also
    from a task or executor thread that copies this context. ``session_id``
    None stands for the session a creating call generates an id for."""
    token = _epochs.set(MappingProxyType({**_epochs.get(), session_id: epoch}))
    try:
        yield
    finally:
        _epochs.reset(token)


def current_epoch(session_id: str) -> Any:
    """The epoch bound for ``session_id``, or None: an unfenced write."""
    return _epochs.get().get(session_id)


@contextmanager
def _executing(operations: Mapping, call: SessionCall) -> Iterator[None]:
    caller = _caller.set(call.caller)
    running = _running_locally.set(
        _running_locally.get() | {(id(operations), call.session_id)}
    )
    try:
        yield
    finally:
        _running_locally.reset(running)
        _caller.reset(caller)


def execute(operations: Mapping[str, Callable[..., Any]], call: SessionCall) -> Any:
    """Run ``call`` here, as its owner."""
    with _executing(operations, call):
        return operations[call.operation](**call.arguments)


async def execute_async(
    operations: Mapping[str, Callable[..., Any]], call: SessionCall
) -> Any:
    with _executing(operations, call):
        return await operations[call.operation](**call.arguments)


def dispatch(
    router: SessionRouter,
    operations: Mapping[str, Callable[..., Any]],
    call: SessionCall,
) -> Any:
    if (id(operations), call.session_id) in _running_locally.get():
        return execute(operations, call)
    return router.run(call, functools.partial(execute, operations, call))


async def dispatch_async(
    router: SessionRouter,
    operations: Mapping[str, Callable[..., Any]],
    call: SessionCall,
) -> Any:
    if (id(operations), call.session_id) in _running_locally.get():
        return await execute_async(operations, call)
    return await router.run_async(
        call, functools.partial(execute_async, operations, call)
    )


def call_arguments(signature: inspect.Signature, *args, **kwargs) -> Dict[str, Any]:
    """A call's arguments by parameter name, without the bound instance."""
    arguments = signature.bind(*args, **kwargs).arguments
    arguments.pop("self", None)
    return dict(arguments)


def local_callback(operation: str, parameter: str) -> Optional[Callable[..., Any]]:
    """The callable passed for ``parameter`` of ``operation``, when the call
    executes in the context that made it; otherwise None."""
    return _local_callbacks.get().get((operation, parameter))


@contextmanager
def _holding(callbacks: Mapping) -> Iterator[None]:
    token = _local_callbacks.set(
        MappingProxyType({**_local_callbacks.get(), **callbacks})
    )
    try:
        yield
    finally:
        _local_callbacks.reset(token)


def routed(
    kind: str,
    *,
    creates: bool = False,
    callbacks: Mapping[str, str] = MappingProxyType({}),
):
    """Route a ``SessionManager`` method through ``self.route``, registered
    under its own name; the session is its ``session_id`` argument, or none
    when ``creates`` is set. ``callbacks`` maps each parameter that may take a
    request-local callable to the flag the descriptor carries instead."""

    def wrap(method):
        name = method.__name__
        signature = inspect.signature(method)

        def call_of(self, args, kwargs):
            arguments = call_arguments(signature, self, *args, **kwargs)
            held = {}
            for parameter, flag in callbacks.items():
                if callable(arguments.get(parameter)):
                    held[(name, parameter)] = arguments.pop(parameter)
                    arguments[flag] = True
            session_id = None if creates else arguments["session_id"]
            return (name, kind, session_id, arguments), held

        if inspect.iscoroutinefunction(method):

            @functools.wraps(method)
            async def call_async(self, *args, **kwargs):
                call, held = call_of(self, args, kwargs)
                with _holding(held):
                    return await self.route_async(*call)

            call_async.session_route = kind
            return call_async

        @functools.wraps(method)
        def call(self, *args, **kwargs):
            call, held = call_of(self, args, kwargs)
            with _holding(held):
                return self.route(*call)

        call.session_route = kind
        return call

    return wrap
