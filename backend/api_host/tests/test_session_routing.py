# covers: backend/core/session_routing.py, backend/core/session_manager.py
"""The owner-routing seam: every session entry point reaches the router."""

import ast
import asyncio
import base64
import contextvars
import io
import json
import threading
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend.api_host import session_stream
from backend.api_host.server import create_app
from backend.core.session_auto_add import SessionAutoAddRegistry
from backend.core import GraphStorage
from backend.core.session_manager import SessionManager, SessionServiceBound
from backend.core.session_store import InMemorySessionPersistenceBackend, SessionStore
from backend.core.session_routing import (
    READ,
    LocalSessionRouter,
    SessionCall,
    caller_context,
    current_caller,
)
from backend.runtime.extensions import RuntimeExtensions
from backend.runtime.session_context import SESSION_ID_HEADER
from backend.service import templates
from backend.service.service import GraphService

REPO = Path(__file__).resolve().parents[3]
CALLER_HEADER = "x-test-caller"

# Public SessionManager methods that are not routed; each is named, with its
# reason, in docs/SESSION_WRITE_PATH_INVENTORY.md §9.
LOCAL_METHODS = set(
    "set_event_loop bind_service route route_async execute execute_async connect disconnect"
    " save_session_view stage_graph_change consume_mcp_rate_budget"
    " check_lookup_rate write_mode_of describe defer_staged_events"
    " publish_staged_events list_sessions library_revision"
    " publish_library_invalidation".split()
)

# Code outside the session core that reaches past SessionManager's routed
# methods into its in-process state, and why that is still routed.
MANAGER_INTERNALS = set(
    "store bus presence claims leases _lock _apply_op_sync _replay_action"
    " _publish_command save_session_view stage_graph_change".split()
)
SESSION_CORE = {
    "backend/core/session_manager.py",
    "backend/core/session_store.py",
    "backend/core/session_routing.py",
}
ALLOWED_INTERNAL_ACCESS = {
    # inside a routed GraphService write
    ("backend/service/service.py", "_write"),
    ("backend/service/service.py", "_discard_staged_changes"),
    ("backend/service/service.py", "_merge_staged_changes"),
    ("backend/service/staging.py", "_commit"),
    # inside the routed insert_template and save_session_view
    ("backend/service/templates.py", "_insert_template"),
    ("backend/service/session_capture.py", "_save_session_view"),
    ("backend/service/templates.py", "persist_restored"),
    # the template store's own locks and ids; the session is read through
    # the routed capture_source
    ("backend/service/templates.py", "capture_template"),
    ("backend/service/templates.py", "save_template"),
    ("backend/service/templates.py", "update_template"),
}


Forwarded = type("Forwarded", (Exception,), {})


class Router:
    """Records each call and checks it survives JSON. ``forward`` reads here and
    refuses writes; ``wire`` runs the received call as its owner would, and
    ``remote`` does so outside this context, as another process does."""

    def __init__(self, mode="local", manager=None):
        self.mode, self.manager, self.calls, self.mismatched = mode, manager, [], []

    def _receive(self, call):
        self.calls.append(call)
        try:
            received = SessionCall(**json.loads(json.dumps(asdict(call))))
        except TypeError:
            received = None
        if received != call:
            self.mismatched.append(call.operation)
        if self.mode == "forward" and call.kind != READ:
            raise Forwarded(call.operation)
        return received

    def run(self, call, local):
        received = self._receive(call)
        if self.mode == "remote":
            return contextvars.Context().run(self.manager.execute, received)
        return self.manager.execute(received) if self.mode == "wire" else local()

    async def run_async(self, call, local):
        received = self._receive(call)
        if self.mode in ("wire", "remote"):
            return await self.manager.execute_async(received)
        return await local()


@pytest.fixture
def routed(test_app: TestClient):
    """An app whose embedder middleware binds the caller header, a session
    made while it was owned here, and then a router that forwards it."""

    class BindCaller:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            headers = dict(scope.get("headers") or [])
            with caller_context(headers.get(CALLER_HEADER.encode(), b"").decode()):
                await self.app(scope, receive, send)

    test_app.app.add_middleware(BindCaller)
    client = TestClient(test_app.app, raise_server_exceptions=False)
    sid = client.post("/api/sessions", json={}).json()["id"]
    created = client.post(
        f"/sessions/{sid}/auto-add-agents", json={"node_types": ["Actor"]}
    )
    assert created.status_code == 200, created.text
    manager = test_app.app.state.session_manager
    router = Router("forward")
    manager.router = router
    return client, manager, router, sid


def _png():
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


S = "/api/sessions/{sid}"
ACTOR = {"nodes": [{"name": "Routed actor", "type": "Actor", "description": "d"}]}
# entry-point class -> (path, POST body, the operation it must reach)
ENTRY_POINTS = {
    "rest": (S + "/ops", {"client_id": "c", "ops": []}, "apply_ops"),
    "mcp": (
        "/execute_tool",
        {"tool_name": "get_visualization_session_state", "arguments": {}},
        "get_session",
    ),
    "stream": (S + "/stream?client_id=c", None, "get_or_create"),
    "undo": (S + "/undo", {"client_id": "c"}, "undo_last_action"),
    "redo": (S + "/redo", {"client_id": "c"}, "redo_last_action"),
    "image_ingest": (
        S + "/annotations/image",
        {"client_id": "c", "x": 1, "y": 2},
        "upsert_image_annotation",
    ),
    "template_insert": (
        S + "/insert-template",
        {"template_id": "1234-5678-0000-0000"},
        "insert_template",
    ),
    "staging": ("/api/nodes", ACTOR, "add_nodes"),
    "adoption": (
        "/api/federation/adopt",
        {"federated_node_id": "x:n"},
        "adopt_federated_node",
    ),
    "staged_merge": (S + "/staged/merge", {"merge_id": "m"}, "merge_staged_changes"),
    "copy": (S + "/copy", {}, "copy_session_async"),
    "save_view": (
        S + "/save-view",
        {"name": "Saved", "expected_revision": 0},
        "save_session_view",
    ),
    # The auto-add reactor: a graph write's node.create pushes to the session.
    "timer": ("/api/nodes", ACTOR, "materialize_command"),
    "import": ("/api/import/merge", None, "materialize_command"),
}


def _send(client, sid, entry, tag=""):
    """One request of ``entry``'s class acting in ``sid``; ``tag`` keeps the
    graph entities it creates apart from another run's."""
    path, body, _operation = ENTRY_POINTS[entry]
    path = path.replace("{sid}", sid)
    headers = {CALLER_HEADER: "caller-a"}
    if entry in ("staging", "adoption"):
        headers[SESSION_ID_HEADER] = sid
    if entry in ("staging", "timer"):
        body = {"nodes": [{**ACTOR["nodes"][0], "name": "Routed actor" + tag}]}
    if entry == "mcp":
        body = {**body, "arguments": {"session_id": sid}}
    if entry == "save_view":
        current = client.get(f"/api/sessions/{sid}", headers=headers).json()
        body = {**body, "expected_revision": current["seq"]}
    if entry == "image_ingest":
        body = {**body, "image_data": _png()}
    if entry == "import":
        doc = {"nodes": [{"id": "imp-1" + tag, "name": "Imported", "type": "Actor"}]}
        body = {"document": doc, "policy": {"default": "overwrite"}}
        preview = client.post("/api/import/merge/preview", json=body).json()
        body = {**body, "plan_digest": preview["plan_digest"]}
    if entry == "stream":
        return client.get(path, headers=headers), body
    return client.post(path, json=body, headers=headers), body


@pytest.mark.parametrize("entry", sorted(ENTRY_POINTS))
def test_every_entry_point_class_reaches_the_router_before_changing_the_session(
    routed, entry
):
    client, manager, router, sid = routed
    before = manager.store.get(sid).seq
    operation = ENTRY_POINTS[entry][2]
    _response, body = _send(client, sid, entry)

    assert operation in [c.operation for c in router.calls]
    assert {(c.session_id, c.caller) for c in router.calls} == {(sid, "caller-a")}
    assert router.mismatched == []
    assert manager.store.get(sid).seq == before
    if entry in ("staging", "adoption"):
        # The forwarded call carries the write's inputs, so the owner can replay it.
        (call,) = [c for c in router.calls if c.operation == operation]
        field = "nodes" if entry == "staging" else "federated_node_id"
        assert call.arguments[field] == body[field]


@pytest.mark.parametrize("entry", sorted(set(ENTRY_POINTS) - {"stream"}))
def test_every_routed_call_round_trips_as_json_and_executes_as_the_local_call(
    routed, entry
):
    client, manager, _forwarding, sid = routed
    manager.router = LocalSessionRouter()
    other = client.post("/api/sessions", json={}).json()["id"]
    client.post(f"/sessions/{other}/auto-add-agents", json={"node_types": ["Actor"]})
    outcomes = []
    for router, target, tag in (
        (Router(), sid, ""),
        (Router("wire", manager), other, "-wire"),
    ):
        manager.router = router
        before = manager.store.get(target).seq
        response, _body = _send(client, target, entry, tag)
        seq_change = manager.store.get(target).seq - before
        calls = Counter(c.operation for c in router.calls)
        outcomes.append((response.status_code, calls, seq_change))
        assert router.mismatched == []
        if entry in ("copy", "save_view"):
            # The copy is a new session: the router chooses its owner.
            creates = [c for c in router.calls if c.operation == "create_copy"]
            assert [c.session_id for c in creates] == [None]
    assert outcomes[0] == outcomes[1]
    assert ENTRY_POINTS[entry][2] in outcomes[0][1]


def test_default_router_runs_locally_and_passes_the_caller_through():
    class Falsy(Router):
        def __len__(self):  # a falsy router is still the installed one
            return 0

    store = SessionStore(InMemorySessionPersistenceBackend())
    assert type(SessionManager(store).router) is LocalSessionRouter
    router = Falsy()
    manager = SessionManager(store, router=router)
    assert manager.router is router
    with caller_context({"opaque": 1}):
        session, created = manager.get_or_create("1234-5678-0000-0000")
        assert current_caller() == {"opaque": 1}
    assert created and manager.get_session("1234-5678-0000-0000") is session
    # A nested call is asked again only for another session.
    manager.operations["outer"] = lambda session_id, inner: manager.get_session(inner)
    for inner in ("1111-2222-0000-0000", "3333-4444-0000-0000"):
        manager.route(
            "outer",
            READ,
            "1111-2222-0000-0000",
            {"session_id": "1111-2222-0000-0000", "inner": inner},
        )
    assert [(c.operation, c.session_id, c.caller) for c in router.calls] == [
        ("get_or_create", "1234-5678-0000-0000", {"opaque": 1}),
        ("get_session", "1234-5678-0000-0000", None),
        ("outer", "1111-2222-0000-0000", None),
        ("outer", "1111-2222-0000-0000", None),
        ("get_session", "3333-4444-0000-0000", None),
    ]
    # Another manager's call for the same session asks its own router.
    second = Router()
    manager.operations["across"] = lambda session_id: SessionManager(
        store, router=second
    ).get_session(session_id)
    manager.route(
        "across", READ, "1111-2222-0000-0000", {"session_id": "1111-2222-0000-0000"}
    )
    assert [(c.operation, c.session_id) for c in second.calls] == [
        ("get_session", "1111-2222-0000-0000")
    ]


async def _push_behind_batch(owner, here, sid, published, withheld):
    async with owner._lock(sid):
        accepted = here.push_command(
            sid,
            {"tool": "t"},
            lambda: published.append("late"),
            on_withheld=lambda: withheld.append(sid),
        )
        for _ in range(3):
            await asyncio.sleep(0)
        # Followed, not run: the owner has not published it yet.
        assert published == [sid] and withheld == []
    for _ in range(5):
        await asyncio.sleep(0)
    return accepted


def test_presence_push_continuation_and_passed_checks_follow_the_owner():
    owner = SessionManager(SessionStore(InMemorySessionPersistenceBackend()))
    router = Router("remote", owner)
    here = SessionManager(
        SessionStore(InMemorySessionPersistenceBackend()), router=router
    )
    sid = owner.get_or_create("1234-5678-0000-0000")[0].id
    subscription, member = here.connect(sid, "c", "Ann")
    assert owner.roster(sid) == [member] and here.presence.roster(sid) == []
    published, withheld = [], []
    assert here.push_command(sid, {"tool": "t"}, lambda: published.append(sid))
    assert published == [sid]
    # Queued on the owner behind a batch: the continuation follows its publish.
    assert asyncio.run(_push_behind_batch(owner, here, sid, published, withheld))
    assert published == [sid, "late"] and withheld == [] and not owner._push_follows
    here.disconnect(sid, "c", subscription)
    assert owner.roster(sid) == []
    # A passed check is not sent; the owner re-derives it, and has none here.
    with pytest.raises(RuntimeError):
        here.copy_session(sid, None, lambda: None)
    assert router.calls[-1].arguments == {
        "session_id": sid,
        "name": None,
        "authorize": True,
    }
    assert [c.operation for c in router.calls] == [
        "join_presence",
        "push_command",
        "push_command",
        "push_published",
        "leave_presence",
        "copy_session",
    ]
    assert router.mismatched == []


@pytest.mark.parametrize("installed", [True, False])
def test_only_this_instances_own_auto_add_registry_is_pruned_here(
    app_config, monkeypatch, installed
):
    registry = SessionAutoAddRegistry()
    extensions = RuntimeExtensions(auto_add_registry=registry if installed else None)
    app = create_app(app_config, runtime_extensions=extensions)
    registry = app.state.auto_add_registry
    client = TestClient(app)
    sid = client.post("/api/sessions", json={}).json()["id"]
    client.post(f"/sessions/{sid}/auto-add-agents", json={"node_types": ["Actor"]})
    assert [rule.node_types for rule in registry.list_rules(sid)] == [["Actor"]]
    # A rule for a session live only on another instance, then one cleanup.
    registry.add_rule("9999-0000-0000-0000", ["Actor"])
    cycled, sleeps = threading.Event(), []

    class OneCycle:
        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def sleep(self, seconds):
            sleeps.append(seconds)
            if len(sleeps) > 1:
                cycled.set()
                await asyncio.sleep(3600)

    monkeypatch.setattr(session_stream, "asyncio", OneCycle())
    with TestClient(app):
        assert cycled.wait(5)
    assert registry.session_count == (2 if installed else 1)


def test_a_bound_manager_refuses_a_second_service_and_keeps_its_registry(tmp_path):
    manager = SessionManager(SessionStore(InMemorySessionPersistenceBackend()))
    first = GraphService(GraphStorage(str(tmp_path / "a.json")))
    first.attach_sessions(manager)
    operations, checks = dict(manager.operations), manager.access
    second = GraphService(GraphStorage(str(tmp_path / "b.json")))

    with pytest.raises(SessionServiceBound):
        second.attach_sessions(manager)
    first.attach_sessions(manager)

    assert manager.operations == operations and manager.access is checks
    assert manager.bound_service is first
    assert second.session_gate.session_manager is None


def test_a_malformed_session_id_reaches_no_router_call_and_no_registry_write(routed):
    client, manager, router, _sid = routed
    operations, checks = dict(manager.operations), manager.access
    bad = "not-a-session"
    service = client.app.state.graph_service

    inserted = templates.insert_template(service, manager, bad, "1234-5678-0000-0000")
    responses = [
        client.post(f"/api/sessions/{bad}/insert-template", json={"template_id": "1"}),
        client.post(f"/api/sessions/{bad}/staged/merge", json={"merge_id": "m"}),
        client.post(f"/api/sessions/{bad}/staged/discard", json={}),
    ]

    assert inserted["error"] == "invalid_request"
    assert [r.status_code for r in responses] == [400, 400, 400]
    assert router.calls == []
    assert manager.operations == operations and manager.access is checks


def test_every_public_session_manager_method_is_routed_or_documented_local():
    public = {
        name
        for name, value in vars(SessionManager).items()
        if not name.startswith("_") and callable(value)
    }
    routed = {
        n for n in public if getattr(vars(SessionManager)[n], "session_route", None)
    }
    assert public - routed == LOCAL_METHODS
    doc = (REPO / "docs/SESSION_WRITE_PATH_INVENTORY.md").read_text()
    section = doc[doc.index("## 9.") :]
    assert [n for n in sorted(LOCAL_METHODS) if f"`{n}`" not in section] == []


def test_no_code_outside_the_session_core_bypasses_the_routed_methods():
    found = set()
    for path in sorted((REPO / "backend").rglob("*.py")):
        rel = path.relative_to(REPO).as_posix()
        if "/tests/" in rel or rel in SESSION_CORE:
            continue
        tree = ast.parse(path.read_text())
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(func):
                if (
                    isinstance(node, ast.Attribute)
                    and node.attr in MANAGER_INTERNALS
                    and "manager" in ast.unparse(node.value).lower()
                ):
                    found.add((rel, func.name))
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "erase_actor"
                ):
                    found.add((rel, "erase_actor"))
    # Actor erasure runs only as the offline operator command (§9.2).
    assert found == ALLOWED_INTERNAL_ACCESS | {
        ("backend/service/actor_erasure.py", "erase_actor")
    }
