"""Validated system-node creation shared by MCP and the built-in assistant."""

from contextlib import nullcontext
from datetime import datetime, timezone
from functools import partial
from typing import Dict, List, Literal, Optional
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    ValidationError,
    field_validator,
    model_validator,
)

from backend.config import agent_modes
from backend.core import layer_store
from backend.core.events.delivery import is_safe_url
from backend.runtime import session_context
from backend.runtime.authorization import GRAPH_ACTION_MUTATE, GRAPH_OPERATION_STAGE

from . import access
from .staging import refusal_result


class CreateInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, strict=True, allow_inf_nan=False
    )


class NamedInput(CreateInput):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    summary: str = Field(default="", max_length=300)
    tags: List[str] = Field(default_factory=list)
    aliases: List[str] = Field(default_factory=list)


class TargetInput(CreateInput):
    entity_kind: Literal["node", "edge", "schema"] = "node"
    node_types: List[str] = Field(default_factory=list)
    relationship_types: List[str] = Field(default_factory=list)


class KeywordInput(CreateInput):
    any: List[str] = Field(default_factory=list)


class FederationInput(CreateInput):
    scope: Literal["local_only", "local_and_federated"] = "local_only"
    include_graph_ids: List[str] = Field(default_factory=list)
    max_distance: Optional[int] = Field(default=None, ge=0)


class FiltersInput(CreateInput):
    target: TargetInput = Field(default_factory=TargetInput)
    operations: List[Literal["create", "update", "delete"]] = Field(
        default_factory=lambda: ["create", "update", "delete"], min_length=1
    )
    keywords: KeywordInput = Field(default_factory=KeywordInput)
    federation: FederationInput = Field(default_factory=FederationInput)


class ExternalAgentInput(CreateInput):
    """References only: a managed connector id and the credential's
    ``secret://<connector-id>/<name>`` identifier, never the credential
    itself."""

    connector_id: str = Field(min_length=1, max_length=100)
    secret_ref: str

    @field_validator("secret_ref")
    @classmethod
    def _secret_reference(cls, v: str) -> str:
        if not agent_modes.is_secret_ref(v):
            raise ValueError("must be secret://<connector-id>/<name>")
        return v


class AgentInput(NamedInput):
    agent_mode: Literal["manual", "built_in", "external"] = "manual"
    # manual: required. built_in and external agents take theirs elsewhere.
    task_prompt: str = ""
    built_in_id: Optional[str] = Field(default=None, min_length=1, max_length=100)
    external: Optional[ExternalAgentInput] = None
    enabled: bool = True
    filters: FiltersInput = Field(default_factory=FiltersInput)
    mcp_integration_ids: List[str] = Field(default_factory=lambda: ["GRAPH"])
    tool_allowlist: Optional[List[str]] = None
    autonomy_level: Literal["observe", "assist", "propose", "act_after_approval"] = (
        "act_after_approval"
    )

    @model_validator(mode="after")
    def _mode_fields(self):
        required = {
            "manual": ("task_prompt", self.task_prompt),
            "built_in": ("built_in_id", self.built_in_id),
            "external": ("external", self.external),
        }[self.agent_mode]
        if not required[1]:
            raise ValueError(f"agent_mode {self.agent_mode} requires {required[0]}")
        return self


class EventSubscriptionInput(NamedInput):
    webhook_url: str = Field(min_length=1, description="Public HTTP(S) webhook URL")
    filters: FiltersInput = Field(default_factory=FiltersInput)
    ignore_origins: List[str] = Field(default_factory=list)
    ignore_session_ids: List[str] = Field(default_factory=list)


class SkillInput(NamedInput):
    content: str = Field(min_length=1)
    when_to_use: str = Field(min_length=1)
    allowed_tools: List[str] = Field(default_factory=list)
    source_url: str = ""
    version: str = ""
    effort: str = ""
    # Lists the skill in a public ARD manifest; never grants read access.
    discoverable: bool = False


class NodePermissions(CreateInput):
    create: bool = False
    update: bool = False
    delete: bool = False


class ActiveKnowledgeCollectionInput(NamedInput):
    short_name: str = Field(pattern=r"^[a-z0-9]([a-z0-9-]{0,98}[a-z0-9])?$")
    introduction_text: str = ""
    prompt: str = ""
    link_results: bool = True
    node_type_permissions: Dict[str, NodePermissions] = Field(default_factory=dict)
    tool_allowlist: List[str] = Field(default_factory=list)


class AnswerInput(CreateInput):
    field_id: str = Field(min_length=1)
    value: JsonValue
    label: Optional[str] = None
    type: Optional[str] = None


class CollectionResponseInput(CreateInput):
    collection_id: str = Field(min_length=1)
    answers: List[AnswerInput] = Field(min_length=1)
    respondent_label: Optional[str] = None
    form_title: Optional[str] = None


SYSTEM_CREATE_MODELS = {
    "create_agent": AgentInput,
    "create_event_subscription": EventSubscriptionInput,
    "create_skill": SkillInput,
    "create_active_knowledge_collection": ActiveKnowledgeCollectionInput,
    "create_collection_response": CollectionResponseInput,
}


def _assemble(config, storage, graph_access):
    """Resolve references before writing anything; all edges use exact IDs."""
    node_id = str(uuid4())
    edges = []
    common = config.model_dump(include=set(NamedInput.model_fields))

    def visible(node_id, node_type=None):
        node = storage.get_node(node_id)
        if (
            node is None
            or not access.is_node_visible(node, graph_access)
            or (node_type and node.type_str != node_type)
        ):
            raise ValueError("Referenced node is unavailable or has the wrong type")
        return node

    if isinstance(config, AgentInput):
        subscription_id = str(uuid4())
        subscription = {
            "id": subscription_id,
            "type": "EventSubscription",
            "name": f"{config.name[:185]} - Subscription",
            "metadata": {
                "filters": config.filters.model_dump(),
                "delivery": {
                    "webhook_url": f"internal://agent/{node_id}",
                    "ignore_origins": [f"agent:{node_id}"],
                    "ignore_session_ids": [],
                },
            },
        }
        metadata = {
            "agent_mode": config.agent_mode,
            "enabled": config.enabled,
            "subscription_id": subscription_id,
            "prompts": {"task_prompt": config.task_prompt},
            "mcp_integration_ids": config.mcp_integration_ids,
            "tool_allowlist": config.tool_allowlist,
            "autonomy_level": config.autonomy_level,
        }
        if config.agent_mode == agent_modes.MODE_BUILT_IN:
            metadata["built_in_id"] = config.built_in_id
        elif config.agent_mode == agent_modes.MODE_EXTERNAL:
            metadata["external"] = config.external.model_dump()
        agent = {"id": node_id, "type": "Agent", **common, "metadata": metadata}
        # The subscription must already exist when the Agent create event starts it.
        return (
            [subscription, agent],
            [{"source": node_id, "target": subscription_id, "type": "RELATES_TO"}],
            node_id,
        )

    if isinstance(config, EventSubscriptionInput):
        parsed = urlsplit(config.webhook_url)
        # Accessing port also validates malformed/out-of-range port values.
        parsed.port
        if parsed.username or parsed.password or not is_safe_url(config.webhook_url):
            raise ValueError(
                "webhook_url must be a public HTTP(S) URL; use create_agent for internal delivery"
            )
        node_type = "EventSubscription"
        metadata = {
            "filters": config.filters.model_dump(),
            "delivery": config.model_dump(
                include={"webhook_url", "ignore_origins", "ignore_session_ids"}
            ),
        }
    elif isinstance(config, SkillInput):
        node_type = "Skill"
        metadata = config.model_dump(exclude=set(NamedInput.model_fields))
    elif isinstance(config, ActiveKnowledgeCollectionInput):
        node_type = "ActiveKnowledgeCollection"
        if any(
            n.type_str == node_type
            and n.metadata.get("short_name") == config.short_name
            for n in storage.nodes.values()
        ):
            raise ValueError("short_name is already in use")
        # A stable id also makes concurrent creates on shared stores and staged
        # merges conflict rather than publishing two kiosks under the same slug.
        node_id = f"active-knowledge-collection-{config.short_name}"
        metadata = config.model_dump(exclude=set(NamedInput.model_fields))
    else:
        node_type = "CollectionResponse"
        collection = visible(config.collection_id, "ActiveKnowledgeCollection")
        short_name = collection.metadata.get("short_name")
        if not isinstance(short_name, str) or not short_name.strip():
            raise ValueError("Collection has no short_name")
        submitted_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        common = {"name": f"{collection.name} — response {submitted_at}"[:200]}
        metadata = {
            **config.model_dump(),
            "collection_short_name": short_name,
            "submitted_at": submitted_at,
        }
        edges = [{"source": node_id, "target": collection.id, "type": "RELATES_TO"}]
    return (
        [{"id": node_id, "type": node_type, **common, "metadata": metadata}],
        edges,
        node_id,
    )


class _StagedMeanwhile(Exception):
    """The session became staged after its write resolved as direct."""


def _staged_since_resolved(service) -> bool:
    # Asks the graph store's staged-session records only: the session store's
    # locks come before the graph write lock the caller holds.
    session_id = session_context.current_session_id()
    manager = service.session_gate.session_manager
    if session_id is None or manager is None:
        return False
    return manager.write_modes.staged_status(session_id) != layer_store.STATUS_NONE


def _create(
    service,
    model,
    config,
    visualization_session_id,
    expected_session_seq,
    *,
    event_origin,
):
    def run(staging):
        # Exactly the authorization action, target and staging operation used by
        # the GUI's add_nodes path, before validation or reference lookups.
        decision = access.evaluate_graph_access(
            service._authorization_hook,
            action=GRAPH_ACTION_MUTATE,
            target="add_nodes",
            graph_operation=GRAPH_OPERATION_STAGE if staging is not None else "",
        )
        if not decision.allowed:
            return access.build_access_denied_result(
                action=GRAPH_ACTION_MUTATE, target="add_nodes", decision=decision
            )
        try:
            parsed = model.model_validate(config)
            storage = service._storage
            # A direct write was resolved before any lock (``_write``); the
            # lifecycle lock goes before the write lock, as copy insertion
            # takes them, and nothing under them asks the session store.
            lifecycle = (
                storage.node_lifecycle_lock if staging is None else nullcontext()
            )
            with lifecycle, storage.write_lock:
                if staging is None and _staged_since_resolved(service):
                    raise _StagedMeanwhile()
                if isinstance(parsed, ActiveKnowledgeCollectionInput) and any(
                    n.type_str == "ActiveKnowledgeCollection"
                    and n.metadata.get("short_name") == parsed.short_name
                    for n in storage.nodes.values()
                ):
                    raise ValueError("short_name is already in use")
                if staging is not None:
                    storage = service.session_gate.compose(
                        staging.session_id, decision.graph_access
                    )
                nodes, edges, node_id = _assemble(
                    parsed, storage, decision.graph_access
                )
                if staging is not None:
                    result = service.add_nodes(
                        nodes=nodes,
                        edges=edges,
                        expect_absent=True,
                        expected_session_seq=expected_session_seq,
                        event_origin=event_origin,
                    )
                else:
                    result = service._add_nodes_resolved(
                        None,
                        nodes=nodes,
                        edges=edges,
                        expect_absent=True,
                        event_origin=event_origin,
                    )
                if result.get("success"):
                    result["created_node_id"] = node_id
                return result
        except (ValidationError, ValueError, OSError) as exc:
            return {"success": False, "error": "validation_error", "message": str(exc)}

    try:
        if visualization_session_id == "":
            raise session_context.not_found(visualization_session_id)
        session = session_context.reconcile(
            session_context.current_session_id(), visualization_session_id
        )
        with session_context.bind_session(session):
            try:
                return service._write("add_nodes", expected_session_seq, run)
            except _StagedMeanwhile:
                # Staging is irreversible, so resolving again routes it there.
                return service._write("add_nodes", expected_session_seq, run)
    except Exception as exc:
        refused = refusal_result(exc)
        if refused is None:
            raise
        return refused


def make_system_create_tools(service, *, event_origin=None):
    create = partial(_create, service, event_origin=event_origin)

    def create_agent(
        config: AgentInput,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ):
        """Create an Agent (enabled by default) and its linked internal event subscription.

        agent_mode: manual (task_prompt), built_in (built_in_id from
        get_agent_modes) or external (external.connector_id from
        get_agent_modes and external.secret_ref as
        secret://<connector-id>/<name>; never a credential)."""
        return create(
            AgentInput, config, visualization_session_id, expected_session_seq
        )

    def create_event_subscription(
        config: EventSubscriptionInput,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ):
        """Create an event subscription delivering to a validated public HTTP(S) webhook."""
        return create(
            EventSubscriptionInput,
            config,
            visualization_session_id,
            expected_session_seq,
        )

    def create_skill(
        config: SkillInput,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ):
        """Create a reusable Skill with content and instructions for when to use it."""
        return create(
            SkillInput, config, visualization_session_id, expected_session_seq
        )

    def create_active_knowledge_collection(
        config: ActiveKnowledgeCollectionInput,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ):
        """Create a knowledge collection with a unique kiosk short_name and permissions."""
        return create(
            ActiveKnowledgeCollectionInput,
            config,
            visualization_session_id,
            expected_session_seq,
        )

    def create_collection_response(
        config: CollectionResponseInput,
        visualization_session_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ):
        """Create a CollectionResponse with validated answers and a link to its collection."""
        return create(
            CollectionResponseInput,
            config,
            visualization_session_id,
            expected_session_seq,
        )

    return {
        tool.__name__: tool
        for tool in (
            create_agent,
            create_event_subscription,
            create_skill,
            create_active_knowledge_collection,
            create_collection_response,
        )
    }


def system_create_tool_definitions():
    """The assistant uses the same input models FastMCP advertises."""
    tools = make_system_create_tools(None)
    definitions = []
    for name, model in SYSTEM_CREATE_MODELS.items():
        schema = model.model_json_schema()
        definitions.append(
            {
                "name": name,
                "description": tools[name].__doc__,
                "input_schema": {
                    "type": "object",
                    "$defs": schema.pop("$defs", {}),
                    "properties": {"config": schema},
                    "required": ["config"],
                },
            }
        )
    return definitions
