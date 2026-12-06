"""
Agent node modes: the ``metadata.agent_mode`` contract for Agent nodes.

An Agent node is one of three modes (docs/EVENT_SUBSCRIPTIONS.md, "Agent
modes"):

- ``manual``: configured by hand in the graph (task prompt, integrations) and
  run by the core's in-process runtime. A node without ``agent_mode`` - every
  Agent written before the field existed - reads as ``manual``.
- ``built_in``: names a built-in agent definition from the profile
  configuration (``agent_modes.built_in`` in ``schema_config.json``) by
  ``metadata.built_in_id``; the core runs it with the definition's prompt and
  integrations.
- ``external``: runs outside the core. ``metadata.external`` holds only a
  managed ``connector_id`` from configuration and a ``secret_ref``
  (``secret://<connector-id>/<name>``) identifying the credential; graph data never holds a
  credential. The core starts no worker for it.

The graph keeps the reference when a definition or connector leaves the
configuration: the agent then reads as ``unavailable`` with a stable error
code, and the core stops running it, rather than rewriting the node.
"""

import re
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

AGENT_NODE_TYPE = "Agent"

MODE_MANUAL = "manual"
MODE_BUILT_IN = "built_in"
MODE_EXTERNAL = "external"
AGENT_MODES = (MODE_MANUAL, MODE_BUILT_IN, MODE_EXTERNAL)
DEFAULT_AGENT_MODE = MODE_MANUAL

AVAILABLE = "available"
DISABLED = "disabled"
UNAVAILABLE = "unavailable"

RUNTIME_CORE = "core"
RUNTIME_EXTERNAL = "external"

# Stable error codes a client may branch on (availability ``error.code``).
ERR_INVALID_MODE = "invalid_agent_mode"
ERR_BUILT_IN_MISSING_ID = "built_in_id_missing"
ERR_BUILT_IN_NOT_FOUND = "built_in_not_found"
ERR_BUILT_IN_DISABLED = "built_in_disabled"
ERR_EXTERNAL_INVALID = "external_config_invalid"
ERR_CONNECTOR_NOT_FOUND = "connector_not_found"
ERR_CONNECTOR_DISABLED = "connector_disabled"
ERR_EXTERNAL_RUNTIME = "external_runtime"

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
_CAPABILITY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,63}$")
# An external agent's secret reference is allowlisted, not screened for
# credential shapes: ``secret://<connector-id>/<name>``, the connector segment
# equal to ``external.connector_id``. Each segment is one to six ``-``-joined
# words, a word one to twelve lowercase letters then at most two digits. The
# name may not open with a token-format prefix (``sk-``, ``glpat-``, ``xoxb-``
# ...). No credential format (mixed case, ``_``, ``.``, long or mixed
# letter-digit runs, a known prefix) fits, so the value itself can never be
# stored.
_SECRET_WORD = r"[a-z]{1,12}[0-9]{0,2}"
_SECRET_SEGMENT = rf"{_SECRET_WORD}(?:-{_SECRET_WORD}){{0,5}}"
_TOKEN_PREFIX = r"(?:sk|pk|rk|glpat|gldt|glrt|glptt|xox[a-z])-"
_SECRET_REF_RE = re.compile(
    rf"secret://({_SECRET_SEGMENT})/(?!{_TOKEN_PREFIX})({_SECRET_SEGMENT})"
)
_EXTERNAL_KEYS = frozenset({"connector_id", "secret_ref"})


class _CatalogEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    description: str = ""
    capabilities: List[str] = Field(default_factory=list)
    enabled: bool = True

    @field_validator("id")
    @classmethod
    def _valid_id(cls, v: str) -> str:
        if not _ID_RE.match(v):
            raise ValueError(f"invalid id {v!r}")
        return v

    @field_validator("name")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v

    @field_validator("capabilities")
    @classmethod
    def _valid_capabilities(cls, v: List[str]) -> List[str]:
        for capability in v:
            if not _CAPABILITY_RE.match(capability):
                raise ValueError(f"invalid capability {capability!r}")
        return list(dict.fromkeys(v))

    def public(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "capabilities": list(self.capabilities),
        }


class BuiltInAgentDefinition(_CatalogEntry):
    """An operator-curated agent the core runs; nodes reference it by id."""

    task_prompt: str
    mcp_integration_ids: List[str] = Field(default_factory=lambda: ["GRAPH"])

    @field_validator("task_prompt")
    @classmethod
    def _prompt_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v


class ExternalConnector(_CatalogEntry):
    """A managed connector an external agent runs through. It names the
    connector only; how a hosted layer binds it to a runtime is not part of
    the core, and nothing here may hold a credential."""


class AgentModesConfig(BaseModel):
    """The ``agent_modes`` section of ``schema_config.json``."""

    model_config = ConfigDict(extra="forbid")

    built_in: List[BuiltInAgentDefinition] = Field(default_factory=list)
    external_connectors: List[ExternalConnector] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self):
        for entries in (self.built_in, self.external_connectors):
            ids = [e.id for e in entries]
            if len(ids) != len(set(ids)):
                raise ValueError("agent_modes ids must be unique per list")
        return self

    def built_in_definition(self, built_in_id: Any) -> Optional[BuiltInAgentDefinition]:
        return next((d for d in self.built_in if d.id == built_in_id), None)

    def connector(self, connector_id: Any) -> Optional[ExternalConnector]:
        return next((c for c in self.external_connectors if c.id == connector_id), None)

    def public(self) -> Dict[str, Any]:
        """The choices a client may offer: enabled entries, no prompts."""
        return {
            "modes": list(AGENT_MODES),
            "default_mode": DEFAULT_AGENT_MODE,
            "built_in": [d.public() for d in self.built_in if d.enabled],
            "external_connectors": [
                c.public() for c in self.external_connectors if c.enabled
            ],
        }


class AgentModeError(ValueError):
    """An Agent write or run refused for its mode configuration."""

    def __init__(self, code: str, message: str):
        # The code leads the text, so run history (which keeps text only)
        # still carries it.
        super().__init__(f"{code}: {message}")
        self.code = code


def current_config() -> AgentModesConfig:
    """The active profile's catalog; read per call so a live schema change
    that removes an entry takes effect without a restart."""
    from backend.config import config_loader

    return config_loader.get_agent_modes_config()


def _field(node: Any, name: str) -> Any:
    return node.get(name) if isinstance(node, dict) else getattr(node, name, None)


def _is_agent(node: Any) -> bool:
    if node is None:
        return False
    node_type = _field(node, "type")
    return getattr(node_type, "value", node_type) == AGENT_NODE_TYPE


def _metadata(node: Any) -> Dict[str, Any]:
    metadata = _field(node, "metadata") if node is not None else None
    return metadata if isinstance(metadata, dict) else {}


def mode_of(metadata: Dict[str, Any]) -> Any:
    """The stored mode; absent means ``manual``. An invalid value is returned
    as is so callers fail closed on it."""
    return metadata.get("agent_mode", DEFAULT_AGENT_MODE)


def set_default_mode(node: Any) -> None:
    """Store ``agent_mode: manual`` on a new Agent node that names no mode,
    so it persists the mode it is validated and run as."""
    if not _is_agent(node):
        return
    metadata = _field(node, "metadata")
    if isinstance(metadata, dict):
        metadata.setdefault("agent_mode", DEFAULT_AGENT_MODE)


def _external_shape_error(external: Any) -> Optional[str]:
    if not isinstance(external, dict):
        return "external must be an object with connector_id and secret_ref"
    extra = set(external) - _EXTERNAL_KEYS
    if extra:
        # Anything beyond the two references could carry a credential.
        return f"external accepts only connector_id and secret_ref, not {sorted(extra)}"
    connector_id = external.get("connector_id")
    if not isinstance(connector_id, str) or not _ID_RE.match(connector_id):
        return "external.connector_id must be a connector id"
    secret_ref = external.get("secret_ref")
    match = isinstance(secret_ref, str) and _SECRET_REF_RE.fullmatch(secret_ref)
    if not match or match.group(1) != connector_id:
        return (
            "external.secret_ref must be secret://<connector-id>/<name> "
            "for this connector"
        )
    return None


def is_secret_ref(value: Any) -> bool:
    """Whether ``value`` has the ``secret://<connector-id>/<name>`` grammar
    (the connector match is judged with the rest of ``external``)."""
    return isinstance(value, str) and _SECRET_REF_RE.fullmatch(value) is not None


def check_write(before: Any, after: Any, config: Optional[AgentModesConfig] = None):
    """Raise AgentModeError when a write leaving ``after`` (a Node or its dict;
    None for a delete) sets an invalid mode configuration.

    Only what the write changes is judged, so an agent whose definition or
    connector has since left the configuration can still be edited, disabled
    or switched to another mode.
    """
    if not _is_agent(after):
        return
    old = _metadata(before) if _is_agent(before) else None
    new = _metadata(after)

    def changed(*keys: str) -> bool:
        return old is None or any(old.get(k) != new.get(k) for k in keys)

    # A stored mode is never dropped by a metadata replacement or deletion:
    # the node would read as manual while storage keeps no mode.
    if old is not None and "agent_mode" in old and "agent_mode" not in new:
        raise AgentModeError(
            ERR_INVALID_MODE, "agent_mode cannot be removed; set a mode instead"
        )
    # A changed external block is judged in every mode, an invalid one
    # included: it must never carry more than references, even while unused.
    # None clears it.
    if new.get("external") is not None and changed("external"):
        error = _external_shape_error(new.get("external"))
        if error:
            raise AgentModeError(ERR_EXTERNAL_INVALID, error)
    mode = mode_of(new)
    if mode not in AGENT_MODES:
        if changed("agent_mode"):
            raise AgentModeError(
                ERR_INVALID_MODE, f"agent_mode must be one of {list(AGENT_MODES)}"
            )
        return
    if mode == MODE_BUILT_IN and changed("agent_mode", "built_in_id"):
        built_in_id = new.get("built_in_id")
        if not isinstance(built_in_id, str) or not built_in_id:
            raise AgentModeError(
                ERR_BUILT_IN_MISSING_ID, "built_in mode requires built_in_id"
            )
        definition = (config or current_config()).built_in_definition(built_in_id)
        if definition is None:
            raise AgentModeError(
                ERR_BUILT_IN_NOT_FOUND, f"unknown built-in agent {built_in_id!r}"
            )
        if not definition.enabled:
            raise AgentModeError(
                ERR_BUILT_IN_DISABLED, f"built-in agent {built_in_id!r} is disabled"
            )
    if mode == MODE_EXTERNAL and changed("agent_mode", "external"):
        external = new.get("external")
        error = _external_shape_error(external)
        if error:
            raise AgentModeError(ERR_EXTERNAL_INVALID, error)
        connector = (config or current_config()).connector(external["connector_id"])
        if connector is None:
            raise AgentModeError(
                ERR_CONNECTOR_NOT_FOUND,
                f"unknown connector {external['connector_id']!r}",
            )
        if not connector.enabled:
            raise AgentModeError(
                ERR_CONNECTOR_DISABLED,
                f"connector {external['connector_id']!r} is disabled",
            )


def _manual_capabilities(metadata: Dict[str, Any]) -> List[str]:
    capabilities = []
    if metadata.get("subscription_id"):
        capabilities.append("trigger:event")
    if metadata.get("schedule"):
        capabilities.append("trigger:schedule")
    integrations = metadata.get("mcp_integration_ids")
    if isinstance(integrations, list):
        capabilities += [
            f"integration:{i}"
            for i in integrations
            if isinstance(i, str) and _CAPABILITY_RE.match(f"integration:{i}")
        ]
    return capabilities


def availability(
    node: Any, config: Optional[AgentModesConfig] = None
) -> Dict[str, Any]:
    """The mode, runtime, availability, error and capabilities of an Agent
    node as the current configuration resolves them. Never raises."""
    metadata = _metadata(node)
    config = config or current_config()
    mode = mode_of(metadata)
    status: Dict[str, Any] = {
        "agent_id": _field(node, "id"),
        "agent_mode": mode,
        "runtime": RUNTIME_EXTERNAL if mode == MODE_EXTERNAL else RUNTIME_CORE,
        "capabilities": [],
        "error": None,
    }

    def fail(code: str, message: str) -> Dict[str, Any]:
        status.update(
            availability=UNAVAILABLE, error={"code": code, "message": message}
        )
        return status

    if mode not in AGENT_MODES:
        status["runtime"] = None
        return fail(ERR_INVALID_MODE, "unknown agent_mode")
    # As in check_write, a present external block must be valid in every mode,
    # so an imported invalid one never leaves a manual or built-in agent runnable.
    external = metadata.get("external")
    if external is not None and _external_shape_error(external):
        return fail(ERR_EXTERNAL_INVALID, "external configuration is invalid")
    if mode == MODE_MANUAL:
        status["capabilities"] = _manual_capabilities(metadata)
    elif mode == MODE_BUILT_IN:
        built_in_id = metadata.get("built_in_id")
        status["built_in_id"] = built_in_id
        if not built_in_id:
            return fail(ERR_BUILT_IN_MISSING_ID, "built_in mode requires built_in_id")
        definition = config.built_in_definition(built_in_id)
        if definition is None:
            return fail(ERR_BUILT_IN_NOT_FOUND, "built-in agent is not configured")
        status["capabilities"] = list(definition.capabilities)
        if not definition.enabled:
            return fail(ERR_BUILT_IN_DISABLED, "built-in agent is disabled")
    else:
        if external is None:
            return fail(ERR_EXTERNAL_INVALID, "external configuration is invalid")
        status["connector_id"] = external["connector_id"]
        status["secret_ref"] = external["secret_ref"]
        connector = config.connector(external["connector_id"])
        if connector is None:
            return fail(ERR_CONNECTOR_NOT_FOUND, "connector is not configured")
        status["capabilities"] = list(connector.capabilities)
        if not connector.enabled:
            return fail(ERR_CONNECTOR_DISABLED, "connector is disabled")
    status["availability"] = AVAILABLE if metadata.get("enabled", True) else DISABLED
    return status


def resolve_core_run(
    agent_id: Any,
    metadata: Dict[str, Any],
    task_prompt: str,
    mcp_integration_ids: List[str],
    config: Optional[AgentModesConfig] = None,
) -> Dict[str, Any]:
    """The task prompt and integrations a core run uses, or AgentModeError
    when the agent may not run in the core now (external, or a reference
    that no longer resolves)."""
    config = config or current_config()
    status = availability({"id": agent_id, "metadata": metadata}, config)
    if status["error"] is not None:
        raise AgentModeError(status["error"]["code"], status["error"]["message"])
    if status["runtime"] != RUNTIME_CORE:
        raise AgentModeError(
            ERR_EXTERNAL_RUNTIME, "external agents do not run in the core"
        )
    if status["agent_mode"] == MODE_BUILT_IN:
        definition = config.built_in_definition(metadata["built_in_id"])
        return {
            "task_prompt": definition.task_prompt,
            "mcp_integration_ids": list(definition.mcp_integration_ids),
            # A built-in definition's list is exact: empty means no tools,
            # not the loader's "no filter".
            "exact_integrations": True,
        }
    return {"task_prompt": task_prompt, "mcp_integration_ids": mcp_integration_ids}


def runs_in_core(metadata: Dict[str, Any]) -> bool:
    """Whether the core may start a worker for this agent's mode."""
    return mode_of(metadata) in (MODE_MANUAL, MODE_BUILT_IN)
