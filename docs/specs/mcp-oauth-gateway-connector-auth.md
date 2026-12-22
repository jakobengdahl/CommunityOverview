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
requirements, checked on 2026-12-19 against the Claude connector
authentication guide (C,
<https://claude.com/docs/connectors/building/authentication>) and the OpenAI
Apps SDK authentication guide (O,
<https://developers.openai.com/apps-sdk/build/auth>). Neither page shows a
last-updated date; re-check both before implementing each rollout step.

| | Claude custom connectors (C) | ChatGPT custom MCP servers (O) |
|---|---|---|
| Auth modes | none, OAuth, or static request headers (`authorization`, `x-api-key`, `x-auth-token`) | none, OAuth, or mixed: per-tool `securitySchemes` of type `noauth` and `oauth2` |
| Client identification | CIMD, used only when the AS metadata has `client_id_metadata_document_supported: true` and `none` in `token_endpoint_auth_methods_supported` (the public client authenticates with `none`); when the AS also lists `private_key_jwt`, Claude may instead present a second document whose URL ends in `/confidential_client` and use a signed client assertion. Else DCR; or a client id/secret entered by hand. No `client_credentials` grant. | CIMD preferred over DCR. The document (`https://chatgpt.com/oauth/client.json`, or `https://chatgpt.com/oauth/{callback_id}/client.json` in per-connector mode) lists `token_endpoint_auth_methods_supported: ["none", "private_key_jwt"]` with `private_key_jwt` as its preferred `token_endpoint_auth_method`, RS256, keys at `jwks_uri`; ChatGPT picks from the intersection with the AS's methods, and the AS must reject any method outside it. DCR or a predefined client otherwise. No `client_credentials` grant. |
| Callback | `https://claude.ai/api/mcp/auth_callback` for the hosted apps; for Claude Code, loopback (`http://localhost/callback`, `http://127.0.0.1/callback` in its CIMD) on an ephemeral port the AS must ignore | `https://chatgpt.com/connector_platform_oauth_redirect` when the AS supports RFC 9207 issuer identification (`authorization_response_iss_parameter_supported: true`, `iss` in every authorization response, equal to the metadata `issuer`); otherwise a per-connector `https://chatgpt.com/connector/oauth/{callback_id}` |
| Discovery | `401` with `WWW-Authenticate: Bearer resource_metadata=…`; PRM `resource` equal to the MCP server URL exactly, path included; without a pointer, probes `/.well-known/oauth-protected-resource/<mcp-path>` and then the root form; first `authorization_servers` entry only; RFC 8414 or OIDC metadata with `code_challenge_methods_supported: ["S256"]` | PRM at `/.well-known/oauth-protected-resource` or via `WWW-Authenticate` on `401`; RFC 8414 or OIDC metadata that must list `S256` |
| Tokens | refreshed on a `401` and up to 5 minutes before expiry; refresh tokens rotated for public clients; `invalid_grant` for a dead one | sends `resource` on both the authorization and the token request; the token should carry it as `aud` |
| Auth challenge from a tool | n/a | an error result with `_meta["mcp/www_authenticate"]` holding a `Bearer` challenge with both `error` and `error_description` |

The gateway today falls short in five ways:

1. **Metadata.** The protected resource metadata names `/mcp/sse` as the
   resource, which suits connectors configured with that URL but not ones
   configured with `/mcp`. Neither 401 carries `WWW-Authenticate`. CIMD and
   RFC 9207 issuer identification are not advertised, and `refresh_token` is
   not offered.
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
- Static bearer tokens for connector clients, even though Claude now accepts
  static headers: a shared key names no user. `GATEWAY_API_KEY` stays for
  scripts only, never yields a core assertion and so never satisfies G6
  (§6.6, D2).
- Changing core's REST or browser auth (Basic, session cookie,
  `AUTH_BEARER_TOKEN`).

## 1. Endpoints and metadata

All URLs are relative to `PUBLIC_BASE_URL`, the canonical issuer. The
gateway serves two MCP resources, because Claude requires the PRM `resource`
to equal the URL the connector was configured with:

- `${PUBLIC_BASE_URL}/mcp`, the Streamable HTTP resource and the default for
  new connectors;
- `${PUBLIC_BASE_URL}/mcp/sse`, the legacy SSE resource that today's metadata
  advertises, kept so connectors configured against it keep working (G1).

Both front the same core, so an access token whose `aud` is either resource
is accepted on every authenticated proxied MCP route below. A `resource` parameter outside
this set is `invalid_target`.

| Endpoint | Purpose |
|---|---|
| `GET /.well-known/oauth-protected-resource/mcp`, `GET /.well-known/oauth-protected-resource/mcp/sse` and `GET /.well-known/oauth-protected-resource` | RFC 9728 metadata. Each path-inserted form names its own resource; the root form names `/mcp`. All return `authorization_servers` = `[issuer]`, `bearer_methods_supported` = `["header"]` and `scopes_supported` (§3). |
| `GET /.well-known/oauth-protected-resource/public/mcp` | Mixed mode only (§5): RFC 9728 metadata for the open resource, with `resource` = `${PUBLIC_BASE_URL}/public/mcp` and no `authorization_servers`, `scopes_supported` or `bearer_methods_supported`, so a client that reads it has nowhere to authorize. 404 in the other modes. |
| `GET /.well-known/oauth-authorization-server` | RFC 8414 metadata (below). |
| `GET /.well-known/jwks.json` | Public keys for access tokens and core assertions (§3, §6). |
| `GET /authorize` | Authorization code with PKCE S256 only. Requires `client_id`; accepts `resource` (RFC 8707) and `scope`. |
| `GET /callback/{provider}` | Upstream identity provider return. `/callback` stays as an alias for Google. |
| `POST /token` | Grants `authorization_code` and `refresh_token`. |
| `POST /register` | RFC 7591 DCR, only when enabled (§2). |
| `POST /revoke` | RFC 7009, for refresh tokens. |
| `POST\|GET\|DELETE /mcp` | Proxied MCP, Streamable HTTP, authenticated per §5. Its 401 points to the `/mcp` PRM document. |
| `GET\|POST /mcp/sse`, `GET /mcp/sse/`, `POST /mcp/sse/messages[/]`, `POST /mcp/messages/`, `GET /sse`, `POST /messages`, `POST /messages/` | Proxied MCP, legacy SSE, each to a fixed upstream path, authenticated per §5. Their 401 points to the `/mcp/sse` PRM document. |
| `POST\|GET\|DELETE /public/mcp` | Mixed mode only (§5): proxied MCP, Streamable HTTP, to the same core `/mcp/` upstream, always anonymous. The gateway drops any inbound `Authorization` and never forwards an assertion, so it never answers 401. 404 in the other modes. `/public/mcp` is not a token resource: a `resource` naming it is `invalid_target`. |

Authorization server metadata adds the following to today's fields: `jwks_uri`,
`revocation_endpoint`, `grant_types_supported: ["authorization_code",
"refresh_token"]`, `token_endpoint_auth_methods_supported: ["none",
"private_key_jwt", "client_secret_basic", "client_secret_post"]`,
`token_endpoint_auth_signing_alg_values_supported: ["ES256", "RS256"]`
(for `private_key_jwt`, §2),
`client_id_metadata_document_supported: true`,
`authorization_response_iss_parameter_supported: true` (RFC 9207; `/authorize`
then returns `iss`, equal to `issuer`, in every success and error redirect, so
ChatGPT uses its stable callback), and `registration_endpoint` only while DCR
is enabled. `code_challenge_methods_supported: ["S256"]` stays.

A request without a valid token gets `401` with
`WWW-Authenticate: Bearer resource_metadata="<PRM URL>", scope="<needed>"`. A
token whose scope is too narrow gets `403` with `error="insufficient_scope"`
and the scope it needs (RFC 6750 §3.1).

## 2. Client registration and redirect URIs

The gateway accepts three kinds of client. Each kind must end in a redirect
URI that matches exactly.

- **CIMD (default on).** The `client_id` is an HTTPS URL. On first use the
  gateway fetches the document and checks four things: the document's
  `client_id` equals the URL, `redirect_uris` contains the requested URI
  (ignoring the port for `localhost` and `127.0.0.1` loopback URIs), the
  document's methods (`token_endpoint_auth_methods_supported`, else the
  singular `token_endpoint_auth_method`) intersect `{none, private_key_jwt}`,
  and the URL's host is in `GATEWAY_CIMD_ALLOWED_HOSTS`. At `/token` the
  method the client actually uses must lie in that intersection. Both
  vendors are covered: Claude's public document and ChatGPT's both allow
  `none`, while ChatGPT prefers and Claude's `/confidential_client` document
  uses `private_key_jwt` (requirements table). The fetch
  is limited to HTTPS on port 443, refuses private, loopback and link-local addresses (re-checked after DNS
  resolution), follows no redirects, times out after 5 s and accepts at most
  64 KiB. The result is cached for its `Cache-Control` max-age, clamped
  between 5 minutes and 24 hours. `GATEWAY_CIMD_ALLOWED_HOSTS` holds the hosts
  of the vendor documents the operator trusts. Leaving it empty disables CIMD.
  An open list is not supported.
  A `private_key_jwt` client authenticates at `/token` with an RFC 7523
  `client_assertion`: a JWT signed with ES256 or RS256 by a key from the
  document's `jwks` or `jwks_uri` (the URI fetched under the same host
  allowlist and fetch limits, and cached like the document), with `iss` and
  `sub` equal to the `client_id`, `aud` equal to the token endpoint or the
  issuer, `exp` at most 5 minutes ahead, and a `jti` used only once (kept in
  the shared store, §3, until `exp`). A failing assertion, or a method
  outside the document's intersection, is `invalid_client`.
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
for example `https://claude.ai/api/mcp/auth_callback` and
`https://chatgpt.com/connector_platform_oauth_redirect` (the stable ChatGPT
callback, which applies because the gateway supports RFC 9207, §1). A
ChatGPT connector with a per-connector callback can be allowed by its exact URI
or by the opt-in `https://chatgpt.com/connector/oauth/{id}` entry. That pattern
accepts only a 6–64 character ASCII alphanumeric, underscore or hyphen ID, with
no encoding, query, fragment, extra path, userinfo or port. A client's own redirect URIs must be allowed by this list. Loopback URIs (RFC 8252, matched against a listed loopback entry with
the port ignored) stay allowed only when `GATEWAY_ALLOW_LOOPBACK=true`, for Claude Code and local tooling. If the list is empty, the
gateway refuses to start. The current fallback to "any redirect URI" is
removed (rollout step R1). `/authorize` resolves `client_id` first and checks
`redirect_uri` against that client. `/token` re-checks `client_id`,
`redirect_uri` and PKCE against the stored code.

## 3. Tokens

| | Access token | Refresh token | Core assertion (§6) |
|---|---|---|---|
| Format | JWT, `typ: at+jwt` (RFC 9068), ES256, `kid` | opaque, 256-bit random, stored as SHA-256 | JWT, `typ: co-gw+jwt`, ES256 |
| Lifetime | 1 h | 30 days absolute, 7 days idle, rotated on every use | 60 s |
| `aud` | the MCP resource named by the `resource` parameter, `/mcp` when it is absent (§1; any value outside the two resources is `invalid_target`) | n/a; bound to `client_id`, `sub` and `resource` | the core instance (`GATEWAY_CORE_AUDIENCE`) |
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
    returns an error result (`isError: true`) whose
    `_meta["mcp/www_authenticate"]` holds `Bearer resource_metadata="<PRM
    URL>", error="insufficient_scope", error_description="…"`, which starts
    account linking; ChatGPT shows no linking UI without both `error` and
    `error_description`.
  - **Claude.** A connector is either no-auth or OAuth, so the gateway
    exposes two resources. `/mcp` requires OAuth as in `oauth` mode. `/public/mcp`
    never accepts a token and never forwards an assertion; it has its own PRM
    document, so a client that reads it is not sent to authorize. A user
    connects one of them: the open one for read-only, the OAuth one for
    everything.
- **`open`:** the gateway only proxies. This mode exists for completeness;
  core's own unauthenticated MCP mode is simpler and preferred.

Anonymous callers never get attachment tools in `mixed` mode: core refuses
[`MCP_ATTACHMENT_PUBLIC_READ`](../design/mcp-attachment-public-read.md) at
boot whenever gateway verification is configured (§6.5), so public read stays
defined only for deployments whose MCP paths are unauthenticated. Nothing in
this spec widens it.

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

1. **Emission.** After validating the access token and re-checking the
   allowlist, the gateway signs a core assertion (§3) and sends it in
   `X-CommunityOverview-Gateway-Assertion`. It does not use `Authorization`,
   because that header carries the Cloud Run ID token when
   `UPSTREAM_USE_ID_TOKEN` is on. The gateway always strips any inbound header
   of the same name. An assertion may be cached per `(sub, scope)` for at most
   30 s, so several requests can carry the same assertion and its `jti`.
2. **Core settings.** Core gains `MCP_GATEWAY_ISSUER`, `MCP_GATEWAY_AUDIENCE`
   and `MCP_GATEWAY_JWKS`; gateway verification is *configured* when all three
   are set, and setting only some of them is a startup error.
   `MCP_GATEWAY_JWKS` is a file path or an HTTPS URL, cached with a bounded
   refresh on an unknown `kid`. `MCP_GATEWAY_REQUIRED` (`true` or `false`,
   default `false`, any other value a startup error) is an operator setting on
   core that must match the gateway mode: `true` for gateway `oauth` mode,
   `false` for `mixed`. Core cannot observe the gateway's mode, so the operator
   states it. `MCP_GATEWAY_REQUIRED=true` without verification configured, or
   together with `MCP_AUTH_ENABLED=false`, is a startup error.
3. **Middleware.** `add_auth_middleware` today installs nothing unless
   `compute_auth_active(config)` holds (`backend/api_host/middleware.py`). Two
   changes make the assertion safe on every deployment:
   - **Strip always.** A middleware installed unconditionally, outermost,
     removes `X-CommunityOverview-Gateway-Assertion` from every request after
     reading it, whether or not verification is configured. Without
     verification the header is dropped unread, so nothing downstream can
     ever trust an unverified copy.
   - **Verify when configured.** The auth middleware is installed when
     `compute_auth_active(config)` holds *or* gateway verification is
     configured. A gateway-only deployment (no Basic, no bearer token) thus
     still verifies. The rules below apply only to `/mcp` and `/mcp/*`, the
     only core paths the gateway proxies to (every gateway MCP route,
     legacy SSE included, maps onto them). Every other path, `/execute_tool`
     included, keeps today's handling: the full chain when
     `compute_auth_active(config)` holds, and no auth check at all when it
     does not, so installing the middleware for the gateway changes nothing
     there. (`/execute_tool` without core auth already serves only
     `SAFE_TOOLS`, `backend/api_host/tool_routes.py`, so it is no way round
     the attachment rules.) On `/mcp` and `/mcp/*`, ahead of the
     `MCP_AUTH_ENABLED=false` bypass and the other credentials:
     - **Header present.** Core verifies the assertion: alg pinned to ES256,
       `typ`, `iss`, `aud`, `exp` (lifetime at most 120 s, skew at most 30 s)
       and a known `kid`. If it verifies, core sets
       `AUTHENTICATED_ACTOR_SCOPE_KEY = {actor_id: sub, auth_source:
       "gateway"}` and a `user` principal, and passes `scope` and `email` to
       the authorization hook through the request context. If it fails, core
       returns 401. It never falls through to anonymous, Basic or bearer.
     - **Header absent, `MCP_GATEWAY_REQUIRED=true`.** 401. No other
       credential is accepted on these paths.
     - **Header absent, `MCP_GATEWAY_REQUIRED=false`** (gateway `mixed`).
       Core's own Basic or `AUTH_BEARER_TOKEN` credentials, where configured
       and valid, authenticate as today. Otherwise the request continues as
       anonymous, with no principal and no actor: no `Authorization` header,
       an unconfigured scheme, or a value that is no valid core credential,
       such as the Cloud Run ID token the gateway sends with
       `UPSTREAM_USE_ID_TOKEN` (the 401s for missing or non-matching
       credentials in today's middleware do not apply here). An anonymous
       caller gains nothing a missing header would not give it, since these
       paths admit anonymous callers anyway; this rule, not the
       `MCP_AUTH_ENABLED=false` bypass, is what admits them, which is why
       mixed mode requires `MCP_AUTH_ENABLED` not to be `false` (§6.5).

   `ActorHeaderMiddleware` fills the actor from the verified identity, so
   `TRUST_FRONT_LAYER_ACTOR` stays `false`.
4. **Scope enforcement in core.** Write tools need `mcp:write`. Attachment
   tools need `mcp:attachments` and, for writes, `mcp:write` as well. Read
   tools need `mcp:read` or anonymous access in mixed mode. Scopes apply to
   gateway identities; a caller authenticated by core's own Basic or bearer
   credentials keeps today's behaviour. A missing scope is a tool error naming
   the required scope, never a silent downgrade.
5. **Boot check.** `create_app` keeps today's refusal of
   `MCP_ATTACHMENT_TOOLS` other than `off` and accepts the setting in exactly
   these cases:
   - **Core auth.** `compute_auth_active(config)` holds and
     `config.mcp_auth_enabled is not False`, as today.
   - **Gateway required.** Gateway verification is configured and
     `MCP_GATEWAY_REQUIRED=true`. `MCP_AUTH_ENABLED=false` cannot apply, since
     that combination fails at boot (§6.2).
   - **Gateway mixed.** Gateway verification is configured,
     `MCP_GATEWAY_REQUIRED=false`, `MCP_AUTH_ENABLED` is not `false`, and
     `MCP_ATTACHMENT_PUBLIC_READ` is `false`. The MCP paths admit anonymous
     callers here through the header-absent rule of §6.3, with or without
     core auth, so every attachment tool call, read or write, is refused
     per call unless the caller carries a verified gateway identity with the
     scopes from §6.4 or core's own credentials; an anonymous call gets the
     auth challenge (§5). This is the case that gives G5 its authenticated
     attachment tools. `MCP_ATTACHMENT_PUBLIC_READ=true` with gateway
     verification configured is a startup error, so public read and gateway
     identities never share a deployment.

   `MCP_AUTH_ENABLED=false` therefore never counts as authenticated, with or
   without a gateway. A missing or malformed JWKS at boot is a startup error.
6. **Static API key.** A request authenticated by `GATEWAY_API_KEY` (today
   `sub: "static-api-key"`) never gets an assertion: the gateway forwards it
   with none, so core sees no user. With `MCP_GATEWAY_REQUIRED=true` core
   would answer every such request 401, so the gateway refuses to start with
   `GATEWAY_API_KEY` set while `GATEWAY_CORE_ASSERTION=true` and
   `GATEWAY_MCP_MODE=oauth`. In `mixed` mode an API-key request is anonymous
   at core, exactly like a request with no token.
7. **Replay.** Core does not check `jti` and keeps no replay cache: the 30 s
   assertion cache (§6.1) means a repeated `jti` is normal. Replay is bounded
   by the 60 s lifetime, the single-instance `aud` and the transport (§6.8).
   `jti` serves log correlation only.
8. **Defence in depth.** Deployments keep core closed to the internet with
   invoker IAM (option A) and `UPSTREAM_USE_ID_TOKEN=true`. If core is ever
   exposed by mistake, the assertion check still stops forged identities.

## 7. Threat model

| Threat | Mitigation |
|---|---|
| Access token theft (logs, client compromise) | 1 h lifetime; `aud` bound to the resource; the allowlist re-checked per request; tokens never logged; the client token is not forwarded to core. |
| Refresh token theft | Rotation with reuse detection that revokes the family; stored hashed; bound to `client_id`; `/revoke`; 7-day idle limit. |
| Assertion replay at core | Core performs no `jti` check (assertions are cached and reused for up to 30 s, §6.7); replay is bounded by the 60 s lifetime, `aud` = one core instance, TLS to an IAM-protected upstream, and never logging the header. A captured assertion is usable for at most its remaining lifetime. |
| Forged or leftover assertion header reaching core | The gateway strips inbound copies; core strips the header on every request, verified or not, and installs verification whenever it is configured, independent of Basic or bearer auth (§6.3). |
| Static API key used as a user identity | `GATEWAY_API_KEY` requests never get an assertion; refused at gateway start in `oauth` mode with assertions on, anonymous at core in `mixed` mode (§6.6). |
| Open redirect / code interception | Exact redirect URIs from the operator list; the client's URIs must be a subset; PKCE S256 mandatory; codes single-use and valid 5 minutes; `redirect_uri` re-checked at `/token`; no "any redirect" fallback. |
| Confused deputy (gateway as client of the identity provider; tokens for another resource) | Server-side pending request bound to `state` and `nonce`; per-provider callback paths; `resource` checked (`invalid_target`); access-token `aud` ≠ assertion `aud`, so neither works in the other's place; core ignores client-supplied actor headers. |
| DCR abuse (flooding, phishing registrations with attacker redirects) | Off by default; redirect URIs limited to the operator list at registration; rate limit, cap and TTL; CIMD restricted to trusted hosts. |
| CIMD SSRF or oversized documents | HTTPS only, no private addresses (checked after DNS resolution), no redirects, size and time limits, bounded cache; the same rules for a `private_key_jwt` client's `jwks_uri`. |
| Client assertion replay or forgery (`private_key_jwt`) | Keys only from the trusted CIMD document; `iss`, `sub` and `aud` pinned; at most 5 minutes' lifetime; single-use `jti` in the shared store (§2). |
| Allowlist bypass | Only verified emails match; no dot or plus folding; exact domain only; GitHub unverified emails ignored; `sub` namespaced by provider; magic links mailed only to allowlisted addresses and bound to the initiating browser; allowlist re-checked on refresh and on every request. |
| Mixed-mode downgrade | An invalid token is a 401, not anonymous; at core, an assertion-less request is anonymous only on `/mcp` and `/mcp/*` with `MCP_GATEWAY_REQUIRED=false`, and other paths keep today's checks (§6.3); `/public/mcp` never forwards an assertion; tool-level scope checks in core; attachment tools refuse anonymous callers per call, and public read cannot be combined with gateway verification (§6.5); direct anonymous reach to core's `/mcp` rests on invoker IAM (D1). |
| Misconfigured auth flags | `MCP_AUTH_ENABLED=false` never counts as authenticated; `MCP_GATEWAY_REQUIRED=true` with it, or without verification configured, fails at boot (§6.2, §6.5). |
| Signing key compromise | Keys come from the secret provider; rotation through `kid` with one retiring key; core pins the issuer and its JWKS source. |

The [MCP server threat model](../governance/threat-models/mcp-server.md) is
updated in the PR that ships §6.

## 8. Rollout

Each step is its own PR against `main`, keeps existing connectors working
unless stated otherwise, and updates [mcp-oauth-gateway.md](../mcp-oauth-gateway.md).

- **R1. Gateway hardening.** Exact `GATEWAY_REDIRECT_URIS`, with
  `ALLOWED_REDIRECT_ORIGINS` read as a deprecated fallback and the "any
  redirect" fallback removed. `client_id` resolved at `/authorize`. PRM for
  `/mcp` and `/mcp/sse` (§1), with the legacy SSE routes unchanged.
  `WWW-Authenticate` on 401. `resource` parameter. RFC 9207 `iss`.
  Server-side pending state.
- **R2. Tokens.** ES256 plus JWKS, 1 h access tokens, refresh tokens with
  rotation, `/revoke`, the shared store interface with its in-memory guard.
  HS256 acceptance ends at a cutover date the owner sets.
- **R3. CIMD (`none` and `private_key_jwt`) and static clients;** DCR
  default off for new deployments.
- **R4. Core assertion verification** (§6) and the boot-check change, with
  an ADR recording option E. Gateway emission behind
  `GATEWAY_CORE_ASSERTION=true`.
- **R5. Mixed mode:** gateway modes, `/public/mcp` and its PRM document,
  per-tool security schemes and scope checks in core.
- **R6. Pluggable providers:** extract Google behind the interface, then add
  GitHub and magic link and `GATEWAY_ALLOWLIST`.

## 9. Decisions needed

Open design choices for the owner. The spec as written assumes the first
option in each; the step named blocks on the answer.

- **D1. Anonymous `/mcp` at core in mixed mode (R4/R5).** With
  `MCP_GATEWAY_REQUIRED=false`, an assertion-less `/mcp` call is anonymous
  even when core's own Basic or bearer auth is configured (§6.3), so anyone
  who reaches core directly gets the same read access as the gateway's open
  path; only invoker IAM (§6.8) keeps them out. Alternative: on a deployment
  with core auth active, admit assertion-less calls only with a valid core
  credential, which makes gateway mixed mode require a gateway-only
  deployment (no core auth).
- **D2. `GATEWAY_API_KEY` with assertions on (R4).** As written the key
  never yields an assertion and the gateway refuses to start with it in
  `oauth` mode (§6.6), so scripts lose MCP access there. Alternative: mint
  an assertion for a fixed service subject (for example
  `gateway:api-key`, scope capped by config). That still names no user, so
  its writes would carry a service actor, against G6's intent.
- **D3. `private_key_jwt` for CIMD in R3.** As written R3 ships both `none`
  and `private_key_jwt`: ChatGPT prefers the latter, and listing it makes
  Claude switch to its confidential document. Alternative: advertise only
  `none` in R3 (both vendors accept it, and §2's assertion checks and `jti`
  store are deferred), adding `private_key_jwt` later.
- **D4. HS256 cutover date (R2)** and whether DCR stays on for existing
  deployments after R3.

## 10. Test plan

Gateway tests extend `test_oauth_flow.py`. Core tests go in the existing
`backend/api_host/tests/` files for the auth middleware and `create_app`.

- **Discovery:** the `/mcp` and root PRM documents name `/mcp`, the `/mcp/sse`
  document names `/mcp/sse`; a 401 on `/mcp` and on each legacy SSE route
  points to its own document; a token for either resource works on both route
  families; AS metadata lists CIMD, refresh, JWKS and RFC 9207 support, and
  every authorization redirect, including errors, carries `iss`; an
  insufficient scope gives a 403 with the needed scope.
- **Clients:** a CIMD document whose `client_id` differs from the URL, or
  whose host is not trusted, or which points to a private address or a
  redirect, is refused. A DCR registration with an unlisted redirect is
  refused. An authorize request whose `redirect_uri` is not among the client's
  is refused. A static client with a wrong secret is refused at `/token`. A
  `private_key_jwt` CIMD client gets a token with a valid client assertion
  and `invalid_client` with a reused `jti`, a wrong `aud` or a key not in its
  document; a client whose document lists only `private_key_jwt` gets
  `invalid_client` without an assertion, and one listing both may use
  either; a loopback redirect matches on any port.
- **Tokens:** a wrong `resource` gives `invalid_target`; an access token with
  another `aud` is refused; a reused refresh token revokes its family; a
  refresh after allowlist removal fails; a retiring `kid` still verifies.
- **Providers:** GitHub with only unverified emails is denied; a magic link
  is single-use, expires, and fails from a browser that did not start the
  flow; an unlisted address gets the same response and no mail.
- **Core:** a valid assertion sets the actor to the asserted `sub` with source
  `gateway`; an expired, wrong-`aud`, wrong-alg or unknown-`kid` assertion
  gives 401, not anonymous; client-set actor headers are ignored; on a
  deployment with gateway verification and no Basic or bearer auth the
  assertion is still verified while non-MCP routes stay as open as without
  the gateway, and with no verification configured the header
  never reaches the app; with `MCP_GATEWAY_REQUIRED=true` an assertion-less
  `/mcp` call is 401 while `/execute_tool` with core credentials still
  works; with `MCP_GATEWAY_REQUIRED=false` an assertion-less `/mcp` call with
  no `Authorization`, or with a bearer that is no core credential, is
  anonymous, with and without core auth; with `MCP_GATEWAY_REQUIRED=true` and
  `MCP_ATTACHMENT_TOOLS=read` the app boots; `MCP_ATTACHMENT_TOOLS=read` with
  `MCP_AUTH_ENABLED=false` is refused with or without a gateway; in mixed mode
  `MCP_ATTACHMENT_TOOLS=read_write` boots, an anonymous attachment call is
  refused and a gateway caller with the scopes succeeds; mixed mode plus
  `MCP_ATTACHMENT_PUBLIC_READ=true` is refused at boot; a write tool without
  `mcp:write` is refused.
- **API key:** a `GATEWAY_API_KEY` request is forwarded without an assertion;
  the gateway refuses to start with the key in `oauth` mode with assertions
  on.
- **Mixed mode:** an anonymous `tools/list` succeeds; an anonymous write
  returns the auth challenge; an invalid token gives 401; `/public/mcp` ignores
  a supplied token and forwards no assertion; its PRM document names
  `/public/mcp` and no authorization server; `/public/mcp` and its document
  are 404 outside `mixed` mode.
- **Manual, per release:** connect as a Claude custom connector (CIMD, then
  a client id/secret typed in, then Claude Code over loopback) and as a
  ChatGPT connector (static, CIMD with `private_key_jwt`, mixed), over
  Streamable HTTP and SSE. Check that a write carries the
  user's actor in the graph audit, and that revoking access via the allowlist
  takes effect on the next call.
