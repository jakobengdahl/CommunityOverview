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

> **Note:** If your Google account is not in the `TEST_USERS` list you will see a
> **403 Forbidden** error after login. Ask an administrator to add your email address.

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
| `ALLOWED_REDIRECT_ORIGINS` | No | Comma-separated `scheme://host[:port]` prefixes the gateway may send authorization codes to, e.g. `https://chatgpt.com,https://claude.ai`. When unset the gateway accepts any `redirect_uri` (legacy behaviour) but logs a warning — **set this in production** to prevent authorization-code interception. Loopback URIs are always allowed. |
| `GATEWAY_API_KEY` | No | Optional static bearer token for non-OAuth clients |
| `TRUSTED_PROXY_HOPS` | No | Trusted reverse-proxy hops in front of `/register` for client-IP extraction from `X-Forwarded-For` (default `1` for direct Cloud Run; set `2` behind an external load balancer) |
| `ARD_DISCOVERY_PASSTHROUGH` | No | `true` serves `GET`/`HEAD /.well-known/ard.json` without a gateway token by forwarding it to the upstream (see [ARD discovery manifest](#ard-discovery-manifest)). Default `false`: the path answers `404` as before. |
| `PORT` | No | TCP port (default `8080`) |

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
- **`redirect_uri` is validated in two places.** At `/authorize` (and re-validated at
  `/callback`) it must be a loopback URI or match `ALLOWED_REDIRECT_ORIGINS` when that is
  configured; at the token endpoint it must additionally match the value from the original
  authorization request (RFC 6749 §4.1.3). Configure `ALLOWED_REDIRECT_ORIGINS` in production
  so the gateway does not hand authorization codes to arbitrary callback URLs.
- **Google ID tokens are cryptographically verified.** The token returned from Google's token
  endpoint has its signature checked against Google's JWKS and its `aud` / `iss` / `exp`
  claims enforced, and the OIDC `nonce` issued at `/authorize` must be echoed back.
- The `TEST_USERS` allowlist is enforced after successful Google login – a valid Google
  account that is not in the list receives HTTP 403.
- The Dynamic Client Registration store (`/register`) is bounded (size cap + TTL) so the
  open endpoint cannot exhaust memory, and `/register` is rate-limited per client IP
  (token bucket, with the bucket map itself hard-capped) so it cannot be flooded. The
  client IP is read as the `TRUSTED_PROXY_HOPS`-th entry from the right of
  `X-Forwarded-For` (default 1 for a direct Cloud Run ingress; set 2 behind an external
  load balancer), so client-supplied entries further left are ignored and the key cannot
  be spoofed.
