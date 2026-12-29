# Event Subscriptions & Webhooks

This document describes the event system for graph mutation webhooks.

Embedding code can replace external delivery and observe policy/loop-guard
diagnostics through the [runtime extension hooks](RUNTIME_EXTENSION_HOOKS.md).
Internal agent routing and default HTTP URL checks continue to apply.

## Overview

The event system allows external services to receive notifications when the graph is modified. This enables:

- **Webhooks**: Send HTTP POST requests to external endpoints when nodes are created, updated, or deleted
- **Agent triggers**: Prepare for future AI agent functionality by storing subscription configurations
- **Audit logging**: Track all changes to the graph with full before/after state

## Key Concepts

### EventSubscription Nodes

Subscriptions are stored as nodes in the graph itself (type: `EventSubscription`). This means:
- They can be created, edited, and visualized like any other node
- They persist with the rest of the graph data
- They can be queried and managed via the standard API

### Agent Nodes

Agent nodes (type: `Agent`) define AI agents that react to graph events. An Agent links to an EventSubscription that defines which mutations trigger it. Agents can also be triggered on a time-based schedule — see `docs/AGENT_SCHEDULING.md`. Each Agent has a mode — manual, built-in or external — that decides where its definition comes from and whether this application runs it; see [Agent modes](#agent-modes).

### Event Context

Every mutation can include context for tracking and loop prevention:
- `event_origin`: Source of the mutation (e.g., "web-ui", "mcp", "agent:my-agent").
  `external-change` marks a mutation another instance made, replayed into this
  one by a backend that reports external writes — see
  `docs/PERSISTENCE_BACKENDS.md`. An agent that reacts by writing should treat
  it as somebody else's work, or the change bounces between instances.
- `event_session_id`: Unique session identifier
- `event_correlation_id`: For chaining related events
- `event_causation_depth`: Server-owned agent hop count, starting at zero

A write that a staged session's merge applies to the graph
(docs/SESSION_OVERLAY_CONTRACT.md §11.5) fires the same event a direct write
of it would, once the merge has committed, with `event_origin`
`session-merge`, `event_correlation_id` set to the merge id, `attribution` of
the merging actor, and one more key in `origin`: `staged_by`, the actor who
staged the change, with `staged_by_name`, their display name, when the auth
layer gave one. No other event carries `staged_by`. Any event's
`origin.attribution.actor` carries `display_name` when the auth layer named the
actor (see `backend/DEVELOPMENT.md`); it is never taken from request input.
Staging and discarding fire no graph event.

## Event Types

The system generates events for:

| Event Type | Description |
|------------|-------------|
| `node.create` | A new node was added |
| `node.update` | An existing node was modified |
| `node.delete` | A node was removed |
| `edge.create` | A new edge was added |
| `edge.update` | An existing edge was modified |
| `edge.delete` | An edge was removed |
| `schema.update` | The active profile schema changed (see [PROFILES.md](PROFILES.md#live-schema-changes)) |

A `schema.update` event has entity kind `schema`, id `profile`, and lists the
node and relationship type names before and after the change. A subscription
receives it with `target.entity_kind` set to `"schema"` and `update` among its
operations. It is not recorded in graph history.

A merge import (`POST /api/import/merge`, see
[DATA_MANAGEMENT.md](DATA_MANAGEMENT.md#committing-a-merge-import)) fires these
same events, one per entity it writes, with the caller's `x-event-origin` (or
`graph-import-merge`) as origin — so an agent that lists its own origin in
`ignore_origins` is not woken by its own merge. A whole-graph replace
(`POST /api/import`) fires none.

## Subscription Configuration

Configuration is stored in the EventSubscription node's `metadata` field:

```json
{
  "filters": {
    "target": {
      "entity_kind": "node",
      "node_types": ["Actor", "Initiative"]
    },
    "operations": ["create", "update"],
    "keywords": {
      "any": ["AI", "digitalisering"]
    },
    "federation": {
      "scope": "local_only",
      "include_graph_ids": [],
      "max_distance": null
    }
  },
  "delivery": {
    "webhook_url": "https://your-service.com/webhook",
    "ignore_origins": ["agent:my-agent"],
    "ignore_session_ids": []
  }
}
```

### Filter Options

| Field | Description |
|-------|-------------|
| `target.entity_kind` | "node", "edge" or "schema" |
| `target.node_types` | Array of node types to match (empty = all) |
| `operations` | Array of operations: "create", "update", "delete" |
| `keywords.any` | Match if any keyword appears in name/description/summary/tags |
| `federation.scope` | `local_only` (default) or `local_and_federated` |
| `federation.include_graph_ids` | Optional allow-list for federated source graph IDs |
| `federation.max_distance` | Optional max federation distance for federated events |

### Delivery Options

| Field | Description |
|-------|-------------|
| `webhook_url` | URL to POST events to (required) |
| `ignore_origins` | Don't deliver events from these origins (loop prevention) |
| `ignore_session_ids` | Don't deliver events from these sessions |

## Webhook Payload

Events are delivered as JSON POST requests:

```json
{
  "event_id": "550e8400-e29b-41d4-a716-446655440000",
  "schema_version": "1.1",
  "event_type": "node.create",
  "occurred_at": "2024-01-15T10:30:00.000000Z",
  "origin": {
    "event_origin": "web-ui",
    "event_session_id": "session-abc123",
    "event_correlation_id": null,
    "event_causation_depth": 0
  },
  "entity": {
    "kind": "node",
    "id": "node-123",
    "type": "Actor",
    "data": {
      "before": null,
      "after": {
        "name": "Skatteverket",
        "type": "Actor",
        "description": "Swedish Tax Agency"
      },
      "patch": null
    }
  },
  "subscription": {
    "id": "sub-456",
    "name": "New Actor Notifications"
  }
}
```

Where an event carries attribution, its `origin.attribution.scope.graph_id`
is what the request declared, or the process's configured default when it
declared none (`origin.attribution.scope.source` says where the scope inputs
as a whole came from). It is not checked against the
store the write landed in, so read it as "the graph the caller said it was
addressing", not as proof of which graph changed
([ADR 0009](./adr/0009-dual-mode-graph-storage-seam.md)).

The top-level `schema_version` identifies the shape of the event envelope.
Subscribers should treat it as a contract version: additive changes keep the
same major version, while a backwards-incompatible change bumps it and is
accompanied by a migration note.

### HTTP Headers

| Header | Description |
|--------|-------------|
| `Content-Type` | `application/json` |
| `User-Agent` | `CommunityGraph-Events/1.0` |
| `X-Event-ID` | The event's unique ID |
| `X-Event-Type` | Event type (e.g., "node.create") |

### Update Events

For `node.update` events, both `before` and `after` states are included:

```json
{
  "entity": {
    "data": {
      "before": { "name": "Old Name", "description": "Old desc" },
      "after": { "name": "New Name", "description": "Old desc" },
      "patch": { "name": "New Name" }
    }
  }
}
```

## Loop Prevention

Built-in agents have a default-on guard independent of subscription exclusions:

- Every agent execution increments `origin.event_causation_depth` on its graph
  writes and preserves the initiating event's correlation ID (or event ID).
  At depth **8**, the receiving agent pauses before calling the LLM. This bounds
  both self-retriggering agents and chains across multiple agents.
- An agent receiving more than **30 events in 60 seconds** pauses. Paused agents
  reject new events and skip queued work. Their tools stop executing additional
  actions if the guard trips during a run.
- `GET /agents/status` exposes `paused` and `pause_reason` in each worker's status. The
  trip also appears as a failed run with its reason in agent run history. Edit
  the agent configuration (or disable and enable the agent) to resume. Guard
  counters and pauses are local to the running process; durable run history
  retains the trip when a persistent history store is configured.

The depth and origin are set by the server around built-in agent tool calls;
model-supplied arguments cannot reset the chain. Existing external webhook
clients can continue using origin and session exclusions:

1. **Set `ignore_origins`**: Configure subscriptions to ignore events from specific sources
2. **Use unique session IDs**: Each client should use a consistent session ID
3. **Agent self-exclusion**: Agents should set their origin to `agent:<id>` and exclude themselves

Built-in agents write with the origin `agent:<Agent node id>`, and origins are
matched exactly, so an agent subscription excludes itself with that exact
value. Agents created in the web UI before this was fixed stored
`agent:<prefix>` and `internal://agent/<prefix>` instead (their nodes are
`<prefix>-node` and `<prefix>-subscription`). The dispatcher repairs that pair
when it reads the subscription, adding `agent:<prefix>-node` and using
`internal://agent/<prefix>-node`, without rewriting the stored node; saving
the agent from its edit dialog stores the node-id form. Other subscriptions,
and external webhook URLs, are not changed.

Example: An agent subscription that ignores its own changes:
```json
{
  "delivery": {
    "webhook_url": "https://my-agent.com/hook",
    "ignore_origins": ["agent:my-agent-id"]
  }
}
```

## Retry Policy

Failed webhook deliveries are retried with exponential backoff:

Any 2xx response confirms delivery; its body is closed without reading it, so body
handling cannot cause a retry of an accepted POST. Requests send
`Accept-Encoding: identity` on every redirect hop, and redirect bodies are closed
unread before the redirect is followed. Compressed non-2xx responses
are retried without reading or decompressing their bodies; uncompressed error
bodies are capped at 256 KiB for diagnostics.

| Attempt | Wait Before Retry |
|---------|-------------------|
| 1 | 0.5 seconds |
| 2 | 2.0 seconds |
| 3 | 5.0 seconds |

After 3 failed attempts, the event is dropped and logged.

## API Usage

### REST API

All mutation endpoints accept optional event context:

```bash
# Add nodes with event context
curl -X POST http://localhost:8000/api/nodes \
  -H "Content-Type: application/json" \
  -d '{
    "nodes": [{"name": "Test", "type": "Actor"}],
    "edges": [],
    "event_origin": "my-service",
    "event_session_id": "session-123"
  }'
```

### Creating Subscriptions via API

```bash
curl -X POST http://localhost:8000/api/nodes \
  -H "Content-Type: application/json" \
  -d '{
    "nodes": [{
      "name": "My Webhook",
      "type": "EventSubscription",
      "description": "Notifies on new initiatives",
      "metadata": {
        "filters": {
          "target": {"entity_kind": "node", "node_types": ["Initiative"]},
          "operations": ["create"]
        },
        "delivery": {
          "webhook_url": "https://my-service.com/hook"
        }
      }
    }],
    "edges": []
  }'
```

### MCP Tools

Generic MCP mutation tools set `event_origin` to "mcp" and accept optional
session/correlation IDs. Dedicated create tools also attribute writes to "mcp".

`create_agent(config={"name": "Reviewer", "task_prompt": "Review new initiatives"})`
creates an enabled Agent, its EventSubscription, and their relationship in one
write. The server sets `subscription_id`, `internal://agent/<agent-id>`, and the
matching `ignore_origins` entry using the exact Agent ID. Set `enabled` to false
in `config` to create it disabled. `agent_mode` defaults to `manual`, which
requires `task_prompt`; `built_in` requires `built_in_id` and `external` requires
`external: {connector_id, secret_ref}` (see [Agent modes](#agent-modes)). Agent execution still requires the runtime
and chosen integrations to be configured, as for agents created in the UI.

The agent status and integration endpoints omit configured integration URLs and
subprocess commands, which can contain credentials or private host paths. Built-in
filesystem tools validate the opened workspace directory and keep operations
relative to it; filesystem errors identify workspace-relative targets without
exposing the absolute workspace path.

`create_event_subscription` accepts a `config` with `name`, a public HTTP(S)
`webhook_url`, and optional `filters`, `ignore_origins`, and `ignore_session_ids`.
It validates operations and delivery before saving; internal subscriptions are
assembled by `create_agent`. Both tools are also available to the built-in
assistant and authorize through the same create path as the UI.

The generic node writes (`add_nodes`, `update_node`, `batch_update_nodes`, their
REST routes, staged writes and federated adopts) hold Agent, EventSubscription,
Skill and ActiveKnowledgeCollection metadata to the same shapes
(`backend/core/system_node_rules.py`): each metadata key a write sets or changes
must have the type the runtime reads, and an EventSubscription's `webhook_url`
must be a public HTTP(S) URL without credentials or an agent's
`internal://agent/<id>` delivery. Keys a write leaves unchanged are not judged,
so an older node stays editable. An Agent whose stored metadata fails these
rules (stored before them, or imported) runs no worker.

## Web UI

Right-click on the graph canvas to access:
- **"Create webhook subscription"**: Creates an EventSubscription node
- **"Create agent"**: Creates an Agent with its EventSubscription

The web UI automatically generates a unique session ID per browser session.

## Enabling Events

Events are disabled by default. To enable:

```python
from backend.core import GraphStorage

storage = GraphStorage("graph.json")
storage.setup_events(
    enabled=True,
    max_attempts=3,
    backoff_times=[0.5, 2.0, 5.0]
)
```

In the server configuration (`backend/api_host/server.py`), add:
```python
storage.setup_events(enabled=True)
```

## Agent modes

`metadata.agent_mode` on an Agent node is one of three stable values. A node
without the field — every Agent written before it existed — is treated as
`manual` by validation and the agent worker, while generic graph reads (REST,
MCP) show no `agent_mode` until the migration below stores it; a new Agent
created without it is stored with `manual`;
`scripts/migrate_agent_modes.py <graph.json> --journal-path <journal> [--write]` stores the
value explicitly in a graph file, and `scripts/migrate_agent_modes.py --store
[--write]` in the store the environment's `GRAPH_BACKEND` selects, PostgreSQL
included. Both report an unrecognised value, or an Agent node whose metadata
is not an object, and leave it unchanged. For file mode, stop the service
before running the script and supply the actual journal path used by the service,
including a custom path or the default derived from the graph path spelling the
service uses. Symlink aliases can produce different default journal paths; check
and drain every journal used for the graph. The script refuses non-empty journals
at the supplied path and at the default paths derived from the supplied and
resolved graph paths, including in a dry run. Drain them through the file store
before retrying. `--store` writes only the nodes it
migrates, in one batch; in PostgreSQL a node changed since the script read it
fails the batch, nothing is written, and the script can be run again.

| Mode | Definition comes from | Runs in this application | Mode fields |
|------|-----------------------|--------------------------|-------------|
| `manual` | The node: `prompts.task_prompt`, `mcp_integration_ids` | Yes | — |
| `built_in` | A built-in definition in the profile configuration | Yes, with the definition's task prompt and integrations | `built_in_id` |
| `external` | A managed connector in the profile configuration | No | `external: {connector_id, secret_ref}` |

Triggers (the linked EventSubscription and `schedule`), `enabled`,
`autonomy_level`, `stringency`, `tool_allowlist` and `attachment_access` apply in every mode
that runs here. The core does not deliver events to an external agent: the
dispatcher skips its `internal://agent/...` subscription, as for a stopped
agent. Binding an external agent to a runtime belongs to a hosting layer.

### Configuration

Built-in definitions and external connectors are the optional `agent_modes`
section of the profile's `schema_config.json` (see
[PROFILES.md](PROFILES.md#agent-modes)). Each entry has an `id`, a `name`, an
optional `description`, `capabilities` and `enabled` (default `true`); a
built-in definition also has a `task_prompt` and `mcp_integration_ids` (default
`["GRAPH"]`). The section is loaded at startup and replaced only when a live
schema change is accepted; every check reads the section so loaded, so a
removed or disabled entry takes effect without a restart once its change is
accepted. A schema file edited in place is not read until then, and content a
live change refused is never adopted.

### Credentials

An external agent stores two references and nothing else:
`external.connector_id` names a configured connector and `external.secret_ref`
names a secret that the connector's secret store resolves. Graph data must
never hold a secret, as for every node type; the core does not screen Agent
metadata for credentials. Only `secret_ref` is checked, against one allowed
format:

```
secret-ref = "secret://" connector "/" name
connector  = segment, equal to external.connector_id
name       = segment, not opening with sk- pk- rk- glpat- gldt- glrt- glptt- xox?-
segment    = word *5("-" word)                ; one to six words
word       = 1*12(%x61-7A) *2(%x30-39)         ; 1-12 of a-z, then up to 2 of 0-9
```

For example `secret://hosted/openai-api-key`. Everything else is refused —
uppercase, `_`, `.`, a word of more than twelve letters, a digit before a
letter, or a token-format prefix — which refuses the common token formats
(`sk-…`, `glpat-…`, `xoxc-…`, a JWT, mixed-case base64). The grammar is a
naming rule, not a credential detector: a short lowercase string such as a hex
fragment still fits it, so putting a real secret in the name remains the
writer's error, as for every node type. A connector whose id does
not fit the segment grammar cannot be used by external agents. An `external`
object with any other key is refused in every mode, and the core never resolves `secret_ref`.

### Validation

Every add and update of an Agent node — REST, MCP, the assistant and the UI,
direct or staged in a session — is checked against the current configuration.
Only what the write changes is judged, so an Agent whose definition or
connector has since left the configuration can still be renamed, disabled or
switched to another mode; a write that sets or changes a mode field must be
valid now. A write that drops a stored `agent_mode` (by replacing or deleting
metadata) is refused with `invalid_agent_mode`; set another mode instead. A
refusal is a validation error whose `agent_mode_error` field holds
one of:

| Code | Meaning |
|------|---------|
| `invalid_agent_mode` | `agent_mode` is not one of the three modes, or a stored one is removed |
| `built_in_id_missing` | `built_in` without a `built_in_id` |
| `built_in_not_found` / `built_in_disabled` | `built_in_id` names no configured definition, or a disabled one |
| `external_config_invalid` | `external` is not exactly a connector id and a `secret://<connector-id>/<name>` reference for it |
| `connector_not_found` / `connector_disabled` | `connector_id` names no configured connector, or a disabled one |

A graph import that replaces the graph or merges into it judges each Agent
the same way, as an update of the live node it replaces or a create where
there is none, and refuses the document with a validation error naming each
invalid node; the graph is not changed. An Agent that was valid when it was
written and whose definition or connector has since left the configuration
reads as unavailable and never runs.

### Availability and capabilities

`GET /agents/modes` (MCP: `get_agent_modes`) lists the modes and the enabled
built-in definitions and connectors — id, name, description and capabilities;
never a task prompt. With `agent_id` it also reports that Agent, read as
`get_node_details` reads it (a node the caller cannot see, or a node that is
not an Agent, is not found). The route takes the session header, so in a
staged session it reports the Agent as staged there:

```json
{
  "agent_id": "a1",
  "agent_mode": "built_in",
  "runtime": "core",
  "availability": "unavailable",
  "error": {"code": "built_in_not_found", "message": "built-in agent is not configured"},
  "capabilities": [],
  "built_in_id": "graph-reviewer"
}
```

`availability` is `available`, `disabled` (`enabled` is false) or
`unavailable` (an error code above; it takes precedence over `disabled`).
`runtime` is `core` or `external` (`null` for an invalid mode). An external
Agent's `available` means its references resolve in the configuration; whether a
hosting layer is running it is not reported here. `capabilities` are the
configured entry's for `built_in` and `external`; a `manual` Agent's are derived
from the node: `trigger:event` with a subscription, `trigger:schedule` with a
schedule, and `integration:<ID>` per MCP integration.

### When a referenced definition disappears

The node is never rewritten or deleted. When a built-in definition or connector
is removed from the configuration or disabled, the Agent reads as
`unavailable` with the matching code. A running built-in agent resolves its
definition at the start of every run, so the next run fails with that code in
its run history and makes no model call. The core starts no worker for an
`external` or invalid mode, and an update that switches a running Agent to one
stops its worker as disabling does. Deleting an Agent node stops its worker;
its run history and proposals are kept, and its EventSubscription stays in the
graph but routes nowhere.

## AgentRun History

Each time an agent processes a trigger (a schedule firing or a matching graph
event), the run is recorded as a durable **AgentRun** behind the execution-store
seam ([`DURABLE_EXECUTION_CONTRACT.md`](DURABLE_EXECUTION_CONTRACT.md)). A run
captures the trigger kind, agent, status (`running` → `succeeded` / `failed`),
attempts, correlation/session/origin, timestamps, and a small terminal result or
error. History survives a restart when a durable store is configured and can be
swapped for a hosted store without changing the API or UI.

This is a **history sink**: event delivery still uses the in-memory queue
(below); recording history never blocks or breaks processing. The store backing
history is chosen by `AGENTS_RUN_HISTORY_DB` — a SQLite file path for durable
history, or an in-memory (volatile) store when unset.

Read the history through the API:

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/agents/runs` | List runs newest-first; filter by `agent_id`, `kind` (`scheduled`/`event`), `status`, `limit` |
| GET | `/agents/runs/{run_id}` | Fetch a single run |

In the web UI, open an agent for editing and choose **View run history**.

## Agent stringency

`metadata.stringency` says how closely an agent should follow the graph's
conventions. It adds a fixed text to the system prompt
(`backend/agents/prompts.py`) and nothing else: the tools offered, the autonomy
level and the approval rules stay the same.

| Level | Guidance |
|-------|----------|
| `free` | Conventions are suggestions |
| `follow_conventions` | Check `get_type_conventions` before writing; deviate only when needed and say why |
| `strict` | As above without deviations; describe a change that would break a convention instead of making it |

`create_agent` and the web UI set `follow_conventions` unless told otherwise. An
agent without the field gets no such text. Any other value is refused on write.

## Agent governance: autonomy levels and proposals

Each agent has an **autonomy level** (`metadata.autonomy_level`) that bounds what
its runs may do, enforced at the tool-execution boundary together with the
agent's optional `tool_allowlist`:

| Level | Mutating tools (add/update/delete nodes/edges, write_file, attachment writes) |
|-------|-----------------------------------------------------------|
| `observe` | Blocked — read-only |
| `assist` | Blocked — read-only |
| `propose` | Recorded as a durable **Proposal**; approving does not apply it (a human applies) |
| `act_after_approval` | Recorded as a durable Proposal; approving **applies** the captured action |

Attachment tools additionally require `metadata.attachment_access`:

| Value | Permitted attachment tools |
|-------|----------------------------|
| `none` (default) | None, even with an empty allowlist |
| `read` | `list_node_attachments`, `read_node_attachment`, `search_node_attachments` |
| `read_write` | Read tools plus `add_node_attachment`, `delete_node_attachment` |

Unknown values log a warning and grant nothing. Federated Agent IDs grant
nothing. A non-empty `tool_allowlist` must also name each permitted tool using
its namespaced MCP name; naming a tool alone never grants attachment access.
The worker reads the current grant from storage before offering tools and again
before each attachment call. Revoking it therefore blocks the next call, even
in a running run. Attachment permission checks also apply to workers without
a proposal store; those workers refuse attachment writes entirely.

Attachment writes follow the autonomy table above: blocked under `observe` and
`assist`, proposals under `propose` and `act_after_approval`. Every attachment
call also requires the authorization hook to allow it. These gates do not add
attachment tool implementations; see [Node attachments](../backend/DEVELOPMENT.md#node-attachments).

Once any tool returns `untrusted_content: true`, the run is tainted. For the
rest of that run, tools outside the `GRAPH` integration and graph tools outside
the fixed `ATTACHMENT_TAINT_PERMITTED_TOOLS` set are refused, except for graph
writes governed by the autonomy table. Without a proposal store, tainted runs
refuse all writes. All proposals from that run expose `tainted: true`, including
proposals recorded before the read. Applying one preserves tainted logging:
tool names and argument sizes, without argument values or exception text.

In a clean run, other read-only tools run subject to the allowlist. A mutating call under
`propose` / `act_after_approval` is **not executed** — it becomes a durable
`Proposal` (tool, arguments, agent, autonomy level, run correlation) with a
persistent approve/reject decision and attribution. Advanced multi-approver /
enterprise policy is a commercial-layer concern on top of this baseline.

**Default:** when `autonomy_level` is unset it defaults to `act_after_approval`
— an agent's mutating actions require a human approval before they take effect.

Manage proposals through the API (or the **View proposals** button in the agent
editor):

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/agents/proposals` | List proposals; filter by `agent_id`, `status`, `limit` |
| GET | `/agents/proposals/{id}` | Fetch a single proposal |
| POST | `/agents/proposals/{id}/approve` | Approve (applies the action for act_after_approval) |
| POST | `/agents/proposals/{id}/reject` | Reject |

Proposals are persisted behind a replaceable store: a SQLite file when
`AGENTS_GOVERNANCE_DB` is set, else a volatile in-memory store. Decisions are
sticky — a decided proposal is never re-decided or re-applied.

## Session-scoped auto-add agents

A **session-scoped auto-add agent** is a lightweight, deterministic reactor built
directly on the `node.create` event. It watches for newly created nodes that
match a pattern and **adds each match to one visualization session's live view**
— additively (reusing the `add_to_visualization` push path), so it never clears
what the session already shows.

It is deliberately *not* an `Agent` node:

- **Session-scoped.** Its rule lives in memory keyed by the visualization
  `session_id` (like the pulse-trigger token), can only ever push to that one
  session, and is pruned when the session goes away. It cannot leak nodes into
  another session.
- **Deterministic.** No LLM and no graph mutation — matching a created node and
  pushing it to a session is a pure reaction. Because it never writes to the
  graph it cannot generate further events, so — unlike graph-mutating agents — it
  needs no loop-prevention wiring.
- **Same match model.** The pattern reuses the subscription filter shape:
  `node_types` (any-of) and/or `keywords` (case-insensitive, matched against
  name/description/summary/tags). At least one constraint is required — a rule
  matching every created node is rejected, so it can't flood the canvas.

Configure one through either surface (both back the same in-memory registry):

| Surface | Operation |
|---------|-----------|
| MCP tool | `create_session_auto_add_agent(visualization_session_id, node_types?, keywords?)` |
| MCP tool | `list_session_auto_add_agents(visualization_session_id)` |
| MCP tool | `remove_session_auto_add_agent(visualization_session_id, agent_id)` |
| REST | `POST/GET /sessions/{id}/auto-add-agents`, `DELETE /sessions/{id}/auto-add-agents/{agent_id}` |

The server adds each pushed node to the stored session itself before
broadcasting, and records the addition in the session activity log under the
actor `auto-add-agent:<agent_id>`, once per change however many browsers are
open.

Example: an agent with `node_types=["Actor"]` on the session you are viewing adds
every newly created Actor node into that view as it appears, without disturbing
the nodes already on the canvas.

## Limitations (PoC)

- **In-memory delivery queue**: Events are delivered through an in-memory queue,
  lost on restart. (AgentRun *history* is recorded durably — see above — but the
  delivery queue itself is not yet wired to the durable store.)
- **No guaranteed delivery**: Failed events are dropped after retries
- **Per-instance delivery**: the queue is per process, and so is delivery.
  `PostgresGraphPersistenceBackend` declares `change_notification`, so a
  second instance is refreshed by another instance's write and emits these
  events too, stamped with the `external-change` origin. That origin is a
  label, not a brake: the only thing that acts on it is a subscription's own
  `ignore_origins`, so both consequences below are opt-out rather than
  handled.
  - A webhook subscription is delivered **once per instance** for a change
    reported as named entities — once by the writer, and once by each instance
    told about it. With ten instances that is ten deliveries, not two.
  - A change the backend could not describe is the exception: a whole-graph
    save, or a batch too large to fit the announcement, arrives as
    `unknown()`, and `apply_external_change` answers that with a reload, which
    emits nothing. Those are delivered once, by the writer alone.
  - An agent that answers a change by writing **can** bounce it between
    instances, exactly as the `event_origin` note above warns. Listing
    `external-change` in the agent subscription's `ignore_origins` is what
    stops it.

  Delivering exactly once across instances, and making the origin act by
  default rather than by configuration, are both separate work.
- **Simple filtering**: No complex query expressions

## Future Enhancements

The following are planned but not implemented:
- Persistent event queue with durability guarantees — the seam these will
  implement (durable queue/job state, retries, dead-letter, restart recovery) is
  specified in [`DURABLE_EXECUTION_CONTRACT.md`](DURABLE_EXECUTION_CONTRACT.md)
- Advanced filtering with query expressions
- Event replay and debugging tools

### Federated Event Matching

By default, subscriptions are **local-only** for backward compatibility.

To include federated changes in subscriptions, set:

```json
{
  "filters": {
    "federation": {
      "scope": "local_and_federated",
      "include_graph_ids": ["esam-main"],
      "max_distance": 1
    }
  }
}
```

When omitted, `scope` defaults to `local_only`.

Federated cache updates emitted by the sync engine use `origin.event_origin = "federation-sync"` for both node and edge events.

### User function graph-change triggers

Enabled functions can react to node transitions through a version 6 manifest.
Their graph binding, predicates, delivery and loop prevention are described in
[the user function contract](USER_FUNCTION_CONTRACT.md#version-6-graph-change-triggers).
These triggers project declared, non-sensitive fields from the event snapshots
shown above and do not require an EventSubscription node.
