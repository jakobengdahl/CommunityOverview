# covers: backend/api_host/server.py
"""The hosted app renders 4xx bodies that echo a lone surrogate instead of 500."""

from backend.core import Node, NodeType

HEADERS = {"content-type": "application/json"}


def test_app_keeps_its_conflict_status_when_the_error_detail_holds_a_lone_surrogate(
    test_app_empty_graph,
):
    node = '{"nodes":[{"id":"dup\\ud800","type":"Actor","name":"A"}],"edges":[]'
    # REST replaces a non-UUID id, so the existing node comes from storage.
    test_app_empty_graph.app.state.graph_storage.add_nodes(
        [Node(id="dup\ud800", type=NodeType.ACTOR, name="A")], []
    )

    response = test_app_empty_graph.post(
        "/api/nodes", content=node + ',"expect_absent":true}', headers=HEADERS
    )

    assert response.status_code == 409


def test_app_keeps_422_when_the_rejected_input_holds_a_lone_surrogate(
    test_app_empty_graph,
):
    response = test_app_empty_graph.post(
        "/api/nodes", content='{"nodes":"bad\\ud800","edges":[]}', headers=HEADERS
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["input"] == "bad\ud800"
