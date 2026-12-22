# Connecting AI assistants over MCP

Every CommunityOverview server is also a Model Context Protocol server. The
assistant gets the graph's node and relationship types, `prompt_prefix`, the
coverage description and the language policy as server instructions, so it learns
the domain without extra setup.

## Endpoints

| URL | Transport |
|---|---|
| `<base>/mcp` | Streamable HTTP (use this) |
| `<base>/mcp/sse` | Legacy SSE, for older clients |

`<base>` is where the server is reachable, e.g. `http://localhost:8000` or
`https://graph.example.org`. Behind a path-prefixing reverse proxy include the
prefix (`https://host/proxy/8000/mcp`).

**Reachability:** claude.ai and ChatGPT connect from their own servers, so they
need a public HTTPS URL. A laptop's `localhost` works only for clients on that
machine (Claude Code, MCP Inspector).

## Choosing how the MCP endpoint is protected

| Situation | Server settings | Client sends |
|---|---|---|
| Local or trusted network, open data | nothing (default) | nothing |
| Scripts and Claude Code | `AUTH_BEARER_TOKEN=<random>` plus `AUTH_ENABLED=true` or `MCP_BASIC_AUTH=true` | `Authorization: Bearer <token>` |
| Basic auth | `AUTH_USERNAME`, `AUTH_PASSWORD`, plus `AUTH_ENABLED=true` (everything) or `MCP_BASIC_AUTH=true` (MCP only) | `Authorization: Basic …` **and** `X-Requested-With: <any value>` (every non-GET request without it is refused with 403, and every MCP call is a POST, reads included) |
| claude.ai / ChatGPT with sign-in | MCP OAuth gateway in front (below) | OAuth, handled by the client |
| Web UI protected, MCP open | `AUTH_ENABLED=true`, `MCP_AUTH_ENABLED=false` | nothing |

Custom connectors in claude.ai and ChatGPT cannot send a fixed Basic or bearer
header: use either an open endpoint or the OAuth gateway for them.

## Claude Code

```bash
# Open endpoint
claude mcp add --transport http communityoverview http://localhost:8000/mcp

# Bearer token
claude mcp add --transport http communityoverview https://graph.example.org/mcp \
  --header "Authorization: Bearer $COMMUNITYOVERVIEW_TOKEN"

# Basic auth (both headers needed)
claude mcp add --transport http communityoverview https://graph.example.org/mcp \
  --header "Authorization: Basic $(printf '%s' 'user:password' | base64)" \
  --header "X-Requested-With: claude-code"
```

Check with `claude mcp list`, or `/mcp` inside a Claude Code session.

## Claude (claude.ai, Claude Desktop)

1. Settings → Connectors → add a custom connector.
2. URL: `https://<public-host>/mcp` (or the gateway's `/mcp`).
3. Leave OAuth fields empty for an open endpoint; with the gateway, Claude
   discovers OAuth by itself and opens the sign-in. The gateway must list
   `https://claude.ai/api/mcp/auth_callback` in `GATEWAY_REDIRECT_URIS`.

## ChatGPT

1. Settings → Connectors (developer mode may be needed to add your own MCP server).
2. MCP server URL: `https://<public-host>/mcp` (or the gateway's `/mcp`).
3. Authentication: none for an open endpoint, OAuth with the gateway. The gateway
   must list `https://chatgpt.com/connector_platform_oauth_redirect` (plus any
   per-connector `https://chatgpt.com/connector/oauth/{callback_id}` ChatGPT shows)
   in `GATEWAY_REDIRECT_URIS`.

## The MCP OAuth gateway

A small separate service (`services/mcp_oauth_gateway` in the repository) that
wraps the core's MCP endpoint with OAuth 2.1 (Authorization Code + PKCE), using
Google sign-in and an email allowlist. Run one per core instance.

Required gateway settings:

| Variable | Meaning |
|---|---|
| `UPSTREAM_MCP_BASE_URL` | Base URL of the CommunityOverview server |
| `PUBLIC_BASE_URL` | Public URL of the gateway itself |
| `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` | Google OAuth client |
| `GW_JWT_SIGNING_KEY` | Random secret (≥ 32 bytes) for gateway tokens |
| `TEST_USERS` | Comma-separated allowed email addresses (re-checked on every request) |
| `GATEWAY_REDIRECT_URIS` | Exact client callback URIs (Claude and ChatGPT, above); the gateway refuses to start without it |

Optional: `GATEWAY_ALLOW_LOOPBACK=true` allows localhost redirect URIs on any port
(Claude Code and local tools) whose path matches a loopback entry such as
`http://localhost/callback` in `GATEWAY_REDIRECT_URIS`; `CORS_ALLOWED_ORIGINS`
lists origins for browser-based MCP clients (none by default); `GATEWAY_API_KEY` is a static bearer for scripts; `PORT` defaults
to `8080`.

Connectors then use `<gateway PUBLIC_BASE_URL>/mcp`.

**Passing the user's identity to the core** (so audit and authorization see the
signed-in user): set on the gateway `GATEWAY_CORE_ASSERTION=true`,
`GATEWAY_CORE_AUDIENCE=<value>` and `GW_SIGNING_KEYS` (EC P-256 JWKs); on the core
`MCP_GATEWAY_ISSUER=<gateway PUBLIC_BASE_URL>`, `MCP_GATEWAY_AUDIENCE=<same value>`,
`MCP_GATEWAY_JWKS=<gateway>/.well-known/jwks.json`. In production also set
`MCP_GATEWAY_REQUIRED=true` on the core (or keep the core unreachable except
through the gateway), otherwise direct calls bypass the gateway.

Scopes in gateway tokens are not enforced yet: every allow-listed user has full access.

## Driving the web canvas from an assistant

1. Open the web app; note the session ID in the top bar (also `?session=…` in the URL).
2. Tell the assistant: *"Use session 1234-5678-9012-3456. Show the actors working on data strategies."*
3. It calls `connect_to_visualization_session`, then search and visualization tools;
   nodes appear live for everyone in that session.

Clients with MCP Apps support (Claude, ChatGPT) can also show an interactive graph
inside the chat via `show_graph_widget` ("show me … as a graph"). It needs the
widget build (`npm run build:widget`, done by `start-dev.sh` and the Docker image).

To get shareable links back from tools like `save_session_view`, set
`COMMUNITYOVERVIEW_PUBLIC_BASE_URL` on the server.

## Main tools

| Tool | Purpose |
|---|---|
| `search_graph`, `get_node_details`, `get_related_nodes`, `find_similar_nodes` | Read and explore |
| `describe_graph`, `get_graph_stats`, `get_capabilities` | Orientation |
| `add_nodes`, `update_node`, `delete_nodes` | Write (deletes are capped at 10 nodes per call) |
| `create_skill`, `create_agent`, `create_event_subscription` | Create system nodes |
| `connect_to_visualization_session`, `save_session_view`, `summon_session_viewport` | Work with live sessions |
| `show_graph_widget` | Interactive graph in the chat |
| `preview_graph_merge` | Dry-run a merge import |

Writes respect a bound session's staged mode: in a staged session they wait for review.

## Troubleshooting

- **401**: credentials missing or wrong for the active auth mode; with
  `MCP_GATEWAY_REQUIRED=true` the core refuses any call that did not come through
  the gateway.
- **403 "Basic-auth writes require …"**: any non-GET Basic-auth request, including
  every MCP call (all are POSTs, reads too), needs `X-Requested-With`; or use a bearer token.
- **Gateway: access denied after Google sign-in**: the email is not in `TEST_USERS`.
- **Gateway refuses to start**: `GATEWAY_REDIRECT_URIS` missing.
- **Connector from claude.ai/ChatGPT cannot connect**: the URL is not public HTTPS,
  or a path prefix from the reverse proxy is missing.
- **Nothing appears on the canvas**: the assistant used another session ID, or the
  browser is on a different server; repeat the exact ID from the top bar.
