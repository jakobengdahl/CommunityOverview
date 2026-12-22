# covers: backend/service/mcp_tools.py
"""
Tests for the MCP visualization-layout tools (``get_visualization_layout`` and
``apply_visualization_layout``) registered in ``backend/service/mcp_tools.py``.

These tools let an external AI agent read node geometry from a shared
visualization session and move nodes back into it. They are thin wrappers over
``SessionManager.apply_layout`` / ``get_session``; the op semantics themselves
are covered in ``backend/core/tests/test_session_manager.py``.
"""

import asyncio
import os
import re
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from backend.core import GraphStorage, Node
from backend.core.session_manager import SessionManager
from backend.core.session_registry import SessionRegistry
from backend.core.session_store import (
    InMemorySessionPersistenceBackend,
    SessionStore,
)
from backend.runtime.authorization import AUTHORIZATION_MODE_ENV, GRAPH_ACTION_MUTATE
from backend.service import GraphService, register_mcp_tools
from backend.service.mcp_tools import _INVALID_SESSION_ID_ERROR
from backend.service.tests.test_authorization import (
    ActionScopedNarrowingHook,
    FixedNarrowingHook,
)
from backend.service.tests.test_mcp_auto_add_tools import DenyAllRecordingHook


@pytest.fixture
def layout_tools(tmp_path):
    """tools_map wired to an in-memory shared-session manager, plus that manager."""
    storage = GraphStorage(json_path=os.path.join(tmp_path, "g.json"))
    service = GraphService(storage)
    manager = SessionManager(SessionStore(InMemorySessionPersistenceBackend()))

    mock_mcp = Mock()
    mock_mcp.tool = MagicMock(return_value=lambda f: f)
    tools_map = register_mcp_tools(mock_mcp, service, session_manager=manager)
    return tools_map, manager


@pytest.fixture
def authz_tools(tmp_path):
    """tools_map wired with both a session registry and a manager.

    ``get_visualization_session_state`` reads through the registry while the two
    geometry tools read/write through the manager, so the authorization-gating
    tests need both wired to exercise all three.
    """
    storage = GraphStorage(json_path=os.path.join(tmp_path, "g.json"))
    service = GraphService(storage)
    manager = SessionManager(SessionStore(InMemorySessionPersistenceBackend()))
    registry = SessionRegistry()

    mock_mcp = Mock()
    mock_mcp.tool = MagicMock(return_value=lambda f: f)
    tools_map = register_mcp_tools(
        mock_mcp, service, session_registry=registry, session_manager=manager
    )
    return tools_map, manager, registry


def _session_with_nodes(manager, node_ids):
    session = manager.create_session()
    manager.store.apply_state_op(session, {"op": "nodes_added", "node_ids": node_ids})
    manager.store.persist(session)
    return session


class TestGetVisualizationLayout:
    def test_returns_positions_and_revision(self, layout_tools):
        tools_map, manager = layout_tools
        session = _session_with_nodes(manager, ["a", "b"])
        manager.apply_layout(session.id, "mcp-agent", positions={"a": {"x": 5, "y": 6}})

        result = tools_map["get_visualization_layout"](session_id=session.id)

        assert result["session_id"] == session.id
        assert result["revision"] == session.seq
        assert result["node_count"] == 2
        by_id = {n["id"]: n for n in result["nodes"]}
        assert by_id["a"]["x"] == 5.0 and by_id["a"]["y"] == 6.0
        # A node with no recorded position reports null coordinates.
        assert by_id["b"]["x"] is None and by_id["b"]["y"] is None
        assert "assumed_node_size" in result

    def test_reports_hidden_state(self, layout_tools):
        tools_map, manager = layout_tools
        session = _session_with_nodes(manager, ["a", "b"])
        manager.store.apply_state_op(session, {"op": "nodes_hidden", "node_ids": ["b"]})

        result = tools_map["get_visualization_layout"](session_id=session.id)
        by_id = {n["id"]: n for n in result["nodes"]}
        assert by_id["b"]["hidden"] is True
        assert by_id["a"]["hidden"] is False

    def test_reports_node_type_and_status_for_semantic_arrangement(self, layout_tools):
        """An agent must be able to lay out by type/status without parsing ids."""
        tools_map, manager = layout_tools
        real = tools_map["add_nodes"](
            nodes=[
                {
                    "id": "alpha",
                    "type": "Initiative",
                    "name": "Alpha",
                    "metadata": {"status": "in_progress"},
                },
                {"id": "beta", "type": "Actor", "name": "Beta"},
            ],
            edges=[],
        )["id_mapping"]
        session = _session_with_nodes(manager, [real["alpha"], real["beta"]])

        result = tools_map["get_visualization_layout"](session_id=session.id)
        placeholder = {v: k for k, v in real.items()}
        by_id = {placeholder[n["id"]]: n for n in result["nodes"]}

        assert by_id["alpha"]["type"] == "Initiative"
        assert by_id["alpha"]["status"] == "in_progress"
        assert by_id["beta"]["type"] == "Actor"
        # A deployment that does not use metadata["status"] reports null, meaning
        # "unknown" rather than a fabricated value.
        assert by_id["beta"]["status"] is None
        # The pre-existing geometry projection is unchanged alongside the new fields.
        assert by_id["beta"]["x"] is None and by_id["beta"]["hidden"] is False
        assert result["assumed_node_size"] == {"width": 220, "height": 120}

    def test_reports_edges_and_suggests_an_arrangement_that_keeps_them_together(
        self, layout_tools
    ):
        tools_map, manager = layout_tools
        real = tools_map["add_nodes"](
            nodes=[
                {"id": "plan", "type": "Initiative", "name": "Plan"},
                {"id": "office", "type": "Actor", "name": "Office"},
                {"id": "guide", "type": "Resource", "name": "Guide"},
            ],
            edges=[{"source": "plan", "target": "guide", "type": "PRODUCES"}],
        )["id_mapping"]
        ids = [real["plan"], real["office"], real["guide"]]
        session = _session_with_nodes(manager, ids)
        manager.apply_layout(
            session.id, "mcp-agent", positions={real["office"]: {"x": 100, "y": 50}}
        )

        result = tools_map["get_visualization_layout"](session_id=session.id)

        assert [(e["source"], e["target"]) for e in result["edges"]] == [
            (real["plan"], real["guide"])
        ]
        suggested = result["suggested_positions"]
        assert set(suggested) == set(ids)
        # Laid out from where the cards already are.
        assert min(p["x"] for p in suggested.values()) == 100
        assert min(p["y"] for p in suggested.values()) == 50

        def gap(a, b):
            pa, pb = suggested[real[a]], suggested[real[b]]
            return abs(pa["x"] - pb["x"]) + abs(pa["y"] - pb["y"])

        assert gap("plan", "guide") < min(gap("plan", "office"), gap("guide", "office"))

    def test_node_width_bounds_match_the_canvas_node_box(self, layout_tools):
        """The advertised width bounds are the outer box the canvas CSS renders."""
        css_path = (
            Path(__file__).resolve().parents[3]
            / "packages/ui-graph-canvas/src/components/CustomNode.css"
        )
        rule = re.search(r"\.graph-custom-node\s*\{([^}]*)\}", css_path.read_text())
        assert rule, "the .graph-custom-node rule must exist"

        def px(prop):
            return int(
                re.search(rf"(?<![-\w]){prop}:\s*(\d+)px", rule.group(1)).group(1)
            )

        # border-box makes min/max-width the outer width, independent of the host.
        assert re.search(r"box-sizing:\s*border-box", rule.group(1))
        tools_map, manager = layout_tools
        session = _session_with_nodes(manager, ["a"])

        result = tools_map["get_visualization_layout"](session_id=session.id)

        assert result["node_width_bounds"] == {
            "min": px("min-width"),
            "max": px("max-width"),
        }

    def test_unresolvable_node_ref_keeps_geometry_with_null_semantics(
        self, layout_tools
    ):
        """A reference with no readable node must still report x/y/hidden."""
        tools_map, manager = layout_tools
        session = _session_with_nodes(manager, ["ghost"])
        manager.apply_layout(
            session.id, "mcp-agent", positions={"ghost": {"x": 3, "y": 4}}
        )

        result = tools_map["get_visualization_layout"](session_id=session.id)

        assert result["node_count"] == 1
        node = result["nodes"][0]
        assert node["id"] == "ghost"
        assert node["x"] == 3.0 and node["y"] == 4.0
        assert node["hidden"] is False
        assert node["type"] is None and node["status"] is None

    def test_non_string_status_metadata_is_not_reported(self, layout_tools):
        """Only a string status is a lane label; anything else reads as unknown."""
        tools_map, manager = layout_tools
        real = tools_map["add_nodes"](
            nodes=[
                {
                    "id": "gamma",
                    "type": "Actor",
                    "name": "Gamma",
                    "metadata": {"status": {"phase": 1}},
                },
                {
                    "id": "delta",
                    "type": "Actor",
                    "name": "Delta",
                    "metadata": {"status": "   "},
                },
                {
                    "id": "epsilon",
                    "type": "Actor",
                    "name": "Epsilon",
                    "metadata": {"status": "  done  "},
                },
            ],
            edges=[],
        )["id_mapping"]
        session = _session_with_nodes(
            manager, [real["gamma"], real["delta"], real["epsilon"]]
        )

        placeholder = {v: k for k, v in real.items()}
        by_id = {
            placeholder[n["id"]]: n
            for n in tools_map["get_visualization_layout"](session_id=session.id)[
                "nodes"
            ]
        }

        assert by_id["gamma"]["type"] == "Actor"
        assert by_id["gamma"]["status"] is None
        # A blank status would otherwise become an unnamed swimlane.
        assert by_id["delta"]["status"] is None
        # Padding must not split one lane into two.
        assert by_id["epsilon"]["status"] == "done"

    def test_out_of_scope_node_keeps_geometry_but_leaks_no_semantics(self, tmp_path):
        """Graph-scope narrowing must hide meaning without hiding the node.

        A node outside the caller's ``include_graph_ids`` must still be laid
        out — dropping it would leave an agent unable to place something the
        session references — but its type/status must not leak.
        """
        storage = GraphStorage(json_path=os.path.join(tmp_path, "g.json"))
        storage.add_nodes(
            [
                Node(
                    id="alpha",
                    type="Initiative",
                    name="Alpha",
                    metadata={
                        "origin_graph_id": "graph-alpha",
                        "status": "in_progress",
                    },
                ),
                Node(
                    id="beta",
                    type="Actor",
                    name="Beta",
                    metadata={"origin_graph_id": "graph-beta", "status": "done"},
                ),
            ],
            [],
        )
        service = GraphService(
            storage,
            authorization_hook=FixedNarrowingHook(
                allow_local_graph=False, include_graph_ids=("graph-alpha",)
            ),
        )
        manager = SessionManager(SessionStore(InMemorySessionPersistenceBackend()))
        mock_mcp = Mock()
        mock_mcp.tool = MagicMock(return_value=lambda f: f)
        tools_map = register_mcp_tools(mock_mcp, service, session_manager=manager)
        session = _session_with_nodes(manager, ["alpha", "beta"])
        manager.apply_layout(
            session.id, "mcp-agent", positions={"beta": {"x": 7, "y": 8}}
        )

        by_id = {
            n["id"]: n
            for n in tools_map["get_visualization_layout"](session_id=session.id)[
                "nodes"
            ]
        }

        assert by_id["alpha"]["type"] == "Initiative"
        assert by_id["alpha"]["status"] == "in_progress"
        assert by_id["beta"]["x"] == 7.0 and by_id["beta"]["y"] == 8.0
        assert by_id["beta"]["type"] is None and by_id["beta"]["status"] is None

    def test_the_geometry_read_narrows_by_read_scope_not_mutate_scope(self, tmp_path):
        """A node the caller may read but not write still reports its meaning.

        The semantics projection takes its action from the caller because the
        session *write* path must narrow by mutate scope. This read must keep
        asking for read scope: narrowing it to mutate scope would not error —
        the caller swallows a denial into an empty projection — it would quietly
        report every node as ``type: None, status: None``.
        """
        storage = GraphStorage(json_path=os.path.join(tmp_path, "g.json"))
        storage.add_nodes(
            [
                Node(
                    id="readable",
                    type="Initiative",
                    name="Readable but not mine to write",
                    metadata={
                        "origin_graph_id": "graph-beta",
                        "status": "in_progress",
                    },
                ),
            ],
            [],
        )
        hook = ActionScopedNarrowingHook(
            read_graph_ids=("graph-alpha", "graph-beta"),
            mutate_graph_ids=("graph-alpha",),
        )
        service = GraphService(storage, authorization_hook=hook)
        manager = SessionManager(SessionStore(InMemorySessionPersistenceBackend()))
        mock_mcp = Mock()
        mock_mcp.tool = MagicMock(return_value=lambda f: f)
        tools_map = register_mcp_tools(mock_mcp, service, session_manager=manager)
        session = _session_with_nodes(manager, ["readable"])

        node = tools_map["get_visualization_layout"](session_id=session.id)["nodes"][0]

        assert node["type"] == "Initiative"
        assert node["status"] == "in_progress"
        assert hook.seen_contexts
        assert {(c.action, c.target) for c in hook.seen_contexts} == {
            ("read", "get_visualization_layout")
        }

    def test_invalid_session_id(self, layout_tools):
        tools_map, _ = layout_tools
        assert "error" in tools_map["get_visualization_layout"](session_id="nope")

    def test_unknown_session(self, layout_tools):
        tools_map, _ = layout_tools
        result = tools_map["get_visualization_layout"](session_id="9999-9999")
        assert "not found" in result["error"]

    def test_reports_selection_so_one_call_answers_what_and_where(self, authz_tools):
        """Selection is merged in and agrees with the dedicated state tool.

        The visible set is deliberately *not* merged: it is already this
        response's nodes with ``hidden`` false, so repeating it would duplicate
        the same fact in two shapes.
        """
        tools_map, manager, registry = authz_tools
        session = _session_with_nodes(manager, ["a", "b"])
        registry.get_or_create(session.id)
        manager.claims.claim(session.id, "client-1", ["a"])

        result = tools_map["get_visualization_layout"](session_id=session.id)
        state = tools_map["get_visualization_session_state"](session_id=session.id)

        assert result["selected_node_ids"] == ["a"]
        assert result["selected_node_ids"] == state["selected_node_ids"]
        assert "visible_node_ids" not in result
        assert [n["id"] for n in result["nodes"] if not n["hidden"]] == state[
            "visible_node_ids"
        ]

    def test_selected_node_ids_excludes_claims_that_are_not_session_nodes(
        self, authz_tools
    ):
        """A claim on an edge never appears in a field named ``*_node_ids``.

        Claims are advisory soft-locks on session *elements*, so the claim map
        can hold edge ids. Both read tools narrow the field to the session's
        node references, and they must stay in agreement about it — an agent
        feeding the field back into a node argument would otherwise pass an
        edge id.
        """
        tools_map, manager, registry = authz_tools
        session = _session_with_nodes(manager, ["a", "b"])
        registry.get_or_create(session.id)
        manager.claims.claim(session.id, "client-1", ["a", "a->b", "stale-node"])

        result = tools_map["get_visualization_layout"](session_id=session.id)
        state = tools_map["get_visualization_session_state"](session_id=session.id)

        assert result["selected_node_ids"] == ["a"]
        assert result["selected_node_ids"] == state["selected_node_ids"]

    def test_selection_narrows_to_the_session_nodes_not_the_visible_ones(
        self, authz_tools
    ):
        """A claimed *hidden* node is still selected.

        The narrowing is against ``node_refs``, so every reported id is one of
        this response's ``nodes`` — which include the hidden ones. Narrowing to
        the visible set instead would drop a selection the users still hold.
        """
        tools_map, manager, registry = authz_tools
        session = _session_with_nodes(manager, ["a", "b"])
        registry.get_or_create(session.id)
        manager.store.apply_state_op(session, {"op": "nodes_hidden", "node_ids": ["b"]})
        manager.store.persist(session)
        manager.claims.claim(session.id, "client-1", ["b"])

        result = tools_map["get_visualization_layout"](session_id=session.id)
        state = tools_map["get_visualization_session_state"](session_id=session.id)

        assert result["selected_node_ids"] == ["b"]
        assert state["selected_node_ids"] == ["b"]
        assert state["visible_node_ids"] == ["a"]

    def test_empty_selection_is_reported_as_an_empty_list(self, layout_tools):
        tools_map, manager = layout_tools
        session = _session_with_nodes(manager, ["a"])

        result = tools_map["get_visualization_layout"](session_id=session.id)

        assert result["selected_node_ids"] == []

    def test_missing_manager_is_reported(self):
        storage = GraphStorage(json_path="/tmp/does-not-matter.json")
        service = GraphService(storage)
        mock_mcp = Mock()
        mock_mcp.tool = MagicMock(return_value=lambda f: f)
        tools_map = register_mcp_tools(mock_mcp, service)  # no session_manager
        assert "error" in tools_map["get_visualization_layout"](session_id="1111-2222")


class TestGetVisualizationSessionState:
    @pytest.mark.asyncio
    async def test_claims_outliving_their_session_are_not_reported_as_selection(
        self, authz_tools
    ):
        """The claim map is not purged on delete, the selection read is.

        Both halves of the state read come off the stored session, so a session
        the manager no longer holds reports no selection even while a browser
        is still draining its legacy push channel (and its stale claims survive).
        """
        tools_map, manager, registry = authz_tools
        session = _session_with_nodes(manager, ["a"])
        manager.claims.claim(session.id, "client-1", ["a"])
        manager.delete_session_sync(session.id)

        gen = registry.stream(session.id)
        task = asyncio.create_task(gen.__anext__())
        for _ in range(500):
            if registry.has_consumer(session.id):
                break
            await asyncio.sleep(0)
        assert registry.has_consumer(session.id)
        try:
            state = tools_map["get_visualization_session_state"](session_id=session.id)
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            await gen.aclose()

        assert state["visible_node_ids"] == []
        assert state["selected_node_ids"] == []


class TestApplyVisualizationLayout:
    def test_absolute_move_succeeds(self, layout_tools):
        tools_map, manager = layout_tools
        session = _session_with_nodes(manager, ["a", "b"])

        result = tools_map["apply_visualization_layout"](
            session_id=session.id,
            positions={"a": {"x": 1, "y": 2}, "b": {"x": 3, "y": 4}},
        )
        assert result["success"] is True
        assert result["moved"] == 2
        assert result["revision"] == session.seq
        assert session.state["positions"]["a"] == {"x": 1.0, "y": 2.0}

    def test_delta_move_succeeds(self, layout_tools):
        tools_map, manager = layout_tools
        session = _session_with_nodes(manager, ["a"])
        tools_map["apply_visualization_layout"](
            session_id=session.id, positions={"a": {"x": 10, "y": 10}}
        )
        tools_map["apply_visualization_layout"](
            session_id=session.id, deltas={"a": {"dx": -4, "dy": 6}}
        )
        assert session.state["positions"]["a"] == {"x": 6.0, "y": 16.0}

    def test_revision_conflict_is_reported(self, layout_tools):
        tools_map, manager = layout_tools
        session = _session_with_nodes(manager, ["a"])
        tools_map["apply_visualization_layout"](
            session_id=session.id, positions={"a": {"x": 1, "y": 1}}
        )
        result = tools_map["apply_visualization_layout"](
            session_id=session.id,
            positions={"a": {"x": 2, "y": 2}},
            expected_revision=0,
        )
        assert result["success"] is False
        assert result["error"] == "revision_conflict"
        assert result["current_revision"] == session.seq
        # The stale write did not move the node.
        assert session.state["positions"]["a"] == {"x": 1.0, "y": 1.0}

    def test_busy_when_lock_held(self, layout_tools):
        tools_map, manager = layout_tools
        session = _session_with_nodes(manager, ["a"])

        # Simulate an in-flight apply_ops batch holding the per-session lock by
        # returning a lock that reports itself locked (avoids depending on
        # asyncio.Lock internals or a running loop).
        class _HeldLock:
            def locked(self):
                return True

        manager._lock = lambda _sid: _HeldLock()
        result = tools_map["apply_visualization_layout"](
            session_id=session.id, positions={"a": {"x": 1, "y": 1}}
        )
        assert result["success"] is False
        assert result["error"] == "busy"

    def test_neither_positions_nor_deltas_is_error(self, layout_tools):
        tools_map, manager = layout_tools
        session = _session_with_nodes(manager, ["a"])
        result = tools_map["apply_visualization_layout"](session_id=session.id)
        assert result["success"] is False

    def test_invalid_session_id(self, layout_tools):
        tools_map, _ = layout_tools
        result = tools_map["apply_visualization_layout"](
            session_id="nope", positions={"a": {"x": 1, "y": 1}}
        )
        assert result["success"] is False

    def test_unknown_session(self, layout_tools):
        tools_map, _ = layout_tools
        result = tools_map["apply_visualization_layout"](
            session_id="9999-9999", positions={"a": {"x": 1, "y": 1}}
        )
        assert result["success"] is False

    def test_animation_hint_reaches_the_broadcast(self, layout_tools):
        tools_map, manager = layout_tools
        session = _session_with_nodes(manager, ["a"])
        sub = manager.bus.subscribe(session.id)
        tools_map["apply_visualization_layout"](
            session_id=session.id,
            positions={"a": {"x": 1, "y": 1}},
            animate=True,
            duration_ms=300,
            easing="linear",
        )
        event = sub.queue.get_nowait()
        assert event["op"]["animation"] == {
            "animate": True,
            "duration_ms": 300,
            "easing": "linear",
        }


class TestVisualizationToolsAuthorization:
    """The geometry/state tools must gate through the same authorization seam as
    the session CRUD tools.

    Regression for the bypass where ``get_visualization_layout``,
    ``get_visualization_session_state`` (READ) and ``apply_visualization_layout``
    (MUTATE) — and, until it began resolving stored sessions,
    ``connect_to_visualization_session`` — skipped ``_authorize_session``
    entirely: under the permissive
    open-core default nothing changed, but in a read-only or deny-all mode (the
    seam the hosted layer swaps in for per-tenant enforcement) an actor denied
    ``get_visualization_session`` could still read node geometry and MOVE nodes.
    """

    def test_deny_all_blocks_layout_read(self, authz_tools, monkeypatch):
        tools_map, manager, _ = authz_tools
        session = _session_with_nodes(manager, ["a", "b"])
        monkeypatch.setenv(AUTHORIZATION_MODE_ENV, "deny-all")

        result = tools_map["get_visualization_layout"](session_id=session.id)

        assert result.get("error_code") == "access_denied"

    def test_deny_all_blocks_session_state_read(self, authz_tools, monkeypatch):
        tools_map, manager, _ = authz_tools
        session = _session_with_nodes(manager, ["a"])
        monkeypatch.setenv(AUTHORIZATION_MODE_ENV, "deny-all")

        result = tools_map["get_visualization_session_state"](session_id=session.id)

        assert result.get("error_code") == "access_denied"

    def test_deny_all_blocks_connect(self, authz_tools, monkeypatch):
        """``connect_to_visualization_session`` reports existence and node count.

        Having no gate at all was survivable while the tool could only confirm a
        push-registry entry; it now resolves stored sessions, so a hook that
        narrows reads has to be asked here too (contract §7 routes every session
        operation through the seam).
        """
        tools_map, manager, _ = authz_tools
        session = _session_with_nodes(manager, ["a"])
        monkeypatch.setenv(AUTHORIZATION_MODE_ENV, "deny-all")

        result = tools_map["connect_to_visualization_session"](session_id=session.id)

        assert result.get("error_code") == "access_denied"

    def test_read_only_blocks_layout_mutation_and_moves_nothing(
        self, authz_tools, monkeypatch
    ):
        tools_map, manager, _ = authz_tools
        session = _session_with_nodes(manager, ["a", "b"])
        monkeypatch.setenv(AUTHORIZATION_MODE_ENV, "read-only")

        result = tools_map["apply_visualization_layout"](
            session_id=session.id, positions={"a": {"x": 10, "y": 20}}
        )

        assert result["success"] is False
        assert result.get("error_code") == "access_denied"
        # The denied write must not have moved the node.
        assert "a" not in session.state.get("positions", {})

    def test_read_only_still_allows_the_getters(self, authz_tools, monkeypatch):
        # read-only denies only mutations; the READ tools must keep working.
        tools_map, manager, registry = authz_tools
        session = _session_with_nodes(manager, ["a"])
        registry.get_or_create(session.id)
        monkeypatch.setenv(AUTHORIZATION_MODE_ENV, "read-only")

        layout = tools_map["get_visualization_layout"](session_id=session.id)
        state = tools_map["get_visualization_session_state"](session_id=session.id)
        connect = tools_map["connect_to_visualization_session"](session_id=session.id)

        assert layout["session_id"] == session.id
        assert "error_code" not in layout
        assert state["session_id"] == session.id
        assert "error_code" not in state
        assert connect["connected"] is True
        assert "error_code" not in connect

    def test_read_only_blocks_clear_and_pushes_nothing(self, authz_tools, monkeypatch):
        """``clear_visualization`` wipes what every viewer of the session sees.

        It skipped the seam entirely, so an actor denied every other session
        tool could still clear a live canvas.
        """
        tools_map, manager, _ = authz_tools
        session = _session_with_nodes(manager, ["a"])
        sub, _ = manager.connect(session.id, "client-1", None)
        while not sub.queue.empty():
            sub.queue.get_nowait()
        monkeypatch.setenv(AUTHORIZATION_MODE_ENV, "read-only")

        result = tools_map["clear_visualization"](visualization_session_id=session.id)

        assert result["success"] is False
        assert result.get("error_code") == "access_denied"
        assert sub.queue.empty()

    def test_deny_all_clear_does_not_disclose_the_session(
        self, authz_tools, monkeypatch
    ):
        # Denied before the existence check: an unknown id and a live session
        # must refuse identically.
        tools_map, manager, _ = authz_tools
        session = _session_with_nodes(manager, ["a"])
        manager.connect(session.id, "client-1", None)
        monkeypatch.setenv(AUTHORIZATION_MODE_ENV, "deny-all")

        live = tools_map["clear_visualization"](visualization_session_id=session.id)
        unknown = tools_map["clear_visualization"](visualization_session_id="9999-9999")

        assert live.get("error_code") == "access_denied"
        assert unknown == live

    def test_permissive_default_allows_clear(self, authz_tools):
        tools_map, manager, _ = authz_tools
        session = _session_with_nodes(manager, ["a"])
        manager.connect(session.id, "client-1", None)

        result = tools_map["clear_visualization"](visualization_session_id=session.id)

        assert result["success"] is True

    def test_permissive_default_allows_read_and_mutation(self, authz_tools):
        tools_map, manager, _ = authz_tools
        session = _session_with_nodes(manager, ["a"])

        layout = tools_map["get_visualization_layout"](session_id=session.id)
        moved = tools_map["apply_visualization_layout"](
            session_id=session.id, positions={"a": {"x": 1, "y": 2}}
        )

        assert "error_code" not in layout
        assert moved["success"] is True
        assert moved["moved"] == 1


class TestClearVisualizationGateOrdering:
    """Pins where ``clear_visualization``'s gate sits.

    Availability and id validation come first, so the hook is never asked for
    a call that could not proceed. The gate then runs before any session
    lookup: a denied caller must not cause the tool to probe stored state,
    presence or the push queue, since the answers differ between a live
    session and an unknown id even when the refusal does not.
    """

    @staticmethod
    def _tools(tmp_path, hook, *, wired=True):
        storage = GraphStorage(json_path=os.path.join(tmp_path, "g.json"))
        service = GraphService(storage, authorization_hook=hook)
        manager = (
            SessionManager(SessionStore(InMemorySessionPersistenceBackend()))
            if wired
            else None
        )
        registry = SessionRegistry() if wired else None
        mock_mcp = Mock()
        mock_mcp.tool = MagicMock(return_value=lambda f: f)
        tools_map = register_mcp_tools(
            mock_mcp, service, session_registry=registry, session_manager=manager
        )
        return tools_map, manager, registry

    def test_malformed_session_id_is_rejected_before_the_gate(self, tmp_path):
        hook = DenyAllRecordingHook()
        tools_map, *_ = self._tools(tmp_path, hook)

        result = tools_map["clear_visualization"](visualization_session_id="bad")

        assert result == {"success": False, "error": _INVALID_SESSION_ID_ERROR}
        assert hook.seen == []

    def test_unavailable_sessions_are_reported_before_the_gate(self, tmp_path):
        hook = DenyAllRecordingHook()
        tools_map, *_ = self._tools(tmp_path, hook, wired=False)

        result = tools_map["clear_visualization"](visualization_session_id="1000-2000")

        assert result == {
            "success": False,
            "error": "Visualization sessions are not available",
        }
        assert hook.seen == []

    def test_denied_clear_looks_nothing_up(self, tmp_path, monkeypatch):
        hook = DenyAllRecordingHook()
        tools_map, manager, registry = self._tools(tmp_path, hook)
        session = _session_with_nodes(manager, ["a"])
        manager.connect(session.id, "client-1", None)
        registry.get_or_create(session.id)
        lookups = {
            "get_session": Mock(wraps=manager.get_session),
            "connected_count": Mock(wraps=manager.connected_count),
        }
        for name, spy in lookups.items():
            monkeypatch.setattr(manager, name, spy)
        has_consumer = Mock(wraps=registry.has_consumer)
        monkeypatch.setattr(registry, "has_consumer", has_consumer)

        result = tools_map["clear_visualization"](visualization_session_id=session.id)

        assert result["error_code"] == "access_denied"
        assert result["authorization"]["target"] == "clear_visualization"
        assert hook.seen == [(GRAPH_ACTION_MUTATE, "clear_visualization")]
        assert not lookups["get_session"].called
        assert not lookups["connected_count"].called
        assert not has_consumer.called
