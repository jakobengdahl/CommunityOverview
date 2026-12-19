# MCP server threat model

This model describes the MCP surface on main. Planned skills are identified
separately below. It covers the host mount and optional OAuth gateway, through
tool execution and responses to the client.

## Assets

- Graph nodes, edges, schema, presentation, attachments and their integrity.
- Visualization sessions, staged changes, annotations and templates.
- Credentials, authenticated identity and graph access decisions.
- Server availability and the integrity of instructions and tool results used
  by a client model.

## Actors

A legitimate MCP client and its user invoke tools. The API host serves the
mount and graph service; an optional OAuth gateway can stand in front of it.
Graph and attachment authors can contribute content later returned to a client.
An adversary may be an unauthenticated requester, a client with limited access,
or an author of malicious content consumed by a model.

## Trust boundaries

1. Client requests cross the network into the host mount, directly or through
   the optional gateway. Gateway authentication and host authentication are
   separate boundaries; the gateway is not automatically present.
2. Request identity and arguments cross from the transport into tool and graph
   authorization, storage and session operations.
3. Graph content, attachments, schema and presentation cross back into the
   client's model context. Data from an author can be mistaken for instructions.
4. A client model's proposed tool calls cross back into operations that can
   change graph or session state. A staged session separates proposed graph
   changes from their eventual merge.
5. The optional ARD discovery manifest at `/.well-known/ard.json` crosses from
   operator configuration to any unauthenticated requester, outside the host's
   authentication and, when its pass-through is enabled, the gateway's.

## Entry points

The `MCPServer` mount supports protocol 2026-07-28 and legacy versions
2025-11-25, 2025-06-18, 2025-03-26 and 2024-11-05. Streamable HTTP uses
`/mcp`; legacy SSE uses `/mcp/sse` and `/mcp/messages`. Negotiation and
compatibility are exercised in
[protocol compatibility tests](../../../backend/api_host/tests/test_mcp_protocol_compatibility.py);
[mount_mcp](../../../backend/api_host/mcp_mount.py) routes the transports.

[register_mcp_tools](../../../backend/service/mcp_tools.py) registers these
families (availability can depend on configuration):

- Reads: graph search, details, related and similar nodes, statistics, merge
  preview, schema and type information, runtime and request context; session
  state, activity, layout, notes, annotations, templates and attachment reads.
- Writes: graph node and edge creation, update, deletion, archive and restore,
  including system-node creation; attachment add and delete; visualization
  session, layout, membership, auto-add agent, annotation and template changes;
  staged-change merge and discard. Some operations affect the shared graph,
  while session operations can change session state or stage graph writes.
- Visualization tools also send graph or viewport content to a session or widget.
  Tool arguments, session identifiers and content returned by these operations
  are inputs across the boundaries above.

When `discovery.mode` in the profile's `discovery_config.json` is `listed` or
`public`, `GET`/`HEAD /.well-known/ard.json` is served without authentication
by [register_discovery_routes](../../../backend/api_host/discovery_routes.py).
It announces the MCP server: its `urn:air` identifier, the MCP URL and the
operator's display name, description, example queries and tags. In `public`
it also lists the built-in skills and the Skill nodes flagged `discoverable`
that an anonymous MCP caller may read: their `skill://` URI, `SKILL.md`
digest, and for Skill nodes the name, `when_to_use` and update time. The
manifest is built at startup and, in `public`, rebuilt after every Skill node
write, whole-graph reload, applied schema change and skills catalogue swap
([follow_discovery_sources](../../../backend/api_host/discovery_routes.py)).
Archiving or deleting a Skill node stops MCP reads of that skill at once;
clearing `discoverable` (which governs the listing only, not MCP reads),
archiving or deleting drops its listing at that rebuild, without a restart.
Tightening narrowing raises no graph event, so its listing goes at the next
rebuild for any of those causes, or at a restart. Rebuilds run on one worker
thread, at most once per second however many changes arrive, never on a
request; a request serves the last build whole. A build that fails leaves the
previous one served and is retried, backing off to once a minute, until one
succeeds, so a revocation pending at a failure still takes effect. With the mode
`off` (the default, also when the file is missing) the route does not exist.
Design: [ARD discovery](../../design/ard-discovery.md).

The model-facing server instructions are built from schema type descriptions,
presentation title and prompt prefix, and language policy at construction by
[build_mcp_instructions](../../../backend/api_host/mcp_mount.py). They guide
search and data management; they are not an authorization policy. Graph content
and attachment text returned to clients can also carry adversarial instructions.

**Planned, not yet on main:** serving skills through the protocol is described
in [ADR 0016, Security and Phasing](../../adr/0016-mcp-2026-07-28-and-skills.md#security).
It calls for filtering skills and related results by node-read access, private
cache scope when access varies, sanitizing known injection patterns and dangerous
HTML, and limits of 512 files and 16 MiB per skill. Digests establish consistency,
not source trust. These are planned controls, not present MCP skill enforcement;
Skill nodes created by existing tools are not the planned protocol capability.

## Threats (STRIDE-style)

- **Spoofing:** a requester impersonates a user or forges actor headers or a
  session credential to invoke tools.
  A discovery manifest claims `urn:air` identifiers in another publisher's
  namespace, or points agents at an MCP URL other than the instance's own.
- **Tampering:** a caller modifies graph or session data, or places instructions
  in graph content, attachments or configuration to influence a client model.
- **Repudiation:** a caller disputes a mutation or uses misleading attribution.
- **Information disclosure:** a caller reads graph content, attachment text or
  session data beyond its authority, or a client model exposes it after prompt
  injection.
  An unauthenticated requester reads the discovery manifest hoping for schema,
  graph or instance details, or for Skill nodes it could not read over MCP, or
  reaches a guarded path through a variant of the manifest path.
- **Denial of service:** large requests, expensive searches, attachment extraction
  or repeated session mutations exhaust resources.
  Unauthenticated manifest requests through the gateway each cost an upstream
  request.
- **Elevation of privilege:** a model follows untrusted content and invokes a
  write tool, or a client bypasses the intended graph access policy.

## Mitigations with code references

- Host authentication is conditional: [compute_auth_active and
  add_auth_middleware](../../../backend/api_host/middleware.py) support configured
  Basic credentials, bearer tokens and signed login sessions, and can guard MCP
  paths. [mint_session_cookie and request_has_valid_session](../../../backend/api_host/session_auth.py)
  sign and validate session cookies. The middleware checks unsafe cookie-authenticated
  requests for same-origin or requested-with signals, and handles Basic browser
  writes separately. `ActorHeaderMiddleware` strips inbound actor headers unless
  explicitly configured to trust a front layer that replaces them.
- When used, the gateway validates bearer tokens in
  [_require_valid_token](../../../services/mcp_oauth_gateway/main.py). OAuth token
  subjects must also pass the user allow-list; a matching static API key is
  accepted before that check. The gateway forwards requests via
  [proxy](../../../services/mcp_oauth_gateway/proxy.py).
  Its registration endpoint has a per-client rate limit in `_check_register_rate`,
  and refuses redirect URIs outside the operator's exact list; `/authorize`
  checks the client's own redirect URIs and keeps the request server-side
  ([_client_redirect_uri_allowed](../../../services/mcp_oauth_gateway/main.py)),
  and access tokens are bound to the MCP resource (`aud`).
- With `GATEWAY_CORE_ASSERTION`, the gateway sends a 60-second ES256 assertion
  of the user ([mint_core_assertion](../../../services/mcp_oauth_gateway/auth.py))
  and drops any client-sent copy. The core removes that header from every
  request in the outermost middleware and, when gateway verification is
  configured, verifies it on `/mcp` and `/mcp/*` before any other credential
  ([gateway_assertion](../../../backend/api_host/gateway_assertion.py),
  [add_auth_middleware](../../../backend/api_host/middleware.py)): alg, `typ`,
  `iss`, `aud`, lifetime and `kid` are pinned, and a failure is 401, never
  anonymous ([ADR 0017](../../adr/0017-gateway-user-assertion.md)).
- [bind_request_authorization_to_asgi_app](../../../backend/api_host/mcp_mount.py)
  carries request authorization into the mounted transports.
  [authorize_graph_access](../../../backend/service/access.py) evaluates the
  configured hook; session tools call it for reads and mutations in
  [register_mcp_tools](../../../backend/service/mcp_tools.py). The
  [default hook](../../../backend/runtime/authorization.py) supports permissive,
  read-only and deny-all modes and denies admin actions. Attachment tools are
  separately gated by configuration and authorization in `register_tool`;
  [create_app](../../../backend/api_host/server.py) refuses enabled attachment
  tools when MCP authentication is inactive.
- [register_mcp_tools](../../../backend/service/mcp_tools.py) uses session-aware
  wrappers for staged writes; `add_nodes`, for example, documents sequence and
  existence checks. Session mutation tools such as `apply_visualization_layout`
  and `add_nodes_to_session` apply operation caps and rate budgets; these are
  tool-specific controls, not a universal MCP request rate limit.
- The MCP SDK dependency in [requirements.txt](../../../backend/requirements.txt)
  supplies the transport body limit, exercised for both transports by
  [test_mcp_integration](../../../backend/api_host/tests/test_mcp_integration.py)
  at 4 MiB. [ReadLimits.from_env, AttachmentReadTools.extracted and
  AttachmentReadTools.search](../../../backend/service/attachment_tools.py) bound
  extraction and search work. `ReadLimits.from_env` caps the decoded attachment
  limit at 3,000,000 bytes (also its default), and `_store_attachment` enforces
  it for content carried in tool arguments.
- The discovery manifest is built at startup, and in `public` rebuilt after
  the changes listed above, by
  [build_server_entry](../../../backend/api_host/discovery_routes.py) from an
  allowlist: the validated discovery configuration and fixed core strings, and,
  in `public` only, the skill entries below; nothing else from the schema,
  presentation, MCP instructions, tools or graph. Its
  text passes [the plain-text and namespace checks](../../../backend/config/discovery_config.py)
  at startup, and the MCP URL and identifier come from `public_base_url` and
  `publisher_domain`, never from the request. Requests serve the cached bytes
  without touching storage: the session-binding middleware passes the path
  through untouched, so a session header neither queries the store nor changes
  the answer. `add_auth_middleware` exempts only `GET`/`HEAD`
  whose undecoded ASGI `raw_path` and decoded path both equal
  `/.well-known/ard.json`, so encoded, case, slash and dot-segment variants stay
  guarded; with the mode `off` there is no exemption. The CORS middleware
  passes that path through without CORS headers, so a preflight to it is not
  answered and a cross-origin page gets no permission to read it.
  Behind the optional gateway the manifest is reachable only when the gateway's
  `ARD_DISCOVERY_PASSTHROUGH` flag is on: [ard_manifest](../../../services/mcp_oauth_gateway/main.py)
  then forwards `GET`/`HEAD` of the exact undecoded path without a gateway
  token, and [proxy_ard_manifest](../../../services/mcp_oauth_gateway/proxy.py)
  sends upstream only the method, path and `If-None-Match` (plus the gateway's
  own ID token when enabled) and relays only the status, body and caching
  headers, always with `nosniff`. Every other gateway route still requires a
  token.
  [check_discovery_mode](../../../backend/config/discovery_config.py) refuses to
  start in `public` unless MCP is open by configuration. The
  [DiscoverySettings](../../../backend/config/discovery_config.py) validators
  require `publisher_domain` to equal the `public_base_url` host, refuse
  `urn:air` tokens outside `urn:air:<publisher_domain>:<slug>:` anywhere in the
  entry text, and [load_discovery_manifest](../../../backend/api_host/discovery_routes.py)
  validates the built manifest against the pinned ARD entry and server card
  schemas; any failure stops startup rather than serving a reduced manifest.
  The gateway bounds each upstream manifest request to 10 seconds.
- Skill entries exist only in `public`, where MCP is already open, so they
  name only what an anonymous MCP client can list itself.
  [build_skill_entries](../../../backend/api_host/discovery_routes.py) takes
  them from the validated skills catalogue, lists a Skill node only when its
  `metadata.discoverable` is the boolean `true` (default `false`, so no
  existing node is listed), and keeps a skill only when
  `SkillsExtension.allowed`, the MCP skill read check ending in the
  provider's `can_read`, allows it in a fresh thread with no request
  identity bound; an error counts as a refusal. Skills of any provider other
  than the two built-in ones and the Skill node provider are never listed.
  Skill node text is the sanitised name and `when_to_use`, refused (never
  cleaned) when it fails the discovery plain-text rules, and
  [checked_core_entries](../../../backend/api_host/discovery_provider.py)
  then applies every check below for provider output to each skill entry,
  dropping a failing entry whole. No `SKILL.md` is served over HTTP: an entry
  points at the `skill://` resource on the MCP endpoint, so the unauthenticated
  surface stays the one manifest path.
- A deployment's `DiscoveryProvider` (`RuntimeExtensions.discovery_provider`)
  is never called in `listed`. In `public`
  [apply_discovery_provider](../../../backend/api_host/discovery_provider.py)
  checks every entry it returns and drops any that fails: the pinned ARD and
  server card schemas, an identifier and `metadata.mcpServer` in the
  instance's own `urn:air` namespace (prefix and publisher matched
  case-insensitively), every mapping key and string at any depth free of
  foreign `urn:air` names, and every URL in them spelled as an absolute URL
  on the `public_base_url` origin or a `skill://` in the build. A string
  under any key the pinned schemas declare as a URI (`url`, `websiteUrl`,
  `src`, `uri`, `governanceUri`, `@context`, `$schema`), at any depth, must be
  such a URL, so a `javascript:`, `data:` or `mailto:` value drops the entry.
  The one exception is a server card's top-level `data.$schema`, which must
  equal the pinned card schema URI and is then exempt; a `$schema` anywhere
  else is held to the rule. Other strings are split on whitespace and each
  token is checked; a string is checked whole only when the authority of its
  leading URL reads differently once TAB, LF and CR are dropped, or holds
  whitespace or a control character. Only an MCP server card may carry the server
  identifier, and the core server entry is restored when no valid provider
  card does. A provider that raises, or whose returned objects raise while
  being read, leaves the core entries. Core does not bound the call: a
  provider that hangs blocks startup, which fails closed, and the provider
  is deployment-owned code.
- Mutation context and attribution flow through graph operations; for example,
  `add_nodes` sets its event origin to MCP in
  [mcp_tools.py](../../../backend/service/mcp_tools.py). This records an origin,
  not proof that a model's choice was intended by its user.

## Residual risk

- Authentication is not automatically active: it depends on credentials and
  configuration, and MCP authentication can be explicitly bypassed. The default
  graph authorization mode is permissive and does not narrow graph visibility.
  A trusted front layer must actually replace actor headers when that trust is
  enabled. The optional gateway does not protect a separately reachable mount. A
  static API key grants gateway access without a user allow-list check.
- Core keeps no replay cache for gateway assertions: a captured one is usable
  against the one core audience until 90 s past its `iat` by core's clock (a
  lifetime capped at 60 s plus 30 s allowed clock skew); since an `iat` up to
  30 s ahead of core's clock is accepted, that is at most 120 s of core time
  after minting. With `MCP_GATEWAY_REQUIRED=false` an assertion-less `/mcp`
  call is anonymous with full tool access on a core without its own auth.
  Where core auth is configured it is 401 unless
  `MCP_GATEWAY_ANONYMOUS_WITH_CORE_AUTH=true`, and then only a call with no
  `Authorization` header is anonymous, limited to read tools (`SAFE_TOOLS`); a
  wrong credential is 401. Invoker IAM in front of core is what keeps direct
  anonymous callers out.
- [mount_mcp](../../../backend/api_host/mcp_mount.py) disables the SDK's DNS
  rebinding protection for the mounted transports. Authentication and network
  placement are separate considerations; the mount itself supplies no host or
  origin allow-list through that SDK control.
- No control here establishes that graph content, attachments, schema descriptions
  or presentation text are safe instructions for a client model. An authorized
  client can still be induced to disclose data or make unwanted writes. The
  server instructions are guidance, not enforcement, and the planned skill
  sanitization does not protect current tool results.
- A `listed` manifest confirms that a protected MCP server exists at the
  configured URL and publishes the operator's entry text; the operator chooses
  that disclosure. The path has no rate limit of its own, though on the host
  each request only returns bytes held in memory; through the gateway each
  request is also an upstream request, and the gateway has no rate limit on
  it either. The gateway cannot see the upstream's discovery mode, so with
  `ARD_DISCOVERY_PASSTHROUGH` on in front of an upstream whose mode is `off` it
  relays that upstream's unauthenticated answer on the path. `publisher_domain`
  is bound only to the configured `public_base_url` host, not to the host that
  actually serves the manifest: nothing checks that the instance runs at that
  origin, owns the domain, or that the operator's entry text is true.
- Tool-specific limits do not provide a general rate limit for every MCP read or
  write, and size limits do not prevent all expensive valid requests. Attribution
  depends on the authenticated context and does not prevent an authorized actor
  from repudiating intent. Planned skill controls remain unimplemented on this
  surface.
