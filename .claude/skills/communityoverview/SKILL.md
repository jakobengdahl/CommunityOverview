---
name: communityoverview
description: Configure, start and use the CommunityOverview open-core knowledge-graph app (FastAPI + React graph canvas with an AI assistant and an MCP server). Use when someone wants to run CommunityOverview locally or with Docker, set its environment variables, profile (schema_config.json), LLM provider, authentication or storage, connect Claude, ChatGPT or Claude Code to its MCP endpoint, learn the web UI (search, expanding cards, sessions and links, staged review, command box, presentation mode), or troubleshoot 401/403s, model errors, empty sessions or port conflicts.
---

# CommunityOverview: configure, start and use

CommunityOverview is an open-source knowledge graph for communities: a web canvas
of typed nodes (actors, initiatives, resources …), a built-in AI assistant, and an
MCP server so external assistants can search and edit the same graph. One server
process serves everything on port 8000:

| Path | What |
|---|---|
| `/web/` | Web app |
| `/mcp` | MCP endpoint (Streamable HTTP); `/mcp/sse` for legacy SSE clients |
| `/api/` | REST API |
| `/health`, `/info` | Health check, instance info (no auth) |

Commands below run from the root of a checkout of the CommunityOverview repository.
Details live in this skill's reference files:

- `references/configuration.md`: every environment variable with its default
- `references/mcp-and-assistants.md`: connecting Claude, ChatGPT, Claude Code; MCP auth; OAuth gateway
- `references/using-the-app.md`: task-oriented how-tos for the web UI

## Quick start

### Docker Compose

```bash
cp .env.example .env          # then edit the LLM settings in .env (see below)
docker compose up -d          # builds the image, serves http://localhost:${PORT:-8000}
```

Open `http://localhost:8000/web/`. `.env.example` ships `LLM_PROVIDER=claude` and a
placeholder `ANTHROPIC_API_KEY`, and both compose files default `LLM_PROVIDER` to
`claude`. Edit `.env` before starting:

- Claude: replace the placeholder with a real `ANTHROPIC_API_KEY`.
- OpenAI: set `OPENAI_API_KEY` **and** `LLM_PROVIDER=openai` (required; without it
  the server selects `claude` and the assistant stays hidden).
- No assistant: empty the line (`ANTHROPIC_API_KEY=`). The placeholder counts as a
  key, so left in place the assistant is shown and every chat fails.
 The graph is `./data/graph.json` on the host
(mounted at `/data`); if it is missing the server starts an empty graph. To start
from example data: `cp data/examples/default.json data/graph.json` before starting.
`./config` is mounted read-only at `/app/config`.

For self-hosting use `docker compose -f docker-compose.prod.yml up -d`: auth is on by
default and `AUTH_PASSWORD` is required (the stack refuses to start without it);
data goes to the named volume `app_data`.

**Compose passes only the variables listed under `environment:`** in the compose
file (LLM provider/keys, `OPENAI_MODEL`, `AUTH_*`, `API_PREFIX`, `MCP_NAME`,
`EMBEDDINGS_FILE`). Anything else (`LLM_MODEL`, `MCP_BASIC_AUTH`,
`AUTH_BEARER_TOKEN`, `COMMUNITYOVERVIEW_PUBLIC_BASE_URL`, `GRAPH_BACKEND`, …) must
be added to that list or it never reaches the container. The compose files also pin
`SCHEMA_FILE` to the default profile; edit it to use another profile.

### Local development

Needs Python 3.11+ and Node.js (the script installs Node 20 via nvm if `node` is missing).

```bash
export ANTHROPIC_API_KEY=sk-ant-...   # or OPENAI_API_KEY; optional
./start-dev.sh                        # default profile
./start-dev.sh --profile stat-metadata
./start-dev.sh --data data/examples/default.json   # or a URL; replaces active data
```

The script creates `venv/`, installs `backend/requirements.txt`, runs `npm install`
(first time), builds the web app and widget, copies example data to
`data/active/graph.json` on first run, and starts uvicorn with reload on port 8000.
It loads `.env` files without overriding your shell: shell → `config/<profile>/.env`
→ `config/default/.env` → `.env` at the root.

Manual alternative: `pip install -r backend/requirements.txt`, then
`uvicorn backend.api_host.server:get_app --factory --reload --port 8000`; for frontend
hot reload `npm install && npm run dev` (Vite on :5173, proxying to :8000).

The app runs **without any LLM key**: graph, REST and MCP work; the built-in
assistant is just hidden.

## Essential configuration

### Profile and schema (`schema_config.json`)

A profile is a directory `config/<name>/`; missing files fall back to
`config/default/`. Shipped: `default`, `stat-metadata`, `scb`, `project-orchestrator`,
`test`. `SCHEMA_FILE` (or `GRAPH_SCHEMA_CONFIG`) points at the schema explicitly.
The file has `schema` (`node_types`, `relationship_types`), `presentation`, and
optional `ui` and `model_profiles`. Key `presentation` fields:

| Field | Effect |
|---|---|
| `title`, `introduction` | Header title; assistant welcome text |
| `prompt_prefix` / `prompt_suffix` | Text placed before / after the AI system prompt; `prompt_prefix` also goes into the MCP instructions |
| `coverage_description` | What the graph covers well or not; given to the in-app assistant, the MCP instructions and `describe_graph` (default empty) |
| `language_policy` | `mode`, `primary_language`, `allowed_languages`, `description_en`/`description_sv`: which language new graph content should be in. Without `primary_language` no policy is stated |
| `default_language` | `en` or `sv`. Note: the UI is currently locked to English, so `--lang`/`?lang` have no visible effect; the assistant answers in the user's language |
| `first_run_guide` | `false` hides the first-run guide and **Getting started** (default `true`) |
| `default_chat_collapsed` | Assistant panel starts collapsed (default `false`) |
| `expand_neighbour_threshold` | Cards a **+** expand adds before asking (default `15`) |
| `powered_by_link`, `theme` | Footer link in the menu; accent colours |

Node types opt in to file attachments with `allows_attachments: true`.

### LLM provider

| Variable | Meaning |
|---|---|
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | Keys. With `LLM_PROVIDER` unset the backend picks `openai` when an OpenAI key is present, else `claude`; Docker Compose and `.env.example` set it to `claude`, so set it explicitly there |
| `LLM_PROVIDER` | `claude` or `openai` |
| `LLM_MODEL` | Model for either provider. Defaults: `claude-sonnet-4-6` (Claude); for OpenAI `LLM_MODEL`, then `OPENAI_MODEL`, then `gpt-4o` |
| `OPENAI_BASE_URL` | Any OpenAI-compatible endpoint (Ollama `http://localhost:11434/v1`, vLLM, Azure, …) |
| `OPENAI_TOOL_CALLING` | `false` for models without function calling |
| `LLM_MAX_TOKENS`, `CHAT_MAX_ROUNDS`, `LLM_TIMEOUT_SECONDS` | 16000, 64, 600 by default |

Named model profiles (`model_profiles` in the schema, each with `credential_ref`
naming an env var) replace this single-provider setup when configured.

### Authentication

Auth is off by default: the instance is an open read/write surface. It turns on
when a credential **and** an activation flag are set:

- `AUTH_ENABLED=true` + `AUTH_USERNAME` + `AUTH_PASSWORD`: every endpoint except
  `/health`, `/info` and readiness. People sign in with a form; programs send Basic auth.
- `MCP_BASIC_AUTH=true` (with `AUTH_ENABLED=false`): protects only `/mcp*` and
  `/execute_tool`, for setups where something else (e.g. IAP) guards the web UI.
- `AUTH_BEARER_TOKEN`: a static token accepted as `Authorization: Bearer …`, with
  either flag. Best for scripts and MCP clients.
- `MCP_AUTH_ENABLED=false` exempts `/mcp` and `/execute_tool` from auth.

The code has no default username; the compose files supply `admin`. For OAuth
sign-in from claude.ai or ChatGPT, run the separate **MCP OAuth gateway** (see
`references/mcp-and-assistants.md`).

### Storage

- **File (default)**: `GRAPH_FILE` (JSON). Sessions, embeddings, attachments and
  history live beside it (`sessions/`, `<stem>.embeddings.bin`, `<stem>.attachments`).
- **PostgreSQL**: `GRAPH_BACKEND=postgres`, `GRAPH_POSTGRES_DSN=...`, install
  `backend/requirements-postgres.txt`; optionally `SESSION_BACKEND=postgres` and
  `ATTACHMENT_DIR` (required for attachments with Postgres).
- **Staged sessions** (review before merge): `GRAPH_STAGED_SESSIONS=true`;
  `SESSION_WRITE_MODE_DEFAULT=staged` makes new sessions staged by default.

### Public base URL

Set `COMMUNITYOVERVIEW_PUBLIC_BASE_URL` (scheme, host, optional base path, e.g.
`https://graph.example.org`) so the server can build shareable `?session=<id>` links
for MCP tools such as `save_session_view`. Unset, those links are `null`; the web
app's **Copy link** then uses the address the browser is on.

## Connecting AI assistants (MCP)

The MCP URL is `<base>/mcp`, e.g. `http://localhost:8000/mcp`. Claude.ai and ChatGPT
connect from their servers, so they need a public HTTPS URL; localhost works only for
local clients such as Claude Code.

- **Claude Code**: `claude mcp add --transport http communityoverview http://localhost:8000/mcp`
  (add `--header "Authorization: Bearer $TOKEN"` when `AUTH_BEARER_TOKEN` is set).
- **Claude (claude.ai / desktop)**: add a custom connector with the public `/mcp` URL;
  use no auth, or put the OAuth gateway in front.
- **ChatGPT**: add a connector with the URL; for sign-in use the OAuth gateway.

Then tell the assistant the session ID from the app's top bar ("use session
1234-5678-9012-3456 and show …") and it fills your canvas live. Details and auth
options: `references/mcp-and-assistants.md`.

## Everyday use (summary; see `references/using-the-app.md`)

- **Search** (top bar): fuzzy over names, aliases, descriptions; **Enter** adds the
  highlighted result to the canvas.
- **+** on a card adds its neighbours (asks first above the threshold).
- **Sessions**: your canvas is a server-stored session, saved automatically, with its
  ID in the URL (`?session=…`). Share the link to collaborate live. The session menu
  (☰) lists recent sessions, **Copy link**, **Create a copy**, **Delete session**.
- **Deep links**: **Copy link to this card** → `?session=<id>&node=<node-id>`;
  `?node=<id>` alone opens the card in a fresh session.
- **Staged sessions**: edits are held in the session until reviewed; open the
  **Staged session** chip to merge or discard.
- **Command box**: in the chat input, `@` mentions nodes/types/templates, `/` lists
  commands (`/find <name>`); **Ctrl+K**/**⌘K** focuses it.
- **Presentation mode**: easel button or **Ctrl/Cmd+Shift+F**; read-only, the close button fades after three idle seconds, **Esc** leaves.
- **Attachments**: node detail dialog → **Attach file** (node types with `allows_attachments`).

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| 401 on `/mcp` or the API | Auth is active; send Basic credentials or `Authorization: Bearer <AUTH_BEARER_TOKEN>`. Basic login needs **both** `AUTH_USERNAME` and `AUTH_PASSWORD`. Behind the gateway with `MCP_GATEWAY_REQUIRED=true`, direct calls without a gateway assertion are 401 |
| 403 "Basic-auth writes require …" | A non-browser client sent a non-GET request (every MCP call is a POST, reads included) with Basic auth; add header `X-Requested-With: <anything>` or use the bearer token |
| Assistant hidden in the UI | No key for the active provider; set the key (and `LLM_PROVIDER`) and restart |
| Assistant shown but every chat fails with an auth error | The key is invalid, e.g. the `.env.example` placeholder left in place; set a real key or empty it |
| Model not found / 404 from the provider | `LLM_MODEL` (or `OPENAI_MODEL`) names a model the key or endpoint lacks; set a valid id. With Docker, add `LLM_MODEL` to the compose `environment:` list. Note `LLM_MODEL` beats `OPENAI_MODEL` |
| Session link opens empty | Wrong instance or data directory (sessions live beside `GRAPH_FILE`); the session was deleted (one that never held content is removed after 24 hours unopened); or the assistant was given another session ID. Opening the app without a link always starts a new empty session; pick a recent one from the card or ☰ |
| MCP tool returns no session link | Set `COMMUNITYOVERVIEW_PUBLIC_BASE_URL` |
| Port 8000 in use | `start-dev.sh` always uses 8000: free it (`lsof -i :8000`) or run uvicorn with `--port`. Docker: `PORT=8080 docker compose up -d` maps host 8080 to the container's 8000 |
| Startup error naming a variable | Several settings fail at boot on bad values (e.g. `GRAPH_BACKEND`, `MCP_GATEWAY_*` set only partly); fix the named variable |

Check the running state with `curl http://localhost:8000/health` and
`curl http://localhost:8000/info`.
