"""
Tests for agent configuration models.
"""

import json
import os
from unittest.mock import patch

import pytest

from backend.agents.config import (
    AGENTS_WORKSPACE_ENV_VAR,
    MCPIntegration,
    AgentConfig,
    AgentsSettings,
    FS_SERVER_PACKAGE,
    MCPTransport,
    REDACTED_ENV_VALUE,
    agent_workspace_dir,
)
from backend.agents import mcp_loader
from backend.agents.mcp_loader import MCPLoader
from backend.agents.secrets import SECRET_REF_PREFIX


class TestMCPIntegration:
    """Tests for MCPIntegration dataclass."""

    def test_create_http_integration(self):
        """Test creating an HTTP-based MCP integration."""
        integration = MCPIntegration(
            id="GRAPH",
            name="Graph API",
            transport=MCPTransport.HTTP,
            url="http://localhost:8000/mcp",
            description="Graph tools",
        )

        assert integration.id == "GRAPH"
        assert integration.transport == MCPTransport.HTTP
        assert integration.url == "http://localhost:8000/mcp"
        assert integration.command is None

    def test_create_stdio_integration(self):
        """Test creating a stdio-based MCP integration."""
        integration = MCPIntegration(
            id="FS",
            name="Filesystem",
            transport=MCPTransport.STDIO,
            command=["/usr/bin/node", "mcp-fs-server", "--read-only"],
            description="Filesystem tools",
        )

        assert integration.id == "FS"
        assert integration.transport == MCPTransport.STDIO
        assert integration.command == ["/usr/bin/node", "mcp-fs-server", "--read-only"]
        assert integration.url is None

    def test_to_dict(self):
        """Test converting integration to dictionary."""
        integration = MCPIntegration(
            id="WEB",
            name="Web Fetch",
            transport=MCPTransport.HTTP,
            url="http://operator:password@private-host.invalid/mcp?token=url-secret",
            description="Web tools",
        )

        result = integration.to_dict()

        assert result["id"] == "WEB"
        assert result["transport"] == "http"
        assert "url" not in result
        assert integration.url not in json.dumps(result)
        assert result["description"] == "Web tools"

    def test_to_dict_redacts_literal_env_secret(self):
        """A literal env value is never serialized; secret:// refs survive."""
        integration = MCPIntegration(
            id="SEARCH",
            name="Brave Search",
            transport=MCPTransport.BUILTIN,
            env={
                "BRAVE_API_KEY": "sk-literal-plaintext-secret",
                "REF_KEY": f"{SECRET_REF_PREFIX}BRAVE_API_KEY",
            },
        )

        result = integration.to_dict()

        assert "sk-literal-plaintext-secret" not in str(result)
        assert result["env"]["BRAVE_API_KEY"] == REDACTED_ENV_VALUE
        assert result["env"]["REF_KEY"] == f"{SECRET_REF_PREFIX}BRAVE_API_KEY"


class TestAgentConfig:
    """Tests for AgentConfig model."""

    def test_from_node_basic(self, sample_agent_node):
        """Test creating AgentConfig from a mock node."""
        config = AgentConfig.from_node(sample_agent_node)

        assert config.agent_id == "agent-001"
        assert config.name == "Test Agent"
        assert config.enabled is True
        assert config.prompts.task_prompt == "Process events and log a summary."
        assert config.subscription_id == "sub-001"
        assert config.mcp_integration_ids == ["GRAPH"]

    def test_from_node_disabled(self, sample_agent_node):
        """Test AgentConfig with disabled agent."""
        sample_agent_node.metadata["enabled"] = False

        config = AgentConfig.from_node(sample_agent_node)

        assert config.enabled is False

    def test_from_node_missing_agent_config(self, sample_agent_node):
        """Test AgentConfig with missing agent configuration."""
        # Clear metadata essentially
        sample_agent_node.metadata = {}

        config = AgentConfig.from_node(sample_agent_node)

        # Should use defaults
        assert config.enabled is True  # default is True
        assert config.prompts.task_prompt == ""
        assert config.mcp_integration_ids == []

    def test_from_node_multiple_integrations(self, sample_agent_node):
        """Test AgentConfig with multiple MCP integrations."""
        sample_agent_node.metadata["mcp_integration_ids"] = ["GRAPH", "WEB", "SEARCH"]

        config = AgentConfig.from_node(sample_agent_node)

        assert config.mcp_integration_ids == ["GRAPH", "WEB", "SEARCH"]

    @pytest.mark.parametrize(
        "forged",
        [{"enabled": "false"}, {"tool_allowlist": "x"}, {"autonomy_level": "root"}],
    )
    def test_metadata_no_write_path_accepts_never_runs(self, sample_agent_node, forged):
        """An Agent stored with metadata the write rules refuse runs no worker."""
        sample_agent_node.metadata.update(forged)
        config = AgentConfig.from_node(sample_agent_node)
        assert config.metadata_error is not None
        assert config.runs_in_core is False


class TestAgentsSettings:
    """Tests for AgentsSettings global configuration."""

    def test_serialized_settings_omit_integration_connection_details(self):
        """Settings must not reintroduce credentials or argv hidden by integrations."""
        integration = MCPIntegration(
            id="CUSTOM",
            name="Custom",
            url="http://operator:password@private-host.invalid/mcp?token=url-secret",
            command=["/home/argv-marker/private-tool", "--token=argv-secret"],
        )

        result = AgentsSettings(mcp_integrations=[integration]).to_dict()
        serialized = json.dumps(result)

        assert "url" not in result["mcp_integrations"][0]
        assert "command" not in result["mcp_integrations"][0]
        for value in [integration.url, *integration.command]:
            assert value not in serialized

    def test_default_settings(self):
        """Test default settings when no environment variables set."""
        with patch.dict(os.environ, {}, clear=True):
            settings = AgentsSettings()

            assert settings.enabled is False
            assert settings.llm_provider == "openai"
            assert settings.max_agent_turns == 10

    def test_from_env_enabled(self):
        """Test loading settings from environment with agents enabled."""
        env = {
            "AGENTS_ENABLED": "true",
            "LLM_PROVIDER": "anthropic",
            "ANTHROPIC_API_KEY": "test-key",
        }

        with patch.dict(os.environ, env, clear=True):
            settings = AgentsSettings.from_env()

            assert settings.enabled is True
            assert settings.llm_provider == "anthropic"
            assert settings.anthropic_api_key == "test-key"

    def test_from_env_disabled_by_default(self):
        """Test that agents are disabled by default."""
        with patch.dict(os.environ, {}, clear=True):
            settings = AgentsSettings.from_env()

            assert settings.enabled is False

    def test_from_env_loads_model_profiles_from_schema_config(self, tmp_path):
        """Agent settings should use schema-configured model profiles."""
        import json
        from backend.config import config_loader

        config_file = tmp_path / "schema_config.json"
        config_file.write_text(
            json.dumps(
                {
                    "schema": {"node_types": {}, "relationship_types": {}},
                    "model_profiles": {
                        "profiles": [
                            {
                                "id": "agent-fast",
                                "name": "Agent Fast",
                                "provider": "openai",
                                "model": "gpt-4o-mini",
                                "default": True,
                                "credential_ref": "OPENAI_API_KEY",
                            }
                        ]
                    },
                }
            ),
            encoding="utf-8",
        )

        with patch.dict(os.environ, {"SCHEMA_FILE": str(config_file)}, clear=True):
            config_loader.reset_loader()
            settings = AgentsSettings.from_env()

        assert [profile.id for profile in settings.model_profiles] == ["agent-fast"]
        assert settings.resolve_model_profile(None).profile.id == "agent-fast"
        config_loader.reset_loader()

    def test_from_env_with_mcp_integrations_json(self):
        """Test loading MCP integrations from JSON environment variable."""
        import json

        integrations = [
            {"id": "CUSTOM", "transport": "http", "url": "http://custom.com/mcp"}
        ]
        env = {
            "AGENTS_ENABLED": "true",
            "MCP_INTEGRATIONS": json.dumps(integrations),
        }

        with patch.dict(os.environ, env, clear=True):
            settings = AgentsSettings.from_env()

            # Should include custom only (defaults are skipped if env var provided)
            ids = [i.id for i in settings.mcp_integrations]
            assert "CUSTOM" in ids
            assert "GRAPH" not in ids

    def test_mcp_integrations_cannot_widen_the_fs_root(self, tmp_path):
        """Only the pinned server on the workspace, with no env, stays enabled."""
        workspace = str(tmp_path / "ws")
        pinned = ["npx", "-y", FS_SERVER_PACKAGE]
        commands = [
            ["fs", "/"],
            ["fs", "/", workspace],
            ["fs", workspace],
            ["sh", "-c", "cat /etc/passwd", workspace],
            [*pinned, "../secrets", workspace],
            ["npx", "-y", "@modelcontextprotocol/server-filesystem", workspace],
            [*pinned, workspace],
            [*pinned, workspace],
        ]
        integrations = [
            {"id": "FS", "transport": "stdio", "command": c} for c in commands
        ]
        integrations[-2]["env"] = {"NODE_OPTIONS": "--require /tmp/x.js"}
        env = {
            AGENTS_WORKSPACE_ENV_VAR: workspace,
            "MCP_INTEGRATIONS": json.dumps(integrations),
        }

        with patch.dict(os.environ, env, clear=True):
            settings = AgentsSettings.from_env()

        enabled = [i.enabled for i in settings.mcp_integrations]
        assert enabled == [False] * 7 + [True]

    def test_default_mcp_integrations(self):
        """Test that GRAPH integration is included by default."""
        with patch.dict(os.environ, {"AGENTS_ENABLED": "true"}, clear=True):
            settings = AgentsSettings.from_env()

            ids = [i.id for i in settings.mcp_integrations]
            assert "GRAPH" in ids

    @pytest.mark.parametrize(
        "mcp_integrations",
        [
            None,
            # A config written for the old npm-package defaults.
            [
                {"id": i, "transport": "stdio", "command": ["npx", "-y", "pkg"]}
                for i in ("WEB", "SEARCH")
            ],
        ],
    )
    def test_web_and_search_are_served_builtin_and_spawn_nothing(
        self, mcp_integrations
    ):
        env = {"AGENTS_ENABLED": "true", "BRAVE_API_KEY": "k"}
        if mcp_integrations:
            env["MCP_INTEGRATIONS"] = json.dumps(mcp_integrations)
        with patch.dict(os.environ, env, clear=True):
            settings = AgentsSettings.from_env()
        web_search = [i for i in settings.mcp_integrations if i.id in ("WEB", "SEARCH")]
        if mcp_integrations is None:
            assert all(i.command is None for i in web_search)
            assert {i.transport for i in web_search} == {MCPTransport.BUILTIN}

        loader = MCPLoader(web_search)
        with (
            patch.object(mcp_loader, "StdioMCPClient") as client,
            patch("subprocess.Popen") as popen,
        ):
            loader.connect_all()

        client.assert_not_called()
        popen.assert_not_called()
        assert {t.namespaced_name for t in loader.get_all_tools()} == {
            "WEB__fetch",
            "SEARCH__search",
        }

    def test_search_without_brave_key_is_absent_and_says_which_key(self):
        with patch.dict(os.environ, {"AGENTS_ENABLED": "true"}, clear=True):
            settings = AgentsSettings.from_env()
        web = [i for i in settings.mcp_integrations if i.id == "WEB"]
        assert settings.get_integration("SEARCH") is None

        loader = MCPLoader(web)
        loader.connect_all()

        assert [t.namespaced_name for t in loader.get_all_tools()] == ["WEB__fetch"]
        assert "BRAVE_API_KEY" in loader.unavailable_integrations(["SEARCH"])["SEARCH"]


class TestAgentWorkspaceDir:
    """The one setting that decides where the agent's files live."""

    def _fs_command(self):
        with patch.dict(os.environ, {"AGENTS_ENABLED": "true"}, clear=True):
            integrations = AgentsSettings._get_default_integrations()
        fs = [i for i in integrations if i.id == "FS"]
        assert len(fs) == 1, "no FS integration in the defaults"
        return fs[0].command

    def test_filesystem_mcp_root_is_the_shared_workspace_setting(self):
        """The npx server and the built-in FS executor must get the same root.

        They are configured in different modules; if they drift apart the agent
        reads through one tree and writes through another.
        """
        with patch.dict(os.environ, {"AGENTS_ENABLED": "true"}, clear=True):
            expected = agent_workspace_dir()
        assert self._fs_command()[-1] == expected

    def test_filesystem_mcp_root_follows_the_override(self):
        """Overriding the setting moves the server's root with it."""
        with patch.dict(
            os.environ,
            {"AGENTS_ENABLED": "true", AGENTS_WORKSPACE_ENV_VAR: "/srv/workspace"},
            clear=True,
        ):
            integrations = AgentsSettings._get_default_integrations()
            fs = [i for i in integrations if i.id == "FS"][0]
        assert fs.command[-1] == "/srv/workspace"

    def test_override_is_honoured_and_expanded(self):
        with patch.dict(
            os.environ, {AGENTS_WORKSPACE_ENV_VAR: "/srv/agent-ws"}, clear=True
        ):
            assert agent_workspace_dir() == "/srv/agent-ws"
        with patch.dict(os.environ, {AGENTS_WORKSPACE_ENV_VAR: "~/ws"}, clear=True):
            assert agent_workspace_dir() == os.path.join(os.path.expanduser("~"), "ws")

    def test_override_is_absolute(self):
        """A relative override would resolve against the process cwd."""
        with patch.dict(os.environ, {AGENTS_WORKSPACE_ENV_VAR: "ws"}, clear=True):
            assert agent_workspace_dir() == os.path.join(os.getcwd(), "ws")

    @pytest.mark.parametrize("override", ["", "/srv/explicit-workspace"])
    def test_other_environment_settings_cannot_override_the_workspace(
        self, monkeypatch, override
    ):
        """An unrelated setting cannot take precedence over the workspace setting."""
        monkeypatch.setenv("HOME", "/home/workspace-user")
        monkeypatch.setattr(
            os.environ,
            "get",
            lambda key, default=None: (
                override
                if key == AGENTS_WORKSPACE_ENV_VAR
                else "/srv/unrelated-setting"
            ),
        )

        assert agent_workspace_dir() == (
            override or "/home/workspace-user/.communityoverview/agent-workspace"
        )

    def test_default_is_per_user_not_merely_outside_the_shared_temp_dir(self):
        """B108: a predictable path any other local user can pre-create - as a
        directory or a symlink - lets them choose where the agent reads and
        writes. Excluding /tmp is not enough: /opt/agent-workspace is just as
        shared. The default has to be specific to this user."""
        with patch.dict(os.environ, {"HOME": "/home/someone"}, clear=True):
            default = agent_workspace_dir()
        assert os.path.isabs(default)
        assert default.startswith("/home/someone" + os.sep), (
            f"default workspace {default!r} is not under this user's home"
        )

    def test_default_is_absolute_without_a_usable_home(self):
        """A uid with neither HOME nor a passwd entry gets "~" from expanduser.

        Joining onto that yields a cwd-relative path, so the workspace would
        land wherever the process happened to be started and move if it
        chdir'd. Reachable in a container run as an arbitrary uid.
        """
        with patch.dict(os.environ, {}, clear=True):
            with patch("os.path.expanduser", return_value="~"):
                default = agent_workspace_dir()
        assert os.path.isabs(default), f"{default!r} is not absolute"

    def test_default_is_not_the_filesystem_root_when_home_is_empty(self):
        """HOME="" makes expanduser return "/", which would put the workspace
        directly under the filesystem root."""
        with patch.dict(os.environ, {"HOME": ""}, clear=True):
            default = agent_workspace_dir()
        assert os.path.isabs(default)
        assert os.path.dirname(default.rstrip(os.sep)) != ""
        assert not default.startswith(os.sep + ".communityoverview"), (
            f"default workspace {default!r} sits at the filesystem root"
        )

    def test_no_home_fallback_is_specific_to_this_user(self):
        """The fallback lives in the shared temp dir, so it must not be a path
        another user's process would pick too."""
        with patch.dict(os.environ, {}, clear=True):
            with patch("os.path.expanduser", return_value="~"):
                default = agent_workspace_dir()
        geteuid = getattr(os, "geteuid", None)
        if geteuid is not None:
            assert str(geteuid()) in os.path.basename(default), (
                f"fallback {default!r} carries no per-user component"
            )

    def test_blank_override_falls_back_to_the_default(self):
        with patch.dict(os.environ, {AGENTS_WORKSPACE_ENV_VAR: ""}, clear=True):
            fallback = agent_workspace_dir()
        with patch.dict(os.environ, {}, clear=True):
            assert fallback == agent_workspace_dir()


@pytest.mark.parametrize(
    "access", [None, "unknown", [], {}, "read", "read_write", "none"]
)
def test_agent_attachment_access_fails_closed(sample_agent_node, access, caplog):
    sample_agent_node.metadata["attachment_access"] = access
    config = AgentConfig.from_node(sample_agent_node)
    expected = access if access in ("none", "read", "read_write") else "none"
    assert config.attachment_access == config.to_dict()["attachment_access"] == expected
    if access != expected:
        assert "invalid attachment_access" in caplog.text
    sample_agent_node.id = "federated::remote::agent"
    assert AgentConfig.from_node(sample_agent_node).attachment_access == "none"
