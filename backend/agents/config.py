"""
Configuration models for the agent runtime.

Defines settings for agents, MCP integrations, and global agent system configuration.
"""

import os
import json
import logging
import tempfile
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional, TYPE_CHECKING
from enum import Enum

from backend.config import agent_modes
from backend.core import system_node_rules
from backend.config.model_profiles import (
    ModelProfile,
    ProfileResolution,
    resolve_profile_reference,
)
from backend.runtime.attachment_access import agent_attachment_access
from backend.agents.run_history_retention import RetentionPolicy
from backend.agents.secrets import (
    SECRET_REF_PREFIX,
    is_secret_ref,
    resolve_secret_mapping,
)

if TYPE_CHECKING:
    from backend.agents.secrets import SecretProvider

logger = logging.getLogger(__name__)

_WEEKDAY_NAMES: Dict[str, int] = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}
_WEEKDAY_DISPLAY = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
]


@dataclass
class AgentSchedule:
    """
    Single time-based trigger for an agent.

    day_of_week: 0=Monday … 6=Sunday
    hour/minute: local time in the given timezone
    """

    day_of_week: int
    hour: int
    minute: int
    timezone: str = "UTC"

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Optional["AgentSchedule"]:
        """
        Parse schedule from a metadata dict.  Returns None when data is missing
        or contains invalid values — callers should treat None as "no schedule".

        Accepted formats::

            # integer weekday (0=Mon)
            {"day_of_week": 1, "time": "14:00", "timezone": "Europe/Stockholm"}

            # weekday name
            {"day_of_week": "tuesday", "hour": 14, "minute": 0}
        """
        if not data:
            return None

        raw_day = data.get("day_of_week")
        if raw_day is None:
            return None
        if isinstance(raw_day, str):
            day = _WEEKDAY_NAMES.get(raw_day.lower())
            if day is None:
                return None
        elif isinstance(raw_day, int):
            day = raw_day
        else:
            return None

        if not 0 <= day <= 6:
            return None

        raw_time = data.get("time")
        if raw_time and isinstance(raw_time, str):
            try:
                parts = raw_time.split(":")
                hour = int(parts[0])
                minute = int(parts[1]) if len(parts) > 1 else 0
            except (ValueError, IndexError):
                return None
        else:
            try:
                hour = int(data.get("hour", 0))
                minute = int(data.get("minute", 0))
            except (TypeError, ValueError):
                return None

        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return None

        tz_str = str(data.get("timezone", "UTC"))
        try:
            from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

            ZoneInfo(tz_str)
        except (ZoneInfoNotFoundError, KeyError):
            return None

        return cls(day_of_week=day, hour=hour, minute=minute, timezone=tz_str)

    @property
    def day_name(self) -> str:
        return _WEEKDAY_DISPLAY[self.day_of_week]

    def to_cron(self) -> str:
        """
        Return a standard 5-field cron expression for this schedule.

        Cron day-of-week convention: 0=Sunday, 1=Monday … 6=Saturday.
        Python weekday convention:   0=Monday … 6=Sunday.
        Conversion: cron_dow = (python_dow + 1) % 7
        """
        cron_dow = (self.day_of_week + 1) % 7
        return f"{self.minute} {self.hour} * * {cron_dow}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "day_of_week": self.day_of_week,
            "day_name": self.day_name,
            "hour": self.hour,
            "minute": self.minute,
            "timezone": self.timezone,
            "cron": self.to_cron(),
        }


#: Placeholder substituted for literal ``env`` values in serialized output so a
#: user-supplied inline secret is never exposed through API responses or logs.
#: ``secret://<name>`` references are safe (they name a secret, not its value) and
#: pass through unredacted.
REDACTED_ENV_VALUE = "***"

AGENTS_WORKSPACE_ENV_VAR = "AGENTS_WORKSPACE_DIR"


def agent_workspace_dir() -> str:
    """Root directory the agent's filesystem tools are confined to.

    The built-in FS executor and the filesystem MCP server must be handed the
    same root or they operate on different trees, so it is decided here only.

    The default is a private per-user directory rather than a fixed path in the
    shared system temp directory: a predictable path there can be pre-created by
    any other local user - as a directory they own, or as a symlink - and
    whoever wins that race chooses where the agent reads and writes. Set
    AGENTS_WORKSPACE_DIR to place the workspace somewhere explicit; a location
    other local users can write to re-opens that race, which is why the FS
    executor additionally refuses a root it does not own (see
    MCPLoader._execute_fs_tool).

    The return value is always absolute. `expanduser` yields no usable home
    under a uid with neither HOME nor a passwd entry - a hardened container run
    as an arbitrary uid - where it returns the literal "~"; joining onto that
    would hand back a cwd-relative path and scatter the workspace wherever the
    process happens to be. Such a deployment falls back to a per-uid directory
    under the system temp dir, computed rather than written as a literal.
    """
    configured = os.environ.get(AGENTS_WORKSPACE_ENV_VAR)
    if configured:
        return os.path.abspath(os.path.expanduser(configured))

    home = os.path.expanduser("~")
    if os.path.isabs(home) and home != os.sep:
        return os.path.join(home, ".communityoverview", "agent-workspace")

    return os.path.join(
        tempfile.gettempdir(), f"communityoverview-agent-workspace-{_euid_tag()}"
    )


#: Official filesystem MCP server, pinned so `npx -y` cannot pull a different
#: release on each start. It takes its allowed directories as trailing arguments.
FS_SERVER_PACKAGE = "@modelcontextprotocol/server-filesystem@2.4.3"


def fs_server_command() -> List[str]:
    """The only command the FS integration may run: the pinned server on the workspace."""
    return ["npx", "-y", FS_SERVER_PACKAGE, agent_workspace_dir()]


def fs_integration_refusal(integration: "MCPIntegration") -> Optional[str]:
    """Why an FS stdio integration cannot be run as configured, or None.

    The filesystem server's confinement holds only for the pinned package
    rooted at agent_workspace_dir(), so MCP_INTEGRATIONS may neither swap the
    executable, package or arguments nor add a root (relative ones included,
    since the server resolves them against its own working directory). Its
    `env` is refused too: variables such as NODE_OPTIONS or npm_config_registry
    would let configuration inject code or replace the package.
    """
    if integration.id != "FS" or integration.transport != MCPTransport.STDIO:
        return None
    command = integration.command or []
    expected = fs_server_command()
    if len(command) != len(expected) or command[:-1] != expected[:-1]:
        return f"its command must be {' '.join(expected[:-1])} <agent workspace>"
    if os.path.abspath(os.path.expanduser(command[-1])) != expected[-1]:
        return "its root is not the agent workspace directory"
    if integration.env:
        return "it sets environment variables, which can change what the server runs"
    return None


def _euid_tag() -> str:
    """A per-user component for the no-home fallback path."""
    getuid = getattr(os, "geteuid", None)
    return str(getuid()) if getuid is not None else "nouid"


class MCPTransport(str, Enum):
    """Transport type for MCP server connections."""

    HTTP = "http"  # HTTP/SSE transport
    STDIO = "stdio"  # stdio transport (subprocess)
    BUILTIN = "builtin"  # served in-process by MCPLoader; nothing is spawned


@dataclass
class MCPIntegration:
    """
    Configuration for a single MCP server integration.

    Attributes:
        id: Unique identifier used as namespace prefix (e.g., "GRAPH", "WEB")
        name: Human-readable name
        description: Description of what this integration provides
        transport: How to connect (http, stdio or builtin)
        url: URL for HTTP transport (e.g., "http://localhost:8000/mcp/sse")
        command: Command for stdio transport (e.g., ["npx", "-y", "some-mcp-server"])
        env: Environment variables to pass to stdio subprocess
        enabled: Whether this integration is active
    """

    id: str
    name: str
    description: str = ""
    transport: MCPTransport = MCPTransport.HTTP
    url: Optional[str] = None
    command: Optional[List[str]] = None
    env: Dict[str, str] = field(default_factory=dict)
    enabled: bool = True

    def resolved_env(
        self, provider: "SecretProvider", *, required: bool = True
    ) -> Dict[str, str]:
        """
        Return this integration's subprocess ``env`` with secret references
        resolved through ``provider``.

        Values may be plain literals or ``secret://<name>`` references; literals
        pass through untouched and references are looked up via the provider just
        before the environment is handed to a stdio tool subprocess. Resolving an
        optional reference that is absent (``required=False``) drops that key
        rather than passing ``None`` into the environment.
        """
        resolved = resolve_secret_mapping(self.env, provider, required=required)
        return {k: v for k, v in resolved.items() if v is not None}

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "transport": self.transport.value,
            # Connection details are operator-supplied and can carry credentials,
            # internal hosts or service-account paths. HTTP clients need neither
            # `url` nor `command`; the loader reads these attributes directly.
            # Redact literal env values so an inline secret is never serialized;
            # secret://<name> references name a secret rather than holding its
            # value, so they are safe to expose.
            "env": {
                k: (v if is_secret_ref(v) else REDACTED_ENV_VALUE)
                for k, v in self.env.items()
            },
            "enabled": self.enabled,
        }


@dataclass
class AgentPrompts:
    """Prompts configuration for an agent."""

    task_prompt: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AgentPrompts":
        return cls(
            task_prompt=data.get("task_prompt", ""),
        )


@dataclass
class AgentConfig:
    """
    Configuration for a single agent instance.

    Parsed from Agent node metadata in the graph.
    """

    agent_id: str
    name: str
    enabled: bool = True
    subscription_id: Optional[str] = None
    mcp_integration_ids: List[str] = field(default_factory=list)
    prompts: AgentPrompts = field(default_factory=AgentPrompts)
    tool_allowlist: Optional[List[str]] = None
    attachment_access: str = "none"
    # Governance: observe | assist | propose | act_after_approval. Unset falls
    # back to the governed default (act_after_approval) — mutating actions
    # require human approval.
    autonomy_level: str = "act_after_approval"
    # free | follow_conventions | strict: prompt guidance only. Unset adds none.
    stringency: Optional[str] = None
    # Skills: URLs to SKILL.md files or GitHub repos (loaded at runtime)
    skills_urls: List[str] = field(default_factory=list)
    # Skill node IDs in the graph (linked via USES_SKILL edges)
    skill_node_ids: List[str] = field(default_factory=list)
    schedule: Optional[AgentSchedule] = None
    # Explicit model profile id (see backend/config/model_profiles.py). When
    # None, the agent inherits the application default profile — or, when no
    # profiles are configured at all, the legacy AgentsSettings LLM fields.
    model_profile_id: Optional[str] = None
    # manual | built_in | external (backend/config/agent_modes.py); kept as
    # stored, so an invalid value fails closed in runs_in_core.
    agent_mode: Any = agent_modes.DEFAULT_AGENT_MODE
    built_in_id: Optional[str] = None
    external: Optional[Dict[str, Any]] = None
    # Why the node's metadata fails the rules every write path applies; such
    # an agent (stored before them, or imported) never runs.
    metadata_error: Optional[str] = None

    @property
    def runs_in_core(self) -> bool:
        """Whether the core may start a worker for this agent's mode."""
        if self.metadata_error is not None:
            return False
        return agent_modes.runs_in_core(self.mode_metadata())

    def mode_metadata(self) -> Dict[str, Any]:
        """The mode keys of the node metadata this config was read from."""
        metadata: Dict[str, Any] = {"agent_mode": self.agent_mode}
        if self.built_in_id is not None:
            metadata["built_in_id"] = self.built_in_id
        if self.external is not None:
            metadata["external"] = self.external
        return metadata

    @classmethod
    def from_node(cls, node: Any) -> "AgentConfig":
        """
        Create AgentConfig from an Agent node.

        Args:
            node: A Node object with type="Agent"

        Returns:
            AgentConfig instance
        """
        metadata = node.metadata or {}
        metadata_error = system_node_rules.metadata_error("Agent", metadata)
        if metadata_error is not None:
            logger.warning("Agent %s will not run: %s", node.id, metadata_error)
            return cls(agent_id=node.id, name=node.name, metadata_error=metadata_error)

        prompts_data = metadata.get("prompts", {})
        if isinstance(prompts_data, str):
            # Support legacy format where prompts is just the task_prompt string
            prompts_data = {"task_prompt": prompts_data}

        return cls(
            agent_id=node.id,
            name=node.name,
            enabled=metadata.get("enabled", True),
            subscription_id=metadata.get("subscription_id"),
            mcp_integration_ids=metadata.get("mcp_integration_ids", []),
            prompts=AgentPrompts.from_dict(prompts_data),
            tool_allowlist=metadata.get("tool_allowlist"),
            attachment_access=agent_attachment_access(
                metadata.get("attachment_access", "none"), agent_id=node.id
            ),
            autonomy_level=metadata.get("autonomy_level") or "act_after_approval",
            stringency=metadata.get("stringency"),
            skills_urls=metadata.get("skills_urls", []),
            skill_node_ids=metadata.get("skill_node_ids", []),
            schedule=AgentSchedule.from_dict(metadata.get("schedule") or {}),
            model_profile_id=metadata.get("model_profile_id"),
            agent_mode=agent_modes.mode_of(metadata),
            built_in_id=metadata.get("built_in_id"),
            external=metadata.get("external"),
        )

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "agent_id": self.agent_id,
            "name": self.name,
            "enabled": self.enabled,
            "subscription_id": self.subscription_id,
            "mcp_integration_ids": self.mcp_integration_ids,
            "prompts": {"task_prompt": self.prompts.task_prompt},
            "tool_allowlist": self.tool_allowlist,
            "attachment_access": self.attachment_access,
            "autonomy_level": self.autonomy_level,
            "stringency": self.stringency,
            "skills_urls": self.skills_urls,
            "skill_node_ids": self.skill_node_ids,
            "schedule": self.schedule.to_dict() if self.schedule else None,
            "model_profile_id": self.model_profile_id,
            "agent_mode": self.agent_mode,
            "built_in_id": self.built_in_id,
            "external": self.external,
        }


@dataclass
class AgentsSettings:
    """
    Global settings for the agent runtime system.

    Loaded from environment variables and/or config file.
    """

    enabled: bool = False
    # scheduler_enabled: run the in-process time-based scheduler.
    # Keep False (default) when the deployment platform can scale to zero —
    # use POST /agents/{id}/trigger from an external scheduler (e.g. GCP Cloud
    # Scheduler) instead.
    scheduler_enabled: bool = False
    llm_provider: str = "openai"  # "openai" or "anthropic"
    llm_model: Optional[str] = None  # If None, uses provider default
    openai_api_key: Optional[str] = None
    anthropic_api_key: Optional[str] = None
    mcp_integrations: List[MCPIntegration] = field(default_factory=list)
    max_agent_turns: int = 10  # Max LLM turns per event processing
    event_timeout: float = 60.0  # Timeout for processing a single event
    # Durable AgentRun history: path to the SQLite file the run-history store
    # writes to. When unset, run history is kept in a volatile in-memory store
    # (lost on restart) so standalone/dev runs need no file.
    run_history_db: Optional[str] = None
    # Retention for run history (see run_history_retention.py). The default
    # keeps history forever and never sweeps.
    run_history_retention: RetentionPolicy = field(default_factory=RetentionPolicy)
    # Durable agent proposals (governance): path to the SQLite file the proposal
    # store writes to. When unset, proposals live in a volatile in-memory store.
    governance_db: Optional[str] = None
    # Named model profiles (see backend/config/model_profiles.py). Empty by
    # default — that is the legacy single-provider mode using the fields
    # above (llm_provider / llm_model / openai_api_key / anthropic_api_key).
    model_profiles: List[ModelProfile] = field(default_factory=list)

    def resolve_model_profile(self, profile_id: Optional[str]) -> ProfileResolution:
        """Resolve an agent's (optional) explicit model_profile_id against configured profiles."""
        return resolve_profile_reference(self.model_profiles, profile_id)

    @classmethod
    def from_env(cls) -> "AgentsSettings":
        """
        Load settings from environment variables.

        Environment variables:
            AGENTS_ENABLED: "true" or "false" (default: false)
            AGENTS_SCHEDULER_ENABLED: "true" or "false" (default: false).
                Keep false on scale-to-zero deployments; use the external
                POST /agents/{id}/trigger endpoint instead.
            LLM_PROVIDER: "openai" or "anthropic" (default: openai)
            LLM_MODEL: Model name (optional, uses provider default)
            OPENAI_API_KEY: OpenAI API key
            ANTHROPIC_API_KEY: Anthropic API key
            MCP_INTEGRATIONS: JSON array of integration configs (optional)
            AGENTS_MAX_TURNS: Max LLM turns per event (default: 10)
            AGENTS_EVENT_TIMEOUT: Event processing timeout in seconds (default: 60)
            AGENTS_RUN_HISTORY_DB: Path to the SQLite file for durable AgentRun
                history (optional; in-memory/volatile when unset)
            AGENTS_RUN_HISTORY_RETENTION_DAYS, AGENTS_RUN_HISTORY_REDACT_AFTER_DAYS,
            AGENTS_RUN_HISTORY_EXPORT_MAX_DAYS, AGENTS_RUN_HISTORY_SWEEP_INTERVAL_HOURS:
                Run-history retention (optional; history is kept forever when
                unset). An invalid value raises ValueError.
            AGENTS_GOVERNANCE_DB: Path to the SQLite file for durable agent
                proposals (optional; in-memory/volatile when unset)
        """
        # Parse enabled flag
        enabled_str = os.environ.get("AGENTS_ENABLED", "false").lower()
        enabled = enabled_str in ("true", "1", "yes")

        scheduler_enabled_str = os.environ.get(
            "AGENTS_SCHEDULER_ENABLED", "false"
        ).lower()
        scheduler_enabled = scheduler_enabled_str in ("true", "1", "yes")

        # Get LLM settings (share with chat service)
        llm_provider = os.environ.get("LLM_PROVIDER", "openai").lower()
        llm_model = os.environ.get("LLM_MODEL") or os.environ.get("OPENAI_MODEL")

        # Get API keys
        openai_api_key = os.environ.get("OPENAI_API_KEY")
        anthropic_api_key = os.environ.get("ANTHROPIC_API_KEY")

        # Parse MCP integrations from JSON
        mcp_integrations = []
        mcp_json = os.environ.get("MCP_INTEGRATIONS")
        if mcp_json:
            try:
                integrations_data = json.loads(mcp_json)
                for item in integrations_data:
                    integration = MCPIntegration(
                        id=item["id"],
                        name=item.get("name", item["id"]),
                        description=item.get("description", ""),
                        transport=MCPTransport(item.get("transport", "http")),
                        url=item.get("url"),
                        command=item.get("command"),
                        env=item.get("env", {}),
                        enabled=item.get("enabled", True),
                    )
                    refusal = fs_integration_refusal(integration)
                    if refusal:
                        # Kept but disabled; MCPLoader.unavailable_integrations
                        # recomputes the reason so the agent is told why.
                        logger.warning("MCP_INTEGRATIONS: FS disabled: %s", refusal)
                        integration.enabled = False
                    mcp_integrations.append(integration)
            except (json.JSONDecodeError, KeyError) as e:
                logger.warning(f"Failed to parse MCP_INTEGRATIONS: {e}")

        # Add default integrations if none configured
        if not mcp_integrations:
            mcp_integrations = cls._get_default_integrations()

        # Model profiles live in schema_config.json, not environment variables.
        # Import lazily to avoid a module import cycle at startup.
        try:
            from backend.config import config_loader

            model_profiles = config_loader.get_model_profiles()
        except Exception as exc:
            logger.warning(f"Failed to load model profiles for agents: {exc}")
            model_profiles = []

        return cls(
            enabled=enabled,
            scheduler_enabled=scheduler_enabled,
            llm_provider=llm_provider,
            llm_model=llm_model,
            openai_api_key=openai_api_key,
            anthropic_api_key=anthropic_api_key,
            mcp_integrations=mcp_integrations,
            max_agent_turns=int(os.environ.get("AGENTS_MAX_TURNS", "10")),
            event_timeout=float(os.environ.get("AGENTS_EVENT_TIMEOUT", "60")),
            model_profiles=model_profiles,
            run_history_db=os.environ.get("AGENTS_RUN_HISTORY_DB") or None,
            run_history_retention=RetentionPolicy.from_env(),
            governance_db=os.environ.get("AGENTS_GOVERNANCE_DB") or None,
        )

    @staticmethod
    def _get_default_integrations() -> List[MCPIntegration]:
        """
        Get default MCP integrations for development.

        These are the built-in and common MCP servers.
        """
        integrations = []

        # GRAPH: Internal graph MCP (always available via local endpoint)
        port = os.environ.get("PORT", "8000")
        integrations.append(
            MCPIntegration(
                id="GRAPH",
                name="Graph API",
                description="Read and write to the knowledge graph",
                transport=MCPTransport.HTTP,
                url=f"http://localhost:{port}/mcp/sse",
                enabled=True,
            )
        )

        # WEB: built-in fetch executor (MCPLoader._execute_fetch_tool)
        integrations.append(
            MCPIntegration(
                id="WEB",
                name="Web Fetch",
                description="Fetch and convert web content",
                transport=MCPTransport.BUILTIN,
                enabled=True,
            )
        )

        # FS: Filesystem MCP server
        integrations.append(
            MCPIntegration(
                id="FS",
                name="Filesystem",
                description="Read and write files",
                transport=MCPTransport.STDIO,
                command=fs_server_command(),
                enabled=True,
            )
        )

        # SEARCH: built-in Brave Search executor (only if the API key is
        # configured). The env holds a secret *reference*, not the value, so no
        # secret is inlined into config (see backend/agents/secrets/).
        if os.environ.get("BRAVE_API_KEY"):
            integrations.append(
                MCPIntegration(
                    id="SEARCH",
                    name="Brave Search",
                    description="Search the web using Brave Search",
                    transport=MCPTransport.BUILTIN,
                    env={"BRAVE_API_KEY": f"{SECRET_REF_PREFIX}BRAVE_API_KEY"},
                    enabled=True,
                )
            )

        return integrations

    def get_integration(self, integration_id: str) -> Optional[MCPIntegration]:
        """Get an MCP integration by ID."""
        for integration in self.mcp_integrations:
            if integration.id == integration_id:
                return integration
        return None

    def get_enabled_integrations(self) -> List[MCPIntegration]:
        """Get all enabled MCP integrations."""
        return [i for i in self.mcp_integrations if i.enabled]

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for API responses (excludes secrets)."""
        return {
            "enabled": self.enabled,
            "scheduler_enabled": self.scheduler_enabled,
            "llm_provider": self.llm_provider,
            "llm_model": self.llm_model,
            "max_agent_turns": self.max_agent_turns,
            "event_timeout": self.event_timeout,
            "mcp_integrations": [i.to_dict() for i in self.mcp_integrations],
        }
