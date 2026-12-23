# Federated Graph Design

## Overview

The service supports one active local graph and can federate with other graph instances, while keeping the user workflow simple and stable. The federation implementation follows the hybrid local-cache model described below (Option C).

The local graph is the authoritative source. External graphs are fetched on startup and on a configurable sync interval, then cached locally. Search and traversal merge local and cached results. See the **Practical verification guide** at the bottom of this document to validate the current implementation.

Three interaction modes are supported:

- GUI (web)
- MCP tools
- Direct file (`graph.json`)

## Design goals

- Administrators define external graph connections through startup configuration only — not via GUI or chat.
- End-user workflows remain unchanged: they still work in “their graph”, but search/analysis can include connected graphs.
- Ownership and distance are explicit (local graph vs external graph, 1 hop, 2 hops, etc.).
- Different capabilities per external graph endpoint:
  - file URL (`graph.json`) = read-only
  - MCP endpoint = read/write depending on credentials and policy
  - GUI URL = informational/deep-link only
- Instability when one or more external graphs are unavailable does not affect local operations.
- Controlled federation depth (max number of hops).
- Subscriptions can optionally include federated changes.

## Non-goals

- Full distributed transactions across graphs.
- Guaranteed real-time consistency between all connected graphs.
- GUI/chat users modifying federation topology at runtime.

## Design alternatives

### Option A: Live federation only (query remote on every request)

**How it works:** all searches/traversals call remote endpoints in real time.

**Pros**
- Always freshest data.
- No local cache complexity.

**Cons**
- High latency and cascading failures.
- Complex timeout behavior.
- Poor UX when remote graphs are intermittently down.

### Option B: Full replication (copy all remote graphs locally)

**How it works:** external graphs are fully cloned into local storage.

**Pros**
- Fast local query performance.
- Strong resilience during remote downtime.

**Cons**
- Heavy storage and sync cost.
- Harder data ownership boundaries.
- Higher risk of stale or conflicting data.

### Option C (recommended): Hybrid federation with selective local cache + adoption

**How it works:**
- Keep local graph authoritative for local nodes.
- Cache external nodes/edges with provenance metadata.
- Support node adoption/clone into local graph when linking requires local ownership.
- Query planner combines local + cached + optional live remote enrichment.

**Pros**
- Balanced resilience, performance, and freshness.
- External outages degrade gracefully.
- Supports read-only and read/write remote interaction models.

**Cons**
- Requires sync orchestration and provenance tracking.

## Recommended architecture

### 1. Federation configuration file (startup-only)

Add a dedicated config file, for example `config/default/federation_config.json`:

```json
{
  "federation": {
    "enabled": true,
    "max_traversal_depth": 2,
    "default_timeout_ms": 1200,
    "allow_live_remote_enrichment": true,
    "graphs": [
      {
        "graph_id": "esam-main",
        "display_name": "eSam Federation Graph",
        "enabled": true,
        "trust_level": "partner",
        "max_depth_override": 1,
        "endpoints": {
          "graph_json_url": "https://esam.example/graph.json",
          "mcp_url": "https://esam.example/mcp",
          "gui_url": "https://esam.example/web/"
        },
        "capabilities": {
          "allow_read": true,
          "allow_write": false,
          "allow_adopt": true
        },
        "sync": {
          "mode": "scheduled",
          "interval_seconds": 300,
          "on_startup": true,
          "on_demand": true
        },
        "auth": {
          "type": "bearer",
          "env_token": "ESAM_MCP_TOKEN"
        }
      }
    ]
  }
}
```

Rules:
- Loaded at startup only, together with every environment variable it names.
  Adding, removing or rotating a key, changing a mode or flipping a switch takes
  effect on the next restart.
- Not editable via GUI/chat/MCP assistant tools.
- Invalid or unreachable entries become `degraded` state, not fatal startup errors.

### 1a. Access: switch, read-only rule, publishing modes, outbound auth

**The switch.** `federation.enabled` is the single switch for both directions.
When it is `false` (the default, and the result of a missing or invalid config
file) no outbound sync runs — not at startup, not on schedule, not through
`POST /federation/sync` — and the federation read route does not exist,
whatever keys are configured and whatever their environment variables hold: a
request to it is answered like any unknown path (`404`, or `401` from instance
auth when that is on and the request lacks instance credentials). A federation
key is never accepted.
Configuring keys never enables anything. The publishing side has its own
`federation.publish.enabled` (default `false`), so an instance can consume other
graphs without publishing its own; the master switch still wins.

**Read-only.** Federation never writes to a remote graph, and no federation
credential can write to this one:

- The consuming side only issues `GET` to `graph_json_url`.
- A federation key authenticates exactly one thing: `GET`/`HEAD` on
  `/federation/v1/graph`. Instance auth still guards every other route and method,
  where a federation key is not a valid credential.
- A graph entry with `capabilities.allow_write: true` is disabled at load, with a
  warning naming the graph; the rest of the config still loads.

**Publishing side.** While both switches are on, the instance serves its graph at
`GET /federation/v1/graph` as `{"nodes": [...], "edges": [...]}`. Nodes of
system-category types (subscriptions, agents, saved views and other instance
configuration) and every edge touching one are withheld, and each served node has
its type's schema-declared `sensitive_fields` paths removed. A consumer puts
this URL in its `graph_json_url`; do not hand out `/export_graph` with the
instance's own bearer token, which also opens the write routes and MCP.
`federation.publish.access` selects who may read it. Key values never appear in
the file; the config names the environment variable that holds each.

(a) `open` — read-only without a key, for material meant to be public. Startup
logs a warning naming the mode.

```json
{
  "federation": {
    "enabled": true,
    "publish": { "enabled": true, "access": "open" }
  }
}
```

(b) `shared_token` — every consumer presents the same token. Revoking one consumer
means rotating the token for all of them. If the variable is unset or empty,
publishing is off (it never falls back to `open`).

```json
{
  "federation": {
    "enabled": true,
    "publish": {
      "enabled": true,
      "access": "shared_token",
      "shared_token_env": "FEDERATION_PUBLISH_TOKEN"
    }
  }
}
```

(c) `per_consumer` (the default `access`) — each consuming graph has its own
entry and token, is logged by name and can be revoked alone.

```json
{
  "federation": {
    "enabled": true,
    "publish": {
      "enabled": true,
      "access": "per_consumer",
      "graph_id": "methods",
      "consumers": [
        {
          "consumer_id": "partner-metadata-graph",
          "name": "Partner metadata graph",
          "purpose": "Reference links from statistical domains to our method nodes",
          "token_env": "FEDERATION_KEY_PARTNER_METADATA",
          "expires_at": "2027-06-30T00:00:00Z",
          "enabled": true
        }
      ]
    }
  }
}
```

Load-time rules for `per_consumer`: a consumer whose variable is unset or empty is
skipped and logged by `consumer_id`; two consumers whose variables hold the same
value are both skipped (the usage log could not tell them apart); a repeated
`consumer_id` skips every entry with it; no consumers at all means every request
is refused. In `shared_token` and `per_consumer` modes a key equal to the
instance's own bearer token or password is refused at load; in `external` mode the
installed provider owns its keys and must keep them apart from instance
credentials itself. An unknown `access` value turns publishing off.

Generate keys with at least 256 bits from a CSPRNG, for example
`python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.

**Verifying a key.** The route accepts `Authorization: Bearer <key>` or
`X-API-Key: <key>`; both present with different values is refused. Keys are
compared with `hmac.compare_digest`, in `per_consumer` mode against every loaded
consumer, disabled and expired ones included, before deciding. After a match a
consumer with `enabled: false` is refused, then one whose `expires_at` has passed.
Every refusal is `401` with the same fixed body: it does not say whether a key was
unknown, disabled or expired. Revoking a consumer means removing its entry (or
setting `enabled: false`, or unsetting its variable) and restarting.

**Fetch log.** Every request to the route, served or not, logs one record from
`backend.federation.publish` with `event` `federation.fetch`, `consumer_id`
(`open` in mode (a), `shared` in mode (b), the matched consumer in (c), also when
refused as disabled or expired, `unauthenticated` when nothing matched),
`graph_id` (`publish.graph_id`, default `local`), `outcome` (`served`,
`refused_auth`, `refused_disabled`, `refused_expired`, or `error` when a matched
key's request failed reading the graph and got `500`), node and edge counts when
served, `timestamp` and `request_id`. It never contains the key, any part of it or
the auth headers, and does not log the client IP. A provider that raises or returns
anything but a `FederationAuthResult` is a `401` refusal (`refused_auth`).

**External auth.** An instance behind an external authentication layer can
manage consumers and keys there instead of in this file: set
`publish.access` to `external` and install a key provider through runtime
extensions. The provider implements `FederationKeyProvider` from
`backend/federation/publish.py`: `authenticate(presented)` receives the presented
key (or `None`) and returns a `FederationAuthResult(consumer_id, outcome)` using
the outcomes above. The core keeps the single route, read-only enforcement and
the fetch log; with `external` and no provider installed, or a provider that
raises, every request is refused. The core ships no external provider.

```python
from backend.runtime.extensions import RuntimeExtensions

app = create_app(
    config, runtime_extensions=RuntimeExtensions(federation_key_provider=my_provider)
)
```

**Consuming side (outbound auth).** For each enabled entry in `graphs[]`:

| `auth.type` | Header sent on every sync |
|---|---|
| `none` | none |
| `bearer` | `Authorization: Bearer <value of the variable named in env_token>` |
| `api_key` | `X-API-Key: <value of the variable named in env_token>` |

If `auth.type` is `bearer` or `api_key` and `env_token` is absent or names an
unset or empty variable, the graph is skipped: no request is sent, its status is
`disabled` with `last_error` `missing_credential`, and one warning names the
graph and the variable, never a value. Redirects are not followed, so a key is
never sent on to a second host.

Everyone who can search a consuming instance can read every graph it federates:
a key is issued to a consuming graph, not to a person.

### 2. Canonical provenance model

Add provenance fields for all federated entities:

- `origin_graph_id` (where entity was created)
- `origin_node_id` / `origin_edge_id`
- `federation_distance` (0 = local, 1 = directly connected graph, etc.)
- `federation_path` (graph chain used to discover entity)
- `sync_state` (`fresh`, `stale`, `unreachable`)
- `last_synced_at`

This allows explicit labeling in UI, filtering in API, and safe merge behavior.

### 3. Node adoption / clone mechanism

When users need to create local links to an external node:

- Create a **local adopted node** with stable reference to source:
  - `adopted_from.graph_id`
  - `adopted_from.node_id`
  - `adopted_from.version_hash` (if available)
- Keep adopted node editable only according to policy.
- Preserve a link type like `FEDERATED_REF` or `ADOPTED_FROM`.

This avoids direct hard dependencies on remote write availability while enabling rich local modeling.

### 4. Federation query planner

For search/analysis requests:

1. Query local graph first.
2. Merge cached federated results up to allowed depth.
3. Optionally enrich with live remote calls if enabled and within timeout budget.
4. Return partial results with source metadata and warning flags.

Planner controls:
- Depth budget (global + per-graph override)
- Timeout budget per remote
- Max remote fan-out to avoid explosion
- Circuit breaker state per remote graph

### 5. Sync engine

Support multiple triggers:

- Startup sync (`on_startup`)
- Scheduled sync (`interval_seconds`)
- On-demand sync (admin/API internal trigger)

Behaviors:
- Incremental sync when remote supports watermark/etag.
- Fallback full fetch when needed.
- Store cache snapshot locally for offline reads.
- Never block user operations on sync failures.

### 6. Resilience and stability patterns

Mandatory controls:

- Strict timeout per remote call.
- Circuit breaker with cooldown.
- Retry with jitter (small bounded attempts).
- Bounded queue for sync jobs.
- “Last known good” cache serving.
- Health state per graph: `healthy`, `degraded`, `offline`.

If a remote graph is down:
- Continue serving local and cached data.
- Mark affected results as stale.
- Emit operational telemetry and warning banners (admin-visible).

### 7. Subscription model extension

Extend subscription filters with federation scope:

```json
{
  "filters": {
    "federation": {
      "scope": "local_and_federated",
      "include_graph_ids": ["esam-main"],
      "max_distance": 1,
      "event_sources": ["sync", "live_remote"]
    }
  }
}
```

Principles:
- Default remains local-only for backwards compatibility.
- Federated events are opt-in.
- Event payload must include origin graph metadata.

### 8. UX requirements (important)

Even though federation is transparent, users must see provenance:

- Node badge: `Local` / `External: <graph>`.
- Distance badge: `0`, `1`, `2` hops.
- Filter toggles: local only / include external.
- Search results grouped by source graph.
- Detail panel shows sync freshness and source links (GUI/MCP/file).
- An explicit way to open a remote node in its own graph (see "Teleport navigation
  contract"); implemented in the result list and the node context menu.

## Teleport navigation contract

Federated search puts remote nodes next to local ones; teleport is the
navigation step back to the graph that owns a node. The contract below is open
core. Hosted routing and authorization — resolving a tenant-visible route and
deciding whether a caller may reach a deployment — live in the SaaS layer and
consume this contract.

### Resolution

`POST /api/federation/teleport` takes a `node_id` (local or federated), plus an
optional `session_id` and `search_query` to carry along. Resolution lives in
`backend/federation/teleport.py` and is pure: it reads the provenance the
federation cache already stamps on a node, the graph's configuration and cache
health, and the caller's already-evaluated graph-access narrowing. It makes no
authorization decision of its own.

A node's owning graph is decided by one field, `metadata.origin_graph_id` — the
same field `access.node_graph_id` narrows graph visibility on. A local node
carries none, so the local and federated paths classify a node off one piece of
provenance rather than each keeping its own notion.

The response's `status` is one of:

| `status` | Meaning | `route` |
|---|---|---|
| `ok` | Remote, visible, and a route was built | yes |
| `local` | This graph owns the node; there is nowhere to go | no |
| `permission_denied` | The caller's narrowing does not admit the source graph | no |
| `graph_unavailable` | Cannot be opened; `reason` says why (see below) | no |
| `unknown_node` | No local or cached node by that id | no |

### The four defined behaviours

- **Permission denial.** Visibility is checked before any endpoint or graph field
  is read, so a denied response carries no route, no endpoint, no graph id, no
  graph name and no node id, and a single `reason` (`not_visible`) that does not
  say whether the node was local or remote — a reason that distinguished the two
  would tell a caller probing ids that a graph they cannot see exists. It is a
  status the UI renders, not a `403`: the request itself was allowed, only this
  one graph is not visible. Visibility is decided **before the node is known to
  exist**, so every id naming a graph the narrowing excludes gets the identical
  answer — answering "no such node" for an invisible graph while answering
  "denied" for a visible one would confirm which graphs are configured and
  synced to anyone able to probe ids.

  That requires a graph id for a node that was not found, which has no metadata
  to read. A cached federated node's id *is*
  `federated::<graph_id>::<origin_node_id>`, so the id itself supplies it:
  `teleport.parse_federated_node_id` reads the graph back out, and
  `FederationManager._build_cache` composes ids with the matching builder so the
  format has one owner. A node's own `origin_graph_id` still wins where it has
  one, which is what makes an adoption reference stub resolve to its source
  graph. A caller who *may* see the graph can still be told `unknown_node`,
  which tells them nothing they could not already learn.
- **Unavailable graph.** A `reason` distinguishes `graph_disabled`,
  `graph_unreachable`, `no_gui_url_configured`, `gui_url_not_absolute`,
  `graph_not_configured` and `no_origin_node_id`. The graph *is* named here,
  because a caller who reaches this state is already entitled to see it.
  `gui_url_not_absolute` covers a `gui_url` that is not an absolute `http(s)`
  URL. Without a scheme and host a browser resolves it against the *caller's*
  own origin, so the user would confirm leaving for another deployment and land
  back on their own at a bogus path. A scheme such as `javascript:`, `file:` or
  `data:` is refused for a sharper reason: carrying a host makes it parse as
  absolute, and the resolved route is handed to `window.open`, so it would run
  in the caller's origin. `teleport.ROUTE_SCHEMES` is the allowed set, and the
  browser re-checks the scheme before opening rather than trusting one layer.
  Refusing all of these also means `cross_deployment` is a real comparison
  whenever the status is `ok`, rather than an unknown defaulting to `true`.
  Federation being disabled globally lands here too, as `graph_not_configured`.
- **Cross-deployment.** `cross_deployment` compares the scheme, host and port of
  the target `gui_url` against this deployment's own origin, so two graphs served
  as different paths of one deployment are not reported as a hop. That origin is
  `COMMUNITYOVERVIEW_PUBLIC_BASE_URL` and nothing else. Nothing derived from the
  request is used: a request's own host comes from the `Host` header, so a caller
  could otherwise claim the target's origin and suppress the confirmation. A
  deployment that has not configured its public URL therefore has no origin to
  compare and reports **every** hop, which is the safe default — the alternative
  is trusting the caller. Credentials in a configured URL are not part of an
  origin, so two URLs differing only in userinfo are the same deployment.
- **Backlink.** When `COMMUNITYOVERVIEW_PUBLIC_BASE_URL` is set, the response
  carries a `backlink` to this deployment and the outbound route carries
  `from_session`. Standalone deployments do not know their own public URL, so no
  backlink is invented rather than a guessed or `localhost` one being emitted.

### Route parameters

The canonical route is built onto the source graph's configured `gui_url`, and
its fragment is dropped:

The route **owns** the four parameters below. A parameter already on `gui_url`
is kept unless it is one of those four: an owned key is **replaced** when the
route carries a value for it and **removed** when it does not. Replacing rather
than appending matters because the receiving end reads the first value of a
repeated parameter, so appending would let a `gui_url` configured with its own
`node=` shadow the node the route exists to focus. Removing matters because a
configured `q=` or `node=` must not survive into a route that carries none of
its own — above all into a backlink, which addresses no node at all. So do not
configure a default search term on `gui_url` and expect it to survive; it will
not.

| Parameter | Carries | Consumed by this app on arrival |
|---|---|---|
| `node` | The origin node id to focus | Yes — the node is fetched and focused |
| `from_graph` | The name of the graph the visitor came from | Yes — shown as "Opened from &lt;graph&gt;" |
| `q` | The search context to preserve | Yes — prefills the search box |
| `from_session` | The sender's session, to offer a way back | No — carried for the receiving deployment to build a return link; open core does not render a back control |

`from_graph` carries the local graph's *name*, not an id: open core has no graph
id for itself (local is the empty id), and the name is what the receiving end
displays.

So the receiving end is the same contract read in reverse for the three
parameters it acts on, and a route this app hands out is one it can consume.

### UI surfaces

An explicit action, never a change to ordinary navigation:

- The search result list shows a teleport button on a result another graph owns.
  Selecting the result itself still brings it onto the current canvas.
- The node context menu shows **Open in source graph** for a node another graph
  owns. Double-click still opens the node detail dialog.

Both surfaces read provenance through `isFederatedNode` (exported from
`@community-graph/ui-graph-canvas`) and map a resolved status to its outcome
through `frontend/web/src/utils/teleport.js`, so one node cannot offer different
actions in the two places.

## Security and governance

- Credentials for remote MCP stored in environment/secrets, never in graph data.
- Per-graph capability policy (read/adopt); federation is read-only (section 1a).
- Audit log for cross-graph writes and adoptions.
- Optional allowlist for reachable federation domains.

## Implementation status

### Implemented (Phases 0–3)

- Federation config schema and validation (`config/default/federation_config.json`)
- Provenance model: `origin_graph_id`, `federation_distance`, `sync_state`, `last_synced_at`
- Read-only connector for remote `graph.json` fetch
- Local cache store for external snapshots
- Search/traversal merges local + cached results with depth budget enforcement
- Cached nodes keep their remote `aliases` and `subtypes`, so federated search
  matches and ranks them with the same scorer as local search (name, alias, type
  label, tags, subtypes, description, summary)
- Federated search honours the lexical `match_mode` (`substring` or `any_term`)
  the same way local search does
- Provenance metadata in REST and MCP responses
- UI depth selector and source-graph badges
- Startup and scheduled sync with configurable interval
- Timeouts, circuit breaker, per-graph health states (`healthy`/`degraded`/`offline`)
- `GET /federation/status` diagnostics endpoint
- `POST /federation/sync` on-demand sync endpoint
- Node adoption: `POST /api/federation/adopt` clones a federated node into the local graph
- When access narrowing is enabled, batch edge creation checks endpoint visibility
  under the storage lock. User functions
  cannot resolve edge endpoints to federated reference nodes, including by name;
  hidden and missing endpoints receive the same refusal.
- Teleport navigation: `POST /api/federation/teleport` resolves the canonical route from a
  node to the graph that owns it, with permission-denial, unavailable-graph,
  cross-deployment and backlink behaviour defined (see "Teleport navigation contract")
- The demo profile provides local read-only source routes for portfolio references
  (see "Local demo routes")
- Teleport UI: an explicit action in the search result list and the node context menu,
  with ordinary selection and double-click behaviour unchanged
- Inbound `?node=` deep link focuses a node a teleport arrived at
- Federated event subscriptions (`scope: local_and_federated`)
- Access (section 1a): `federation.enabled` switches both directions;
  `capabilities.allow_write: true` disables that graph; publishing route
  `GET /federation/v1/graph` with `open`, `shared_token`, `per_consumer` and
  `external` access modes, constant-time key checks and one `federation.fetch` log
  record per request; system-category nodes and declared sensitive fields are
  withheld from the published graph; outbound `bearer`/`api_key` headers from `env_token`, with a
  graph whose key is missing skipped without a request

### Remaining / future work

- **Phase 4 (MCP federation):** federation is read-only; cross-graph writes are not planned
- **Phase 5 (advanced subscriptions):** live-remote event sources beyond sync-engine events
- **Hosted teleport routing (SaaS):** tenant-visible route resolution and the authorization
  decision behind a cross-deployment hop; consumes the open-core contract above

## Critical acceptance criteria

- Service starts even if configured remote graphs are unreachable.
- Local graph operations remain functional during remote outages.
- All federated results include source graph + distance metadata.
- Depth limits are enforced for both traversal and search expansion.
- Subscription triggers can explicitly include/exclude federated sources.
- Federation topology is not mutable from GUI/chat-assistant/MCP user flows.

## Implementation checklist

- [x] JSON schema for `federation_config.json` + validation tests.
- [x] Connector interface abstraction (`GraphConnector`: file).
- [x] Cache storage design (versioning + TTL + stale markers).
- [x] Query planner merge strategy and ranking adjustments.
- [x] Provenance fields surfaced in API contracts.
- [x] UI labels/filters for provenance and hop count.
- [x] Sync scheduler with resilience primitives.
- [x] Federated subscription schema + compatibility migration.
- [x] Teleport route contract + provenance-driven UI action (open core).
- [ ] MCP connector with scoped credentials (Phase 4).
- [ ] Load/failure testing with multiple simulated remote graphs.



## Practical verification guide (current implementation)

Use this checklist to quickly validate the current Option C baseline in a running environment.

### 1) Configure one remote graph

Update `config/default/federation_config.json` with one enabled graph that exposes `graph_json_url`:

```json
{
  "federation": {
    "enabled": true,
    "max_traversal_depth": 1,
    "default_timeout_ms": 1200,
    "allow_live_remote_enrichment": false,
    "graphs": [
      {
        "graph_id": "esam-main",
        "display_name": "eSam",
        "enabled": true,
        "endpoints": {
          "graph_json_url": "https://example.org/graph.json"
        },
        "sync": {
          "mode": "scheduled",
          "interval_seconds": 300,
          "on_startup": true,
          "on_demand": true
        }
      }
    ]
  }
}
```

### 2) Start the service and verify health

- Check startup health includes federation summary and runtime state.
- Expected: service starts even if remote URL is unavailable.

```bash
curl -s http://localhost:8000/health | jq
```

### 3) Inspect federation runtime status

Verify graph status moves between `healthy` and `degraded` depending on connectivity:

```bash
curl -s http://localhost:8000/federation/status | jq
```

Look for:
- `scheduler_running`
- per-graph `status`
- `last_synced_at` / `last_error`
- `cached_nodes` and `cached_edges`

### 4) Trigger on-demand sync

```bash
curl -s -X POST http://localhost:8000/federation/sync | jq
```

Expected:
- `success: true` when remote source is reachable and valid
- per-graph errors but continued service operation when unavailable

### 5) Validate merged search behavior

Run a search that should match both local and federated cache data:

```bash
curl -s -X POST http://localhost:8000/api/search \
  -H "Content-Type: application/json" \
  -d '{"query":"esam","node_types":["Actor"],"limit":20}' | jq
```

Expected response characteristics:
- local + federated nodes in `nodes`
- `federation.included = true`
- `federation.federated_nodes > 0` when cache contains matches
- federated entities contain provenance metadata (`origin_graph_id`, `is_federated`, etc.)

### 6) Simulate outage behavior

Set an unreachable `graph_json_url`, restart, and verify:
- service still starts
- `/federation/status` reports `degraded` for that graph
- local search still works

### 7) Validate adoption (clone into local graph)

Use one federated node ID from search results and adopt it into local graph:

```bash
curl -s -X POST http://localhost:8000/api/federation/adopt \
  -H "Content-Type: application/json" \
  -d '{"federated_node_id":"federated::esam-main::remote-1","local_name":"Local adopted copy"}' | jq
```

To force another clone even if already adopted:

```bash
curl -s -X POST http://localhost:8000/api/federation/adopt \
  -H "Content-Type: application/json" \
  -d '{"federated_node_id":"federated::esam-main::remote-1","local_name":"Another copy","create_new_copy":true}' | jq
```

Expected:
- `success: true`
- `adopted_node.metadata.is_adopted = true`
- `adopted_node.metadata.adopted_from.origin_graph_id` set
- repeat adoption without `create_new_copy` should return `already_adopted: true`

### 8) Run automated regression checks

```bash
PYTHONPATH=backend:. python -m pytest -q \
  backend/federation/tests/test_config.py \
  backend/federation/tests/test_manager.py \
  backend/service/tests/test_federated_search.py \
  backend/service/tests/test_federated_adoption.py
```

This test set verifies:
- config load/fallback behavior
- manager sync + degraded fallback
- merged local/federated search behavior
- adoption flow for cached federated nodes


### Depth budget enforcement in current baseline

Current implementation enforces federation depth budget during federated cache search merge:
- global `federation.max_traversal_depth`
- optional per-graph `max_depth_override` (effective depth is min of global and override)

Nodes with `metadata.federation_distance` greater than allowed depth are excluded from merged federated search results.

## Runtime depth selector in GUI (user-controlled within admin limits)

A user can now choose the effective federation depth at runtime from the GUI with a vertical selector rendered next to the MiniMap (floor-selector style, levels `1..N`).

### Behavior
- Selector updates a client-side `federationDepth` state (default `1`).
- Search (`/api/search`) sends `federation_depth` and federated cache merge respects this value.
- Chat/UI assistant requests (`/ui/chat`, `/ui/chat/simple`) send `federation_depth` and tool-driven `search_graph` calls inherit that depth.
- Effective depth is always bounded by configured federation limits (`max_traversal_depth` and optional per-graph `max_depth_override`).

### Important constraints
- This does **not** change federation topology or admin policy.
- Topology remains startup-config only (`FEDERATION_FILE` / `config/default/federation_config.json`).
- Runtime depth is only a user query/view lens within configured safety bounds.


### UI/UX adjustments for depth selector and search labels
- Depth selector is now docked adjacent to MiniMap (no overlap) and only rendered when more than one depth level is selectable.
- Selectable levels are derived from installation policy (`max_traversal_depth`, optional explicit `depth_levels`, and enabled graph overrides), not hard-coded UI values.
- Search result labels can include graph prefix (`<GraphName>: <NodeName>`) when multiple graphs are available.
- When only local graph exists, search shows only node names.
- `graph.json` metadata supports `graph_name` for local graph labeling in UI.

- Optional `federation.depth_levels` can define exact selectable levels (e.g. `[1,3,5]`); levels above effective max depth are automatically excluded at runtime.

### Local demo routes

`config/demo/federation_config.json` is a consumer configuration for a local
portfolio graph. It expects the network GUI and federation endpoint on
`http://localhost:8101` and the register on `http://localhost:8102`. Run each
source with its corresponding demo graph and enable open federation publishing
for local use (section 1a); start the sources before the portfolio, or wait for
the next scheduled sync after they become available. Teleport reports the graph
unavailable until its first successful sync. The configuration grants no writes.

The complete portfolio graph is not included in this repository. Supply a
portfolio JSON file containing the federated references and start it with:

```sh
./start-dev.sh --profile demo --data /path/to/portfolio.json
```

Replace the path with your portfolio file. `--data` replaces the active graph
and its journal, so back up any data you want to keep first. The demo profile
selects the federation configuration above; without `--data`, a fresh start
loads the demo risk register and an existing active graph is retained. Existing
`FEDERATION_FILE` or `GRAPH_FEDERATION_CONFIG` settings take precedence. When starting the backend
directly, set `FEDERATION_FILE=config/demo/federation_config.json`.
Adjust the endpoint URLs in a local copy if the source graphs use other addresses;
these loopback URLs are not routes to remote deployments. The portfolio reference
snapshot in `backend/service/tests/fixtures/demo_portfolio_references.json` must
be refreshed when the demo portfolio references change.
