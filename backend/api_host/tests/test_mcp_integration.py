# covers: backend/api_host/mcp_mount.py, backend/api_host/tool_routes.py
"""
MCP integration tests for app_host.

Tests that MCP tools return the same data as REST API endpoints,
ensuring consistency across both interfaces.
"""

import os
from pathlib import Path

import anyio
import pytest
from fastapi.testclient import TestClient


class TestMCPToolsConsistency:
    """Tests that MCP tools return same data as REST API."""

    def test_search_consistency(self, test_app: TestClient):
        """Search via MCP tool returns same results as REST API."""
        # Search via REST API
        rest_response = test_app.post("/api/search", json={"query": "test"})
        rest_data = rest_response.json()

        # Search via execute_tool (MCP tool)
        mcp_response = test_app.post(
            "/execute_tool",
            json={"tool_name": "search_graph", "arguments": {"query": "test"}},
        )
        mcp_data = mcp_response.json()

        # Compare results
        assert rest_response.status_code == 200
        assert mcp_response.status_code == 200
        assert len(rest_data["nodes"]) == len(mcp_data["nodes"])

        # Compare node IDs
        rest_node_ids = {n["id"] for n in rest_data["nodes"]}
        mcp_node_ids = {n["id"] for n in mcp_data["nodes"]}
        assert rest_node_ids == mcp_node_ids

    def test_get_node_details_consistency(self, test_app: TestClient):
        """Get node details returns same data via REST and MCP."""
        # Get via REST
        rest_response = test_app.get("/api/nodes/node-1")
        rest_data = rest_response.json()

        # Get via MCP tool
        mcp_response = test_app.post(
            "/execute_tool",
            json={"tool_name": "get_node_details", "arguments": {"node_id": "node-1"}},
        )
        mcp_data = mcp_response.json()

        # Compare results
        assert rest_data["node"]["id"] == mcp_data["node"]["id"]
        assert rest_data["node"]["name"] == mcp_data["node"]["name"]
        assert rest_data["node"]["type"] == mcp_data["node"]["type"]

    def test_stats_consistency(self, test_app: TestClient):
        """Stats are consistent between REST and MCP."""
        # Get via REST
        rest_response = test_app.get("/api/stats")
        rest_data = rest_response.json()

        # Get via MCP tool
        mcp_response = test_app.post(
            "/execute_tool", json={"tool_name": "get_graph_stats", "arguments": {}}
        )
        mcp_data = mcp_response.json()

        # Compare results
        assert rest_data["total_nodes"] == mcp_data["total_nodes"]
        assert rest_data["total_edges"] == mcp_data["total_edges"]

    def test_similarity_consistency(self, test_app: TestClient):
        """Similarity search returns consistent results."""
        params = {"name": "Test", "threshold": 0.3}

        # Search via REST
        rest_response = test_app.post("/api/similar", json=params)
        rest_data = rest_response.json()

        # Search via MCP tool
        mcp_response = test_app.post(
            "/execute_tool",
            json={"tool_name": "find_similar_nodes", "arguments": params},
        )
        mcp_data = mcp_response.json()

        # Compare results
        assert rest_response.status_code == 200
        assert mcp_response.status_code == 200
        # Both should return similar_nodes key
        assert "similar_nodes" in rest_data
        assert "similar_nodes" in mcp_data

    def test_capabilities_consistency(self, test_app: TestClient):
        """Capabilities are consistent between REST and the registered MCP tool."""
        test_config_path = str(
            Path(__file__).resolve().parents[3]
            / "config"
            / "test"
            / "schema_config.json"
        )
        os.environ["SCHEMA_FILE"] = test_config_path
        from backend.config import config_loader

        config_loader.reset_loader()

        rest_response = test_app.get("/api/capabilities")
        rest_data = rest_response.json()

        mcp_data = test_app.app.state.tools_map["get_capabilities"]()

        assert rest_response.status_code == 200
        assert rest_data == mcp_data


class TestMCPToolsAvailability:
    """Tests that all expected MCP tools are registered."""

    def test_search_graph_tool_available(self, test_app: TestClient):
        """search_graph tool is available."""
        response = test_app.post(
            "/execute_tool",
            json={"tool_name": "search_graph", "arguments": {"query": "x"}},
        )
        assert response.status_code == 200
        assert "nodes" in response.json()

    def test_get_node_details_tool_available(self, test_app: TestClient):
        """get_node_details tool is available."""
        response = test_app.post(
            "/execute_tool",
            json={"tool_name": "get_node_details", "arguments": {"node_id": "node-1"}},
        )
        assert response.status_code == 200
        assert response.json()["node"]["id"] == "node-1"

    def test_add_nodes_tool_available(self, test_app: TestClient):
        """add_nodes tool is available."""
        response = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "add_nodes",
                "arguments": {
                    "nodes": [{"type": "Actor", "name": "X", "communities": []}],
                    "edges": [],
                },
            },
        )
        assert response.status_code == 403
        assert "requires authentication" in response.json()["error"]

    def test_delete_nodes_tool_available(self, test_app: TestClient):
        """delete_nodes tool is available."""
        response = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "delete_nodes",
                "arguments": {"node_ids": ["x"], "confirmed": False},
            },
        )
        assert response.status_code == 403
        assert "requires authentication" in response.json()["error"]

    def test_find_similar_nodes_tool_available(self, test_app: TestClient):
        """find_similar_nodes tool is available."""
        response = test_app.post(
            "/execute_tool",
            json={"tool_name": "find_similar_nodes", "arguments": {"name": "test"}},
        )
        assert response.status_code == 200
        assert "similar_nodes" in response.json()

    def test_get_graph_stats_tool_available(self, test_app: TestClient):
        """get_graph_stats tool is available."""
        response = test_app.post(
            "/execute_tool", json={"tool_name": "get_graph_stats", "arguments": {}}
        )
        assert response.status_code == 200
        assert "total_nodes" in response.json()

    def test_get_capabilities_tool_available(self, test_app: TestClient):
        """get_capabilities tool is available."""
        response = test_app.post(
            "/execute_tool", json={"tool_name": "get_capabilities", "arguments": {}}
        )
        assert response.status_code == 200
        assert "capabilities" in response.json()


class TestMCPEndpointAvailability:
    """Tests that MCP endpoint is mounted and accessible."""

    def test_mcp_endpoint_mounted(self, test_app: TestClient):
        """MCP endpoint is mounted at /mcp."""
        assert hasattr(test_app.app.state, "mcp")
        assert test_app.app.state.mcp is not None
        assert hasattr(test_app.app.state, "tools_map")
        assert len(test_app.app.state.tools_map) > 0

    def test_get_mcp_browser_returns_info_json(self, test_app: TestClient):
        """GET /mcp without Accept header returns JSON info, not a stream."""
        response = test_app.get("/mcp")
        assert response.status_code == 200
        data = response.json()
        assert data.get("type") == "MCP (Model Context Protocol) Server"
        assert "transports" in data
        assert "available_tools" in data

    def test_get_mcp_browser_lists_tools(self, test_app: TestClient):
        """GET /mcp info JSON lists the registered MCP tools."""
        response = test_app.get("/mcp")
        assert response.status_code == 200
        data = response.json()
        tools = data.get("available_tools", [])
        assert isinstance(tools, list)
        assert len(tools) > 0
        assert "get_capabilities" in tools

    def test_get_mcp_sse_accept_does_not_return_info_json(self, test_app: TestClient):
        """GET /mcp with Accept: text/event-stream is routed to transport, not info JSON."""
        # The SSE/Streamable transport handles this; we just verify it's not the browser info.
        # Use stream=True so the client does not wait for a full response body.
        with test_app.stream(
            "GET", "/mcp", headers={"Accept": "text/event-stream"}
        ) as resp:
            ct = resp.headers.get("content-type", "")
            # Must NOT be the plain JSON info response
            assert (
                "application/json" not in ct
                or resp.status_code != 200
                or ct.startswith("text/event-stream")
            )

    def test_get_mcp_info_mentions_streamable_endpoints(self, test_app: TestClient):
        """GET /mcp info JSON documents the Streamable HTTP endpoints when available."""
        response = test_app.get("/mcp")
        assert response.status_code == 200
        data = response.json()
        transports = data.get("transports", {})
        # streamable_http key must be present (value depends on mcp version installed)
        assert "streamable_http" in transports


class TestMCPToolsWithEdgeCases:
    """Tests MCP tools with edge cases and error conditions."""

    def test_search_empty_query(self, test_app: TestClient):
        """Search with empty query should work or return error."""
        response = test_app.post(
            "/execute_tool",
            json={"tool_name": "search_graph", "arguments": {"query": ""}},
        )
        # Should return some response (empty results or error), not crash
        assert response.status_code in [200, 400]

    def test_get_nonexistent_node(self, test_app: TestClient):
        """Get details for non-existent node returns appropriate response."""
        response = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "get_node_details",
                "arguments": {"node_id": "nonexistent-id"},
            },
        )
        data = response.json()
        # Should indicate node not found
        assert data.get("success") is False or "error" in data or "node" in data

    def test_add_invalid_node(self, test_app: TestClient):
        """Add node with invalid type returns error."""
        response = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "add_nodes",
                "arguments": {
                    "nodes": [{"type": "InvalidType", "name": "Bad Node"}],
                    "edges": [],
                },
            },
        )
        # Should handle gracefully - either return validation error or auth rejection
        assert response.status_code in [200, 400, 403, 500]
        data = response.json()
        if response.status_code == 200:
            # If 200, should indicate error in response
            assert data.get("success") is False or "error" in data
        else:
            assert "error" in data

    def test_delete_without_confirmation(self, test_app: TestClient):
        """Delete without confirmation returns appropriate message."""
        response = test_app.post(
            "/execute_tool",
            json={
                "tool_name": "delete_nodes",
                "arguments": {"node_ids": ["node-1"], "confirmed": False},
            },
        )
        data = response.json()
        # Should indicate confirmation required or auth requirement for mutating tools
        assert (
            data.get("success") is False
            or "confirm" in str(data).lower()
            or "requires authentication" in str(data).lower()
        )


class TestStreamableHttpTransport:
    """The MCP spec ≥ 2025-03-26 transport served at POST /mcp."""

    def _client(self, app_config, mock_llm_provider):
        from unittest.mock import patch

        from backend.api_host.server import create_app

        with patch(
            "backend.ui.chat_logic.create_provider", return_value=mock_llm_provider
        ):
            with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key"}):
                # The context manager matters: the Streamable HTTP session manager
                # is started from the app's lifespan.
                return TestClient(create_app(app_config))

    def _initialize(self, client: TestClient, path: str, version="2025-03-26"):
        return client.post(
            path,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": version,
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1.0"},
                },
            },
            headers={"Accept": "application/json, text/event-stream"},
        )

    @pytest.mark.parametrize("version", ["2025-03-26", "2026-07-28"])
    def test_initialize_over_streamable_http(
        self, app_config, mock_llm_provider, version
    ):
        import json

        with self._client(app_config, mock_llm_provider) as client:
            headers = {
                "Accept": "application/json, text/event-stream",
                "Mcp-Protocol-Version": version,
            }
            if version == "2025-03-26":
                response = self._initialize(client, "/mcp/", version)
                assert response.status_code == 200
                headers["Mcp-Session-Id"] = response.headers["mcp-session-id"]
                result = json.loads(response.text.split("data: ", 1)[1])
                assert result["result"]["protocolVersion"] == version
            params = {}
            if version == "2026-07-28":
                headers["Mcp-Method"] = "tools/list"
                params["_meta"] = {
                    "io.modelcontextprotocol/protocolVersion": version,
                    "io.modelcontextprotocol/clientCapabilities": {},
                }
            response = client.post(
                "/mcp/",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/list",
                    "params": params,
                },
                headers=headers,
            )
            assert response.status_code == 200
            result = (
                response.json()
                if version == "2026-07-28"
                else json.loads(response.text.split("data: ", 1)[1])
            )
            assert any(
                tool["name"] == "search_graph" for tool in result["result"]["tools"]
            )

    def test_bare_mount_path_also_works(self, app_config, mock_llm_provider):
        """Clients POST to /mcp without a trailing slash."""
        with self._client(app_config, mock_llm_provider) as client:
            response = self._initialize(client, "/mcp")

        assert response.status_code == 200
        assert response.headers.get("mcp-session-id")

    @pytest.mark.parametrize(
        "error", [TypeError, AttributeError, ImportError, RuntimeError, ValueError]
    )
    def test_a_broken_streamable_transport_fails_startup(
        self, app_config, mock_llm_provider, error
    ):
        """No silent downgrade to an SSE-only /mcp when the SDK cannot build it.

        Parametrized so a fallback narrowed to one exception type (an old SDK
        missing the attribute, an import failure) cannot slip back in.
        """
        from unittest.mock import patch

        with patch(
            "backend.api_host.server.MCPServer.streamable_http_app",
            side_effect=error("broken transport"),
        ):
            with pytest.raises(error, match="broken transport"):
                self._client(app_config, mock_llm_provider)

    def test_a_failed_session_manager_start_routes_post_to_sse(
        self, app_config, mock_llm_provider
    ):
        """Until the session manager runs, POST /mcp/ must not reach Streamable HTTP.

        Reaching it would answer "Task group is not initialized"; the legacy
        transport is the fallback.
        """
        from unittest.mock import patch

        from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

        sse = _RecordingApp("sse")
        with (
            patch.object(
                StreamableHTTPSessionManager,
                "run",
                side_effect=RuntimeError("session manager failed to start"),
            ),
            patch("backend.api_host.server.MCPServer.sse_app", return_value=sse),
        ):
            with self._client(app_config, mock_llm_provider) as client:
                response = self._initialize(client, "/mcp/")

        assert response.status_code == 299
        assert response.text == "sse"
        assert [c["method"] for c in sse.calls] == ["POST"]

    def test_browser_get_still_returns_the_info_payload(
        self, app_config, mock_llm_provider
    ):
        with self._client(app_config, mock_llm_provider) as client:
            response = client.get("/mcp", headers={"Accept": "application/json"})

        assert response.status_code == 200
        assert response.json()["transports"]["streamable_http"] == "/mcp"


class _RecordingApp:
    """ASGI app that records each scope it receives and answers 299 *name*."""

    def __init__(self, name):
        self.name = name
        self.calls = []

    async def __call__(self, scope, receive, send):
        self.calls.append(scope)
        if scope["type"] != "http":
            return
        await send(
            {
                "type": "http.response.start",
                "status": 299,
                "headers": [(b"content-type", b"text/plain")],
            }
        )
        await send({"type": "http.response.body", "body": self.name.encode()})


class TestMCPBrowserHandlerRouting:
    """Which transport MCPBrowserHandler hands each request to."""

    def _dispatch(self, scope, *, ready):
        from backend.api_host.mcp_mount import MCPBrowserHandler

        sse = _RecordingApp("sse")
        streamable = _RecordingApp("streamable")
        handler = MCPBrowserHandler(
            sse, streamable, {"tool_a": None}, streamable_ready=lambda: ready
        )
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        anyio.run(handler, scope, receive, send)
        return sse, streamable, sent

    @staticmethod
    def _http(method, path="/mcp", accept=None):
        headers = [(b"host", b"testserver")]
        if accept is not None:
            headers.append((b"accept", accept.encode()))
        return {
            "type": "http",
            "method": method,
            "path": path,
            "root_path": "/mcp",
            "headers": headers,
            "query_string": b"",
        }

    @pytest.mark.parametrize(
        "method,path,accept",
        [
            ("POST", "/mcp", "application/json, text/event-stream"),
            ("POST", "/mcp/", "application/json, text/event-stream"),
            ("DELETE", "/mcp", None),
            ("GET", "/mcp", "text/event-stream"),
        ],
    )
    def test_streamable_requests_reach_streamable_when_ready(
        self, method, path, accept
    ):
        sse, streamable, _ = self._dispatch(
            self._http(method, path, accept), ready=True
        )

        assert [c["method"] for c in streamable.calls] == [method]
        assert sse.calls == []

    @pytest.mark.parametrize(
        "method,path,accept",
        [
            ("POST", "/mcp", "application/json, text/event-stream"),
            ("POST", "/mcp/", "application/json, text/event-stream"),
            ("DELETE", "/mcp", None),
            ("GET", "/mcp", "text/event-stream"),
        ],
    )
    def test_streamable_requests_fall_back_to_sse_until_ready(
        self, method, path, accept
    ):
        sse, streamable, _ = self._dispatch(
            self._http(method, path, accept), ready=False
        )

        assert streamable.calls == []
        assert [c["method"] for c in sse.calls] == [method]

    @pytest.mark.parametrize(
        "method,path,accept",
        [
            ("GET", "/mcp/sse", "text/event-stream"),
            ("POST", "/mcp/messages/", "application/json"),
        ],
    )
    def test_legacy_subpaths_reach_sse_even_when_streamable_is_ready(
        self, method, path, accept
    ):
        sse, streamable, _ = self._dispatch(
            self._http(method, path, accept), ready=True
        )

        assert streamable.calls == []
        assert [c["path"] for c in sse.calls] == [path]

    @pytest.mark.parametrize("scope_type", ["websocket", "lifespan"])
    def test_non_http_scopes_go_to_sse_never_streamable(self, scope_type):
        scope = {"type": scope_type, "path": "/mcp", "root_path": "/mcp"}
        sse, streamable, _ = self._dispatch(scope, ready=True)

        assert streamable.calls == []
        assert [c["type"] for c in sse.calls] == [scope_type]

    def test_browser_get_documents_the_streamable_endpoints(self):
        import json

        sse, streamable, sent = self._dispatch(
            self._http("GET", "/mcp", "application/json"), ready=True
        )

        assert sse.calls == [] and streamable.calls == []
        assert sent[0]["status"] == 200
        payload = json.loads(b"".join(m.get("body", b"") for m in sent[1:]))
        assert payload["transports"] == {
            "sse_legacy": "/mcp/sse",
            "streamable_http": "/mcp",
        }
        assert set(payload["streamable_http_endpoints"]) == {"POST /mcp", "GET /mcp"}
        assert payload["available_tools"] == ["tool_a"]


class TestSSEClientDisconnect:
    def test_client_disconnect_ends_the_request_without_a_second_response(self):
        """A client closing the real SSE stream gets one response and no app error."""
        from fastapi import FastAPI
        from mcp.server.mcpserver import MCPServer

        from backend.api_host.mcp_mount import mount_mcp

        app = FastAPI()
        mount_mcp(app, MCPServer("disconnect-test"), {})
        http = TestMCPBrowserHandlerRouting._http
        scope = {**http("GET", "/mcp/sse", "text/event-stream"), "root_path": ""}
        sent = []

        async def run():
            first_event = anyio.Event()
            inbound = iter([{"type": "http.request", "body": b""}])

            async def receive():
                if (request := next(inbound, None)) is not None:
                    return request
                await first_event.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                sent.append(message)
                if message.get("body"):
                    first_event.set()

            with anyio.fail_after(10):
                await app(scope, receive, send)

        anyio.run(run)

        assert [m["status"] for m in sent if "status" in m] == [200]

    def test_only_messages_from_a_second_response_start_on_are_dropped(self):
        from backend.api_host.mcp_mount import drop_response_after_sse_disconnect

        start = {"type": "http.response.start", "status": 200, "headers": []}
        chunk = {"type": "http.response.body", "body": b"x", "more_body": True}
        sent = []

        async def inner(scope, receive, send):
            for message in (start, chunk, start, chunk):
                await send(message)

        async def send(message):
            sent.append(message)

        wrapped = drop_response_after_sse_disconnect(inner)
        anyio.run(wrapped, {"type": "http"}, None, send)

        assert sent == [start, chunk]


class TestMountRelativePath:
    """Path handling for the mounted MCP app."""

    def test_strips_the_mount_prefix(self):
        from backend.api_host.mcp_mount import _mount_relative_path

        assert _mount_relative_path({"path": "/mcp/sse", "root_path": "/mcp"}) == "/sse"

    def test_bare_mount_path_normalises_to_root(self):
        from backend.api_host.mcp_mount import _mount_relative_path

        assert _mount_relative_path({"path": "/mcp", "root_path": "/mcp"}) == "/"
        assert _mount_relative_path({"path": "/mcp/", "root_path": "/mcp"}) == "/"

    def test_survives_a_missing_root_path(self):
        from backend.api_host.mcp_mount import _mount_relative_path

        assert _mount_relative_path({"path": "/sse"}) == "/sse"

    def test_only_strips_the_mount_prefix_on_a_real_subpath(self):
        """A sibling path that merely starts with the mount prefix keeps its path.

        Stripping on a bare ``startswith`` would rewrite ``/mcp-bypass`` to
        ``-bypass`` and ``/mcpadmin/keys`` to ``admin/keys``, letting a
        non-subpath request be routed as if it belonged to the MCP mount.
        """
        from backend.api_host.mcp_mount import _mount_relative_path

        assert (
            _mount_relative_path({"path": "/mcp-bypass", "root_path": "/mcp"})
            == "/mcp-bypass"
        )
        assert (
            _mount_relative_path({"path": "/mcpadmin/keys", "root_path": "/mcp"})
            == "/mcpadmin/keys"
        )


# The mcp SDK's RequestBodyLimitMiddleware default. It is the only body-size
# guard in front of /mcp, and it caps inline base64 image_data for
# create_image_annotation well below the REST image-ingest limit.
MCP_TRANSPORT_MAX_BODY_BYTES = 4 * 1024 * 1024


def _raw_post(
    client: TestClient,
    path: str,
    chunks,
    query_string: bytes = b"",
    content_length: int | None = None,
):
    """POST *chunks* as separate ASGI body messages.

    TestClient collapses any request body into a single message, which would
    leave the SDK's streamed-body counter untested for a chunked upload. With
    *content_length* the request declares that length instead of being chunked,
    whatever the chunks actually add up to.

    Returns ``(status, body, unread)`` where *unread* counts the request body
    messages the app never pulled from ``receive``.
    """

    async def call():
        messages = [
            {"type": "http.request", "body": chunk, "more_body": True}
            for chunk in chunks
        ] + [{"type": "http.request", "body": b"", "more_body": False}]
        body_messages = len(messages)
        pulled = 0
        sent = []

        async def receive():
            nonlocal pulled
            if messages:
                pulled += 1
                return messages.pop(0)
            # Stay connected like a real client, so a streamed (SSE) response
            # is not cut short by a disconnect.
            await anyio.sleep_forever()

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": query_string,
            "headers": [
                (b"host", b"testserver"),
                (b"content-type", b"application/json"),
                (b"accept", b"application/json, text/event-stream"),
                (b"content-length", str(content_length).encode())
                if content_length is not None
                else (b"transfer-encoding", b"chunked"),
            ],
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
        }
        await client.app(scope, receive, send)
        start = next(m for m in sent if m["type"] == "http.response.start")
        body = b"".join(
            m.get("body", b"") for m in sent if m["type"] == "http.response.body"
        )
        return start["status"], body, body_messages - pulled

    return client.portal.call(call)


class TestMcpTransportBodySizeLimit:
    """Oversized bodies to either MCP transport are refused before parsing."""

    _client = TestStreamableHttpTransport._client
    _initialize = TestStreamableHttpTransport._initialize

    _SSE_MESSAGES_QUERY = "session_id=0123456789abcdef0123456789abcdef"

    def test_streamable_http_rejects_oversized_content_length(
        self, app_config, mock_llm_provider
    ):
        with self._client(app_config, mock_llm_provider) as client:
            response = client.post(
                "/mcp/",
                content=b" " * (MCP_TRANSPORT_MAX_BODY_BYTES + 1),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
            )

        assert response.status_code == 413
        assert response.text == "Request body too large"

    def test_streamable_http_rejects_oversized_chunked_body(
        self, app_config, mock_llm_provider
    ):
        chunk = b" " * (1024 * 1024)
        with self._client(app_config, mock_llm_provider) as client:
            status, body, unread = _raw_post(client, "/mcp/", [chunk] * 8)

        assert status == 413
        assert body == b"Request body too large"
        # Refused at the fifth 1 MiB chunk, the first to push the running
        # total past the 4 MiB cap: three chunks plus the terminator unread.
        assert unread == 4

    def test_sse_messages_rejects_oversized_content_length(
        self, app_config, mock_llm_provider
    ):
        with self._client(app_config, mock_llm_provider) as client:
            response = client.post(
                f"/mcp/messages/?{self._SSE_MESSAGES_QUERY}",
                content=b" " * (MCP_TRANSPORT_MAX_BODY_BYTES + 1),
                headers={"Content-Type": "application/json"},
            )

        assert response.status_code == 413
        assert response.text == "Request body too large"

    def test_sse_messages_rejects_oversized_chunked_body(
        self, app_config, mock_llm_provider
    ):
        chunk = b" " * (1024 * 1024)
        with self._client(app_config, mock_llm_provider) as client:
            status, body, unread = _raw_post(
                client,
                "/mcp/messages/",
                [chunk] * 8,
                query_string=self._SSE_MESSAGES_QUERY.encode(),
            )

        assert status == 413
        assert body == b"Request body too large"
        assert unread == 4

    def test_streamable_http_rejects_on_declared_length_alone(
        self, app_config, mock_llm_provider
    ):
        """An oversized Content-Length is refused before any body is read."""
        with self._client(app_config, mock_llm_provider) as client:
            status, body, unread = _raw_post(
                client,
                "/mcp/",
                [b"{}"],
                content_length=MCP_TRANSPORT_MAX_BODY_BYTES + 1,
            )

        assert status == 413
        assert body == b"Request body too large"
        assert unread == 2

    def test_sse_messages_rejects_on_declared_length_alone(
        self, app_config, mock_llm_provider
    ):
        with self._client(app_config, mock_llm_provider) as client:
            status, body, unread = _raw_post(
                client,
                "/mcp/messages/",
                [b"{}"],
                query_string=self._SSE_MESSAGES_QUERY.encode(),
                content_length=MCP_TRANSPORT_MAX_BODY_BYTES + 1,
            )

        assert status == 413
        assert body == b"Request body too large"
        assert unread == 2

    @staticmethod
    def _pad_to_limit(message: bytes) -> bytes:
        return message + b" " * (MCP_TRANSPORT_MAX_BODY_BYTES - len(message))

    _AT_LIMIT_INITIALIZE = (
        b'{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": '
        b'{"protocolVersion": "2025-03-26", "capabilities": {}, '
        b'"clientInfo": {"name": "test", "version": "1.0"}}}'
    )

    def test_streamable_http_accepts_a_body_at_the_limit(
        self, app_config, mock_llm_provider
    ):
        """A call padded to exactly the cap still initializes normally."""
        padded = self._pad_to_limit(self._AT_LIMIT_INITIALIZE)
        with self._client(app_config, mock_llm_provider) as client:
            response = client.post(
                "/mcp/",
                content=padded,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
            )

        assert response.status_code == 200
        assert response.headers.get("mcp-session-id")
        assert '"protocolVersion"' in response.text

    def test_streamable_http_accepts_a_chunked_body_at_the_limit(
        self, app_config, mock_llm_provider
    ):
        padded = self._pad_to_limit(self._AT_LIMIT_INITIALIZE)
        step = 1024 * 1024
        chunks = [padded[i : i + step] for i in range(0, len(padded), step)]
        assert len(chunks) == 4
        with self._client(app_config, mock_llm_provider) as client:
            status, body, _ = _raw_post(client, "/mcp/", chunks)

        assert status == 200
        assert b'"protocolVersion"' in body

    def test_sse_messages_passes_a_body_at_the_limit_to_the_transport(
        self, app_config, mock_llm_provider
    ):
        padded = self._pad_to_limit(b'{"jsonrpc": "2.0", "id": 1, "method": "ping"}')
        with self._client(app_config, mock_llm_provider) as client:
            response = client.post(
                f"/mcp/messages/?{self._SSE_MESSAGES_QUERY}",
                content=padded,
                headers={"Content-Type": "application/json"},
            )

        assert response.status_code == 404
        assert "session" in response.text.lower()

    def test_sse_messages_passes_a_normal_body_to_the_transport(
        self, app_config, mock_llm_provider
    ):
        """A small body reaches the message handler, which then looks up the session."""
        with self._client(app_config, mock_llm_provider) as client:
            response = client.post(
                f"/mcp/messages/?{self._SSE_MESSAGES_QUERY}",
                json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            )

        assert response.status_code == 404
        assert "session" in response.text.lower()


def test_requirements_pin_an_mcp_release_with_the_transport_body_limit():
    """mcp < 1.29.1 has no body-size guard on either transport."""
    requirements = (
        Path(__file__).resolve().parents[2] / "requirements.txt"
    ).read_text()
    pins = [
        line.split("#")[0].strip()
        for line in requirements.splitlines()
        if line.split("#")[0].strip().startswith("mcp")
        and line.split("#")[0].strip()[3:4] in ("=", ">", "<", "~", "!", "")
    ]
    assert pins == ["mcp>=2.3.0,<2.4"]
