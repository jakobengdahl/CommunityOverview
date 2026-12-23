"""
Configuration loader for the Community Knowledge Graph.

This module loads and validates the schema configuration from a JSON file.
The configuration defines:
- Node types with their fields and colors
- Relationship types
- Presentation settings (colors, prompts, introduction text)

The config file path can be set via SCHEMA_FILE environment variable,
defaulting to config/default/schema_config.json.
"""

import os
import re
import json
import unicodedata
import logging
from copy import deepcopy
from datetime import datetime, timezone
from typing import (
    Annotated,
    Any,
    Dict,
    List,
    Literal,
    Optional,
    Protocol,
    get_args,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

from backend.runtime.config_context import (
    resolve_federation_config_path_info,
    resolve_schema_config_path_info,
)
from backend.runtime.request_context import (
    get_public_request_actor_context,
    get_public_request_graph_selection_context,
    get_public_request_scope_context,
)
from backend.config.agent_modes import (
    AgentModesConfig,
    BuiltInAgentDefinition,
    ExternalConnector,
)
from backend.config.model_profiles import ModelProfile, ModelProfilesConfig

from backend.config.node_shapes import ShapeDefinition, ShapeName, sanitize_shapes
from backend.config.theme import (
    THEME_COLOR_KEYS,
    keep_valid_theme_entries,
    resolve_asset,
    warn_low_contrast,
)

logger = logging.getLogger(__name__)

# Default config path relative to project root
DEFAULT_CONFIG_PATH = "config/default/schema_config.json"

# System node types managed entirely by code.
# These are injected at startup and must never be defined in schema_config.json.
# Use system.disabled_node_types in schema_config.json to opt out of individual types.
SYSTEM_NODE_TYPES = {
    "SavedView": {
        "fields": ["name", "description", "summary", "metadata"],
        "static": True,
        "category": "system",
        "description": "Saved graph view snapshots for quick navigation",
        "color": "#6B7280",
        "icon": "BookmarkFill",
    },
    "VisualizationView": {
        "fields": ["name", "description", "summary", "metadata"],
        "static": True,
        "category": "system",
        "description": "Saved graph view snapshots (legacy)",
        "color": "#6B7280",
        "icon": "BookmarkFill",
    },
    "EventSubscription": {
        "fields": ["name", "description", "summary", "metadata"],
        "sensitive_fields": ["metadata.delivery.webhook_url"],
        "static": True,
        "category": "system",
        "description": (
            "Webhook subscription for graph mutation events. "
            "Configuration stored in metadata: filters (entity_kind, node_types, "
            "operations, keywords) and delivery (webhook_url, ignore_origins, ignore_session_ids)"
        ),
        "color": "#8B5CF6",
        "icon": "BellFill",
    },
    "Agent": {
        "fields": ["name", "description", "summary", "metadata"],
        "static": True,
        "category": "system",
        "description": (
            "AI agent configuration. Links to EventSubscription via metadata.subscription_id. "
            "Agent config in metadata: enabled, subscription_id, mcp_integration_ids, "
            "prompts, skills_urls, skill_node_ids."
        ),
        "color": "#EC4899",
        "icon": "CpuFill",
    },
    "Skill": {
        "fields": ["name", "description", "summary", "metadata"],
        "static": True,
        "category": "system",
        "ui_form": "skill",
        "description": (
            "Reusable AI skill definition (SKILL.md-compatible). "
            "metadata: {source_url, content, allowed_tools, when_to_use, version, effort, "
            "skill_path, discoverable}. "
            "Can be linked to Agent nodes via USES_SKILL edges."
        ),
        "color": "#8B5CF6",
        "icon": "StarFill",
    },
    "ActiveKnowledgeCollection": {
        "fields": ["name", "description", "summary", "tags"],
        "static": True,
        "category": "system",
        "description": (
            "Active knowledge collection configuration - enables structured data gathering "
            "through a special AI-assistant kiosk."
        ),
        "color": "#F59E0B",
        "icon": "FunnelFill",
    },
    "CollectionResponse": {
        "fields": ["name", "description", "summary", "metadata"],
        "static": True,
        "category": "system",
        "description": (
            "A single structured submission gathered by an ActiveKnowledgeCollection. "
            "metadata: {collection_short_name, collection_id, answers[], submitted_at}. "
            "answers is a flat list of {field_id, label, type, value} so responses can be "
            "aggregated into simple statistics across a collection."
        ),
        "color": "#F59E0B",
        "icon": "ClipboardCheckFill",
    },
}


# Authored conventions reach assistant tool results; the caps keep them small.
MAX_CONVENTION_RULES = 10
MAX_CONVENTION_RULE_CHARS = 300

ConventionRule = Annotated[
    str,
    StringConstraints(
        strict=True,
        strip_whitespace=True,
        min_length=1,
        max_length=MAX_CONVENTION_RULE_CHARS,
    ),
]


class TypeConventionsConfig(BaseModel):
    """Authored rules for creating and linking nodes of one type."""

    model_config = ConfigDict(extra="forbid")

    preferred_relationships: List[ConventionRule] = Field(
        default_factory=list, max_length=MAX_CONVENTION_RULES
    )
    quality: List[ConventionRule] = Field(
        default_factory=list, max_length=MAX_CONVENTION_RULES
    )
    naming: List[ConventionRule] = Field(
        default_factory=list, max_length=MAX_CONVENTION_RULES
    )
    avoid: List[ConventionRule] = Field(
        default_factory=list, max_length=MAX_CONVENTION_RULES
    )


class NodeTypeConfig(BaseModel):
    """Configuration for a single node type."""

    # Preserve profile-specific schema metadata, including legacy subtypes.
    model_config = ConfigDict(extra="allow")

    fields: List[str] = Field(
        default_factory=lambda: ["name", "description", "summary"]
    )
    sensitive_fields: List[str] = Field(default_factory=list)
    static: bool = False
    category: str = "domain"  # "domain" = configurable, "system" = foundational
    description: str = ""
    color: str = "#9CA3AF"  # Default gray
    icon: str = ""  # Bootstrap Icon name (e.g. "PersonFill", "DatabaseFill")
    ui_form: str = ""  # Custom form variant, e.g. "skill" opens CreateSkillDialog
    labels: Dict[str, str] = Field(
        default_factory=dict
    )  # Localized names, e.g. {"sv": "Mål"}
    context_menu: List[Dict[str, Any]] = Field(
        default_factory=list
    )  # Extra right-click menu items
    # Gates attachment uploads only; listing, download and delete stay
    # available so turning it off never strands files already attached
    # (ADR 0008 section 7).
    allows_attachments: bool = False
    shape: Optional[ShapeName] = None
    conventions: Optional[TypeConventionsConfig] = None

    @model_serializer(mode="wrap")
    def _omit_absent_conventions(self, handler):
        # Dumps of profiles without conventions stay as they were; the
        # graph-semantics skill digests them.
        data = handler(self)
        if self.conventions is None and isinstance(data, dict):
            data.pop("conventions", None)
        return data

    def authored_conventions(self) -> Dict[str, List[str]]:
        """The non-empty authored rule lists, ``{}`` when there are none."""
        if self.conventions is None:
            return {}
        return self.conventions.model_dump(exclude_defaults=True)


class RelationshipTypeConfig(BaseModel):
    """Configuration for a single relationship type."""

    description: str = ""
    source_types: List[str] = Field(default_factory=list)
    target_types: List[str] = Field(default_factory=list)

    @field_validator("source_types", "target_types", mode="before")
    @classmethod
    def normalize_applicability_types(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            return [v]
        return v


RelationshipRulesMode = Literal["warn", "block"]
RELATIONSHIP_RULES_MODES = get_args(RelationshipRulesMode)
DEFAULT_RELATIONSHIP_RULES: RelationshipRulesMode = "warn"

# The content checks and their level, in the order they are reported: "fix"
# breaks the schema, "review" only looks unfinished.
CONTENT_CHECKS = {
    "relationship_rule": "fix",
    "missing_node": "fix",
    "unknown_node_type": "fix",
    "unknown_relationship_type": "fix",
    "duplicate_name": "review",
    "missing_description": "review",
    "no_connections": "review",
}


class SchemaConfig(BaseModel):
    """Schema configuration including node and relationship types."""

    node_types: Dict[str, NodeTypeConfig] = Field(default_factory=dict)
    relationship_types: Dict[str, RelationshipTypeConfig] = Field(default_factory=dict)
    vocabularies: Any = Field(default_factory=dict)
    # What a write that breaks source_types/target_types meets: "warn" saves it
    # and reports a warning, "block" refuses it.
    relationship_rules: RelationshipRulesMode = DEFAULT_RELATIONSHIP_RULES
    # Content check code -> whether it runs; a check left out runs.
    content_checks: Dict[str, bool] = Field(default_factory=dict)

    @field_validator("node_types", mode="before")
    @classmethod
    def convert_node_types(cls, v):
        """Convert raw dict values to NodeTypeConfig."""
        if isinstance(v, dict):
            return {
                k: NodeTypeConfig(**val) if isinstance(val, dict) else val
                for k, val in v.items()
            }
        return v

    @field_validator("relationship_types", mode="before")
    @classmethod
    def convert_relationship_types(cls, v):
        """Convert raw dict values to RelationshipTypeConfig."""
        if isinstance(v, dict):
            return {
                k: RelationshipTypeConfig(**val) if isinstance(val, dict) else val
                for k, val in v.items()
            }
        return v


class ExpertAgentConfig(BaseModel):
    """Configuration for an expert agent available in the chat."""

    id: str
    name: str
    name_en: str = ""
    specialty: str = ""
    specialty_en: str = ""
    color: str = "#9CA3AF"
    icon: str = "CpuFill"
    intro_sv: str = ""
    intro_en: str = ""
    system_context: str = ""
    # URLs to SKILL.md files or GitHub repos.
    # Loaded and injected into system_context at startup — wired in server.py (TODO: Phase 3).
    skills_urls: List[str] = Field(default_factory=list)
    # Skill node IDs in the graph, read through the app's GraphSkillProvider.
    skill_node_ids: List[str] = Field(default_factory=list)


from backend.skills.loader import SkillsConfig  # noqa: E402,F401 — mid-module import breaks a cycle; re-exported for callers


class LanguagePolicyConfig(BaseModel):
    """Per-graph language policy for graph content.

    Unset fields stay empty: an assistant and the web app state only what the
    configuration says, and no policy at all when none is configured.
    """

    mode: str = "preferred"
    primary_language: str = ""
    allowed_languages: List[str] = Field(default_factory=list)
    description_sv: str = ""
    description_en: str = ""


class GuideStepConfig(BaseModel):
    """A single step in an interactive guide."""

    type: str = "tooltip"  # tooltip | input | <action-type>
    # toolbar | chat | search | header | canvas | center, or a node on the
    # canvas: node:<id>, or type:<NodeType> for the first node of that type.
    # Any target the canvas cannot show falls back to center.
    target: str = "center"
    target_position: str = "auto"  # auto | left | right | above | below
    title: str = ""
    title_sv: str = ""
    text: str = ""
    text_sv: str = ""
    # For input steps
    input_label: str = ""
    input_label_sv: str = ""
    input_placeholder: str = ""
    input_placeholder_sv: str = ""
    store_as: str = ""  # key to store collected input under
    # For action steps
    action: str = ""  # explicit override; defaults to 'type' when type is actionable
    # Node actions (create_node, update_node, delete_node, show_node_detail, focus_node)
    node_type: str = ""
    node_id: str = ""
    node_data: Dict[str, Any] = Field(default_factory=dict)
    # Search / fill actions
    query: str = ""
    fill_text: str = ""  # alias for query in fill_chat_input / fill_search_input
    animated: bool = True  # animate typing for fill_* actions
    auto_send: bool = False  # auto-send after fill_chat_input animation
    # Edge actions (create_edge, delete_edge)
    source_id: str = ""
    target_id: str = ""
    edge_id: str = ""
    edge_type: str = ""
    edge_label: str = ""
    # Saved view action
    view_name: str = ""


class GuideConfig(BaseModel):
    """An interactive guide definition."""

    id: str
    name: str = ""
    name_sv: str = ""
    steps: List[GuideStepConfig] = Field(default_factory=list)


class CapabilityConfig(BaseModel):
    """Public capability metadata exposed for client discovery."""

    id: str
    name: str
    description: str = ""
    enabled: bool = True

    @model_validator(mode="before")
    @classmethod
    def _default_name_to_id(cls, data: Any) -> Any:
        # `name` is display text; an override written as just
        # {"id": ..., "enabled": false} must still take effect.
        if isinstance(data, dict) and not data.get("name") and "id" in data:
            return {**data, "name": data["id"]}
        return data


class RuntimeMetadataConfig(BaseModel):
    """Public runtime metadata exposed for deployment introspection."""

    runtime_mode: str = "standalone"
    enabled_extensions: List[str] = Field(default_factory=list)


class RestInterfaceFilterConfig(BaseModel):
    """Tag/subtype filter applied to a custom REST interface.

    Semantics (all independent, combined with AND across the three fields):
    - ``tags_all``: the entity must carry *every* listed tag (AND).
    - ``tags_any``: the entity must carry *at least one* listed tag (OR).
    - ``subtypes_any``: the node must carry at least one listed subtype (OR).
      Ignored for edge interfaces (edges have no subtypes).

    An empty list disables that dimension. All empty = no filtering.
    """

    tags_all: List[str] = Field(default_factory=list)
    tags_any: List[str] = Field(default_factory=list)
    subtypes_any: List[str] = Field(default_factory=list)


class RestInterfaceConfig(BaseModel):
    """A single config-driven dedicated REST interface for one node/edge type.

    Exposes one node type (or edge type) at its own GET endpoint, bypassing the
    generic node/edge REST interface, with optional tag/subtype filters. The
    endpoint honours the same read authorization and graph-scope narrowing as
    the generic interface — it never returns more than a generic search would.

    ``path`` is the URL segment appended to the router prefix (e.g. ``actors``
    served at ``/api/actors``). It is normalised (leading/trailing slashes
    stripped) and validated against a conservative pattern.
    """

    path: str
    entity: str = "node"  # "node" | "edge"
    node_type: str = ""
    edge_type: str = ""
    enabled: bool = True
    limit: int = Field(default=500, ge=1, le=5000)
    filters: RestInterfaceFilterConfig = Field(
        default_factory=RestInterfaceFilterConfig
    )

    @field_validator("path")
    @classmethod
    def _validate_path(cls, v: str) -> str:
        normalized = v.strip().strip("/")
        if not normalized:
            raise ValueError("rest_interfaces[].path must be a non-empty URL segment")
        if not re.fullmatch(r"[a-z0-9][a-z0-9/_-]*", normalized):
            raise ValueError(
                "rest_interfaces[].path must be lowercase alphanumeric with "
                "'-', '_' or '/' separators (e.g. 'actors' or 'people/actors'): "
                f"got {v!r}"
            )
        return normalized

    @field_validator("entity")
    @classmethod
    def _validate_entity(cls, v: str) -> str:
        entity = (v or "").strip().lower()
        if entity not in {"node", "edge"}:
            raise ValueError(
                f"rest_interfaces[].entity must be 'node' or 'edge', got {v!r}"
            )
        return entity


DEFAULT_EXPAND_NEIGHBOUR_THRESHOLD = 15


class PresentationConfig(BaseModel):
    """Presentation configuration for UI and prompts."""

    title: str = "Community Knowledge Graph"
    introduction: str = "Welcome to the knowledge graph."
    colors: Dict[str, str] = Field(default_factory=dict)
    prompt_prefix: str = ""
    prompt_suffix: str = ""
    # The operator's short note on what this graph covers well and what it
    # does not; both assistants base coverage claims on it when set.
    coverage_description: str = ""
    default_language: str = "en"
    # Whether the chat/assistant panel starts collapsed for a first-time visitor.
    # A visitor's own explicit open/collapse choice (persisted client-side) always
    # takes precedence over this once made.
    default_chat_collapsed: bool = False
    # Whether the web UI offers its first-run guide over an empty canvas.
    first_run_guide: bool = True
    # Expanding a card that would add more new neighbours than this asks the
    # user which ones to add instead of adding them all at once.
    expand_neighbour_threshold: int = DEFAULT_EXPAND_NEIGHBOUR_THRESHOLD
    # Whether the web UI's main menu shows the "Powered by CommunityOverview" link.
    powered_by_link: bool = True
    language_policy: LanguagePolicyConfig = Field(default_factory=LanguagePolicyConfig)
    widget_url: str = ""  # URL template for the graph widget
    expert_agents: List[ExpertAgentConfig] = Field(default_factory=list)
    skills_config: SkillsConfig = Field(default_factory=SkillsConfig)
    capabilities: List[CapabilityConfig] = Field(default_factory=list)
    guides: List[GuideConfig] = Field(default_factory=list)
    theme: Dict[str, str] = Field(default_factory=dict)

    @field_validator("expand_neighbour_threshold", mode="before")
    @classmethod
    def _default_invalid_threshold(cls, v: Any) -> int:
        """Fall back to the default instead of failing the whole config."""
        if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
            return v
        logger.warning(
            "presentation.expand_neighbour_threshold must be a positive integer; "
            "using %d",
            DEFAULT_EXPAND_NEIGHBOUR_THRESHOLD,
        )
        return DEFAULT_EXPAND_NEIGHBOUR_THRESHOLD

    @field_validator("coverage_description", mode="before")
    @classmethod
    def _strip_coverage_description(cls, v: Any) -> str:
        """Ignore a non-string value instead of failing the whole config."""
        if v is None:
            return ""
        if not isinstance(v, str):
            logger.warning("presentation.coverage_description must be a string")
            return ""
        return v.strip()

    @field_validator("theme", mode="before")
    @classmethod
    def _keep_valid_theme_entries(cls, v: Any) -> Dict[str, str]:
        """Drop unknown keys and invalid values instead of failing the config."""
        kept = keep_valid_theme_entries(v)
        warn_low_contrast(kept)
        return kept


class AiAssistantUiConfig(BaseModel):
    """Initial assistant presentation before a browser preference exists."""

    default_collapsed: bool = False


class UiConfig(BaseModel):
    """Open-core browser UI defaults."""

    ai_assistant: AiAssistantUiConfig = Field(default_factory=AiAssistantUiConfig)


class SystemConfig(BaseModel):
    """System-level toggles for built-in node types managed by code."""

    disabled_node_types: List[str] = Field(default_factory=list)


class SchemaFileConfig(BaseModel):
    """Root configuration model for the schema file."""

    node_shapes: Dict[ShapeName, ShapeDefinition] = Field(default_factory=dict)
    schema_: SchemaConfig = Field(alias="schema", default_factory=SchemaConfig)
    presentation: PresentationConfig = Field(default_factory=PresentationConfig)
    ui: UiConfig = Field(default_factory=UiConfig)
    runtime: RuntimeMetadataConfig = Field(default_factory=RuntimeMetadataConfig)
    system: SystemConfig = Field(default_factory=SystemConfig)
    # Config-driven dedicated REST interfaces per node/edge type (open core).
    # Empty by default — only the generic node/edge REST interface is exposed.
    rest_interfaces: List[RestInterfaceConfig] = Field(default_factory=list)
    # Named LLM/model profiles across providers (see docs/PROFILES.md). Empty
    # by default — that is the legacy single-provider mode (LLM_PROVIDER /
    # LLM_MODEL / OPENAI_API_KEY / ANTHROPIC_API_KEY environment variables).
    model_profiles: ModelProfilesConfig = Field(default_factory=ModelProfilesConfig)
    # Built-in agent definitions and managed external connectors Agent nodes
    # may reference (backend/config/agent_modes.py). Empty by default.
    agent_modes: AgentModesConfig = Field(default_factory=AgentModesConfig)

    @model_validator(mode="after")
    def known_shape_references(self):
        for config in self.schema_.node_types.values():
            if config.shape is not None and config.shape not in self.node_shapes:
                raise ValueError("node type references an unknown shape")
        return self

    model_config = ConfigDict(populate_by_name=True)


class SchemaSource(Protocol):
    """Supplies the raw profile config: the object ``schema_config.json`` holds.

    A deployment registers its own with ``set_schema_source`` or
    ``RuntimeExtensions(schema_source=...)``. A source whose content can change
    may also define ``subscribe(on_change)`` and await ``on_change()`` on the
    server's event loop after each change; the server then validates and
    activates the new schema (``backend/service/schema_changes.py``).
    It may define ``modified_at()``, returning when its content last changed
    as an aware datetime or None; the ARD manifest dates the schema skill
    from it after a restart.
    """

    def load(self) -> Dict[str, Any]: ...


class FileSchemaSource:
    """The default source: the profile's ``schema_config.json``."""

    def __init__(self, path: Optional[str] = None):
        self.path = path

    def _path(self) -> str:
        return self.path or resolve_schema_config_path_info(DEFAULT_CONFIG_PATH)["path"]

    def load(self) -> Dict[str, Any]:
        with open(self._path(), "r", encoding="utf-8") as f:
            return json.load(f)

    def modified_at(self) -> Optional[datetime]:
        """The file's modification time; schema and presentation share it."""
        try:
            mtime = os.stat(self._path()).st_mtime
        except OSError:
            return None
        return datetime.fromtimestamp(int(mtime), tz=timezone.utc)


_schema_source: Optional[SchemaSource] = None


def get_schema_source() -> SchemaSource:
    return _schema_source or FileSchemaSource()


def set_schema_source(source: Optional[SchemaSource]) -> None:
    """Register the profile schema source (None restores the file) and reload."""
    global _schema_source
    _schema_source = source
    reset_loader()


class ConfigLoader:
    """
    Singleton configuration loader.

    Loads the schema configuration once and provides access to
    schema and presentation settings.
    """

    _instance: Optional["ConfigLoader"] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._config = None
            cls._instance._config_path = None
        return cls._instance

    def __init__(self):
        if self._config is None:
            self._load_config()

    @classmethod
    def reset_instance(cls):
        """Reset the singleton instance (for testing)."""
        cls._instance = None

    def _get_config_path(self) -> str:
        """Get the configuration file path."""
        return resolve_schema_config_path_info(DEFAULT_CONFIG_PATH)["path"]

    def _load_config(self) -> None:
        """Load and validate the configuration file."""
        self._config_path = self._get_config_path()
        self._dropped_capability_ids = set()
        raw_config = None
        self.shape_diagnostics = []

        try:
            raw_config = get_schema_source().load()
            self._parse(raw_config)
            logger.info(f"Loaded schema configuration from: {self._config_path}")

        except FileNotFoundError:
            logger.warning(
                f"Config file not found at {self._config_path}, using defaults"
            )
            self._config = SchemaFileConfig()

        except json.JSONDecodeError as e:
            logger.warning(f"Invalid JSON in config file: {e}, using defaults")
            self._config = SchemaFileConfig()

        except Exception as e:
            logger.warning(f"Error loading config: {e}, using defaults")
            self._config = SchemaFileConfig()
            self._keep_capabilities_through_fallback(raw_config)

        # Strip system node types that may be defined in the config file (backward compat).
        # System types are now managed entirely in code via SYSTEM_NODE_TYPES.
        self._strip_system_types_from_config()
        self._apply_system_types()
        for kind in ("logo", "favicon"):
            file_name = self._config.presentation.theme.get(kind)
            if file_name and not resolve_asset(self._config_path, file_name):
                logger.warning(
                    "presentation.theme.%s: %r is not a file beside the schema config",
                    kind,
                    file_name,
                )

    def _parse(self, raw_config: Dict[str, Any]) -> None:
        self.shape_diagnostics = sanitize_shapes(raw_config)
        self._sanitize_node_types(raw_config)
        self._sanitize_relationship_types(raw_config)
        self._sanitize_relationship_rules(raw_config)
        self._sanitize_content_checks(raw_config)
        self._sanitize_rest_interfaces(raw_config)
        self._sanitize_agent_modes(raw_config)
        self._dropped_capability_ids = self._sanitize_capabilities(raw_config)
        self._config = SchemaFileConfig(**raw_config)

    @classmethod
    def candidate(cls, raw_config: Any) -> "ConfigLoader":
        """A detached loader built from ``raw_config``; raises when it is invalid.

        Unlike startup, a live change that does not validate is refused rather
        than replaced by defaults, and a malformed entry is not dropped: the
        per-entry clean-up of ``_parse`` is skipped, so it fails validation.
        """
        if not isinstance(raw_config, dict):
            raise ValueError("Profile config must be a JSON object")
        loader = object.__new__(cls)
        loader._config_path = _get_loader().config_path
        loader.shape_diagnostics = []
        loader._dropped_capability_ids = set()
        loader._config = SchemaFileConfig(**deepcopy(raw_config))
        loader._strip_system_types_from_config()
        loader._apply_system_types()
        return loader

    def activate(self, candidate: "ConfigLoader") -> None:
        """Adopt a candidate's state in place, so every holder of the loader follows."""
        self._config = candidate._config
        self._dropped_capability_ids = candidate._dropped_capability_ids
        self.shape_diagnostics = candidate.shape_diagnostics

    @staticmethod
    def _sanitize_node_types(raw_config: Dict[str, Any]) -> None:
        """Drop malformed ``schema.node_types`` entries in place before validation.

        ``SchemaConfig.convert_node_types`` builds each ``NodeTypeConfig`` itself,
        so one wrong-typed field (``"allows_attachments": "ture"``) would fail the
        whole file and revert every declared node *and* relationship type to the
        defaults — and pydantic's error would not even say which type was bad.
        Validating each entry here drops only that type and names it.
        """
        schema = raw_config.get("schema")
        if not isinstance(schema, dict):
            return
        if "node_types" not in schema:
            return
        raw = schema["node_types"]
        if not isinstance(raw, dict):
            logger.warning(
                "schema.node_types must be an object, got %s — ignoring",
                type(raw).__name__,
            )
            schema["node_types"] = {}
            return
        valid: Dict[str, Any] = {}
        for type_name, entry in raw.items():
            try:
                NodeTypeConfig.model_validate(entry)
            except ValidationError as exc:
                if all(err["loc"][:1] == ("conventions",) for err in exc.errors()):
                    # Optional guidance: a bad rule must not drop the type.
                    logger.warning(
                        "Ignoring invalid schema.node_types[%r].conventions: %s",
                        type_name,
                        exc,
                    )
                    valid[type_name] = {
                        k: v for k, v in entry.items() if k != "conventions"
                    }
                    continue
                logger.warning(
                    "Skipping invalid schema.node_types[%r]%s: %s",
                    type_name,
                    (
                        " (system node types are managed by code — remove it "
                        "from your config file)"
                        if type_name in SYSTEM_NODE_TYPES
                        else ""
                    ),
                    exc,
                )
                continue
            valid[type_name] = entry
        schema["node_types"] = valid

    @staticmethod
    def _sanitize_relationship_types(raw_config: Dict[str, Any]) -> None:
        """Drop malformed ``schema.relationship_types`` entries in place.

        Same hazard as ``_sanitize_node_types``: one wrong-typed field or a
        non-object entry would fail ``SchemaFileConfig`` as a unit and revert
        every declared node and relationship type to the defaults.
        """
        schema = raw_config.get("schema")
        if not isinstance(schema, dict):
            return
        if "relationship_types" not in schema:
            return
        raw = schema["relationship_types"]
        if not isinstance(raw, dict):
            logger.warning(
                "schema.relationship_types must be an object, got %s — ignoring",
                type(raw).__name__,
            )
            schema["relationship_types"] = {}
            return
        valid: Dict[str, Any] = {}
        for type_name, entry in raw.items():
            try:
                RelationshipTypeConfig.model_validate(entry)
            except ValidationError as exc:
                fields = sorted(
                    {
                        ".".join(str(p) for p in err["loc"]) or "<entry>"
                        for err in exc.errors()
                    }
                )
                logger.warning(
                    "Skipping invalid schema.relationship_types[%r] (field(s) %s): %s",
                    type_name,
                    ", ".join(fields),
                    exc,
                )
                continue
            valid[type_name] = entry
        schema["relationship_types"] = valid

    @staticmethod
    def _sanitize_relationship_rules(raw_config: Dict[str, Any]) -> None:
        """Drop an unknown ``schema.relationship_rules`` in place, so a typo
        costs the setting and not the whole profile."""
        schema = raw_config.get("schema")
        if not isinstance(schema, dict) or "relationship_rules" not in schema:
            return
        if schema["relationship_rules"] not in RELATIONSHIP_RULES_MODES:
            logger.warning(
                "schema.relationship_rules must be one of %s, got %r — using %r",
                RELATIONSHIP_RULES_MODES,
                schema.pop("relationship_rules"),
                DEFAULT_RELATIONSHIP_RULES,
            )

    @staticmethod
    def _sanitize_content_checks(raw_config: Dict[str, Any]) -> None:
        """Drop unknown or non-boolean ``schema.content_checks`` entries in
        place, so a typo costs the entry and not the whole profile."""
        schema = raw_config.get("schema")
        if not isinstance(schema, dict) or "content_checks" not in schema:
            return
        checks = schema["content_checks"]
        if not isinstance(checks, dict):
            logger.warning("schema.content_checks must be an object — ignoring it")
            del schema["content_checks"]
            return
        for code, enabled in list(checks.items()):
            if code not in CONTENT_CHECKS or not isinstance(enabled, bool):
                logger.warning(
                    "Ignoring schema.content_checks[%r]: use true or false for one of %s",
                    code,
                    tuple(CONTENT_CHECKS),
                )
                del checks[code]

    @staticmethod
    def _sanitize_agent_modes(raw_config: Dict[str, Any]) -> None:
        """Drop malformed ``agent_modes`` entries in place before validation,
        so one bad entry costs only itself, not the whole profile config.
        Agents that referenced a dropped entry read as unavailable."""
        if "agent_modes" not in raw_config:
            return
        raw = raw_config["agent_modes"]
        if not isinstance(raw, dict):
            logger.warning("agent_modes must be an object — ignoring")
            raw_config["agent_modes"] = {}
            return
        section: Dict[str, Any] = {}
        for key, model in (
            ("built_in", BuiltInAgentDefinition),
            ("external_connectors", ExternalConnector),
        ):
            entries = raw.get(key, [])
            if not isinstance(entries, list):
                logger.warning("agent_modes.%s must be a list — ignoring", key)
                entries = []
            valid: List[Dict[str, Any]] = []
            for index, entry in enumerate(entries):
                try:
                    entry_id = model(**entry).id
                except Exception as exc:
                    logger.warning(
                        "Skipping invalid agent_modes.%s[%d]: %s", key, index, exc
                    )
                    continue
                if any(v["id"] == entry_id for v in valid):
                    logger.warning(
                        "Skipping duplicate agent_modes.%s id %r", key, entry_id
                    )
                    continue
                valid.append(entry)
            section[key] = valid
        unknown = set(raw) - set(section)
        if unknown:
            logger.warning("Ignoring unknown agent_modes keys %s", sorted(unknown))
        raw_config["agent_modes"] = section

    @staticmethod
    def _sanitize_rest_interfaces(raw_config: Dict[str, Any]) -> None:
        """Drop malformed ``rest_interfaces`` entries in place before validation.

        ``rest_interfaces`` entries carry strict validators (path/entity). Left in
        the raw document, a single malformed entry would fail the whole
        ``SchemaFileConfig`` construction and trip the loader's global fallback to
        empty defaults — silently reverting every node type, relationship, profile,
        etc. Validating each entry independently here and discarding only the bad
        ones keeps one typo from nuking the entire config, matching the per-entry
        graceful skipping the router already does for missing node_type/edge_type.
        """
        if "rest_interfaces" not in raw_config:
            return
        raw = raw_config["rest_interfaces"]
        if not isinstance(raw, list):
            logger.warning(
                "rest_interfaces must be a list, got %s — ignoring", type(raw).__name__
            )
            raw_config["rest_interfaces"] = []
            return
        valid: List[Dict[str, Any]] = []
        for index, entry in enumerate(raw):
            try:
                RestInterfaceConfig(**entry)
            except Exception as exc:
                logger.warning(
                    "Skipping invalid rest_interfaces[%d] (%r): %s", index, entry, exc
                )
                continue
            valid.append(entry)
        raw_config["rest_interfaces"] = valid

    @staticmethod
    def _sanitize_capabilities(raw_config: Dict[str, Any]) -> set:
        """Drop malformed ``presentation.capabilities`` entries in place.

        Same hazard as ``_sanitize_rest_interfaces``: one bad entry would
        otherwise fail the whole config and revert it to defaults. Returns the
        string ids of dropped entries so a server-default capability the
        deployment tried to override is not reported as enabled regardless.
        """
        presentation = raw_config.get("presentation")
        if not isinstance(presentation, dict):
            return set()
        raw = presentation.get("capabilities")
        if raw is None:
            return set()
        if not isinstance(raw, list):
            logger.warning(
                "presentation.capabilities must be a list, got %s — ignoring",
                type(raw).__name__,
            )
            presentation["capabilities"] = []
            if not isinstance(raw, dict):
                return set()
            # Either a single entry or an id-keyed mapping; both declare ids.
            if isinstance(raw.get("id"), str):
                return {raw["id"]}
            return {key for key in raw if isinstance(key, str)}
        valid: List[Any] = []
        dropped_ids = set()
        for index, entry in enumerate(raw):
            try:
                CapabilityConfig.model_validate(entry)
            except Exception as exc:
                logger.warning(
                    "Skipping invalid presentation.capabilities[%d] (%r): %s",
                    index,
                    entry,
                    exc,
                )
                if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                    dropped_ids.add(entry["id"])
                continue
            valid.append(entry)
        presentation["capabilities"] = valid
        return dropped_ids

    def _keep_capabilities_through_fallback(self, raw_config: Any) -> None:
        """Carry the deployment's capability entries into the default config.

        An unrelated fatal error must not turn a valid override such as
        ``{"id": "animated_layout", "enabled": false}`` back into the enabled
        server default.
        """
        if not isinstance(raw_config, dict):
            return
        self._dropped_capability_ids |= self._sanitize_capabilities(raw_config)
        presentation = raw_config.get("presentation")
        if not isinstance(presentation, dict):
            return
        self._config.presentation.capabilities = [
            CapabilityConfig.model_validate(entry)
            for entry in presentation.get("capabilities") or []
        ]

    def _strip_system_types_from_config(self) -> None:
        """Remove any system node types found in the loaded config (backward compat)."""
        to_remove = set(self._config.schema_.node_types.keys()) & set(
            SYSTEM_NODE_TYPES.keys()
        )
        for name in to_remove:
            del self._config.schema_.node_types[name]
        if to_remove:
            logger.warning(
                "System node types found in schema_config.json and removed "
                "(they are now managed by code — remove them from your config file): %s",
                sorted(to_remove),
            )

    def _apply_system_types(self) -> None:
        """Inject system node types from code, respecting system.disabled_node_types."""
        disabled = set(self._config.system.disabled_node_types)
        unknown = disabled - set(SYSTEM_NODE_TYPES.keys())
        if unknown:
            logger.warning(
                "system.disabled_node_types contains unrecognised names (typo?): %s. "
                "Valid names: %s",
                sorted(unknown),
                sorted(SYSTEM_NODE_TYPES.keys()),
            )
        for type_name, type_config in SYSTEM_NODE_TYPES.items():
            if type_name in disabled:
                logger.info(
                    "System node type '%s' disabled via system.disabled_node_types",
                    type_name,
                )
                continue
            self._config.schema_.node_types[type_name] = NodeTypeConfig(**type_config)

    def reload(self) -> None:
        """Reload the configuration from the schema source."""
        self._config = None
        self._load_config()

    @property
    def config(self) -> SchemaFileConfig:
        """Get the full configuration."""
        return self._config

    @property
    def dropped_capability_ids(self) -> set:
        """Ids of capability entries the config declared but that failed validation."""
        return self._dropped_capability_ids

    @property
    def declared_capabilities(self) -> List[CapabilityConfig]:
        """Capability entries the deployment's config declared and that validated."""
        return self._config.presentation.capabilities

    @property
    def config_path(self) -> str:
        """Get the path to the loaded config file."""
        return self._config_path


# Module-level singleton instance
_loader: Optional[ConfigLoader] = None


def _get_loader() -> ConfigLoader:
    """Get or create the ConfigLoader singleton."""
    global _loader
    if _loader is None:
        _loader = ConfigLoader()
    return _loader


def get_schema() -> Dict[str, Any]:
    """
    Get the schema configuration.

    Returns a dict with:
    - node_types: Dict of node type name -> config
    - relationship_types: Dict of relationship type name -> config
    """
    loader = _get_loader()
    schema = loader.config.schema_

    return {
        "node_shapes": {
            name: shape.model_dump()
            for name, shape in loader.config.node_shapes.items()
        },
        "shape_diagnostics": loader.shape_diagnostics,
        "node_types": {
            name: {
                **({"shape": cfg.shape} if cfg.shape is not None else {}),
                "fields": cfg.fields,
                "sensitive_fields": cfg.sensitive_fields,
                "static": cfg.static,
                "category": cfg.category,
                "description": cfg.description,
                "color": cfg.color,
                "icon": cfg.icon,
                "ui_form": cfg.ui_form,
                "labels": cfg.labels,
                "context_menu": cfg.context_menu,
                "allows_attachments": cfg.allows_attachments,
                **(
                    {"conventions": conventions}
                    if (conventions := cfg.authored_conventions())
                    else {}
                ),
            }
            for name, cfg in schema.node_types.items()
        },
        "relationship_types": {
            name: {
                "description": cfg.description,
                "source_types": cfg.source_types,
                "target_types": cfg.target_types,
            }
            for name, cfg in schema.relationship_types.items()
        },
        "relationship_rules": schema.relationship_rules,
        "content_checks": dict(schema.content_checks),
    }


def relationship_rules_block(schema: Optional[SchemaConfig] = None) -> bool:
    """Whether a write that breaks relationship applicability is refused
    rather than saved with a warning."""
    schema = schema or _get_loader().config.schema_
    return schema.relationship_rules == "block"


def relationship_type_allows_node_types(
    relationship_type: str,
    source_type: str,
    target_type: str,
    source_subtypes: list[str] | None = None,
    target_subtypes: list[str] | None = None,
    schema: Optional[SchemaConfig] = None,
) -> Dict[str, Any]:
    """Validate relationship type applicability for a directed source->target pair.

    Missing source_types/target_types rules are intentionally permissive for
    backward compatibility. A "*" entry on either side also permits any node type.
    Profile rules may name either a concrete node type or one of that node's
    subtypes. ``schema`` checks against a schema other than the active one.
    """
    schema = schema or _get_loader().config.schema_
    config = schema.relationship_types.get(relationship_type)
    if config is None:
        # Unconfigured relationship types are allowed for backward compatibility.
        return {"allowed": True, "message": ""}

    source_rules = list(config.source_types or [])
    target_rules = list(config.target_types or [])

    # If neither source nor target rules are configured, allow any node types.
    if not source_rules and not target_rules:
        return {"allowed": True, "message": ""}

    source_candidates = {source_type, *(source_subtypes or [])}
    target_candidates = {target_type, *(target_subtypes or [])}
    source_allowed = (
        not source_rules
        or "*" in source_rules
        or bool(source_candidates.intersection(source_rules))
    )
    target_allowed = (
        not target_rules
        or "*" in target_rules
        or bool(target_candidates.intersection(target_rules))
    )

    if source_allowed and target_allowed:
        return {"allowed": True, "message": ""}

    parts = []
    if not source_allowed:
        parts.append(
            f"source type '{source_type}' is not allowed"
            f" (allowed: {', '.join(source_rules)})"
        )
    if not target_allowed:
        parts.append(
            f"target type '{target_type}' is not allowed"
            f" (allowed: {', '.join(target_rules)})"
        )
    return {
        "allowed": False,
        "message": (
            f"Relationship type '{relationship_type}' cannot connect "
            f"{source_type} -> {target_type}: " + "; ".join(parts)
        ),
    }


def get_presentation() -> Dict[str, Any]:
    """
    Get the presentation configuration.

    Returns a dict with:
    - title: Application title
    - introduction: Welcome text
    - colors: Dict of node type -> color
    - prompt_prefix: Prefix for LLM system prompt
    - prompt_suffix: Suffix for LLM system prompt
    - coverage_description: What the graph covers well and what it does not
    - default_language: Default language code
    - default_chat_collapsed: Whether the assistant panel starts collapsed
      for a visitor with no stored preference of their own
    - first_run_guide: Whether the web UI offers its first-run guide
    - expand_neighbour_threshold: New neighbours an expand adds without asking
    - powered_by_link: Whether the web UI's main menu links to the project
    - theme: Design-token overrides for the web UI (keys in THEME_COLOR_KEYS)
    - branding: The installation's product name and logotype and favicon URLs
    """
    loader = _get_loader()
    pres = loader.config.presentation

    # Build colors from presentation or fallback to schema
    colors = dict(pres.colors)
    schema = loader.config.schema_
    for name, cfg in schema.node_types.items():
        if name not in colors:
            colors[name] = cfg.color

    return {
        "title": pres.title,
        "introduction": pres.introduction,
        "colors": colors,
        "prompt_prefix": pres.prompt_prefix,
        "prompt_suffix": pres.prompt_suffix,
        "coverage_description": pres.coverage_description,
        "default_language": pres.default_language,
        "default_chat_collapsed": pres.default_chat_collapsed,
        "first_run_guide": pres.first_run_guide,
        "expand_neighbour_threshold": pres.expand_neighbour_threshold,
        "powered_by_link": pres.powered_by_link,
        "language_policy": pres.language_policy.model_dump(),
        "widget_url": pres.widget_url,
        "expert_agents": [agent.model_dump() for agent in pres.expert_agents],
        "capabilities": get_capabilities()["capabilities"],
        "guides": [guide.model_dump() for guide in pres.guides],
        "theme": {k: v for k, v in pres.theme.items() if k in THEME_COLOR_KEYS},
        "branding": get_branding(),
        "ui": loader.config.ui.model_dump(),
    }


# Routes that serve the configured branding files (backend/api_host/system_routes.py).
BRANDING_ASSET_ROUTES = {"logo": "/branding/logo", "favicon": "/branding/favicon"}


def get_branding_asset(kind: str) -> Optional[str]:
    """Path of the configured ``logo`` or ``favicon`` file; None when unset or missing."""
    loader = _get_loader()
    return resolve_asset(loader.config_path, loader.config.presentation.theme.get(kind))


def get_export_file_stem() -> str:
    """``graph-export``, after the configured product name when it has a slug."""
    # Fold accents first so "Örebro" slugs to "orebro", not "rebro".
    folded = "".join(
        c
        for c in unicodedata.normalize("NFKD", get_branding().get("name", ""))
        if not unicodedata.category(c).startswith("M")
    )
    slug = re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")
    return f"{slug}-graph-export" if slug else "graph-export"


def get_branding() -> Dict[str, str]:
    """Product name and branding file URLs the installation sets; unset ones are absent."""
    theme = _get_loader().config.presentation.theme
    branding = {"name": theme["name"]} if "name" in theme else {}
    for kind, route in BRANDING_ASSET_ROUTES.items():
        if get_branding_asset(kind):
            branding[f"{kind}_url"] = route
    return branding


def get_coverage_description() -> str:
    """The operator's note on what the graph covers; empty when unset."""
    return _get_loader().config.presentation.coverage_description


# Capability every deployment reports whether or not its config declares one, so
# an agent can always ask whether this instance's canvas actually tweens an
# `apply_visualization_layout` animation hint instead of snapping to the targets.
# The shipped canvas does, hence the default; a deployment running an older
# frontend says otherwise by declaring the same id in its presentation config:
#
#     {"id": "animated_layout", "name": "Animated layout", "enabled": false}
#
# `name` may be omitted and then defaults to the id. An entry for this id that is
# otherwise invalid is dropped on its own, and the capability is then reported
# disabled rather than falling back to this default.
_ANIMATED_LAYOUT_CAPABILITY = CapabilityConfig(
    id="animated_layout",
    name="Animated layout",
    description=(
        "The canvas tweens an apply_visualization_layout animation hint "
        "(animate/duration_ms/easing) instead of applying the move immediately. "
        "A viewer who asked for reduced motion still snaps to the final "
        "positions — that is a per-viewer client-side decision this flag cannot "
        "report."
    ),
    enabled=True,
)


def get_capabilities() -> Dict[str, Any]:
    """Get the public capability manifest for client discovery.

    Deployment-declared capabilities come first, in config order; a server-known
    default (see ``_ANIMATED_LAYOUT_CAPABILITY``) is appended only when the
    config does not already declare that id, so a deployment always keeps the
    last word on its own capabilities. A default whose id the config declared
    in an entry that failed validation is reported disabled, so a broken
    override never reads as the enabled default.
    """
    loader = _get_loader()
    capabilities = [
        capability.model_dump() for capability in loader.declared_capabilities
    ]
    declared_ids = {capability.get("id") for capability in capabilities}
    if _ANIMATED_LAYOUT_CAPABILITY.id not in declared_ids:
        default = _ANIMATED_LAYOUT_CAPABILITY.model_dump()
        if _ANIMATED_LAYOUT_CAPABILITY.id in loader.dropped_capability_ids:
            default["enabled"] = False
        capabilities.append(default)
    return {"capabilities": capabilities}


def get_declared_capability_count() -> int:
    """Number of capabilities the deployment's config declared, defaults excluded."""
    return len(_get_loader().declared_capabilities)


def _normalize_runtime_mode(runtime_mode: Optional[str]) -> str:
    """Normalize runtime mode to a supported public value."""
    normalized = (runtime_mode or "").strip().lower()
    if normalized in {"standalone", "hosted"}:
        return normalized
    return "standalone"


def _parse_enabled_extensions(raw_value: Optional[str]) -> List[str]:
    """Parse comma-separated extension identifiers from environment input."""
    if not raw_value:
        return []

    extensions: List[str] = []
    for value in raw_value.split(","):
        identifier = value.strip()
        if identifier and identifier not in extensions:
            extensions.append(identifier)
    return extensions


def get_runtime_info() -> Dict[str, Any]:
    """Get the public runtime metadata for deployment introspection."""
    loader = _get_loader()
    runtime = loader.config.runtime

    runtime_mode = _normalize_runtime_mode(runtime.runtime_mode)
    env_runtime_mode = os.getenv("COMMUNITYOVERVIEW_RUNTIME_MODE")
    if env_runtime_mode is not None:
        runtime_mode = _normalize_runtime_mode(env_runtime_mode)

    enabled_extensions = list(runtime.enabled_extensions)
    env_enabled_extensions = os.getenv("COMMUNITYOVERVIEW_ENABLED_EXTENSIONS")
    if env_enabled_extensions is not None:
        enabled_extensions = _parse_enabled_extensions(env_enabled_extensions)

    return {
        "runtime_mode": runtime_mode,
        "enabled_extensions": enabled_extensions,
    }


def get_tenant_context() -> Dict[str, Any]:
    """Get the tenant/deployment context metadata.

    Values are read from environment variables with safe standalone defaults
    when the variables are unset.

    Env vars:
        COMMUNITYOVERVIEW_TENANT_ID   - Unique tenant identifier
        COMMUNITYOVERVIEW_TENANT_NAME - Human-readable tenant name
        COMMUNITYOVERVIEW_ENVIRONMENT - Deployment environment (e.g. local, staging, production)
    """
    return {
        "tenant_id": os.getenv("COMMUNITYOVERVIEW_TENANT_ID", ""),
        "tenant_name": os.getenv("COMMUNITYOVERVIEW_TENANT_NAME", ""),
        "environment": os.getenv("COMMUNITYOVERVIEW_ENVIRONMENT", "local"),
    }


PUBLIC_BASE_URL_ENV = "COMMUNITYOVERVIEW_PUBLIC_BASE_URL"


def get_public_base_url() -> str:
    """Externally reachable base URL used to build shareable links, or "".

    Set per environment/tenant in hosted deployments (scheme + host + optional
    base path). Unset in standalone/local use, in which case link builders
    return ``None`` rather than emitting a guessed or ``localhost`` URL.
    """
    return os.getenv(PUBLIC_BASE_URL_ENV, "").strip()


def build_session_url(session_id: str) -> Optional[str]:
    """Canonical direct link to a visualization session, or ``None``.

    Keeps the established ``?session=<id>`` form the frontend reads and reflects,
    with the server owning the base URL so an assistant never guesses a host
    (see ``docs/MCP_SESSION_LIFECYCLE_CONTRACT.md`` §5). Returns ``None`` when no
    public base URL is configured.
    """
    from urllib.parse import urlencode, urlsplit, urlunsplit

    base = get_public_base_url()
    if not base or not session_id:
        return None
    parts = urlsplit(base)
    # A configured base is an origin and optional path, not an app route.
    # Discard query parameters that could change how the session opens.
    query = {"session": session_id}
    # Preserve any base path; ensure a "/" path when the base is a bare origin so
    # the result is "https://host/?session=<id>" rather than "https://host?...".
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path or "/", urlencode(query), "")
    )


def _get_resolved_config_context() -> Dict[str, Any]:
    """Get internal config resolution details, including resolved filesystem paths."""
    schema_context = resolve_schema_config_path_info(DEFAULT_CONFIG_PATH)
    federation_context = resolve_federation_config_path_info(
        "config/default/federation_config.json"
    )

    return {
        **get_tenant_context(),
        "tenant_config_dir": schema_context["tenant_config_dir"],
        "schema_config_path": schema_context["path"],
        "schema_config_source": schema_context["source"],
        "federation_config_path": federation_context["path"],
        "federation_config_source": federation_context["source"],
    }


def get_config_context() -> Dict[str, Any]:
    """Get the effective public config scope without exposing filesystem paths."""
    resolved_context = _get_resolved_config_context()
    return {
        "tenant_id": resolved_context["tenant_id"],
        "tenant_name": resolved_context["tenant_name"],
        "environment": resolved_context["environment"],
        "tenant_config_dir_configured": bool(resolved_context["tenant_config_dir"]),
        "schema_config_source": resolved_context["schema_config_source"],
        "federation_config_source": resolved_context["federation_config_source"],
    }


def get_request_actor_info() -> Dict[str, Any]:
    """Get the default public request actor context for this deployment."""
    return get_public_request_actor_context()


def get_request_scope_info() -> Dict[str, Any]:
    """Get the default public request scope context for this deployment."""
    return get_public_request_scope_context()


def get_request_graph_selection_info() -> Dict[str, Any]:
    """Get the default public graph/workspace selection summary for this deployment."""
    return get_public_request_graph_selection_context()


def get_rest_interfaces() -> List[RestInterfaceConfig]:
    """Get the configured custom REST interfaces (open core).

    Returns an empty list when none are configured, in which case only the
    generic node/edge REST interface is exposed.
    """
    loader = _get_loader()
    return list(loader.config.rest_interfaces)


def get_node_type_names() -> List[str]:
    """Get list of all node type names."""
    loader = _get_loader()
    return list(loader.config.schema_.node_types.keys())


def get_relationship_type_names() -> List[str]:
    """Get list of all relationship type names."""
    loader = _get_loader()
    return list(loader.config.schema_.relationship_types.keys())


def get_node_color(node_type: str) -> str:
    """Get the color for a specific node type."""
    loader = _get_loader()
    schema = loader.config.schema_
    pres = loader.config.presentation

    # Check presentation colors first
    if node_type in pres.colors:
        return pres.colors[node_type]

    # Fall back to schema-defined color
    if node_type in schema.node_types:
        return schema.node_types[node_type].color

    # Default gray
    return "#9CA3AF"


def get_config_path() -> str:
    """Get the path to the loaded configuration file."""
    loader = _get_loader()
    return loader.config_path


def reload_config() -> None:
    """Reload the configuration from disk."""
    loader = _get_loader()
    loader.reload()


def reset_loader() -> None:
    """Reset the loader (for testing purposes)."""
    global _loader
    _loader = None
    ConfigLoader.reset_instance()


def get_skills_config() -> SkillsConfig:
    """Get the SkillsConfig from the presentation section."""
    loader = _get_loader()
    return loader.config.presentation.skills_config


def get_expert_agent_configs() -> "List[ExpertAgentConfig]":
    """Get the list of ExpertAgentConfig objects from the presentation section."""
    loader = _get_loader()
    return loader.config.presentation.expert_agents


def get_model_profiles() -> List[ModelProfile]:
    """
    Get all configured model profiles (enabled and disabled), in file order.

    An empty list means no model profiles are configured — callers should fall
    back to the legacy single-provider environment configuration.
    """
    loader = _get_loader()
    return list(loader.config.model_profiles.profiles)


def get_agent_modes_config() -> AgentModesConfig:
    """Get the built-in agent definitions and external connectors.

    The catalog is the loaded config's: read at startup, and replaced only
    when the schema change coordinator (``backend/service/schema_changes.py``)
    accepts a change. A schema file edited in place is never read here, so a
    change the coordinator has not judged, or refused, is never adopted.
    """
    return _get_loader().config.agent_modes


def get_model_profile_selection_enabled() -> bool:
    """Whether the chat UI may select a model profile other than the default."""
    loader = _get_loader()
    return loader.config.model_profiles.selection_enabled


def get_model_profiles_public() -> Dict[str, Any]:
    """
    Get the public (non-secret) view of model profile configuration.

    Only enabled profiles are exposed — disabled profiles are an
    implementation/config detail, not a user-facing choice. credential_ref,
    endpoint and options are omitted; they are server-side resolution details,
    not needed by clients.
    """
    from backend.config.model_profiles import get_default_profile, get_enabled_profiles

    loader = _get_loader()
    profiles = loader.config.model_profiles.profiles
    default_profile = get_default_profile(profiles)

    return {
        "selection_enabled": loader.config.model_profiles.selection_enabled,
        "default_profile_id": default_profile.id if default_profile else None,
        "profiles": [
            {
                "id": p.id,
                "name": p.name,
                "provider": p.provider,
                "model": p.model,
                "default": p.default,
            }
            for p in get_enabled_profiles(profiles)
        ],
    }
