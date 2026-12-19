# ADR 0017 — Core learns the user from a signed gateway assertion

- **Status:** Accepted
- **Date:** 2026-12-19
- **Scope:** Open-source core: `services/mcp_oauth_gateway/` and `backend/api_host/`

## Context

The MCP OAuth gateway authenticates connector users, but before this decision
it forwarded nothing about them: it dropped the client's `Authorization`
header and at most added its own Cloud Run identity. Core therefore could not
tell a gateway user from an anonymous caller, writes carried no actor, and a
gateway in front did not satisfy the boot check that refuses
`MCP_ATTACHMENT_TOOLS` without authenticated MCP paths. The
[connector authentication spec](../specs/mcp-oauth-gateway-connector-auth.md)
§6 weighs five options.

## Decision

Option E: the gateway mints a short-lived signed assertion per request, and
core verifies it.

- After validating the access token and re-checking the allowlist, the gateway
  sends `X-CommunityOverview-Gateway-Assertion`: a JWT with `typ` `co-gw+jwt`,
  ES256, a `kid` from `GW_SIGNING_KEYS`, 60 s lifetime, and `iss`, `aud`
  (`GATEWAY_CORE_AUDIENCE`), `sub` (`<idp>:<subject>`), `email`, `idp`,
  `scope`, `iat`, `exp`, `jti`. It never uses `Authorization`, which may carry
  the Cloud Run ID token, and strips inbound copies. Emission is behind
  `GATEWAY_CORE_ASSERTION=true`; `GATEWAY_API_KEY` requests get none, and the
  two settings together refuse to start.
- Core verifies when `MCP_GATEWAY_ISSUER`, `MCP_GATEWAY_AUDIENCE` and
  `MCP_GATEWAY_JWKS` are all set. The outermost middleware strips the header
  from every request on every deployment. On `/mcp` and `/mcp/*`, a present
  assertion that verifies authenticates as its `sub` with auth source
  `gateway`; one that fails is 401. A missing one is 401 with
  `MCP_GATEWAY_REQUIRED=true`, and otherwise anonymous unless core's own
  credentials apply. Other paths are unchanged.
- `MCP_ATTACHMENT_TOOLS` boots behind a gateway only with
  `MCP_GATEWAY_REQUIRED=true` until core refuses attachment tools to anonymous
  callers per call.
- Core keeps no `jti` replay cache; replay is bounded by the lifetime, the
  single core audience and the IAM-protected transport.

Decision D1 of the spec (anonymous `/mcp` at core with
`MCP_GATEWAY_REQUIRED=false` even where core auth is configured) is
implemented behind the opt-in `MCP_GATEWAY_ANONYMOUS_WITH_CORE_AUTH=true`. The
default is `false` (the 401 such calls get without a gateway) until core refuses
anonymous writes per call on `/mcp`, since D1 grants anonymous callers read
access only.
D2 (no assertion for the API key) is implemented as written.

## Alternatives considered

- **A. Network trust only (invoker IAM).** Proves the gateway called, not for
  whom. Kept as defence in depth.
- **B. Gateway sends `AUTH_BEARER_TOKEN`.** Authenticates the gateway with no
  actor, and would pass the boot check with no user behind it.
- **C. Gateway sets actor headers, core trusts the front layer.** Over the
  network anyone reaching core directly could choose their actor.
- **D. Forward the client's access token.** Core would hold users' bearer
  tokens and need to understand clients, scopes and refresh; a token for the
  gateway's resource would also work at core.

## Consequences

- Writes through the gateway carry the user's `sub` as actor in audit and
  authorization, without `TRUST_FRONT_LAYER_ACTOR`.
- Operators add one key pair to the gateway and three settings to core. Keys
  rotate through `kid`: the gateway publishes an active and a retiring key, and
  core refetches a URL JWKS (at most once a minute) on an unknown `kid`.
- Access tokens issued before identities were namespaced cannot be asserted;
  with assertions on, their holders re-authorize once.
- Scope enforcement per tool and the mixed-mode boot case follow in the spec's
  rollout step R5.
