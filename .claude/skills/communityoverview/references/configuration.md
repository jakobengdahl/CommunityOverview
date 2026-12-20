# Configuration reference

Environment variables read by the CommunityOverview server, with the defaults the
code applies when a variable is unset. Booleans are `true`/`false`; for most, any
value other than `true` counts as false, but the ones marked *strict* fail at
startup on anything else.

How values reach the server:

- **`start-dev.sh`**: your shell environment, then `config/<profile>/.env`, then
  `config/default/.env`, then `.env` at the repository root. A variable already set
  is never overridden by a later file.
- **Docker Compose**: `docker compose` reads `.env` in the project directory to fill
  `${VAR}` placeholders, but only the variables listed under `environment:` in the
  compose file reach the container. Add a line there for any other variable.
- **Direct uvicorn / container**: the process environment.

## Server

| Variable | Default | Notes |
|---|---|---|
| `HOST` | `0.0.0.0` | Bind address |
| `PORT` | `8000` | Listen port when started via `python -c "from backend.api_host.server import main; main()"` (the Docker image). `start-dev.sh` always uses 8000. In compose, `PORT` sets the **host** side of the port mapping |
| `API_PREFIX` | `/api` | REST prefix |
| `MCP_NAME` | `community-knowledge-graph` | MCP server name |
| `COMMUNITYOVERVIEW_PUBLIC_BASE_URL` | *(unset)* | Externally reachable base URL (scheme + host + optional path). Used to build `?session=<id>` links returned by MCP tools; unset means no link is built |
| `CORS_ALLOWED_ORIGINS` | *(empty: same-origin only)* | Comma-separated origins, or `*` |
| `TRUSTED_PROXY_HOPS` | `0` | Reverse-proxy hops in front of the app, for client-IP rate limiting (`1` behind a single proxy) |
| `LOG_FORMAT` | `text` | Log format |
| `WEB_STATIC_PATH` / `WIDGET_STATIC_PATH` | built-in paths | Where the built web app / widget are served from (set in the Docker image) |

## Profile, schema, federation

| Variable | Default | Notes |
|---|---|---|
| `SCHEMA_FILE` (alias `GRAPH_SCHEMA_CONFIG`) | `config/default/schema_config.json` | `start-dev.sh --profile X` resolves it to `config/X/schema_config.json` when that file exists |
| `FEDERATION_FILE` (alias `GRAPH_FEDERATION_CONFIG`) | `config/default/federation_config.json` | Federation topology (admin-only configuration) |
| `CONFIG_PROFILE` | `default` | Profile name reported by the server; `start-dev.sh` sets it. It does not select files by itself |

## Graph storage

| Variable | Default | Notes |
|---|---|---|
| `GRAPH_FILE` | `graph.json` | A relative path resolves to `<repo root>/<path>` when that file exists or the path contains `data/`, else to `backend/<path>`; never against the working directory. `start-dev.sh` sets `data/active/graph.json`; the Docker image sets `/data/graph.json`. A missing file starts an empty graph |
| `EMBEDDINGS_FILE` | `<graph stem>.embeddings.bin` beside the graph | Relative values resolve against the graph file's directory |
| `SESSIONS_DIR` | `sessions/` beside the graph file | Shared-session store (file backend) |
| `GRAPH_BACKEND` | `file` | `file` or `postgres`; an unknown value fails at boot |
| `GRAPH_POSTGRES_DSN` | *(unset)* | libpq connection string; required for `postgres`. Install `backend/requirements-postgres.txt` |
| `GRAPH_POSTGRES_SCHEMA` | `public` | One database can hold several graphs, one per schema |
| `GRAPH_POSTGRES_POOL_SIZE` | backend default | Pooled connections per instance |
| `GRAPH_POSTGRES_SCOPE` | *(unset)* | Opaque row scope; set-but-empty fails at boot |
| `SESSION_BACKEND` | `file` | `postgres` needs `GRAPH_BACKEND=postgres` and a pool of at least 2 |
| `HISTORY_MAX_EVENTS` | `100000` | Change-history records kept (file backend); `0` removes the cap |
| `HISTORY_MAX_AGE_DAYS` | *(unset)* | Drop history older than this |

## Staged sessions

| Variable | Default | Notes |
|---|---|---|
| `GRAPH_STAGED_SESSIONS` | `false` | `true` enables staged sessions; set on every instance sharing a store |
| `SESSION_WRITE_MODE_DEFAULT` | `direct` | `staged` makes new sessions staged (requires `GRAPH_STAGED_SESSIONS=true`) |
| `SESSION_LAYER_MAX_ENTRIES` | `1000` | Most staged entries per session |
| `SESSION_MERGE_RECORD_RETENTION_DAYS` | `90` | Retention of a deleted staged session's merge records |
| `SESSION_EMPTY_RETENTION_HOURS` | `24` | Hours a session that never held content may go unopened before it is deleted; `0` keeps such sessions |

## LLM (built-in assistant)

| Variable | Default | Notes |
|---|---|---|
| `ANTHROPIC_API_KEY` | *(unset)* | Claude key. Any non-empty value counts as configured: `.env.example` ships a placeholder, so replace or empty it |
| `OPENAI_API_KEY` | *(unset)* | OpenAI or compatible key (any non-empty value for Ollama) |
| `LLM_PROVIDER` | auto | `claude` or `openai`. Unset: the assistant uses `openai` if `OPENAI_API_KEY` is set, else `claude` (agents differ, see `AGENTS_ENABLED`). `.env.example` and both compose files set `claude`, so an OpenAI-only Docker setup needs `LLM_PROVIDER=openai` |
| `LLM_MODEL` | `claude-sonnet-4-6` (Claude) | Model for both providers; for OpenAI the order is `LLM_MODEL`, `OPENAI_MODEL`, `gpt-4o` |
| `OPENAI_MODEL` | `gpt-4o` | OpenAI model when `LLM_MODEL` is unset |
| `OPENAI_BASE_URL` | OpenAI API | OpenAI-compatible endpoint (Ollama, vLLM, Azure OpenAI, OpenWebUI, managed services) |
| `OPENAI_TOOL_CALLING` | `true` | `false` for models without function calling |
| `LLM_MAX_TOKENS` | `16000` | Completion limit; a model profile's `options.max_tokens` wins |
| `LLM_ENABLE_THINKING` | *(unset)* | `false` sends `enable_thinking=false` to OpenAI-compatible models |
| `CHAT_MAX_ROUNDS` | `64` | LLM rounds per chat tool chain |
| `LLM_TIMEOUT_SECONDS` | `600` | Deadline per chat model call (1–86400) |
| `AGENTS_ENABLED` | `false` | Enable event-triggered AI agents. Agents read `LLM_PROVIDER` themselves with default `openai` (no key auto-detection), so a Claude-only setup with agents needs `LLM_PROVIDER=claude` |
| `AGENTS_SCHEDULER_ENABLED` | `false` | In-process scheduler for time-based agents (keep off on scale-to-zero hosts) |
| `AGENTS_WORKSPACE_DIR` | `~/.communityoverview/agent-workspace` | Root for agent filesystem tools; must be owned by the service user |

`model_profiles` in `schema_config.json` (named providers/models, each with a
`credential_ref` naming an env var, exactly one `default: true`) replaces the
single-provider settings when configured.

## Authentication

| Variable | Default | Notes |
|---|---|---|
| `AUTH_ENABLED` | `false` | Auth on every endpoint except `/health`, `/info`, readiness |
| `MCP_BASIC_AUTH` | `false` | Auth only on `/mcp*` and `/execute_tool`; `AUTH_ENABLED` wins if both are set |
| `AUTH_USERNAME` | *(unset)* | No code default; the compose files supply `admin`. Basic login needs both username and password |
| `AUTH_PASSWORD` | *(unset)* | Required in `docker-compose.prod.yml` |
| `AUTH_BEARER_TOKEN` | *(unset)* | Static token for `Authorization: Bearer …`; counts as a credential with either flag |
| `MCP_AUTH_ENABLED` | *(unset: follows auth)* | `false` exempts `/mcp` and `/execute_tool` from auth |
| `EXPORT_REQUIRES_ADMIN` | `false` | Whole-graph export also needs the authorization hook's admin action |
| `TRUST_FRONT_LAYER_ACTOR` | `false` | Keep inbound actor headers; only behind a front layer that always sets them |
| `MCP_GATEWAY_ISSUER` | *(unset)* | OAuth gateway's `PUBLIC_BASE_URL`. Issuer, audience and JWKS must be set together or boot fails |
| `MCP_GATEWAY_AUDIENCE` | *(unset)* | Equals the gateway's `GATEWAY_CORE_AUDIENCE` |
| `MCP_GATEWAY_JWKS` | *(unset)* | File path or the gateway's `https://…/.well-known/jwks.json` |
| `MCP_GATEWAY_REQUIRED` | `false` (strict) | `true`: every `/mcp` call must carry a gateway assertion (else 401) |
| `MCP_GATEWAY_ANONYMOUS_WITH_CORE_AUTH` | `false` (strict) | Let credential-less `/mcp` calls through read-only while core auth is configured |

With auth off (the default), REST, read-only `/execute_tool` tools and whole-graph
export are open to anyone who can reach the server. Turn on auth for private data.

## Attachments

| Variable | Default | Notes |
|---|---|---|
| `ATTACHMENT_DIR` | `<graph stem>.attachments` beside the graph | Required with `GRAPH_BACKEND=postgres` |
| `ATTACHMENT_MAX_FILE_BYTES` | `26214400` (25 MiB) | Per file |
| `ATTACHMENT_MAX_FILES_PER_NODE` | `10` | |
| `ATTACHMENT_MAX_BYTES_PER_NODE` | `104857600` (100 MiB) | |
| `ATTACHMENT_ALLOWED_TYPES` | every detected type | Comma-separated MIME types |
| `ATTACHMENT_CONTENT_ACCESS` | `off` | Instance switch for reading attachment text with tools |
| `ASSISTANT_ATTACHMENT_ACCESS` | `off` | Built-in assistant's attachment tools: `off`, `read`, `read_write` |
| `MCP_ATTACHMENT_TOOLS` | `off` | MCP attachment tools: `off`, `read`, `read_write`; needs active auth (or a required gateway) |

Keep the attachment-reading switches off until you have reviewed the attachment
security notes in the repository's `backend/DEVELOPMENT.md`.

## Presentation settings (`schema_config.json` → `presentation`)

| Field | Default | Effect |
|---|---|---|
| `title` | `Community Knowledge Graph` | Header title |
| `introduction` | `Welcome to the knowledge graph.` | Assistant welcome text |
| `prompt_prefix` / `prompt_suffix` | — | Before / after the assistant's system prompt |
| `coverage_description` | empty | What the graph covers well and not; added to the assistant prompt, MCP instructions and `describe_graph` |
| `language_policy` | none | `{mode, primary_language, allowed_languages, description_en, description_sv}`; language for new graph content |
| `default_language` | `en` | `en`/`sv` (UI currently locked to English) |
| `default_chat_collapsed` | `false` | Assistant starts collapsed |
| `first_run_guide` | `true` | First-run guide and **Getting started** menu item |
| `expand_neighbour_threshold` | `15` | Cards **+** adds without asking |
| `powered_by_link` | `true` | "Powered by CommunityOverview" link in the menu |
| `theme` | — | `accent`, `accent_hover`, `accent_contrast` |
| `guides` | — | Interactive guides started with `?guide=<id>` |
