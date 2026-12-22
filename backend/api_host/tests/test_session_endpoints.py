# covers: backend/api_host/tool_routes.py, backend/service/mcp_tools.py, backend/core/session_manager.py
"""
Tests for the legacy MCP visualization-push channel and the MCP session tools.

The browser no longer uploads canvas state (the ``PATCH /sessions/{id}/state``
shim was removed in step 8). The remaining legacy endpoint is the push stream
``GET /sessions/{id}/stream``, and a browser counts as connected to it while it
is draining that stream — a bare registry entry does not, because it outlives the
browser that created it. Session *state* is server-owned now (design
§3.8): the MCP query tools read visible nodes from the shared-session store and
the current selection from the advisory claim map.

Covers:
- MCP session tools connect_to_visualization_session / get_visualization_session_state
  reading server-owned state, for a session with a browser and for one no
  browser has ever opened
- clear_visualization gating on browser presence, and refusing a stale registry
  entry that nothing is draining
- MCP push enqueues a command when a browser is connected
- Invalid session ID rejection
"""

import asyncio

import pytest

from fastapi.testclient import TestClient


@pytest.fixture
def open_browser(test_app: TestClient):
    """Simulate a browser holding the legacy push stream open for *session_id*.

    In production the browser opens ``GET /sessions/{id}/stream`` on load, which
    drains ``registry.stream()``. Tests can't easily hold an SSE stream open
    through the client, so the generator is driven directly, on a private loop,
    until it has registered as a consumer. A bare ``get_or_create`` entry is
    deliberately not used: that entry is exactly the state that outlives a
    closed browser, so standing it in for an open one would hide the gate under
    test.

    Returns a callable that closes that browser again, the way a tab closing
    ends the SSE request: the consumer is released, the registry entry is not.
    """
    registry = test_app.app.state.session_registry
    loop = asyncio.new_event_loop()
    tasks = []

    async def _drain(gen):
        async for _ in gen:
            pass

    async def _settle(session_id):
        for _ in range(500):
            if registry.has_consumer(session_id):
                return
            await asyncio.sleep(0)

    def _open(session_id: str):
        task = loop.create_task(_drain(registry.stream(session_id)))
        tasks.append(task)
        loop.run_until_complete(_settle(session_id))
        assert registry.has_consumer(session_id), "the stream never registered"

        def _close() -> None:
            task.cancel()
            loop.run_until_complete(asyncio.gather(task, return_exceptions=True))

        return _close

    yield _open

    for task in tasks:
        task.cancel()
    loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
    loop.run_until_complete(loop.shutdown_asyncgens())
    loop.close()


@pytest.fixture
def headless_session(test_app: TestClient):
    """Create sessions the way an unattended agent does: over MCP, no browser.

    Deliberately leaves the push registry untouched — these tests are about a
    session that exists server-side and has never had a client.
    """

    def _create() -> str:
        result = test_app.app.state.tools_map["create_visualization_session"]()
        assert result["success"] is True
        return result["session"]["session_id"]

    return _create


def _add_nodes(test_app: TestClient, session_id: str, node_ids) -> None:
    """Materialise the store session (as the op stream would) and add node refs."""
    test_app.app.state.session_manager.get_or_create(session_id)
    resp = test_app.post(
        f"/api/sessions/{session_id}/ops",
        json={
            "client_id": "setup",
            "ops": [{"op": "nodes_added", "node_ids": list(node_ids)}],
        },
    )
    assert resp.status_code == 200


class TestConnectToVisualizationSession:
    """MCP tool: connect_to_visualization_session"""

    def test_returns_not_connected_for_unknown_session(self, test_app: TestClient):
        response = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "connect_to_visualization_session",
                "arguments": {"session_id": "9999-9999-0000-0000"},
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["connected"] is False
        assert "not found" in data["message"].lower()

    def test_returns_connected_for_open_session(
        self, test_app: TestClient, open_browser
    ):
        session_id = "5678-1234-0000-0000"
        open_browser(session_id)
        _add_nodes(test_app, session_id, ["n1"])

        response = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "connect_to_visualization_session",
                "arguments": {"session_id": session_id},
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["connected"] is True
        assert data["session_id"] == session_id
        assert data["visible_node_count"] == 1
        # Reachable through the legacy channel, no op-stream presence: the
        # message must not assert a connected client the count contradicts.
        assert data["connected_clients"] == 0
        assert "legacy push channel" in data["message"]
        assert "connected_clients is 0" in data["message"]

    def test_connected_with_empty_store_reports_zero_nodes(
        self, test_app: TestClient, open_browser
    ):
        """A browser can be connected before anything is saved server-side.

        The op stream materialises the store entry lazily (on the first change),
        so this browser is reachable through the legacy push channel while the
        tools that act on stored state still have nothing to act on. The result
        must say so: ``has_stored_state`` false, and no claim that those tools
        work.
        """
        session_id = "5555-6666-0000-0000"
        open_browser(session_id)

        data = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "connect_to_visualization_session",
                "arguments": {"session_id": session_id},
            },
        ).json()
        assert data["connected"] is True
        assert data["visible_node_count"] == 0
        assert data["has_stored_state"] is False
        assert "no stored state yet" in data["message"]

    def test_invalid_session_id_format_returns_error(self, test_app: TestClient):
        response = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "connect_to_visualization_session",
                "arguments": {"session_id": "not-valid"},
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["connected"] is False
        assert "Invalid" in data["error"]


class TestGetVisualizationSessionState:
    """MCP tool: get_visualization_session_state"""

    def test_returns_error_for_unknown_session(self, test_app: TestClient):
        response = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "get_visualization_session_state",
                "arguments": {"session_id": "0000-0000-0000-0000"},
            },
        )
        assert response.status_code == 200
        assert "error" in response.json()

    def test_returns_server_owned_state_for_open_session(
        self, test_app: TestClient, open_browser
    ):
        session_id = "2222-3333-0000-0000"
        open_browser(session_id)
        _add_nodes(test_app, session_id, ["node-1", "node-2"])
        # The current selection is expressed as an advisory claim (design §3.8).
        test_app.post(
            f"/api/sessions/{session_id}/ops",
            json={
                "client_id": "setup",
                "ops": [{"op": "selection_claimed", "element_ids": ["node-1"]}],
            },
        )

        response = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "get_visualization_session_state",
                "arguments": {"session_id": session_id},
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["session_id"] == session_id
        assert data["visible_node_ids"] == ["node-1", "node-2"]
        assert data["node_count"] == 2
        assert data["visible_node_count"] == 2
        assert data["selected_node_ids"] == ["node-1"]

    def test_hidden_nodes_are_excluded_from_visible_node_ids(
        self, test_app: TestClient, open_browser
    ):
        session_id = "2222-4444-0000-0000"
        open_browser(session_id)
        _add_nodes(test_app, session_id, ["node-1", "node-2"])
        test_app.post(
            f"/api/sessions/{session_id}/ops",
            json={
                "client_id": "setup",
                "ops": [{"op": "nodes_hidden", "node_ids": ["node-2"]}],
            },
        )

        response = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "get_visualization_session_state",
                "arguments": {"session_id": session_id},
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["visible_node_ids"] == ["node-1"]
        assert data["visible_node_count"] == 1
        # node_count means "referenced by the session" in every session tool,
        # hidden nodes included; only visible_node_count narrows to the canvas.
        assert data["node_count"] == 2


class TestHeadlessSessionAddressability:
    """A session with no connected client is still a session.

    Both read tools used to gate on the legacy push registry, which only records
    that a browser opened the SSE stream at some point. A session created and populated
    over MCP — the unattended-agent path — therefore reported "not found" while
    its state was there and ``get_visualization_layout`` read it fine.
    """

    def test_connect_finds_a_session_no_browser_has_ever_opened(
        self, test_app: TestClient, headless_session
    ):
        session_id = headless_session()
        _add_nodes(test_app, session_id, ["node-1"])

        data = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "connect_to_visualization_session",
                "arguments": {"session_id": session_id},
            },
        ).json()

        assert data["connected"] is True
        assert data["session_id"] == session_id
        assert data["visible_node_count"] == 1
        # Addressable, but nobody is watching: the caller can tell the two apart.
        assert data["connected_clients"] == 0

    def test_state_reads_back_for_a_session_no_browser_has_ever_opened(
        self, test_app: TestClient, headless_session
    ):
        session_id = headless_session()
        _add_nodes(test_app, session_id, ["node-1", "node-2"])

        data = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "get_visualization_session_state",
                "arguments": {"session_id": session_id},
            },
        ).json()

        assert data["session_id"] == session_id
        assert data["visible_node_ids"] == ["node-1", "node-2"]
        assert data["node_count"] == 2
        assert data["selected_node_ids"] == []

    def test_session_stays_addressable_after_its_client_goes_away(
        self, test_app: TestClient, headless_session, open_browser
    ):
        """A disconnected client is not a deleted session.

        A browser opens the session and then closes it. That leaves the stale
        state: a registry entry with nothing draining it, which fails the
        consumer gate. The stored session outlives the browser and must keep
        resolving through both read tools.
        """
        session_id = headless_session()
        _add_nodes(test_app, session_id, ["node-1"])
        registry = test_app.app.state.session_registry
        close_browser = open_browser(session_id)
        close_browser()
        assert registry.session_exists(session_id) is True
        assert registry.has_consumer(session_id) is False

        data = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "connect_to_visualization_session",
                "arguments": {"session_id": session_id},
            },
        ).json()
        state = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "get_visualization_session_state",
                "arguments": {"session_id": session_id},
            },
        ).json()

        assert data["connected"] is True
        assert data["visible_node_count"] == 1
        assert data["connected_clients"] == 0
        assert state["visible_node_ids"] == ["node-1"]

    def test_headless_session_reports_stored_state_and_no_client(
        self, test_app: TestClient, headless_session
    ):
        """The two facts are reported separately because they fail apart.

        A session created over MCP has stored state and no canvas; a browser's
        unchanged session has a canvas and no stored state. Collapsing them into
        one boolean gives the caller advice that is wrong in one of the two.
        """
        session_id = headless_session()

        data = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "connect_to_visualization_session",
                "arguments": {"session_id": session_id},
            },
        ).json()

        assert data["has_stored_state"] is True
        assert data["connected_clients"] == 0
        assert "no client connected" in data["message"]

    def test_a_client_on_the_op_stream_counts_as_connected(
        self, test_app: TestClient, headless_session
    ):
        """Presence, not a legacy registry entry, is what makes a canvas live.

        A browser that has moved to the op stream reports presence and holds no
        registry entry, so a result reported off the registry alone would call
        this session unwatched.
        """
        session_id = headless_session()
        manager = test_app.app.state.session_manager
        manager.presence.join(session_id, "client-1", "Tester")

        data = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "connect_to_visualization_session",
                "arguments": {"session_id": session_id},
            },
        ).json()

        assert data["connected_clients"] == 1
        assert data["has_stored_state"] is True
        assert "1 connected client(s)" in data["message"]

    def test_a_session_that_does_not_exist_is_still_reported_not_found(
        self, test_app: TestClient
    ):
        """The relaxed gate must not turn any well-formed id into a hit."""
        unknown = "1010-2020-3030-4040"

        connect = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "connect_to_visualization_session",
                "arguments": {"session_id": unknown},
            },
        ).json()
        state = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "get_visualization_session_state",
                "arguments": {"session_id": unknown},
            },
        ).json()

        assert connect["connected"] is False
        assert "not found" in connect["message"].lower()
        assert "not found" in state["error"].lower()


class TestClearVisualization:
    """MCP tool: clear_visualization.

    A write tool, so ``/execute_tool`` gates it behind auth — call it directly
    from the registered tools map (exposed on app state) instead.
    """

    def test_clear_unknown_session_errors(self, test_app: TestClient):
        """An id that names no session is not-found, per contract §8 — not
        "exists but unwatched"."""
        clear = test_app.app.state.tools_map["clear_visualization"]

        data = clear(visualization_session_id="0000-1111-0000-0000")

        assert data["success"] is False
        assert "not found" in data["error"].lower()

    def test_clear_reports_no_live_client_for_a_stored_session(
        self, test_app: TestClient, headless_session
    ):
        """A session that exists but has no live canvas is a different
        failure from one that does not exist, and says so."""
        clear = test_app.app.state.tools_map["clear_visualization"]
        session_id = headless_session()

        data = clear(visualization_session_id=session_id)

        assert data["success"] is False
        assert "not found" not in data["error"].lower()
        assert "op stream" in data["error"].lower()
        assert "legacy push channel" in data["error"].lower()

    def test_clear_session_with_only_op_stream_presence_succeeds(
        self, test_app: TestClient, headless_session
    ):
        """A connected op-stream client is enough; no legacy registry entry is required."""
        clear = test_app.app.state.tools_map["clear_visualization"]
        session_id = headless_session()
        test_app.app.state.session_manager.presence.join(
            session_id, "client-1", "Tester"
        )

        data = clear(visualization_session_id=session_id)

        assert data["success"] is True

    def test_clear_open_session_succeeds(self, test_app: TestClient, open_browser):
        # The push transport itself is covered by the search_graph push tests; a
        # direct call has no running loop to enqueue on, so assert the tool's own
        # gating: an open session clears successfully.
        session_id = "3333-4444-0000-0000"
        open_browser(session_id)

        clear = test_app.app.state.tools_map["clear_visualization"]
        data = clear(visualization_session_id=session_id)
        assert data["success"] is True

    def test_clear_rejects_stale_expected_revision(
        self, test_app: TestClient, headless_session, open_browser
    ):
        clear = test_app.app.state.tools_map["clear_visualization"]
        session_id = headless_session()
        open_browser(session_id)
        test_app.app.state.session_manager.add_node_refs(session_id, "setup", ["n1"])

        data = clear(visualization_session_id=session_id, expected_revision=0)

        assert data["success"] is False
        assert data["error"] == "revision_conflict"
        assert data["expected_revision"] == 0
        assert (
            data["current_revision"]
            == test_app.app.state.session_manager.get_session(session_id).seq
        )

    def test_clear_accepts_matching_expected_revision(
        self, test_app: TestClient, headless_session, open_browser
    ):
        clear = test_app.app.state.tools_map["clear_visualization"]
        session_id = headless_session()
        open_browser(session_id)
        current = test_app.app.state.session_manager.get_session(session_id).seq

        data = clear(visualization_session_id=session_id, expected_revision=current)

        assert data["success"] is True


class TestVisualizationSessionIdPush:
    """MCP tools push a result to the browser queue when a session is connected."""

    def test_search_graph_with_session_id_enqueues_command(
        self, test_app: TestClient, open_browser
    ):
        session_id = "7777-8888-0000-0000"
        open_browser(session_id)

        response = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "search_graph",
                "arguments": {
                    "query": "test",
                    "action": "add_to_visualization",
                    "visualization_session_id": session_id,
                },
            },
        )
        assert response.status_code == 200

        registry = test_app.app.state.session_registry
        assert not registry._sessions[session_id]["queue"].empty()
        cmd = registry._sessions[session_id]["queue"].get_nowait()
        assert cmd["type"] == "tool_result"
        assert cmd["tool"] == "search_graph"

    def test_get_related_nodes_with_session_id_enqueues_command(
        self, test_app: TestClient, open_browser
    ):
        session_id = "4444-5555-0000-0000"
        open_browser(session_id)

        response = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "get_related_nodes",
                "arguments": {
                    "node_id": "node-1",
                    "visualization_session_id": session_id,
                },
            },
        )
        assert response.status_code == 200

        registry = test_app.app.state.session_registry
        cmd = registry._sessions[session_id]["queue"].get_nowait()
        assert cmd["type"] == "tool_result"
        assert cmd["tool"] == "get_related_nodes"
        # Default action must be additive (not replace)
        assert cmd["result"].get("action") == "add_to_visualization"

    def test_get_saved_view_with_session_id_enqueues_command(
        self, test_app: TestClient, open_browser
    ):
        session_id = "6666-7777-0000-0000"
        open_browser(session_id)
        response = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "get_saved_view",
                "arguments": {"name": "view", "visualization_session_id": session_id},
            },
        )
        assert response.status_code == 404
        assert response.json() == {"error": "Tool get_saved_view not found"}
        assert "get_saved_view" not in test_app.app.state.tools_map
        assert test_app.app.state.session_registry._sessions[session_id][
            "queue"
        ].empty()
