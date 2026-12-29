# Development Guide

This document covers how to build, run, and test the Community Knowledge Graph system.

## Architecture Overview

The system is organized into several packages:

```
backend/
├── core/                # Core graph data structures and storage
├── service/             # GraphService layer, REST API, MCP tools
├── ui/                  # User chat (incl. chat_logic.py) and document analysis
├── llm/                 # LLM provider abstraction and language-policy prompts
├── runtime/             # Request/authorization/config runtime context
├── agents/              # Agent execution and event subscriptions
├── federation/          # Federated graph cache and search
├── skills/              # Skills loader system
└── api_host/            # FastAPI application server
frontend/
├── web/                 # Full web application
├── widget/              # Embeddable widget for ChatGPT etc.
└── xr/                  # WebXR immersive client for Quest headsets (spike)
packages/
└── ui-graph-canvas/     # React component for graph visualization
```

### Key Architectural Principles

**GraphService vs ui separation:**

- **GraphService** handles all graph operations (search, CRUD, statistics). It does NOT make any LLM calls.
- **ui** (ui backend) handles user-facing chat and document analysis. It uses LLM providers (OpenAI/Claude) and routes ALL graph mutations through GraphService.

**Why this separation matters:**

1. **Consistency**: All graph mutations go through GraphService, ensuring validation and proper handling.
2. **Testability**: GraphService can be tested without LLM mocking; ui can be tested with mocked LLM.
3. **Flexibility**: Different frontends (REST, MCP, chat) all use the same GraphService.

```
┌─────────────┐     ┌─────────────┐     ┌─────────────┐
│   REST API  │     │  MCP Tools  │     │     ui      │
│  /api/v1/*  │     │   /mcp/*    │     │    /ui/*    │
└──────┬──────┘     └──────┬──────┘     └──────┬──────┘
       │                   │                   │
       │                   │            ┌──────┴──────┐
       │                   │            │ ChatService │
       │                   │            │ (LLM calls) │
       │                   │            └──────┬──────┘
       │                   │                   │
       └───────────────────┴───────────────────┘
                           │
                    ┌──────┴──────┐
                    │ GraphService │
                    │ (no LLM)     │
                    └──────┬──────┘
                           │
                    ┌──────┴──────┐
                    │ GraphStorage │
                    │   (core)     │
                    └─────────────┘
```

**Authorization seam (reads *and* mutations):**

Every GraphService operation is gated by a pluggable `GraphAuthorizationHook`
(`backend/runtime/authorization.py`). The hook returns an allow/deny decision
plus an optional `GraphAccessNarrowing` that restricts which graphs the request
may see. Both halves are enforced consistently:

- **Reads** deny when disallowed, then hide any node/edge outside the narrowed
  scope (`search_graph`, `get_node_details`, saved views, stats, the custom REST
  interfaces).
- **Mutations** apply the same narrowing to their *target*: `update_node` /
  `batch_update_nodes` / `delete_nodes` / `update_edge` / `delete_edge` / `delete_edges` refuse to touch
  an existing entity the caller could not read (returning the same not-found the
  read paths return; batch deletes fail closed by dropping out-of-scope ids), and
  `add_edge` refuses an endpoint outside scope. So a caller can never mutate or
  destroy data they are not allowed to see. Edge scope is derived from endpoint
  visibility, mirroring the read paths.

The shipped `DefaultGraphAuthorizationHook` is permissive with narrowing
disabled, so file-only/standalone mode is unaffected; the hosted layer swaps in a
hook that narrows per tenant/workspace/graph without forking the core.

### Event System & Agents

Generic mutation policy, execution admission, runtime observation and external
delivery hooks are documented in
[Runtime extension hooks](../docs/RUNTIME_EXTENSION_HOOKS.md), including constructor
registration, standalone defaults and failure behavior.

The system includes an event-driven architecture for webhooks and AI agents:

- **Event System**: Tracks graph mutations (create, update, delete) and dispatches events to subscribers.
  See `docs/EVENT_SUBSCRIPTIONS.md` for details.
- **Agent System**: AI agents that react to graph events or run on a schedule using MCP tools.
  Agents are configured via `Agent` nodes in the graph.
  - **Event-triggered**: an agent links to an `EventSubscription` node that defines which graph mutations fire it.
  - **Schedule-triggered**: an agent's `metadata.schedule` field sets a recurring day + time.
  See `docs/AGENT_SCHEDULING.md` for scheduling details and GCP Cloud Scheduler integration.

### Concurrency & Persistence

The `GraphStorage` layer implements thread-safety and multi-process safety mechanisms:
- **In-memory**: Uses `threading.RLock` to protect shared state.
- **File System**: Uses `fcntl` (Unix) or `msvcrt` (Windows) for file locking.
- **Atomic Writes**: Uses temp-file-and-rename strategy to prevent corruption.

Where the graph is stored is behind `backend/core/storage_backends.py`. Every
backend implements the snapshot contract (load / save the whole graph); one
that declares `incremental_writes` in its capabilities gets a single-entity
mutation as that entity's operation (`upsert_node`, `delete_edge`, …) and, if
it also declares `transactions`, a multi-entity one as an atomic
`apply_batch` — otherwise a multi-entity mutation is still a whole-graph
write. A third capability, `change_notification`, is the backend saying its
store can have another writer: it reports what changed and `GraphStorage`
refreshes the affected entities — the node and edge dictionaries, the
NetworkX graph, the searchable-text cache and the vector index — without a
restart, emitting the ordinary events with `event_origin: external-change`.
A fourth, `store_traversal`, is the backend saying it can answer a
neighbourhood traversal itself: `get_related_nodes` asks the store instead of
walking the in-memory graph. Narrowed reads use the in-memory walk so each
hop enforces node visibility; hidden nodes cannot connect visible results.
The store is used only while it is current —
every write landed, no resync owed — and the in-memory walk remains the
reference and the fallback, so the graph is still loaded into memory today;
what this moves is which copy answers a traversal, which is the step a
later change needs before the resident copy can go.
The default file backend declares the first two and not the last two: a
mutation is one appended line in `graph.journal.ndjson` beside `graph.json`,
folded back into it at a checkpoint (every 100 mutations, on flush, at
shutdown), and one graph file is not a store two instances can share. The
optional `PostgresGraphPersistenceBackend` declares all four, reporting over
the server's own LISTEN/NOTIFY and traversing a level at a time; select it
with `GRAPH_BACKEND=postgres` (see the environment table below). See
`docs/PERSISTENCE_BACKENDS.md` for the contract a backend implements against
— executable as `backend/core/tests/persistence_contract.py`, which every
backend's tests subclass — and `docs/DATA_MANAGEMENT.md` for the journal's
operational meaning.

See `docs/DEPLOYMENT_AND_CONCURRENCY_ANALYSIS.md` for a deep dive.

## Prerequisites

- Python 3.11+
- Node.js 22.12+ (Vitest 5; the production image build needs only 20.19+)
- npm 9+

## Installation

### Python Dependencies

```bash
# Create virtual environment (recommended)
python -m venv venv
source venv/bin/activate  # Linux/Mac
# or: venv\Scripts\activate  # Windows

# Install Python packages (base — runs the full app, including semantic search)
pip install -r backend/requirements.txt

# Optional: ML extras for generating semantic embeddings from text
# (torch + sentence-transformers, CPU-only). Without them, embedding
# generation is skipped gracefully and name-based similarity still works.
pip install -r backend/requirements-ml.txt
```

### JavaScript Dependencies

```bash
# From project root
npm install
```

This installs dependencies for all workspaces (ui-graph-canvas, web, widget, xr).
The `xr` spike is the heaviest of these by a wide margin — `three`,
`@react-three/fiber` and the WebXR emulator bundled with `@react-three/xr` — and
none of it is needed unless you are working on that workspace.

## Running the Server

### Development Mode

```bash
uvicorn backend.api_host.server:get_app --factory --reload --port 8000
```

The server will be available at:
- REST API: http://localhost:8000/api/
- UI Backend (chat): http://localhost:8000/ui/
- MCP endpoint: http://localhost:8000/mcp  (also `/mcp/sse` for legacy SSE clients). The same server supports protocol 2026-07-28 and legacy clients.
- Health check: http://localhost:8000/health

The backend uses the MCP 2.x SDK's `MCPServer` class. One instance registers
the tools, resources, and schema-derived instructions shared by both protocol
generations. Its Streamable HTTP transport serves clients including protocol
2026-07-28 at `/mcp`; its legacy SSE transport is available at `/mcp/sse`.
The mount routes requests to the appropriate transport on that same instance.

A client selects a tool profile with `?tools=core` on either address
(`backend/service/tool_profiles.py`); no parameter or `?tools=full` lists every
tool, and any other value is answered 400 `unknown_tool_profile`. The profile only
filters `tools/list` and adds a note to the instructions. It is not access control:
an unlisted tool still runs, under its normal authorization, when called by name.
A new tool is left out of the core profile unless it is added to `CORE_TOOLS`.

### Production Mode

```bash
uvicorn backend.api_host.server:get_app --factory --host 0.0.0.0 --port 8000
```

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `GRAPH_FILE` | `graph.json`; a relative path resolves to `<repo root>/<path>` when that file exists or the path contains `data/`, else to `backend/<path>`, never the working directory (`start-dev.sh` sets `data/active/graph.json`, the Docker image `/data/graph.json`) | Path to graph data file |
| `EMBEDDINGS_FILE` | `<graph stem>.embeddings.bin` next to the graph | Path to the binary embedding sidecar; a relative value resolves against the graph file's directory |
| `GRAPH_BACKEND` | `file` | Which backend holds the graph: `file` or `postgres`. An unrecognised value fails at boot rather than falling back |
| `GRAPH_POSTGRES_DSN` | *(unset)* | libpq connection string; required when `GRAPH_BACKEND=postgres` |
| `GRAPH_POSTGRES_SCHEMA` | `public` | Schema holding the graph tables; one database can serve several graphs |
| `GRAPH_POSTGRES_POOL_SIZE` | *(backend default)* | Pooled connections per instance, on top of one dedicated `LISTEN` connection; must be at least 1 |
| `GRAPH_POSTGRES_SCOPE` | *(unset)* | Opaque identifier tagging this instance's rows and narrowing the rows it reads (`postgres` only). Unset keeps no scopes apart; set-but-empty, or set without `GRAPH_BACKEND=postgres`, fails at boot. See [PERSISTENCE_BACKENDS.md](../docs/PERSISTENCE_BACKENDS.md) |
| `SESSION_BACKEND` | `file` | `file` or `postgres` (sessions and templates in the graph's schema; needs `GRAPH_BACKEND=postgres` and a pool of at least 2). Moving a scope: `scripts/migrate_sessions_to_postgres.py`, see [PERSISTENCE_BACKENDS.md](../docs/PERSISTENCE_BACKENDS.md) |
| `GRAPH_STAGED_SESSIONS` | `false` | `true` lets the graph backend hold staged sessions' layers (see Staged sessions below); without it no session can be staged and no layer file or table is created. A value that is not a boolean fails at boot. Set it on every instance sharing a store: an instance without it refuses to boot over a store holding staged sessions, and refuses every request naming a session once another instance has staged one (it asks the store at most every 30 seconds) |
| `SESSION_WRITE_MODE_DEFAULT` | `direct` | Write mode of a session created without one: `direct` or `staged`. The web app preselects it in its new-session choice. With `staged` (and `GRAPH_STAGED_SESSIONS`), the web app opened without `?session=` (nor `?node=`, `?collect=`, `?akc=`) creates its starting session with `POST /api/sessions` and no `write_mode`, so this default and the hook decide its mode, as it does for the session it moves to after a delete; until `/ui/capabilities` answers, the browser-made starting id holds graph writes. A refused or failed create keeps the browser-made session, which materialises `direct`. `staged` without `GRAPH_STAGED_SESSIONS=true`, or any other value, fails at boot |
| `EXPORT_REQUIRES_ADMIN` | `false` | `true` makes whole-graph export (`/api/export`, `/api/export/archive`, `/export_graph`) also require the hook's `admin` action (`403` otherwise); `false` lets every reader export. Reported to the web app as `export_requires_admin` in `/ui/capabilities` |
| `SESSION_LAYER_MAX_ENTRIES` | `1000` | Most entries one staged session's layer holds; a staging write that would exceed it is refused with `layer_full`. Anything but up to 18 digits (`+5`, `1_000`, `1e3`), or less than 1, fails at boot |
| `SESSION_MERGE_RECORD_RETENTION_DAYS` | `90` | Days a deleted staged session's merge records are kept before they are purged; while the session exists they are always kept. Purged at start and every 6 hours, at most 10,000 per run, in batches of 500; each purged merge id is logged at INFO, JSON-encoded, with its session id. Anything but up to 18 digits (`+30`, `1_0`, `30.0`), or outside 1 to 36500, fails at boot. Set the same value on every instance sharing a store: each one purges with its own, so the smallest wins |
| `SESSION_EMPTY_RETENTION_HOURS` | `24` | Hours a session that never held nodes, annotations or staged changes may go unchanged and unopened (`GET /api/sessions/{id}` or its stream) before it is deleted; a session that ever held content is never deleted by it. Checked every hour, the first time an hour after start (so browsers have reconnected), at most 500 deletes per run; each delete is re-judged on the stored session in the transaction that deletes it, so a change on any instance keeps the session. A session someone is connected to through the instance running the delete is kept; presence is per instance, so with several instances sharing a store and the default `LocalSessionRouter`, another instance sees only the `opened_at` written at connect and disconnect, and deletes a session viewed elsewhere for longer than the retention (route sessions to one owner, or run one instance, to keep it). `0` keeps such sessions; anything but up to 18 digits, or above 87600, fails at boot |
| `ATTACHMENT_DIR` | `<graph stem>.attachments` next to the graph | Root of the node attachment store. Required for attachments with `GRAPH_BACKEND=postgres` (every instance serving the schema must share it); without it the attachment routes answer `503 attachments_unavailable` |
| `ATTACHMENT_NAMESPACE` | graph file stem, or `pg:<GRAPH_POSTGRES_SCHEMA>` | Separates graphs sharing one attachment root; keep it for the graph's life |
| `ATTACHMENT_BACKEND` | `file` | Attachment store backend; an unrecognised value fails at boot |
| `ATTACHMENT_MAX_FILE_BYTES` | `26214400` (25 MiB) | Largest single file; `0` or less fails at boot |
| `ATTACHMENT_MAX_FILES_PER_NODE` | `10` | Most files on one node; `0` or less fails at boot |
| `ATTACHMENT_MAX_BYTES_PER_NODE` | `104857600` (100 MiB) | Most bytes on one node; `0` or less fails at boot |
| `ATTACHMENT_ALLOWED_TYPES` | every detected type | Comma-separated MIME types narrowing the accepted set; a type the detector does not know, or a value naming no type at all, fails at boot |
| `ATTACHMENT_CONFIRMATION_TTL_SECONDS` | `600` | Lifetime in seconds of a single-use chat confirmation token |
| `ATTACHMENT_PENDING_ACTIONS_PER_TURN` | `5` | Maximum pending actions recorded by one chat turn |
| `ATTACHMENT_PENDING_ACTIONS_MAX` | `1000` | Process-local pending action limit; oldest entries are evicted first |
| `ATTACHMENT_CONVERSATION_STATE_KEY` | random per process | HMAC-SHA-256 key signing chat `conversation_state`. A process serves only `conversation_id`s it minted, so whatever this key, a conversation moving process or outliving a restart gets a new id and, while `ATTACHMENT_CONTENT_ACCESS` is not `off`, counts as tainted (use one worker or sticky routing) |
| `ATTACHMENT_CONVERSATION_STATE_TTL_SECONDS` | `86400` | Age after which a `conversation_state` no longer vouches for a clean conversation |
| `ASSISTANT_ATTACHMENT_ACCESS` | `off` | Attachment tool grant for interactive chat: `off`, `read`, `read_write`. Unknown values fail at boot; an API key override grants no attachment tools |
| `MCP_ATTACHMENT_TOOLS` | `off` | Attachment tools registered in both MCP and `/execute_tool`: `off`, `read`, `read_write`. Unknown values fail at boot. Enabling requires active authentication with no `MCP_AUTH_ENABLED` bypass, or gateway verification with `MCP_GATEWAY_REQUIRED=true`; it is refused while gateway verification lets assertion-less `/mcp` calls through as anonymous |
| `MCP_GATEWAY_ISSUER` | *(unset)* | MCP OAuth gateway issuer (its `PUBLIC_BASE_URL`). Gateway verification is configured when this, `MCP_GATEWAY_AUDIENCE` and `MCP_GATEWAY_JWKS` are all set; setting only some fails at boot |
| `MCP_GATEWAY_AUDIENCE` | *(unset)* | The `aud` this core expects in gateway assertions (the gateway's `GATEWAY_CORE_AUDIENCE`) |
| `MCP_GATEWAY_JWKS` | *(unset)* | Gateway public keys: a file path or an `https://` URL (the gateway's `/.well-known/jwks.json`), loaded at boot (missing or malformed fails the boot) and refetched at most once a minute on an unknown `kid` |
| `MCP_GATEWAY_REQUIRED` | `false` | `true` or `false` (anything else fails at boot); must match the gateway mode. `true` answers an assertion-less `/mcp` call 401 whatever other credential it carries; it needs gateway verification configured and fails at boot with `MCP_AUTH_ENABLED=false` |
| `MCP_GATEWAY_ANONYMOUS_WITH_CORE_AUTH` | `false` | Decision D1 of the [gateway spec](../docs/specs/mcp-oauth-gateway-connector-auth.md). With `MCP_GATEWAY_REQUIRED=false`, `true` lets an assertion-less `/mcp` call with no `Authorization` header through as anonymous even where core Basic or bearer auth is configured (only invoker IAM then keeps direct callers out). Such a caller is read-only: a `tools/call` outside the read tools `/execute_tool` serves without auth (`SAFE_TOOLS`), so every write and attachment tool, is 401. A wrong credential, the Cloud Run ID token included, is 401 either way. `false` keeps the 401 such calls get without a gateway |
| `HISTORY_MAX_EVENTS` | `100000` | Mutation-history records retained (file backend only — a non-file `GRAPH_BACKEND` keeps no history); `0` removes the count cap (age trimming, if configured, still applies) |
| `HISTORY_MAX_AGE_DAYS` | *(unset)* | Drop history records older than this many days (file backend only); unset keeps them regardless of age |
| `API_PREFIX` | `/api` | REST API URL prefix |
| `MCP_NAME` | `community-knowledge-graph` | MCP server name |
| `OPENAI_API_KEY` | - | OpenAI API key (for chat) |
| `ANTHROPIC_API_KEY` | - | Anthropic API key (for chat) |
| `LLM_PROVIDER` | auto-detect | Force LLM provider: `openai` or `claude` |
| `OPENAI_MODEL` | `gpt-4o` | OpenAI model to use |
| `LLM_MAX_TOKENS` | `16000` | Completion token limit for chat and agents (a model profile's `options.max_tokens` takes precedence) |
| `CHAT_MAX_ROUNDS` | `64` | Maximum LLM rounds in a chat tool chain; at the limit, returns a summary of completed tool calls and keeps earlier writes/results. Streaming and non-streaming chains continue after disconnect within this cap. |
| `LLM_TIMEOUT_SECONDS` | `600` | Total deadline per chat model call in seconds (1–86400), including network operations. Chat disables SDK retries and uses a 5 s connect timeout; timeouts use the existing retry/no-answer handling. Other callers retain SDK defaults. |
| `LLM_ENABLE_THINKING` | - | `false` sends `chat_template_kwargs` `enable_thinking=false` on OpenAI-compatible requests |
| `AGENTS_ENABLED` | `false` | Enable the AI agent system |
| `AGENTS_LLM_PROVIDER` | - | LLM provider for agents (`openai` or `claude`) |
| `AGENTS_SCHEDULER_ENABLED` | `false` | Enable in-process time-based scheduler (off for scale-to-zero) |
| `AGENTS_RUN_HISTORY_RETENTION_DAYS` | - (keep forever) | Purge terminal AgentRuns older than this many days (minimum 7); runs left running longer than this are first abandoned (dead-lettered) so they age out too. Decided governance proposals older than this are purged too (pending ones never). See `docs/DURABLE_EXECUTION_CONTRACT.md` §8a |
| `AGENTS_RUN_HISTORY_REDACT_AFTER_DAYS` | - (never) | Strip the content of terminal AgentRuns, and the arguments and apply outcome of decided governance proposals, older than this many days (at most the retention) |
| `AGENTS_RUN_HISTORY_EXPORT_MAX_DAYS` | retention | How far back `GET /agents/runs` reads (at most the retention) |
| `AGENTS_RUN_HISTORY_SWEEP_INTERVAL_HOURS` | `24` | Hours between retention sweeps |
| `AGENTS_WORKSPACE_DIR` | `~/.communityoverview/agent-workspace` | Root the agent's filesystem tools are confined to. Use an absolute path: `~` expands only when the service user has a home directory; any path still relative after expansion resolves against the process's working directory. Must be a directory the service user owns and others cannot write to, or the FS tools refuse it — so prefer a private path over a shared one. It must also not be the service user's home directory or contain it; the filesystem MCP server is then not spawned and the built-in executor serves the workspace. With no override, a uid with no home (a container run as an arbitrary uid) falls back to a per-uid directory under the system temp dir |

`GET /agents/integrations` and the `mcp_integrations` field of
`GET /agents/status` omit integration URLs and subprocess commands. The loader
uses the configured values directly; they are not part of the client response.

### Assistant and agent tools

What each tool family needs and how it behaves with the default configuration.
Agents pick integrations by id (`mcp_integration_ids` on the Agent node);
`MCP_INTEGRATIONS` (a JSON array) replaces the default set below. `WEB` and
`SEARCH` are always served in-process (transport `builtin`): no npm package or
subprocess is started for them, including for a `stdio` entry with a `command`.

| Caller | Tools | Needs | Default status | When it is missing |
|---|---|---|---|---|
| Assistant | Graph read/write (`search_graph`, `get_node_details`, `get_related_nodes`, `find_similar_nodes(_batch)`, `get_graph_stats`, `add_nodes`, `update_node`, delete/archive tools, `list_node_types`, `get_subtypes`, `get_type_conventions`, `get_schema`, `get_presentation`, `list_visualization_sessions`), system-node create tools, `propose_new_node`, `mark_nodes`, `clear_visualization`, `present_form` | `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` | Working | The chat replies with the name of the missing key variable |
| Assistant | View-session tools (layout, groups, annotations, sticky notes) | Chat attached to a visualization session | Working | Not offered |
| Assistant | `save_collection_response` | An active collection | Working | Not offered outside collection mode |
| Assistant | Attachment tools | `ATTACHMENT_CONTENT_ACCESS` and `ASSISTANT_ATTACHMENT_ACCESS` | Off by default | Not offered |
| Assistant | Web search | — | **Not available**: the assistant has no web search or fetch tool | — |
| Agent | `GRAPH__*` | The service's own MCP endpoint | Working | — |
| Agent | `WEB__fetch` | Outbound HTTP (built-in executor; no subprocess) | Working | Fetch errors are returned to the agent |
| Agent | `FS__read_file`, `FS__read_text_file`, `FS__list_directory`, `FS__write_file` | `npx` and the official `@modelcontextprotocol/server-filesystem` server, rooted at `AGENTS_WORKSPACE_DIR` | Working; the server runs when `npx` can start it, otherwise the built-in executor serves the same workspace (the backend image ships no Node.js, so it uses the built-in one) | An `FS` entry in `MCP_INTEGRATIONS` must be exactly `npx -y @modelcontextprotocol/server-filesystem@<pinned> <workspace>` with no `env`; anything else (another program, package, root or added directory) is refused: the integration is disabled and the agent's prompt names the reason |
| Agent | `SEARCH__search` (Brave Search) | `BRAVE_API_KEY` and outbound HTTP (built-in executor; no subprocess) | **Off by default**: registered only when the key is set | The agent's prompt names the integration as unavailable and why, and the run logs a warning |

Only the four `FS__` tools above are offered from the filesystem server: the
autonomy gate classifies tools by name, so a server tool it does not know (for
example `edit_file`) is never offered to an agent.

## Building Frontend

### UI Graph Canvas Component

```bash
cd packages/ui-graph-canvas
npm run build
```

### Web Application

```bash
cd frontend/web
npm run build
```

Built files output to `dist/`.

### Widget

```bash
cd frontend/widget
npm run build
```

## Testing

### Python Tests

#### Unit Tests

```bash
# Run all Python tests
python -m pytest backend

# The same suite across every CPU core (pytest-xdist, in requirements-dev.txt);
# what CI runs, and several times faster than the serial run above
python -m pytest backend -n auto

# Run specific test file
pytest backend/service/tests/test_integration_rest_vs_mcp.py

# Run with verbose output
pytest -v backend
```

#### Integration Tests (REST vs MCP)

These tests verify that REST API and MCP tools produce identical results:

```bash
pytest backend/service/tests/test_integration_rest_vs_mcp.py -v
```

#### UI Backend Tests

These tests verify chat and document upload functionality:

```bash
# Run ui unit tests
pytest backend/ui/tests/ -v

# Run ui integration tests (with full app stack)
pytest backend/api_host/tests/test_ui_backend_integration.py -v
```

The ui tests use mocked LLM providers to verify:
- Tool calls are routed through GraphService
- Graph mutations persist correctly
- Document upload and extraction work

### JavaScript Tests

#### UI Graph Canvas Tests

```bash
cd packages/ui-graph-canvas
npm test
```

#### Widget Tests

```bash
cd frontend/widget
npm test
```

Tests include:
- `mcpClient.test.js` - MCP client module tests
- `Widget.test.jsx` - Widget component tests with mocked MCP

#### Web App Tests

```bash
cd frontend/web
npm test
```

Tests include:
- `ChatPanel.test.jsx` - ChatPanel component tests with mocked API

#### Playwright E2E Tests (Web App)

```bash
cd frontend/web

# Install Playwright browsers (first time)
npx playwright install chromium

# Run e2e tests
npm run test:e2e
```

E2E tests include:
- `smoke.spec.js` - Desktop shell: header, search-to-canvas, toolbar node
  creation, Settings stats
- `chat.spec.js` - Desktop chat panel; every `/ui/chat` call is answered by
  `page.route`, so no request reaches an LLM provider
- `shared-session.spec.js` - Two browser contexts in one shared session
  (presence, node and note fan-out, move sync, delete warning)
- `staged-session.spec.js` - Staged sessions: create, edit, review a conflict,
  merge, discard; live updates to a second participant; a deleted staged
  session replaced by a staged one; direct → staged switch. The backend
  Playwright starts runs with `GRAPH_STAGED_SESSIONS=true` for it
- `mobile-smoke.spec.js` - Phone-viewport smoke tests (see below)

The e2e graph file starts empty, so the desktop specs seed the nodes they need
through `POST /api/nodes` (helpers in `tests/e2e/helpers.js`). In CI,
`mobile-smoke.spec.js` runs in the non-required `mobile-e2e` job and the desktop
specs (every spec the `chromium` project selects) run in the non-required
`desktop-e2e` job. Tests marked
`test.fixme` pin a known product defect and name the tracking item.

Playwright starts the backend and the vite dev server itself (the `webServer`
block in `playwright.config.js`), so no server needs to be running first. If one
already is, Playwright reuses it rather than starting its own — which also means
the `env` block (placeholder API key, throwaway graph file) does not apply, so a
hand-started dev server keeps its own key and its e2e nodes land in its own
graph. Stop it first to get the isolated setup; `CI=1` does not help, it just
makes Playwright refuse to start against an occupied port.

The mobile and chat specs require the backend to report an LLM as available,
because the chat panel does not mount otherwise. Against a reused backend with no API key
configured they fail at startup rather than half-passing.

Scripted demo videos (WebM/mp4, poster, en/sv WebVTT captions) are recorded
with the same Playwright install by `tools/demo-recording/`; see its README.

#### Mobile smoke tests

`mobile-smoke.spec.js` runs under two extra projects, `mobile-iphone`
(iPhone 13, 390px) and `mobile-pixel` (Pixel 7, 412px). Both emulate touch and
a coarse pointer, which is what the app's own mobile behaviour keys off, and
both run on Chromium — the long-press assertion drives real touch events over
CDP, which only Chromium exposes.

```bash
cd frontend/web
npx playwright test tests/e2e/mobile-smoke.spec.js --project=mobile-iphone --project=mobile-pixel
```

The specs cover the app loading inside the viewport width, the hamburger
opening the session drawer, creating a node from the toolbox, a long-press on
that node opening its context menu, and the chat composer staying on screen.
The desktop `chromium` project skips them, and they skip every other spec.

The viewport check measures both edges and excludes surfaces listed in
`KNOWN_RIGHT_OVERFLOW` / `KNOWN_LEFT_OVERFLOW` at the top of the spec, which
already hang off a phone viewport. The lists are per-edge on purpose: exempting
a subtree from both edges costs more coverage than the break it silences.
Removing an entry once the surface is fixed turns the check back on for it.

### E2E Tests with Live Backend

These tests run against a live server using real HTTP requests:

```bash
# Option 1: Script starts server, runs tests, stops server
./scripts/test-e2e.sh

# Option 2: Run against an already-running server
./scripts/test-e2e.sh --no-server

# Option 3: Run against custom server URL
E2E_SERVER_URL=http://localhost:8080 ./scripts/test-e2e.sh --no-server
```

### Running All Tests

```bash
# Python tests
python -m pytest backend

# JavaScript tests (all packages)
npm test

# E2E tests
./scripts/test-e2e.sh
```

### Measuring Coverage

Coverage is measured on demand, not gated: there is no threshold and no CI
check, and reports (`coverage/`, `.coverage`) are gitignored. For the backend,
`pytest-cov` comes with `requirements-dev.txt`; point the suite at a scratch
PostgreSQL database with `CO_REQUIRE_POSTGRES=1` and `CO_TEST_POSTGRES_DSN`
(as CI does) so the PostgreSQL backend paths count instead of skipping, then
run `python -m pytest backend -q --cov=backend --cov-branch --cov-report=term-missing`.
A pytest process that never imports the `--cov` target (a narrow target with a
test subset, or an xdist worker that drew none of the tests importing it) ends
with coverage's "No data was collected" warning; there was no data to lose, and
the full `--cov=backend` run prints none.

Python subprocesses the tests start are measured too (`[tool.coverage.run]
patch = ["subprocess"]` in `pyproject.toml`), except the two isolated children,
which coverage cannot reach without loosening the isolation they exist for:

- **`backend/core/attachment_extract.py`** — the extraction worker starts as
  `python -I` with an empty environment, so coverage's configuration never
  reaches it, and it sets `RLIMIT_FSIZE` to zero, so it could not write a data
  file anyway. `_worker_main` and `_apply_resource_limits` run only there.
  The format extractors run there too whenever a test goes through
  `extract()`, so their figures show only what tests call in the test process:
  `_Collector` and `_bounded_join` directly, and `_extract_in_process` with a
  single DOCX file of paragraphs, which reaches `_extract_docx` but not its
  table path. The text, PDF, XLSX, PPTX and ODF extractors read as unrun
  although tests exercise each of them through `extract()`. The parent side
  (`_run_worker`, `_exchange_posix`, `_from_wire`) runs in the test process
  and is measured normally; `_exchange_threads` is the non-POSIX path and does
  not run on Linux at all.
- **`backend/functions/sandbox.py`** — the supervisor starts as `python -I -S`,
  so no `.pth` hook runs and coverage is not importable, and its forked child
  then applies Landlock and seccomp and replaces itself with `execve`. The
  supervisor tests start their harness the same way, so `main`, `supervise`,
  `probe` and the code only they reach (`_child`, `_reap_all`, `_read_all`,
  `_report`, `_redirect_standard_streams`, `apply_rlimits`, `apply_seccomp`)
  read as unrun. `confine` and `apply_landlock` count only from in-process
  tests that stub the system calls.

Read those two modules' figures as covering the code that runs in the test
process or in a measured subprocess, and judge the child code by its tests.

Each JavaScript workspace (`packages/ui-graph-canvas`, `frontend/web`,
`frontend/widget`, `frontend/xr`) has `npm run test:coverage`, which runs
vitest with the v8 provider and writes a report to that workspace's
`coverage/`.

### Continuous Integration

`.github/workflows/ci.yml` runs three test jobs on every push and pull request,
kept separate so a failure points at the layer that broke:

- **Backend tests** — `pytest backend/ -q -n auto` on the base (ML-free) requirements.
  Semantic search and chat use their mock/fallback paths, so no embedding model
  is downloaded in CI.
- **Frontend tests** — `npm run test:unit` across the web, widget, canvas, and xr
  workspaces. Playwright e2e is intentionally excluded from the required path.
  Dependencies install with `npm ci` against the tracked root `package-lock.json`
  so the workspace tree is reproducible run-to-run (cached via `setup-node`).
- **Gateway tests** — the MCP OAuth gateway suite, run in isolation with its own
  pinned dependencies.

Two lint jobs (`Python lint (ruff)` and `Frontend lint (eslint + prettier)`) run
alongside them, and two further jobs are **non-required**:

- **Mobile e2e (non-required)** — `mobile-smoke.spec.js` on the `mobile-iphone`
  and `mobile-pixel` projects. It carries no gate job, is not part of branch
  protection, and is not in the build job's `needs`, so a mobile regression is
  reported without blocking a merge or a release. Like the test jobs it is
  gated on `detect-changes`, so a docs-only PR skips it. On failure the run
  uploads the Playwright HTML report as the `mobile-e2e-report` artifact.
- **Desktop e2e (non-required)** — every spec the `chromium` project selects
  (`smoke.spec.js`, `chat.spec.js`, `shared-session.spec.js`), on the same
  non-required terms and the same `detect-changes`/draft gating as Mobile e2e.
  On failure it uploads the `desktop-e2e-report` artifact.

The Docker build/publish job runs only on `preview`/`prod` pushes (and version
tags) and depends on the three test jobs. `main` is the integration branch:
pushes to it run the tests but publish no image.

## API Reference

### REST API Endpoints

The default API prefix is `/api` (configurable via `API_PREFIX`).

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/api/search` | Search nodes |
| POST | `/api/functions/{function_id}/webhook` | Run with the graph-bound function bearer token and JSON input, or multipart JSON input plus run-scoped files for version 3 or later functions (see User Function Contract §12) |
| PUT | `/api/functions/{function_id}/webhook-settings` | Graph admin sets `enabled` and `allow_write` |
| POST | `/api/functions/{function_id}/invoke` | Manually run an enabled operator function; accepts `input`, optional `correlation_id`, and `Idempotency-Key`; returns a run record; version 4 session-targeted functions require the staged-session header (see *Manual user functions*) |
| GET | `/api/functions` | The installed or enabled functions the caller administers, each with its validation `state` (`invalid`, `not_enabled`, `disabled`, `ready`), `error`, `missing_grants`, `open_circuits` and, unless invalid, `accepts_empty_input` (see *User-function dry runs and replay*) |
| POST | `/api/functions/{function_id}/dry-run` | Run without making any write: `trigger` (default `manual`), `input`, and for `graph_change` either `entity` or `delivery_id`. Returns the run record plus `proposed_writes` |
| GET | `/api/functions/{function_id}/deliveries` | Function admin lists graph-change deliveries, newest first, without graph content; optional `state` and `limit` (default 100, at most 500) |
| POST | `/api/functions/{function_id}/deliveries/{delivery_id}/replay` | Function admin queues a failed or skipped delivery again. `202` with the new delivery, the same one when repeated; `409` when the delivery has not failed or the function cannot run |
| GET | `/api/functions/{function_id}/controls` | Function admin reads the kill switch, circuits and recent control actions (see *User-function operator controls*) |
| PUT | `/api/functions/{function_id}/controls` | Function admin sets `disabled`, with an optional `reason`; disabling cancels running runs |
| POST | `/api/functions/{function_id}/circuit/reset` | Function admin closes the function's open circuits; optional `reason` |
| POST | `/api/functions/{function_id}/runs/{run_id}/cancel` | The run's invoker or a function admin cancels a running run; optional `reason`. `202` with the run record; `409` when it is not running in this process |
| GET | `/api/nodes/{id}` | Get node details |
| POST | `/api/nodes/{id}/related` | Get related nodes |
| POST | `/api/nodes` | Add nodes and edges (`expect_absent` optional; see *Entity revisions*) |
| PATCH | `/api/nodes/{id}` | Update a node (`expected_revision` optional) |
| DELETE | `/api/nodes` | Delete nodes (`expected_revisions` optional) |
| POST | `/api/nodes/archive` | Archive/unarchive nodes (`archived` flag; hide-by-default vs. permanent delete) |
| GET | `/api/nodes/{id}/attachments` | List a node's attached files: `{attachments, limits, uploads_allowed}`. A `federated::` node lists empty with `uploads_allowed: false`. See [Node attachments](#node-attachments) |
| POST | `/api/nodes/{id}/attachments?filename=<name>` | Attach one file; the body is the raw bytes (not multipart). `201` with the new record. Refusals: `413 attachment_too_large`, `409 node_attachment_limit`, `415 unsupported_attachment_type`, `422 attachments_not_allowed`, `422 federated_node`, `409 node_archived`. MCP tool `add_node_attachment` stores up to 3,000,000 bytes given as `content_text` or `content_base64`, with the same `error_code`s; over that it answers `attachment_too_large_for_tool` |
| GET | `/api/nodes/{id}/attachments/{attachment_id}` | Download one file, streamed, always as `Content-Disposition: attachment` with `nosniff`, a sandboxing CSP and `no-store` |
| DELETE | `/api/nodes/{id}/attachments/{attachment_id}` | Delete one file: `{success: true}`. MCP tool `delete_node_attachment` does the same |
| POST | `/api/edges` | Add edges |
| PATCH | `/api/edges/{id}` | Update an edge (`expected_revision` optional) |
| DELETE | `/api/edges/{id}` | Delete an edge (`expected_revision` optional) |
| POST | `/api/edges/archive` | Archive/unarchive edges (`archived` flag) |
| GET | `/api/history` | Recent graph mutation history (newest first; `limit`, `offset`) |
| GET | `/api/nodes/{id}/history` | Mutation history for a single node |
| GET | `/api/edges/{id}/history` | Mutation history for a single edge |
| GET | `/api/stats` | Get graph statistics |
| GET | `/api/meta/type-conventions` | Conventions digest per node type (`node_type` optional; `404` for an unknown type): `node_types`, each `{node_type, schema, usage, authored, hints}` (`authored`, the profile's rules, only when the type has some; they win over the generated `hints`). Usage is computed over the nodes and edges the caller can see; cached per access scope, dropped on every graph write or reload and after 60 s. MCP tool `get_type_conventions` returns the same. See [PROFILES.md](../docs/PROFILES.md#node-type-conventions-digest) |
| GET | `/api/meta/content-warnings` | Content that breaks the schema (`level: "fix"`) or looks unfinished (`"review"`), computed per call over what the caller can see: `warning_count` and `checks`, each `{code, level, count, items}` with at most `limit` items (default 50; `422` outside 1–200). MCP tool `list_content_warnings` returns the same shape; its `limit` defaults to 20 and is clamped to 1–200. See [PROFILES.md](../docs/PROFILES.md) for the checks and how to switch one off |
| POST | `/api/similar` | Find similar nodes |
| POST | `/api/similar/batch` | Batch similarity search |
| GET, HEAD | `/.well-known/ard.json` | ARD discovery manifest at the origin root, outside `API_PREFIX`; exists only when `discovery.mode` in the profile's `discovery_config.json` is `listed` or `public`, and is then served without authentication. See [Authentication and the unauthenticated read surface](#authentication-and-the-unauthenticated-read-surface) and [PROFILES.md](../docs/PROFILES.md#ard-discovery-discovery_configjson) |
| POST | `/api/federation/adopt` | Adopt a federated node into the local graph |
| GET | `/federation/v1/graph` | Published graph (`nodes`, `edges`) for federation consumers; exists only while `federation.enabled` and `federation.publish.enabled` are on; checks its own federation key, `401` on any refusal. See [FEDERATED_GRAPH_DESIGN.md](../docs/FEDERATED_GRAPH_DESIGN.md#1a-access-switch-read-only-rule-publishing-modes-outbound-auth) |
| POST | `/api/federation/teleport` | Resolve the canonical route from a node to the graph that owns it. Returns a `status` of `ok`, `local`, `permission_denied`, `graph_unavailable` or `unknown_node`; a `route` only for `ok`. Graph visibility comes from the request's existing graph-access narrowing, so a caller who may not see the source graph is told nothing about it. See [FEDERATED_GRAPH_DESIGN.md](../docs/FEDERATED_GRAPH_DESIGN.md#teleport-navigation-contract) |
| GET | `/api/schema` | Get schema config |
| GET | `/api/presentation` | Get presentation config (its `capabilities` field is the `/api/capabilities` manifest; `theme` holds the configured colour tokens and `branding` the product name and logo and favicon URLs, see [THEMING.md](../docs/THEMING.md)) |
| GET | `/branding/logo`, `/branding/favicon` | The logotype and favicon files `presentation.theme` names, served without authentication with `X-Content-Type-Options: nosniff` and a sandboxing `Content-Security-Policy`; `404` when unset or missing. `/favicon.svg` (and `.ico`, `.png`) serves the configured favicon when there is one |
| GET | `/web/manifest.webmanifest` | The web app manifest under the configured product name, without authentication |
| GET | `/api/capabilities` | Get service capabilities |
| GET | `/api/export` | Export graph data. With `EXPORT_REQUIRES_ADMIN=true` this, `/api/export/archive` and `/export_graph` return `403` unless the hook grants the `admin` action |
| GET | `/api/export/archive` | Export the graph as a ZIP archive: `graph.json` (same content as `/api/export`), `embeddings.bin` (the live vector store's embeddings in the sidecar's own binary format, omitted when there are no vectors), and `manifest.json` (schema version, embedding model/dimension, per-member SHA-256 checksums, node/edge counts). See [DATA_MANAGEMENT.md](../docs/DATA_MANAGEMENT.md#importing-a-vector-aware-archive) and [ADR 0007](../docs/adr/0007-vector-aware-export-archive.md) |
| POST | `/api/import` | Replace the ENTIRE active graph with the posted document (same shape as `/api/export`). Requests over 200 MiB return `413` before JSON parsing (declared length and streamed bytes are checked). Validates fully before writing (a `422 validation_failed` lists the first 1,000 problems; its message counts them all); on success normally returns a `job_id` for the background embedding job (`null` in the rare case that starting it itself failed — see `embeddings_status: "not_started"`). See [DATA_MANAGEMENT.md](../docs/DATA_MANAGEMENT.md#importing-a-graph) and [ADR 0006](../docs/adr/0006-graph-import-replace-mode.md) |
| POST | `/api/import/archive` | Multipart upload of a ZIP produced by `/api/export/archive` (or a plain `graph.json` zipped with no manifest/embeddings at all). Runs the same validate → backup → replace pipeline as `/api/import`; a compatible manifest (checksums verified, `embedding_model` matches this instance's live model) restores vectors directly — fully covered: `embeddings_status: "restored"`, no job; only partially covered (some imported node ids have no vector in `embeddings.bin`): `embeddings_status: "restored_partial"`, covered subset restored synchronously plus a background job scoped to just the uncovered nodes; otherwise (incompatible or missing manifest) the graph still imports and embeddings are (re)generated by the same background job `/api/import` uses. A corrupt ZIP or a checksum failure on any member the manifest names is rejected (`archive_integrity_failed`) before anything is written. See [DATA_MANAGEMENT.md](../docs/DATA_MANAGEMENT.md#importing-a-vector-aware-archive) and [ADR 0007](../docs/adr/0007-vector-aware-export-archive.md) |
| POST | `/api/import/merge/preview` | Read-only MERGE plan: body `{document, policy?, include_system_types?, stamp_provenance?}`; returns `plan` (adds, overwrites, renames, skips, conflicts, rejected, attachment flags, embeddings and events counts, `committable`) and `plan_digest`. Writes nothing; needs graph mutation and read access, both with unnarrowed graph scope; `stamp_provenance: true` is refused; one preview at a time (503 `import_preview_busy` otherwise). MCP tool `preview_graph_merge` does the same for documents of at most 10,000 nodes / 20,000 edges. See [DATA_MANAGEMENT.md](../docs/DATA_MANAGEMENT.md#previewing-a-merge-import) and [ADR 0013](../docs/adr/0013-graph-import-merge-mode.md) |
| POST | `/api/import/merge` | Commit a MERGE import: the preview's body plus `plan_digest`. The plan is recomputed and must still have that digest (409 `import_plan_stale` with the current `plan` and `plan_digest` otherwise); a plan with rejected or conflicting entries is refused (422 `import_merge_blocked`). The digest may be omitted only when every policy is `fail`/`skip` and `include_system_types` is false (422 `plan_digest_required` otherwise). A document whose nodes plus edges exceed `MERGE_COMMIT_MAX_ENTITIES` (default 27,998, from the ADR 0013 §8 benchmark) is refused with 422 `import_merge_too_large` before the backup and the storage lock, with nothing written. Writes the v1 whole-graph backup first (503 `backup_failed`), then applies the plan all-or-nothing under the storage lock, re-checking the digest there; one create/update event per written entity (origin `x-event-origin` or `graph-import-merge`, correlation `x-correlation-id` or the `import_id`). Returns `import_id`, `plan`, `counts`, `renamed` (old → new ids), `backup_path`, `job_id` and `embeddings_status` (`queued`/`not_needed`/`not_started`), `audit_recorded`; a plan that writes nothing returns zero counts, no `import_id` and `audit_recorded: null`, with no backup or record. Same access as the preview; one commit at a time (503 `import_merge_busy`); 502 `write_failed` / 503 `write_outcome_unknown` as for direct writes. In PostgreSQL mode the store also verifies the plan's live reads and the graph generation in the commit's transaction (`import_plan_stale` when another instance moved one); 501 `import_merge_not_supported` only from a backend that assigns revisions without declaring `batch_conditions`. See [DATA_MANAGEMENT.md](../docs/DATA_MANAGEMENT.md#committing-a-merge-import) and [ADR 0013](../docs/adr/0013-graph-import-merge-mode.md) |
| GET | `/api/import/{job_id}` | Status of one import's background embedding job (`queued`/`running`/`succeeded`/`failed`/`cancelled`, plus `embeddings_status`), or of a merge's audit record (its `import_id`). Requires whole-graph read access: denied callers receive 403, narrowed callers 409 `import_requires_full_graph_access` |
| GET | `/api/import` | List import jobs, newest first. Each row has a `mode` (`replace`/`merge`); a merge's audit record also carries `merge_status` (`committed`/`outcome_unknown`), `plan_digest`, `counts` and `embeddings_job_id`, and a merge's embeddings job its `import_id`. Requires the same whole-graph read access as the single-job endpoint |
| GET | `/api/{custom-path}` | Config-driven dedicated interface for one node/edge type (see Custom REST Interfaces below). Registered only for configured types. |
| GET | `/agents/modes` | Agent modes and the configured built-in definitions and external connectors; with `agent_id`, that Agent's availability, error code and capabilities (404 when not a visible Agent), read in the session the header names. See [Agent modes](../docs/EVENT_SUBSCRIPTIONS.md#agent-modes) |
| GET | `/agents/schedules` | List all agent schedules (for external scheduler reconciliation) |
| GET | `/agents/runs` | List durable AgentRun history (filter by `agent_id`, `kind`, `status`, `limit`), newest-first, limited to the retention read window |
| GET | `/agents/runs/retention-policy` | Effective run-history retention policy and the last sweep's content-free record |
| GET | `/agents/runs/{run_id}` | Get a single AgentRun by id |
| GET | `/agents/proposals` | List agent proposals (filter by `agent_id`, `status`, `limit`), newest-first |
| GET | `/agents/proposals/{proposal_id}` | Get a single proposal by id |
| POST | `/agents/proposals/{proposal_id}/approve` | Approve a proposal (applies the action for act_after_approval agents) |
| POST | `/agents/proposals/{proposal_id}/reject` | Reject a proposal |
| POST | `/agents/{id}/trigger` | Fire a scheduled agent immediately (used by GCP Cloud Scheduler) |

### Node attachments

The synchronous tool wrappers are `GraphService.attachment_tool_list`,
`attachment_tool_read`, `attachment_tool_search`, `attachment_tool_add` and
`attachment_tool_delete` in `service/attachment_tools.py`. REST-shaped methods
retain their existing names. The write wrappers decode their arguments and then
run the REST upload and delete service path, so sniffing, limits, staging and
error codes are the REST ones; their error messages are fixed per code. An add
runs the async upload on a private event loop in a helper thread, carrying the
caller's authorization context. `ATTACHMENT_MCP_MAX_DECODED_BYTES` (default
3000000, also its maximum) caps the bytes one add stores, so the base64 form
fits the MCP transport's 4 MiB body limit. A `filename` over 4096 characters is
`invalid_arguments`; the node rules and REST caps are applied before the tool's
cap and before decoding, so the codes match REST for the same node. Every add
and delete through a tool, refused or not, writes an `attachments.audit` record
(ADR 0010 §6). An Agent's attachment write is always a proposal;
applying an approved one re-reads the Agent's stored `attachment_access` and
refuses with `access_denied` unless it is still `read_write`.
MCP tools use async thread shims; the execution map stays synchronous. Chat and
Agent dispatch explicitly select the tool wrappers. No tool is registered on
MCP without a configured store, and chat definitions require a mapped tool.
Read/search require both `get_node_attachment` and
`read_node_attachment_content`; every narrowing must permit the node before the
store or cache is read. Missing and invisible nodes return the same result.
Federated nodes contribute no files. Search reports files it could not fully
search in `files`, including `skipped_budget`; empty passages with such files do
not establish absence of a subject.

Extraction results live only in a locked, bounded in-memory LRU keyed by
namespace, node id, attachment id and SHA-256. Restart discards them. Cache
accounting includes segment and entry overhead, including unsuccessful
extractions. Slots are shared across callers in the process. No file text or
attachment embeddings are persisted. Ranking uses BM25 and may use the already
loaded local embedding model. `attachments.audit` receives one structured record
per read or attempted search extraction (including cache hits), plus one null
record on search errors or when no extraction was attempted; it never
receives text, queries or filenames.

`ATTACHMENT_CONTENT_ACCESS=off` stops all read tools, including direct wrapper
calls. The default ceiling is `off`; it does not itself grant a caller
access. Existing assistant, kiosk, Agent and MCP grants remain independent.
The following read limits are validated when GraphService is constructed:

| Setting | Default |
|---|---|
| `ATTACHMENT_SEARCH_MAX_QUERY_CHARS` / `ATTACHMENT_SEARCH_MAX_NODES` | 500 / 20 (hard maximum 20 nodes) |
| `ATTACHMENT_SEARCH_MAX_FILES` / `ATTACHMENT_SEARCH_MAX_TOTAL_CHARS` | 40 / 4000000 |
| `ATTACHMENT_SEARCH_TIMEOUT_SECONDS` / `ATTACHMENT_SEARCH_MAX_TOP_K` | 120 / 20 |
| `ATTACHMENT_RERANK_CANDIDATES` | 32 |
| `ATTACHMENT_CHUNK_CHARS` / `ATTACHMENT_CHUNK_OVERLAP_CHARS` | 1200 / 200 |
| `ATTACHMENT_RESULT_MAX_CHARS` / `ATTACHMENT_READ_MAX_CHARS` | 24000 / 50000 |
| `ATTACHMENT_TEXT_CACHE_MAX_CHARS` / `ATTACHMENT_EXTRACT_CONCURRENCY` | 20000000 / 2 |

All must be positive except overlap, which may be zero and must be below the
chunk size. The result budget must fit one chunk. The named read default is
20000 characters, clamped to the read maximum. Extraction settings and their
defaults follow [ADR 0010 §3](../docs/adr/0010-attachment-content-access-for-agents-and-assistant.md#3-extraction-limits-and-isolation);
they map to `ExtractionLimits`, with input bytes bounded by the store's file cap.

**Security boundary:** the envelope supplies untrusted data, not an execution
guard. This slice does not supply ADR 0010's conversation taint/confirmation,
Agent egress and output-access controls, or comprehensive log redaction. Keep
`ATTACHMENT_CONTENT_ACCESS=off` until those controls are present before using
these tools with the built-in assistant or Agents. An external MCP client owns
its own model loop and guard. Extraction contains resource exhaustion, not parser
code execution: deployments needing that containment use an OS sandbox or a
separate user with no network or secret access.


Files attached to a node live in their own store beside the graph, never in
the graph document, `GET /export`, mutation history or federation. The design
is [ADR 0008](../docs/adr/0008-node-attachment-storage.md); the code is
`backend/core/attachment_store.py` (the store), `backend/core/attachment_types.py`
(type detection) and `backend/service/attachments.py` (authorization and the
per-route checks).

- **Uploads need the schema flag.** A node type accepts uploads only with
  `allows_attachments: true` (see [PROFILES.md](../docs/PROFILES.md)). Files
  already attached stay listable, downloadable and deletable when the flag is
  off, and when the node is archived.
- **Authorization** runs in the service layer on every request: the read
  routes are `read` on `list_node_attachments` / `get_node_attachment`, upload
  and delete are `mutate` on `add_node_attachment` / `delete_node_attachment`.
  A node the caller cannot see answers `404`, exactly like a missing one.
- **Limits** (the `ATTACHMENT_MAX_*` settings above) are checked from
  `Content-Length` before the body is read, again while it streams, and once
  more under the per-node lock at commit. The smaller of the per-file limit
  and the node's remaining byte budget decides the error: the per-file limit
  is `413 attachment_too_large`, the node budget `409 node_attachment_limit`.
- **Types** are detected from the bytes: PDF, PNG, JPEG, WebP, DOCX, XLSX,
  PPTX, ODT, ODS, ODP, and UTF-8 text (`text/csv` for a `.csv` name, otherwise
  `text/plain`). Text whose first non-blank character is `<` is refused, as are
  HTML, SVG, XML, executables, bare archives and archives with an oversized
  (over 1 MiB) or ZIP64 central directory. The client's `Content-Type` is
  stored for diagnosis only and never served.
- **Names** are sanitised (path parts, control and bidi characters removed,
  255 UTF-8 bytes at most), then made to agree with the detected type:
  `report.docm` holding a Word document is stored as `report.docm.docx`, and a
  text file keeps its extension only when it is inert text (`.txt`, `.md`,
  `.json`, `.log`, `.yaml` and similar) or has none (`README` stays
  `README`), so `run.bat` is stored as `run.bat.txt`.
- **Deleting a node** removes its files after the graph delete succeeds.
  Archiving keeps them. REPLACE import does not touch the store.
- **Tool permissions** follow [ADR 0010](../docs/adr/0010-attachment-content-access-for-agents-and-assistant.md).
  `read` permits `list_node_attachments`, `read_node_attachment` and
  `search_node_attachments`; `read_write` also permits `add_node_attachment`
  and `delete_node_attachment`. Agent grants default to `none` independently
  of the tool allowlist; see [Agent configuration](../docs/EVENT_SUBSCRIPTIONS.md#agent-governance-autonomy-levels-and-proposals).
  Kiosks require a non-empty collection allowlist naming each attachment tool;
  the assistant setting does not grant kiosks access. Unreadable collection
  configuration denies attachment tools. Agent and kiosk grants are checked
  again from storage before each attachment call, so revocation applies mid-run.
  Every permitted attachment tool also checks the authorization hook: reads use
  `read_node_attachment_content`, writes use their tool name. Service checks
  still apply. `/ui/chat`, `/ui/chat/simple` and upload analysis bind the
  request's authorization context, including its actor.
- **Tool implementations** are separate from these permission gates. This
  revision does not register attachment tools in chat or MCP; REST attachment
  operations remain available under their existing service authorization.
  The permission settings do not disable REST attachment routes.

### Generic search filters (`/api/search` and the `search_graph` MCP tool)

Beyond the text `query` and `node_types`, search accepts generic, config-neutral
tag and metadata filters. They match on whatever tags and metadata a deployment
has put on its nodes and hardcode no field names or values, so the same mechanism
serves any use case. Omitting all of them leaves search behaviour unchanged.

| Parameter | Meaning |
|-----------|---------|
| `tags_any` | Keep nodes carrying **at least one** of these tags (OR). |
| `tags_all` | Keep nodes carrying **every** one of these tags (AND). |
| `tags_none` | Drop nodes carrying **any** of these tags (exclude). |
| `metadata_filters` | List of generic metadata filters (see below). |

Each entry in `metadata_filters` is an object
`{"key": <field>, "values": [...], "match": "any"|"all"|"none"}`:

- `any` (default): the node's metadata value(s) at `key` intersect the requested
  values.
- `all`: every requested value is present in the node's value(s) at `key`
  (meaningful when the stored value is itself a list).
- `none`: the node's value(s) at `key` share nothing with the requested values.

Values compare as strings, so heterogeneous scalar types (e.g. an integer stored
in metadata vs. a string filter value) match uniformly. A filter with no `key` or
no `values` is ignored. The tag dimensions and every metadata filter combine with
AND — a node must satisfy all configured constraints. Pass an empty `query` (`""`)
to filter purely by tags/metadata. The applied filters are echoed back under
`result["filters"]`. The REST endpoint and the `search_graph` MCP tool expose the
same parameters.

### Lexical match mode (`match_mode` on `/api/search` and `search_graph`)

The lexical matcher requires the **whole query** in a node's searchable text, so
a multi-word query that no node contains as a phrase matches nothing lexically;
the local results then come only from the automatic semantic fallback (see
below), which finds nothing where no embedding model is available.
`match_mode` makes the alternative explicit instead of forcing a caller to probe
term by term:

| Value | Meaning |
|-------|---------|
| `substring` (default) | The whole query must occur verbatim — unchanged behaviour. |
| `any_term` | The query is split on whitespace into distinct terms; a node matches when it contains **any** of them. |

Ranking stays tier-based in `any_term`: a node scores by its **single
best-matching term**, so a name-tier hit still outranks any accumulation of
secondary signals, and the number of matched *distinct* terms only breaks an
exact scoring tie. Term scores are never summed across tiers, and a term the
caller repeated is counted once, so repetition alone cannot reorder results. An
unsupported value is rejected (`ValueError` in-process, `422` from
`POST /api/search`; over `/execute_tool` it surfaces as the generic `500` that
any invalid tool argument produces) rather than silently ignored.

The requested mode is echoed back as `result["match_mode"]`, but it describes the
mode that was **requested, not necessarily the matcher that produced the
results** — see the paragraph on the semantic fallback below. Read
`result["semantic"]` alongside it: that is the field that says which matcher ran
locally. (Federated rows are always matched lexically in the requested mode —
see the note below.)

Each term is matched as a **substring, not a word**, and no term is filtered out:
`"a pricing plan"` matches every node containing the letter `a` anywhere. Ranking
still floats the real hits to the top, but `total` and the tail grow noisy, so
callers should pass the distinctive terms rather than a whole natural-language
sentence. (A word-boundary or minimum-length rule would change what a term means
and is deliberately left out of the opt-in mode.)

The mode applies to the lexical search, local and federated. For local results it
is ignored when `semantic=true` (that path does not use the lexical matcher);
federated results are still matched in the requested mode. It is *superseded* — not ignored —
by the automatic semantic fallback: the lexical attempt still runs in the
requested mode, and the mode decides whether the fallback fires at all, since it
only fires when that attempt matched nothing. A non-empty lexical result is never
discarded. `match_mode` is still echoed in that case while `result["semantic"]`
flips to true. Federated search honours `match_mode` too: the federation cache
splits the query into the same terms and ranks by the same best-term rule and
tie-break as local search, so a query finds the same nodes locally and remotely
in either mode. It does not take part in semantic ranking or the semantic
fallback, which stay local. The federation cache is matched and ranked by the
same code as local search, over the fields the cache holds — including the
node type and its localized schema labels, so a query such as `aktör` reaches
federated Actor nodes as well as local ones. The cache keeps each remote node's
aliases and subtypes, so those match federated nodes too.

The in-app chat agent's `search_graph` tool exposes `match_mode` and `semantic`
with the same values and defaults, so the chat and MCP search surfaces offer the
same modes. (The chat tool does not expose the tag/metadata filters above.)

### Semantic search (`semantic` flag on `/api/search` and `search_graph`)

The default `query` is matched **lexically** (case-insensitive substring over
name, description, summary, tags, subtypes, aliases and type label). Multi-word or
natural-language queries that no node contains verbatim therefore match nothing
lexically unless `match_mode="any_term"` (above) is used; the local results then
come only from the automatic fallback described below.

| Parameter | Meaning |
|-----------|---------|
| `semantic` | When `true`, rank results by **embedding meaning** (cosine similarity) instead of lexical substring matching. Default `false`. |

Semantic ranking reuses the same embedding path as `find_similar_nodes`: node
embeddings are built from `name + summary + description + tags` on create/update,
and the query text is embedded and compared with cosine similarity, keeping hits
above a similarity threshold ordered by score. No new dependency is required for
the base install to run, but query-text semantic ranking needs an embedding
model. On the ML-free base install, a non-match-all query that reaches semantic
ranking cannot be embedded, so it produces no local semantic hits rather than
failing. Match-all queries (`""` and `*`) still use the lexical match-all
behaviour, and federated results remain lexical in the requested `match_mode`.

Two behaviours make this safe and backward compatible:

- **Opt-in ranking.** `semantic=false` (the default) is unchanged lexical search.
- **Automatic fallback.** When a non-empty, non-`*` query produces **zero lexical
  matches**, the search retries once with semantic ranking, so a conceptual query
  still surfaces the closest nodes. The fallback is gated on the raw lexical
  matches, not the access/filter-narrowed result, so a query that *did* match
  locally but was then narrowed away by authorization or by tag/metadata filters
  is left to the federation path rather than widened by meaning. It never changes
  results when lexical already returned hits. A match-all query (`""` or `*`) has
  no text to rank by meaning, so `semantic=true` falls through to the lexical
  match-all behaviour.

The response includes a top-level `"semantic"` boolean indicating whether local
semantic ranking ran for an explicit semantic request, or whether the automatic
fallback returned local semantic hits. Semantic ranking applies to the local
graph; federated search remains lexical. Tag/metadata filters, `node_types`,
archived exclusion and `limit` all still apply to semantic results.

### Archived lifecycle (`archived` flag on nodes and edges)

Both nodes and edges carry a generic boolean `archived` field (default `false`).
Archiving is a *hide-by-default* lifecycle state, distinct from deletion:

- **Archive** hides an item from search and traversal while keeping it — and its
  history — in the graph. It is reversible.
- **Delete** removes the item permanently.

The flag is use-case neutral: the platform hardcodes no semantics for *why*
something is archived. It is backward compatible — graph data written before the
flag existed loads as not archived (absent = `false`), and serialization simply
gains an `archived` key, so no data migration is required.

**Default-exclude with an explicit opt-in.** `search_graph` and
`get_related_nodes` (across REST, MCP and the chat tools) exclude archived nodes
and edges by default. Pass `include_archived=true` to include them — for example
to find an archived node so it can be restored. In traversal, an archived edge is
not followed and an archived neighbour is not reached (so an archived node cannot
re-enter results via a later hop); the starting node is always returned as the
anchor. A fetch by id (`GET /api/nodes/{id}` / `get_node_details`) still returns an
archived node — the default-exclude applies to search and traversal, not to direct
lookups. The same fetch's incident `edges` (added so a client that just received
this node's id over a live session op, e.g. `nodes_added` from an MCP
`add_nodes_to_session`, can hydrate its edges to already-visible nodes) does apply
the default-exclude: an archived edge, or one with an archived endpoint, is
omitted. Federated nodes/edges preserve the origin graph's `archived` flag, so a
node archived upstream stays hidden downstream. Unless `include_archived` is set,
the federation cache search drops archived federated nodes before its `limit`, as
local search does, so they never take a result slot.

**Mutations.** Archiving goes through dedicated operations rather than a generic
field update (a generic `update_node` cannot set `archived`):

| REST | MCP tools |
|------|-----------|
| `POST /api/nodes/archive` (`archived: true\|false`) | `archive_nodes` / `unarchive_nodes` |
| `POST /api/edges/archive` (`archived: true\|false`) | `archive_edges` / `unarchive_edges` |

Archiving emits the same `node.update` / `edge.update` events as any other change,
and is idempotent (re-archiving an already-archived item is a no-op that still
reports success). In collection (kiosk) mode the archive/unarchive tools are
blocked, mirroring the edge-deletion block.

When a filter is active the text-search window is widened (locally, and across
the federation cache) so post-filter results are not truncated by the `limit`. The
final `limit` still bounds the returned nodes; as with unfiltered search, local
matches are counted first and federated results only fill the remainder.

Example (nodes tagged `partner`, excluding any tagged `archived`, whose
`stage` metadata is `active` or `pilot`):

```json
{
  "query": "",
  "tags_any": ["partner"],
  "tags_none": ["archived"],
  "metadata_filters": [{"key": "stage", "values": ["active", "pilot"]}]
}
```

### Updating a node — metadata merge and optimistic concurrency

`update_node` (`PATCH /api/nodes/{id}` and the `update_node` MCP tool) accepts the
mutable fields `name`, `description`, `summary`, `tags`, `subtypes`, `aliases`,
`metadata`, plus any schema-defined extra fields (folded into `metadata`). Two
opt-in parameters control how the write is applied; both default off, so existing
callers are unaffected.

**`metadata_merge` (bool, default `false`) — field-level merge/patch.** By default
an explicit `metadata` object *replaces* the whole stored object, so a caller must
resend every key or it is dropped. With `metadata_merge: true`, the supplied
`metadata` is merged onto the existing metadata at the top level:

- keys you send are set (nested objects are replaced wholesale, not merged
  recursively — the merge is top-level only);
- keys you do **not** send are preserved;
- a key whose value is `null` is **removed** (RFC 7386 JSON-Merge-Patch
  convention).

This makes concurrent writebacks that each touch a different key safe — no caller
clobbers another's metadata by omitting it.

**`expected_updated_at` (string, optional) — optimistic concurrency guard.** Pass
the `updated_at` value you last read for the node. If the node's live `updated_at`
no longer matches (someone wrote to it since you read it), the update is rejected
instead of silently overwriting the concurrent change:

- REST returns **HTTP 409 Conflict**;
- MCP / service returns `{"success": false, "conflict": true, "current_updated_at": "<iso>"}`.

The `current_updated_at` in the conflict result is the live value, so a caller can
re-read (or re-use it) and retry.

Example — set one metadata key and remove another, only if the node is unchanged:

```json
{
  "updates": {"metadata": {"stage": "pilot", "draft": null}},
  "metadata_merge": true,
  "expected_updated_at": "2026-08-13T09:15:04.123456+00:00"
}
```

### Metadata nesting limit

A node's or edge's `metadata` may nest at most 800 levels below the metadata
object itself (`MAX_METADATA_DEPTH` in `backend/core/models.py`): much deeper
data could not reliably be written to `graph.json` or read back from it. A write
past it is refused and changes nothing — `POST /api/nodes` answers `400`,
`PATCH /api/nodes/{id}` and `PATCH /api/edges/{id}` `422` (a missing node or
edge stays `404`; both answer only after authorization), `POST /api/import` and
`/api/import/archive` `422 validation_failed` naming the entity, and a merge
import lists the entity under the plan's `rejected`. A graph that already holds deeper metadata still
loads and exports, and its nodes still take updates that leave `metadata`
alone.

### Entity revisions

Every node and edge a read returns carries `revision`: a server-owned stamp
from one graph-wide counter, moved by every write and never reused
([`SESSION_OVERLAY_CONTRACT.md` §4](../docs/SESSION_OVERLAY_CONTRACT.md#4-entity-revisions)).
A `revision` a caller sends is dropped — never stored, never folded into
`metadata`. A write may carry an expectation:

| Request | Field | Holds when |
|---|---|---|
| `PATCH /api/nodes/{id}`, MCP `update_node` | `expected_revision` | the node's revision still equals it |
| MCP `batch_update_nodes` (per node) | `expected_revision` | the node's revision still equals it; the per-node result has status ``conflict`` |
| `PATCH /api/edges/{id}`, `DELETE /api/edges/{id}` | `expected_revision` | the edge's revision still equals it |
| `DELETE /api/nodes`, MCP `delete_nodes` | `expected_revisions` (id → revision) | every listed node still has it |
| `POST /api/nodes`, MCP `add_nodes` | `expect_absent` | no node or edge in the request exists yet |

On a shared store (PostgreSQL) every create is checked as if `expect_absent`
were set, at the store: a create over an id another instance created, but
this one has not applied yet, answers `entity_revision_conflict` instead of
replacing that node. The file backend is unaffected.

`expected_updated_at` keeps working; when both it and `expected_revision` are
given, both must hold. A refused or failed write answers with an `error`
code and a `message`:

| `error` | HTTP | Meaning |
|---|---|---|
| `entity_revision_conflict` | 409 | the expectation did not hold; carries `entity_kind`, `entity_id`, `current_revision` (null when absent). Nothing was written. |
| `write_failed` | 502 | the write did not land and nothing changed: refused by the store, confirmed absent on two reads of a shared store, or (file backend) its revisions could not be reserved. |
| `write_outcome_unknown` | 503 | shared store only: whether it landed could not be told. Re-read before retrying. |

Over MCP the same fields come back with `success: false`. Archive and the
bulk edge delete accept expectations in `GraphStorage` but not yet over the
API.

### Staged sessions

A session in **staged** write mode holds the graph writes made in it in a
layer of its own: nothing reaches the graph, and no graph event fires, until
the changes are merged
([`SESSION_OVERLAY_CONTRACT.md`](../docs/SESSION_OVERLAY_CONTRACT.md)). It needs
`GRAPH_STAGED_SESSIONS=true`. A session gets its mode when it is created and can
only ever move from `direct` to `staged`; a deleted staged session's id is never
used again. An instance with staging disabled checks for shared staged-session
records on every session request until it finds one; it refuses session
requests when the check fails, and retries the check on the next request.

A request acts in a session through the `x-communityoverview-session-id`
header; an MCP graph tool through its `visualization_session_id` argument. The
writes that stage are `POST/DELETE /api/nodes`, `PATCH /api/nodes/{id}`,
`POST /api/nodes/archive`, `POST /api/edges`, `PATCH/DELETE /api/edges/{id}`,
`POST /api/edges/archive`, `POST /api/federation/adopt`, their MCP tools, the
chat assistant's graph tools and an approved agent proposal made in the session.
A staged write answers with the direct write's shape plus `staged: true`,
`session_id`, `session_seq`, `entries` (the resulting layer entries, without
their `base`, the main-graph snapshot) and `removed_entries`. Each one is a
`graph_change_staged` session op on the session's stream, carrying the entries
without `base` or `staged_by`: the stream is reachable with the session id alone. In a direct-mode session the header changes nothing. Over
MCP the header is read per message; an MCP connection opened with the header
stays in that session, so a later message naming another session, or none, is
refused with `session_mismatch`.

A read in a staged session answers from the **composed view**: the main graph
with the session's layer applied. A staged create is there, a staged update
shows over the main entity as it is now (or over its base, when main has
deleted it since), a staged delete hides the entity and every edge to it, and
everything else is the main graph unchanged. Each entity such a read returns
carries `staged_state`: `created`, `updated`, `orphaned` (an update of an
entity main no longer holds) or `none`; `revision` is main's, or `0` for
`created` and `orphaned`. The reads that compose are `POST /api/search`
(lexical and semantic), `GET /api/nodes/{id}`, `POST /api/nodes/{id}/related`,
`POST /api/similar` and `/api/similar/batch`, `GET /api/stats`,
`GET /api/meta/subtypes`, `GET /api/meta/type-conventions`,
`GET /api/meta/relationship-applicability/audit`,
`GET /api/meta/content-warnings`,
`GET /api/export` and `/export_graph`,
the config-driven typed interfaces, their MCP tools (`show_graph_widget` and
`describe_graph` with `graph://profile` included)
and the chat assistant's graph tools. A session's
own canvas resolves its node ids in its composed view too:
`GET /api/sessions/{id}?resolve=true`, `add_nodes_to_session` (which accepts a
staged create) and `get_visualization_layout`. History, event subscriptions,
agents, federation peers and diagnostics never see a layer. Without a session,
or in a direct one, every read answers as before.

A layer entry is part of a reader's composed view only when the reader's
graph-access narrowing covers the composed entity, the main entity it stands
over and its base (for an edge: its endpoints, and the main edge's and the
base's endpoints): it carries content of all three. Semantic search drops the
main vector of every entity with an entry and scores staged creates and
updates by vectors of their own, embedded in the background when staged
(where the optional ML stack is installed) and on demand at the first semantic
read that finds one missing; those vectors live in memory on the instance and
are never written to the main index. `search_graph` and `get_related_nodes` still
treat a `visualization_session_id` naming no staged session as a push target only.
An id whose session document still says `staged` is bound even if its staged
record or layer store is missing, so the read returns the session refusal.

Any other route or tool refuses the header (or argument) with
`400 session_not_supported`. A write may carry `expected_session_seq`; it holds
while the session's sequence number equals it.

| `error` | HTTP | Meaning |
|---|---|---|
| `session_not_found` | 404 | the session does not exist, or was a staged session that has been deleted |
| `session_not_supported` | 400 | the route or tool neither stages nor composes |
| `session_mismatch` | 400 | the request names two different sessions (header vs. path, argument or proposal) |
| `session_seq_conflict` | 409 | `expected_session_seq` did not hold; carries `expected_session_seq` and `session_seq` |
| `layer_full` | 422 | the write would take the layer past `SESSION_LAYER_MAX_ENTRIES`; carries `limit`. Nothing was staged |
| `staged_unsupported` | 422 | staged mode asked for where `GRAPH_STAGED_SESSIONS` is off, or a session named on an instance without it whose store holds staged sessions |
| `write_mode_irreversible` | 409 | a staged session asked to become direct |
| `layer_not_empty` | 409 | deleting a staged session that holds staged changes, without `discard_staged` |
| `busy` | 409 | an op batch was being applied to the session; retry |

The authorization hook is asked about a staged write as the same `mutate` it
would ask a direct one, with `graph_operation="stage"` and `session_id` in the
context, and about a composing read as the same `read` it would ask without the
session, with `session_id` in the context.

#### Reviewing, merging and discarding staged changes

docs/SESSION_OVERLAY_CONTRACT.md §10–§12. The diff, merge and discard routes
name their session in the path; a header naming another session is
`400 session_mismatch`, and an unknown or deleted session is `404`. Each asks the hook first, under the name of
its MCP twin (`get_staged_changes` as `read`; `merge_staged_changes` and
`discard_staged_changes` as `mutate`, with `graph_operation` `merge` /
`discard`), so a refused caller learns nothing about the session.

| Method | Path | MCP tool | Description |
|---|---|---|---|
| GET | `/api/sessions/{id}/staged` | `get_staged_changes` | The diff: one item per staged entry - `kind`, `entity_id`, `action`, `base_revision`, `main_revision`, `fields` (per field, and per `metadata.<key>`: `base`, `staged`, `main`, `conflict`), `status` (`clean`, `conflict`, `orphaned`, `id_taken`, `dangling`), `depends_on`, `session_seq`, `version` (opaque; what a merge or discard names to bind itself to the reviewed entry), `staged_by`, `staged_at`, and, when recorded, `function_origin` (function id, version, run id and optional correlation id); a node delete also lists its `unstaged_edges`, the main edges to the node the layer does not tombstone (added since, or missed). A direct session answers an empty list |
| POST | `/api/sessions/staged-counts` | - | `{session_ids: [id, ...]}` (at most 20; each id costs one session-lookup token, and a batch that would leave fewer than 20 is `429`). Answers `{counts: {id: n}}` for the named sessions holding staged changes the caller may review, each `n` the diff's `count` for that caller; direct, unknown, refused and empty sessions are left out alike. There is no route that lists sessions with pending changes (docs/SESSION_OVERLAY_CONTRACT.md §10.1, which also documents the hook targets a host uses for visibility and approval policy) |
| POST | `/api/sessions/{id}/staged/merge` | `merge_staged_changes` | `{merge_id, entries: "all" \| [{kind, entity_id, version?}], resolutions?: [{kind, entity_id, choice, values?}]}`. `version` is the opaque one the diff gave the entry: an entry restaged since refuses the merge (`merge_raced`), checked in the merge unit. Applies the selected entries to the graph and removes them from the layer as one unit, or nothing. `choice` is `take_session`, `keep_main`, `as_new` (nodes) or `manual` (updates; `values` gives the final value of every conflicting field). Repeating a `merge_id` returns the first result (`replayed: true`) and writes nothing. Graph events fire as for direct writes, with `event_origin` `session-merge`, the merge id as correlation id and `staged_by` |
| POST | `/api/sessions/{id}/staged/discard` | `discard_staged_changes` | `{entries: "all" \| [{kind, entity_id, version?}]}`. Removes entries from the layer (an entry restaged since its named `version` refuses the discard with `merge_raced`); the graph does not change and no graph event fires. Answers the keys actually removed |

**In the web app** (docs/SESSION_OVERLAY_CONTRACT.md §17): the client marks a
session staged only from what the server says (a session payload or a
`write_mode_changed` op), and from then on sends the session header on every
route above and on every other graph-changing request
(`frontend/web/src/services/stagedSessionHeader.js`), so a write the backend
cannot stage is refused rather than applied. Where `/ui/capabilities` reports
`staged_sessions`, it also names every session the server holds on the routes
that stage or compose, so a switch to staged by another participant takes
effect on its next write; and it holds graph writes from a linked session
until that session's payload has said how it writes. The pending count, the canvas
markers and the review all come from `GET /api/sessions/{id}/staged`; the
stream's staged-change ops are only a cue to re-read it and the composed
entities they name. A merge or discard names the reviewed entries explicitly
(never `all`), each with the `version` it was reviewed at, so the server
refuses one restaged since (`merge_raced`; the review then reads again and the
changed entries need a new tick and decision). It goes only after a fresh read
shows them unchanged, and reuses its UUID `merge_id` only to retry the same
request whose outcome is unknown.

Merge and discard fan out on the session stream as `graph_changes_merged`
(`merge_id`, `removals`) and `graph_changes_discarded` (`removals`) - keys
only - and record a session activity entry with no inverse. The diff sanitises
saved-view annotations on each side according to that side's own node type,
stripping unsafe reference targets and non-embedded image URLs. A reader narrowed
by the hook sees, selects and discards only the entries its view wholly covers
(the composed entity, the main entity and the base, for an edge their
endpoints too) and whose dependencies it covers; a node delete is outside it
too while main holds an edge to the node the reader cannot see. Any other
entry is answered as if it were not staged. Every write a merge plans is
validated as a direct write would be - a `manual` value included; an update of
a legacy saved-view node checks the annotations it brings, a create all of them - and an
edge endpoint outside the caller's view is refused exactly as a missing one. A merge applies every write with an expectation and
the store re-checks every condition inside the unit, so the graph or the layer
changing in between fails the merge whole.

| `error` | HTTP | Meaning |
|---|---|---|
| `merge_blocked` | 409 | a selected entry is not `clean` and has no resolution its status allows; carries `items`, the current diff of the blocking entries |
| `merge_raced` | 409 | the graph or the layer changed since the merge was decided, or a selected entry is not (or no longer) staged; read the diff again |
| `merge_incomplete` | 422 | the selection leaves out entries it depends on; carries `missing` |
| `merge_id_taken` | 409 | the merge id was used by another session's merge. Merge ids are one namespace per graph, so a client should mint unpredictable ones (a UUID): this answer tells that an id is in use somewhere, and nothing else. A record purged by `SESSION_MERGE_RECORD_RETENTION_DAYS` no longer holds its id |
| `invalid_merge_request` | 422 | a malformed selection, resolution or merge id |
| `session_not_staged` | 409 | merge or discard in a direct session |
| `write_failed` / `write_outcome_unknown` | 502 / 503 | the store failed; the merge did not land, or could not be confirmed (§4.4) |

### Custom REST Interfaces (config-driven)

A specific node type or edge type can be exposed as its own dedicated read-only
`GET` endpoint that bypasses the generic node/edge interface and returns only
entities of that type, optionally narrowed by tag/subtype filters. This is
driven entirely from the open-core schema config file — the `rest_interfaces`
top-level array in `schema_config.json`. It is empty by default (no dedicated
endpoints; only the generic interface is exposed), so this is a purely additive,
backward-compatible config surface — it does **not** change node/relationship
types and is not a schema breaking-change.

Each entry:

| Field | Default | Meaning |
|-------|---------|---------|
| `path` | — (required) | URL segment appended to the API prefix, e.g. `actors` → `GET /api/actors`. Lowercase alphanumeric with `-`, `_`, `/` separators. |
| `entity` | `node` | `node` or `edge`. |
| `node_type` | `""` | Node type to expose (required when `entity` is `node`). |
| `edge_type` | `""` | Edge/relationship type to expose (required when `entity` is `edge`). |
| `enabled` | `true` | Set `false` to keep the config but not register the route. |
| `limit` | `500` | Max entities returned (1–5000). |
| `filters.tags_all` | `[]` | AND filter — the entity must carry **every** listed tag. |
| `filters.tags_any` | `[]` | OR filter — the entity must carry **at least one** listed tag. |
| `filters.subtypes_any` | `[]` | OR filter on node subtypes (ignored for edges). |

`tags_all` and `tags_any` combine with AND (an entity must pass both). Edges have
no `tags` field, so edge tag filters match against `edge.metadata["tags"]` (a
list, when present).

`node_type` / `edge_type` are matched by exact canonical type name (case
sensitive, no alias resolution). A malformed entry (bad `path`/`entity`, or a
`node`/`edge` entry missing its `node_type`/`edge_type`) is skipped with a logged
warning; it never disables the rest of the config or the other interfaces.

Example — expose `Actor` nodes at `/api/actors`, returning only actors tagged
`approved` **or** `processing`:

```json
{
  "schema": { "...": "..." },
  "rest_interfaces": [
    {
      "path": "actors",
      "entity": "node",
      "node_type": "Actor",
      "filters": { "tags_any": ["approved", "processing"] }
    }
  ]
}
```

The response mirrors the generic search shape (`nodes`, `edges`, `total`) — for
node interfaces, edges connecting two returned nodes are included; for edge
interfaces, the endpoint returns `edges` plus their endpoint `nodes`.

**Access parity:** dedicated interfaces apply the same read authorization and
graph-scope narrowing as the generic interface (`GRAPH_ACTION_READ`), so a
dedicated endpoint never returns more than a generic search under the same
request scope. Edges are returned only when both endpoint nodes are visible.

The SaaS/hosted layer can drive this same mechanism from a user-defined GUI
config; the open-core core reads only the config file.

### Shared Session Endpoints

Server-side multi-user sessions (see `docs/MULTI_USER_SESSIONS_DESIGN.md`).
Sessions are stored outside the graph as node references + layout + annotations;
node content is rehydrated from the graph on load via `?resolve=true`.

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/api/sessions` | Create a new shared session (server-assigned `DDDD-DDDD-DDDD-DDDD` id). Optional `write_mode` (`direct`/`staged`; omitted, the graph default). Creating a staged one asks the authorization hook (`mutate`, `create_visualization_session`); `422 staged_unsupported` where staged sessions are not enabled. Every session response carries `write_mode` and `write_mode_source`. A storage I/O failure is `503 storage_error` with no session created |
| POST | `/api/sessions/{id}/copy` | Copy a session to a fresh one; MCP: `copy_visualization_session`. Optional body `{name}` (1–200 chars; omitted, `Copy of <source name>` — the web client sends its localized form). Requires create permission plus read permission on the source; when the source holds staged entries, also `mutate`/`stage` on the source under target `copy_visualization_session` (refused: `403`, nothing created). Preserves write mode, description, node references, positions, visibility, dimming, per-node and per-type appearance (`shape_overrides`, `type_shapes`, `shape_revisions`), visual settings and all annotations (fresh IDs, creator attribution cleared). A staged source's layer entries are copied into the copy's own layer (re-keyed to the copy, fresh version token, `staged_by` the copier and `staged_at` the copy time) with the copy's staged-session record, as one allocation; the graph is never written. Whoever may copy a session copies all of it: the stage check is asked once, only when the source holds staged entries, and is not repeated per entry's own operation; merging the copied changes goes through the normal merge check. Session-level role assignments live in the authorization hook, not the core: a hook with `assign_copied_session_access(context, copy_session_id=…)` (`SessionCopyAccessHook`) is called with the copier's context (`session_id` the source) and the copy's id before the copy is saved, gives the copy the source's assignments capped at the copier's rights and makes the copier owner; its refusal is `403` with nothing created. Excludes presence, leases, activity, undo history and appearance operation receipts. Bounded by the 25 MiB session document budget (`413`, shown as a localized size-limit error in the session menu) and session count (`503`); storage I/O failures return `storage_error` (`503`); an annotation that `duplicate_annotation` or a create op would refuse (a legacy non-embedded image URL, an incomplete or unsafe reference) refuses the whole copy (`400`; MCP: the ingest/reference error) with nothing created; source missing: `404` |
| POST | `/api/sessions/{id}/save-view` | Save a session's view as a new session; MCP: `save_session_view` (same raw arguments, same result). Body `{name, expected_revision}`, both required: `name` 1–200 chars (names may collide), `expected_revision` a non-negative integer equal to the source `seq`. Success: `{success: true, kind: "saved_session", source_session_id, source_revision, session_id, revision, session_url, missing_node_ids}`; `session_url` is the canonical link or null. Copies the description, `node_refs` (hidden ones too), positions, hidden/dimmed node and edge ids, `edge_intensity`, `shape_overrides`, `type_shapes`, `shape_revisions` and annotations with fresh IDs; not presence, leases, activity, undo history, appearance receipts or graph content. Requires source read (denied: `404`), create permission and graph read on every referenced node, annotation target and group member: one existing node the caller cannot see, or a missing one under graph narrowing, is `403 access_denied` with no id or count; otherwise missing ids are kept and listed in `missing_node_ids`. The copy is published, then access is assigned (`assign_copied_session_access`, target `save_session_view`); if that fails, the hook's optional `revoke_copied_session_access` runs and the copy is removed before `403`. Failures are `{success: false, error}`: `invalid_request` 400, `access_denied` 403, `session_not_found` 404, `revision_conflict` 409 (with `current_revision`), `session_busy` 409, `staged_changes` 409 (source holds staged entries), `invalid_presentation` 422 (invalid or unsafe annotation), `session_too_large` 413, `too_many_sessions` 503, `storage_error` 503 |
| POST | `/api/sessions/{id}/insert-template` | Insert a template with `template_id`, required `x` and `y`, and optional `mode`, `expected_revision` and `template_revision`; MCP: `insert_template`. Copy mode is the default and returns a template-key-to-new-node-ID map; `mode=reference` inserts source nodes. Returns fresh annotation IDs and shape fallbacks; stale revisions return `revision_conflict` (409). A copy whose failed write could not be fully undone returns `storage_error` (503) with `rollback_incomplete: true` and `residue` (`node_ids`, `edge_ids`, `staged_keys`, `session_restored`); with `SESSION_BACKEND=postgres` a copy commits in one transaction and leaves no residue. |
| POST | `/api/sessions/{id}/templates` | Capture a template at `expected_revision` with `name`, optional `description`, `tags`, `node_ids` and `annotation_ids`. Omitting both selections captures the whole session; MCP: `save_template`. Requires session read and create permission; a fresh template id never names a session, and a hook with `assign_copied_session_access` is called (target `save_template`, `session_id` the source) to give the creator access to it before it is stored (refused: `403`, nothing stored). Template failures are `{success: false, error}`: `invalid_request` 400, `access_denied` 403, `session_not_found` 404, `template_not_found` 404 (deleted or never existed; ids are not reused), `revision_conflict` 409 (with `current_revision` on the template), `session_busy` 409, `staged_changes` 409, `invalid_presentation` 422, `nodes_limit`/`edges_limit`/`annotations_limit` 413, `storage_error` 503 (also an unreadable stored template). Each template is authorized as a session with its id, under the session targets |
| GET | `/api/templates` | List accessible templates; optional `query`, repeated `tags` and `limit`; MCP: `list_templates` |
| GET | `/api/templates/{id}` | Read a template; MCP: `get_template` |
| PATCH | `/api/templates/{id}` | Update `name`, `description`, or `tags` at `expected_revision`; optional `replace_from` contains `session_id`, `expected_revision`, and optional selections. Capture failures identify `field: replace_from`; MCP: `update_template` |
| DELETE | `/api/templates/{id}` | Delete at query parameter `expected_revision`; MCP: `delete_template` |
| GET | `/api/sessions` | List session metadata, including server-provided `session_url` (null without a public base URL), `content_seen` (whether it ever held nodes, annotations or staged changes; true for a session stored before the field existed) and `opened_at` (when it was last opened, or null) |
| GET | `/api/sessions/{id}` | Get a session (meta + state + presence roster and `session_url`); `?resolve=true` also returns rehydrated nodes/edges. Opening a session that never held content restarts its `SESSION_EMPTY_RETENTION_HOURS` clock, as joining its stream does |
| PATCH | `/api/sessions/{id}` | Rename a session (`{name, client_id?}`). get-or-create: materialises the session server-side if it only existed client-side; a session materialised this way (or by joining its stream) is always `direct`, whatever `SESSION_WRITE_MODE_DEFAULT` says. Routed through the op protocol as a `session_renamed` state op, so the rename is sequenced and visible to `since_seq` catch-up, not just a full snapshot — design §8.2 R7/R8. With `write_mode`: switch an existing session `direct` → `staged` (asks the hook as `set_session_write_mode`; fans out as a `write_mode_changed` op); `staged` → `direct` is `409 write_mode_irreversible`. A storage I/O failure is `503 storage_error` |
| DELETE | `/api/sessions/{id}` | Delete a session (`?client_id=` names the deleter in the broadcast, which carries the session's `write_mode`, as does the answer `{deleted, id, write_mode}`). A staged session holding staged changes is `409 layer_not_empty` unless `?discard_staged=true`; deleting a staged session retires its id for good (asks the hook under the session lock as `delete_visualization_session`, with `graph_operation=discard` when discarding) |
| POST | `/api/sessions/{id}/ops` | Apply an ordered op batch (`{client_id, base_seq, ops}` → `{applied, seq}`); server-ordered LWW, monotonic `seq`. Bounded per batch by op count (≤ 500) **and** body size (≤ 256 KB → `413` — an op carrying a validated embedded image is budgeted separately instead, per "Image annotation tool" below), plus the session's cumulative image/document totals checked after each batch, plus a per-client token bucket (200 burst, 100 ops/s refill → `429`; a batch of more ops than the full burst can never be admitted however long the client waits, so it is refused as `413` without drawing from the bucket; the browser client chunks its queue at that burst so it never sends one) — design §3.9. An op that would update/delete an annotation another client currently holds a live **edit lease** on is rejected whole-batch (`409`, `LeaseConflict`) rather than silently overriding it — this is the browser write path; the synchronous MCP write path checks the same lease at its own mutation boundary too (the MCP annotation edit-lease guard), surfaced there as `lease_conflict` rather than an HTTP status — see docs/ANNOTATION_CONTRACT.md's "Operation timing and leases" section. Server-emitted ops (`session_described` and the staged-change ops) are refused as unknown (`400`). The batch also handles `edit_lease_acquired`/`edit_lease_released` themselves (exclusive annotation edit leases): first-actual-editor-wins, unlike the advisory `selection_claimed`/`selection_released` presence pair — see "Edit leases vs. selection claims" below  Appearance operations `node_shape_set` and `type_shape_set` require `appearance_version: 1` on the batch and session mutation permission; see [the appearance operation contract](../docs/design/NODE_SHAPES.md#shared-sessions) for version, operation ID and target revision fields. Incompatible writers to appearance-enabled sessions and stale appearance revisions receive `409`. |
| POST | `/api/sessions/{id}/annotations/image` | Human GUI clipboard-paste / file-upload image ingest (`{client_id, x, y, image_data\|image_url, ...}` → `{annotation, revision}`). Runs the same `image_ingest.py` validate/optimize/embed pipeline and `SessionManager.upsert_image_annotation` budgets as the MCP `create_image_annotation` tool — see "Image annotation tool" below. Body is checked against a pre-parse `Content-Length` cap (2× `DEFAULT_MAX_SOURCE_IMAGE_BYTES` → `413`) before it is buffered, the same reasoning as `POST .../ops` above; `image_ingest.py`'s own checks apply the tight per-image bound once the body is decoded. The response is informational only: the annotation is attributed to a dedicated `human-image-ingest` client id (not the caller's `client_id`) so the pasting browser's own SSE subscription receives and applies the embedded result instead of the echo being dropped as a self-authored op. Replacing an existing image annotation another client holds a live edit lease on is rejected the same way (`409`), checked against the posting browser's real `client_id` before the marker substitution above applies. That pre-check only catches a lease that already existed before the (awaited) fetch/optimize step; the authoritative check inside `SessionManager.upsert_image_annotation` itself catches one acquired by another client during that step too, surfaced as the same `409`/`LeaseConflict` — see docs/ANNOTATION_CONTRACT.md's "Operation timing and leases" section. Because that marker is the same string for every human upload, the `429` token bucket here is keyed on the request source (the spoof-resistant key `GET /api/sessions/{id}` already throttles on) rather than on the marker or on the caller-supplied `client_id` — the former would put every user on the server in one bucket, the latter is a browser-held value a caller could rotate to mint fresh budgets. It is a bucket of its own, not the `/ops` one, so the two keyspaces cannot collide. This depends on `TRUSTED_PROXY_HOPS` being set to match the deployment: left at `0` behind a reverse proxy, every request resolves to the proxy's own address and the per-user separation collapses back into one bucket — the same caveat docs/MULTI_USER_SESSIONS_DESIGN.md records for the lookup throttle |
| GET | `/api/sessions/{id}/stream` | SSE fan-out: presence, applied ops, selection claims, edit leases, and broadcast MCP commands (`{"type": "command", ...}` — every connected client applies these, not just one browser). Query `client_id`, `name`, `since_seq` (op catch-up or full-snapshot fallback). A slow consumer whose queue overflows is sent a fresh full snapshot rather than diverging. EventSource-opened, so it bypasses Basic Auth (protected by the unguessable session id — design §3.9) |
| GET | `/api/sessions/{id}/activity` | Recent per-session annotation/canvas activity, newest first (`?actor=`, `?limit=` up to 500) — `backend/core/session_activity.py`, persisted with the session, bounded to 500 other records plus 500 node-membership records / 7 days (membership stores a count and at most 100 IDs, once). Covers the `UNDOABLE_OPS` kinds (annotation create/update/delete, node move, layout apply, node show/hide) plus the `RECORDED_ONLY_OPS` (staged-change discard/merge), which carry no inverse and are never undone; node additions/removals the server applies (MCP add/remove tools and every visualization push to a stored session, including auto-add agent additions, actor `auto-add-agent:<agent_id>`) and a browser's explicit `nodes_added`/`nodes_removed`/`nodes_replaced` ops are recorded once per change without undo (a replace or clear is one record); other state ops (edges_*, group/session renames and descriptions) are out of scope for this log |
| POST | `/api/sessions/{id}/undo` | Revert the requesting actor's own latest not-yet-undone activity record (`{client_id, expected_revision?, activity_id?}` → `{undone_activity_id, undone_op, applied, revision}`). With `activity_id`, that record instead — the actor's own or the AI assistant's (`mcp-agent`), under the same conflict check; the chat's undo link uses it with the `session_activity_ids` a chat reply returns. `/redo` rejects `activity_id` with `400`, replaying its stored inverse op through the same synchronous op path as a direct write (broadcast over the stream like any other op). `404` if the actor has nothing eligible, `409` if the affected state changed since (conflict), if the annotation the inverse op would touch is held by another client's live edit lease (`LeaseConflict` — undo is a browser write and answers to the same rule as `POST /ops`; actor-scoping does not cover it, since the action is the caller's own but the annotation may have come under another client's lease since — retryable, unlike the state-changed conflict), or the session is mid-write (retry), `429` rate-limited. A mismatched `expected_revision` is a fourth `409` (`expected revision N, session is at M`). All four are distinguished only by their prose `detail`; the web UI branches on it in `classifyUndoError` so the retryable ones do not read as permanent — it never sends `expected_revision`, so it handles three of the four. Surfaced in the web UI as the Activity drawer's Session tab (`frontend/web/src/components/ActivityDrawer.jsx`) |
| POST | `/api/sessions/{id}/redo` | Reapply the requesting actor's most recently undone activity (`{client_id, expected_revision?}` → `{redone_activity_id, redone_op, applied, revision}`). Uses the same persistence, stream broadcast, revision, lease, rate-limit and conflict checks as undo. A fresh action invalidates that actor's redo future; older records without a stored forward op cannot be redone. |
| POST | `/api/sessions/{id}/summon` | "Bring everyone here" (`{client_id, bounds: {x, y, width, height}}` → `{bounds, connected_clients}`): broadcasts an ephemeral `{"type": "viewport_summoned", client_id, summoned_by, bounds}` stream event asking every client connected to *that* session to fit the model-space region (x/y = top-left, pixels at zoom 1). Never persisted, sequenced or replayed, so a client joining later is not moved. `summoned_by` is the display name the request's `client_id` joined presence with (no free-text name is accepted; like `/ops`, `client_id` is self-asserted, so the name is a label, not an authenticated identity). Asks the hook as a mutate under its MCP twin's name `summon_session_viewport`, draws from the `/ops` token bucket. `400` invalid bounds (each value a finite number within ±1e7, width/height positive), `403`, `404` unknown session (never created), `429` rate-limited |
| GET | `/api/user-preferences` | `{signed_in, preferences: {hideClassicSurfaces}}` for the user principal the auth middleware authenticated; a missing value is its default. Anonymous requests and the shared instance token get `signed_in: false` and the defaults, never a stored value |
| PUT | `/api/user-preferences` | Save the known keys of the body (`{hideClassicSurfaces: bool}`) for that user and answer as GET. No signed-in user is `403`; a failed write is `503` and leaves the previous saved value |
| GET | `/api/shape-library` | Saved node shapes: `{revision, entries: {key: {name, definition, revision}}}`; deleted entries and owners are withheld. The stream's first event carries `library_revision`, and a library edit or delete sends `{"type": "library_invalidated", "key", "revision"}` to the streams of the sessions referencing that entry; the browser fetches this endpoint before it resolves session state — see [live-writers.md](../docs/design/node-shapes/live-writers.md#library-invalidation-and-reconnect) |
| GET | `/api/shape-library/{key}/usage` | `{revision, usage, template_usage, template_usage_token}`: how many persisted sessions, open or closed, and live templates reference the saved shape; never which ones. `404` for a missing or deleted key. A client shows this count before an edit or delete and sends them back as `expected_usage` and `expected_template_usage`, along with the opaque token as `expected_template_usage_token` |
| POST | `/api/shape-library` | Create a saved shape (`{key, name, definition}` → `201 {key, name, definition, revision, deleted}`). Needs the identity the auth middleware authenticated (the request scope's principal), recorded as owner; an `owner`/`identity` body field or actor header is ignored. No authenticated identity, or a refusal by the library's one `authorize` policy (`backend/core/shape_library.py`), is `403 library_forbidden` and persists nothing. A key in use or deleted earlier is `409 library_conflict`: keys are never reused |
| PUT | `/api/shape-library/{key}` | Edit a saved shape (`{name, definition, expected_revision, expected_usage, expected_template_usage, expected_template_usage_token}`); the owner is kept. A revision or usage that changed since the user's review is `409 library_conflict` with the current `revision` and `usage`, and nothing changes. Same identity and policy rule as create; a commit invalidates the referencing sessions' streams |
| DELETE | `/api/shape-library/{key}` | Tombstone a saved shape (`?expected_revision=&expected_usage=&expected_template_usage=&expected_template_usage_token=`, checked like an edit). References in open and closed sessions resolve to the built-in card; the key stays reserved |

#### Edit leases vs. selection claims

`selection_claimed`/`selection_released` are a purely cosmetic, advisory
presence marker ("who has this selected") — the map is last-write-wins
(`ClaimMap`) and nothing checks it before a write. `edit_lease_acquired`/
`edit_lease_released` (`LeaseMap`) are the exclusive mechanism a write is
actually checked against: acquired only when real editing starts (a text
field opens, a geometry gesture begins, a property editor opens, a bulk
mutation or undo is about to touch the annotation), first-actual-editor-wins
(a second acquisition attempt is refused, not given a takeover), renewed
while editing continues, and released on completion, expiry (same 30 s TTL)
or disconnect. See `docs/ANNOTATION_CONTRACT.md`'s "Two-client conflict
matrix" for the write-side behaviour this produces.

Session state is server-owned: the browser no longer uploads canvas state, and
MCP query tools read visible nodes / selection from the shared-session store
(the step-4 `PUT /api/sessions/{id}/state` full-state save and the legacy
`PATCH /sessions/{id}/state` upload were removed in step 8 — design §3.8).

### Authentication and the unauthenticated read surface

Authentication is opt-in. It is active only when a password (`AUTH_PASSWORD`) or
bearer token (`AUTH_BEARER_TOKEN`) is configured together with an activation flag
(`AUTH_ENABLED` or `MCP_BASIC_AUTH`). See `backend/api_host/middleware.py`.

When auth is **active**, the middleware guards all endpoints except the public
health/readiness/info routes, the sign-in and logged-out pages with the
favicons, branding files and web app manifest they load, and the id-protected
session SSE streams.

The ARD discovery manifest, `GET`/`HEAD /.well-known/ard.json`
(`backend/api_host/discovery_routes.py`), is public too when
`discovery.mode` is `listed` or `public`; with `off` (the default, also when
`discovery_config.json` is missing) the route does not exist and the path
answers like any other unknown path. Auth exempts only `GET` and `HEAD` whose
undecoded ASGI `raw_path` and decoded path both equal `/.well-known/ard.json`,
so percent-encoded, case, trailing-slash, double-slash and dot-segment variants,
and methods other than `GET`, `HEAD` and `OPTIONS` on the exact path, get no
exemption: the middleware treats them like any other path (`401` without
credentials when `AUTH_ENABLED=true`). `OPTIONS` skips auth on every path, so
on the exact path the CORS middleware answers a preflight and a plain `OPTIONS`
gets `405`, as does any other method the middleware lets through. The
session-binding middleware passes the path through without reading session
headers.

The manifest is built at startup (and, in `public`, rebuilt after Skill node,
schema and skills catalogue changes; see
[PROFILES.md](../docs/PROFILES.md#ard-discovery-discovery_configjson)) from `discovery_config.json` and fixed
core strings, validated against the pinned ARD entry and MCP server card
schemas, and served from memory: one MCP server entry with
`identifier` `urn:air:<publisher_domain>:<slug>:mcp`, the configured text and an
inline server card whose only remote is `<public_base_url>/mcp`
(streamable HTTP). `public` follows it with one `application/agent-skills+md`
entry per built-in skill and per Skill node with `metadata.discoverable: true`
that the MCP skill read check allows for a caller with no identity, each
checked like `DiscoveryProvider` output (see
[PROFILES.md](../docs/PROFILES.md#ard-discovery-discovery_configjson)). A request
never touches storage, and credentials, cookies, actor and `Host` headers do not
change the response. Responses are `application/json` with
`Cache-Control: public, max-age=<cache_max_age_seconds>`, a strong `ETag` (the
SHA-256 of the body), `Last-Modified` (the discovery file's modification
time) and `X-Content-Type-Options: nosniff`; a matching `If-None-Match`
(weak comparison, or `*`) gets `304` with the same headers. The route adds no
CORS headers of its own.

Unsafe requests authenticated with Basic credentials require `Sec-Fetch-Site: same-origin`
or `Sec-Fetch-Site: none`, or a non-empty `X-Requested-With` header (for example,
`X-Requested-With: api-client`). This prevents cross-site forms from writing with
cached browser credentials; it also applies to raw-body routes.

The request actor that the authorization hook, audit records and runtime context
see is the authenticated identity: `ActorHeaderMiddleware` strips the inbound
`x-communityoverview-actor-id`, `-actor-type`, `-auth-source` and `-actor-name`
headers on every request, auth active or not, and the auth middleware then
supplies the Basic username (or the configured user, for a session cookie) with
auth source `basic` or `session`, and that username as the actor's display
name. A bearer token carries no user, so its requests bring no actor of their
own. Any field still empty after this falls back to the operator's
`COMMUNITYOVERVIEW_ACTOR_ID`, `_ACTOR_TYPE` and `_AUTH_SOURCE` environment
variables (`backend/runtime/request_context.py`): with those set, a bearer or
unauthenticated request gets that configured default actor, never one a client
chose; with them unset it has no actor (auth source `anonymous`). The display
name (`x-communityoverview-actor-name`, at most 128 printable characters) has no
environment default; it is read only for an actor that came from the headers.
Staged entries record it as `staged_by_name`, merged events as
`origin.staged_by_name` and every mutation's attribution as
`actor.display_name`, so change history and the staged review show who made a
change by name; without one the UI shows the actor id.
`TRUST_FRONT_LAYER_ACTOR=true` (default `false`) keeps the inbound headers
instead, filling them from the authenticated identity only where absent; an
inbound `-actor-name` is dropped unless `-actor-id` is also set, so a name is
never attached to an identity it did not come with. It is
safe only behind a front layer that every request passes through and that
strips all four inbound actor headers (`-actor-id`, `-actor-type`,
`-auth-source`, `-actor-name`) and sets its own, such as a hosted ingress
middleware that wraps this app in-process (`app.add_middleware` after
`create_app`), so no request reaches the app without it. Behind anything else, such
as a reverse proxy that can be bypassed or that forwards client headers, any
client could choose its actor.

Behind the MCP OAuth gateway with gateway verification configured
(`MCP_GATEWAY_*` above, [ADR 0017](../docs/adr/0017-gateway-user-assertion.md)),
`/mcp` and `/mcp/*` are decided first by the gateway's signed user assertion in
`X-CommunityOverview-Gateway-Assertion`: a verified one authenticates the
request as its `sub` with auth source `gateway` and display name its `name`
claim, else its `email`, else its `sub`; its `sub`, `email`, `idp`, `scope` and
any `name` are left in the request scope under
`communityoverview.gateway_identity`; one that fails is 401, never a fall-through
to anonymous or to core credentials. Every other path keeps the handling it has
without the gateway. The header is removed from every request by the outermost
middleware whether or not verification is configured, so nothing in the app
ever reads a client-sent copy.

When auth is **not** active (the default standalone posture), the instance is an
open read/write surface by design:

- The REST graph endpoints, `/execute_tool` (limited to the read-only
  `SAFE_TOOLS` allow-list in `backend/api_host/tool_routes.py`), **and the full
  graph export** (`GET /api/export`, `GET /api/export/archive` and
  `GET /export_graph`) are all reachable without credentials.
- A full graph export is therefore an **unauthenticated read on an
  auth-disabled instance**, consistent with the other `SAFE_TOOLS` reads. This is
  intentional for open/standalone deployments. If a deployment must keep graph
  contents private, enable authentication — do not rely on export being
  privileged while other reads are open.

Legacy MCP visualization-push channel (single-consumer; delivers AI-pushed
visualization commands to the browser). The browser opens this only until the
op-protocol stream above has connected for the session, since that stream's
broadcast `command` events reach every collaborator instead of just one:

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/sessions/{id}/stream` | SSE stream delivering MCP visualization commands to the browser. A connected stream signals that a browser is present to receive pushes |
| POST | `/sessions/{id}/trigger-token` | Mint (or rotate) the session's pulse-trigger token, returning `{session_id, trigger_token, pulse_path}`. Called by the session's own browser; runs under the graph authorization seam (permissive in open core, hosted-gatable). Re-minting revokes the prior token |
| POST | `/sessions/{id}/pulse` | External trigger: play a visual pulse on a node in the live session. Body `{node_id, style?, color?, duration_ms?}`; authenticated with the trigger token via `Authorization: Bearer` or `?token=`. Emits a `node_pulse` command over the SSE session-push channels (best-effort dispatch — `success` means dispatched, not that a browser was watching). `401` without a valid token, `429` when the per-source lookup bucket is exhausted, `422` for a malformed body |
| POST | `/sessions/{id}/auto-add-agents` | Create a session-scoped auto-add agent. Body `{node_types?, keywords?}` (at least one required, else `400`); returns `{success, agent}`. Runs under the graph authorization/mutate seam (permissive in open core). Materialises the push session so the agent survives the prune while the session is live |
| GET | `/sessions/{id}/auto-add-agents` | List the session's auto-add agents (`{success, agents}`) |
| DELETE | `/sessions/{id}/auto-add-agents/{agent_id}` | Remove one auto-add agent (`404` if unknown). Also under the mutate seam |

External systems (e.g. a customer-registration webhook) call the pulse endpoint
to draw a user's attention to a node; the trigger token is a capability-scoped,
in-memory, per-session secret that dies with the session.

**Session-scoped auto-add agents.** An auto-add agent watches for newly created
nodes matching a pattern (`node_types` and/or `keywords`) and adds each match to
one session's live view — additively (reusing the `add_to_visualization` push
path), never clearing existing content. It is bound to a single session: its rule
lives in memory keyed by session id, only ever pushes to that session (never
leaking into another), and is pruned when the session goes away. It is a
deterministic reactor on the synchronous `node.create` event — no LLM, and it
never mutates the graph, so no loop prevention is needed. The same operations are
exposed as MCP tools (`create_session_auto_add_agent`,
`list_session_auto_add_agents`, `remove_session_auto_add_agent`) so an assistant
can configure one. See `docs/EVENT_SUBSCRIPTIONS.md`.

### MCP Tools

The five dedicated system-node create tools below are also exposed to the built-in
assistant. Each takes a typed `config` object, uses the UI's `add_nodes` mutation
authorization, and returns `created_node_id` on success. They accept
`visualization_session_id` and `expected_session_seq` for staged sessions; linked
nodes are staged together and only become active after merge. The existing
generic mutation tools remain available for editing and legacy configurations.

| Tool Name | Description |
|-----------|-------------|
| `search_graph` | Search nodes by query; the assistant discovers attachment candidates with `match_mode="any_term"` and distinctive English/Swedish synonyms |
| `list_node_attachments` | List attachment metadata with an untrusted-content envelope; `node_id` required |
| `read_node_attachment` | Read a located character window; `node_id`, `attachment_id`, optional `offset` and `max_chars` |
| `search_node_attachments` | After graph discovery, rank cited passages from 1–20 returned `node_ids`; required `query`, optional `top_k`. Answers cite node, attachment, filename and locator and explicitly report unreadable and budget-skipped files; those files cannot establish absence of a topic |
| `show_graph_widget` | Search nodes projected to canvas fields and edges, returned with an MCP Apps UI link (`_meta.ui.resourceUri` → `ui://community-graph/graph-widget.html`) so Claude/ChatGPT render the interactive widget; MCP only, not in the chat/REST tool map |
| `get_node_details` | Get full details for a node |
| `get_related_nodes` | Get nodes connected through visible nodes only |
| `find_similar_nodes` | Find nodes with similar names; an exact case-insensitive name or alias match scores 1.0 (`match_reason` says which) and ranks first |
| `add_nodes` | Add new nodes and edges. A node `id` that is neither a UUID nor an existing node's is a placeholder: the server assigns the id, edges in the same call (and a SavedView's `metadata.node_ids`) follow it, and `id_mapping` maps placeholder to id. The in-app assistant does the same; REST `POST /api/nodes` keeps supplied ids |
| `create_agent` | Create an Agent (enabled by default) plus its internal EventSubscription and relationship; `agent_mode` `manual` (default, `task_prompt`), `built_in` (`built_in_id`) or `external` (`external.connector_id`, `external.secret_ref`); `stringency` `free`, `follow_conventions` (default) or `strict` |
| `get_agent_modes` | Agent modes and their configured choices; with `agent_id`, that Agent's availability (MCP only) |
| `create_event_subscription` | Create a subscription with validated filters and a public HTTP(S) delivery URL |
| `create_skill` | Create a Skill with nonempty content and when-to-use instructions; `discoverable` (default `false`) lists it in a `public` ARD manifest |
| `create_active_knowledge_collection` | Create a collection with a validated, unique kiosk short name |
| `create_collection_response` | Persist answers and link the response to its collection by ID |
| `update_node` | Update node properties |
| `batch_update_nodes` | Update many nodes in one call (max 100); partial success — one node failing (not found, conflict, forbidden) does not stop the others; rejects the whole call on over-cap or duplicate ids; in a staged session the applied nodes stage as one change, refused whole on a policy denial or a full session; result is compact with per-node status but no full node bodies |
| `delete_nodes` | Delete nodes by ID |
| `update_edge` | Update an edge's `label`, `type` or `metadata` in place; keeps its id and history, stages in a staged session, `expected_revision` optional |
| `archive_nodes` / `unarchive_nodes` | Hide/restore nodes via the `archived` flag (see Archived lifecycle) |
| `archive_edges` / `unarchive_edges` | Hide/restore edges via the `archived` flag |
| `describe_graph` | Describe visible graph content and relationship patterns, plus the coverage description when one is configured |
| `get_graph_stats` | Get graph statistics |
| `connect_to_visualization_session` | Check that a session id resolves, and how many clients are watching it (`connected_clients`) |
| `get_session_activity` | Read retained session annotation/canvas activity, newest first, with the same read authorization as session state. `session_id`, `limit` (1–500, default 50), `offset` (nonnegative, default 0), optional `action` (exact op name, filtered before paging). Returns `activity` with prior annotation/inverse data, `total` matches and nullable `next_offset`. No writes; retention is 500 membership records plus 500 other records / 7 days. New records can shift offset pages. |
| `get_visualization_session_state` | Read a session's visible and selected node ids. `node_count` counts every node the session references, hidden ones included (the same meaning as in `get_visualization_layout`, `add_nodes_to_session` and the session resource); `visible_node_count` counts `visible_node_ids` only |
| `clear_visualization` | Clear the canvas in the browsers displaying a session (refuses unless a client is on the op stream or draining the legacy push channel; a leftover registry entry does not count, see below) |
| `get_visualization_layout` | Read every node's model-space position, type and status in an open session, the edges between its nodes, a suggested arrangement by connection and the current selection (for an agent to arrange the nodes); a group member is reported absolute, though stored relative to its group as the canvas keeps it |
| `apply_visualization_layout` | Move nodes in an open session by absolute positions or deltas (a group member's absolute target is stored relative to its group); applied atomically, animated on the canvas, and mirrored live to all connected browsers |
| `summon_session_viewport` | Move every client connected to a session to one model-space region — `bounds` `{x, y, width, height}` or the bounding box of `node_ids` on the session's canvas (each must be placed and readable by the caller; in a staged session, the composed view; a group member's parent-relative position is offset by its group's origin). Ephemeral (nothing stored; later joiners are not moved), animated unless the viewer prefers reduced motion; the viewer sees who summoned them (`display_name`, default "AI assistant") with a Return action. Asks the hook as a mutate; draws from its own MCP rate budget; returns `connected_clients` |
| `add_nodes_to_session` | Put a known set of nodes on a session's canvas by id (additive, skips ids the caller may not add) |
| `remove_nodes_from_session` | Take a known set of nodes off a session's canvas by id (stored state, no browser needed; skips ids not in the session) |
| `create_visualization_session` | Create a new empty session (optional non-unique name; server assigns a default when omitted; optional `write_mode`, see Staged sessions); `storage_error` on a storage I/O failure, with no session created |
| `copy_visualization_session` | Copy a session to a new session named `Copy of <source name>`, keeping its canvas, appearance choices and write mode; a staged source's unmerged staged changes become staged changes in the copy, staged by the copier (asked once for stage permission, only when there are any; merging them is checked as any merge). Graph nodes and edges stay shared and the graph is never written; annotations get fresh ids and no creator attribution; presence, leases, activity and undo history are not copied. Requires create permission plus read permission on the source, and stage permission when the source holds staged changes; a hook holding per-session roles (`assign_copied_session_access`) gives the copy the source's assignments capped at the copier's rights, with the copier as owner, before the copy is saved; a refusal of any of these is the access-denied result (`error_code: access_denied`) and says nothing about the source. Errors: the invalid-id message for a malformed `session_id`, `session_not_found`, `too_many_sessions`, `session_too_large`, `session_busy`, `storage_error` (storage I/O failure); a write-mode refusal such as `staged_unsupported` (staged source where staged sessions are not enabled) as its code with a `message`; an annotation the ingest rules refuse (a legacy non-embedded image URL, an unsafe reference target) as the annotation-validation message in `error`. Every refusal leaves no new session |
| `save_session_view` | Save a session at `expected_revision` as a new, independently editable session named `name`; arguments are taken raw and validated as for `POST /api/sessions/{id}/save-view`, with the same result and error codes. Returns `session_url` to hand to the user |
| `set_session_write_mode` | Switch a session `direct` → `staged` (`write_mode_irreversible` the other way) |
| `list_visualization_sessions` | List existing sessions, most recently updated first |
| `get_visualization_session` | Inspect one session's resource metadata (incl. node count) |
| `rename_visualization_session` | Set or clear a session's display name (draws one unit from a rate budget of its own; `rate_limited` when spent); `storage_error` on a storage I/O failure |
| `describe_visualization_session` | Set or clear a session's description — its purpose, progress and what the next participant should pick up (at most 4000 characters; kept by `clear_visualization`; sequenced as a `session_described` op; draws one unit from a rate budget of its own); `storage_error` on a storage I/O failure |
| `delete_visualization_session` | Permanently delete a session — requires `confirm=true` (a confirmed call draws one unit from a rate budget of its own; `rate_limited` when spent). A staged session with staged changes also needs `discard_staged=true` (`layer_not_empty` otherwise) |
| `list_sticky_notes` | List every sticky note in a session (id/text/x/y/w/h/color/font_size/rotation/z/locked) |
| `create_sticky_note` | Create a sticky note at a model-space position, or replace one by id (create/upsert) |
| `update_sticky_note` | Partially update a sticky note's content, style, position, size, rotation, layer order and/or lock state |
| `delete_sticky_note` | Delete a sticky note by its stable id |

Two independent things can be true of a session id, and
`connect_to_visualization_session` reports both rather than collapsing them:

- `has_stored_state` — the session exists in the session store. State is
  server-owned, so the tools that act on it (`add_nodes_to_session`,
  `remove_nodes_from_session`, `get_visualization_layout`,
  `apply_visualization_layout`) and
  `get_visualization_session_state` work with no client connected, and a browser
  opening the session later picks up what was put there meanwhile. A store entry
  is created by `create_visualization_session` or lazily by a browser's first
  change, so a browser sitting on an unchanged session has none yet and those
  tools report not-found until it materialises.
- `connected_clients` — clients reporting presence on the session's op stream
  (the same count `get_visualization_layout` returns). A push carrying the
  `visualization_session_id` parameter goes to the op-stream hub *and* the
  legacy push registry, so it can still reach a browser that has only the legacy
  stream open and reports no presence; `message` states which case the session is
  in. The legacy channel counts only while something is draining it
  (`SessionRegistry.has_consumer`), never because a registry entry exists — see
  "Why an entry in the push registry is not a consumer" below.
  `clear_visualization` gates on the same two facts: it refuses unless a client
  is on the op stream or draining the legacy channel.

A session id with no stored state and nothing draining its legacy push channel is
reported as not found, by both read tools.

**A push reports its own delivery.** `search_graph` and `get_related_nodes` add
a `visualization_delivery` object to their result whenever a
`visualization_session_id` was given. Nothing is added when it was not, so the
field is additive and does not bump the session contract version (§9):

| Field | Meaning |
|---|---|
| `requested` | Whether a push was attempted at all. |
| `delivered` | A live consumer took the command: the legacy queue accepted it **and** something is draining that queue, or the hub published it **and** at least one client is on the op stream. Neither half suffices alone. |
| `status` | `"delivered"`, `"not_delivered"`, `"unknown"`, or `"not_requested"` when no session id was given. `"unknown"` is the one case where `delivered: false` does **not** mean the push failed — see below. |
| `live_consumers` | Consumers actually attached to the session: those draining the legacy queue plus the op-stream presence count above. A queue entry with nothing draining it counts for nothing here. |
| `warning` | Present only when undelivered, naming the state that made it so. |

For a stored shared session the server is the single writer of a push's
`node_refs`, even with no connected browser: additive and in-place-update results
add their nodes, and replacements and clears replace the membership. The `nodes_added` or `nodes_replaced` op is
broadcast before the command, so every browser renders membership from it and
none writes it back. That op also carries the layout and a server-assigned position for every
node it brings in without one. It applies
all-or-nothing: if any part fails, nothing is stored and the command is not
broadcast. A change is one activity record, attributed to
`mcp-agent`, or to `auto-add-agent:<agent_id>` for a session auto-add agent's
push. The server writes membership for browsers too: their autosave never
carries it, and a user's own add, removal or clear is sent as one explicit
`nodes_added`, `nodes_removed` or `nodes_replaced` op.
Reading stored state confirms membership, not delivery to a live canvas. A
push to a session a browser holds only on the legacy stream materialises it
first, so the server applies that membership too and no browser sends it.
Undelivered is not the same as discarded, though: when the session has a legacy
registry entry with nothing draining it, the command still waits in that
entry's bounded queue (oldest dropped first), and a browser that opens the
session before the entry expires drains it and may apply it then. So an
undelivered push can still change a canvas later; `delivered` reports only
whether a consumer was attached when it was sent, not whether it is applied later.
A routine that refreshes a canvas on a schedule has to check `delivered` instead
of reading a successful search as a refreshed canvas. Do **not** substitute `connect_to_visualization_session`'s reachability
verdict for that check either: it is read before the push, and a consumer
present then can be gone by the time the push is sent. It does agree with the
delivery report on the state that matters most — a registry entry with nothing
draining it is reported as unreachable by both.

`live_consumers` can be non-zero while `delivered` is false: a client that joined
a session the store does not hold is genuinely connected, but `push_command`
publishes only for a stored session, so nothing was sent to it. The `warning`
names which state applies, and each failure gets its own clause rather than
borrowing one, because the two hub calls fail independently and do not mean the
same thing:

- **The publish raised.** Nothing reached the hub at all. Knowable, and reported
  as such — not as "the session has no stored state", which is a different state
  with the same two falsy booleans.
- **The publish succeeded but the presence count could not be read.** The command
  *did* go to the hub's subscribers; only their number is unknown. This is the one
  case where `delivered: false` does not mean the push failed, so `status` is
  `"unknown"` and the warning opens "It is not known whether anything received
  this push". Calling it a non-delivery would deny a push that may well have
  landed — the mirror of the false positive this report exists to remove.
- **The publish returned falsy *and* the presence count could not be read.**
  Nothing was published (a falsy return establishes that the store does not hold
  the session), so this is a non-delivery — but the clause says the count was
  unreadable rather than claiming nobody is connected, which the code never
  established.

`live_consumers` is a sum across both channels, so one browser can account for
two during a page load: the frontend holds the legacy `EventSource` until the op
stream is ready. Read it as "consumer connections that would receive this
command", not as a count of people watching.

**Why an entry in the push registry is not a consumer.** A registry entry is
created by `get_or_create`, including by `mint_trigger_token` and the session
auto-add tools with no browser involved. Nothing removes it when the SSE
connection closes, and `push_command_sync` refreshes `last_seen` on every push
while `cleanup_stale` keys on `last_seen` — so a session that is being pushed to
is *never* TTL-evicted, and an entry outlives the browser that created it
indefinitely. "The queue accepted the command" therefore cannot support a
delivery claim on its own: without the consumer ref-count
(`SessionRegistry.consumer_count` / `has_consumer`, held for as long as
`stream()` is draining the queue) a nightly push into a session whose tab closed
months ago would report `delivered: true` forever, and would inflate
`live_consumers` with a reader that is not there. The pre-push checks
(`connect_to_visualization_session`, `get_visualization_session_state` and
`clear_visualization`) use the same consumer count for the same reason.

`delivered` means a consumer was attached when the command was sent, not
that the canvas has finished applying it. `clear_visualization` refuses up front without a consumer. For shared sessions,
command pushes preserve request order behind an in-flight batch. Clear removes
server node references before broadcasting the canvas command and records the
removal once as `mcp-agent`, independently of browser count; browser echoes do
not create user-attributed removal records.

`get_visualization_layout` / `apply_visualization_layout` operate on a shared
visualization session (the `SessionManager` op protocol), so an AI agent
rearranging the canvas is just another collaborator. Coordinates are model space
(zoom/pan independent, pixels at zoom 1, `x`/`y` = node top-left). `apply_*`
carries the move as one `layout_applied` op with a monotonic `revision`;
pass the `revision` from a prior read as `expected_revision` for optimistic
concurrency. Node width/height are not server-owned, so the read tool advertises
`node_width_bounds` (the guaranteed width range of a card node) and a typical
`assumed_node_size` for spacing instead. A write carries an
animation hint (`animate`/`duration_ms`/`easing`); the canvas tweens the batch
from the nodes' current positions to the targets, and a viewer who asked for
reduced motion snaps to the final positions instead (a client-side decision — an
agent just sends the hint it intends). The full geometry and movement semantics —
coordinate model, absolute vs. delta moves, atomic batching and caps, the
animation seam and the `layout_applied` broadcast shape — are the versioned
contract in
[`docs/MCP_VISUALIZATION_LAYOUT_CONTRACT.md`](../docs/MCP_VISUALIZATION_LAYOUT_CONTRACT.md).
Whether the connected canvas actually tweens the hint is a *deployment* fact, not
something a write result can report, so it is published as the `animated_layout`
capability in `get_capabilities` / `GET /api/capabilities`. A deployment whose
canvas does not animate says so by declaring that id in its presentation config —
`{"id": "animated_layout", "name": "Animated layout", "enabled": false}`. A
missing `name` defaults to the id. Capability entries are validated one by one,
like `rest_interfaces`: an invalid entry is skipped with a logged warning and the
rest of the schema config still loads. If a skipped entry declared
`animated_layout`, the capability is reported disabled, never as the enabled
default. The same holds when some *other* part of the schema config is fatally
invalid and the loader falls back to defaults: the validated capability entries
are carried into the fallback config, so a valid `"enabled": false` override
still wins. `get_presentation` / `GET /api/presentation` returns this same
manifest as its `capabilities` field rather than a second, raw copy of the
config. The capability summary in `/info` (`operability.capabilities`) and
`/diagnostics/startup` (`capabilities`) counts `configured` (declared entries
that passed validation) separately from `defaulted` (server-known capabilities
the manifest adds because no valid entry declared them — reported disabled when
the declaring entry failed validation); `enabled` and `disabled` cover the whole
manifest.

`add_nodes_to_session` populates the same shared session directly: it takes the
node ids and applies one `nodes_added` op, so a known set lands on the canvas
without having to craft a search that returns exactly that set. It is additive
and idempotent (ids already in the session are not re-added and leave the
`revision` untouched), goes through the same authorization gate as the other
session writes, and skips — reporting in `skipped` — any id that does not resolve
to a node the caller may add, so a stale id never becomes a phantom session
reference. The ids are resolved under the same mutate decision as the gate, not
a read one, so a node the caller can see but not change is skipped too. Session
state is server-owned, so connected browsers receive the broadcast op and
hydrate the nodes; a browser that connects later picks them up from the session
state. The returned `revision` threads straight into
`apply_visualization_layout`'s `expected_revision`, making "create → populate →
arrange" three deterministic calls.

A repeated id counts once: the tool deduplicates `node_ids` before checking the
500-id cap, the 256 KiB byte cap and the tool's rate budget. That budget is per
tool, not per client — every MCP client on the instance draws from the same one —
and it is charged one unit per distinct id sent (at least one), before any id is
resolved: resolving costs a node lookup per id, so ids reported in `skipped` are
charged too, and so is a call that returns `no_resolvable_nodes`. A call with
more distinct ids than the full budget (200 at default settings) could never be
admitted by waiting, so it returns `too_large` rather than the retryable
`rate_limited`, and draws nothing. Both caps are
checked before any id is resolved and return `too_large`, with a `message` that
names which cap was hit; a call refused there, or before it (invalid or unknown
session, not authorized, empty `node_ids`), draws nothing. An unknown session is reported as not found before any
id is resolved, so it is never masked by `no_resolvable_nodes`. That error is
returned when the session exists but none of the ids resolve, and it lists them
in `skipped`.

`remove_nodes_from_session` is the complement: one `nodes_removed` op (the op a
browser sends when a node is removed) on the stored state, so it works with no
client connected — unlike `clear_visualization` — and connected browsers drop the
nodes live. It shares the add tool's caps, `expected_revision` contract and
`too_large` / `rate_limited` errors, on a rate budget of its own. Ids are not
resolved against the graph (a ref whose node was deleted stays removable); any id
not in the session is reported in `skipped`, and a call that removes nothing is a
success that leaves `revision` untouched. A removed node's position,
hidden/dimmed state and group-annotation membership go with it, so re-adding it
with `add_nodes_to_session` brings it back unpositioned and visible; other nodes'
positions and the annotations themselves are untouched.

##### `get_visualization_layout` response

| Field | Type | Notes |
|---|---|---|
| `session_id` | string | Echo of the requested id. |
| `revision` | int | Monotonic op sequence; pass back as `expected_revision`. |
| `node_count` | int | Number of nodes referenced by the session. |
| `nodes[].id` | string | The session's node reference. |
| `nodes[].x` / `nodes[].y` | number \| null | Model-space top-left; `null` when unset. |
| `nodes[].hidden` | bool | Hidden in the session. The visible set is the nodes with `hidden` false. |
| `nodes[].type` | string \| null | Graph node type, e.g. `"Initiative"`. `null` when the reference does not resolve to a node this caller may read. |
| `nodes[].status` | string \| null | The node's `metadata["status"]` when the deployment stores one as a non-blank string, whitespace-trimmed; `null` otherwise. |
| `edges` | object[] | `{ id, source, target, type }` for each edge between two of the session's nodes the caller may read. |
| `suggested_positions` | object | `{ node_id: { x, y } }` for every visible node: the default arrangement, by connection (see below). |
| `selected_node_ids` | string[] | Currently selected **nodes**, same value as `get_visualization_session_state`. Selection claims are taken on elements, so edge claims are filtered out — every id here is one of this response's `nodes`. |
| `assumed_node_size` | object | `{ width, height }` of a typical node box; not a bound. |
| `node_width_bounds` | object | `{ min, max }` rendered outer width of a card node; a column pitch of `max` plus a gap never overlaps card nodes horizontally. Nodes drawn with a configured shape are not covered; height has no bound. |
| `coordinate_space` | string | Restatement of the coordinate model. |
| `connected_clients` | int | How many browsers are attached. |

`type` and `status` exist so an agent can arrange by meaning — type columns,
status swimlanes — instead of inferring meaning from id prefixes or issuing a
`get_node_details` call per node. `status` is a **convention**, not a schema
field: this repo's schema defines no `status`, so a deployment that does not use
`metadata["status"]` gets `null`, which means *unknown*, not *no status*. Both
fields respect graph-scope narrowing: a node the caller may not read keeps its
geometry entry with `type`/`status` `null`, so a layout never silently drops a
node it must still place. Per-node measured `width`/`height` remain unavailable —
the browser does not upload rendered geometry and node boxes size to their
content. `node_width_bounds` is the width range the canvas CSS guarantees for
card nodes, so space columns at its `max` plus a gap when they must not overlap
(a node drawn with a configured shape is sized by its shape and scale and is not
covered); `assumed_node_size` is a typical box and height has no bound.

`selected_node_ids` is merged in so "what is here and where is it" is one call.
The visible set is deliberately not duplicated here — it is already the `nodes`
entries with `hidden` false. The selection comes from the advisory claim map,
whose claims are on session *elements* (an edge can be claimed as well as a
node), so both this tool and `get_visualization_session_state` narrow the field
to the session's node references: an id read from it can always be passed back
into a node argument such as `apply_visualization_layout`'s positions map.

#### Arranging a session (agent recipes)

**Default ("tidy up").** Pass `suggested_positions` as `positions`. Each connected
cluster is laid out left to right in breadth-first layers from its best-connected
node, so a node sits one column from the nodes it links to. Clusters go side by side,
largest first, with an empty column between them, and unconnected nodes form a
compact grid after them. The arrangement starts at the top-left of the nodes'
current positions. Columns by type and status lanes (below) separate related nodes;
use them only when the user asks for that grouping.

Coordinates are model space with `x`/`y` at the node **top-left**, so spacing is
computed from the node size plus a gap — offset by the full size, not half, to
leave a visible gutter. Take the column pitch from `node_width_bounds.max` so no
two columns of card nodes can overlap (shaped nodes are not covered), and the
row pitch from `assumed_node_size.height` plus a generous gap (height has no
bound). Read the layout first to get both and the current `revision`, then pass
that
`revision` as `expected_revision` on the write. A single write is capped at 500
moves / 256 KiB (`too_large` beyond that), and a write that passes those caps and
fits the full budget draws from the tool's
rate budget (per tool, shared by every MCP client on the instance) sized to the
number of moves, so a very large arrange can hit
`rate_limited` first, and one with more moves than the full budget (200 at
default settings) returns `too_large` and draws nothing, since waiting would never
admit it — either way, split it across successive writes and thread the
returned `revision` into the next `expected_revision`.

- **Horizontal (left-to-right) DAG.** Rank each node by its longest path from a
  root; `x = rank * (width + gap)` so every edge points rightward, and stack nodes
  sharing a rank down the column: `y = slot_in_rank * (height + gap)`.

  ```python
  layout = get_visualization_layout(session_id=sid)
  w = layout["node_width_bounds"]["max"]; h = layout["assumed_node_size"]["height"]
  gap = 60
  positions = {
      node_id: {"x": rank[node_id] * (w + gap), "y": slot[node_id] * (h + gap)}
      for node_id in ranks
  }
  apply_visualization_layout(session_id=sid, positions=positions,
                             expected_revision=layout["revision"])
  ```

- **Grid.** Place N nodes in a `cols`-wide grid:
  `x = (i % cols) * (width + gap)`, `y = (i // cols) * (height + gap)`.

- **Swimlanes.** Give each lane a fixed `y` band and lay its members out along
  `x`: `y = lane_index * (height + lane_gap)`,
  `x = position_in_lane * (width + gap)`. Take the lane key from the same read —
  `nodes[].type` or `nodes[].status` — rather than from the node id or a
  `get_node_details` call per node; group the `null`s into an explicit "unknown"
  lane rather than dropping them. Lanes are pure geometry here — the contract
  moves individual node positions and does not group them (§8).

  ```python
  layout = get_visualization_layout(session_id=sid)
  lanes = sorted({n["status"] or "unknown" for n in layout["nodes"]})
  ```

- **Create a named, shareable session from scratch** — never assume a hostname:

  ```python
  s = create_visualization_session(name="Q3 dependency map")
  sid = s["session"]["session_id"]
  # put the exact node set in the session's stored state. Pushing results with
  # search_graph/get_related_nodes and visualization_session_id=sid stores
  # nothing unless a canvas receives the push and adds them; check
  # visualization_delivery (delivered, status) on that result before assuming
  # the push reached anything:
  added = add_nodes_to_session(session_id=sid, node_ids=["example-node-a", "example-node-b"])
  # then arrange with apply_visualization_layout as above, threading
  # expected_revision=added["revision"], then:
  link = s["session"]["session_url"]   # server-owned canonical link, or null
  ```

  Hand `session_url` to the user verbatim; it is `null` only when the deployment
  has no public base URL configured.

The `*_visualization_session` CRUD tools manage session *resources* (as opposed
to inspecting/laying out an already-open one). They implement the versioned
contract in [`docs/MCP_SESSION_LIFECYCLE_CONTRACT.md`](../docs/MCP_SESSION_LIFECYCLE_CONTRACT.md):
every call is gated by the service authorization hook (permissive/anonymous by
default in the open core; the hosted layer swaps the hook in to enforce
tenancy), names are non-unique with a server default, rename is op-routed (it
reaches reconnecting clients via catch-up), and deletion is a confirmed hard
delete that notifies connected browsers. Each tool returns a session-resource
projection (`session_id`, `name`, `lifecycle_state`, timestamps, `revision`,
`capabilities`, `session_url`). `session_url` is the server-built canonical
`?session=<id>` link (from `COMMUNITYOVERVIEW_PUBLIC_BASE_URL`; `null` when
unconfigured) so an assistant can hand the user a direct link without guessing a
host. `owner`/`workspace` remain reserved and are populated by the hosted layer.

#### Sticky note tools

`delete_sticky_note` and `delete_annotation` both act on stored session state;
neither needs a browser connected. Create the session first with
`create_visualization_session`, then use the deletion tool for the annotation's
type. Deletion persists an `annotation_deleted` op and broadcasts it to any
connected clients, with the same `expected_revision` guard as layout writes.

`list_sticky_notes` / `create_sticky_note` / `update_sticky_note` /
`delete_sticky_note` let an assistant read and edit `note` annotations
(docs/ANNOTATION_CONTRACT.md) in a stored session — the same annotation
document a connected browser renders and edits, so a note an agent creates
appears on every collaborator's canvas via the same op broadcast the layout
tools use. Coordinates are model space, matching the layout tools above.
Writes share the layout tools' optimistic-concurrency contract: read
`revision` from `list_sticky_notes`, thread it into `expected_revision` on a
write, and a stale write returns `revision_conflict` with the current
revision rather than silently clobbering a concurrent edit. A write that
would touch an annotation another (browser) client currently holds a live
**edit lease** on returns `lease_conflict` (with `annotation_id`/`held_by`)
instead of silently overriding it — a collaboration-courtesy refusal, not an
authorization check; see docs/ANNOTATION_CONTRACT.md's "Operation timing and
leases". Re-read current state before retrying, the same as
`revision_conflict`; this tool never acquires a lease of its own
(the MCP annotation edit-lease guard).

`create_sticky_note` doubles as an upsert: passing an `annotation_id` that
already exists replaces that note (idempotent for a retried call with the
same id); omitting it lets the server mint a stable id, returned in the
result. `update_sticky_note` is a partial update — only the given arguments
(`text`/`color`/`font_size`/`x`/`y`/`w`/`h`/`rotation`/`z`/`locked`) change,
and a position-only or size-only update leaves the other half exactly as it
was. `delete_sticky_note` and `update_sticky_note` both resolve
`annotation_id` against notes only — an id that names a different annotation
type (e.g. a `line`) reports `not_found` rather than editing across types.
`update_sticky_note` also accepts the same optional `base_version` the
generic `update_annotation` tool does (docs/ANNOTATION_CONTRACT.md's
"Field-level patches and base_version"): given, a write that touches a field
someone else has changed since — including a position-only move's carried-
forward `w`/`h`, since `geometry` is always resent as a whole sub-object —
is rejected as `field_conflict` instead of silently clobbering a concurrent
edit to that field.

`create_sticky_note` and `update_sticky_note` are also where a note's
`rotation`, `z` and `locked` are set — the generic `reorder_annotation`/
`set_annotation_lock` tools below resolve ids against the generic type set
only, so they refuse a note id (`not_found`) rather than editing it. Omitting
`rotation`/`z` on create defaults them to `0`, matching the generic tools'
convention for the same fields; `locked` defaults to `False`.
`list_sticky_notes` reports all three back.

#### Generic annotation tools

`list_annotations` / `create_annotation` / `update_annotation` /
`delete_annotation` / `reorder_annotation` / `set_annotation_lock` /
`duplicate_annotation` extend MCP annotation access to the rest of the v1
model: `text`, `label`, `line` (`arrow` accepted as a legacy alias),
`shape`, `icon`, `vote_dot`, `freehand`, `heatmap` — plus `image`, for everything
except creating one (see the image annotation tool below). They share the
sticky-note tools' session/revision contract — model-space coordinates,
`revision` / `expected_revision` optimistic concurrency, `revision_conflict`
on a stale write, `lease_conflict` on a live human edit lease — over the same
annotation document. `create_group_annotation`/`update_group_members`/
`delete_group_annotation` and `create_image_annotation` (below) share it too;
all thirteen MCP annotation write tools check the same
lease at the actual mutation boundary and never acquire one themselves.

A `heatmap` is a soft red heat-map circle whose only payload field is
`content.intensity`, an integer 0–10 (0 invisible, 10 strongest red).
`create_annotation`/`update_annotation` return `invalid_content` for anything
else — a float, a bool, a string, or a value outside the range. A fresh create
with no intensity stores the default 5; an upsert-replace that omits it keeps
the stored value. With no `w`/`h` the circle is 160 across, and with only one
of them the other matches it. The circle is drawn with diameter `min(w, h)`
centred in its box. Like `shape`, a heat-map circle defaults to `z = -1`,
behind graph nodes. The full rendering rules are in docs/ANNOTATION_CONTRACT.md
under "Heat-map circles".

`note` keeps its own dedicated tool set above and `group` (node-membership
boxes) keeps its own below ("Group annotation tools"); neither is exposed
through this generic tool set. Both boundaries are enforced the same way
`create_sticky_note` already guards notes: `create_annotation` refuses to
create/replace a `note` or `group` id (`wrong_type`), and refuses to
silently convert an existing generic annotation into a different type at
the same id (also `wrong_type` — delete it first or use a new id); the
other generic tools resolve `annotation_id` against the generic type set
only, so a note or group id reports `not_found` rather than being edited
across the tool-set boundary.

`create_annotation` takes a per-type `content` dict for the payload fields
that differ by type (a line's `from`/`to`/arrows, a label's `text`, a
shape's `shape` name, ...) — see docs/ANNOTATION_CONTRACT.md for the field
list per type — plus the common `x`/`y`/`w`/`h`/`rotation`/`style`/`z`/
`locked` envelope every type shares. A shape's `content.shape` is one of
`rectangle`, `circle`, `triangle`, `rhombus`, `hexagon` or `process_arrow`
(the canvas resolves case and separator variants such as `"Process Arrow"`);
a name outside that set is stored verbatim and drawn as a rectangle — that
membership is not enforced, only the field's *type* is (a non-string or
empty `shape`/`icon` is refused as `invalid_content`, mirroring the same
check backend/core/session_annotations.py's `_validate_generic_content` runs
for both tools). `text` and `shape` also read typography out of the shared `style` argument
rather than `content`: `style.fontSize` (px), `style.font` (one of the
curated family names in `GENERIC_FONT_FAMILIES`,
`packages/ui-graph-canvas/src/utils/annotations.js` — a short list of CSS
generic font families such as `serif`/`monospace`/`cursive`, chosen over free
font-name entry so rendering stays predictable across clients with no font
files to ship; omitted/absent means the app's own default font), and
`style.textAlign` (one of the nine box positions `top-left` through
`bottom-right`). Each falls back independently to how the canvas already
rendered before these existed, so omitting any of them changes nothing for an
existing annotation. `shape` also reads `style.fill`/`style.border`
(the frame-to-shape consolidation): each independently a CSS
colour string or the literal `"transparent"`, e.g. `{"style": {"fill":
"transparent", "border": "#94a3b8"}}` for a transparent-bodied box with a
coloured outline — what the retired `frame` type used to be, before it was
folded into `shape`. Omitting either leaves it at its default (a solid grey
fill, no border), the same look a plain `shape` always had; no migration was
written for annotations already stored with type `frame` (see
docs/ANNOTATION_CONTRACT.md's "Unrecognised annotation data").
`text`/`label`/`icon` accept a
`content.attachment = {target_id, target_type, anchor, offset}` binding them
to a node (`vote_dot` used to be in this list; the vote-dot simplification
retired its attachment behaviour — it is now a plain coloured dot that always
lives on its own), and a `line`'s `content.start`/`content.end` may each carry a
`point` (`{x, y}`) and/or an `attachment`
(docs/ANNOTATION_CONTRACT.md's "Attachment and detach behavior"); a
structurally malformed attachment or endpoint (missing/empty `target_id`, a
non-numeric `offset`) is refused as `invalid_content` rather than stored, on
both `create_annotation` and `update_annotation`. Both tools refuse the
malformed write *before* touching the session — a rejected `content` never
partially mutates the stored annotation.
`rotation` is in degrees, and every type these generic tools manage stores
and reports back whatever is written (`note` is not one of them: it has its
own `rotation`/`z`/`locked` arguments on `create_sticky_note`/
`update_sticky_note` instead, reported back by `list_sticky_notes` — see
docs/ANNOTATION_CONTRACT.md's `note` row). The canvas *draws* a rotation for
text, label, note, image, icon, vote dot and shape only: whatever is
stored for a `line` or a `freehand` stroke is never rendered (a tracked gap in
docs/ANNOTATION_CONTRACT.md's acceptance matrix), so do not read a stored
rotation on those two as something a viewer can see.

`update_annotation` is a partial update over that same envelope plus
`content`. It also accepts an optional `base_version` — read from a prior
`list_annotations`/write result's `annotation.version` — for field-level
conflict detection finer than `expected_revision`: a concurrent change to a
*different* field of the same annotation since `base_version` still merges
silently, and only a genuine change to a field *this* call is itself trying
to set raises `field_conflict` (`{success: false, error: "field_conflict",
conflicting_fields, server_version, annotation}` — the current server value,
so a caller can re-derive a fresh patch instead of blindly retrying the
rejected one). Omitted, the write applies unconditionally as it always has
(docs/ANNOTATION_CONTRACT.md's [Field-level patches and
base_version](ANNOTATION_CONTRACT.md#field-level-patches-and-base_version)
has the full wire contract and the tests that pin it).
`reorder_annotation` and
`set_annotation_lock` are single-purpose wrappers over `z` and `locked`
respectively — narrow enough that the whole-annotation clobber this
mechanism exists for was never their exposure, so neither accepts
`base_version` yet; `duplicate_annotation` copies an existing annotation
(including its `content`/`style`) to a new id at an optional offset,
translating a `line`'s endpoints and a `freehand` stroke's `points` by the
same `dx`/`dy` as the envelope so the copy keeps its shape instead of the
stroke geometry staying behind while the envelope moves.
`list_annotations` reads across every v1 type, including `note` and `group`,
so an assistant gets one full inventory of the session's annotation
document; pass `types` to filter it.

#### Group annotation tools

`create_group_annotation` creates, or replaces by id (an upsert), a `group`
(node-membership box) annotation: `label`/`description`/`color` plus the
common `x`/`y`/`w`/`h`/`z`/`locked` envelope, and optionally a starting
`member_node_ids` list. `update_group_members` is the ongoing way to manage
membership: given `add_member_node_ids` and/or `remove_member_node_ids`, it
reads the group's current `member_node_ids`, applies the additions and
removals (a duplicate add is a no-op, a remove of an absent id is dropped
without error), and writes the merged result as one `group_membership_changed`
op — so a caller adding one member does not have to fetch and resend the
whole current list. This is last-write-wins under a genuine race between two
concurrent calls, the same as every other MCP annotation write
(`session_manager.py`'s module docstring — server-ordered, no CRDT); pass
`expected_revision` for real conflict detection instead.

`create_group_annotation`'s upsert path deliberately does **not** reset
`member_node_ids` to `[]` when the argument is omitted, unlike every other
field: the op is a shallow `dict.update`, so if omitting `member_node_ids`
always meant "clear it," calling this tool again just to rename or
recolor an existing group would silently wipe out membership
`update_group_members` had set. Pass an explicit list (`[]` included) to
set membership from this tool instead.

`delete_group_annotation` deletes a `group` by id, sharing the same
revision-checked delete contract as `delete_annotation`/`delete_sticky_note`.
It removes only the group box — `member_node_ids` names graph nodes by id,
not annotations the group owns, so there is nothing else to cascade-delete.
This matches the canvas GUI's own "Delete Group" action
(`packages/ui-graph-canvas/src/components/GroupNode.jsx`'s
`removeGroupKeepChildren`), which un-parents and keeps every member node
rather than deleting or hiding them.

All three tools resolve `annotation_id`/`group_id` against `group`-typed
annotations only — a note or generic-type id is refused (`wrong_type` on
create, `not_found` on `update_group_members`/`delete_group_annotation`),
matching the note/generic boundary above. `group_membership_changed` is
outside `session_activity.UNDOABLE_OPS` (see that module's docstring), so a
membership change made through `update_group_members` is not itself
undoable through `undo_last_action` — creating or deleting the group
annotation is, like any other type.

#### Image annotation tool

`create_image_annotation` creates (or replaces by id) an `image` annotation,
sharing the generic tools' session/revision contract. Unlike
`create_annotation`, it does not take `content` directly — it takes
`image_data` (a `data:image/...;base64,...` string, or bare base64) or
`image_url` (an http(s) URL, fetched once server-side), ingests the image
(`backend/core/image_ingest.py`: decode, validate the real format from the
decoded bytes, downscale to a longest side of 2560px if needed, re-encode as
WebP), and stores the result as an embedded data URI in `content.image.url` —
never the original remote link — so the annotation keeps rendering after the
source disappears. Only PNG, JPEG and WebP are accepted.

Inline `image_data` is smaller over MCP than over REST. Both MCP transports
(`POST /mcp` and `POST /mcp/messages/`) sit behind the mcp SDK's
`RequestBodyLimitMiddleware`, which answers `413` to any request body over
4 MiB — by declared `Content-Length` or, for a chunked upload, by counted
bytes — before the JSON-RPC message is parsed. `backend/requirements.txt`
requires `mcp>=2.3.0,<3`, which guards both transports; there is no other body-size guard in front of `/mcp`. Base64
inflates bytes by 4/3, so the largest source image that fits inline in one
tool call is roughly 3 MiB, against the 20 MiB
(`DEFAULT_MAX_SOURCE_IMAGE_BYTES`) the REST endpoint
`POST /api/sessions/{id}/annotations/image` accepts. `image_url` is not
affected: the server fetches that image itself, subject only to the ingest
limits.

Because one embedded image is far bigger than the small generic op-batch cap
the other annotation writes share, `create_image_annotation` does not apply
that cap at all; instead `SessionManager.upsert_image_annotation` enforces
its own image-specific budgets before writing anything — a per-image cap
after optimization, a cap on a session's total embedded-image bytes, and a
cap on the full session document size — all reported as MCP error `too_large`.
Once created, an image annotation is an ordinary generic annotation for the
ops that only touch its envelope: `update_annotation`, `delete_annotation`,
`reorder_annotation` and `set_annotation_lock` all act on it like any other
type. `duplicate_annotation` is the exception, and only for an annotation
whose stored URL is not an embedded one (i.e. persisted before the ingest
rule existed): the copy lands on a new id, so it counts as introducing a new
reference to unvalidated content and is refused with the ingest error rather
than silently propagating it. Duplicating a properly ingested image works
normally — it goes through `upsert_annotation`, which now recognizes a
validated-shape embedded image payload (by its `image_ingest.
OPTIMIZED_CONTENT_TYPE` data-URI prefix) and routes it through the same
image budgets instead of the small flat op-batch cap; a realistically sized
picture used to fail there with `too_large` even though creating that same
picture succeeded.

`create_image_annotation` is the **only** way an image annotation's pixel
content is set. `create_annotation` refuses `type="image"` (`invalid_type`)
and `update_annotation` refuses a `content` carrying an `image` key
(`invalid_content`), so neither can store an image reference that skipped
ingest; replacing the picture of an existing image annotation means calling
`create_image_annotation` again with the same `annotation_id`. Below both
tools, `SessionStore.apply_state_op` rejects any `annotation_created`/
`annotation_updated` op — including one posted straight to
`/api/sessions/{id}/ops` — that sets an `image.url` which is not an embedded
`data:image/webp;base64` URI (the content type ingest emits), so the rule
holds for every session annotation write rather than tool by tool. Two
exemptions keep existing state usable: re-sending the URL already stored
under that id (which the browser does on every move/resize/lock), and an
undo replaying its own stored inverse op.

This implements docs/ANNOTATION_CONTRACT.md's "Image ingest enforcement"
requirement. Read that section for what it deliberately does *not* cover —
the store can tell an embedded data URI from a remote link but not *which*
embedded bytes actually came from ingest, so a client can still forge a
correctly-prefixed data URI (bounded by the per-image budget, not
unlimited). The session/document byte budgets themselves are enforced on
every write path that can persist a validated-shape embedded image —
`upsert_image_annotation`, `upsert_annotation` (so `duplicate_annotation`
shares them too), and `apply_ops` (so a browser move/resize/relayer/lock
does too) — not only the dedicated ingest path, and `apply_ops` additionally
checks the session's *cumulative* image/document totals after each batch so
many small, individually-legal batches cannot walk a session past budget
over time either.

A `SavedView`/`VisualizationView` node's `annotation_document`/`annotations`
are ordinary node metadata, not a session write, so they go through a
separate pair of checks instead of the one above:
`saved_view_annotation_error` applies the identical embedded-URL rule at
write time (`add_nodes`/`update_node` in `backend/service/mutations.py`,
with no byte-identical-URL exemption), and `sanitize_saved_view_metadata`
strips any non-embedded URL at read time regardless of how it reached
storage (the generic `serialize_node` in `backend/service/serializers.py`
protects node reads such as search and `get_node_details`). These nodes are no
longer opened as views. See
docs/ANNOTATION_CONTRACT.md's "Image ingest enforcement" section for the
full rationale, including the one write path (`adopt_federated_node`) that
still bypasses the write-side check.

The human GUI (clipboard paste, or a dropped/uploaded file on the canvas)
reaches the identical pipeline through `POST /api/sessions/{id}/annotations/image`
rather than this MCP tool — same `image_ingest.py` call, same
`SessionManager.upsert_image_annotation` budgets, so there is exactly one
ingest path regardless of caller. See that endpoint's row above for why its
op is attributed to a dedicated client id instead of the pasting browser's
own.

### UI Backend Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/ui/chat` | Process chat with conversation history. Optional `visualization_session_id` names the session the browser canvas shows (a session bound only by the `x-communityoverview-session-id` header counts too). Outside a collection (kiosk) chat the assistant then also gets the MCP layout and annotation tools (`add_nodes_to_session`, `remove_nodes_from_session`, `rename_visualization_session`, `get_visualization_layout`, `apply_visualization_layout`, `list_annotations` and the create/update/delete tools for annotations, group boxes and sticky notes) bound to that session, with their MCP authorization and refusals; a session bound by the `x-communityoverview-session-id` header must be the same one (`session_mismatch`). A first successful write stores a session the browser has not saved yet (a failed one leaves none behind), and a response after a successful write carries `toolResult.session_view_changed`. A pending write from a tainted turn is confirmed in the session that turn was attached to; a confirmed view session result omits layout `nodes`. `suggest_fixes: true` marks a message that lists content warnings to suggest fixes for: the turn gets only read tools, plus `add_nodes`, `update_node` and `delete_edges` when the request acts in a staged session (`backend/ui/content_fixes.py`) |
| POST | `/ui/chat/stream` | POST SSE: LLM rounds, optional capped reasoning, tool start/finish, final chat response; 15-second keep-alive comments |
| POST | `/ui/chat/confirm` | Execute one bound pending action with `{ "token": "…", "conversation_id": "…" }` under the confirming request's authorization; returns `{ "outcome": "ok" \| "failed", "message", "result" }` (`result` is the raw tool result; refusals also carry `error_code`). A pending action's `reason` is `attachment` (a write after file content, needs an authenticated principal) or `view_replace` (a chat `clear_visualization` or `search_graph` with `action="replace_visualization"` while the browser reports a non-empty view; confirmable without sign-in, as it writes nothing). MCP clients are not held |
| POST | `/ui/chat/confirm/status` | `{ "held": true \| false }` for the same body as `/ui/chat/confirm`: whether that conversation's pending action can still be confirmed (not run, expired or dropped). The web app asks before offering Confirm on a card restored after a reload |
| POST | `/ui/chat/simple` | Simple chat with single message |
| POST | `/ui/agent-stringency` | Suggest a stringency level (`level`) and a `prompt_addition` for an agent's `task_prompt`. The model gets no tools and no graph content; `502` when it gives no usable answer |
| POST | `/ui/propose-nodes` | Extract entities from text (returns proposals) |
| POST | `/ui/upload` | Upload and analyze document |
| POST | `/ui/upload/extract` | Extract text only (no LLM analysis) |
| GET | `/ui/info` | Get service info (provider, tools) |
| GET | `/ui/supported-formats` | Get supported document formats |
| GET | `/ui/capabilities` | UI feature availability: `llm_available`, `llm_provider`, `model_profiles`, and `staged_sessions` (whether a session can be staged here, i.e. `GRAPH_STAGED_SESSIONS`) with `session_write_mode_default`. The web app offers the staged choice only when `staged_sessions` is true. Also `can_write` (the caller’s hook decision for adding graph nodes; individual operations remain independently authorized), `auth_active` (whether the web UI is behind an auth layer), `admin` (whether the hook grants this caller the `admin` action), `sign_in_url` (the built-in form login, or null) and `export_requires_admin` (`EXPORT_REQUIRES_ADMIN`): the web app shows Log out only with an auth layer, and Export graph to every reader when export needs read access only, otherwise inside Admin for callers granted `admin` |

Chat replies include ordered `pending_actions` cards when a tool result marks the
turn as containing untrusted file content. Only the fixed read/view tool set runs
subsequently; other calls return `confirmation_required` to the model. Tokens and
bound arguments appear only in the API cards. Each card also carries `expires_in`, the token's lifetime in seconds at
issue (`ATTACHMENT_CONFIRMATION_TTL_SECONDS`), so a client restoring the card
later can show it expired, and its
`conversation_id`: pass the current conversation ID on `/ui/chat` or
`/ui/chat/stream`, or use the server-minted ID returned on the card. Confirm with
both the token and that conversation ID. The route rejects extra fields,
including replacement tool arguments, and requires a principal established by
HTTP authentication (Basic, signed session or bearer token). Pending actions bind
that principal at creation; actor headers and configured default actors never
prove ownership. When HTTP authentication is disabled, confirmation is refused.
Confirmations recheck the authenticated principal, actor and conversation,
collection identity, current permissions and allowlist and execute the recorded
call once, without another model call. Successful and failed executions emit a
structured `chat_action_confirmed` audit event with tool, actor, conversation ID
and outcome, without tool arguments. In tainted turns, blocked calls store their
exact arguments before validation, including invalid or oversized attachment
bodies, subject to pending-action capacity limits. Argument validation runs only
after confirmation, before tool execution. Expired, evicted, used or unknown tokens
return `confirmation_unknown`; principal, actor, conversation or collection mismatches return
`access_denied`. The response's `outcome` is `failed` for a refusal and for a
tool result with `success: false` or an `error` (its reason, from `error` or
`message`, is the response's `message`), otherwise `ok`. Pending actions live only in the process that minted them and
are lost on restart: use a single worker or sticky routing. The three confirmation
settings above accept positive integers; invalid values use their defaults.

The taint outlives the turn. Every chat response carries `conversation_state`,
a signed token over whether the conversation is tainted, the request actor, the
request's `conversation_id`, the issue time and a SHA-256 of the conversation as the server saw it (role and
content of every message received, plus the returned reply), and
`untrusted_content_used` when the turn was tainted. `/ui/chat` and
`/ui/chat/stream` accept it back as `conversation_state`. The response also
carries the `conversation_id` the turn was served under: a process serves only
ids it minted and replaces any other (another process's, a client-made one, or
none) with a fresh one, so no other process can taint a conversation this one
vouches for clean; pending actions bind to it. A request whose
`messages` hold no assistant message starts clean; a token that verifies and
says tainted starts it tainted; any other starts tainted, when
`ATTACHMENT_CONTENT_ACCESS` is not `off` for the instance (whatever the caller's
own grant), unless its token verifies, names the same actor and
`conversation_id`, is younger than
`ATTACHMENT_CONVERSATION_STATE_TTL_SECONDS`, hashes equal to its messages up to
the last assistant message, says untainted, was issued by this process and
after the process last evicted a taint record entry; a request without
`conversation_id` never verifies clean. Once a process has issued a tainted
token for an actor's `conversation_id`, it treats every later request with that
pair as tainted and issues no clean token for it, also for one replaying a
shorter history with an older clean token or no history at all (in memory, per
process, kept for the TTL, at most 100,000 conversations). A reply with no text is
returned, and hashed, as a fixed non-empty text. The web client keeps the latest
token and `conversation_id` per conversation key in `api.sendChatMessage`
(`options.conversationId` is required; `confirmChatAction` sends the stored id) and replays exactly the messages it sent and received; client-made
notices stay out. `docs/fixtures/chat_turn2_request.json` is the turn-2 request
both the client and server tests drive.

`/ui/chat/stream` accepts the same body as `/ui/chat`. SSE `data` frames contain
`kind`: `llm_started` (with `round`), `tool_started` or `tool_finished` (with
`tool`), and `chat_finished` (with `response`, the ordinary chat response).
An endpoint failure emits `error` without exception details. Progress contains
no model reasoning, tool arguments or tool results. Each request owns its queue;
steps go only to the requesting connection, with the same authorization and
session context as `/ui/chat`. Disconnecting does not cancel the running chat.

`/ui/chat`, `/ui/chat/stream`, `/ui/chat/simple`, `/ui/agent-stringency`, `/ui/propose-nodes` and
`/ui/upload` (when analyzing text) wait for the LLM on a worker thread, so the
event loop keeps answering `/health` and other requests during analysis. Their tool
calls and every other graph access hop back to the event loop thread, carrying
the request's context, so graph access stays single-threaded.

The routes that reach the graph (`/ui/chat`, `/ui/chat/simple`,
`/ui/propose-nodes`, `/ui/upload`, `/ui/info`) bind the caller's request
authorization exactly like the REST graph routes, so the service authorization
hook evaluates the assistant's tool calls as the caller, `find_similar_nodes`,
`find_similar_nodes_batch`, `get_subtypes` and `get_type_conventions` included, which narrow to the
caller's visible graphs as `search_graph` does. A denied tool call comes back to the model as an
`access_denied` tool result and nothing is written. A collection-mode chat
whose collection lookup is denied runs with every write denied; a collection
outside the caller's visible graphs counts as missing, so the chat runs without
collection limits, as it would without `collection_short_name`. Collection
limits restrict the assistant; the hook is what authorizes the caller. When
auth is active (`AUTH_ENABLED=true` with `AUTH_PASSWORD` or
`AUTH_BEARER_TOKEN` set), the auth middleware also rejects an unauthenticated
request to any `/ui/*` route with 401. MCP-only auth (`MCP_BASIC_AUTH`) leaves
`/ui/*` as open as `/api/*`.

#### Chat Example

```bash
curl -X POST http://localhost:8000/ui/chat \
  -H "Content-Type: application/json" \
  -d '{
    "messages": [{"role": "user", "content": "Search for AI projects"}]
  }'
```

#### Propose Nodes Example

```bash
curl -X POST http://localhost:8000/ui/propose-nodes \
  -H "Content-Type: application/json" \
  -d '{
    "text": "The Ministry of Innovation launched Digital Strategy 2030.",
    "communities": ["Government"]
  }'
```

Response includes proposed nodes and similar existing nodes for confirmation.

#### Document Upload Example

```bash
curl -X POST http://localhost:8000/ui/upload \
  -F "file=@document.pdf" \
  -F "message=What is this document about?" \
  -F "analyze=true"
```

### Direct Tool Execution

For direct tool execution without MCP protocol:

```bash
curl -X POST http://localhost:8000/execute_tool \
  -H "Content-Type: application/json" \
  -d '{"tool_name": "search_graph", "arguments": {"query": "test", "limit": 10}}'
```

## Using the Chat Panel

The web application includes a ChatPanel for conversational interaction with the graph.

### Features

- **Search and Query**: Ask questions about the graph ("Find AI projects", "Show me actors in eSam")
- **Add Nodes**: Request node creation ("Add a new initiative about digital identity")
- **Node Proposals**: The LLM proposes nodes with similar node detection, user must confirm before adding
- **Delete Confirmation**: Destructive actions require explicit user confirmation
- **Document Upload**: Upload PDF, Word, or text files for analysis and entity extraction

### Opening the Chat Panel

Click the "Chat" button in the application header to open the panel. The panel displays:
- Welcome message with example queries
- Conversation history
- Loading indicators during processing
- Error messages when something goes wrong

### Interactive widget over MCP (Claude, ChatGPT)

`frontend/widget/` is a graph canvas delivered to chat clients as an MCP UI
resource, following the MCP Apps extension (`io.modelcontextprotocol/ui`, spec
2026-01-26), which both Claude and ChatGPT implement:

- `backend/service/mcp_widget.py` builds the resource
  `ui://community-graph/graph-widget.html` (MIME `text/html;profile=mcp-app`)
  by inlining `frontend/widget/dist` (`npm run build:widget`; `WIDGET_STATIC_PATH`
  overrides the directory). Without a build the resource is a placeholder page.
  The build also supplies the host page and assets served at `/widget/`.
- The `show_graph_widget` tool links to it with `_meta.ui.resourceUri`, plus the
  deprecated flat `ui/resourceUri` and ChatGPT's `openai/outputTemplate` alias.
- In the iframe, `frontend/widget/src/mcpClient.js` uses `window.openai` when
  ChatGPT injects it and otherwise the MCP Apps postMessage JSON-RPC bridge
  (`ui/initialize`, `ui/notifications/tool-result`, `tools/call`). The widget
  calls `search_graph` and `get_related_nodes` through the host, never the
  server directly, so the sandbox needs no network origins.

### Active Knowledge Collection kiosk

When `/ui/chat` receives a `collection_short_name`, the assistant runs in
collection (kiosk) mode. The matching `ActiveKnowledgeCollection` node's
`metadata` drives the session:

| metadata field | Purpose |
|---|---|
| `short_name` | URL identifier used to resolve the collection |
| `introduction_text` | Public text shown before the chat starts |
| `prompt` | Server-side AI instructions (never exposed to the client) |
| `node_type_permissions` | Per-node-type `{create, update, delete}` flags, enforced server-side on graph mutations |
| `tool_allowlist` | Optional list of tool names the assistant may use |
| `collect_responses` | When `false`, `save_collection_response` is not installed |

`tool_allowlist` mirrors the AIAgent tool-permission model
(`backend/agents/governance/gate.py`): unset or empty means unrestricted (all
tools), while a non-empty list restricts the assistant to exactly those tools.
Enforcement is server-side and two-layered — disallowed tools are neither
advertised to the LLM nor executed if requested anyway
(`backend/ui/chat_logic.py`). The tool names match
`ChatProcessor._generate_tool_definitions` (e.g. `search_graph`, `add_nodes`,
`present_form`, `save_collection_response`).

## Development Workflow

### Adding a New MCP Tool

1. Add the function to `backend/service/service.py`
2. Register the tool in `backend/service/mcp_tools.py`
3. Add corresponding REST endpoint in `backend/service/rest_api.py` (if needed)
4. Add integration tests in `backend/service/tests/test_integration_rest_vs_mcp.py`

### Adding Frontend Features

1. Make changes in `packages/ui-graph-canvas/src/`
2. Run tests: `npm test`
3. Build: `npm run build`
4. Test in frontend/widget or frontend/web

## Troubleshooting

### Tests Hang on First Run

The embedding model downloads from HuggingFace on first use. If this fails (e.g., network restrictions), tests use a mock embedding model automatically.

### Module Not Found Errors

Ensure you've installed packages in development mode:

```bash
pip install -r backend/requirements.txt
npm install
```

### Port Already in Use

Kill existing server or use a different port:

```bash
uvicorn backend.api_host.server:get_app --factory --port 8001
```

The chat stream emits `{kind: "reasoning", round, text}` after an LLM call only
when its OpenAI-compatible response has separate `reasoning_content`. Text is
capped by `MAX_REASONING_CHARS_PER_ROUND` (12,000 characters). It goes only to the
requesting client, is not logged or persisted, and is never added to subsequent
LLM messages. Answer text is not parsed for reasoning tags. The provider call
remains non-streaming and `/ui/chat` retains its existing response contract.

Chat round settings accept positive integers; chat timeout accepts 1–86400 seconds.
Invalid values use the named defaults. The defaults allow long chains beyond 43
calls and eight minutes overall; the deadline applies to each chat model call,
including all network operations, not the whole chain. A current synchronous
request may finish after the deadline, but SDK retries are disabled for chat.
Agents, service helpers, and evaluation retain SDK timeout and retry defaults.

The `/schema` response includes `node_shapes` (validated configuration definitions),
optional `shape` references on node types, and structured `shape_diagnostics` for
isolated malformed external definitions or missing references. Shape selections
are opt-in; no renderer or appearance mutation endpoint is enabled yet.

### Scheduled and graph-change user functions

For scheduled and graph-change functions, set `COMMUNITYOVERVIEW_FUNCTIONS_SCHEDULE_GRAPHS` to a JSON object mapping
operator-enabled function IDs to graph IDs. The application polls schedule manifests
and listens for matching graph events, invoking both as graph-bound
`function_schedule` actors.
Intervals are aligned to the Unix epoch; after downtime only the latest due slot
is generated. The persistent slot ledger is stored beside the webhook token store.
See User Function Contract §12 for retry, rate-limit and recovery behavior.

### Manual user functions

Version 4 manifests can set `write_target` to `session`. Supply the staged
session in `x-communityoverview-session-id` on the manual invocation; the
caller must have write access to that session. Writes await session review and
merge. Session-targeted functions cannot attach run files, and webhooks cannot
bind a session. Reusing an idempotency key with another target or session is
refused.

`POST /functions/{function_id}/invoke` (under the configured API prefix) runs an
operator-enabled function synchronously and returns its durable run record.
The JSON body accepts `input` (an object, default `{}`) and an optional
`correlation_id`. Send `Idempotency-Key` when retrying a delivery: the same key
returns the existing record, including a rejected record. A new key allows a
new invocation. Concurrent invocations of the same function return a rejected
record with error code `busy`; there is no execution queue.

The route takes identity from the server's authenticated actor binding. Actor
headers and body fields cannot supply identity. A request without an authenticated
actor is rejected. The shared invocation service checks graph read access and,
for functions declaring `graph:write`, mutate access before starting code.

Configure `COMMUNITYOVERVIEW_FUNCTIONS_ROOT` (default `config/functions`) and
`COMMUNITYOVERVIEW_FUNCTIONS_ENABLED`, a JSON object mapping function ids to
explicitly enabled grant lists, for example `{"example": ["graph:read"]}`.
The default is `{}`: no functions are enabled. Packages follow
[the function contract](../docs/USER_FUNCTION_CONTRACT.md#4-package-and-manifest).
Only Python and manual triggers are supported. External schema references and
package symlinks are rejected. Set `COMMUNITYOVERVIEW_FUNCTIONS_ISOLATION_MINIMUM`
to `full` when function authors are not fully trusted; the default is `degraded`.

### User-function operator controls

The kill switch, circuit breaker and cancellation of User Function Contract
§11.1 are served by the `controls`, `circuit/reset` and `runs/{run_id}/cancel`
routes. Each POST and PUT takes a JSON object (`{}` when no `reason` is given).
Except for cancelling one's own run, the routes need an authorization hook that
grants the `admin` action, which the default hook denies to everyone. Without
one, use the host CLI. A change applies at once to a running application, but a
run in progress loses its tools rather than being terminated:

```bash
python -m backend.functions.controls disable example \
  --db /path/to/webhook_tokens.function_controls.db --reason "loops"
```

The other actions are `enable`, `reset` (the circuit) and `status`. The circuit
breaker is on by default.
`COMMUNITYOVERVIEW_FUNCTIONS_CIRCUIT_FAILURES` (default 5; 0 turns the circuit
breaker off) sets how many consecutive failures open a circuit, and
`COMMUNITYOVERVIEW_FUNCTIONS_CIRCUIT_COOLDOWN_SECONDS` (default 300) how long it
stays open. A held webhook call gets `503`. Because a rejected record keeps its
`Idempotency-Key`, a sender retrying after the cooldown needs a new key. State is
kept in `webhook_tokens.function_controls.db` beside the webhook token database;
include it in backups, or a disabled function is enabled again after a restore.

### User-function dry runs and replay

User Function Contract §11.2 defines the listing, dry run and replay. Apart from
a manual dry run, which needs the graph access of a manual invocation, the routes need the
`admin` action, as the operator controls do. To see what a function would do with
a delivery that failed, and then deliver it again:

```bash
curl -n -X POST http://localhost:8000/api/functions/example/dry-run \
  -H 'Content-Type: application/json' \
  -d '{"trigger": "graph_change", "delivery_id": "job-..."}'
curl -n -X POST http://localhost:8000/api/functions/example/deliveries/job-.../replay
```

The body of a dry run is limited to 64 KiB of `input` and `entity`. Deliveries
exist only while the scheduler runs, that is when a function is bound to a graph
in `COMMUNITYOVERVIEW_FUNCTIONS_SCHEDULE_GRAPHS`, and are kept for 30 days after
they finish.

### Function CLI and run history

The CLI uses the same route and authentication boundary:

```bash
python -m backend.functions.cli example --url http://localhost:8000/api \
  --input '{}' --idempotency-key delivery-1
```

HTTP authentication comes from the operator's `.netrc`; no actor override is
accepted. Set `--correlation-id` to forward an existing correlation id. The client
waits up to 150 seconds for the bounded run to finish.

Function runs use the agents' shared one-attempt run-history store and retention
settings. Set `AGENTS_RUN_HISTORY_DB` for durable history across restarts, as for
agent runs. Records include outcome, duration, attribution, isolation, usage and
tool-call metadata; tool arguments and results are excluded. A crash leaves a
running record that is never retried and blocks further runs of that function
until the history retention sweep abandons it. Admission is serialized across
threads and local processes sharing the configured package directory; distributed
execution across hosts is outside the local store's supported topology.
