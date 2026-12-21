# covers: backend/service/rest_api.py
"""
Tests for the shared-session REST endpoints under /api/sessions (steps 1 & 3).

Covers the CRUD surface, node-ref resolution (?resolve=true), the ops endpoint
with its conflict/error semantics, and id validation. The realtime SSE stream is
exercised at the unit level in test_session_manager.py; here we assert the HTTP
contract of the request/response endpoints.
"""

import base64
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from starlette.requests import Request

from backend.core.session_manager import RateLimited, SessionManager, SessionNotFound
from backend.service import rest_api as rest_api_module
from backend.service.rest_api import _MAX_IMAGE_INGEST_BODY_BYTES


class TestSessionCrud:
    @pytest.mark.parametrize("base", [None, "/root?view=old&collect=kiosk&node=n"])
    def test_create_and_get(self, test_app: TestClient, monkeypatch, base):
        from backend.config.config_loader import PUBLIC_BASE_URL_ENV, build_session_url

        if base is None:
            monkeypatch.delenv(PUBLIC_BASE_URL_ENV, raising=False)
        else:
            monkeypatch.setenv(PUBLIC_BASE_URL_ENV, base)
        resp = test_app.post("/api/sessions", json={"name": "My session"})
        assert resp.status_code == 200
        body = resp.json()
        sid = body["id"]
        assert body["name"] == "My session"
        assert body["state"]["node_refs"] == []
        assert body["roster"] == []

        got = test_app.get(f"/api/sessions/{sid}")
        assert got.status_code == 200
        assert got.json()["id"] == sid
        assert (
            body["session_url"] == got.json()["session_url"] == build_session_url(sid)
        )
        if base is not None:
            assert got.json()["session_url"] == f"/root?session={sid}"
        listed = test_app.get("/api/sessions").json()["sessions"]
        item = next(item for item in listed if item["id"] == sid)
        assert item["session_url"] == build_session_url(sid)
        # The GET opened the empty session: empty-session cleanup's clock restarts.
        assert body["opened_at"] is None and item["opened_at"] is not None

    def test_list_sessions(self, test_app: TestClient, monkeypatch):
        a = test_app.post("/api/sessions", json={"name": "a"}).json()["id"]
        b = test_app.post("/api/sessions", json={"name": "b"}).json()["id"]
        listed = test_app.get("/api/sessions").json()["sessions"]
        ids = {s["id"] for s in listed}
        assert {a, b} <= ids

        from backend.service import access
        from backend.config.config_loader import PUBLIC_BASE_URL_ENV

        monkeypatch.setenv(PUBLIC_BASE_URL_ENV, "/app")
        original = access.authorize_graph_access

        def authorize(hook, **kwargs):
            if (
                kwargs.get("target") == "get_visualization_session"
                and kwargs.get("session_id") == b
            ):
                return {"message": "denied"}
            return original(hook, **kwargs)

        monkeypatch.setattr(access, "authorize_graph_access", authorize)
        listed = test_app.get("/api/sessions").json()["sessions"]
        assert a in {item["id"] for item in listed}
        assert b not in {item["id"] for item in listed}
        assert (
            test_app.get(f"/api/sessions/{a}").json()["session_url"]
            == f"/app?session={a}"
        )
        assert test_app.get(f"/api/sessions/{b}").json()["session_url"] is None
        assert (
            test_app.patch(f"/api/sessions/{b}", json={"name": "b"}).json()[
                "session_url"
            ]
            is None
        )

        def deny_listing(hook, **kwargs):
            if kwargs.get("target") == "list_visualization_sessions":
                return {"message": "listing denied"}
            return authorize(hook, **kwargs)

        monkeypatch.setattr(access, "authorize_graph_access", deny_listing)
        response = test_app.get("/api/sessions")
        assert response.status_code == 403
        assert response.json()["detail"] == "listing denied"

    def test_rename(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        resp = test_app.patch(f"/api/sessions/{sid}", json={"name": "renamed"})
        assert resp.status_code == 200
        assert resp.json()["name"] == "renamed"

    def test_rename_missing_session_returns_404(
        self, test_app: TestClient, monkeypatch
    ):
        async def missing(*args, **kwargs):
            raise SessionNotFound()

        monkeypatch.setattr(
            test_app.app.state.session_manager, "rename_session", missing
        )
        resp = test_app.patch(
            "/api/sessions/9999-9997-0000-0000", json={"name": "renamed"}
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "session not found"

    def test_rename_materialises_a_session_that_was_never_created(
        self, test_app: TestClient
    ):
        """R7: PATCH for an id that only exists client-side (never POSTed) must
        materialise it rather than 404, or the name is lost once it later saves
        with a null server name."""
        sid = "9999-9997-0000-0000"
        resp = test_app.patch(f"/api/sessions/{sid}", json={"name": "renamed"})
        assert resp.status_code == 200
        assert resp.json()["name"] == "renamed"
        assert test_app.get(f"/api/sessions/{sid}").status_code == 200

    def test_delete(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        resp = test_app.delete(f"/api/sessions/{sid}")
        assert resp.status_code == 200
        assert resp.json()["deleted"] is True
        assert test_app.get(f"/api/sessions/{sid}").status_code == 404

    def test_get_unknown_returns_404(self, test_app: TestClient):
        assert test_app.get("/api/sessions/9999-9999-0000-0000").status_code == 404

    def test_invalid_id_returns_400(self, test_app: TestClient):
        assert test_app.get("/api/sessions/not-valid").status_code == 400


class TestSessionStreamAuthBypass:
    def test_shared_session_stream_bypass_is_anchored_to_api_prefix(
        self, temp_graph_file, temp_static_dirs, tmp_path
    ):
        from backend.api_host import AppConfig, create_app

        web_path, widget_path = temp_static_dirs
        config = AppConfig(
            graph_file=temp_graph_file,
            web_static_path=web_path,
            widget_static_path=widget_path,
            sessions_dir=str(tmp_path / "sessions"),
            auth_enabled=True,
            auth_password="password",
        )
        client = TestClient(create_app(config))

        response = client.get("/admin/api/sessions/1234-5678-0000-0000/stream")

        assert response.status_code == 401


class TestSessionLookupRateLimit:
    """The auth-bypassed lookup endpoints throttle id-guessing brute force."""

    def _shrink_bucket(self, test_app: TestClient, capacity: float) -> None:
        from backend.core.session_manager import _TokenBucket

        mgr = test_app.app.state.session_manager
        mgr._lookup_bucket = _TokenBucket(capacity, 0.0)

    def test_get_session_returns_429_when_exhausted(self, test_app: TestClient):
        # One token: the first valid-format guess passes (404), the next is 429.
        self._shrink_bucket(test_app, capacity=1)
        assert test_app.get("/api/sessions/9999-9999-0000-0000").status_code == 404
        assert test_app.get("/api/sessions/9999-9998-0000-0000").status_code == 429

    def test_stream_handshake_returns_429_when_exhausted(self, test_app: TestClient):
        # Zero tokens so the handshake is rejected before the SSE generator
        # (which never returns) starts — a valid id that passed would block.
        self._shrink_bucket(test_app, capacity=0)
        resp = test_app.get(
            "/api/sessions/1234-5678-0000-0000/stream", params={"client_id": "c1"}
        )
        assert resp.status_code == 429

    def test_rate_limit_keys_on_real_client_behind_proxy(
        self, temp_graph_file, temp_static_dirs, tmp_path
    ):
        """With a trusted proxy, each real client gets its own budget and a
        client cannot spoof X-Forwarded-For to mint a fresh one."""
        from backend.api_host import create_app, AppConfig
        from backend.core.session_manager import _TokenBucket

        web_path, widget_path = temp_static_dirs
        config = AppConfig(
            graph_file=temp_graph_file,
            web_static_path=web_path,
            widget_static_path=widget_path,
            sessions_dir=str(tmp_path / "sessions"),
            auth_enabled=False,
            trusted_proxy_hops=1,
        )
        app = create_app(config)
        app.state.session_manager._lookup_bucket = _TokenBucket(1.0, 0.0)
        client = TestClient(app)

        # Real client A (last entry, added by the trusted proxy) — first guess ok.
        assert (
            client.get(
                "/api/sessions/9999-9999-0000-0000",
                headers={"X-Forwarded-For": "1.1.1.1"},
            ).status_code
            == 404
        )
        # Client B — a different real IP has an independent bucket.
        assert (
            client.get(
                "/api/sessions/9999-9998-0000-0000",
                headers={"X-Forwarded-For": "2.2.2.2"},
            ).status_code
            == 404
        )
        # Client A again — its bucket is now exhausted.
        assert (
            client.get(
                "/api/sessions/9999-9997-0000-0000",
                headers={"X-Forwarded-For": "1.1.1.1"},
            ).status_code
            == 429
        )
        # A spoofed leading entry does not change A's key, so still throttled.
        assert (
            client.get(
                "/api/sessions/9999-9996-0000-0000",
                headers={"X-Forwarded-For": "9.9.9.9, 1.1.1.1"},
            ).status_code
            == 429
        )


class TestLegacyStreamRateLimit:
    """The legacy /sessions/{id}/stream endpoint applies the same lookup rate limit."""

    @staticmethod
    def _shrink_bucket(test_app: TestClient, capacity: float) -> None:
        from backend.core.session_manager import _TokenBucket

        mgr = test_app.app.state.session_manager
        mgr._lookup_bucket = _TokenBucket(capacity, 0.0)

    @staticmethod
    def _stub_legacy_stream(test_app: TestClient) -> None:
        async def _single_event_stream(_session_id):
            yield {"type": "ping"}

        test_app.app.state.session_registry.stream = _single_event_stream

    def test_legacy_stream_returns_429_when_exhausted(self, test_app: TestClient):
        self._shrink_bucket(test_app, capacity=0)
        resp = test_app.get("/sessions/1234-5678-0000-0000/stream")
        assert resp.status_code == 429

    def test_legacy_stream_returns_429_when_bucket_was_spent_by_api_lookup(
        self, test_app: TestClient
    ):
        self._shrink_bucket(test_app, capacity=1)
        assert test_app.get("/api/sessions/9999-9999-0000-0000").status_code == 404
        assert test_app.get("/sessions/1234-5678-0000-0000/stream").status_code == 429

    def test_legacy_stream_allows_request_within_budget(self, test_app: TestClient):
        self._shrink_bucket(test_app, capacity=1)
        self._stub_legacy_stream(test_app)
        resp = test_app.get("/sessions/1234-5678-0000-0000/stream")
        assert resp.status_code == 200

    def test_legacy_stream_rate_limit_keys_on_real_client_behind_proxy(
        self, temp_graph_file, temp_static_dirs, tmp_path
    ):
        """Per-IP budget applies; clients cannot spoof X-Forwarded-For."""
        import os
        from unittest.mock import patch
        from backend.api_host import create_app, AppConfig
        from backend.core.session_manager import _TokenBucket

        web_path, widget_path = temp_static_dirs
        config = AppConfig(
            graph_file=temp_graph_file,
            web_static_path=web_path,
            widget_static_path=widget_path,
            sessions_dir=str(tmp_path / "sessions"),
            auth_enabled=False,
            trusted_proxy_hops=1,
        )
        with patch("backend.ui.chat_logic.create_provider"):
            with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key"}):
                app = create_app(config)
        app.state.session_manager._lookup_bucket = _TokenBucket(1.0, 0.0)

        async def _single_event_stream(_session_id):
            yield {"type": "ping"}

        app.state.session_registry.stream = _single_event_stream
        client = TestClient(app)

        assert (
            client.get(
                "/sessions/1111-1111-0000-0000/stream",
                headers={"X-Forwarded-For": "1.1.1.1"},
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/sessions/2222-2222-0000-0000/stream",
                headers={"X-Forwarded-For": "2.2.2.2"},
            ).status_code
            == 200
        )
        # Client A is now exhausted.
        assert (
            client.get(
                "/sessions/3333-3333-0000-0000/stream",
                headers={"X-Forwarded-For": "1.1.1.1"},
            ).status_code
            == 429
        )
        # Spoofed leading entry doesn't change A's key — still throttled.
        assert (
            client.get(
                "/sessions/4444-4444-0000-0000/stream",
                headers={"X-Forwarded-For": "9.9.9.9, 1.1.1.1"},
            ).status_code
            == 429
        )


class TestSessionOps:
    def test_apply_ops_updates_state(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        resp = test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c1",
                "base_seq": 0,
                "ops": [
                    {"op": "nodes_added", "node_ids": ["node-1", "node-2"]},
                    {
                        "op": "node_moved",
                        "node_id": "node-1",
                        "position": {"x": 5, "y": 6},
                    },
                ],
            },
        )
        assert resp.status_code == 200
        assert resp.json()["seq"] == 2

        state = test_app.get(f"/api/sessions/{sid}").json()["state"]
        assert state["node_refs"] == ["node-1", "node-2"]
        assert state["positions"]["node-1"] == {"x": 5.0, "y": 6.0}

    def test_a_batch_over_the_rate_burst_is_413_not_a_retryable_429(
        self, test_app: TestClient
    ):
        """201-500 ops pass the op-count and byte caps but exceed the 200-token
        bucket, so no backoff could admit them; the refusal draws nothing, so
        a batch at the full burst still goes through afterwards."""
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        ops = [{"op": "nodes_added", "node_ids": [f"n{i}"]} for i in range(201)]

        over = test_app.post(
            f"/api/sessions/{sid}/ops", json={"client_id": "c1", "ops": ops}
        )
        at_burst = test_app.post(
            f"/api/sessions/{sid}/ops", json={"client_id": "c1", "ops": ops[:200]}
        )

        assert over.status_code == 413
        assert over.json()["detail"] == "op batch too large"
        assert at_burst.status_code == 200

    def test_ops_unknown_session_404(self, test_app: TestClient):
        resp = test_app.post(
            "/api/sessions/9999-9999-0000-0000/ops",
            json={"client_id": "c1", "ops": [{"op": "nodes_added", "node_ids": ["a"]}]},
        )
        assert resp.status_code == 404

    def test_ops_invalid_op_400(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        resp = test_app.post(
            f"/api/sessions/{sid}/ops",
            json={"client_id": "c1", "ops": [{"op": "nope"}]},
        )
        assert resp.status_code == 400

    def test_ops_bad_position_400(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        resp = test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c1",
                "ops": [{"op": "node_moved", "node_id": "a", "position": {"x": "no"}}],
            },
        )
        assert resp.status_code == 400

    def test_ops_write_to_leased_annotation_by_another_client_409(
        self, test_app: TestClient
    ):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c1",
                "ops": [
                    {
                        "op": "annotation_created",
                        "annotation": {"id": "note-1", "type": "note"},
                    },
                    {"op": "edit_lease_acquired", "element_ids": ["note-1"]},
                ],
            },
        )
        resp = test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c2",
                "ops": [
                    {
                        "op": "annotation_updated",
                        "annotation": {"id": "note-1", "text": "hijacked"},
                    }
                ],
            },
        )
        assert resp.status_code == 409
        assert "note-1" in resp.json()["detail"]
        state = test_app.get(f"/api/sessions/{sid}").json()["state"]
        assert state["annotations"][0].get("text") != "hijacked"

    def test_posting_client_id_mcp_agent_does_not_drain_the_mcp_bucket(
        self, test_app: TestClient
    ):
        """`client_id` on this endpoint is unauthenticated and caller-chosen, so
        a browser can post the exact marker (`mcp-agent`) every MCP write tool
        attributes its ops to. That must not spend the reserved MCP budget —
        `/ops` always draws from `session_manager._bucket`, never
        `_mcp_bucket`, regardless of the `client_id` value posted
        (smallfix-ops-client-id-can-collide-with-mcp-agent-marker)."""
        from backend.core.session_manager import _TokenBucket

        session_manager = test_app.app.state.session_manager
        # A tiny, otherwise-untouched stand-in for the reserved MCP budget.
        session_manager._mcp_bucket = _TokenBucket(1.0, 0.0)
        sid = test_app.post("/api/sessions", json={}).json()["id"]

        # Far more ops traffic than the MCP-reserved bucket could survive —
        # if this were drawing from _mcp_bucket, the second call would 429.
        for _ in range(5):
            resp = test_app.post(
                f"/api/sessions/{sid}/ops",
                json={"client_id": "mcp-agent", "ops": []},
            )
            assert resp.status_code == 200

        # The MCP-reserved bucket must still hold its one untouched token.
        session_manager.apply_layout(
            sid, "mcp-agent", positions={"n1": {"x": 1, "y": 1}}
        )
        with pytest.raises(RateLimited):
            session_manager.apply_layout(
                sid, "mcp-agent", positions={"n1": {"x": 2, "y": 2}}
            )

    def test_legitimate_mcp_write_unaffected_by_ordinary_ops_traffic(
        self, test_app: TestClient
    ):
        """Ordinary browser traffic on `/ops` — including plenty of it — must
        not throttle the MCP write path, because the two no longer share a
        bucket."""
        from backend.core.session_manager import _TokenBucket

        session_manager = test_app.app.state.session_manager
        session_manager._bucket = _TokenBucket(1.0, 0.0)
        sid = test_app.post("/api/sessions", json={}).json()["id"]

        assert (
            test_app.post(
                f"/api/sessions/{sid}/ops",
                json={"client_id": "some-browser", "ops": []},
            ).status_code
            == 200
        )
        # The browser bucket is now spent, but the MCP write still succeeds.
        result = session_manager.apply_layout(
            sid, "mcp-agent", positions={"n1": {"x": 3, "y": 4}}
        )
        assert result["moved"] == 1


class TestSessionActivityAndUndo:
    def _create_note(
        self, test_app: TestClient, sid: str, client_id: str = "c1", text: str = "hi"
    ) -> None:
        resp = test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": client_id,
                "ops": [
                    {
                        "op": "annotation_created",
                        "annotation": {"id": "note-1", "type": "note", "text": text},
                    }
                ],
            },
        )
        assert resp.status_code == 200

    def test_activity_lists_newest_first(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        self._create_note(test_app, sid, text="first")
        test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c1",
                "ops": [
                    {
                        "op": "annotation_updated",
                        "annotation": {
                            "id": "note-1",
                            "type": "note",
                            "text": "second",
                        },
                    }
                ],
            },
        )

        resp = test_app.get(f"/api/sessions/{sid}/activity")
        assert resp.status_code == 200
        records = resp.json()["activity"]
        assert [r["op"] for r in records] == [
            "annotation_updated",
            "annotation_created",
        ]

    def test_undo_reverts_the_actors_last_action(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        self._create_note(test_app, sid)

        resp = test_app.post(f"/api/sessions/{sid}/undo", json={"client_id": "c1"})
        assert resp.status_code == 200
        assert resp.json()["undone_op"] == "annotation_created"

        state = test_app.get(f"/api/sessions/{sid}").json()["state"]
        assert state["annotations"] == []

        assert (
            test_app.post(
                f"/api/sessions/{sid}/redo", json={"client_id": "c2"}
            ).status_code
            == 404
        )
        redone = test_app.post(f"/api/sessions/{sid}/redo", json={"client_id": "c1"})
        assert redone.status_code == 200
        assert redone.json()["redone_activity_id"] == resp.json()["undone_activity_id"]
        assert redone.json()["redone_op"] == "annotation_created"
        restored = test_app.get(f"/api/sessions/{sid}").json()["state"]["annotations"]
        assert restored[0]["id"] == "note-1"

    @pytest.mark.parametrize("endpoint", ["undo", "redo"])
    def test_history_rejects_document_budget_and_can_retry(
        self, test_app: TestClient, monkeypatch, endpoint
    ):
        from backend.core import session_manager as manager_module

        sid = test_app.post("/api/sessions", json={}).json()["id"]
        self._create_note(test_app, sid)
        url = f"/api/sessions/{sid}/{endpoint}"
        body = {"client_id": "c1"}
        if endpoint == "redo":
            assert (
                test_app.post(f"/api/sessions/{sid}/undo", json=body).status_code == 200
            )
        before = test_app.get(f"/api/sessions/{sid}").json()["state"]
        with monkeypatch.context() as patch:
            patch.setattr(manager_module, "_document_bytes", lambda *args: 10**12)
            response = test_app.post(url, json=body)
        assert response.status_code == 413
        assert "document limit" in response.json()["detail"]
        assert test_app.get(f"/api/sessions/{sid}").json()["state"] == before
        assert test_app.post(url, json=body).status_code == 200

    def test_undo_is_409_while_another_client_holds_the_lease(
        self, test_app: TestClient
    ):
        """Undo is a browser write, so it answers to the same edit-lease rule
        POST /ops does. Actor-scoping does not cover this: the action being
        undone is the caller's own, but the annotation it touches came under
        someone else's live edit lease in between."""
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        self._create_note(test_app, sid, text="hello")
        test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c2",
                "ops": [{"op": "edit_lease_acquired", "element_ids": ["note-1"]}],
            },
        )

        resp = test_app.post(f"/api/sessions/{sid}/undo", json={"client_id": "c1"})
        assert resp.status_code == 409
        assert "is being edited by another client" in resp.json()["detail"]

        # Refused without touching anything: the note is still there and the
        # action is still undoable once the lease clears.
        state = test_app.get(f"/api/sessions/{sid}").json()["state"]
        assert state["annotations"][0]["text"] == "hello"

    def test_undo_succeeds_once_the_lease_is_released(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        self._create_note(test_app, sid, text="hello")
        for op in ("edit_lease_acquired", "edit_lease_released"):
            test_app.post(
                f"/api/sessions/{sid}/ops",
                json={
                    "client_id": "c2",
                    "ops": [{"op": op, "element_ids": ["note-1"]}],
                },
            )

        resp = test_app.post(f"/api/sessions/{sid}/undo", json={"client_id": "c1"})
        assert resp.status_code == 200
        assert resp.json()["undone_op"] == "annotation_created"

    def test_undo_delete_restores_the_annotation(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        self._create_note(test_app, sid, text="hello")
        test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c1",
                "ops": [{"op": "annotation_deleted", "annotation_id": "note-1"}],
            },
        )

        resp = test_app.post(f"/api/sessions/{sid}/undo", json={"client_id": "c1"})
        assert resp.status_code == 200
        assert resp.json()["undone_op"] == "annotation_deleted"

        state = test_app.get(f"/api/sessions/{sid}").json()["state"]
        assert state["annotations"][0]["text"] == "hello"

    def test_undo_conflict_returns_409(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        self._create_note(test_app, sid, client_id="c1", text="mine")
        test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c2",
                "ops": [
                    {
                        "op": "annotation_updated",
                        "annotation": {
                            "id": "note-1",
                            "type": "note",
                            "text": "theirs",
                        },
                    }
                ],
            },
        )

        resp = test_app.post(f"/api/sessions/{sid}/undo", json={"client_id": "c1"})
        assert resp.status_code == 409

    def test_undo_by_activity_id_reverts_that_assistant_entry(
        self, test_app: TestClient
    ):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        self._create_note(test_app, sid, client_id="mcp-agent")
        (record,) = test_app.get(f"/api/sessions/{sid}/activity").json()["activity"]
        body = {"client_id": "c1", "activity_id": record["id"]}

        assert test_app.post(f"/api/sessions/{sid}/redo", json=body).status_code == 400
        resp = test_app.post(f"/api/sessions/{sid}/undo", json=body)

        assert resp.status_code == 200
        assert resp.json()["undone_activity_id"] == record["id"]
        assert test_app.get(f"/api/sessions/{sid}").json()["state"]["annotations"] == []

    def test_undo_with_no_history_returns_404(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        resp = test_app.post(f"/api/sessions/{sid}/undo", json={"client_id": "c1"})
        assert resp.status_code == 404

    def test_undo_unknown_session_404(self, test_app: TestClient):
        resp = test_app.post(
            "/api/sessions/9999-9999-0000-0000/undo", json={"client_id": "c1"}
        )
        assert resp.status_code == 404


class TestResolve:
    def test_resolve_true_returns_nodes(self, test_app: TestClient):
        """?resolve=true rehydrates node references against the graph."""
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        # node-1 exists in the sample graph fixture
        test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c1",
                "ops": [
                    {"op": "nodes_added", "node_ids": ["node-1", "does-not-exist"]}
                ],
            },
        )
        resp = test_app.get(f"/api/sessions/{sid}?resolve=true")
        assert resp.status_code == 200
        resolved = resp.json()["resolved"]
        ids = {n["id"] for n in resolved["nodes"]}
        assert "node-1" in ids
        assert "does-not-exist" not in ids

    def test_resolve_true_recovers_edges_between_present_refs(
        self, test_app: TestClient
    ):
        """Reloading a session must re-render the edges its data includes.

        Regression for "edges sometimes missing after reloading a session": edges
        are not stored in session state (an ``edges_added`` op persists none — #323),
        so a reload recovers them solely by resolving the session's node_refs
        against the graph. This is the load-bearing invariant behind that design and
        the exact ``?resolve=true`` call the frontend reload makes
        (App.jsx bootstrap → useSharedSession.loadSessionFromServer). An edge is
        returned iff *both* its endpoints are present node_refs; an edge whose other
        endpoint is not in the session is correctly left out (you cannot draw a
        half-edge). Sample graph fixture: node-1 -[edge-1]-> node-2 -[edge-2]-> node-3.
        """
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c1",
                "ops": [{"op": "nodes_added", "node_ids": ["node-1", "node-2"]}],
            },
        )
        resolved = test_app.get(f"/api/sessions/{sid}?resolve=true").json()["resolved"]
        edge_ids = {e["id"] for e in resolved["edges"]}
        # edge-1 connects two present refs → recovered on reload.
        assert "edge-1" in edge_ids
        # edge-2's other endpoint (node-3) is not in the session → not recovered.
        assert "edge-2" not in edge_ids
        # Shape the canvas edge filter relies on (GraphCanvas visibleEdges needs
        # e.id / e.source / e.target); a wrong shape would silently drop the edge.
        edge1 = next(e for e in resolved["edges"] if e["id"] == "edge-1")
        assert edge1["source"] == "node-1"
        assert edge1["target"] == "node-2"


class TestOpBatchBodyCap:
    def test_oversized_op_batch_returns_413(self, test_app: TestClient):
        """A single op that exceeds the per-batch byte cap is rejected (§3.9)."""
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        # A layout_applied with a huge positions map stays under the op-count cap
        # but well over the 256 KB byte cap.
        positions = {f"node-{i}": {"x": i, "y": i} for i in range(20000)}
        resp = test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c1",
                "ops": [{"op": "layout_applied", "positions": positions}],
            },
        )
        assert resp.status_code == 413

    @pytest.mark.parametrize("route", ["ops", "annotations/image"])
    def test_a_chunked_body_stops_being_read_once_it_crosses_the_cap(
        self, test_app: TestClient, monkeypatch, route
    ):
        monkeypatch.setattr(
            SessionManager, "max_request_body_bytes", property(lambda self: 20)
        )
        monkeypatch.setattr(rest_api_module, "_MAX_IMAGE_INGEST_BODY_BYTES", 20)
        sid = test_app.post("/api/sessions", json={}).json()["id"]

        async def _stream(self):
            yield b"x" * 11
            yield b"x" * 11
            raise AssertionError("body read past the cap")

        monkeypatch.setattr(Request, "stream", _stream)

        resp = test_app.post(
            f"/api/sessions/{sid}/{route}",
            content=b"{}",
            headers={"content-type": "application/json"},
        )
        assert resp.status_code == 413

    def test_state_endpoints_removed(self, test_app: TestClient):
        """The transitional full-state PUT and the legacy PATCH shim are gone."""
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        # No route for .../state anymore → 404 (path unregistered), never 2xx.
        assert test_app.put(
            f"/api/sessions/{sid}/state", json={"state": {}}
        ).status_code in (404, 405)
        assert test_app.patch(f"/sessions/{sid}/state", json={}).status_code in (
            404,
            405,
        )

    def test_missing_required_field_returns_422_with_structured_detail(
        self, test_app: TestClient
    ):
        """The ops body is now parsed manually (for the pre-parse byte cap); a
        missing required field must still 422 with a FastAPI-shaped error list."""
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        resp = test_app.post(f"/api/sessions/{sid}/ops", json={"ops": []})
        assert resp.status_code == 422
        detail = resp.json()["detail"]
        assert isinstance(detail, list)
        assert any(err.get("loc") == ["client_id"] for err in detail)

    def test_malformed_json_body_returns_422(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        resp = test_app.post(
            f"/api/sessions/{sid}/ops",
            content=b"not json",
            headers={"content-type": "application/json"},
        )
        assert resp.status_code == 422


class TestSessionOpsImageIngestGuard:
    """This endpoint is the widest of the image-ingest bypasses: no MCP layer is
    involved, so anything holding a session id can post an annotation op
    directly. The guard is unit-tested in
    ``backend/core/tests/test_session_annotations_guards.py``; these assert
    it is actually reachable over HTTP and reported as a 400."""

    _EMBEDDED = (
        "data:image/webp;base64,UklGRhoAAABXRUJQVlA4TA0AAAAvAAAAEAcQERGIiP4HAA=="
    )

    def _image_op(self, url: str) -> dict:
        return {
            "op": "annotation_created",
            "annotation": {
                "id": "img-1",
                "type": "image",
                "position": {"x": 0, "y": 0},
                "image": {"url": url, "width": 10, "height": 10},
            },
        }

    def test_remote_image_url_is_rejected_400_and_persists_nothing(
        self, test_app: TestClient
    ):
        sid = test_app.post("/api/sessions", json={}).json()["id"]

        resp = test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c1",
                "base_seq": 0,
                "ops": [self._image_op("https://example.com/logo.png")],
            },
        )

        assert resp.status_code == 400
        state = test_app.get(f"/api/sessions/{sid}").json()["state"]
        assert state["annotations"] == []

    def test_embedded_image_url_is_accepted(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]

        resp = test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c1",
                "base_seq": 0,
                "ops": [self._image_op(self._EMBEDDED)],
            },
        )

        assert resp.status_code == 200
        state = test_app.get(f"/api/sessions/{sid}").json()["state"]
        assert [a["image"]["url"] for a in state["annotations"]] == [self._EMBEDDED]


def _png_data_url(size=(4, 4), color=(255, 0, 0)):
    image = Image.new("RGB", size, color)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _bmp_data_url():
    image = Image.new("RGB", (4, 4), (1, 2, 3))
    buffer = io.BytesIO()
    image.save(buffer, format="BMP")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/bmp;base64,{encoded}"


class TestSessionImageIngestEndpoint:
    """POST /api/sessions/{id}/annotations/image — the human GUI's clipboard-
    paste / file-upload half of image ingest (task-annotation-image-ingest-
    embedding). Shares the exact validate/optimize/embed pipeline the MCP
    create_image_annotation tool exercises (unit-tested end to end in
    backend/service/tests/test_mcp_image_annotation_tool.py); these tests
    cover the REST endpoint's own glue — error mapping, the id-collision
    guard, and above all the SSE echo-attribution fix: the op the ingest
    triggers must broadcast under a client id distinct from the posting
    browser's own, or sessionSyncClient.js drops it as a self-authored echo
    and the pasting browser never sees its own paste."""

    def test_ingests_from_image_data_and_persists_the_embedded_copy(
        self, test_app: TestClient
    ):
        sid = test_app.post("/api/sessions", json={}).json()["id"]

        resp = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": "browser-1",
                "x": 10,
                "y": 20,
                "image_data": _png_data_url(),
            },
        )

        assert resp.status_code == 200
        body = resp.json()
        annotation = body["annotation"]
        assert annotation["image"]["url"].startswith("data:image/webp;base64,")
        assert body["revision"] == 1

        state = test_app.get(f"/api/sessions/{sid}").json()["state"]
        assert len(state["annotations"]) == 1
        stored = state["annotations"][0]
        assert stored["image"]["url"].startswith("data:image/webp;base64,")
        # The pasting browser's real identity is preserved as the human-visible
        # creator even though the op that broadcasts it (below) is attributed
        # to a different, dedicated id.
        assert stored["created_by"] == "browser-1"

    def test_ingest_op_is_attributed_to_a_marker_distinct_from_the_posting_browser(
        self, test_app: TestClient
    ):
        """The core regression: sessionSyncClient.js drops the SSE echo of an
        op whose client_id equals the receiving browser's own — so the op this
        endpoint triggers must NOT carry the posting browser's client_id, or
        that same browser's own paste would never come back to it over its
        own subscription.

        The manager-level plumbing that turns a write's client_id into both
        the SSE broadcast's `client_id` field and the activity log's `actor`
        is exercised directly (unchanged by this task) in
        backend/core/tests/test_session_manager.py's
        TestUpsertImageAnnotation.test_creates_and_broadcasts. What is new
        here is only that this REST endpoint must call it with a marker, not
        with the caller's own client_id — proved observably through the
        activity log (actor) and the per-actor /undo endpoint, without having
        to hold the SSE stream open over HTTP (which this endpoint's response
        already makes redundant: see its docstring)."""
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        browser_client_id = "browser-1"

        resp = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": browser_client_id,
                "x": 0,
                "y": 0,
                "image_data": _png_data_url(),
            },
        )
        assert resp.status_code == 200

        # The activity record's actor is exactly the op's broadcast client_id
        # (SessionStore.apply_state_op: `actor = applied.pop("client_id")`) —
        # so this is the same fact the SSE frame would have carried.
        as_browser = test_app.get(
            f"/api/sessions/{sid}/activity", params={"actor": browser_client_id}
        ).json()["activity"]
        assert as_browser == []

        as_marker = test_app.get(
            f"/api/sessions/{sid}/activity", params={"actor": "human-image-ingest"}
        ).json()["activity"]
        assert len(as_marker) == 1
        assert as_marker[0]["op"] == "annotation_created"

        # Observable consequence for undo too: the posting browser's own undo
        # must not see this as its own action (D2/actor-scoped undo).
        undo_as_browser = test_app.post(
            f"/api/sessions/{sid}/undo", json={"client_id": browser_client_id}
        )
        assert undo_as_browser.status_code == 404
        undo_as_marker = test_app.post(
            f"/api/sessions/{sid}/undo", json={"client_id": "human-image-ingest"}
        )
        assert undo_as_marker.status_code == 200
        assert undo_as_marker.json()["undone_op"] == "annotation_created"

    def test_ingests_from_image_url_through_the_same_shared_pipeline(
        self, test_app: TestClient, monkeypatch
    ):
        """image_url goes through the identical fetch_image_bytes/optimize_image
        pipeline the MCP tool uses (backend/core/image_ingest.py) — proves this
        endpoint does not reimplement ingest, only reuses it."""
        import httpx2 as httpx
        from backend.core import image_ingest

        png_bytes = base64.b64decode(_png_data_url().split(",", 1)[1])

        def handler(request):
            return httpx.Response(
                200, content=png_bytes, headers={"content-type": "image/png"}
            )

        class _StubHttpxModule:
            HTTPError = httpx.HTTPError

            def __init__(self, transport):
                self._transport = transport

            def Client(self, **kwargs):
                # The mock replaces image_ingest's own (address-pinning) transport.
                kwargs.pop("transport", None)
                return httpx.Client(transport=self._transport, **kwargs)

        monkeypatch.setattr(
            image_ingest, "httpx", _StubHttpxModule(httpx.MockTransport(handler))
        )
        # The pipeline validates the URL's resolved addresses before fetching;
        # resolve the stub host to a public address so a sandbox without DNS
        # exercises the same path CI does instead of failing in is_safe_url.
        from backend.core.events import delivery

        monkeypatch.setattr(
            delivery.socket,
            "getaddrinfo",
            lambda host, *a, **k: [(None, None, None, None, ("93.184.216.34", 0))],
        )

        sid = test_app.post("/api/sessions", json={}).json()["id"]
        resp = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": "browser-1",
                "x": 0,
                "y": 0,
                "image_url": "https://example.com/pic.png",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["annotation"]["image"]["url"].startswith(
            "data:image/webp;base64,"
        )

    def test_requires_exactly_one_of_image_data_or_image_url(
        self, test_app: TestClient
    ):
        sid = test_app.post("/api/sessions", json={}).json()["id"]

        neither = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={"client_id": "c1", "x": 0, "y": 0},
        )
        assert neither.status_code == 400

        both = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": "c1",
                "x": 0,
                "y": 0,
                "image_data": _png_data_url(),
                "image_url": "https://example.com/pic.png",
            },
        )
        assert both.status_code == 400

    def test_unsupported_image_type_returns_415_and_persists_nothing(
        self, test_app: TestClient
    ):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        resp = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={"client_id": "c1", "x": 0, "y": 0, "image_data": _bmp_data_url()},
        )
        assert resp.status_code == 415
        state = test_app.get(f"/api/sessions/{sid}").json()["state"]
        assert state["annotations"] == []

    def test_invalid_base64_returns_400(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        resp = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": "c1",
                "x": 0,
                "y": 0,
                "image_data": "data:image/png;base64,not-valid-base64!!!",
            },
        )
        assert resp.status_code == 400

    def test_unknown_session_returns_404(self, test_app: TestClient):
        resp = test_app.post(
            "/api/sessions/9999-9999-0000-0000/annotations/image",
            json={"client_id": "c1", "x": 0, "y": 0, "image_data": _png_data_url()},
        )
        assert resp.status_code == 404

    def test_invalid_session_id_format_returns_400(self, test_app: TestClient):
        resp = test_app.post(
            "/api/sessions/not-a-valid-id/annotations/image",
            json={"client_id": "c1", "x": 0, "y": 0, "image_data": _png_data_url()},
        )
        assert resp.status_code == 400

    def test_annotation_id_colliding_with_a_different_type_is_refused(
        self, test_app: TestClient
    ):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        test_app.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c1",
                "base_seq": 0,
                "ops": [
                    {
                        "op": "annotation_created",
                        "annotation": {
                            "id": "shared-id",
                            "type": "note",
                            "position": {"x": 0, "y": 0},
                            "text": "hi",
                        },
                    }
                ],
            },
        )

        resp = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": "c1",
                "x": 0,
                "y": 0,
                "image_data": _png_data_url(),
                "annotation_id": "shared-id",
            },
        )
        assert resp.status_code == 409
        state = test_app.get(f"/api/sessions/{sid}").json()["state"]
        assert state["annotations"][0]["type"] == "note"

    def test_replacing_an_existing_image_annotation_by_id_succeeds(
        self, test_app: TestClient
    ):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        first = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": "c1",
                "x": 0,
                "y": 0,
                "image_data": _png_data_url(color=(255, 0, 0)),
                "annotation_id": "img-1",
            },
        )
        assert first.status_code == 200

        second = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": "c1",
                "x": 5,
                "y": 5,
                "image_data": _png_data_url(color=(0, 255, 0)),
                "annotation_id": "img-1",
            },
        )
        assert second.status_code == 200
        state = test_app.get(f"/api/sessions/{sid}").json()["state"]
        assert len(state["annotations"]) == 1
        assert state["annotations"][0]["id"] == "img-1"

    def test_replacing_a_leased_image_annotation_is_rejected_409(
        self, test_app: TestClient
    ):
        """This endpoint writes through upsert_image_annotation directly, not
        apply_ops, so it needs its own lease check (rest_api.py) rather than
        inheriting SessionManager.apply_ops'. The op broadcast for this write
        is always attributed to the shared human-image-ingest marker (see the
        SSE-echo test above), but the *lease* check must use the real posting
        browser's own client_id — 'browser-1' here — or a browser holding its
        own lease would be locked out of replacing its own image."""
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        first = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": "browser-1",
                "x": 0,
                "y": 0,
                "image_data": _png_data_url(color=(255, 0, 0)),
                "annotation_id": "img-1",
            },
        )
        assert first.status_code == 200

        mgr = test_app.app.state.session_manager
        mgr.leases.acquire(sid, "browser-2", ["img-1"])

        blocked = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": "browser-1",
                "x": 5,
                "y": 5,
                "image_data": _png_data_url(color=(0, 255, 0)),
                "annotation_id": "img-1",
            },
        )
        assert blocked.status_code == 409
        state = test_app.get(f"/api/sessions/{sid}").json()["state"]
        assert (
            state["annotations"][0]["image"]["url"]
            == first.json()["annotation"]["image"]["url"]
        )

        # The lease holder's own replacement still succeeds.
        allowed = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": "browser-2",
                "x": 5,
                "y": 5,
                "image_data": _png_data_url(color=(0, 255, 0)),
                "annotation_id": "img-1",
            },
        )
        assert allowed.status_code == 200

    def test_lease_acquired_during_fetch_races_the_authoritative_check_409(
        self, test_app: TestClient, monkeypatch
    ):
        """The pre-check above only sees leases that already existed *before*
        the awaited fetch/optimize step starts. If another browser's lease
        acquisition lands *during* that await — after the pre-check passed,
        before upsert_image_annotation runs — the pre-check cannot catch it;
        the authoritative check inside upsert_image_annotation itself is
        what has to (see LeaseConflict's docstring and
        upsert_image_annotation's). Without `except LeaseConflict` around
        that call in ingest_session_image, this scenario raises unhandled
        out of the route handler instead of the expected 409."""
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        first = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": "browser-1",
                "x": 0,
                "y": 0,
                "image_data": _png_data_url(color=(255, 0, 0)),
                "annotation_id": "img-1",
            },
        )
        assert first.status_code == 200

        mgr = test_app.app.state.session_manager
        real_fetch_and_optimize = rest_api_module._fetch_and_optimize_image

        def _fetch_and_optimize_then_acquire_lease(image_data, image_url):
            # Runs inside asyncio.to_thread, standing in for the "someone
            # else's edit-lease acquisition landed while this request's
            # fetch/optimize step was in flight" window — after this
            # endpoint's own pre-check already found no lease, before
            # upsert_image_annotation's authoritative check runs.
            result = real_fetch_and_optimize(image_data, image_url)
            mgr.leases.acquire(sid, "browser-2", ["img-1"])
            return result

        monkeypatch.setattr(
            rest_api_module,
            "_fetch_and_optimize_image",
            _fetch_and_optimize_then_acquire_lease,
        )

        raced = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": "browser-1",
                "x": 5,
                "y": 5,
                "image_data": _png_data_url(color=(0, 255, 0)),
                "annotation_id": "img-1",
            },
        )
        assert raced.status_code == 409

        state = test_app.get(f"/api/sessions/{sid}").json()["state"]
        assert (
            state["annotations"][0]["image"]["url"]
            == first.json()["annotation"]["image"]["url"]
        )


class TestImageIngestRateLimit:
    """The ingest op is attributed to a single fixed marker id (see the class
    above), so throttling on that attribution put every human upload on the
    whole server into one bucket: one user exhausting it locked out everyone
    else. The endpoint therefore throttles on the request *source* instead,
    which is also the only key here that a caller cannot choose for itself —
    ``client_id`` is a browser-held localStorage value, so keying on it would
    let one caller rotate it and mint unlimited fresh budgets.

    These run behind a trusted proxy (``trusted_proxy_hops=1``) because that is
    what makes the source key resolve per user; with the default 0 hops behind a
    proxy every request would key on the proxy's own address instead."""

    @staticmethod
    def _app_behind_proxy(temp_graph_file, temp_static_dirs, tmp_path, capacity: float):
        from backend.api_host import create_app, AppConfig
        from backend.core.session_manager import _TokenBucket

        web_path, widget_path = temp_static_dirs
        config = AppConfig(
            graph_file=temp_graph_file,
            web_static_path=web_path,
            widget_static_path=widget_path,
            sessions_dir=str(tmp_path / "sessions"),
            auth_enabled=False,
            trusted_proxy_hops=1,
        )
        app = create_app(config)
        app.state.session_manager._image_bucket = _TokenBucket(capacity, 0.0)
        return TestClient(app)

    @staticmethod
    def _upload(client: TestClient, sid: str, source: str, client_id: str = "b1"):
        return client.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": client_id,
                "x": 0,
                "y": 0,
                "image_data": _png_data_url(),
            },
            headers={"X-Forwarded-For": source},
        )

    def test_one_source_exhausting_its_budget_does_not_lock_out_another(
        self, temp_graph_file, temp_static_dirs, tmp_path
    ):
        client = self._app_behind_proxy(
            temp_graph_file, temp_static_dirs, tmp_path, capacity=1
        )
        sid = client.post("/api/sessions", json={}).json()["id"]

        assert self._upload(client, sid, "1.1.1.1").status_code == 200
        assert self._upload(client, sid, "1.1.1.1").status_code == 429
        # The whole point: a second user's uploads are unaffected.
        assert self._upload(client, sid, "2.2.2.2").status_code == 200

    def test_budget_tracks_the_source_and_ignores_the_caller_supplied_client_id(
        self, temp_graph_file, temp_static_dirs, tmp_path
    ):
        """Both halves together pin which of the two the key actually is: a new
        ``client_id`` on a spent source buys nothing, and the same ``client_id``
        on a fresh source is unaffected. The handler does not forward the
        browser's ``client_id`` into the throttle at all today, so this is the
        guard against a rewiring that starts to."""
        client = self._app_behind_proxy(
            temp_graph_file, temp_static_dirs, tmp_path, capacity=1
        )
        sid = client.post("/api/sessions", json={}).json()["id"]

        assert self._upload(client, sid, "1.1.1.1", client_id="b1").status_code == 200
        assert self._upload(client, sid, "1.1.1.1", client_id="b2").status_code == 429
        assert self._upload(client, sid, "2.2.2.2", client_id="b1").status_code == 200

    def test_spoofed_forwarded_for_entry_does_not_mint_a_fresh_budget(
        self, temp_graph_file, temp_static_dirs, tmp_path
    ):
        client = self._app_behind_proxy(
            temp_graph_file, temp_static_dirs, tmp_path, capacity=1
        )
        sid = client.post("/api/sessions", json={}).json()["id"]

        assert self._upload(client, sid, "1.1.1.1").status_code == 200
        assert self._upload(client, sid, "9.9.9.9, 1.1.1.1").status_code == 429

    def test_ops_traffic_cannot_drain_a_source_image_budget(
        self, temp_graph_file, temp_static_dirs, tmp_path
    ):
        """The image budget is keyed on a source address while the op bucket is
        keyed on self-declared client ids. They must not share a keyspace, or a
        caller could pick a ``client_id`` equal to a victim's address and spend
        that victim's image budget through ``/ops``."""
        from backend.core.session_manager import _TokenBucket

        client = self._app_behind_proxy(
            temp_graph_file, temp_static_dirs, tmp_path, capacity=1
        )
        client.app.state.session_manager._bucket = _TokenBucket(1.0, 0.0)
        sid = client.post("/api/sessions", json={}).json()["id"]

        ops_body = {"client_id": "1.1.1.1", "base_seq": 0, "ops": []}
        assert client.post(f"/api/sessions/{sid}/ops", json=ops_body).status_code == 200
        assert client.post(f"/api/sessions/{sid}/ops", json=ops_body).status_code == 429
        # That exhausted op key must not have touched the image budget.
        assert self._upload(client, sid, "1.1.1.1").status_code == 200


class TestImageIngestBodyCap:
    """This endpoint takes its body as raw ``Request`` rather than a typed
    Pydantic parameter specifically so the Content-Length pre-check can run
    before FastAPI/Starlette ever buffers or parses the request (see
    ingest_session_image's docstring). The missing-field/malformed-JSON 422
    cases below mirror TestOpBatchBodyCap's equivalent pair for the sibling
    .../ops endpoint; the header-precheck and backstop tests are specific to
    this endpoint's own cap."""

    def test_oversized_content_length_header_is_rejected_before_body_is_read(
        self, test_app: TestClient, monkeypatch
    ):
        """A Content-Length far above the cap must be rejected from the header
        alone, before ``Request.body()`` is ever awaited. Proved by making that
        call blow up if it is ever reached, rather than by actually uploading
        tens of megabytes: if the pre-check were removed (or moved after the
        read, as a typed Pydantic body parameter would force), this request
        would trip the patched body() and fail with an AssertionError instead
        of a clean 413."""
        sid = test_app.post("/api/sessions", json={}).json()["id"]

        def _body_must_not_be_read(self):
            raise AssertionError(
                "body() must not be read once Content-Length exceeds the cap"
            )

        monkeypatch.setattr(Request, "body", _body_must_not_be_read)

        resp = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            content=b"{}",
            headers={
                "content-type": "application/json",
                "content-length": str(2 * _MAX_IMAGE_INGEST_BODY_BYTES),
            },
        )
        assert resp.status_code == 413

    def test_oversized_body_without_a_usable_content_length_is_rejected_by_the_backstop(
        self, test_app: TestClient, monkeypatch
    ):
        """The header check only catches a client that declares its size
        honestly. A chunked request (no ``Content-Length`` at all) must still
        be rejected once the actually-buffered body exceeds the cap — proved
        here by shrinking the cap to a few bytes rather than uploading tens
        of megabytes, since the module reads the cap as a global at call
        time (see ``ingest_session_image``)."""
        monkeypatch.setattr(rest_api_module, "_MAX_IMAGE_INGEST_BODY_BYTES", 100)
        sid = test_app.post("/api/sessions", json={}).json()["id"]

        def _chunks():
            yield b"x" * 200

        resp = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            content=_chunks(),
            headers={"content-type": "application/json"},
        )
        assert resp.status_code == 413

    def test_legitimately_sized_request_still_works(self, test_app: TestClient):
        """A normal-sized image upload is nowhere near the cap and must still
        succeed — the pre-check only guards against the pathological case."""
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        resp = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={
                "client_id": "c1",
                "x": 0,
                "y": 0,
                "image_data": _png_data_url(),
            },
        )
        assert resp.status_code == 200

    def test_missing_required_field_returns_422_with_structured_detail(
        self, test_app: TestClient
    ):
        """The body is now parsed manually (for the pre-parse byte cap); a
        missing required field must still 422 with a FastAPI-shaped error
        list — mirrors TestOpBatchBodyCap's equivalent test for .../ops."""
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        resp = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            json={"x": 0, "y": 0, "image_data": _png_data_url()},
        )
        assert resp.status_code == 422
        detail = resp.json()["detail"]
        assert isinstance(detail, list)
        assert any(err.get("loc") == ["client_id"] for err in detail)

    def test_malformed_json_body_returns_422(self, test_app: TestClient):
        sid = test_app.post("/api/sessions", json={}).json()["id"]
        resp = test_app.post(
            f"/api/sessions/{sid}/annotations/image",
            content=b"not json",
            headers={"content-type": "application/json"},
        )
        assert resp.status_code == 422


class TestSessionsDirIsolation:
    """Regression for the shared session store: ``app_config`` previously left
    ``sessions_dir`` unset, so it fell back to a "sessions" directory next to
    the ``NamedTemporaryFile`` graph path — bare ``/tmp`` — which every test
    app in the process resolved to identically. Sessions leaked across test
    files and runs, could push ``max_sessions``, and could flip a test that
    asserts a fixed session id is absent."""

    def test_app_config_puts_sessions_dir_under_this_tests_own_tmp_path(
        self, app_config, tmp_path
    ):
        assert Path(app_config.sessions_dir).is_relative_to(tmp_path)

    def _make_app(self, tmp_path: Path, name: str) -> TestClient:
        from backend.api_host import create_app, AppConfig

        root = tmp_path / name
        web_dir = root / "web"
        widget_dir = root / "widget"
        web_dir.mkdir(parents=True)
        widget_dir.mkdir(parents=True)
        (web_dir / "index.html").write_text("<html></html>")
        (widget_dir / "index.html").write_text("<html></html>")
        graph_file = root / "graph.json"
        graph_file.write_text('{"nodes": [], "edges": []}')

        config = AppConfig(
            graph_file=str(graph_file),
            web_static_path=str(web_dir),
            widget_static_path=str(widget_dir),
            sessions_dir=str(root / "sessions"),
            auth_enabled=False,
        )
        return TestClient(create_app(config))

    def test_the_server_honours_an_explicit_sessions_dir(self, tmp_path):
        """The knob a multi-instance deployment turns, pinned at the server.

        Every other app in this class puts ``sessions_dir`` at
        ``graph_parent/"sessions"`` — which is exactly what the derivation in
        ``AppConfig.resolve_sessions_dir`` produces — so the two expressions
        coincide and a server that resolved the config and then ignored it
        would pass all of them. This one points the directory somewhere the
        derivation cannot produce, which is the only way to tell them apart.

        It matters beyond tidiness: sharing that directory is the whole
        condition under which an MCP session survives being served by another
        instance (see ``docs/CAPACITY.md`` and
        ``backend/core/tests/test_multi_instance_acceptance.py``). A server
        that ignored the override would silently give every instance its own
        container-local session store.
        """
        from backend.api_host import create_app, AppConfig

        root = tmp_path / "explicit"
        web_dir = root / "web"
        widget_dir = root / "widget"
        web_dir.mkdir(parents=True)
        widget_dir.mkdir(parents=True)
        (web_dir / "index.html").write_text("<html></html>")
        (widget_dir / "index.html").write_text("<html></html>")
        graph_file = root / "graph.json"
        graph_file.write_text('{"nodes": [], "edges": []}')

        elsewhere = tmp_path / "somewhere-else" / "shared-sessions"
        config = AppConfig(
            graph_file=str(graph_file),
            web_static_path=str(web_dir),
            widget_static_path=str(widget_dir),
            sessions_dir=str(elsewhere),
            auth_enabled=False,
        )

        app = create_app(config)

        assert (
            app.state.session_manager.template_store._backend.directory
            == elsewhere / "templates"
        )
        assert app.state.session_store._backend.directory == elsewhere, (
            "the server did not use the session directory it was configured "
            "with, so SESSIONS_DIR does not reach the store and a "
            "multi-instance deployment cannot point its instances at shared "
            "storage"
        )

    def test_a_relative_data_graph_path_resolves_against_the_project_root(
        self, monkeypatch
    ):
        """The branch the deployment rule names, which nothing else pins.

        `get_graph_path()` resolves a relative ``GRAPH_FILE`` against the
        project root when the file exists there OR the path contains
        ``data/`` — the second is how the documented
        ``data/active/graph.json`` lands on a first boot, with no file
        present.

        The branch is not unreached — ``test_multi_instance_acceptance.py``
        constructs a bare ``AppConfig()``, whose default ``GRAPH_FILE`` is the
        relative ``"graph.json"`` — but until this test nothing pinned its
        OUTCOME, while ``docs/CAPACITY.md`` turns its multi-instance session
        condition on it.

        Note what the expected value is built from: the project root
        directly, NOT ``get_graph_path()``. That matters, and
        ``test_multi_instance_acceptance.py::
        test_the_default_directory_is_derived_from_the_graph_path`` shows why:
        it asserts ``resolve_sessions_dir() == get_graph_path().parent /
        "sessions"``, the production method on both sides, so a change to the
        resolution moves both sides together and the test cannot notice.
        """
        from backend.api_host.config import AppConfig

        monkeypatch.delenv("SESSIONS_DIR", raising=False)
        project_root = Path(__file__).resolve().parents[3]

        # The `data/` clause is only distinguishable from `candidate.exists()`
        # while this file is absent - and it is gitignored, so it IS absent in
        # a clean checkout but present on any tree where the app has been run
        # locally with the default GRAPH_FILE. Without this the test would
        # quietly stop discriminating there rather than fail.
        assert not (project_root / "data" / "active" / "graph.json").exists(), (
            "this tree has a real data/active/graph.json, so the exists() "
            "branch would carry this assertion and the data/ clause it is "
            "written for would go untested"
        )

        resolved = AppConfig(graph_file="data/active/graph.json").resolve_sessions_dir()

        assert resolved == project_root / "data" / "active" / "sessions", (
            "a relative data/ graph path no longer resolves against the "
            "project root, so the sessions directory moves with it and a "
            "deployment's shared volume is no longer where the graph is"
        )

    def test_a_relative_non_data_graph_path_resolves_against_the_backend_dir(
        self, monkeypatch
    ):
        """The other branch of the same rule, pinned the same way."""
        from backend.api_host.config import AppConfig

        monkeypatch.delenv("SESSIONS_DIR", raising=False)
        backend_dir = Path(__file__).resolve().parents[2]

        resolved = AppConfig(graph_file="nowhere/graph.json").resolve_sessions_dir()

        assert resolved == backend_dir / "nowhere" / "sessions", (
            "a relative non-data graph path no longer falls back to the "
            "backend directory"
        )

    def test_the_server_derives_the_default_beside_the_graph(self, tmp_path):
        """The other half of the same knob.

        The test above pins that an explicit ``SESSIONS_DIR`` is honoured. This
        one pins where the directory goes when it is NOT set — a server that
        derived, say, ``graph_parent/"sess2"`` would still isolate two apps
        from each other and would still honour an explicit override, so every
        other test here would pass while the documented default was wrong.
        """
        from backend.api_host import create_app, AppConfig

        root = tmp_path / "derived"
        web_dir = root / "web"
        widget_dir = root / "widget"
        web_dir.mkdir(parents=True)
        widget_dir.mkdir(parents=True)
        (web_dir / "index.html").write_text("<html></html>")
        (widget_dir / "index.html").write_text("<html></html>")
        graph_file = root / "graph.json"
        graph_file.write_text('{"nodes": [], "edges": []}')

        config = AppConfig(
            graph_file=str(graph_file),
            web_static_path=str(web_dir),
            widget_static_path=str(widget_dir),
            sessions_dir=None,
            auth_enabled=False,
        )

        app = create_app(config)

        assert app.state.session_store._backend.directory == root / "sessions", (
            "the server did not put the default session directory beside the "
            "graph file, so docs/CAPACITY.md describes the wrong path for a "
            "deployment that never sets SESSIONS_DIR"
        )

    def test_apps_that_omit_sessions_dir_but_share_a_graph_parent_do_share_a_store(
        self, tmp_path
    ):
        """Reproduces the actual pre-fix mechanism: AppConfig.sessions_dir left
        unset falls back to ``graph_path.parent / "sessions"`` (server.py), and
        tempfile.NamedTemporaryFile() places every graph file directly under the
        bare system temp dir by default — so two apps that both omit
        sessions_dir end up pointed at the identical on-disk session store."""
        from backend.api_host import create_app, AppConfig

        shared_graph_parent = tmp_path / "shared-graph-parent"
        shared_graph_parent.mkdir()

        def make_app_without_sessions_dir(name: str) -> TestClient:
            root = tmp_path / name
            web_dir = root / "web"
            widget_dir = root / "widget"
            web_dir.mkdir(parents=True)
            widget_dir.mkdir(parents=True)
            (web_dir / "index.html").write_text("<html></html>")
            (widget_dir / "index.html").write_text("<html></html>")
            graph_file = shared_graph_parent / f"{name}-graph.json"
            graph_file.write_text('{"nodes": [], "edges": []}')
            config = AppConfig(
                graph_file=str(graph_file),
                web_static_path=str(web_dir),
                widget_static_path=str(widget_dir),
                auth_enabled=False,
            )
            return TestClient(create_app(config))

        app_a = make_app_without_sessions_dir("app-a")
        app_b = make_app_without_sessions_dir("app-b")

        assert (
            app_a.app.state.session_store._backend.directory
            == app_b.app.state.session_store._backend.directory
        )

        sid = "1234-9999-0000-0000"
        app_a.app.state.session_manager.get_or_create(sid)
        assert app_b.get(f"/api/sessions/{sid}").status_code == 200

    def test_two_independently_configured_apps_do_not_share_a_session_store(
        self, tmp_path
    ):
        """This is the fixed state: every fixture/test app in this suite now
        passes an explicit, per-app sessions_dir (see app_config and
        test_app_empty_graph in conftest.py), so the leak mechanism the
        previous test reproduces cannot occur in the actual test suite."""
        app_a = self._make_app(tmp_path, "app-a")
        app_b = self._make_app(tmp_path, "app-b")

        sid = "1234-5678-0000-0000"
        app_a.app.state.session_manager.get_or_create(sid)
        resp = app_a.post(
            f"/api/sessions/{sid}/ops",
            json={
                "client_id": "c1",
                "ops": [{"op": "nodes_added", "node_ids": ["node-x"]}],
            },
        )
        assert resp.status_code == 200

        assert app_a.get(f"/api/sessions/{sid}").status_code == 200
        # A session materialised in app A's store must stay invisible to a
        # second, independently configured app using the same id.
        assert app_b.get(f"/api/sessions/{sid}").status_code == 404


def test_appearance_writes_require_current_permission_and_capability(
    test_app, monkeypatch
):
    """Appearance sessions reject read-only callers and incompatible writers."""
    sid = test_app.post("/api/sessions", json={}).json()["id"]
    url = f"/api/sessions/{sid}/ops"
    op = dict(
        op="type_shape_set",
        type="Thing",
        selection={"builtin": True},
        version=1,
        base_revision=0,
        operation_id="appearance",
    )
    body = dict(client_id="first", appearance_version=1, ops=[op])
    inserted = dict(
        client_id="first",
        ops=[
            dict(
                op="nodes_replaced",
                node_ids=["a"],
                inserted_shape_overrides={"a": {"builtin": True}},
            )
        ],
    )
    monkeypatch.setenv("COMMUNITYOVERVIEW_AUTHORIZATION_MODE", "read-only")
    assert (
        test_app.post(url, json={**inserted, "appearance_version": 1}).status_code
        == 403
    )
    assert test_app.post(url, json=body).status_code == 403
    assert test_app.get(f"/api/sessions/{sid}").json()["seq"] == 0
    manager = test_app.app.state.session_manager
    original_apply = manager.apply_ops

    async def concurrent_appearance(*args, **kwargs):
        session = manager.get_session(sid)
        session.state["shape_overrides"]["a"] = {"builtin": True}
        return await original_apply(*args, **kwargs)

    monkeypatch.setattr(manager, "apply_ops", concurrent_appearance)
    membership = dict(
        client_id="first",
        appearance_version=1,
        ops=[dict(op="nodes_removed", node_ids=["a"])],
    )
    assert test_app.post(url, json=membership).status_code == 403
    assert manager.get_session(sid).state["shape_overrides"] == {"a": {"builtin": True}}
    manager.get_session(sid).state["shape_overrides"].clear()
    monkeypatch.setattr(manager, "apply_ops", original_apply)
    monkeypatch.delenv("COMMUNITYOVERVIEW_AUTHORIZATION_MODE")
    assert test_app.post(url, json=inserted).status_code == 409
    assert manager.get_session(sid).seq == 0
    assert test_app.post(url, json={**body, "appearance_version": 2}).status_code == 409
    applied = test_app.post(url, json=body)
    assert applied.status_code == 200
    assert test_app.post(url, json=body).json()["seq"] == applied.json()["seq"]
    retry = test_app.post(url, json={**body, "client_id": "second"})
    assert retry.status_code == 200
    assert retry.json()["seq"] == applied.json()["seq"]
    conflict = test_app.post(
        url,
        json={**body, "client_id": "second", "ops": [{**op, "operation_id": "new"}]},
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["error"] == "shape_revision_conflict"
    legacy = dict(client_id="old", ops=[dict(op="nodes_hidden", node_ids=["a"])])
    assert test_app.post(url, json=legacy).status_code == 409

    undo_url = f"/api/sessions/{sid}/undo"
    replay = dict(client_id="first", appearance_version=1)
    monkeypatch.setenv("COMMUNITYOVERVIEW_AUTHORIZATION_MODE", "read-only")
    assert test_app.post(undo_url, json=replay).status_code == 403
    monkeypatch.delenv("COMMUNITYOVERVIEW_AUTHORIZATION_MODE")
    assert test_app.post(undo_url, json={"client_id": "first"}).status_code == 409
    assert test_app.post(undo_url, json=replay).status_code == 200
    assert test_app.get(f"/api/sessions/{sid}").json()["state"]["type_shapes"] == {}
    session = manager.get_session(sid)
    saved_activity = session.activity_log[:]
    session.activity_log.clear()
    assert test_app.post(url, json=legacy).status_code == 409
    assert test_app.post(undo_url, json={"client_id": "first"}).status_code == 409
    session.activity_log[:] = saved_activity
    assert test_app.post(f"/api/sessions/{sid}/redo", json=replay).status_code == 200
    assert test_app.get(f"/api/sessions/{sid}").json()["state"]["type_shapes"] == {
        "Thing": {"builtin": True}
    }


@pytest.mark.parametrize("endpoint", ["undo", "redo"])
def test_history_requires_capability_after_appearance_activity_pruned(
    test_app, endpoint
):
    sid = test_app.post("/api/sessions", json={}).json()["id"]
    session = test_app.app.state.session_manager.get_session(sid)
    session.state["type_shapes"] = {"Thing": {"builtin": True}}
    session.activity_log.clear()
    response = test_app.post(
        f"/api/sessions/{sid}/{endpoint}", json={"client_id": "old"}
    )
    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "appearance_version_required"


def test_implicit_rename_reports_storage_failure(test_app, monkeypatch):
    store = test_app.app.state.session_manager.store
    sid = "9999-9996-0000-0000"

    def fail(_document):
        raise OSError()

    monkeypatch.setattr(store._backend, "save", fail)
    response = test_app.patch(f"/api/sessions/{sid}", json={"name": "named"})
    assert response.status_code == 503
    assert response.json()["detail"]["error"] == "storage_error"
    assert store.get(sid) is None


@pytest.mark.parametrize("with_session_header", [False, True])
def test_template_routes_crud(test_app, with_session_header):
    sid = test_app.post("/api/sessions", json={"name": "source"}).json()["id"]
    headers = {"x-communityoverview-session-id": sid} if with_session_header else {}
    response = test_app.post(
        f"/api/sessions/{sid}/templates",
        json={"name": "Example", "expected_revision": 0},
        headers=headers,
    )
    assert response.status_code == 200
    doc = response.json()["template"]
    path = f"/api/templates/{doc['template_id']}"
    assert test_app.get(path, headers=headers).json()["template"] == doc
    assert test_app.get("/api/templates", headers=headers).json()["templates"] == [doc]
    changed = test_app.patch(
        path,
        json={"expected_revision": doc["revision"], "name": "New"},
        headers=headers,
    ).json()["template"]
    assert changed["name"] == "New"
    assert test_app.delete(
        path, params={"expected_revision": changed["revision"]}, headers=headers
    ).json()["deleted"]
    assert test_app.get(path, headers=headers).status_code == 404


def test_template_capture_retired_session(test_app):
    sid = test_app.post("/api/sessions", json={}).json()["id"]
    assert test_app.delete(f"/api/sessions/{sid}").status_code == 200
    response = test_app.post(
        f"/api/sessions/{sid}/templates",
        json={"name": "Example", "expected_revision": 0},
    )
    assert response.status_code == 404
    assert response.json() == {"success": False, "error": "session_not_found"}


@pytest.mark.parametrize(
    "code,status",
    [
        ("access_denied", 403),
        ("revision_conflict", 409),
        ("staged_changes", 409),
        ("nodes_limit", 413),
        ("edges_limit", 413),
        ("annotations_limit", 413),
    ],
)
def test_template_route_failure_status(test_app, monkeypatch, code, status):
    from backend.service import templates

    monkeypatch.setattr(
        templates, "save_template", lambda *args: {"success": False, "error": code}
    )
    response = test_app.post("/api/sessions/1234-5678-0000-0000/templates", json={})
    assert response.status_code == status
    assert response.json()["error"] == code


@pytest.mark.parametrize(
    "method,path,params",
    [
        ("get", "/api/templates", {"limit": "bad"}),
        ("delete", "/api/templates/1234-5678-0000-0000", {"expected_revision": "bad"}),
    ],
)
def test_template_invalid_integer_query(test_app, method, path, params):
    response = getattr(test_app, method)(path, params=params)
    assert response.status_code == 400
    assert response.json() == {"success": False, "error": "invalid_request"}
