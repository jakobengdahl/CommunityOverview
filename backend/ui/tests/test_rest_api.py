# covers: backend/ui/rest_api.py, backend/ui/chat_logic.py
"""
Tests for UI Backend REST API.

Verifies that:
- /ui/chat endpoint works correctly
- /ui/upload endpoint handles files properly
- Graph mutations go through GraphService
"""

import io
import pytest

# The chat add_nodes tool keeps a UUID id and replaces any other.
CHAT_ADDED_ID = "b2a7e4c1-9f3d-4c8e-a6b5-0d1e2f3a4b5c"


class TestChatEndpoint:
    """Tests for /ui/chat endpoint."""

    def test_chat_endpoint_returns_response(self, fastapi_test_client):
        """POST /ui/chat should return LLM response."""
        client, mock_llm, _ = fastapi_test_client

        mock_llm.mock_tool_calls = []
        mock_llm.mock_text_response = "Hello! How can I help you with the graph?"

        response = client.post(
            "/ui/chat", json={"messages": [{"role": "user", "content": "Hello"}]}
        )

        assert response.status_code == 200
        data = response.json()
        assert "content" in data
        assert "Hello" in data["content"] or "help" in data["content"].lower()

    def test_chat_endpoint_with_tool_call(self, fastapi_test_client):
        """POST /ui/chat should handle tool calls."""
        client, mock_llm, graph_service = fastapi_test_client

        # Add a test node first
        graph_service.add_nodes(
            nodes=[
                {
                    "id": "api-test-1",
                    "name": "API Test Node",
                    "type": "Actor",
                    "description": "Test",
                }
            ],
            edges=[],
        )

        mock_llm.mock_tool_calls = [
            {"name": "search_graph", "input": {"query": "API Test"}}
        ]
        mock_llm.mock_text_response = "Found the API Test Node."

        response = client.post(
            "/ui/chat",
            json={"messages": [{"role": "user", "content": "Search for API Test"}]},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["toolUsed"] == "search_graph"
        assert data["toolResult"] is not None

    def test_chat_endpoint_adds_nodes_via_graph_service(self, fastapi_test_client):
        """POST /ui/chat should add nodes through GraphService."""
        client, mock_llm, graph_service = fastapi_test_client

        mock_llm.mock_tool_calls = [
            {
                "name": "add_nodes",
                "input": {
                    "nodes": [
                        {
                            "id": CHAT_ADDED_ID,
                            "name": "Chat Added Node",
                            "type": "Initiative",
                            "description": "Added via chat",
                        }
                    ],
                    "edges": [],
                },
            }
        ]
        mock_llm.mock_text_response = "Added the node."

        response = client.post(
            "/ui/chat",
            json={"messages": [{"role": "user", "content": "Add a new initiative"}]},
        )

        assert response.status_code == 200

        # Verify node was added to GraphService
        result = graph_service.get_node_details(CHAT_ADDED_ID)
        assert result["success"]
        assert result["node"]["name"] == "Chat Added Node"


class TestSimpleChatEndpoint:
    """Tests for /ui/chat/simple endpoint."""

    def test_simple_chat_endpoint(self, fastapi_test_client):
        """POST /ui/chat/simple should work with just a message."""
        client, mock_llm, _ = fastapi_test_client

        mock_llm.mock_tool_calls = []
        mock_llm.mock_text_response = "Here are the graph statistics..."

        response = client.post(
            "/ui/chat/simple", json={"message": "What are the graph stats?"}
        )

        assert response.status_code == 200
        data = response.json()
        assert "content" in data


class TestUploadEndpoint:
    """Tests for /ui/upload endpoint."""

    def test_upload_text_file(self, fastapi_test_client):
        """POST /ui/upload should handle text files."""
        client, mock_llm, _ = fastapi_test_client

        mock_llm.mock_tool_calls = []
        mock_llm.mock_text_response = "The document discusses testing."

        # Create a test file
        file_content = b"This is a test document about software testing."

        response = client.post(
            "/ui/upload",
            files={"file": ("test.txt", io.BytesIO(file_content), "text/plain")},
            data={"analyze": "true", "message": "What is this about?"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["success"]
        assert "test" in data["text"].lower()

    def test_upload_with_analysis(self, fastapi_test_client):
        """POST /ui/upload with analyze=true should include chat response."""
        client, mock_llm, _ = fastapi_test_client

        mock_llm.mock_tool_calls = []
        mock_llm.mock_text_response = "This document describes a software project."

        file_content = b"Project Alpha: A new software initiative for digitalization."

        response = client.post(
            "/ui/upload",
            files={"file": ("project.txt", io.BytesIO(file_content), "text/plain")},
            data={"analyze": "true"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["success"]
        assert data["chat_response"] is not None
        assert "content" in data["chat_response"]

    def test_upload_extract_only(self, fastapi_test_client):
        """POST /ui/upload/extract should only extract text."""
        client, _, _ = fastapi_test_client

        file_content = b"Just extracting this text."

        response = client.post(
            "/ui/upload/extract",
            files={"file": ("extract.txt", io.BytesIO(file_content), "text/plain")},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["success"]
        assert "extracting" in data["text"].lower()
        # Should not have chat_response since we're only extracting
        assert "chat_response" not in data

    def test_upload_endpoints_return_the_uploaded_filename(self, fastapi_test_client):
        """Both upload endpoints echo the user's filename, not the storage name."""
        client, mock_llm, _ = fastapi_test_client
        mock_llm.mock_tool_calls = []
        mock_llm.mock_text_response = "ok"

        for path, data in (
            ("/ui/upload/extract", {}),
            ("/ui/upload", {"analyze": "false"}),
        ):
            response = client.post(
                path,
                files={
                    "file": ("my notes.txt", io.BytesIO(b"Some text."), "text/plain")
                },
                data=data,
            )
            assert response.status_code == 200, path
            assert response.json()["filename"] == "my notes.txt", path

    def test_upload_failures_return_the_uploaded_filename(self, fastapi_test_client):
        """A rejected upload and a failed extraction both name the user's file."""
        from unittest.mock import patch

        client, _, _ = fastapi_test_client

        def post(path, name):
            response = client.post(
                path,
                files={"file": (name, io.BytesIO(b"Some text."), "text/plain")},
                data={"analyze": "false"},
            )
            assert response.status_code == 200, (path, name)
            body = response.json()
            assert body["success"] is False, (path, name)
            return body

        for path in ("/ui/upload", "/ui/upload/extract"):
            rejected = post(path, "old notes.xyz")
            assert "unsupported" in rejected["error"].lower(), path
            assert rejected["filename"] == "old notes.xyz", path

            with patch(
                "backend.ui.document_service.DocumentProcessor.extract_text",
                side_effect=ValueError("broken"),
            ):
                failed = post(path, "my notes.txt")
            assert "broken" in failed["error"], path
            assert failed["filename"] == "my notes.txt", path

    def test_upload_unsupported_format(self, fastapi_test_client):
        """POST /ui/upload should reject unsupported formats."""
        client, _, _ = fastapi_test_client

        file_content = b"Some binary content"

        response = client.post(
            "/ui/upload",
            files={
                "file": (
                    "test.xyz",
                    io.BytesIO(file_content),
                    "application/octet-stream",
                )
            },
            data={"analyze": "false"},
        )

        assert response.status_code == 200
        data = response.json()
        assert not data["success"]
        assert "unsupported" in data["error"].lower()


class TestInfoEndpoints:
    """Tests for info endpoints."""

    def test_info_endpoint(self, fastapi_test_client):
        """GET /ui/info should return service info."""
        client, _, _ = fastapi_test_client

        response = client.get("/ui/info")

        assert response.status_code == 200
        data = response.json()
        assert "provider" in data
        assert "available_tools" in data
        assert "graph_stats" in data

    def test_supported_formats_endpoint(self, fastapi_test_client):
        """GET /ui/supported-formats should return supported formats."""
        client, _, _ = fastapi_test_client

        response = client.get("/ui/supported-formats")

        assert response.status_code == 200
        data = response.json()
        assert "formats" in data
        assert ".pdf" in data["formats"]
        assert ".txt" in data["formats"]


class TestGraphServiceRouting:
    """Tests verifying all graph operations go through GraphService."""

    def test_chat_search_uses_graph_service(self, fastapi_test_client):
        """Search operations should use GraphService."""
        client, mock_llm, graph_service = fastapi_test_client

        # Add node via GraphService
        graph_service.add_nodes(
            nodes=[
                {
                    "id": "routing-test-1",
                    "name": "Routing Test",
                    "type": "Actor",
                    "description": "Test",
                }
            ],
            edges=[],
        )

        # Search via chat
        mock_llm.mock_tool_calls = [
            {"name": "search_graph", "input": {"query": "Routing Test"}}
        ]
        mock_llm.mock_text_response = "Found the node."

        response = client.post(
            "/ui/chat",
            json={"messages": [{"role": "user", "content": "Search Routing Test"}]},
        )

        assert response.status_code == 200
        data = response.json()
        # Tool result should contain the node we added (check for nodes list or total)
        tool_result = data["toolResult"]
        assert (
            tool_result.get("total", 0) >= 1 or len(tool_result.get("nodes", [])) >= 1
        )

    def test_chat_update_uses_graph_service(self, fastapi_test_client):
        """Update operations should use GraphService."""
        client, mock_llm, graph_service = fastapi_test_client

        # Add node
        graph_service.add_nodes(
            nodes=[
                {
                    "id": "update-test-1",
                    "name": "Update Test",
                    "type": "Actor",
                    "description": "Original",
                }
            ],
            edges=[],
        )

        # Update via chat
        mock_llm.mock_tool_calls = [
            {
                "name": "update_node",
                "input": {
                    "node_id": "update-test-1",
                    "updates": {"description": "Updated via chat"},
                },
            }
        ]
        mock_llm.mock_text_response = "Updated."

        response = client.post(
            "/ui/chat",
            json={"messages": [{"role": "user", "content": "Update the node"}]},
        )

        assert response.status_code == 200

        # Verify update via GraphService
        result = graph_service.get_node_details("update-test-1")
        assert result["node"]["description"] == "Updated via chat"

    def test_chat_delete_uses_graph_service(self, fastapi_test_client):
        """Delete operations should use GraphService."""
        client, mock_llm, graph_service = fastapi_test_client

        # Add node
        graph_service.add_nodes(
            nodes=[
                {
                    "id": "delete-test-1",
                    "name": "Delete Test",
                    "type": "Actor",
                    "description": "To delete",
                }
            ],
            edges=[],
        )

        # Verify it exists
        assert graph_service.get_node_details("delete-test-1")["success"]

        # Delete via chat
        mock_llm.mock_tool_calls = [
            {
                "name": "delete_nodes",
                "input": {"node_ids": ["delete-test-1"], "confirmed": True},
            }
        ]
        mock_llm.mock_text_response = "Deleted."

        response = client.post(
            "/ui/chat",
            json={"messages": [{"role": "user", "content": "Delete the node"}]},
        )

        assert response.status_code == 200

        # Verify deletion via GraphService
        result = graph_service.get_node_details("delete-test-1")
        assert not result["success"]


class TestVisualizationContextEndpoint:
    """Tests for visible_node_ids / selected_node_ids in /ui/chat."""

    def test_chat_visible_node_ids_reach_system_prompt(self, fastapi_test_client):
        """visible_node_ids should appear in the system prompt seen by the LLM."""
        client, mock_llm, _ = fastapi_test_client

        mock_llm.mock_tool_calls = []
        mock_llm.mock_text_response = "I can see those nodes."

        response = client.post(
            "/ui/chat",
            json={
                "messages": [{"role": "user", "content": "what do I see?"}],
                "visible_node_ids": ["node-a", "node-b"],
                "selected_node_ids": [],
            },
        )

        assert response.status_code == 200
        assert mock_llm.received_system_prompts, "LLM was never called"
        prompt = mock_llm.received_system_prompts[0]
        assert "CURRENT VISUALIZATION STATE" in prompt
        assert "node-a" in prompt
        assert "Nodes currently displayed: 2" in prompt

    def test_chat_without_canvas_fields_still_works(self, fastapi_test_client):
        """POST /ui/chat without canvas fields should not inject the state block."""
        client, mock_llm, _ = fastapi_test_client

        mock_llm.mock_tool_calls = []
        mock_llm.mock_text_response = "Sure!"

        response = client.post(
            "/ui/chat",
            json={
                "messages": [{"role": "user", "content": "hello"}],
            },
        )

        assert response.status_code == 200
        assert mock_llm.received_system_prompts, "LLM was never called"
        assert "CURRENT VISUALIZATION STATE" not in mock_llm.received_system_prompts[0]


def test_stream_reports_rounds_and_tools_without_intermediate_content(
    fastapi_test_client,
):
    """Progress exposes only step metadata, followed by the ordinary response."""
    import json

    client, llm, _ = fastapi_test_client
    llm.mock_tool_calls = [{"name": "search_graph", "input": {"query": "example"}}]
    response = client.post(
        "/ui/chat/stream", json={"messages": [{"role": "user", "content": "search"}]}
    )
    steps = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert steps[:-1] == [
        {"kind": "llm_started", "round": 1},
        {"kind": "tool_started", "tool": "search_graph"},
        {"kind": "tool_finished", "tool": "search_graph"},
        {"kind": "llm_started", "round": 2},
    ]
    assert steps[-1]["kind"] == "chat_finished"
    assert steps[-1]["response"]["content"] == llm.mock_text_response
    assert steps[-1]["response"]["toolUsed"] == "search_graph"


def test_stream_finishes_after_one_provider_timeout(fastapi_test_client, monkeypatch):
    """A timed-out first round ends the stream without another provider call."""
    import json
    from unittest.mock import Mock
    from backend.ui.chat_logic import _TIMEOUT_MESSAGE

    client, llm, _ = fastapi_test_client
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "12")
    llm.create_completion = Mock(side_effect=TimeoutError())
    response = client.post(
        "/ui/chat/stream", json={"messages": [{"role": "user", "content": "hello"}]}
    )
    steps = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert llm.create_completion.call_count == 1
    assert [step["kind"] for step in steps] == ["llm_started", "chat_finished"]
    assert steps[-1]["response"]["content"] == _TIMEOUT_MESSAGE.format(seconds=12)


def test_stream_encodes_tool_results_like_non_streaming_chat():
    """Nested datetime and UUID tool values retain the ordinary JSON encoding."""
    import json
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from uuid import UUID

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.ui.rest_api import create_ui_router

    result = {
        "content": "Found the record.",
        "toolUsed": "search_graph",
        "toolResult": {
            "records": [
                {
                    "created": datetime(2026, 11, 4, 12, 30, tzinfo=timezone.utc),
                    "id": UUID("12345678-1234-5678-1234-567812345678"),
                }
            ]
        },
    }
    app = FastAPI()
    app.include_router(
        create_ui_router(SimpleNamespace(process_message=lambda **kwargs: result))
    )
    with TestClient(app) as client:
        payload = {"messages": [{"role": "user", "content": "search"}]}
        ordinary = client.post("/chat", json=payload)
        streamed = client.post("/chat/stream", json=payload)

    assert ordinary.status_code == streamed.status_code == 200
    steps = [
        json.loads(line[6:])
        for line in streamed.text.splitlines()
        if line.startswith("data: ")
    ]
    assert steps == [{"kind": "chat_finished", "response": ordinary.json()}]
    assert steps[0]["response"]["toolResult"]["records"] == [
        {
            "created": "2026-11-04T12:30:00Z",
            "id": "12345678-1234-5678-1234-567812345678",
        }
    ]


@pytest.mark.parametrize("after_progress", [False, True])
@pytest.mark.parametrize("failure", ["runtime", "http"])
def test_stream_error_preserves_non_streaming_status_and_payload(
    after_progress, failure
):
    """Failures before or after progress retain the ordinary endpoint's error."""
    import json
    from types import SimpleNamespace

    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    from backend.ui.chat_logic import _report_step
    from backend.ui.rest_api import create_ui_router

    def process_message(**kwargs):
        if after_progress:
            _report_step("llm_started", round=1)
            _report_step("tool_started", tool="search_graph")
        if failure == "http":
            raise HTTPException(status_code=403, detail="private tool detail")
        raise RuntimeError("private provider detail")

    app = FastAPI()
    app.include_router(
        create_ui_router(SimpleNamespace(process_message=process_message))
    )
    with TestClient(app) as client:
        payload = {"messages": [{"role": "user", "content": "search"}]}
        ordinary = client.post("/chat", json=payload)
        streamed = client.post("/chat/stream", json=payload)
    steps = [
        json.loads(line[6:])
        for line in streamed.text.splitlines()
        if line.startswith("data: ")
    ]
    assert ordinary.status_code == 500
    assert ordinary.json() == {"detail": "Internal server error"}
    assert steps[-1] == {
        "kind": "error",
        "status": ordinary.status_code,
        "response": ordinary.json(),
    }
    assert steps[:-1] == (
        [
            {"kind": "llm_started", "round": 1},
            {"kind": "tool_started", "tool": "search_graph"},
        ]
        if after_progress
        else []
    )
    assert "private" not in streamed.text


@pytest.mark.asyncio
async def test_stream_keeps_loop_live_and_worker_finishes_after_disconnect(monkeypatch):
    """Idle streams send heartbeats and disconnects leave the worker running."""
    import asyncio
    import threading
    from types import SimpleNamespace

    from starlette.requests import Request
    from backend.ui.rest_api import ChatRequest, create_ui_router

    release = threading.Event()
    finished = threading.Event()

    def process_message(**kwargs):
        try:
            assert release.wait(3)
            return {"content": "answer"}
        finally:
            finished.set()

    monkeypatch.setattr("backend.ui.rest_api.CHAT_KEEPALIVE_SECONDS", 0.01)
    router = create_ui_router(SimpleNamespace(process_message=process_message))
    endpoint = next(
        route.endpoint for route in router.routes if route.path == "/chat/stream"
    )
    response = await endpoint(
        ChatRequest(messages=[]), Request({"type": "http", "headers": []})
    )
    iterator = response.body_iterator
    try:
        await anext(iterator)
        await asyncio.wait_for(anext(iterator), 1)
        assert not finished.is_set()
        await iterator.aclose()
        release.set()
        assert await asyncio.to_thread(finished.wait, 1)
        await asyncio.sleep(0)
    finally:
        release.set()
        await iterator.aclose()


@pytest.mark.asyncio
async def test_concurrent_streams_only_receive_their_own_steps():
    """Concurrent chats on one service isolate progress callbacks."""
    import asyncio
    import json
    import threading
    from types import SimpleNamespace

    from starlette.requests import Request
    from backend.ui.chat_logic import _report_step
    from backend.ui.rest_api import ChatRequest, create_ui_router

    barrier = threading.Barrier(2, timeout=3)

    def process_message(messages, **kwargs):
        barrier.wait()
        _report_step("tool_started", tool=messages[0]["content"])
        return {"content": "answer"}

    router = create_ui_router(SimpleNamespace(process_message=process_message))
    endpoint = next(
        route.endpoint for route in router.routes if route.path == "/chat/stream"
    )

    async def collect(name):
        response = await endpoint(
            ChatRequest(messages=[{"role": "user", "content": name}]),
            Request({"type": "http", "headers": []}),
        )
        return [
            json.loads(frame[6:])
            async for frame in response.body_iterator
            if frame.startswith("data: ")
        ]

    first, second = await asyncio.wait_for(
        asyncio.gather(collect("a"), collect("b")), 4
    )
    assert first[0] == {"kind": "tool_started", "tool": "a"}
    assert second[0] == {"kind": "tool_started", "tool": "b"}
    assert [len(first), len(second)] == [2, 2]


@pytest.mark.parametrize("reasoning", [None, "", "x" * 12001])
def test_reasoning_is_capped_request_local_display_metadata(reasoning, monkeypatch):
    """Only separate reasoning reaches progress; response and prompts stay intact."""
    from types import SimpleNamespace
    from unittest.mock import Mock
    from backend.llm.llm_providers import LLMResponse
    from backend.ui.chat_logic import (
        MAX_REASONING_CHARS_PER_ROUND,
        _chat_completion,
        report_chat_progress,
    )

    response = LLMResponse(
        content=[{"type": "text", "text": "<think>ordinary answer</think>"}],
        stop_reason="end_turn",
        raw_response=SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(reasoning_content=reasoning))
            ]
        ),
    )
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "600")
    provider = Mock()
    provider.create_completion.return_value = response
    messages = [{"role": "user", "content": "question"}]
    events = []
    with report_chat_progress(events.append):
        assert _chat_completion(provider, messages=messages) is response
        assert _chat_completion(provider, messages=messages) is response
    assert [event for event in events if event["kind"] == "reasoning"] == (
        [
            {
                "kind": "reasoning",
                "round": n,
                "text": reasoning[:MAX_REASONING_CHARS_PER_ROUND],
            }
            for n in (1, 2)
        ]
        if reasoning
        else []
    )
    before = list(events)
    assert _chat_completion(provider, messages=messages) is response
    assert events == before
    assert all(
        call.kwargs == {"messages": messages, "timeout_seconds": 600}
        for call in provider.create_completion.call_args_list
    )
    assert messages == [{"role": "user", "content": "question"}]
