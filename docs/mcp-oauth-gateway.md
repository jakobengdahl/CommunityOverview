# MCP OAuth Gateway

The MCP OAuth Gateway is a small FastAPI service that wraps the CommunityOverview MCP endpoint
with OAuth 2.1 Authorization Code + PKCE authentication, using Google as the Identity Provider.
It runs as a separate Cloud Run service per pilot (esam / unece / scb) and per environment
(prod / preview).

---

## How it works

```
ChatGPT ──GET /sse──► MCP OAuth Gateway ──proxy──► CommunityOverview /mcp/sse
              OAuth 2.1 (PKCE + Google)
```

1. ChatGPT discovers the OAuth endpoints via `GET /.well-known/oauth-authorization-server`.
2. The gateway redirects the user to Google for login.
3. After login, Google redirects back to `GET /callback`; the gateway verifies the email
   against the `TEST_USERS` allowlist.
4. If allowed, the gateway issues a short-lived JWT (30 min) and proxies MCP traffic.

---

## Connecting the gateway in ChatGPT

1. Open **ChatGPT** → **Settings** → **Connectors** (or the relevant MCP plugin settings).
2. Set the **MCP Server URL** to:
   ```
   https://<PUBLIC_BASE_URL>/sse
   ```
   For example: `https://mcp.esam.communityoverview.example.com/sse`
3. ChatGPT will automatically fetch `/.well-known/oauth-authorization-server` and start
   the OAuth flow the first time you use the connector.
4. Sign in with your Google account when prompted.

> **Note:** If your Google account is not in the `TEST_USERS` list the connector reports
> that access was denied after login. Ask an administrator to add your email address.

---

## User allowlist (`TEST_USERS`)

Only users whose email addresses are listed in the `TEST_USERS` environment variable can log in.

### Check the current list

```bash
gcloud run services describe mcp-gateway-esam-prod \
  --region europe-north1 \
  --format "value(spec.template.spec.containers[0].env)"
```

### Add more users

Update the `TEST_USERS` variable in Cloud Run:

```bash
gcloud run services update mcp-gateway-esam-prod \
  --region europe-north1 \
  --update-env-vars TEST_USERS="alice@example.com,bob@example.com,carol@scb.se"
```

The change takes effect within a few seconds (no redeployment needed).

---

## Environment variables reference

| Variable | Required | Description |
|---|---|---|
| `GOOGLE_OAUTH_CLIENT_ID` | Yes | OAuth 2.0 Client ID from GCP Console |
| `GOOGLE_OAUTH_CLIENT_SECRET` | Yes | Injected from Secret Manager |
| `GW_JWT_SIGNING_KEY` | Yes | Random secret used to sign gateway JWTs (Secret Manager). Use at least 32 bytes (256 bits, the HS256 recommendation); a shorter key still works but the gateway logs a warning at startup. |
| `TEST_USERS` | Yes | Comma-separated allowed emails, e.g. `a@gmail.com,b@scb.se` |
| `UPSTREAM_MCP_BASE_URL` | Yes | URL of the CommunityOverview instance, e.g. `https://communityoverview-esam-prod-xxx.run.app` |
| `PUBLIC_BASE_URL` | Yes | Public URL of this gateway, e.g. `https://mcp.esam.communityoverview.example.com` |
| `GATEWAY_REDIRECT_URIS` | Yes¹ | Comma-separated exact redirect URIs the gateway may send authorization codes to, e.g. `https://claude.ai/api/mcp/auth_callback,https://chatgpt.com/connector_platform_oauth_redirect`. A ChatGPT connector that shows a per-connector `https://chatgpt.com/connector/oauth/{callback_id}` callback needs that exact URI added. |
| `ALLOWED_REDIRECT_ORIGINS` | No¹ | **Deprecated**, read only while `GATEWAY_REDIRECT_URIS` is unset: comma-separated `scheme://host[:port]` prefixes, matched on origin rather than on the exact URI. |
| `GATEWAY_ALLOW_LOOPBACK` | No | `true` allows RFC 8252 loopback redirect URIs (`localhost`, `127.0.0.1`, `::1`, any port) for Claude Code and local tooling. Defaults to `true` while only `ALLOWED_REDIRECT_ORIGINS` is set (unchanged behaviour) and to `false` once `GATEWAY_REDIRECT_URIS` is set. |
| `GATEWAY_ACCEPT_UNKNOWN_CLIENTS` | No | Default `true`: `/authorize` accepts a `client_id` with no registration, checking `redirect_uri` against the operator list only. DCR registrations live in process memory, so a restart forgets them; turning this off makes connectors fail to re-authorize after a restart until registrations move to a shared store. A registered client is always held to its own `redirect_uris`. |
| `GATEWAY_API_KEY` | No | Optional static bearer token for scripts. Its requests never carry a core assertion, so it cannot be combined with `GATEWAY_CORE_ASSERTION=true` (the gateway refuses to start). |
| `GATEWAY_CORE_ASSERTION` | No | `true` sends the upstream a signed assertion of the user on every proxied request (see [User identity at the core](#user-identity-at-the-core)). Default `false`. |
| `GATEWAY_CORE_AUDIENCE` | With assertions | The `aud` of the core assertion; must equal the core's `MCP_GATEWAY_AUDIENCE`. |
| `GW_SIGNING_KEYS` | With assertions | JSON list of private EC P-256 JWKs, each with a distinct `kid` (Secret Manager): the active key first, optionally one retiring key, both published at `/.well-known/jwks.json`. |
| `GATEWAY_MAX_PENDING_AUTHORIZATIONS` | No | Cap on authorizations waiting for the Google callback (default `5000`; each lives at most 10 minutes). When full, `/authorize` redirects back with `error=temporarily_unavailable`. |
| `TRUSTED_PROXY_HOPS` | No | Trusted reverse-proxy hops in front of `/register` and `/authorize` for client-IP extraction from `X-Forwarded-For` (default `1` for direct Cloud Run; set `2` behind an external load balancer) |
| `ARD_DISCOVERY_PASSTHROUGH` | No | `true` serves `GET`/`HEAD /.well-known/ard.json` without a gateway token by forwarding it to the upstream (see [ARD discovery manifest](#ard-discovery-manifest)). Default `false`: the path answers `404` as before. |
| `PORT` | No | TCP port (default `8080`) |

¹ One of `GATEWAY_REDIRECT_URIS` or `ALLOWED_REDIRECT_ORIGINS` is required: with
neither, the gateway refuses to start. It no longer falls back to accepting any
redirect URI.

---

## Upgrading

Changes an existing gateway deployment meets with this version:

- **Redirect URIs must be configured.** A gateway with neither
  `GATEWAY_REDIRECT_URIS` nor `ALLOWED_REDIRECT_ORIGINS` now refuses to start.
  Set `GATEWAY_REDIRECT_URIS` to the Claude callback
  `https://claude.ai/api/mcp/auth_callback` and the ChatGPT callback(s)
  (`https://chatgpt.com/connector_platform_oauth_redirect`, plus any
  per-connector `https://chatgpt.com/connector/oauth/{callback_id}` a connector
  shows).
- **DCR is restricted.** `/register` rejects registrations whose redirect URIs
  are not on that list.
- **Protect core in production.** Set `MCP_GATEWAY_REQUIRED=true` on core (or
  restrict core's `/mcp` with invoker IAM). With `MCP_GATEWAY_REQUIRED=false` and
  no core auth, calls without a gateway assertion keep today's anonymous
  behaviour.

---

## Connector authentication

This section describes the first rollout steps of the
[connector authentication spec](specs/mcp-oauth-gateway-connector-auth.md)
(R1, plus the core assertion of R4).

- **Two resources.** `${PUBLIC_BASE_URL}/mcp` (Streamable HTTP, the default for
  new connectors) and `${PUBLIC_BASE_URL}/mcp/sse` (legacy SSE). Each has its own
  RFC 9728 document at `/.well-known/oauth-protected-resource/mcp` and
  `/.well-known/oauth-protected-resource/mcp/sse`; the root form names `/mcp`.
  A token for either resource works on every proxied route.
- **401 challenge.** A request without a valid token gets
  `WWW-Authenticate: Bearer resource_metadata="…"` pointing at the
  document of the route it called: `/mcp` at the `/mcp` document, every legacy
  SSE route at the `/mcp/sse` document.
- **Client and redirect URI.** `/authorize` requires `client_id` and checks
  `redirect_uri` against the operator list and, for a DCR-registered client,
  against that client's own `redirect_uris`. `/register` refuses redirect URIs
  that are not on the operator list, and registers public clients only.
- **Resource binding (RFC 8707).** `/authorize` and `/token` accept `resource`;
  the access token's `aud` is that resource, `/mcp` when absent. Any other value
  is `invalid_target`. Tokens issued before this change (with the gateway base URL
  as `aud`) stay valid until they expire.
- **Scopes are not enforced.** Tokens carry a `scope` claim (`mcp:read`,
  `mcp:write`, `mcp:attachments`; a request naming none of them gets all three),
  but neither the gateway nor core restricts tools by it yet
  ([ADR 0017](adr/0017-gateway-user-assertion.md)). Until that exists, the
  metadata documents and the 401 challenge advertise no scopes, and every
  allow-listed user has full access.
- **Issuer identification (RFC 9207).** Every redirect back to the client,
  errors included, carries `iss`. A denied user, or an identity provider error,
  is redirected back with `error=access_denied` instead of an error page.
- **Server-side state.** The state sent to Google is an opaque id of a pending
  request held in the gateway for 10 minutes and usable once.

Access tokens are still HS256 and long-lived; refresh tokens, ES256 access
tokens, CIMD, static clients, mixed mode and further identity providers follow
in later rollout steps.

### User identity at the core

With `GATEWAY_CORE_ASSERTION=true`, after validating the access token and
re-checking the allowlist the gateway signs a 60-second ES256 JWT (`typ`
`co-gw+jwt`) naming the user (`sub` = `google:<subject>`, `email`, `idp`,
`scope`) and sends it in `X-CommunityOverview-Gateway-Assertion`. The gateway
always drops a client-sent copy of that header. API-key requests get no
assertion. A token issued before this change names no provider subject: with
assertions on it is answered 401, and the connector re-authorizes.

The core verifies it when `MCP_GATEWAY_ISSUER` (the gateway's
`PUBLIC_BASE_URL`), `MCP_GATEWAY_AUDIENCE` (the gateway's
`GATEWAY_CORE_AUDIENCE`) and `MCP_GATEWAY_JWKS` (a file path, or the gateway's
`https://…/.well-known/jwks.json`) are all set; see
[ADR 0017](adr/0017-gateway-user-assertion.md) and the core settings in
[DEVELOPMENT.md](../backend/DEVELOPMENT.md). Keep the core closed to the
internet with invoker IAM and `UPSTREAM_USE_ID_TOKEN=true` as well.

---

## ARD discovery manifest

When the upstream runs [ARD discovery](design/ard-discovery.md) in mode `listed`
with `mcp_front: oauth_gateway`, set `ARD_DISCOVERY_PASSTHROUGH=true` so crawlers
can read the manifest on the gateway's origin. Leave it off otherwise: the gateway
cannot see the upstream's discovery mode, and with the flag off the route does not
exist, so the path answers `404` for every method as it always has.

With the flag on, the gateway serves one route without a gateway token:
`GET`/`HEAD /.well-known/ard.json`.

- Only the exact path is forwarded. The gateway compares the undecoded request
  path, so percent-encoded, case or slash variants get `404`; other methods get
  `405`. A CORS preflight (`OPTIONS` with `Origin` and
  `Access-Control-Request-Method`) is answered by the gateway's existing CORS
  middleware before the route runs, as on every other path: it never reaches the
  upstream and its fixed plain-text body is the middleware's own.
- The upstream receives only the method, the fixed path and the client's
  `If-None-Match`, plus the gateway's own ID token when `UPSTREAM_USE_ID_TOKEN`
  is on. The client's query string, cookies, `Authorization` and other headers are
  not forwarded.
- The client receives only the upstream's status, body, `Content-Type`,
  `Cache-Control`, `ETag` and `Last-Modified`, so `304 Not Modified` and the
  upstream's caching work through the gateway. Every response from the route,
  including the `502` the gateway returns when the upstream cannot be reached
  within 10 seconds, carries `X-Content-Type-Options: nosniff`.
- Every other proxied route still requires a gateway token, and the OAuth
  metadata routes are unchanged.

---

## Deploying a new gateway instance

```bash
# Build and push the container image
gcloud builds submit services/mcp_oauth_gateway \
  --tag europe-north1-docker.pkg.dev/MY_PROJECT/mcp-gateway/mcp-oauth-gateway:latest

# Deploy to Cloud Run
gcloud run deploy mcp-gateway-esam-prod \
  --image europe-north1-docker.pkg.dev/MY_PROJECT/mcp-gateway/mcp-oauth-gateway:latest \
  --region europe-north1 \
  --allow-unauthenticated \
  --set-env-vars "GOOGLE_OAUTH_CLIENT_ID=...,TEST_USERS=...,UPSTREAM_MCP_BASE_URL=...,PUBLIC_BASE_URL=..." \
  --set-secrets "GOOGLE_OAUTH_CLIENT_SECRET=google-oauth-secret:latest,GW_JWT_SIGNING_KEY=gw-jwt-key:latest"
```

> `--allow-unauthenticated` is required so ChatGPT can reach the OAuth metadata and token
> endpoints without a Google-signed identity token. The gateway enforces its own auth.

---

## Security notes

- **PKCE S256 is mandatory.** Requests without `code_challenge` / `code_challenge_method=S256`
  are rejected with HTTP 400.
- Authorization codes are single-use and expire after **5 minutes**.
- Gateway JWTs are long-lived (see `ACCESS_TOKEN_TTL_SECONDS`). Because they are stateless,
  they cannot be revoked before expiry — but the `TEST_USERS` allowlist is re-checked on
  **every** proxied request, so removing a user takes effect immediately even for a token
  that has not yet expired.
- **`redirect_uri` is validated in two places.** At `/authorize` it must be on
  `GATEWAY_REDIRECT_URIS` exactly (or match the deprecated `ALLOWED_REDIRECT_ORIGINS`),
  be among a registered client's own redirect URIs, and be a loopback URI only with
  `GATEWAY_ALLOW_LOOPBACK`; it is then kept server-side until `/callback`. At the token
  endpoint it, `client_id` and `resource` must match the original authorization request
  (RFC 6749 §4.1.3, RFC 8707).
- **Google ID tokens are cryptographically verified.** The token returned from Google's token
  endpoint has its signature checked against Google's JWKS and its `aud` / `iss` / `exp`
  claims enforced, and the OIDC `nonce` issued at `/authorize` must be echoed back.
- The `TEST_USERS` allowlist is enforced after successful Google login – a valid Google
  account that is not in the list is redirected back to the client with
  `error=access_denied` and no code.
- The Dynamic Client Registration store (`/register`) and the pending-authorization store
  (`/authorize`) are bounded (size cap + TTL) so the open endpoints cannot exhaust
  memory, and both endpoints are rate-limited per client IP
  (token bucket, with the bucket map itself hard-capped) so it cannot be flooded. The
  client IP is read as the `TRUSTED_PROXY_HOPS`-th entry from the right of
  `X-Forwarded-For` (default 1 for a direct Cloud Run ingress; set 2 behind an external
  load balancer), so client-supplied entries further left are ignored and the key cannot
  be spoofed.
