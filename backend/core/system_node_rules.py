"""Metadata rules for system nodes written through any path.

The dedicated create tools (``system_nodes.py``) validate their whole input;
the generic node writes (add_nodes, update_node, batch updates, staged writes,
federated adopts, imports) judge an Agent, EventSubscription, Skill,
ActiveKnowledgeCollection or CollectionResponse node's metadata here, so they
cannot store a shape the runtime would misread, a webhook or a duplicate
collection short_name the create tool would refuse, nor a response the
server did not write.
"""

import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterable, List, Literal, Optional, Union
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.core.events.delivery import is_safe_url


class CreateInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, strict=True, allow_inf_nan=False
    )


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


class NodePermissions(CreateInput):
    create: bool = False
    update: bool = False
    delete: bool = False


# How closely an agent is told to follow the metamodel's conventions: guidance in
# its prompt (backend/agents/prompts.py), never a limit on what it may do.
STRINGENCY_LEVELS = ("free", "follow_conventions", "strict")
AUTONOMY_LEVELS = ("observe", "assist", "propose", "act_after_approval")
# The delivery an Agent's own subscription uses; the dispatcher hands it to the
# in-core agent runtime instead of making a request.
_INTERNAL_AGENT_URL = re.compile(r"internal://agent/[A-Za-z0-9._:-]{1,200}")


def public_webhook_error(url: str) -> Optional[str]:
    """Why ``url`` is not a public HTTP(S) webhook without credentials."""
    try:
        parsed = urlsplit(url)
        # Accessing port also validates malformed/out-of-range port values.
        parsed.port
    except ValueError as exc:
        return f"webhook_url is malformed: {exc}"
    if parsed.username or parsed.password or not is_safe_url(url):
        return (
            "webhook_url must be a public HTTP(S) URL; "
            "use create_agent for internal delivery"
        )
    return None


# The answers for webhook URLs resolved before a write took the graph lock, so
# a check under it never waits on DNS; None outside such a block.
_resolved: ContextVar[Optional[Dict[str, Optional[str]]]] = ContextVar(
    "resolved_webhooks", default=None
)


def _webhook_urls(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "webhook_url" and isinstance(item, str):
                yield item
            else:
                yield from _webhook_urls(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _webhook_urls(item)


@contextmanager
def webhooks_resolved(*payloads: Any):
    """Resolve every webhook_url in ``payloads`` now, before the write takes
    the graph lock. A check in the block reads these answers and refuses a
    URL they do not hold, so only a URL resolved here can be written."""
    resolved = dict(_resolved.get() or {})
    for url in _webhook_urls(list(payloads)):
        if url not in resolved and not _INTERNAL_AGENT_URL.fullmatch(url):
            resolved[url] = public_webhook_error(url)
    token = _resolved.set(resolved)
    try:
        yield
    finally:
        _resolved.reset(token)


def _webhook_error(url: str) -> Optional[str]:
    resolved = _resolved.get()
    if resolved is None:
        return public_webhook_error(url)
    if url not in resolved:
        return "webhook_url was not resolved before the write; send it again"
    return resolved[url]


# Stored metadata keeps keys these models do not name (UI bookkeeping, older
# nodes); every key they do name must have the shape the runtime reads.
class _Metadata(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True, allow_inf_nan=False)


class _AgentPrompts(_Metadata):
    task_prompt: str = ""


class _AgentMetadata(_Metadata):
    enabled: bool = True
    subscription_id: Optional[str] = None
    prompts: Union[str, _AgentPrompts] = Field(default_factory=_AgentPrompts)
    mcp_integration_ids: List[str] = Field(default_factory=list)
    tool_allowlist: Optional[List[str]] = None
    autonomy_level: Optional[Literal[AUTONOMY_LEVELS]] = None
    stringency: Optional[Literal[STRINGENCY_LEVELS]] = None
    skills_urls: List[str] = Field(default_factory=list)
    skill_node_ids: List[str] = Field(default_factory=list)
    model_profile_id: Optional[str] = None


class _Delivery(_Metadata):
    webhook_url: str
    ignore_origins: List[str] = Field(default_factory=list)
    ignore_session_ids: List[str] = Field(default_factory=list)


class _EventSubscriptionMetadata(_Metadata):
    filters: FiltersInput = Field(default_factory=FiltersInput)
    delivery: _Delivery


class _SkillMetadata(_Metadata):
    content: str = ""
    when_to_use: str = ""
    allowed_tools: List[str] = Field(default_factory=list)
    source_url: str = ""
    version: str = ""
    effort: str = ""
    discoverable: bool = False


class _ActiveKnowledgeCollectionMetadata(_Metadata):
    short_name: str = Field(pattern=r"^[a-z0-9]([a-z0-9-]{0,98}[a-z0-9])?$")
    introduction_text: str = ""
    prompt: str = ""
    # None reads as the default (True); an empty or absent allowlist as "all".
    link_results: Optional[bool] = True
    node_type_permissions: Dict[str, NodePermissions] = Field(default_factory=dict)
    tool_allowlist: Optional[List[str]] = None


class _CollectionResponseMetadata(_Metadata):
    collection_short_name: str
    submitted_at: str
    answers: List[Dict[str, Any]] = Field(min_length=1)


_METADATA_MODELS = {
    "Agent": _AgentMetadata,
    "EventSubscription": _EventSubscriptionMetadata,
    "Skill": _SkillMetadata,
    "ActiveKnowledgeCollection": _ActiveKnowledgeCollectionMetadata,
    "CollectionResponse": _CollectionResponseMetadata,
}
SYSTEM_NODE_TYPES = frozenset(_METADATA_MODELS)

# A CollectionResponse's collection and submission time are set by the server
# when a respondent submits, so only a writer that sets them may store one.
_server_written: ContextVar[bool] = ContextVar("server_written", default=False)


@contextmanager
def server_written():
    """Mark writes in this block as server-assembled CollectionResponses (the
    response tools) or a whole-graph restore that carries stored ones."""
    token = _server_written.set(True)
    try:
        yield
    finally:
        _server_written.reset(token)


class SystemNodeInvalid(ValueError):
    """A write would leave a system node with metadata its validator refuses."""

    code = "validation_error"


def _field(node: Any, name: str) -> Any:
    return node.get(name) if isinstance(node, dict) else getattr(node, name, None)


def _type(node: Any) -> Optional[str]:
    node_type = _field(node, "type") if node is not None else None
    return getattr(node_type, "value", node_type)


def _metadata(node: Any) -> Dict[str, Any]:
    metadata = _field(node, "metadata") if node is not None else None
    return metadata if isinstance(metadata, dict) else {}


def metadata_error(node_type: Any, metadata: Any) -> Optional[str]:
    """Why ``metadata`` is not valid for a system node of ``node_type``, judged
    whole; None for a valid one or a type without rules. For readers that
    must not act on a node no write path would have accepted."""
    try:
        _check_metadata(None, {"type": node_type, "metadata": metadata})
    except SystemNodeInvalid as exc:
        return str(exc)
    return None


def check_write(before: Any, after: Any, others: Iterable[Any] = ()) -> None:
    """Raise SystemNodeInvalid when a write leaving ``after`` (a Node or its
    dict; None for a delete) gives a system node invalid metadata, or gives an
    ActiveKnowledgeCollection a short_name another node in ``others`` (the
    graph the write lands in) already holds.

    Only the top-level metadata keys the write changes are judged, as
    ``agent_modes.check_write`` does, so a node stored before these rules can
    still be edited without first repairing every field.
    """
    changed = _check_metadata(before, after)
    if not changed:
        return
    node_type = _type(after)
    if node_type == "CollectionResponse" and not _server_written.get():
        raise SystemNodeInvalid(
            "CollectionResponse nodes are written only by create_collection_response"
        )
    if node_type == "ActiveKnowledgeCollection" and "short_name" in changed:
        short_name = _metadata(after).get("short_name")
        node_id = _field(after, "id")
        if any(
            _type(other) == node_type
            and _field(other, "id") != node_id
            and _metadata(other).get("short_name") == short_name
            for other in others
        ):
            raise SystemNodeInvalid("short_name is already in use")


def _check_metadata(before: Any, after: Any) -> set:
    """Judge the metadata shape; return the top-level keys the write changes
    (empty for a type without rules or a write that changes none)."""
    node_type = _type(after)
    model = _METADATA_MODELS.get(node_type)
    if model is None:
        return set()
    old = _metadata(before) if _type(before) == node_type else None
    new = _metadata(after)
    if _field(after, "metadata") is not None and not isinstance(
        _field(after, "metadata"), dict
    ):
        raise SystemNodeInvalid(f"{node_type} metadata must be an object")
    changed = {
        key
        for key in set(new) | set(old or {}) | set(model.model_fields)
        if old is None or old.get(key) != new.get(key)
    }
    try:
        model.model_validate(new)
    except ValidationError as exc:
        errors = [e for e in exc.errors() if e["loc"] and e["loc"][0] in changed]
        if errors:
            first = errors[0]
            where = ".".join(str(part) for part in first["loc"])
            raise SystemNodeInvalid(
                f"{node_type} metadata.{where}: {first['msg']}"
            ) from None
    if node_type == "EventSubscription" and "delivery" in changed:
        url = new["delivery"]["webhook_url"]
        if not _INTERNAL_AGENT_URL.fullmatch(url):
            error = _webhook_error(url)
            if error:
                raise SystemNodeInvalid(error)
    return {key for key in changed if old is None or old.get(key) != new.get(key)}
