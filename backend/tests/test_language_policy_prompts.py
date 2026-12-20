# covers: backend/llm/language_policy.py, backend/llm/user_guidance.py, backend/service/mcp_tools.py
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.core.write_modes import WRITE_MODE_DIRECT, WRITE_MODE_STAGED
from backend.llm.language_policy import (
    format_language_policy_for_prompt,
    get_language_policy,
)
from backend.llm.user_guidance import (
    ARRANGE_RULES,
    CONNECT_SESSION_LABEL,
    EDGE_HONESTY_RULES,
    COPY_LINK_LABEL,
    RECENT_SESSIONS_LABEL,
    describe_write_mode,
    format_arrange_guidance,
    format_coverage_guidance,
    format_existing_node_guidance,
    format_user_guidance,
    format_view_change_guidance,
)


@pytest.fixture(autouse=True)
def configured_test_schema():
    from backend.config import config_loader

    test_config_path = str(
        Path(__file__).parent.parent.parent / "config" / "test" / "schema_config.json"
    )
    os.environ["SCHEMA_FILE"] = test_config_path
    config_loader.reset_loader()
    yield
    config_loader.reset_loader()
    del os.environ["SCHEMA_FILE"]


def test_system_prompt_includes_language_policy():
    from backend.ui.chat_logic import _build_system_prompt

    prompt = _build_system_prompt()

    assert "LANGUAGE POLICY:" in prompt
    assert "Mode: required" in prompt
    assert "Primary language for graph content: en" in prompt
    assert "Allowed languages for graph content: en" in prompt
    assert "Graph content must be written in English." in prompt


def test_external_language_policy_instructions_allow_user_language_separately():
    from backend.config import config_loader

    instructions = format_language_policy_for_prompt(
        config_loader.get_presentation(), external_agent=True
    )

    assert "LANGUAGE POLICY:" in instructions
    assert "Mode: required" in instructions
    assert "Primary language for graph content: en" in instructions
    assert "Allowed languages for graph content: en" in instructions
    assert "Graph content must be written in English." in instructions
    assert "You may still respond to the user in their own language" in instructions


def test_no_language_is_assumed_when_none_is_configured():
    # default_language always has a code default; it is no policy.
    presentation = {"default_language": "en", "language_policy": {}}
    policy = get_language_policy(presentation)

    assert policy["primary_language"] is None
    assert policy["allowed_languages"] == []
    assert format_language_policy_for_prompt(
        presentation
    ) == format_language_policy_for_prompt({})


def test_chat_prompt_and_mcp_instructions_share_policy_and_user_guidance():
    from backend.api_host.mcp_mount import build_mcp_instructions
    from backend.config import config_loader
    from backend.ui.chat_logic import _build_system_prompt

    presentation = config_loader.get_presentation()
    prompt = _build_system_prompt()
    instructions = build_mcp_instructions(skills_fallback=False)

    assert format_language_policy_for_prompt(presentation) in prompt
    assert (
        format_language_policy_for_prompt(presentation, external_agent=True)
        in instructions
    )
    assert format_user_guidance() in prompt
    assert format_user_guidance() in instructions
    assert format_view_change_guidance("chat") in prompt
    assert format_view_change_guidance("mcp") in instructions
    assert format_existing_node_guidance() in prompt
    assert format_existing_node_guidance() in instructions


def test_both_assistants_arrange_by_connection_and_add_nothing_unrequested():
    from backend.api_host.mcp_mount import build_mcp_instructions
    from backend.ui.chat_logic import _build_system_prompt

    guidance = format_arrange_guidance()
    for rule in (*ARRANGE_RULES.values(), *EDGE_HONESTY_RULES.values()):
        assert rule in guidance
    assert {
        "keep_connected_close",
        "type_grouping_on_request",
        "no_unrequested_annotations",
        "few_tool_steps",
    } <= set(ARRANGE_RULES)
    assert {"say_when_unconnected", "claim_only_confirmed_edges"} <= set(
        EDGE_HONESTY_RULES
    )
    assert guidance in _build_system_prompt()
    assert guidance in build_mcp_instructions(skills_fallback=False)


def test_mcp_instructions_state_the_configured_default_write_mode():
    from backend.api_host.mcp_mount import build_mcp_instructions

    staged = build_mcp_instructions(
        skills_fallback=False, default_write_mode=WRITE_MODE_STAGED
    )

    assert format_user_guidance(WRITE_MODE_STAGED) in staged
    assert describe_write_mode(WRITE_MODE_STAGED) in staged
    # Shared visibility is stated only for writes that land in the shared graph.
    assert describe_write_mode(WRITE_MODE_DIRECT) not in staged
    assert describe_write_mode(WRITE_MODE_DIRECT) != describe_write_mode(
        WRITE_MODE_STAGED
    )


@pytest.mark.parametrize("mode", [WRITE_MODE_STAGED, WRITE_MODE_DIRECT])
def test_chat_turn_reports_the_sessions_actual_write_mode(mode):
    from backend.ui.chat_service import ChatService

    manager = SimpleNamespace(
        write_modes=SimpleNamespace(mode_of={"sid": mode}.__getitem__)
    )
    chat = SimpleNamespace(
        _graph_service=SimpleNamespace(
            session_gate=SimpleNamespace(session_manager=manager)
        )
    )

    context = ChatService._format_write_mode_context(chat, "sid")

    assert describe_write_mode(mode) in context


@pytest.mark.parametrize(
    "key, label",
    [
        ("copy_link", COPY_LINK_LABEL),
        ("recent_sessions", RECENT_SESSIONS_LABEL),
        # Recent sessions is per-browser; a session never opened here (no
        # session_url) is only reachable by connecting via its ID.
        ("connect_session", CONNECT_SESSION_LABEL),
    ],
)
def test_user_guidance_names_session_controls_by_their_web_app_labels(key, label):
    """Every session control the guidance names matches the web app label."""
    en_path = Path(__file__).parents[2] / "frontend/web/src/i18n/en.json"
    sessions = json.loads(en_path.read_text(encoding="utf-8"))["sessions"]

    assert sessions[key] == label
    assert label in format_user_guidance()


COVERAGE = "Covers national agencies well; regional bodies are sparse."


def _with_coverage(text):
    from backend.config import config_loader

    original = config_loader.get_presentation
    return patch.object(
        config_loader,
        "get_presentation",
        lambda: {**original(), "coverage_description": text},
    )


def test_both_assistants_get_the_coverage_note_only_when_it_is_set():
    from backend.api_host.mcp_mount import build_mcp_instructions
    from backend.ui.chat_logic import _build_system_prompt

    unset_prompt = _build_system_prompt()
    unset_instructions = build_mcp_instructions(skills_fallback=False)
    with _with_coverage(COVERAGE):
        prompt = _build_system_prompt()
        instructions = build_mcp_instructions(skills_fallback=False)

    guidance = format_coverage_guidance(COVERAGE)
    assert COVERAGE in guidance
    assert format_coverage_guidance("") == ""
    # Set, the note is added to both; unset, nothing else differs.
    assert prompt.replace(guidance, "") == unset_prompt
    assert instructions.replace(guidance, "") == unset_instructions
    assert guidance in prompt and guidance in instructions


def test_describe_graph_returns_the_coverage_note_only_when_it_is_set(tmp_path):
    from backend.api_host import create_app
    from backend.api_host.config import AppConfig

    app = create_app(AppConfig(graph_file=str(tmp_path / "graph.json")))
    describe_graph = app.state.tools_map["describe_graph"]

    assert "coverage_description" not in describe_graph()
    with patch(
        "backend.service.mcp_tools.get_coverage_description", return_value=COVERAGE
    ):
        described = describe_graph()
    assert described["coverage_description"] == COVERAGE
    assert "node_count" in described
