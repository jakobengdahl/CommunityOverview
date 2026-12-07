"""The Agent mode contract: write validation, availability and core runs."""

import pytest
from pydantic import ValidationError

from backend.config import agent_modes
from backend.config.agent_modes import AgentModeError, AgentModesConfig

CATALOG = AgentModesConfig(
    built_in=[
        {
            "id": "reviewer",
            "name": "Reviewer",
            "task_prompt": "Review",
            "capabilities": ["graph.read"],
        },
        {"id": "retired", "name": "Retired", "task_prompt": "Old", "enabled": False},
    ],
    external_connectors=[
        {"id": "hosted", "name": "Hosted", "capabilities": ["graph.write"]},
        {"id": "paused", "name": "Paused", "enabled": False},
    ],
)
EXTERNAL = {"connector_id": "hosted", "secret_ref": "secret://hosted/agent-token"}


def agent(**metadata):
    return {"id": "a1", "type": "Agent", "metadata": metadata}


def refusal(before, after):
    try:
        agent_modes.check_write(before, after, CATALOG)
    except AgentModeError as exc:
        return exc.code
    return None


@pytest.mark.parametrize(
    "metadata, code",
    [
        ({}, None),
        ({"agent_mode": "manual"}, None),
        ({"agent_mode": "robot"}, "invalid_agent_mode"),
        ({"agent_mode": "built_in"}, "built_in_id_missing"),
        ({"agent_mode": "built_in", "built_in_id": "nope"}, "built_in_not_found"),
        ({"agent_mode": "built_in", "built_in_id": "retired"}, "built_in_disabled"),
        ({"agent_mode": "built_in", "built_in_id": "reviewer"}, None),
        ({"agent_mode": "external"}, "external_config_invalid"),
        ({"agent_mode": "external", "external": EXTERNAL}, None),
        (
            {"agent_mode": "external", "external": {**EXTERNAL, "token": "abc"}},
            "external_config_invalid",
        ),
        (
            {"agent_mode": "external", "external": {**EXTERNAL, "secret_ref": "abc"}},
            "external_config_invalid",
        ),
        (
            {
                "agent_mode": "external",
                "external": {**EXTERNAL, "secret_ref": "secret://x y"},
            },
            "external_config_invalid",
        ),
        # Only secret://<connector-id>/<name> is accepted, so no credential
        # fits behind the prefix.
        *[
            (
                {"agent_mode": "external", "external": {**EXTERNAL, "secret_ref": r}},
                code,
            )
            for r, code in [
                ("secret://hosted/openai-api-key2", None),
                ("secret://hosted/agent-token\n", "external_config_invalid"),
                ("secret://agent-token", "external_config_invalid"),
                ("secret://other/agent-token", "external_config_invalid"),
                ("secret://hosted/sk-proj-example", "external_config_invalid"),
                (
                    "secret://hosted/xoxc-example",
                    "external_config_invalid",
                ),
                ("secret://hosted/eyJhbGciOiJIUzI1NiJ9", "external_config_invalid"),
                (
                    "secret://hosted/a3f9c2e1b4d5f6a7b8c9d0e1f2a3b4c5",
                    "external_config_invalid",
                ),
                ("secret://hosted/sk-abcdefghijklmnop", "external_config_invalid"),
                ("secret://hosted/sk-abcdefghijk", "external_config_invalid"),
                ("secret://hosted/abcdefghijklm", "external_config_invalid"),
            ]
        ],
        (
            {
                "agent_mode": "external",
                "external": {
                    "connector_id": "x",
                    "secret_ref": "secret://x/agent-token",
                },
            },
            "connector_not_found",
        ),
        (
            {
                "agent_mode": "external",
                "external": {
                    "connector_id": "paused",
                    "secret_ref": "secret://paused/agent-token",
                },
            },
            "connector_disabled",
        ),
        # The external block never carries more than references, in any mode.
        ({"external": {**EXTERNAL, "api_key": "abc"}}, "external_config_invalid"),
        ({"external": None}, None),
    ],
)
def test_a_new_agent_is_refused_for_exactly_an_invalid_mode_configuration(
    metadata, code
):
    assert refusal(None, agent(**metadata)) == code


def test_only_the_mode_fields_a_write_changes_are_judged():
    stale = agent(agent_mode="built_in", built_in_id="removed", enabled=True)
    # Editing, disabling or leaving the mode keeps working for a dangling ref.
    assert refusal(stale, {**stale, "name": "Renamed"}) is None
    assert refusal(stale, agent(**{**stale["metadata"], "enabled": False})) is None
    assert refusal(stale, agent(agent_mode="manual", built_in_id="removed")) is None
    # A stored invalid mode does not let a changed external block through.
    invalid = agent(agent_mode="robot")
    leak = agent(agent_mode="robot", external={**EXTERNAL, "token": "x"})
    assert refusal(invalid, leak) == "external_config_invalid"
    # Pointing it at another missing definition is a change, and refused.
    assert refusal(stale, agent(agent_mode="built_in", built_in_id="gone")) == (
        "built_in_not_found"
    )
    assert (
        refusal(None, {"id": "n", "type": "Actor", "metadata": {"agent_mode": 1}})
        is None
    )
    # A replacement or deletion cannot drop a stored mode; a legacy node with
    # no mode stays editable.
    external = agent(agent_mode="external", external=EXTERNAL)
    assert refusal(external, agent(external=EXTERNAL)) == "invalid_agent_mode"
    assert refusal(agent(), agent(enabled=False)) is None


@pytest.mark.parametrize(
    "metadata, availability, code, capabilities",
    [
        ({}, "available", None, []),
        (
            {"subscription_id": "s", "mcp_integration_ids": ["GRAPH"]},
            "available",
            None,
            ["trigger:event", "integration:GRAPH"],
        ),
        ({"enabled": False}, "disabled", None, []),
        ({"agent_mode": "robot"}, "unavailable", "invalid_agent_mode", []),
        # An imported invalid external block disables every mode.
        ({"external": {"api_key": "k"}}, "unavailable", "external_config_invalid", []),
        (
            {"agent_mode": "built_in", "built_in_id": "reviewer", "external": "k"},
            "unavailable",
            "external_config_invalid",
            [],
        ),
        (
            {"agent_mode": "built_in", "built_in_id": "reviewer"},
            "available",
            None,
            ["graph.read"],
        ),
        (
            {"agent_mode": "built_in", "built_in_id": "removed"},
            "unavailable",
            "built_in_not_found",
            [],
        ),
        (
            {"agent_mode": "built_in", "built_in_id": "retired", "enabled": False},
            "unavailable",
            "built_in_disabled",
            [],
        ),
        (
            {"agent_mode": "external", "external": EXTERNAL},
            "available",
            None,
            ["graph.write"],
        ),
        (
            {
                "agent_mode": "external",
                "external": {
                    "connector_id": "x",
                    "secret_ref": "secret://x/agent-token",
                },
            },
            "unavailable",
            "connector_not_found",
            [],
        ),
    ],
)
def test_availability_reports_state_error_code_and_capabilities(
    metadata, availability, code, capabilities
):
    status = agent_modes.availability(agent(**metadata), CATALOG)
    assert status["availability"] == availability
    assert (status["error"] or {}).get("code") == code
    assert status["capabilities"] == capabilities


def test_core_runs_take_the_built_in_definition_and_refuse_external_agents():
    run = agent_modes.resolve_core_run(
        "a1",
        {"agent_mode": "built_in", "built_in_id": "reviewer"},
        "own",
        ["X"],
        CATALOG,
    )
    assert run == {
        "task_prompt": "Review",
        "mcp_integration_ids": ["GRAPH"],
        "exact_integrations": True,
    }
    assert agent_modes.resolve_core_run("a1", {}, "own", ["X"], CATALOG) == {
        "task_prompt": "own",
        "mcp_integration_ids": ["X"],
    }
    with pytest.raises(AgentModeError) as refused:
        agent_modes.resolve_core_run(
            "a1", {"agent_mode": "external", "external": EXTERNAL}, "", [], CATALOG
        )
    assert refused.value.code == agent_modes.ERR_EXTERNAL_RUNTIME


def test_public_catalog_lists_enabled_choices_without_prompts():
    public = CATALOG.public()
    assert [c["id"] for c in public["built_in"]] == ["reviewer"]
    assert [c["id"] for c in public["external_connectors"]] == ["hosted"]
    assert "task_prompt" not in public["built_in"][0]


@pytest.mark.parametrize(
    "section",
    [
        {"built_in": [{"id": "a", "name": "A", "task_prompt": "x"}] * 2},
        {"external_connectors": [{"id": "a", "name": "A", "api_key": "secret"}]},
        {"built_in": [{"id": "bad id", "name": "A", "task_prompt": "x"}]},
    ],
)
def test_catalog_refuses_duplicate_ids_unknown_keys_and_bad_ids(section):
    with pytest.raises(ValidationError):
        AgentModesConfig(**section)
