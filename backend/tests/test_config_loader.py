# covers: backend/config/config_loader.py
"""Loading and validation of schema configuration from JSON files."""

import asyncio
import os
import json
import tempfile
import pytest
from pathlib import Path
from types import SimpleNamespace

from backend.service.schema_changes import SchemaChangeCoordinator


class TestConfigLoader:
    """Test suite for config_loader functionality."""

    @pytest.fixture(autouse=True)
    def reset_loader(self):
        """Reset the config loader before each test."""
        # Import here to reset the module state
        from backend.config import config_loader

        config_loader.reset_loader()
        yield
        os.environ.pop("SCHEMA_FILE", None)
        os.environ.pop("COMMUNITYOVERVIEW_RUNTIME_MODE", None)
        os.environ.pop("COMMUNITYOVERVIEW_ENABLED_EXTENSIONS", None)
        os.environ.pop("COMMUNITYOVERVIEW_ACTOR_ID", None)
        os.environ.pop("COMMUNITYOVERVIEW_ACTOR_TYPE", None)
        os.environ.pop("COMMUNITYOVERVIEW_AUTH_SOURCE", None)
        os.environ.pop("COMMUNITYOVERVIEW_WORKSPACE_ID", None)
        os.environ.pop("COMMUNITYOVERVIEW_WORKSPACE_KIND", None)
        os.environ.pop("COMMUNITYOVERVIEW_GRAPH_SCOPE_ID", None)
        config_loader.reset_loader()

    def test_load_default_config(self):
        """Test loading the default configuration file."""
        from backend.config import config_loader

        schema = config_loader.get_schema()

        # Check that schema has node_types and relationship_types
        assert "node_types" in schema
        assert "relationship_types" in schema

        # Every system node type must be present regardless of config file content
        for system_type in config_loader.SYSTEM_NODE_TYPES:
            assert system_type in schema["node_types"], (
                f"System type '{system_type}' missing from schema"
            )
            assert schema["node_types"][system_type]["static"] is True
            assert schema["node_types"][system_type]["category"] == "system"

    @pytest.mark.parametrize(
        "x", [{"ttlMs": -1}, {"cacheScope": "shared"}, None, "bad"]
    )
    @pytest.mark.parametrize("enabled", [False, None])
    def test_disabled_mcp_invalid_graph_hints_preserve_profile(
        self, tmp_path, x, enabled
    ):
        from backend.config import config_loader

        mcp = {"graphSemantics": x, **({} if enabled is None else {"enabled": enabled})}
        profile = {"presentation": {"skills_config": {"mcp": mcp}}}
        profile["schema"] = {"node_types": {"MyDomain": {"fields": ["name"]}}}
        (tmp_path / "s.json").write_text(json.dumps(profile), encoding="utf-8")
        os.environ["SCHEMA_FILE"] = str(tmp_path / "s.json")
        config_loader.reset_loader()
        assert "MyDomain" in config_loader.get_schema()["node_types"]
        assert not config_loader.get_skills_config().mcp.enabled

    def test_all_system_node_types_injected_from_code(self):
        """System node types must come from code, not from config."""
        from backend.config import config_loader

        schema = config_loader.get_schema()
        for type_name, type_config in config_loader.SYSTEM_NODE_TYPES.items():
            assert type_name in schema["node_types"]
            loaded = schema["node_types"][type_name]
            assert loaded["color"] == type_config["color"]
            assert loaded["icon"] == type_config["icon"]

    @pytest.mark.parametrize("enabled", [False, True])
    def test_system_node_types_in_config_are_stripped_not_doubled(
        self, tmp_path, enabled
    ):
        """System node types defined in a config file must not produce duplicates."""
        import json
        from backend.config import config_loader

        config_with_system_types = {
            "presentation": {"skills_config": {"mcp": {"enabled": enabled}}},
            "schema": {
                "vocabularies": ["legacy value"],
                "node_types": {
                    "SavedView": {
                        "fields": ["name"],
                        "static": True,
                        "category": "system",
                        "description": "old description",
                        "color": "#FFFFFF",
                        "icon": "OldIcon",
                    },
                    "Agent": {
                        "fields": ["name"],
                        "static": False,
                        "category": "system",
                        "description": "old agent",
                        "color": "#FFFFFF",
                        "icon": "OldIcon",
                    },
                    "MyDomain": {
                        "subtypes": {"legacy": "value"},
                        "fields": ["name", "description"],
                        "category": "domain",
                        "description": "A domain type",
                        "color": "#123456",
                    },
                },
            },
        }
        config_file = tmp_path / "schema_config.json"
        config_file.write_text(json.dumps(config_with_system_types), encoding="utf-8")
        os.environ["SCHEMA_FILE"] = str(config_file)
        config_loader.reset_loader()

        schema = config_loader.get_schema()

        # Domain type must be present
        assert "MyDomain" in schema["node_types"]
        loaded = config_loader._get_loader().config.schema_
        assert loaded.vocabularies == ["legacy value"]
        assert loaded.node_types["MyDomain"].subtypes == {"legacy": "value"}
        # System types must come from code, not from the stale config entries
        assert (
            schema["node_types"]["SavedView"]["color"]
            == config_loader.SYSTEM_NODE_TYPES["SavedView"]["color"]
        )
        assert (
            schema["node_types"]["Agent"]["color"]
            == config_loader.SYSTEM_NODE_TYPES["Agent"]["color"]
        )
        # No duplicates — each type appears exactly once
        type_names = list(schema["node_types"].keys())
        assert type_names.count("SavedView") == 1
        assert type_names.count("Agent") == 1

        del os.environ["SCHEMA_FILE"]

    def test_disabled_system_node_type_is_excluded(self, tmp_path):
        """A system node type listed in system.disabled_node_types must not appear in schema."""
        import json
        from backend.config import config_loader

        config = {
            "system": {"disabled_node_types": ["Agent", "Skill"]},
            "schema": {"node_types": {}},
        }
        config_file = tmp_path / "schema_config.json"
        config_file.write_text(json.dumps(config), encoding="utf-8")
        os.environ["SCHEMA_FILE"] = str(config_file)
        config_loader.reset_loader()

        schema = config_loader.get_schema()

        assert "Agent" not in schema["node_types"]
        assert "Skill" not in schema["node_types"]
        # Other system types must still be present
        assert "SavedView" in schema["node_types"]
        assert "EventSubscription" in schema["node_types"]

        del os.environ["SCHEMA_FILE"]

    def test_load_custom_config(self):
        """Test loading a custom configuration file."""
        from backend.config import config_loader

        # Set custom config path
        test_config_path = str(
            Path(__file__).parent.parent.parent
            / "config"
            / "test"
            / "schema_config.json"
        )
        os.environ["SCHEMA_FILE"] = test_config_path

        # Reset and reload
        config_loader.reset_loader()

        schema = config_loader.get_schema()

        # Check custom types are present
        assert "CustomActor" in schema["node_types"]
        assert "TestNode" in schema["node_types"]

        # Check static types are still present (always added)
        assert "SavedView" in schema["node_types"]

        # Check custom relationship types
        assert "CUSTOM_RELATION" in schema["relationship_types"]
        assert schema["relationship_types"]["TEST_EDGE"]["source_types"] == [
            "CustomActor"
        ]
        assert schema["relationship_types"]["TEST_EDGE"]["target_types"] == ["TestNode"]

        # Clean up
        del os.environ["SCHEMA_FILE"]

    def test_relationship_type_applicability_helper(self, tmp_path):
        """Relationship applicability supports direction, wildcards, and absent rules."""
        from backend.config import config_loader

        config = {
            "schema": {
                "node_types": {
                    "Source": {"fields": ["name"]},
                    "Target": {"fields": ["name"]},
                    "Other": {"fields": ["name"]},
                },
                "relationship_types": {
                    "DIRECTED": {
                        "source_types": ["Source"],
                        "target_types": ["Target"],
                    },
                    "WILDCARD": {
                        "source_types": ["*"],
                        "target_types": ["Target"],
                    },
                    "GLOBAL": {"description": "No applicability rules"},
                },
            }
        }
        config_file = tmp_path / "schema_config.json"
        config_file.write_text(json.dumps(config), encoding="utf-8")
        os.environ["SCHEMA_FILE"] = str(config_file)
        config_loader.reset_loader()

        assert config_loader.relationship_type_allows_node_types(
            "DIRECTED", "Source", "Target"
        )["allowed"]
        blocked = config_loader.relationship_type_allows_node_types(
            "DIRECTED", "Target", "Source"
        )
        assert blocked["allowed"] is False
        assert "source type 'Target' is not allowed" in blocked["message"]
        assert config_loader.relationship_type_allows_node_types(
            "WILDCARD", "Other", "Target"
        )["allowed"]
        assert config_loader.relationship_type_allows_node_types(
            "DIRECTED",
            "SourceContainer",
            "TargetContainer",
            source_subtypes=["Source"],
            target_subtypes=["Target"],
        )["allowed"]
        assert config_loader.relationship_type_allows_node_types(
            "GLOBAL", "Other", "Source"
        )["allowed"]

    @pytest.mark.parametrize(
        "configured, active",
        [(None, "warn"), ("warn", "warn"), ("block", "block"), ("blok", "warn")],
    )
    def test_relationship_rules_mode(self, tmp_path, monkeypatch, configured, active):
        """Rules warn unless set to block; an unknown value costs only itself."""
        from backend.config import config_loader

        schema = {"node_types": {"Only": {"fields": ["name"]}}}
        if configured:
            schema["relationship_rules"] = configured
        config_file = tmp_path / "schema_config.json"
        config_file.write_text(json.dumps({"schema": schema}), encoding="utf-8")
        monkeypatch.setenv("SCHEMA_FILE", str(config_file))
        config_loader.reset_loader()

        assert config_loader.get_schema()["relationship_rules"] == active
        assert config_loader.relationship_rules_block() is (active == "block")
        assert "Only" in config_loader.get_node_type_names()

    @pytest.mark.parametrize(
        "configured, active",
        [
            (None, {}),
            ({"no_connections": False}, {"no_connections": False}),
            ({"no_connection": False, "duplicate_name": "no"}, {}),
            (["no_connections"], {}),
        ],
    )
    def test_content_checks(self, tmp_path, monkeypatch, configured, active):
        """A known check can be switched off; a malformed entry costs only itself."""
        from backend.config import config_loader

        schema = {"node_types": {"Only": {"fields": ["name"]}}}
        if configured is not None:
            schema["content_checks"] = configured
        config_file = tmp_path / "schema_config.json"
        config_file.write_text(json.dumps({"schema": schema}), encoding="utf-8")
        monkeypatch.setenv("SCHEMA_FILE", str(config_file))
        config_loader.reset_loader()

        assert config_loader.get_schema()["content_checks"] == active
        assert "Only" in config_loader.get_node_type_names()

    def test_get_presentation(self):
        """Test getting presentation configuration."""
        from backend.config import config_loader

        presentation = config_loader.get_presentation()

        # Check presentation has expected fields
        assert "title" in presentation
        assert "introduction" in presentation
        assert "colors" in presentation
        assert "prompt_prefix" in presentation
        assert "prompt_suffix" in presentation
        assert "default_language" in presentation
        assert "default_chat_collapsed" in presentation
        assert "language_policy" in presentation
        assert presentation["ui"]["ai_assistant"]["default_collapsed"] is False

    def test_default_chat_collapsed_defaults_false(self):
        """A config without an explicit setting keeps the assistant panel open."""
        from backend.config import config_loader

        presentation = config_loader.get_presentation()

        assert presentation["default_chat_collapsed"] is False

    def test_custom_presentation(self):
        """Test presentation from custom config."""
        from backend.config import config_loader

        # Set custom config path
        test_config_path = str(
            Path(__file__).parent.parent.parent
            / "config"
            / "test"
            / "schema_config.json"
        )
        os.environ["SCHEMA_FILE"] = test_config_path

        config_loader.reset_loader()

        presentation = config_loader.get_presentation()

        assert presentation["title"] == "Test Knowledge Graph"
        assert presentation["introduction"] == "This is a test instance."
        assert presentation["prompt_prefix"] == "You are a test assistant."
        assert presentation["language_policy"]["mode"] == "required"
        assert presentation["language_policy"]["primary_language"] == "en"
        assert presentation["language_policy"]["allowed_languages"] == ["en"]
        assert presentation["capabilities"][:2] == [
            {
                "id": "graph_export",
                "name": "Graph export",
                "description": "Allows clients to export graph data for offline analysis.",
                "enabled": True,
            },
            {
                "id": "assistant_guidance",
                "name": "Assistant guidance",
                "description": "Provides configuration for guided assistant interactions.",
                "enabled": False,
            },
        ]
        assert [c["id"] for c in presentation["capabilities"][2:]] == [
            "animated_layout"
        ]

        del os.environ["SCHEMA_FILE"]

    def test_get_capabilities_always_reports_animated_layout(self):
        """A deployment that declares nothing still answers the animation question.

        An agent sending an ``apply_visualization_layout`` animation hint cannot
        otherwise tell a tween from a snap, so the flag must be present whether
        or not a deployment configured a manifest.
        """
        from backend.config import config_loader

        capabilities = config_loader.get_capabilities()["capabilities"]

        assert [c["id"] for c in capabilities] == ["animated_layout"]
        assert capabilities[0]["enabled"] is True

    def test_get_capabilities_from_custom_config(self):
        """Test capability manifest is loaded from custom config."""
        from backend.config import config_loader

        test_config_path = str(
            Path(__file__).parent.parent.parent
            / "config"
            / "test"
            / "schema_config.json"
        )
        os.environ["SCHEMA_FILE"] = test_config_path
        config_loader.reset_loader()

        capabilities = config_loader.get_capabilities()["capabilities"]

        assert capabilities[:2] == [
            {
                "id": "graph_export",
                "name": "Graph export",
                "description": "Allows clients to export graph data for offline analysis.",
                "enabled": True,
            },
            {
                "id": "assistant_guidance",
                "name": "Assistant guidance",
                "description": "Provides configuration for guided assistant interactions.",
                "enabled": False,
            },
        ]
        assert [c["id"] for c in capabilities[2:]] == ["animated_layout"]

        del os.environ["SCHEMA_FILE"]

    def test_declared_animated_layout_capability_wins(self, tmp_path):
        """A deployment whose canvas does not tween says so, and is not overruled."""
        from backend.config import config_loader

        config_path = tmp_path / "schema_config.json"
        config_path.write_text(
            json.dumps(
                {
                    "node_types": {},
                    "relationship_types": {},
                    "presentation": {
                        "capabilities": [
                            {
                                "id": "animated_layout",
                                "name": "Animated layout",
                                "enabled": False,
                            }
                        ]
                    },
                }
            )
        )
        os.environ["SCHEMA_FILE"] = str(config_path)
        config_loader.reset_loader()

        capabilities = config_loader.get_capabilities()["capabilities"]

        assert [c["id"] for c in capabilities] == ["animated_layout"]
        assert capabilities[0]["enabled"] is False

    def _load_capability_config(self, tmp_path, capabilities):
        from backend.config import config_loader

        config_path = tmp_path / "schema_config.json"
        config_path.write_text(
            json.dumps(
                {
                    "schema": {
                        "node_types": {
                            "Widget": {
                                "fields": ["name"],
                                "description": "A widget",
                                "color": "#123456",
                            }
                        },
                        "relationship_types": {},
                    },
                    "presentation": {
                        "title": "Capability Test Graph",
                        "colors": {"Widget": "#abcdef"},
                        "capabilities": capabilities,
                    },
                }
            )
        )
        os.environ["SCHEMA_FILE"] = str(config_path)
        config_loader.reset_loader()
        return config_loader

    @pytest.mark.parametrize(
        "theme, expected",
        [
            (
                {
                    "accent": "#0a7f5c",
                    "accent_hover": "rgb(8, 100, 70)",
                    "surface": "#000",
                    "accent_contrast": "#fff;}body{display:none",
                },
                {"accent": "#0a7f5c", "accent_hover": "rgb(8, 100, 70)"},
            ),
            ("#0a7f5c", {}),
            (
                {
                    "accent": "rgb(10, 20)",
                    "accent_hover": "#fff\n",
                    "accent_contrast": "rgb(1., 2, 3)",
                },
                {},
            ),
            (
                {"accent": "rgb(\u0661,2,3)"},
                {},
            ),
            ({"accent": 5, "accent_hover": "rgb(" + " " * 60 + "1,2,3)"}, {}),
            ({"accent": "rgb(1 2 3 / 50%)"}, {"accent": "rgb(1 2 3 / 50%)"}),
        ],
    )
    def test_theme_keeps_only_known_colour_tokens(self, tmp_path, theme, expected):
        """A bad theme entry is dropped on its own; the rest of the config loads."""
        config_loader = self._load_capability_config(tmp_path, [])
        config_path = tmp_path / "schema_config.json"
        raw = json.loads(config_path.read_text())
        raw["presentation"]["theme"] = theme
        config_path.write_text(json.dumps(raw))
        config_loader.reset_loader()

        presentation = config_loader.get_presentation()

        assert presentation["theme"] == expected
        assert presentation["title"] == "Capability Test Graph"

    @pytest.mark.parametrize("flag", ["first_run_guide", "powered_by_link"])
    @pytest.mark.parametrize("setting, expected", [("<absent>", True), (False, False)])
    def test_ui_switch_is_on_unless_the_installation_turns_it_off(
        self, tmp_path, flag, setting, expected
    ):
        config_loader = self._load_capability_config(tmp_path, [])
        config_path = tmp_path / "schema_config.json"
        raw = json.loads(config_path.read_text())
        if setting != "<absent>":
            raw["presentation"][flag] = setting
        config_path.write_text(json.dumps(raw))
        config_loader.reset_loader()

        assert config_loader.get_presentation()[flag] is expected

    def test_guides_keep_every_configured_field_and_accept_node_targets(self, tmp_path):
        """Shipped guides load as written; node and type targets pass through."""
        default_path = (
            Path(__file__).parent.parent.parent
            / "config"
            / "default"
            / "schema_config.json"
        )
        shipped = json.loads(default_path.read_text())["presentation"]["guides"]
        new_steps = [
            {"target": "node:actor-1", "title": "This is a node", "title_sv": "Nod"},
            {"target": "type:Actor", "type": "focus_node", "node_id": "actor-1"},
        ]
        config_loader = self._load_capability_config(tmp_path, [])
        config_path = tmp_path / "schema_config.json"
        raw = json.loads(config_path.read_text())
        raw["presentation"]["guides"] = [*shipped, {"id": "tour", "steps": new_steps}]
        config_path.write_text(json.dumps(raw))
        config_loader.reset_loader()

        loaded = config_loader.get_presentation()["guides"]

        assert [g["id"] for g in loaded] == [g["id"] for g in shipped] + ["tour"]
        for written, read in zip(shipped + [{"steps": new_steps}], loaded):
            assert len(read["steps"]) == len(written["steps"])
            for step_written, step_read in zip(written["steps"], read["steps"]):
                assert step_read | step_written == step_read

    @pytest.mark.parametrize(
        "setting, expected", [("<absent>", 15), (40, 40), (0, 15), ("many", 15)]
    )
    def test_expand_threshold_defaults_when_absent_or_not_a_positive_integer(
        self, tmp_path, setting, expected
    ):
        config_loader = self._load_capability_config(tmp_path, [])
        config_path = tmp_path / "schema_config.json"
        raw = json.loads(config_path.read_text())
        if setting != "<absent>":
            raw["presentation"]["expand_neighbour_threshold"] = setting
        config_path.write_text(json.dumps(raw))
        config_loader.reset_loader()

        presentation = config_loader.get_presentation()
        assert presentation["expand_neighbour_threshold"] == expected
        assert presentation["title"] == "Capability Test Graph"

    @pytest.mark.parametrize(
        "setting, expected",
        [
            ("<absent>", ""),
            ("  Covers A well; B is sparse.\n", "Covers A well; B is sparse."),
            (7, ""),
        ],
    )
    def test_coverage_description_is_trimmed_text_or_empty(
        self, tmp_path, setting, expected
    ):
        config_loader = self._load_capability_config(tmp_path, [])
        config_path = tmp_path / "schema_config.json"
        raw = json.loads(config_path.read_text())
        if setting != "<absent>":
            raw["presentation"]["coverage_description"] = setting
        config_path.write_text(json.dumps(raw))
        config_loader.reset_loader()

        assert config_loader.get_presentation()["coverage_description"] == expected
        assert config_loader.get_coverage_description() == expected
        assert config_loader.get_presentation()["title"] == "Capability Test Graph"

    @pytest.mark.parametrize("name", ["<absent>", "", None])
    def test_capability_without_name_keeps_schema_and_its_disabled_flag(
        self, tmp_path, name
    ):
        """The exact override that used to discard the whole config."""
        entry = {"id": "animated_layout", "enabled": False}
        if name != "<absent>":
            entry["name"] = name
        config_loader = self._load_capability_config(tmp_path, [entry])

        assert "Widget" in config_loader.get_node_type_names()
        presentation = config_loader.get_presentation()
        assert presentation["title"] == "Capability Test Graph"
        assert presentation["colors"]["Widget"] == "#abcdef"
        capabilities = config_loader.get_capabilities()["capabilities"]
        assert capabilities == [
            {
                "id": "animated_layout",
                "name": "animated_layout",
                "description": "",
                "enabled": False,
            }
        ]

    def test_invalid_capability_entry_is_dropped_alone(self, tmp_path, caplog):
        config_loader = self._load_capability_config(
            tmp_path,
            [
                {"id": "search", "name": "Search", "enabled": True},
                {"name": "No id", "enabled": True},
                "not-an-object",
                {"id": "broken", "enabled": None},
                {"id": "export", "name": "Export", "enabled": False},
            ],
        )

        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            node_type_names = config_loader.get_node_type_names()

        assert "Widget" in node_type_names
        presentation = config_loader.get_presentation()
        assert presentation["title"] == "Capability Test Graph"
        assert presentation["colors"]["Widget"] == "#abcdef"
        capabilities = config_loader.get_capabilities()["capabilities"]
        assert [(c["id"], c["enabled"]) for c in capabilities] == [
            ("search", True),
            ("export", False),
            ("animated_layout", True),
        ]
        skipped = [
            r.getMessage()
            for r in caplog.records
            if "Skipping invalid presentation.capabilities" in r.getMessage()
        ]
        assert len(skipped) == 3
        assert "capabilities[1]" in skipped[0]
        assert "capabilities[2]" in skipped[1]
        assert "capabilities[3]" in skipped[2]

    def test_invalid_override_of_default_capability_reports_it_disabled(self, tmp_path):
        """A declared-but-broken override must not read as the enabled default."""
        config_loader = self._load_capability_config(
            tmp_path, [{"id": "animated_layout", "enabled": None}]
        )

        assert config_loader.get_presentation()["title"] == "Capability Test Graph"
        capabilities = config_loader.get_capabilities()["capabilities"]
        assert [(c["id"], c["enabled"]) for c in capabilities] == [
            ("animated_layout", False)
        ]

    @pytest.mark.parametrize(
        "capabilities",
        [
            {"id": "animated_layout", "enabled": False},
            {"id": "animated_layout", "name": "Animated layout"},
            {"animated_layout": {"enabled": False}},
        ],
    )
    def test_non_list_capabilities_is_ignored_not_fatal(
        self, tmp_path, caplog, capabilities
    ):
        config_loader = self._load_capability_config(tmp_path, capabilities)

        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            node_type_names = config_loader.get_node_type_names()

        assert "Widget" in node_type_names
        assert any(
            "presentation.capabilities must be a list" in r.getMessage()
            for r in caplog.records
        )
        assert config_loader.get_presentation()["title"] == "Capability Test Graph"
        capabilities = config_loader.get_capabilities()["capabilities"]
        assert [(c["id"], c["enabled"]) for c in capabilities] == [
            ("animated_layout", False)
        ]
        assert config_loader.get_presentation()["capabilities"] == capabilities

    @pytest.mark.parametrize("capabilities", [True, 5, "animated_layout"])
    def test_scalar_capabilities_is_ignored_not_fatal(
        self, tmp_path, caplog, capabilities
    ):
        """A scalar declares no id, so the default stays enabled and the rest loads."""
        config_loader = self._load_capability_config(tmp_path, capabilities)

        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            node_type_names = config_loader.get_node_type_names()

        assert "Widget" in node_type_names
        assert any(
            "presentation.capabilities must be a list" in r.getMessage()
            for r in caplog.records
        )
        assert config_loader.get_presentation()["title"] == "Capability Test Graph"
        capabilities = config_loader.get_capabilities()["capabilities"]
        assert [(c["id"], c["enabled"]) for c in capabilities] == [
            ("animated_layout", True)
        ]
        assert config_loader.get_declared_capability_count() == 0

    @pytest.mark.parametrize("valid_first", [False, True])
    def test_valid_entry_wins_over_a_dropped_entry_for_the_same_id(
        self, tmp_path, valid_first
    ):
        entries = [
            {"id": "animated_layout", "enabled": None},
            {"id": "animated_layout", "enabled": True},
        ]
        if valid_first:
            entries.reverse()
        config_loader = self._load_capability_config(tmp_path, entries)

        capabilities = config_loader.get_capabilities()["capabilities"]
        assert [(c["id"], c["enabled"]) for c in capabilities] == [
            ("animated_layout", True)
        ]
        assert config_loader.get_declared_capability_count() == 1

    @pytest.mark.parametrize("breakage", ["missing", "invalid-json"])
    def test_reload_to_a_default_config_forgets_a_previously_dropped_override(
        self, tmp_path, breakage
    ):
        config_loader = self._load_capability_config(
            tmp_path, [{"id": "animated_layout", "enabled": None}]
        )
        assert config_loader.get_capabilities()["capabilities"][0]["enabled"] is False

        config_path = tmp_path / "schema_config.json"
        if breakage == "missing":
            config_path.unlink()
        else:
            config_path.write_text("{not json")
        config_loader.reload_config()

        assert "Widget" not in config_loader.get_node_type_names()
        capabilities = config_loader.get_capabilities()["capabilities"]
        assert [(c["id"], c["enabled"]) for c in capabilities] == [
            ("animated_layout", True)
        ]

    def _load_capability_config_with_fatal_error(self, tmp_path, capabilities):
        config_loader = self._load_capability_config(tmp_path, capabilities)
        config_path = tmp_path / "schema_config.json"
        broken = json.loads(config_path.read_text())
        broken["schema"] = "not-an-object"
        config_path.write_text(json.dumps(broken))
        config_loader.reset_loader()
        return config_loader

    def test_fatal_fallback_keeps_a_valid_capability_override(self, tmp_path, caplog):
        config_loader = self._load_capability_config_with_fatal_error(
            tmp_path,
            [
                {"id": "search", "name": "Search"},
                {"id": "animated_layout", "enabled": False},
            ],
        )

        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            node_type_names = config_loader.get_node_type_names()

        assert "Widget" not in node_type_names
        assert any("Error loading config" in r.getMessage() for r in caplog.records)
        capabilities = config_loader.get_capabilities()["capabilities"]
        assert [(c["id"], c["enabled"]) for c in capabilities] == [
            ("search", True),
            ("animated_layout", False),
        ]
        assert config_loader.get_declared_capability_count() == 2

    def test_fatal_fallback_reports_a_broken_override_disabled(self, tmp_path):
        config_loader = self._load_capability_config_with_fatal_error(
            tmp_path, [{"id": "animated_layout", "enabled": None}]
        )

        capabilities = config_loader.get_capabilities()["capabilities"]
        assert [(c["id"], c["enabled"]) for c in capabilities] == [
            ("animated_layout", False)
        ]

    def test_fatal_fallback_on_non_object_config_uses_server_defaults(self, tmp_path):
        from backend.config import config_loader

        config_path = tmp_path / "schema_config.json"
        config_path.write_text(json.dumps([{"id": "animated_layout"}]))
        os.environ["SCHEMA_FILE"] = str(config_path)
        config_loader.reset_loader()

        capabilities = config_loader.get_capabilities()["capabilities"]
        assert [(c["id"], c["enabled"]) for c in capabilities] == [
            ("animated_layout", True)
        ]

    def test_unreadable_config_path_uses_server_defaults(self, tmp_path, caplog):
        """A directory is neither missing nor JSON: the generic fallback handles it."""
        from backend.config import config_loader

        os.environ["SCHEMA_FILE"] = str(tmp_path)
        config_loader.reset_loader()

        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            capabilities = config_loader.get_capabilities()["capabilities"]

        assert any("Error loading config" in r.getMessage() for r in caplog.records)
        assert [(c["id"], c["enabled"]) for c in capabilities] == [
            ("animated_layout", True)
        ]
        assert config_loader.get_declared_capability_count() == 0

    def _write_raw_config(self, tmp_path, raw):
        from backend.config import config_loader

        config_path = tmp_path / "schema_config.json"
        config_path.write_text(json.dumps(raw))
        os.environ["SCHEMA_FILE"] = str(config_path)
        config_loader.reset_loader()
        return config_loader

    def test_fatal_fallback_without_a_capabilities_key_uses_server_defaults(
        self, tmp_path
    ):
        config_loader = self._write_raw_config(
            tmp_path,
            {
                "schema": "not-an-object",
                "presentation": {"title": "No Capabilities Declared"},
            },
        )

        assert config_loader.get_presentation()["title"] != "No Capabilities Declared"
        capabilities = config_loader.get_capabilities()["capabilities"]
        assert [(c["id"], c["enabled"]) for c in capabilities] == [
            ("animated_layout", True)
        ]
        assert config_loader.get_declared_capability_count() == 0

    def test_fatal_fallback_on_non_object_presentation_uses_server_defaults(
        self, tmp_path, caplog
    ):
        config_loader = self._write_raw_config(
            tmp_path, {"presentation": "not-an-object"}
        )

        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            capabilities = config_loader.get_capabilities()["capabilities"]

        assert any("Error loading config" in r.getMessage() for r in caplog.records)
        assert [(c["id"], c["enabled"]) for c in capabilities] == [
            ("animated_layout", True)
        ]
        assert config_loader.get_declared_capability_count() == 0

    def test_fatal_error_inside_presentation_keeps_the_capability_override(
        self, tmp_path, caplog
    ):
        config_loader = self._write_raw_config(
            tmp_path,
            {
                "presentation": {
                    "title": "Broken Presentation",
                    "colors": "not-an-object",
                    "capabilities": [
                        {"id": "search", "name": "Search"},
                        {"id": "animated_layout", "enabled": False},
                    ],
                }
            },
        )

        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            presentation = config_loader.get_presentation()

        assert any("Error loading config" in r.getMessage() for r in caplog.records)
        assert presentation["title"] != "Broken Presentation"
        capabilities = config_loader.get_capabilities()["capabilities"]
        assert [(c["id"], c["enabled"]) for c in capabilities] == [
            ("search", True),
            ("animated_layout", False),
        ]
        assert presentation["capabilities"] == capabilities
        assert config_loader.get_declared_capability_count() == 2

    def test_fatal_fallback_treats_duplicate_ids_like_a_clean_load(self, tmp_path):
        """Whatever the loader does with repeated ids, the fallback must not differ,
        and the declared count must describe the declared part of the manifest."""
        duplicates = [
            {"id": "search", "name": "Search"},
            {"id": "search", "enabled": False},
            {"id": "animated_layout", "enabled": False},
            {"id": "animated_layout", "enabled": None},
            {"id": "animated_layout"},
        ]
        clean_loader = self._load_capability_config(tmp_path, duplicates)
        clean_manifest = clean_loader.get_capabilities()["capabilities"]
        clean_count = clean_loader.get_declared_capability_count()

        fallback_loader = self._load_capability_config_with_fatal_error(
            tmp_path, duplicates
        )
        assert "Widget" not in fallback_loader.get_node_type_names()

        assert fallback_loader.get_capabilities()["capabilities"] == clean_manifest
        assert fallback_loader.get_declared_capability_count() == clean_count
        # animated_layout is declared, so no default is appended.
        assert clean_count == len(clean_manifest)

    def test_presentation_capabilities_match_the_discovery_manifest(self, tmp_path):
        config_loader = self._load_capability_config(
            tmp_path, [{"id": "search", "name": "Search"}]
        )

        manifest = config_loader.get_capabilities()["capabilities"]
        assert [c["id"] for c in manifest] == ["search", "animated_layout"]
        assert config_loader.get_presentation()["capabilities"] == manifest
        assert config_loader.get_declared_capability_count() == 1

    def test_reload_after_fixing_a_broken_override_restores_the_default(self, tmp_path):
        config_loader = self._load_capability_config(
            tmp_path, [{"id": "animated_layout", "enabled": None}]
        )
        assert config_loader.get_capabilities()["capabilities"][0]["enabled"] is False

        config_path = tmp_path / "schema_config.json"
        fixed = json.loads(config_path.read_text())
        fixed["presentation"]["capabilities"] = []
        config_path.write_text(json.dumps(fixed))
        config_loader.reload_config()

        capabilities = config_loader.get_capabilities()["capabilities"]
        assert [(c["id"], c["enabled"]) for c in capabilities] == [
            ("animated_layout", True)
        ]

    def test_get_runtime_info_defaults_to_standalone(self):
        """Test runtime metadata defaults to standalone mode with no extensions."""
        from backend.config import config_loader

        runtime_info = config_loader.get_runtime_info()

        assert runtime_info == {
            "runtime_mode": "standalone",
            "enabled_extensions": [],
        }

    def test_get_runtime_info_runtime_mode_env_override(self):
        """Test runtime mode can be overridden through environment configuration."""
        from backend.config import config_loader

        os.environ["COMMUNITYOVERVIEW_RUNTIME_MODE"] = "hosted"
        config_loader.reset_loader()

        runtime_info = config_loader.get_runtime_info()

        assert runtime_info == {
            "runtime_mode": "hosted",
            "enabled_extensions": [],
        }

    def test_get_runtime_info_enabled_extensions_env_override(self):
        """Test enabled extensions can be overridden through environment configuration."""
        from backend.config import config_loader

        os.environ["COMMUNITYOVERVIEW_RUNTIME_MODE"] = "hosted"
        os.environ["COMMUNITYOVERVIEW_ENABLED_EXTENSIONS"] = (
            "federation, analytics , federation,"
        )
        config_loader.reset_loader()

        runtime_info = config_loader.get_runtime_info()

        assert runtime_info == {
            "runtime_mode": "hosted",
            "enabled_extensions": ["federation", "analytics"],
        }

    def test_get_request_actor_info_defaults(self):
        """Request actor defaults remain anonymous and standalone-safe."""
        from backend.config import config_loader

        assert config_loader.get_request_actor_info() == {
            "actor_type": "",
            "is_authenticated": False,
            "auth_source": "anonymous",
            "has_actor": False,
            "source": "default",
        }

    def test_get_request_actor_info_env_override(self):
        """Request actor context can be populated by safe environment inputs."""
        from backend.config import config_loader

        os.environ["COMMUNITYOVERVIEW_ACTOR_ID"] = "env-actor"
        os.environ["COMMUNITYOVERVIEW_ACTOR_TYPE"] = "member"
        os.environ["COMMUNITYOVERVIEW_AUTH_SOURCE"] = "gateway"

        assert config_loader.get_request_actor_info() == {
            "actor_type": "member",
            "is_authenticated": True,
            "auth_source": "gateway",
            "has_actor": True,
            "source": "environment",
        }

    def test_get_request_scope_info_defaults(self):
        """Request scope defaults remain empty and standalone-safe."""
        from backend.config import config_loader

        assert config_loader.get_request_scope_info() == {
            "workspace_kind": "",
            "has_workspace": False,
            "has_graph": False,
            "has_selection": False,
            "selection_mode": "default",
            "selection_source": "default",
            "source": "default",
        }

    def test_get_request_scope_info_env_override(self):
        """Request scope context can be populated by safe environment inputs."""
        from backend.config import config_loader

        os.environ["COMMUNITYOVERVIEW_WORKSPACE_ID"] = "workspace-env"
        os.environ["COMMUNITYOVERVIEW_WORKSPACE_KIND"] = "personal"
        os.environ["COMMUNITYOVERVIEW_GRAPH_SCOPE_ID"] = "graph-env"

        assert config_loader.get_request_scope_info() == {
            "workspace_kind": "personal",
            "has_workspace": True,
            "has_graph": True,
            "has_selection": True,
            "selection_mode": "workspace_graph",
            "selection_source": "environment",
            "source": "environment",
        }

    def test_get_request_graph_selection_info_matches_public_scope_summary(self):
        """Selection summary reuses the same non-sensitive workspace/graph metadata."""
        from backend.config import config_loader

        os.environ["COMMUNITYOVERVIEW_WORKSPACE_ID"] = "workspace-env"
        os.environ["COMMUNITYOVERVIEW_WORKSPACE_KIND"] = "personal"
        os.environ["COMMUNITYOVERVIEW_GRAPH_SCOPE_ID"] = "graph-env"

        assert config_loader.get_request_graph_selection_info() == {
            "workspace_kind": "personal",
            "has_workspace": True,
            "has_graph": True,
            "has_selection": True,
            "selection_mode": "workspace_graph",
            "selection_source": "environment",
            "source": "environment",
        }

    def test_get_node_type_names(self):
        """Test getting list of node type names."""
        from backend.config import config_loader

        names = config_loader.get_node_type_names()

        assert isinstance(names, list)
        assert "SavedView" in names  # Static type always present

    def test_get_relationship_type_names(self):
        """Test getting list of relationship type names."""
        from backend.config import config_loader

        names = config_loader.get_relationship_type_names()

        assert isinstance(names, list)
        assert len(names) > 0

    def test_get_node_color(self):
        """Test getting color for a node type."""
        from backend.config import config_loader

        # SavedView should have gray color
        color = config_loader.get_node_color("SavedView")
        assert color == "#6B7280"

        # Unknown type should get default color
        color = config_loader.get_node_color("UnknownType")
        assert color == "#9CA3AF"

    def test_invalid_config_uses_defaults(self):
        """Test that invalid config file falls back to defaults."""
        from backend.config import config_loader

        # Create a temp file with invalid JSON
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            f.write("{ invalid json }")
            temp_path = f.name

        try:
            os.environ["SCHEMA_FILE"] = temp_path
            config_loader.reset_loader()

            # Should still work with defaults
            schema = config_loader.get_schema()
            assert "node_types" in schema
            # Static types should still be present
            assert "SavedView" in schema["node_types"]
        finally:
            os.unlink(temp_path)
            del os.environ["SCHEMA_FILE"]

    def test_missing_config_uses_defaults(self):
        """Test that missing config file falls back to defaults."""
        from backend.config import config_loader

        os.environ["SCHEMA_FILE"] = "/nonexistent/path/config.json"
        config_loader.reset_loader()

        # Should still work with defaults
        schema = config_loader.get_schema()
        assert "node_types" in schema
        assert "SavedView" in schema["node_types"]

        del os.environ["SCHEMA_FILE"]

    def test_config_path_getter(self):
        """Test getting the config file path."""
        from backend.config import config_loader

        path = config_loader.get_config_path()
        assert path is not None
        assert isinstance(path, str)


class TestSchemaIntegration:
    """Integration tests for schema with other backend components."""

    @pytest.fixture(autouse=True)
    def reset_loader(self):
        """Reset the config loader before each test."""
        from backend.config import config_loader

        config_loader.reset_loader()
        yield
        config_loader.reset_loader()

    def test_models_use_schema_types(self):
        """Test that models module uses schema for type validation."""
        pytest.importorskip("networkx")
        from backend.core import models

        # Get valid node types
        valid_types = models.get_node_type_names()
        assert len(valid_types) > 0

        # Check validation function works
        assert models.is_valid_node_type("SavedView") is True

    def test_service_returns_schema(self):
        """Test that GraphService returns schema correctly."""
        pytest.importorskip("networkx")
        import tempfile
        from backend.core import GraphStorage
        from backend.service import GraphService

        # Create temp graph file
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump({"nodes": [], "edges": []}, f)
            temp_path = f.name

        try:
            storage = GraphStorage(temp_path)
            service = GraphService(storage)

            schema = service.get_schema()

            assert "node_types" in schema
            assert "relationship_types" in schema
            assert "SavedView" in schema["node_types"]

            presentation = service.get_presentation()

            assert "title" in presentation
            assert "colors" in presentation

            capabilities = service.get_capabilities()
            assert [c["id"] for c in capabilities["capabilities"]] == [
                "animated_layout"
            ]
        finally:
            os.unlink(temp_path)

    def test_list_node_types_uses_config(self):
        """Test that list_node_types returns config-based types."""
        pytest.importorskip("networkx")
        import tempfile
        from backend.core import GraphStorage
        from backend.service import GraphService

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump({"nodes": [], "edges": []}, f)
            temp_path = f.name

        try:
            storage = GraphStorage(temp_path)
            service = GraphService(storage)

            result = service.list_node_types()

            assert "node_types" in result
            assert len(result["node_types"]) > 0

            # Check that each type has expected fields
            for node_type in result["node_types"]:
                assert "type" in node_type
                assert "color" in node_type
                assert "description" in node_type
        finally:
            os.unlink(temp_path)


class TestConfigWithAlternateFile:
    """Tests using alternate config files."""

    @pytest.fixture(autouse=True)
    def setup_and_cleanup(self):
        """Set up and clean up for alternate config tests."""
        from backend.config import config_loader

        config_loader.reset_loader()
        yield
        # Clean up env var
        if "SCHEMA_FILE" in os.environ:
            del os.environ["SCHEMA_FILE"]
        config_loader.reset_loader()

    def test_extra_node_type_in_custom_config(self):
        """Test that extra node types from custom config are available."""
        from backend.config import config_loader

        # Use test config with extra types
        test_config_path = str(
            Path(__file__).parent.parent.parent
            / "config"
            / "test"
            / "schema_config.json"
        )
        os.environ["SCHEMA_FILE"] = test_config_path
        config_loader.reset_loader()

        schema = config_loader.get_schema()

        # Custom types should be present
        assert "CustomActor" in schema["node_types"]
        assert schema["node_types"]["CustomActor"]["color"] == "#FF0000"
        assert (
            schema["node_types"]["CustomActor"]["description"]
            == "Custom actor type for testing"
        )

        # Static types should also be present
        assert "SavedView" in schema["node_types"]
        assert schema["node_types"]["SavedView"]["static"] is True

    def test_presentation_colors_from_custom_config(self):
        """Test that presentation colors are loaded from custom config."""
        from backend.config import config_loader

        test_config_path = str(
            Path(__file__).parent.parent.parent
            / "config"
            / "test"
            / "schema_config.json"
        )
        os.environ["SCHEMA_FILE"] = test_config_path
        config_loader.reset_loader()

        presentation = config_loader.get_presentation()

        assert presentation["colors"]["CustomActor"] == "#FF0000"
        assert presentation["colors"]["TestNode"] == "#00FF00"


class TestTenantContext:
    """Tests for get_tenant_context() function."""

    @pytest.fixture(autouse=True)
    def clean_env(self):
        """Ensure tenant context env vars are unset before and after each test."""
        for var in (
            "COMMUNITYOVERVIEW_TENANT_ID",
            "COMMUNITYOVERVIEW_TENANT_NAME",
            "COMMUNITYOVERVIEW_ENVIRONMENT",
            "COMMUNITYOVERVIEW_TENANT_CONFIG_DIR",
            "SCHEMA_FILE",
            "GRAPH_SCHEMA_CONFIG",
            "FEDERATION_FILE",
            "GRAPH_FEDERATION_CONFIG",
        ):
            os.environ.pop(var, None)
        yield
        for var in (
            "COMMUNITYOVERVIEW_TENANT_ID",
            "COMMUNITYOVERVIEW_TENANT_NAME",
            "COMMUNITYOVERVIEW_ENVIRONMENT",
            "COMMUNITYOVERVIEW_TENANT_CONFIG_DIR",
            "SCHEMA_FILE",
            "GRAPH_SCHEMA_CONFIG",
            "FEDERATION_FILE",
            "GRAPH_FEDERATION_CONFIG",
        ):
            os.environ.pop(var, None)

    def test_defaults_when_env_vars_unset(self):
        """Tenant context returns safe standalone defaults when no env vars are set."""
        from backend.config import config_loader

        result = config_loader.get_tenant_context()

        assert result == {
            "tenant_id": "",
            "tenant_name": "",
            "environment": "local",
        }

    def test_tenant_id_env_override(self):
        """COMMUNITYOVERVIEW_TENANT_ID overrides the tenant_id field."""
        from backend.config import config_loader

        os.environ["COMMUNITYOVERVIEW_TENANT_ID"] = "acme-corp"
        result = config_loader.get_tenant_context()

        assert result["tenant_id"] == "acme-corp"
        assert result["tenant_name"] == ""
        assert result["environment"] == "local"

    def test_tenant_name_env_override(self):
        """COMMUNITYOVERVIEW_TENANT_NAME overrides the tenant_name field."""
        from backend.config import config_loader

        os.environ["COMMUNITYOVERVIEW_TENANT_NAME"] = "Acme Corporation"
        result = config_loader.get_tenant_context()

        assert result["tenant_name"] == "Acme Corporation"

    def test_environment_env_override(self):
        """COMMUNITYOVERVIEW_ENVIRONMENT overrides the environment field."""
        from backend.config import config_loader

        os.environ["COMMUNITYOVERVIEW_ENVIRONMENT"] = "production"
        result = config_loader.get_tenant_context()

        assert result["environment"] == "production"

    def test_all_fields_overridden(self):
        """All three fields can be overridden simultaneously."""
        from backend.config import config_loader

        os.environ["COMMUNITYOVERVIEW_TENANT_ID"] = "t-123"
        os.environ["COMMUNITYOVERVIEW_TENANT_NAME"] = "Test Tenant"
        os.environ["COMMUNITYOVERVIEW_ENVIRONMENT"] = "staging"

        result = config_loader.get_tenant_context()

        assert result == {
            "tenant_id": "t-123",
            "tenant_name": "Test Tenant",
            "environment": "staging",
        }

    def test_response_shape_has_exactly_three_keys(self):
        """Response shape is exactly {tenant_id, tenant_name, environment}."""
        from backend.config import config_loader

        result = config_loader.get_tenant_context()

        assert set(result.keys()) == {"tenant_id", "tenant_name", "environment"}


class TestConfigContext:
    """Tests for tenant-aware config path layering introspection."""

    @pytest.fixture(autouse=True)
    def clean_env(self):
        for var in (
            "COMMUNITYOVERVIEW_TENANT_ID",
            "COMMUNITYOVERVIEW_TENANT_NAME",
            "COMMUNITYOVERVIEW_ENVIRONMENT",
            "COMMUNITYOVERVIEW_TENANT_CONFIG_DIR",
            "SCHEMA_FILE",
            "GRAPH_SCHEMA_CONFIG",
            "FEDERATION_FILE",
            "GRAPH_FEDERATION_CONFIG",
        ):
            os.environ.pop(var, None)
        yield
        for var in (
            "COMMUNITYOVERVIEW_TENANT_ID",
            "COMMUNITYOVERVIEW_TENANT_NAME",
            "COMMUNITYOVERVIEW_ENVIRONMENT",
            "COMMUNITYOVERVIEW_TENANT_CONFIG_DIR",
            "SCHEMA_FILE",
            "GRAPH_SCHEMA_CONFIG",
            "FEDERATION_FILE",
            "GRAPH_FEDERATION_CONFIG",
        ):
            os.environ.pop(var, None)

    def test_defaults_to_public_default_paths(self):
        from backend.config import config_loader

        result = config_loader.get_config_context()

        assert result["tenant_config_dir_configured"] is False
        assert result["schema_config_source"] == "default"
        assert result["federation_config_source"] == "default"
        assert "tenant_config_dir" not in result
        assert "schema_config_path" not in result
        assert "federation_config_path" not in result

    def test_resolves_schema_and_federation_from_tenant_config_dir(
        self, tmp_path: Path
    ):
        from backend.config import config_loader

        tenant_dir = tmp_path / "tenant-config"
        tenant_dir.mkdir()
        (tenant_dir / "schema_config.json").write_text("{}", encoding="utf-8")
        (tenant_dir / "federation_config.json").write_text(
            '{"federation": {}}', encoding="utf-8"
        )

        os.environ["COMMUNITYOVERVIEW_TENANT_CONFIG_DIR"] = str(tenant_dir)

        result = config_loader.get_config_context()

        assert result["tenant_config_dir_configured"] is True
        assert result["schema_config_source"] == "tenant_config_dir"
        assert result["federation_config_source"] == "tenant_config_dir"
        assert "tenant_config_dir" not in result
        assert "schema_config_path" not in result
        assert "federation_config_path" not in result

    def test_explicit_file_env_vars_override_tenant_config_dir(self, tmp_path: Path):
        from backend.config import config_loader

        tenant_dir = tmp_path / "tenant-config"
        tenant_dir.mkdir()
        explicit_schema = tmp_path / "explicit-schema.json"
        explicit_federation = tmp_path / "explicit-federation.json"
        explicit_schema.write_text("{}", encoding="utf-8")
        explicit_federation.write_text('{"federation": {}}', encoding="utf-8")

        os.environ["COMMUNITYOVERVIEW_TENANT_CONFIG_DIR"] = str(tenant_dir)
        os.environ["SCHEMA_FILE"] = str(explicit_schema)
        os.environ["FEDERATION_FILE"] = str(explicit_federation)

        result = config_loader.get_config_context()

        assert result["tenant_config_dir_configured"] is True
        assert result["schema_config_source"] == "explicit_env"
        assert result["federation_config_source"] == "explicit_env"
        assert "tenant_config_dir" not in result
        assert "schema_config_path" not in result
        assert "federation_config_path" not in result


class TestBuildSessionUrl:
    """Canonical ?session=<id> deep-link construction (contract §5)."""

    @pytest.fixture(autouse=True)
    def _clear_base_url(self):
        from backend.config.config_loader import PUBLIC_BASE_URL_ENV

        os.environ.pop(PUBLIC_BASE_URL_ENV, None)
        yield
        os.environ.pop(PUBLIC_BASE_URL_ENV, None)

    def test_none_when_unconfigured(self):
        from backend.config.config_loader import build_session_url

        assert build_session_url("1234-5678-9012-3456") is None

    def test_bare_origin_gets_root_path(self):
        from backend.config.config_loader import PUBLIC_BASE_URL_ENV, build_session_url

        os.environ[PUBLIC_BASE_URL_ENV] = "https://app.example.test"
        assert (
            build_session_url("1234-5678")
            == "https://app.example.test/?session=1234-5678"
        )

    def test_trailing_slash_is_not_doubled(self):
        from backend.config.config_loader import PUBLIC_BASE_URL_ENV, build_session_url

        os.environ[PUBLIC_BASE_URL_ENV] = "https://app.example.test/"
        assert (
            build_session_url("1234-5678")
            == "https://app.example.test/?session=1234-5678"
        )

    def test_base_path_is_preserved(self):
        from backend.config.config_loader import PUBLIC_BASE_URL_ENV, build_session_url

        os.environ[PUBLIC_BASE_URL_ENV] = (
            "https://example.test/app?view=old&collect=kiosk&akc=x&node=n&guide=g&keep=yes&session=stale#fragment"
        )
        assert (
            build_session_url("1234-5678")
            == "https://example.test/app?session=1234-5678"
        )

    def test_empty_session_id_is_none(self):
        from backend.config.config_loader import PUBLIC_BASE_URL_ENV, build_session_url

        os.environ[PUBLIC_BASE_URL_ENV] = "https://app.example.test"
        assert build_session_url("") is None


class TestAllowsAttachmentsSchemaField:
    """Tests for the per-node-type ``allows_attachments`` schema flag.

    See ADR 0008 section 7: a declared bool on ``NodeTypeConfig``, default
    ``false``, returned by ``get_schema`` on every node type.
    """

    @pytest.fixture(autouse=True)
    def setup_and_cleanup(self):
        from backend.config import config_loader

        config_loader.reset_loader()
        yield
        os.environ.pop("SCHEMA_FILE", None)
        config_loader.reset_loader()

    @staticmethod
    def _load(tmp_path, node_types):
        from backend.config import config_loader

        config_file = tmp_path / "schema_config.json"
        config_file.write_text(
            json.dumps({"schema": {"node_types": node_types}}), encoding="utf-8"
        )
        os.environ["SCHEMA_FILE"] = str(config_file)
        config_loader.reset_loader()
        return config_loader.get_schema()

    def test_flag_declared_in_config_survives_loading(self, tmp_path):
        """A declared flag must reach clients, not be dropped as an extra key."""
        schema = self._load(
            tmp_path,
            {
                "WithAttachments": {
                    "fields": ["name"],
                    "allows_attachments": True,
                },
                "WithoutAttachments": {
                    "fields": ["name"],
                    "allows_attachments": False,
                },
            },
        )

        assert schema["node_types"]["WithAttachments"]["allows_attachments"] is True
        assert schema["node_types"]["WithoutAttachments"]["allows_attachments"] is False

    def test_omitted_flag_defaults_to_false(self, tmp_path):
        """A config written before this field existed must not enable uploads."""
        schema = self._load(tmp_path, {"Legacy": {"fields": ["name"]}})

        assert schema["node_types"]["Legacy"]["allows_attachments"] is False

    def test_flag_is_reported_for_every_node_type(self, tmp_path):
        """Clients may read the key unconditionally, on any node type."""
        schema = self._load(tmp_path, {"Declared": {"fields": ["name"]}})

        assert "Declared" in schema["node_types"], "sweep would be vacuous"
        missing = [
            name
            for name, cfg in schema["node_types"].items()
            if "allows_attachments" not in cfg
        ]
        assert missing == []

    def test_flag_is_typed_bool_and_coerces_a_false_string(self, tmp_path):
        """A hand-written "false" must not leak through as a truthy string."""
        from backend.config.config_loader import NodeTypeConfig

        assert NodeTypeConfig.model_fields["allows_attachments"].annotation is bool
        schema = self._load(
            tmp_path,
            {"Stringy": {"fields": ["name"], "allows_attachments": "false"}},
        )

        assert schema["node_types"]["Stringy"]["allows_attachments"] is False

    RICH = {
        "fields": ["name", "description", "identifier"],
        "sensitive_fields": [],
        "static": True,
        "category": "system",
        "description": "A rich type",
        "color": "#112233",
        "icon": "FileEarmarkFill",
        "ui_form": "skill",
        "labels": {"sv": "Rik", "en": "Rich"},
        "context_menu": [
            {"id": "one", "label": "One"},
            {"id": "two", "label": "Two"},
        ],
        "allows_attachments": True,
    }

    def test_flag_is_independent_of_and_does_not_disturb_sibling_fields(self, tmp_path):
        """The flag holds beside non-default static/category, and every
        sibling field reaches clients unchanged."""
        from backend.config.config_loader import NodeTypeConfig

        schema = self._load(tmp_path, {"Rich": self.RICH, "Plain": {}})

        assert "Rich" in schema["node_types"], "fixture must not be vacuous"
        rich = schema["node_types"]["Rich"]
        assert rich == self.RICH
        assert set(schema["node_types"]["Plain"]) == set(
            NodeTypeConfig.model_fields
        ) - {"shape", "conventions"}
        assert schema["node_types"]["Plain"]["allows_attachments"] is False

    def test_system_node_types_do_not_allow_attachments(self):
        """Code-injected system types stay at the default."""
        from backend.config import config_loader

        schema = config_loader.get_schema()

        for type_name in config_loader.SYSTEM_NODE_TYPES:
            assert schema["node_types"][type_name]["allows_attachments"] is False, (
                f"System type '{type_name}' must not allow attachments by default"
            )

    def test_no_shipped_profile_enables_attachments(self):
        """The field is additive: no profile gains uploads from this change."""
        from backend.config import config_loader

        config_dir = Path(__file__).parent.parent.parent / "config"
        profiles = sorted(config_dir.glob("*/schema_config.json"))
        assert profiles, "no profile schema_config.json files found"

        for profile in profiles:
            os.environ["SCHEMA_FILE"] = str(profile)
            config_loader.reset_loader()
            schema = config_loader.get_schema()
            enabled = [
                name
                for name, cfg in schema["node_types"].items()
                if cfg["allows_attachments"]
            ]
            assert enabled == [], f"{profile.parent.name} enables uploads on {enabled}"

    def test_no_shipped_profile_declares_an_en_label(self):
        """docs/PROFILES.md says no profile shows a translated type name."""
        from backend.config import config_loader

        config_dir = Path(__file__).parent.parent.parent / "config"
        profiles = sorted(config_dir.glob("*/schema_config.json"))
        assert profiles, "no profile schema_config.json files found"

        for profile in profiles:
            os.environ["SCHEMA_FILE"] = str(profile)
            config_loader.reset_loader()
            node_types = config_loader.get_schema()["node_types"]
            declared = set(
                json.loads(profile.read_text(encoding="utf-8"))["schema"]["node_types"]
            )
            assert declared, f"{profile.parent.name} declares no node types"
            assert declared <= set(node_types), (
                f"{profile.parent.name} fell back to defaults instead of loading"
            )
            declaring = [
                name for name, cfg in node_types.items() if "en" in cfg["labels"]
            ]
            assert declaring == [], (
                f"{profile.parent.name} declares en labels on {declaring}"
            )


def test_stat_metadata_role_lives_only_in_subtypes(monkeypatch):
    """No loaded type declares, and no seed node carries, a role/roles copy."""
    from backend.config import config_loader

    profile = Path(__file__).parent.parent.parent / "config" / "stat-metadata"
    monkeypatch.setenv("SCHEMA_FILE", str(profile / "schema_config.json"))
    config_loader.reset_loader()
    try:
        node_types = config_loader.get_schema()["node_types"]
    finally:
        config_loader.reset_loader()
    graph = json.loads((profile / "graph.json").read_text(encoding="utf-8"))
    role_keys = {"role", "roles"}

    assert "Variable" in node_types, "profile fell back to defaults"
    declared = [
        (t, k) for t, c in node_types.items() for k in role_keys & {*c["fields"]}
    ]
    carried = [
        (n["id"], k) for n in graph["nodes"] for k in role_keys & {*n["metadata"]}
    ]
    assert (declared, carried) == ([], [])


class TestNodeTypesSanitizer:
    """One malformed node-type entry drops only that type, never the profile."""

    @pytest.fixture(autouse=True)
    def setup_and_cleanup(self):
        from backend.config import config_loader

        config_loader.reset_loader()
        yield
        os.environ.pop("SCHEMA_FILE", None)
        config_loader.reset_loader()

    @staticmethod
    def _load(tmp_path, node_types):
        from backend.config import config_loader

        config_file = tmp_path / "schema_config.json"
        config_file.write_text(
            json.dumps(
                {
                    "schema": {
                        "node_types": node_types,
                        "relationship_types": {
                            "USES": {"source_types": ["Good"], "target_types": ["Good"]}
                        },
                    }
                }
            ),
            encoding="utf-8",
        )
        os.environ["SCHEMA_FILE"] = str(config_file)
        config_loader.reset_loader()
        return config_loader.get_schema()

    @pytest.mark.parametrize("bad_value", ["ture", None, []])
    def test_bad_allows_attachments_keeps_other_types_and_relationships(
        self, tmp_path, bad_value
    ):
        schema = self._load(
            tmp_path,
            {
                "Good": {"fields": ["name"], "allows_attachments": True},
                "Bad": {"fields": ["name"], "allows_attachments": bad_value},
            },
        )

        assert "Bad" not in schema["node_types"]
        assert schema["node_types"]["Good"]["allows_attachments"] is True
        assert list(schema["relationship_types"]) == ["USES"]

    def test_warning_names_the_node_type_and_field(self, tmp_path, caplog):
        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            self._load(
                tmp_path,
                {
                    "Good": {"fields": ["name"]},
                    "Bad": {"static": "maybe"},
                },
            )

        skipped = [
            r.getMessage()
            for r in caplog.records
            if "Skipping invalid schema.node_types" in r.getMessage()
        ]
        assert len(skipped) == 1
        assert "'Bad'" in skipped[0]
        assert "static" in skipped[0]

    def test_malformed_system_type_warning_says_it_is_code_managed(
        self, tmp_path, caplog
    ):
        from backend.config import config_loader

        system_name = next(iter(config_loader.SYSTEM_NODE_TYPES))
        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            self._load(
                tmp_path,
                {
                    system_name: {"static": "maybe"},
                    "Bad": {"static": "maybe"},
                },
            )

        by_type = {
            name: r.getMessage()
            for r in caplog.records
            for name in (system_name, "Bad")
            if f"schema.node_types[{name!r}]" in r.getMessage()
        }
        assert "managed by code" in by_type[system_name]
        assert "managed by code" not in by_type["Bad"]

    def test_non_object_entry_is_dropped_alone(self, tmp_path):
        schema = self._load(
            tmp_path, {"Good": {"fields": ["name"]}, "Broken": "not-an-object"}
        )

        assert "Broken" not in schema["node_types"]
        assert "Good" in schema["node_types"]
        assert list(schema["relationship_types"]) == ["USES"]

    @pytest.mark.parametrize("bad_node_types", [["Good"], None])
    def test_non_object_node_types_is_ignored_not_fatal(
        self, tmp_path, caplog, bad_node_types
    ):
        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            schema = self._load(tmp_path, bad_node_types)

        from backend.config import config_loader

        assert set(schema["node_types"]) == set(config_loader.SYSTEM_NODE_TYPES)
        assert list(schema["relationship_types"]) == ["USES"]
        assert any(
            "schema.node_types must be an object" in r.getMessage()
            for r in caplog.records
        )


class TestRelationshipTypesSanitizer:
    """One malformed relationship-type entry drops only that type, never the profile."""

    @pytest.fixture(autouse=True)
    def setup_and_cleanup(self):
        from backend.config import config_loader

        config_loader.reset_loader()
        yield
        os.environ.pop("SCHEMA_FILE", None)
        config_loader.reset_loader()

    @staticmethod
    def _load(tmp_path, document):
        from backend.config import config_loader

        config_file = tmp_path / "schema_config.json"
        config_file.write_text(json.dumps(document), encoding="utf-8")
        os.environ["SCHEMA_FILE"] = str(config_file)
        config_loader.reset_loader()
        return config_loader.get_schema()

    @staticmethod
    def _document(relationship_types):
        return {
            "schema": {
                "node_types": {"Good": {"fields": ["name"]}},
                "relationship_types": relationship_types,
            }
        }

    @pytest.mark.parametrize(
        "bad_entry",
        [
            {"description": 5},
            {"source_types": {}},
            {"target_types": [["Good"]]},
            "not-an-object",
            None,
        ],
    )
    def test_bad_entry_keeps_other_relationships_and_node_types(
        self, tmp_path, bad_entry
    ):
        schema = self._load(
            tmp_path,
            self._document(
                {
                    "USES": {"source_types": ["Good"], "target_types": ["Good"]},
                    "BAD": bad_entry,
                }
            ),
        )

        assert list(schema["relationship_types"]) == ["USES"]
        assert "Good" in schema["node_types"]

    def test_warning_names_the_relationship_type_and_field(self, tmp_path, caplog):
        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            self._load(
                tmp_path,
                self._document({"USES": {}, "BAD": {"description": 5}}),
            )

        skipped = [
            r.getMessage()
            for r in caplog.records
            if "Skipping invalid schema.relationship_types" in r.getMessage()
        ]
        assert len(skipped) == 1
        assert "'BAD'" in skipped[0]
        assert "(field(s) description)" in skipped[0]

    def test_non_object_entry_warning_reads_entry_not_a_field(self, tmp_path, caplog):
        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            self._load(tmp_path, self._document({"USES": {}, "BAD": "nope"}))

        skipped = [
            r.getMessage()
            for r in caplog.records
            if "Skipping invalid schema.relationship_types" in r.getMessage()
        ]
        assert len(skipped) == 1
        assert "(field(s) <entry>)" in skipped[0]

    def test_absent_relationship_types_is_silent(self, tmp_path, caplog):
        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            schema = self._load(
                tmp_path, {"schema": {"node_types": {"Good": {"fields": ["name"]}}}}
            )

        assert "Good" in schema["node_types"]
        assert not any("relationship_types" in r.getMessage() for r in caplog.records)

    @pytest.mark.parametrize("bad_value", [["USES"], None, "USES"])
    def test_non_object_relationship_types_is_ignored_not_fatal(
        self, tmp_path, caplog, bad_value
    ):
        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            schema = self._load(tmp_path, self._document(bad_value))

        assert "Good" in schema["node_types"]
        assert schema["relationship_types"] == {}
        assert any(
            "schema.relationship_types must be an object" in r.getMessage()
            for r in caplog.records
        )


class TestRestInterfacesNull:
    """An explicit ``rest_interfaces: null`` is ignored, not a global fallback."""

    @pytest.fixture(autouse=True)
    def setup_and_cleanup(self):
        from backend.config import config_loader

        config_loader.reset_loader()
        yield
        os.environ.pop("SCHEMA_FILE", None)
        config_loader.reset_loader()

    def test_null_rest_interfaces_keeps_declared_types(self, tmp_path, caplog):
        from backend.config import config_loader

        config_file = tmp_path / "schema_config.json"
        config_file.write_text(
            json.dumps(
                {
                    "schema": {
                        "node_types": {"Good": {"fields": ["name"]}},
                        "relationship_types": {"USES": {}},
                    },
                    "rest_interfaces": None,
                }
            ),
            encoding="utf-8",
        )
        os.environ["SCHEMA_FILE"] = str(config_file)
        config_loader.reset_loader()

        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            schema = config_loader.get_schema()

        assert "Good" in schema["node_types"]
        assert list(schema["relationship_types"]) == ["USES"]
        assert any(
            "rest_interfaces must be a list" in r.getMessage() for r in caplog.records
        )

    def test_absent_rest_interfaces_is_silent(self, tmp_path, caplog):
        from backend.config import config_loader

        config_file = tmp_path / "schema_config.json"
        config_file.write_text(
            json.dumps({"schema": {"node_types": {"Good": {"fields": ["name"]}}}}),
            encoding="utf-8",
        )
        os.environ["SCHEMA_FILE"] = str(config_file)
        config_loader.reset_loader()

        with caplog.at_level("WARNING", logger="backend.config.config_loader"):
            schema = config_loader.get_schema()

        assert "Good" in schema["node_types"]
        assert not any("rest_interfaces" in r.getMessage() for r in caplog.records)


def test_a_malformed_agent_modes_entry_drops_only_itself(tmp_path, monkeypatch):
    from backend.config import config_loader

    config_file = tmp_path / "schema_config.json"
    full = {
        "schema": {"node_types": {"Good": {"fields": ["name"]}}},
        "agent_modes": {
            "built_in": [
                {"id": "ok", "name": "Ok", "task_prompt": "Review"},
                {"id": "ok", "name": "Twin", "task_prompt": "Review"},
                {"id": "no-prompt", "name": "Broken"},
            ],
            "external_connectors": [{"id": "c", "name": "C", "token": "x"}],
        },
    }
    config_file.write_text(json.dumps(full), encoding="utf-8")
    monkeypatch.setenv("SCHEMA_FILE", str(config_file))
    config_loader.reset_loader()
    try:
        assert "Good" in config_loader.get_schema()["node_types"]
        modes = config_loader.get_agent_modes_config()
        assert [d.name for d in modes.built_in] == ["Ok"]
        assert modes.external_connectors == []
    finally:
        monkeypatch.delenv("SCHEMA_FILE")
        config_loader.reset_loader()


def test_an_edited_agent_catalog_is_adopted_only_once_the_coordinator_accepts_it(
    tmp_path, monkeypatch
):
    from backend.config import config_loader

    config_file = tmp_path / "schema_config.json"

    def write(built_in_ids):
        config_file.write_text(
            json.dumps(
                {
                    "agent_modes": {
                        "built_in": [
                            {"id": i, "name": i, "task_prompt": "Review"}
                            for i in built_in_ids
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

    def catalog():
        return [d.id for d in config_loader.get_agent_modes_config().built_in]

    write(["ok"])
    monkeypatch.setenv("SCHEMA_FILE", str(config_file))
    config_loader.reset_loader()
    storage = SimpleNamespace(get_all_nodes=list, get_all_edges=list)
    try:
        assert catalog() == ["ok"]
        write(["edited"])
        assert catalog() == ["ok"]

        coordinator = SchemaChangeCoordinator(storage)

        def refuse(config):
            raise RuntimeError("refused")

        coordinator.add_listener(refuse)
        assert asyncio.run(coordinator.apply())["error_code"] == "schema_rejected"
        assert catalog() == ["ok"]

        assert asyncio.run(SchemaChangeCoordinator(storage).apply())["accepted"]
        assert catalog() == ["edited"]
    finally:
        monkeypatch.delenv("SCHEMA_FILE")
        config_loader.reset_loader()
