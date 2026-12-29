# covers: backend/ui/agent_stringency.py
"""The suggested stringency level for a background agent's task."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.ui import DocumentService, create_ui_router
from backend.ui.agent_stringency import MAX_ADDITION_LENGTH

LONG = "x" * (MAX_ADDITION_LENGTH + 1)


@pytest.mark.parametrize(
    "answer,expected",
    [
        (
            'Sure:\n```json\n{"level": "strict", "prompt_addition": " Check names. "}\n```',
            {"level": "strict", "prompt_addition": "Check names."},
        ),
        ('{"level": "free"}', {"level": "free", "prompt_addition": ""}),
        (
            json.dumps({"level": "free", "prompt_addition": LONG}),
            {"level": "free", "prompt_addition": LONG[:-1]},
        ),
        ('{"level": "root", "prompt_addition": "x"}', None),
        ('{"level": ["free"], "prompt_addition": 1}', None),
        ("{not json}", None),
        ("no idea", None),
    ],
)
def test_only_a_known_level_is_suggested_and_no_tool_is_offered(
    chat_service, answer, expected
):
    service, llm = chat_service
    llm.mock_text_response = answer
    app = FastAPI()
    app.include_router(create_ui_router(service, DocumentService()), prefix="/ui")

    response = TestClient(app).post(
        "/ui/agent-stringency", json={"task_prompt": "Tidy up"}
    )

    assert response.status_code == (200 if expected else 502)
    failure = {"detail": "No suggestion available"}
    assert response.json() == (expected or failure)
    assert llm.received_tools == [[]]
    assert llm.received_messages == [[{"role": "user", "content": "Tidy up"}]]
