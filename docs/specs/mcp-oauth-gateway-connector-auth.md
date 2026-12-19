# MCP OAuth gateway: connector authentication for Claude and ChatGPT

**Status:** Spec. Nothing here is implemented yet.
**Date:** 2026-12-19
**Scope:** Open-source core: `services/mcp_oauth_gateway/` and the MCP auth
path in `backend/api_host/`.
**Builds on:** [MCP OAuth gateway](../mcp-oauth-gateway.md),
[ADR 0010](../adr/0010-attachment-content-access-for-agents-and-assistant.md)
(attachment tools need authenticated MCP paths),
[opt-in public attachment read](../design/mcp-attachment-public-read.md),
[MCP server threat model](../governance/threat-models/mcp-server.md).

## Problem

The gateway was built for an older ChatGPT connector flow. Current connector
requirements, checked against the vendors' documentation on 2026-12-19:

| | Claude custom connectors | ChatGPT custom MCP servers |
|---|---|---|
| Auth modes | none, or OAuth | none, OAuth, or mixed (`initialize` and `tools/list` open, per-tool security schemes) |
| Client identification | Client ID Metadata Document (CIMD, recommended), Dynamic Client Registration (DCR), or a client id/secret entered by hand | static client credentials if given, else CIMD or DCR |
| Callback | `https://claude.ai/api/mcp/auth_callback` | shown in the connector settings |
| Discovery | protected resource and authorization server metadata | protected resource metadata at `/.well-known/oauth-protected-resource` or via `WWW-Authenticate` on 401; authorization server metadata |
| Other | no static bearer tokens or custom headers in the web UI | public HTTPS (or the vendor's tunnel); SSE and Streamable HTTP |

The gateway today falls short in five ways:

1. **Metadata.** The protected resource metadata names `/mcp/sse` as the
   resource, not `/mcp`. Neither 401 carries `WWW-Authenticate`. CIMD is not
   advertised, and `refresh_token` is not offered.
2. **Client binding.** `/authorize` ignores `client_id`, so a DCR
   registration's `redirect_uris` constrain nothing. `ALLOWED_REDIRECT_ORIGINS`
   matches on origin, not on the exact URI, and when it is unset the gateway
   accepts any redirect URI.
3. **Tokens.** Access tokens are HS256 JWTs that live 60 days, with no refresh
   and no revocation. Only the per-request allowlist re-check limits them. The
   `aud` claim is the gateway base URL, not the MCP resource, and the RFC 8707
   `resource` parameter is ignored.
4. **Identity providers.** Google is hard-wired, and the allowlist
   (`TEST_USERS`) is a list of exact email addresses.
5. **Identity reaches no one.** The gateway drops the client's
   `Authorization` header and forwards nothing in its place except, optionally,
   its own Cloud Run service identity. Core therefore cannot tell a gateway
   user from an anonymous caller, so a gateway in front does **not** satisfy
   the `create_app` check that refuses `MCP_ATTACHMENT_TOOLS` unless the MCP
   paths are authenticated (`backend/api_host/server.py`). Configuring the
   check away, for example with `AUTH_BEARER_TOKEN` known only to the gateway,
   would authenticate the *gateway* and still give core no user. Every write
   would then carry no actor or the operator's default actor.

## Goals

- G1. One gateway deployment works as a Claude connector and as a ChatGPT
  connector over Streamable HTTP, with legacy SSE kept.
- G2. Standards-based discovery (RFC 9728, RFC 8414) and client
  identification by CIMD, DCR or static client, with redirect URIs matched
  exactly.
- G3. Short-lived access tokens bound to the MCP resource, with refresh
  tokens that rotate and can be revoked.
- G4. Identity providers as pluggable upstreams behind one allowlist.
- G5. Mixed mode: reads open, writes and attachments authenticated, mapped
  onto what each client supports.
- G6. Core learns the end-user identity from the gateway in a way it can
  verify, so the attachment boot check and write actors rest on a real user.

## Non-goals

- Fine-grained authorization. The gateway decides only *who* the user is and
  a coarse scope. Per-node and per-action decisions stay with core's
  authorization hook.
- Running a general identity provider or federating identity across instances.
- Static bearer tokens for connector clients. `GATEWAY_API_KEY` stays for
  scripts only and never satisfies G6 (§6).
- Changing core's REST or browser auth (Basic, session cookie,
  `AUTH_BEARER_TOKEN`).

## 1. Endpoints and metadata

All URLs are relative to `PUBLIC_BASE_URL`, the canonical issuer. The MCP
resource is `${PUBLIC_BASE_URL}/mcp`.

| Endpoint | Purpose |
|---|---|
| `GET /.well-known/oauth-protected-resource/mcp` and `GET /.well-known/oauth-protected-resource` | RFC 9728 metadata: the path-inserted form (§3.1) plus the root form some clients probe. Both return `resource` = the MCP resource, `authorization_servers` = `[issuer]`, `bearer_methods_supported` = `["header"]` and `scopes_supported` (§3). In mixed mode, the open resource (§5) gets its own document. |
| `GET /.well-known/oauth-authorization-server` | RFC 8414 metadata (below). |
| `GET /.well-known/jwks.json` | Public keys for access tokens and core assertions (§3, §6). |
| `GET /authorize` | Authorization code with PKCE S256 only. Requires `client_id`; accepts `resource` (RFC 8707) and `scope`. |
| `GET /callback/{provider}` | Upstream identity provider return. `/callback` stays as an alias for Google. |
| `POST /token` | Grants `authorization_code` and `refresh_token`. |
| `POST /register` | RFC 7591 DCR, only when enabled (§2). |
| `POST /revoke` | RFC 7009, for refresh tokens. |
| `POST\|GET\|DELETE /mcp`, `GET /sse`, `POST /messages` | Proxied MCP, authenticated per §5. |

Authorization server metadata adds the following to today's fields: `jwks_uri`,
`revocation_endpoint`, `grant_types_supported: ["authorization_code",
"refresh_token"]`, `token_endpoint_auth_methods_supported: ["none",
"client_secret_basic", "client_secret_post"]`,
`client_id_metadata_document_supported: true`, and `registration_endpoint` only
while DCR is enabled.

A request without a valid token gets `401` with
`WWW-Authenticate: Bearer resource_metadata="<PRM URL>", scope="<needed>"`. A
token whose scope is too narrow gets `403` with `error="insufficient_scope"`
and the scope it needs (RFC 6750 §3.1).

## 2. Client registration and redirect URIs

The gateway accepts three kinds of client. Each kind must end in a redirect
URI that matches exactly.

- **CIMD (default on).** The `client_id` is an HTTPS URL. On first use the
  gateway fetches the document and checks four things: the document's
  `client_id` equals the URL, `redirect_uris` contains the requested URI,
  `token_endpoint_auth_method` is `none`, and the URL's host is in
  `GATEWAY_CIMD_ALLOWED_HOSTS`. The fetch is limited to HTTPS on port 443,
  refuses private, loopback and link-local addresses (re-checked after DNS
  resolution), follows no redirects, times out after 5 s and accepts at most
  64 KiB. The result is cached for its `Cache-Control` max-age, clamped
  between 5 minutes and 24 hours. `GATEWAY_CIMD_ALLOWED_HOSTS` holds the hosts
  of the vendor documents the operator trusts. Leaving it empty disables CIMD.
  An open list is not supported.
- **DCR (default off for new deployments, on for existing ones during
  rollout).** A registration whose `redirect_uris` are not all on the
  allowlist is refused at registration time, not just at authorize time. Only
  public clients (`none`) are registered. The size cap, TTL and per-IP rate
  limit stay. Registrations move to the shared store (§3) so that every
  instance sees them.
- **Static.** `GATEWAY_STATIC_CLIENTS` is a JSON list of `client_id`,
  `client_secret_sha256` and `redirect_uris`, with the secret supplied from the
  secret provider. Use it for ChatGPT's static credentials, or for a
  client id/secret typed into Claude by hand.

`GATEWAY_REDIRECT_URIS` replaces `ALLOWED_REDIRECT_ORIGINS` with exact URIs,
for example `https://claude.ai/api/mcp/auth_callback` plus the ChatGPT callback
shown in its settings. A client's own redirect URIs must be a subset of this
list. Loopback URIs (RFC 8252, any port) stay allowed only when
`GATEWAY_ALLOW_LOOPBACK=true`, for local tooling. If the list is empty, the
gateway refuses to start. The current fallback to "any redirect URI" is
removed (rollout step R1). `/authorize` resolves `client_id` first and checks
`redirect_uri` against that client. `/token` re-checks `client_id`,
`redirect_uri` and PKCE against the stored code.

## 3. Tokens

| | Access token | Refresh token | Core assertion (§6) |
|---|---|---|---|
| Format | JWT, `typ: at+jwt` (RFC 9068), ES256, `kid` | opaque, 256-bit random, stored as SHA-256 | JWT, `typ: co-gw+jwt`, ES256 |
| Lifetime | 1 h | 30 days absolute, 7 days idle, rotated on every use | 60 s |
| `aud` | the MCP resource (`resource` parameter, defaulting to it; any other value is `invalid_target`) | n/a; bound to `client_id`, `sub` and `resource` | the core instance (`GATEWAY_CORE_AUDIENCE`) |
| Claims | `iss`, `sub`, `email`, `idp`, `scope`, `client_id`, `iat`, `exp`, `jti` | n/a | `iss`, `aud`, `sub`, `email`, `idp`, `scope`, `iat`, `exp`, `jti` |

- `sub` is `<idp>:<provider subject>`, for example `google:1234` or
  `github:5678`. It is never the email alone, so two providers cannot collide
  on one address.
- Scopes are `mcp:read`, `mcp:write` and `mcp:attachments`. An allowlist entry
  may cap the scopes a user can get (§4). The scope granted is the
  intersection of the requested scope and the cap.
- Every MCP request re-checks the allowlist, as today. A refresh that fails
  the allowlist revokes the token family. Reusing an already-rotated refresh
  token revokes the whole family (OAuth 2.1 §4.3.1).
- Signing keys come from the secret provider. `GW_SIGNING_KEYS` holds the
  active key plus up to one retiring key, and JWKS publishes both. HS256
  tokens issued before the change stay accepted only until the cutover date
  set at rollout (R2), after which they get 401 and the client re-authorizes.
- **Shared store.** Refresh tokens, authorization codes, DCR registrations and
  the CIMD cache move behind one small store interface. An in-memory store is
  allowed only with exactly one instance (the gateway refuses to start
  otherwise when `GATEWAY_MAX_INSTANCES` is greater than 1), plus one external
  key-value or SQL backend. The backend choice is an implementation decision
  recorded in the PR.

## 4. Identity providers and allowlist

An upstream identity provider implements:

```
authorization_redirect(state, nonce) -> URL
complete(callback_params, expected_state, expected_nonce) -> VerifiedIdentity
VerifiedIdentity = (idp, subject, email, email_verified)
```

- **Google (OIDC, existing).** ID token signature, `iss`, `aud`, `exp` and
  `nonce` are verified, and `email_verified` is required.
- **GitHub OAuth (new, optional).** Not OIDC. The subject is the numeric user
  id from `GET /user`. The email is taken only from `GET /user/emails` entries
  with `verified: true`, and every verified email is matched against the
  allowlist. GitHub's `state` carries the gateway state; there is no nonce, so
  the state is single-use and expires in 10 minutes.
- **Email magic link (new, optional).** The user types an address. The
  gateway always answers "check your inbox", whether or not the address is
  allowed, so membership cannot be probed. It sends a mail only to allowlisted
  addresses, through a configured mail sender reached via the secret provider.
  The link holds a single-use random token (stored hashed, valid 10 minutes),
  bound to the pending authorization request and to a cookie set in the
  browser that started the request, so a forwarded link cannot complete
  someone else's flow. Sends are rate-limited per address and per IP.

`GATEWAY_IDPS` enables providers, and `/authorize` shows a chooser when more
than one is enabled. The gateway state passed upstream becomes an opaque id of
a server-side pending request, not today's `|`-joined value. That pending
request holds the client, redirect URI, PKCE challenge, resource, scope and
nonce.

`GATEWAY_ALLOWLIST` replaces `TEST_USERS`, which stays readable as a
deprecated alias. Entries are:

- `email:alice@example.org`, an exact match on a verified email, lowercased,
  with no dot or plus folding;
- `domain:example.org`, matching the exact domain of a verified email, never
  its subdomains;
- `sub:github:5678`, a pinned provider subject;

each optionally suffixed `=read` to cap scopes at `mcp:read`. Matching uses
only provider-verified data. An entry the gateway cannot parse is a startup
error.

## 5. Mixed mode

`GATEWAY_MCP_MODE` is one of `oauth` (default), `mixed` or `open`.

- **`oauth`:** every `/mcp` request needs a token. This is the mode for
  Claude: connect `${PUBLIC_BASE_URL}/mcp` as an OAuth connector.
- **`mixed`:** requests without a token are forwarded with no assertion, and
  core treats them as anonymous (§6). Requests with a token are validated, and
  an invalid token is a 401, never a downgrade to anonymous. Tool-level
  enforcement happens in core: write tools and attachment tools refuse
  anonymous callers.
  - **ChatGPT.** One URL. Core's `tools/list` declares per-tool security
    schemes (no-auth or OAuth for read tools; OAuth with `mcp:write` or
    `mcp:attachments` for the rest). A tool call that needs auth and has none
    returns a tool error carrying the auth challenge in the form ChatGPT's
    documentation specifies, which starts account linking. The exact field
    names are resolved from that documentation when this is implemented.
  - **Claude.** A connector is either no-auth or OAuth, so the gateway
    exposes two resources. `/mcp` requires OAuth as in `oauth` mode. `/public/mcp`
    never accepts a token and never forwards an assertion; it has its own PRM
    document, so a client that reads it is not sent to authorize. A user
    connects one of them: the open one for read-only, the OAuth one for
    everything.
- **`open`:** the gateway only proxies. This mode exists for completeness;
  core's own unauthenticated MCP mode is simpler and preferred.

Anonymous callers get attachment reads only under
[`MCP_ATTACHMENT_PUBLIC_READ`](../design/mcp-attachment-public-read.md), with
its limits. Nothing in this spec widens that.

## 6. How core learns and enforces the identity

### Options considered

| Option | Verdict |
|---|---|
| A. Trust the network: core reachable only from the gateway (Cloud Run invoker IAM) | Necessary, not sufficient. It proves the gateway called, but not on whose behalf. |
| B. Gateway sends `AUTH_BEARER_TOKEN` | Rejected. It authenticates the gateway as `instance-token` with no actor, and it would let the boot check pass with no user behind it. |
| C. Gateway sets the actor headers and core sets `TRUST_FRONT_LAYER_ACTOR=true` | Rejected. `backend/DEVELOPMENT.md` limits that flag to an in-process front layer. Over the network, anyone who reaches core directly picks their own actor. |
| D. Forward the client's access token and have core validate it | Viable, but core would then receive users' bearer tokens and need to know about clients, scopes and refresh. An access token whose `aud` is the gateway's resource would also be valid at core. |
| E. **The gateway mints a short-lived signed assertion per request, and core verifies it** | **Chosen.** |

### Design (E)

1. After validating the access token and re-checking the allowlist, the
   gateway signs a core assertion (§3) and sends it in
   `X-CommunityOverview-Gateway-Assertion`. It does not use `Authorization`,
   because that header carries the Cloud Run ID token when
   `UPSTREAM_USE_ID_TOKEN` is on. The gateway always strips any inbound header
   of the same name. An assertion may be cached per `(sub, scope)` for at most
   30 s.
2. Core gains `MCP_GATEWAY_ISSUER`, `MCP_GATEWAY_AUDIENCE` and
   `MCP_GATEWAY_JWKS`. `MCP_GATEWAY_JWKS` is a file path or an HTTPS URL,
   cached with a bounded refresh on an unknown `kid`. When all three are set,
   the auth middleware handles `/mcp` and `/execute_tool` as follows:
   - **Header present.** Core verifies the assertion: alg pinned to ES256,
     `typ`, `iss`, `aud`, `exp` (lifetime at most 120 s, skew at most 30 s)
     and a known `kid`. If it verifies, core sets
     `AUTHENTICATED_ACTOR_SCOPE_KEY = {actor_id: sub, auth_source: "gateway"}`
     and a `user` principal, and passes `scope` and `email` to the
     authorization hook through the request context. If it fails, core
     returns 401. It never falls through to anonymous, Basic or bearer.
   - **Header absent.** In gateway `oauth` mode, core sets
     `MCP_GATEWAY_REQUIRED=true` and returns 401. In `mixed` mode, the request
     is anonymous. Core's other credentials (`AUTH_BEARER_TOKEN`, Basic) keep
     working for non-gateway callers.
   - **Header removed.** The middleware drops the header before the app sees
     it. `ActorHeaderMiddleware` then fills the actor from the verified
     identity, so `TRUST_FRONT_LAYER_ACTOR` stays `false`.
3. **Scope enforcement in core.** Write tools need `mcp:write`. Attachment
   tools need `mcp:attachments` and, for writes, `mcp:write` as well.
   Read tools need `mcp:read` or anonymous access in mixed mode. A missing
   scope is a tool error naming the required scope, never a silent
   downgrade.
4. **Boot check.** `create_app` counts the MCP paths as authenticated when
   `compute_auth_active(config)` holds, *or* when gateway verification is
   configured with `MCP_GATEWAY_REQUIRED=true`. In mixed mode the paths are not
   authenticated, so `MCP_ATTACHMENT_TOOLS` other than `off` stays refused
   unless the public-read rules apply. Per-call tool enforcement still
   requires an authenticated actor for every attachment write. A missing or
   malformed JWKS at boot is a startup error.
5. **Defence in depth.** Deployments keep core closed to the internet with
   invoker IAM (option A) and `UPSTREAM_USE_ID_TOKEN=true`. If core is ever
   exposed by mistake, the assertion check still stops forged identities.

## 7. Threat model

| Threat | Mitigation |
|---|---|
| Access token theft (logs, client compromise) | 1 h lifetime; `aud` bound to the resource; the allowlist re-checked per request; tokens never logged; the client token is not forwarded to core. |
| Refresh token theft | Rotation with reuse detection that revokes the family; stored hashed; bound to `client_id`; `/revoke`; 7-day idle limit. |
| Assertion replay at core | 60 s lifetime; `aud` = one core instance; sent only over TLS to an IAM-protected upstream; never logged. |
| Open redirect / code interception | Exact redirect URIs from the operator list; the client's URIs must be a subset; PKCE S256 mandatory; codes single-use and valid 5 minutes; `redirect_uri` re-checked at `/token`; no "any redirect" fallback. |
| Confused deputy (gateway as client of the identity provider; tokens for another resource) | Server-side pending request bound to `state` and `nonce`; per-provider callback paths; `resource` checked (`invalid_target`); access-token `aud` ≠ assertion `aud`, so neither works in the other's place; core ignores client-supplied actor headers. |
| DCR abuse (flooding, phishing registrations with attacker redirects) | Off by default; redirect URIs limited to the operator list at registration; rate limit, cap and TTL; CIMD restricted to trusted hosts. |
| CIMD SSRF or oversized documents | HTTPS only, no private addresses (checked after DNS resolution), no redirects, size and time limits, bounded cache. |
| Allowlist bypass | Only verified emails match; no dot or plus folding; exact domain only; GitHub unverified emails ignored; `sub` namespaced by provider; magic links mailed only to allowlisted addresses and bound to the initiating browser; allowlist re-checked on refresh and on every request. |
| Mixed-mode downgrade | An invalid token is a 401, not anonymous; `/public/mcp` never forwards an assertion; tool-level scope checks in core. |
| Signing key compromise | Keys come from the secret provider; rotation through `kid` with one retiring key; core pins the issuer and its JWKS source. |

The [MCP server threat model](../governance/threat-models/mcp-server.md) is
updated in the PR that ships §6.

## 8. Rollout

Each step is its own PR against `main`, keeps existing connectors working
unless stated otherwise, and updates [mcp-oauth-gateway.md](../mcp-oauth-gateway.md).

- **R1. Gateway hardening.** Exact `GATEWAY_REDIRECT_URIS`, with
  `ALLOWED_REDIRECT_ORIGINS` read as a deprecated fallback and the "any
  redirect" fallback removed. `client_id` resolved at `/authorize`. PRM at
  `/mcp` in both forms. `WWW-Authenticate` on 401. `resource` parameter.
  Server-side pending state.
- **R2. Tokens.** ES256 plus JWKS, 1 h access tokens, refresh tokens with
  rotation, `/revoke`, the shared store interface with its in-memory guard.
  HS256 acceptance ends at a cutover date the owner sets.
- **R3. CIMD and static clients;** DCR default off for new deployments.
- **R4. Core assertion verification** (§6) and the boot-check change, with
  an ADR recording option E. Gateway emission behind
  `GATEWAY_CORE_ASSERTION=true`.
- **R5. Mixed mode:** gateway modes, `/public/mcp`, per-tool security schemes
  and scope checks in core.
- **R6. Pluggable providers:** extract Google behind the interface, then add
  GitHub and magic link and `GATEWAY_ALLOWLIST`.

## 9. Test plan

Gateway tests extend `test_oauth_flow.py`. Core tests go in the existing
`backend/api_host/tests/` files for the auth middleware and `create_app`.

- **Discovery:** both PRM forms name `/mcp`; AS metadata lists CIMD, refresh
  and JWKS; a 401 carries `resource_metadata`; an insufficient scope gives a
  403 with the needed scope.
- **Clients:** a CIMD document whose `client_id` differs from the URL, or
  whose host is not trusted, or which points to a private address or a
  redirect, is refused. A DCR registration with an unlisted redirect is
  refused. An authorize request whose `redirect_uri` is not among the client's
  is refused. A static client with a wrong secret is refused at `/token`.
- **Tokens:** a wrong `resource` gives `invalid_target`; an access token with
  another `aud` is refused; a reused refresh token revokes its family; a
  refresh after allowlist removal fails; a retiring `kid` still verifies.
- **Providers:** GitHub with only unverified emails is denied; a magic link
  is single-use, expires, and fails from a browser that did not start the
  flow; an unlisted address gets the same response and no mail.
- **Core:** a valid assertion sets the actor to the asserted `sub` with source
  `gateway`; an expired, wrong-`aud`, wrong-alg or unknown-`kid` assertion
  gives 401, not anonymous; client-set actor headers are ignored; with
  `MCP_GATEWAY_REQUIRED=true` and `MCP_ATTACHMENT_TOOLS=read` the app boots,
  and in mixed mode the same setting is refused; a write tool without
  `mcp:write` is refused.
- **Mixed mode:** an anonymous `tools/list` succeeds; an anonymous write
  returns the auth challenge; an invalid token gives 401; `/public/mcp` ignores
  a supplied token.
- **Manual, per release:** connect as a Claude custom connector (CIMD, then
  a client id/secret typed in) and as a ChatGPT connector (static, CIMD,
  mixed), over Streamable HTTP and SSE. Check that a write carries the
  user's actor in the graph audit, and that revoking access via the allowlist
  takes effect on the next call.
