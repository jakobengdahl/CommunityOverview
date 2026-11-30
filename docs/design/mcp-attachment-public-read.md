# Opt-in public read of attachments over MCP

**Status:** Design (security spec). Nothing here is implemented yet.
**Date:** 2026-11-30
**Scope:** Open-source core only.
**Builds on:** [ADR 0008](../adr/0008-node-attachment-storage.md) (the store),
[ADR 0010](../adr/0010-attachment-content-access-for-agents-and-assistant.md)
(attachment tools, permission model, limits, audit), the dedicated
default-deny attachment permission (#1087), and the
[MCP server threat model](../governance/threat-models/mcp-server.md).

## Problem

Some deployments run their MCP endpoint without authentication, because the
assistant platform they connect from supports only OAuth or no
authentication at all, and the deployment runs neither the OAuth gateway nor
host credentials on the MCP paths. Such a deployment can already search the
graph over MCP, but it cannot read attachment content: ADR 0010 §2 makes boot
refuse `MCP_ATTACHMENT_TOOLS` other than `off` unless the MCP paths are
authenticated (`create_app` in `backend/api_host/server.py`). Users of these
deployments ask questions whose answers sit in attached documents.

This spec defines a narrow, opt-in exception: **anonymous MCP clients may read
attachment text, under hard limits, when the operator explicitly says so.**
Writes are never opened.

The direction was approved by the owner on 2026-11-29: an opt-in setting
`MCP_ATTACHMENT_PUBLIC_READ`, off by default, effective only together with
`MCP_ATTACHMENT_TOOLS=read`, with size and rate limits, and with every write
still requiring MCP authentication.

## Summary

| Item | Rule |
|---|---|
| Setting | `MCP_ATTACHMENT_PUBLIC_READ`, `true` or `false`, default `false` |
| Effective when | `true`, `MCP_ATTACHMENT_TOOLS=read`, `ATTACHMENT_CONTENT_ACCESS` is `read` or `read_write`, the MCP paths are unauthenticated, and an attachment store is configured |
| Tools exposed | `list_node_attachments`, `read_node_attachment` only |
| Not exposed | `search_node_attachments`, `add_node_attachment`, `delete_node_attachment`, Skill node attachment files as MCP resources |
| Readable | attachments of visible nodes whose type is in `MCP_ATTACHMENT_PUBLIC_NODE_TYPES` (required, no default), after the authorization hook allows |
| Size | files over 5 MiB are not served; at most 20,000 characters per call |
| Rate | 20 calls/min per client, 120 calls/min per process, 4,000,000 characters/hour per process |
| Logs | ADR 0010 §6 audit record with a null actor and `access: "public"`; never content, file names, IP addresses or headers |
| Conflicts | refused at boot, except an `off` content ceiling, which leaves public read inert so the ADR 0010 kill switch keeps working |

## 1. Settings

All settings are read in `AppConfig` (`backend/api_host/config.py`) and
validated at boot. A value of `0` or less, or a value that cannot be parsed,
is refused at boot; nothing is read as "unlimited" and nothing falls back to
a permissive value (ADR 0010 §3).

Every public setting that is set is validated at boot **whether or not
public read is on**: an unparseable or out-of-bounds limit, or an unknown or
system type in `MCP_ATTACHMENT_PUBLIC_NODE_TYPES`, fails startup even with
`MCP_ATTACHMENT_PUBLIC_READ` unset or `false` (§2, row 1). A value that is
set is meant for something, and a broken one left dormant would otherwise
surface only on the deploy that turns the flag on. Only the requirement that
`MCP_ATTACHMENT_PUBLIC_NODE_TYPES` be set and non-empty depends on the flag.
A deployment that sets none of these settings sees no change.

| Setting | Default | Meaning and reason for the default |
|---|---|---|
| `MCP_ATTACHMENT_PUBLIC_READ` | `false` | The opt-in. Only `true` or `false`, case-insensitive; any other value (`1`, `yes`, an empty string) is refused at boot. This is deliberately stricter than `MCP_AUTH_ENABLED`, which reads anything but `true` as `false`: a typo in a setting that widens access must not be silently read either way. |
| `MCP_ATTACHMENT_PUBLIC_NODE_TYPES` | none (required) | Comma-separated node types whose attachments anonymous clients may read. Required and non-empty when public read is on. Each name must be a node type in the active schema; a type in `SYSTEM_NODE_TYPES` (`backend/config/config_loader.py`) is refused. The operator names what becomes public instead of publishing every attachment on the instance. |
| `MCP_ATTACHMENT_PUBLIC_MAX_FILE_BYTES` | `5242880` (5 MiB) | A file whose stored `size` exceeds it is not served. Must not exceed `ATTACHMENT_MAX_FILE_BYTES`. Reason: extraction cost grows with file size and an anonymous caller chooses which file to extract. Policy documents, reports and guidance texts are typically well under 5 MiB; files near the 25 MiB store limit are mostly scanned or image-heavy PDFs, which have no text layer and would return `no_text_layer` after the full extraction cost anyway. |
| `MCP_ATTACHMENT_PUBLIC_READ_MAX_CHARS` | `20000` | Upper bound for `max_chars` of an anonymous `read_node_attachment`. Must not exceed `ATTACHMENT_READ_MAX_CHARS`. Reason: equals ADR 0010's `ATTACHMENT_READ_DEFAULT_CHARS`, about 5,000 tokens, which fits a hosted assistant's tool-result budget and answers one question, while halving the text one call can carry compared with the authenticated cap of 50,000. Longer files are read with `offset`, which the rate limit then paces. |
| `MCP_ATTACHMENT_PUBLIC_RATE_PER_CLIENT` | `20` | Calls per minute per client key (§4), as a token bucket of capacity 20 refilling at 20 per minute. Reason: answering one question takes one `list_node_attachments` and one to five `read_node_attachment` windows; 20 covers a burst of three questions and a sustained conversation, while holding a single source to 400,000 characters a minute. |
| `MCP_ATTACHMENT_PUBLIC_RATE_GLOBAL` | `120` | Calls per minute across all anonymous clients of one server process, as a bucket of capacity 120 refilling at 120 per minute. Reason: hosted assistant platforms call from a small pool of egress addresses, so the per-client limit may in effect be per-platform; the global bucket is the bound that holds whatever the addresses look like. 120 is six clients at their full per-client rate. |
| `MCP_ATTACHMENT_PUBLIC_CHARS_PER_HOUR` | `4000000` | Extracted characters returned to anonymous clients per process per rolling hour. Reason: bounds bulk export by volume rather than call count. At 20,000 characters per read it allows 200 full windows an hour, roughly 60 to 70 answered questions, which is ample for a pilot and makes scraping a large corpus take days rather than minutes. |

Two values are fixed constants, not settings:

- `PUBLIC_EXTRACT_SLOTS = 1`: anonymous calls may hold at most one of the
  process's `ATTACHMENT_EXTRACT_CONCURRENCY` extraction slots (§3), so the
  assistant and Agents keep the rest.
- `PUBLIC_EXTRACT_WAIT_SECONDS = 5`: how long an anonymous read waits for
  that slot before answering `busy`.

Limits are per server process, like the existing extraction slots and text
cache. A deployment running `N` worker processes allows `N` times the rates
and the hourly budget; the boot log states the per-process values and the
operator divides by the worker count (open question 3).

## 2. When public read is effective, and conflicts

Let *MCP unauthenticated* mean `not compute_auth_active(config) or
config.mcp_auth_enabled is False`, the exact negation of today's boot
condition in `create_app` (`backend/api_host/server.py`) and of the paths
`add_auth_middleware` (`backend/api_host/middleware.py`) lets through without
credentials.

Boot evaluates the rows top to bottom; the first that matches decides.

| # | Condition | Outcome |
|---|---|---|
| 1 | `MCP_ATTACHMENT_PUBLIC_READ` has a value other than `true`/`false`, or any public setting that is set is invalid (unparseable or out-of-bounds limit, unknown or system node type), whatever the flag (§1) | **Startup error.** |
| 2 | `MCP_ATTACHMENT_PUBLIC_READ` is `false` or unset | Today's behaviour, unchanged: `MCP_ATTACHMENT_TOOLS` other than `off` still requires authenticated MCP paths. |
| 3 | `true` and `MCP_ATTACHMENT_TOOLS=off` | **Startup error.** |
| 4 | `true` and `MCP_ATTACHMENT_TOOLS=read_write` | **Startup error.** |
| 5 | `true` and the MCP paths are authenticated | **Startup error.** |
| 6 | `true`, `MCP_ATTACHMENT_TOOLS=read`, MCP unauthenticated, and `MCP_ATTACHMENT_PUBLIC_NODE_TYPES` unset or empty | **Startup error.** |
| 7 | as row 6 but valid, and `ATTACHMENT_CONTENT_ACCESS=off` | **Boots, public read inert.** No attachment tool is registered (as today when the ceiling is off), and the shared Skill provider gets no attachment access (§3), so no Skill attachment file is served and no skill advertises `read_node_attachment`. The boot log records public read as inactive with the reason `content_access_off`. |
| 8 | as row 6 but valid, ceiling `read` or `read_write`, and no attachment store configured | **Boots, public read inert.** No attachment tool is registered (ADR 0010 §1); the boot log reason is `attachments_unavailable`. |
| 9 | otherwise | **Public read effective.** |

Why each choice:

- **Startup error, not "ignore", for rows 1 and 3 to 6.** Each is an operator
  who asked for something the server cannot do as asked. Ignoring the flag
  would also fail closed, but it hides the misconfiguration until a user
  reports that answers are missing, and the next edit to "fix" it may be a
  wider one. A startup error names the conflict at deploy time. This follows
  ADR 0010 §2: "An unknown value for any of these is refused at boot".
- **Row 4 (`read_write`).** The owner's rule is that every write requires MCP
  authentication. On unauthenticated MCP paths there is no authenticated
  caller to check, so a write tool could only be either open to anyone or
  registered but always refused. Refusing the combination keeps the write
  tools unregistered and makes the operator choose: authenticate the MCP
  paths for writes, or use `read` for public reads.
- **Row 5 (authenticated paths).** The flag would relax nothing, yet it would
  still switch on the public limits and the reduced response shape (§3) for
  authenticated users. Refusing it keeps one meaning per configuration.
- **Row 7 (ceiling off) is the exception.** ADR 0010's level-1 rollback is
  "`ATTACHMENT_CONTENT_ACCESS=off` and a restart remove every attachment tool
  for every caller, without a code change". If that combination were a
  startup error, the kill switch would take the whole server down instead.
  So the ceiling still wins and public read is inert.

There is no runtime toggle. The settings are read once at boot; changing them
takes a restart, like every other attachment setting.

## 3. What is exposed and what is readable

### Tools

With public read effective, `register_mcp_tools`
(`backend/service/mcp_tools.py`) registers exactly `list_node_attachments` and
`read_node_attachment` from the attachment family. The filter is applied to
the tool map itself, as ADR 0010 §2 requires, so the MCP mount (`/mcp`,
`/mcp/sse`, `/mcp/messages`) and `POST /execute_tool` expose the same set and
the same controls.

| Tool | Public read | Reason |
|---|---|---|
| `list_node_attachments` | exposed | Needed to find the attachment id to read. Returns metadata only. |
| `read_node_attachment` | exposed | The capability the pilots need. |
| `search_node_attachments` | **not registered** | One call may start up to `ATTACHMENT_SEARCH_MAX_FILES` (40) extractions and run for up to 120 seconds; an anonymous caller would hold the server's extraction capacity with a single request. `search_graph`, then `list_node_attachments` and `read_node_attachment`, answers the same questions with bounded cost per call (open question 2). |
| `add_node_attachment`, `delete_node_attachment` | **not registered** | `MCP_ATTACHMENT_TOOLS=read` already excludes them (`attachment_tool_allowed` in `backend/runtime/attachment_access.py`), and row 4 makes `read_write` impossible here. |
| Skill node attachment files (MCP resources) | **not served** | Today one `GraphSkillProvider`, built in `_build_runtime` (`server.py`) and shared by Agents, the assistant, the worker runtime and the MCP skill catalog, receives `attachment_settings` when `attachment_tool_allowed("read_node_attachment", config.mcp_attachment_tools)` is true. Public read requires `MCP_ATTACHMENT_TOOLS=read`, so that rule alone would hand the shared provider attachment access on a deployment that today must run `off`: anonymous clients would get Skill files through the resource path, which has no per-call limits, and Agents, the assistant and the worker runtime would silently gain Skill files they do not get today. So whenever `MCP_ATTACHMENT_PUBLIC_READ` is `true` and boot passes (rows 7, 8 and 9 of §2), `_build_runtime` builds the shared provider as if `MCP_ATTACHMENT_TOOLS` were `off` (`attachment_settings=None`). The rule keys on the flag, not on public read being effective: the provider never consults `ATTACHMENT_CONTENT_ACCESS`, and `build_attachment_settings` returns `None` only when no store is configured, so with the ceiling `off` (row 7) a rule tied to effectiveness would still hand the provider attachment settings, serve Skill files to anonymous clients without limits, and advertise `read_node_attachment` in the catalog past the ADR 0010 kill switch. Every consumer of the provider then sees exactly the Skill files it sees on that deployment today, and the MCP catalog's `enabled_tools`, derived from the same provider in `_create_app`, omits `read_node_attachment`. `Skill` is also a system type and cannot be named in `MCP_ATTACHMENT_PUBLIC_NODE_TYPES`. |

`SAFE_TOOLS` in `backend/api_host/tool_routes.py` is **not** changed. On a
deployment with no authentication at all (`compute_auth_active` false),
`POST /execute_tool` therefore still answers `403` for the attachment tools;
only the MCP mount serves them. On a deployment with `MCP_AUTH_ENABLED=false`
and authentication otherwise active, `/execute_tool` already runs every tool
in the map without credentials, so there it serves the two public tools under
the same controls. This asymmetry is accepted: it only ever refuses more.

### Every call: checks in order

Each anonymous `list_node_attachments` and `read_node_attachment` call passes,
in this order, and stops at the first refusal:

1. **Rate** (§4): per-client bucket, then global bucket, under the rule in
   §4 "What counts". Refusal: `rate_limited`. Checked first so a refused
   call costs nothing else, and before argument validation, so a malformed
   call is metered as well (§4 "Malformed calls are metered too"); a
   malformed call the buckets admit answers `invalid_arguments`.
2. **Instance ceiling and grant**: the existing `attachment_tool_refusal` in
   `backend/runtime/attachment_access.py`, unchanged.
3. **Authorization hook**: unchanged targets (ADR 0010 §1):
   `list_node_attachments` for the list; `get_node_attachment` and then
   `read_node_attachment_content` for the read, both required. The call is
   evaluated with `auth_source` bound to the fixed value `mcp_public_read`
   and no actor id (§5), so a deployment's hook can recognise anonymous
   public reads and refuse them or narrow them. The default hook's
   behaviour is unchanged (`permissive`, `read-only` and `deny-all` modes
   apply as for any read). Refusal: `access_denied`.
4. **Node visibility**: `storage.get_node` and `access.is_node_visible` for
   every narrowing, as `AttachmentReadTools.resolve` does today. Missing or
   invisible: `not_found`. A `federated::` node: as ADR 0010 §1 (empty list,
   `not_found` on read).
5. **Public node type**: the node's `type` must be in
   `MCP_ATTACHMENT_PUBLIC_NODE_TYPES`. Otherwise `not_found`, the same code
   and fixed message as a missing node, so the response does not tell a
   non-public node from a missing one. The audit record keeps the real
   reason (`outcome: "not_public_type"`) for the operator.
6. **Attachment id**: pattern and index check, unchanged. Refusal:
   `not_found`.
7. **Size** (read only): the record's stored `size` must be at most
   `MCP_ATTACHMENT_PUBLIC_MAX_FILE_BYTES`. Refusal:
   `attachment_too_large_for_public_read`, before the text cache is
   consulted and before any extraction, so a cached extraction of a larger
   file is not served either. The list already shows each file's size, so
   this code reveals nothing new.
8. **Character budget** (read only): `max_chars` is clamped to
   `MCP_ATTACHMENT_PUBLIC_READ_MAX_CHARS`, and the clamped value is
   **reserved** from the hourly budget in one step under the policy's lock,
   before the cache lookup and before extraction. If the remaining budget is
   smaller than the clamped value, nothing is reserved and the call is
   refused with `rate_limited`. When the call ends, by any path (served,
   refused by a later check, `busy`, an exception), the reservation minus the
   characters actually returned is refunded. Reserving rather than checking
   then deducting matters because `AttachmentReadTools` runs synchronously in
   worker threads and cache hits skip the extraction slot: with a check and a
   later deduction, concurrent reads would all pass the check before any
   deducted, and overspend by up to the number of concurrent reads times
   20,000 characters. With the reservation the budget is never overspent.
9. **Extraction slot** (read only, cache miss): the anonymous semaphore of
   `PUBLIC_EXTRACT_SLOTS`, then the shared slot, each waited for at most
   `PUBLIC_EXTRACT_WAIT_SECONDS` in total. Refusal: `busy`, nothing cached,
   retryable, as ADR 0010 §1 defines it.

### Response shape

Responses keep ADR 0010 §1's shape and envelope (`untrusted_content: true`,
`content_notice`), with these differences for anonymous calls:

- `uploaded_by` is always `null`. It is a user identity and must not be
  published.
- `sha256` is omitted from list and read results. A client needs it for
  nothing, and a digest would let anyone confirm that a document they already
  hold is stored here.
- `uploads_allowed` is always `false`.
- `limits` is replaced by the public read limits, exactly
  `{"max_file_bytes": MCP_ATTACHMENT_PUBLIC_MAX_FILE_BYTES,
  "max_read_chars": MCP_ATTACHMENT_PUBLIC_READ_MAX_CHARS}`, so a client can
  tell which files it can read, and how much per call, without trying.
  `max_read_chars` is a new field that only public responses carry;
  authenticated responses keep today's `limits` (`AttachmentLimits.to_dict()`
  in `backend/core/attachment_store.py`) unchanged. In public responses,
  `max_file_bytes` is the largest file served, not the upload cap, and the
  upload limits `max_files_per_node` and `max_bytes_per_node` are omitted:
  anonymous clients cannot upload (`uploads_allowed` is `false`), so they
  see no upload limit at all.

### New error codes

Both use the fixed-message rule of ADR 0010 §1 (no argument values,
exception text, content or file names in the message).

| `error_code` | When | Extra structured field | `/execute_tool` status |
|---|---|---|---|
| `rate_limited` | a bucket or the hourly character budget is exhausted | `retry_after_seconds` (integer, at least 1) | `429` |
| `attachment_too_large_for_public_read` | stored size over `MCP_ATTACHMENT_PUBLIC_MAX_FILE_BYTES` | none | `200` with the error body, as other tool refusals |

## 4. Rate limiting

- **Mechanism.** Reuse the token bucket in `backend/core/session_manager.py`
  (`_TokenBucket`, with its idle-entry eviction so rotating keys cannot grow
  memory without bound), moved to a shared module rather than copied. One
  bucket keyed per client and one bucket under a single fixed key for the
  global limit; both live on the public-read policy object built at boot.
- **Client key.** The same spoof-resistant rule as `_lookup_rate_key`
  (`backend/service/rest_api.py`), extracted to a shared helper: the socket
  peer when `TRUSTED_PROXY_HOPS` is `0`, otherwise the `N`-th
  `X-Forwarded-For` entry from the right. Never a header the client chooses
  freely (`Mcp-Session-Id`, actor headers, user agent).
- **Hop count from boot config.** The shared helper takes the hop count as
  an argument; it does not read it from the request. `_lookup_rate_key`
  reads `request.app.state.config`, which only the host app sets
  (`app.state.config` in `_create_app`). The per-message MCP request comes
  from the FastMCP Starlette sub-app mounted at `/mcp`, whose
  `scope["app"]` is that sub-app with no `state.config`, so that lookup
  would fall back to `0` hops and every anonymous client behind a proxy
  would share the proxy's bucket. The public-read policy therefore copies
  `config.trusted_proxy_hops` from `AppConfig` at boot and passes it to the
  helper on every call, on the MCP mount and on `/execute_tool` alike.
  `_lookup_rate_key` passes its own value and behaves as today.
- **Binding the key.** The key is computed from the HTTP request that carries
  the tool call, never from the request that opened the MCP session. Over
  MCP, the tool handler runs in a task started when the session opened, so
  any `ContextVar` set by `bind_request_authorization_to_asgi_app`
  (`backend/api_host/mcp_mount.py`) holds the *opening* request's values
  there; on a legacy SSE session that is the `GET /mcp/sse`, so every
  `POST /mcp/messages` would share its peer's bucket. The key is therefore
  computed in the `register_tool` wrapper in `backend/service/mcp_tools.py`
  from the per-message request that `_message_request` returns (set for
  each message by `_bind_mcp_message_request`), its `scope["client"]` and
  headers, at the point where that wrapper already rebinds the request
  authorization from the message's own headers.
- **One key source per call, handed to the wrapper.** `tools_map` holds the
  same wrapped function the MCP mount registers, and `execute_tool_endpoint`
  (`backend/api_host/tool_routes.py`) calls it directly, outside any MCP
  message, so there `_message_request` returns `(False, None)`. The endpoint
  therefore computes the key from its own request and binds it for the call
  in a `ContextVar` owned by the public-read policy module
  (`public_read_client_key`), set around the existing
  `use_request_authorization(...)` block and reset in `finally`. The worker
  thread `run_chat_off_event_loop` starts inherits it the same way it
  inherits the request authorization today. The policy check in the
  `register_tool` wrapper takes the key from exactly one source: the
  per-message request when `_message_request` reports an MCP message, else
  the bound `public_read_client_key`, else none. It never computes a second
  key, and the policy charges the buckets once per call, in the wrapper
  only; `execute_tool_endpoint` computes and binds, it does not charge. So an
  `/execute_tool` call is metered exactly once, and an MCP call ignores any
  bound key (an MCP message never runs inside `execute_tool_endpoint`).
- **Fail closed.** No client address in the ASGI scope gives the shared key
  `unknown`, which then rate-limits all such callers together. An exception
  inside the limiter refuses the call with `failed`. A call reaching the
  public wrapper with neither an MCP message request nor a bound
  `public_read_client_key` is refused with `failed`, never let through
  unmetered; a call over `/execute_tool` always has a bound key, so this
  refuses only a caller that bypasses both entry points.
- **Malformed calls are metered too.** On the MCP mount, `register_tool`
  replaces each attachment tool's `fn_metadata` with `AttachmentMetadata`,
  whose `call_fn` answers `invalid_arguments` and calls
  `audit_attachment_refusal` without ever calling `fn`, so a check placed
  only in the wrapper would let malformed anonymous calls through
  unmetered and audit them outside the public binding. With a policy, that
  `call_fn` branch runs the same policy entry before answering: it computes
  the key from `_message_request` as above, charges the buckets under the
  rule in "What counts" (a refused call answers `rate_limited` and is only
  counted, §6), binds the anonymous context of §5 (`auth_source:
  "mcp_public_read"`, no actor id, server-generated correlation id), and only
  then audits `invalid_arguments` with `access: "public"` and answers. Over
  `/execute_tool`, malformed arguments reach the wrapper (it takes `*args,
  **kwargs`), where the rate check runs before `attachment_argument_refusal`,
  so no extra hook is needed there. Every anonymous attachment call is
  therefore metered and audited under the public binding, whatever its
  arguments.
- **What counts.** Every anonymous call of either tool first takes one
  token from its per-client bucket. If that bucket is empty, the call is
  refused with `rate_limited` and the global bucket is neither consulted nor
  charged. Only a call the per-client bucket admits takes one token from the
  global bucket; if that one is empty, the call is refused and its
  per-client token stays spent. Both steps run under one lock in the policy
  object (`_TokenBucket` itself does not lock), before any other check. A
  call admitted by both buckets keeps both tokens whatever a later check
  decides. So one client key can draw at most its per-client rate from the
  global bucket, and a throttled client that keeps calling cannot exhaust
  the global limit for everyone else; many keys together can, which is what
  the global limit is for. `list_node_attachments` counts because it is the
  enumeration step.
- **Throttled calls are not audited one by one** (§6), so a flood of refused
  calls cannot flood the log.

## 5. Writes and identity

- **Writes always require MCP authentication.** With public read effective,
  `add_node_attachment` and `delete_node_attachment` are not in the tool map
  (`MCP_ATTACHMENT_TOOLS=read`), so a call to them over `/mcp` or
  `/execute_tool` is an unknown tool. A deployment that needs attachment
  writes over MCP authenticates the MCP paths, and then public read is
  refused at boot (row 5).
- **No identity is trusted.** On unauthenticated MCP paths, nothing a request
  carries is verified, so every attachment call through the public policy is
  treated as anonymous: the authorization context gets `auth_source:
  "mcp_public_read"` and no actor id, even if the request carries actor
  headers, a bearer token or a cookie, and even with
  `TRUST_FRONT_LAYER_ACTOR=true`. The audit record's actor id is `null`
  (§6).
- **Graph write tools on the same mount are not changed by this spec.** An
  unauthenticated MCP mount already registers the graph and session write
  tools, and the default authorization hook is permissive. Public read adds a
  new source of model-steering text (attachment content) on that same mount;
  see abuse case A5 and open question 1.

## 6. Logging

- **Audit record.** Every anonymous read writes ADR 0010 §6's
  `attachments.audit` record, refused or not (rate refusals excepted, below),
  with `actor: {"type": "mcp", "id": null}`, `on_behalf_of: null`, and one
  added field, `access: "public"`. `sha256` stays in the audit record: it
  goes to the operator's log, not to the client, and identifies which file
  was read. `outcome` adds `not_public_type`,
  `attachment_too_large_for_public_read` and `rate_limited`. As ADR 0010
  §6 already requires, the record never contains extracted text, file
  bytes, the file name or a query.
- **Correlation id.** For public calls, `correlation_id` is a fresh
  server-generated id per call (or the id of the runtime context when one is
  set by this instance). The client-supplied `X-Correlation-Id` header, which
  `AttachmentReadTools.audit` falls back to today, is never read for a public
  call: it is free text chosen by an anonymous client and could carry
  personal data or forged ids into the audit log. Authenticated calls keep
  today's behaviour.
- **No personal data.** The record and every other log line written for a
  public call never contain the client IP address, the rate-limit key,
  `X-Forwarded-For`, user agent, any request header, actor headers or
  credentials (open question 4).
- **Throttling summary.** `rate_limited` refusals are counted, not logged per
  call: one `attachments.audit` record per process per minute in which any
  occurred, `{"event": "attachment_public_read_throttled", "count": n,
  "scope": "client" | "global" | "chars", "window_seconds": 60}`.
- **Boot line.** One INFO line states whether public read is effective, or
  inactive and why (`content_access_off`, `attachments_unavailable`), with
  the public node types, every public limit, `TRUSTED_PROXY_HOPS` and the
  note that limits are per process. The existing line "Attachment tool
  access: assistant=…, MCP=…" in `create_app` gains `public_read=on|off`.
  When public read is effective and `COMMUNITYOVERVIEW_AUTHORIZATION_MODE`
  is permissive, the boot also logs a WARNING that graph write tools on the
  same unauthenticated mount accept anonymous writes.
- **Other sites.** ADR 0010 §6's list of sites that must not log attachment
  arguments, results or exception text applies unchanged; the new wrapper
  code adds no line that logs arguments other than their sizes.

## 7. Relation to ADR 0010 and the default-deny permission

The default-deny attachment permission (#1087) and ADR 0010 §2 rest on these
rules. The flag relaxes exactly one of them.

| Rule | Source | With public read effective |
|---|---|---|
| `MCP_ATTACHMENT_TOOLS` other than `off` requires authenticated MCP paths | ADR 0010 §2, "External MCP clients and `/execute_tool`"; `create_app` | **Relaxed**, for `MCP_ATTACHMENT_TOOLS=read` only, and only for the two read tools above, under the public limits. |
| No caller gets an attachment tool without an explicit grant; an empty allowlist or absent setting grants nothing | ADR 0010 §2, per-caller table; `attachment_tool_allowed` | Kept. Public read is itself an explicit grant, and needs a second one (`MCP_ATTACHMENT_TOOLS=read`) plus the node-type list. |
| `ATTACHMENT_CONTENT_ACCESS` is the instance ceiling and `off` stops every attachment tool | ADR 0010 §2, D1 | Kept. Row 7: the ceiling wins and public read is inert. |
| Writes need `read_write` | ADR 0010 §2 | Kept, and strengthened: `read_write` cannot be combined with public read at all (row 4). |
| Read requires `get_node_attachment` and `read_node_attachment_content`; list requires `list_node_attachments` | ADR 0010 §1 | Kept, evaluated on every call; the hook can now tell anonymous public reads apart by `auth_source`. |
| Node visibility per narrowing; missing and invisible are indistinguishable | ADR 0010 §1, ADR 0008 §7 | Kept, and extended to non-public node types. |
| Attachment tools are never in `SAFE_TOOLS` | ADR 0010 §2 | Kept. |
| Agents, kiosks and the assistant have their own grants | ADR 0010 §2 | Not affected. The flag changes what the MCP tool map registers, and it keeps the `MCP_ATTACHMENT_TOOLS=read` it requires from widening the shared Skill provider (§3), so the provider from `_build_runtime` serves Agents (`MCPLoader`), kiosks and the assistant (`ChatService`) the Skill files they get on that deployment today. Their own grants never read the flag. |
| Extraction limits, isolation, cache keying, envelope, audit record | ADR 0010 §3, §5, §6 | Kept; public read adds tighter limits on top and never loosens one. |
| ADR 0010 D1: the configured LLM provider is the only model attachment text is sent to by this instance | ADR 0010 D1 | Unchanged in scope: D1 governs this instance's own assistant and Agents. As ADR 0010 §2 already notes for `MCP_ATTACHMENT_TOOLS`, an external MCP client sends what it reads to its own model. With public read, that external model is anyone's. |

The build PR updates ADR 0010's per-caller table (row "External MCP client")
and its "External MCP clients and `/execute_tool`" paragraph to point to this
spec.

## 8. Threat model

Follows the template in
[threat-models/README.md](../governance/threat-models/README.md). The build
PR folds this section into
[mcp-server.md](../governance/threat-models/mcp-server.md) and keeps it here
in short form.

### Assets

- Text of attachments on nodes of the public types, and the metadata of those
  attachments (names, sizes, types, ids).
- Attachments on all other nodes, which must stay unreadable anonymously.
- The identity of uploaders (`uploaded_by`).
- Extraction capacity (child processes, CPU, memory) and the text cache,
  shared with the assistant and Agents.
- Log volume and log content (no personal data).
- Graph integrity, as the target of instructions planted in attachment text.

### Actors

- A legitimate anonymous MCP client: a hosted assistant acting for a pilot
  user.
- An anonymous adversary who reaches the MCP endpoint directly.
- An attachment author who plants instructions in a file (an insider, or
  anyone who could upload through an authenticated path).
- The operator, who sets the flags and reads the logs.

### Trust boundary

**New: anonymous MCP client → attachment content.** Today attachment text
crosses boundary 3 of the MCP model ("graph content, attachments … cross back
into the client's model context") only to an authenticated client. With
public read, an unauthenticated network caller can cause stored bytes to be
extracted on the server and receive the text. The boundary sits in the
`register_tool` wrapper in `register_mcp_tools`, where the public policy runs
before the existing attachment checks.

### Entry points

- `tools/call` for `list_node_attachments` and `read_node_attachment` on
  `/mcp` (streamable HTTP) and `/mcp/messages` (legacy SSE).
- `POST /execute_tool` with the same tool names, where the deployment's
  `/execute_tool` is unauthenticated (`MCP_AUTH_ENABLED=false` with
  authentication otherwise active).
- Arguments: `node_id`, `attachment_id`, `offset`, `max_chars`.

### Abuse cases (STRIDE) and controls

| # | Abuse case | STRIDE | Controls |
|---|---|---|---|
| A1 | **Scraping**: read every public attachment end to end by walking `offset` | Information disclosure | Node-type allowlist limits what is public at all; `MCP_ATTACHMENT_PUBLIC_READ_MAX_CHARS` per call; per-client and global call buckets; hourly character budget; audit record per read with `access: "public"`. Rate limits slow scraping; they do not prevent it (residual risk R1). |
| A2 | **Enumeration**: discover nodes and attachments that are not meant to be public | Information disclosure | Missing, invisible and non-public-type nodes all answer `not_found`; attachment ids are 128-bit random and only learned from a public node's list; `list_node_attachments` counts against the rate limit; the hook can refuse `auth_source: "mcp_public_read"`. Node ids themselves are already discoverable through `search_graph` on an unauthenticated mount. |
| A3 | **Large-file and extraction DoS**: request large or hostile files to exhaust extraction capacity | Denial of service | `search_node_attachments` not exposed; files over 5 MiB refused before extraction; one anonymous extraction slot (`PUBLIC_EXTRACT_SLOTS`), so the assistant and Agents keep the others; 5-second slot wait then `busy`; ADR 0010 §3 child-process timeout, memory cap and ZIP checks; global call bucket; final results, including `timeout` and `failed`, are cached, so repeating a hostile file costs one extraction. |
| A4 | **Bucket evasion**: spoof `X-Forwarded-For` or rotate sessions to get fresh buckets | Denial of service, spoofing | Client key from the trusted-hop rule only; `Mcp-Session-Id` and other client-chosen values are never part of the key; global bucket and hourly budget hold regardless of keys; idle bucket eviction bounds memory. |
| A5 | **Prompt injection via attachment text**: a planted file steers the client's model into disclosing data or calling write tools | Tampering, elevation of privilege | Envelope (`untrusted_content`, `content_notice`) kept; attachment writes are not registered; the operator chooses which node types are public, which decides whose files are served. Not controlled: the client's model and its other tools are outside this instance, and the same unauthenticated mount still offers graph write tools (residual risk R2, open question 1). The ADR 0010 §5 taint guard covers only this instance's assistant and Agents. |
| A6 | **Identity leakage**: learn who uploaded what | Information disclosure | `uploaded_by` is `null` and `sha256` omitted in public responses. File names are author-chosen and remain visible (R4). |
| A7 | **Log flooding or log as PII store** | Denial of service, information disclosure | Rate refusals aggregated per minute; no IP, key, header or content in any record. |
| A8 | **Misconfiguration widens access**: the flag mis-parsed, combined with `read_write`, or left on after MCP auth is enabled | Elevation of privilege | Strict parsing; startup errors for rows 1 and 3 to 6; boot line states the effective state. |
| A9 | **Identity spoofing to a permissive hook**: send actor headers or an unchecked bearer token to look like a known user | Spoofing | Public calls bind no actor id and a fixed `auth_source`, whatever the request carries. |
| A10 | **Repudiation**: dispute that content was read | Repudiation | Every read is audited with `access: "public"` and a server-generated correlation id (never the client's `X-Correlation-Id`, §6). An anonymous read cannot be attributed to a person; that is the accepted meaning of "public". |

### Residual risk

- **R1. Everything readable is published.** Rate limits and budgets change
  how fast, not whether, an anonymous client can copy every attachment on
  the public node types. Turning the flag on must be treated as publishing
  those files. Per-process limits multiply by the worker count.
- **R2. Injection to anonymous graph writes.** An unauthenticated mount
  already accepts graph writes under the permissive default hook. Public read
  gives an attacker who can plant a file a way to steer a legitimate client's
  model into making those writes. This spec does not close that; it warns at
  boot and leaves the decision to the owner (open question 1).
- **R3. Shared egress addresses.** Hosted assistant platforms send many users'
  calls from few addresses, so one abusive user of a platform can exhaust the
  per-client bucket for the others, and the global limit is shared by all.
  This is a pilot-availability risk, not a confidentiality one.
- **R4. File names are free text.** They may themselves contain personal or
  sensitive information and are returned by `list_node_attachments`.
- **R5. Parser compromise.** As ADR 0010 §3 states, extraction isolation
  contains crashes and resource exhaustion, not a parser code-execution bug.
  Public read lets an anonymous caller choose when an already stored hostile
  file is extracted, though not upload one. Deployments that must contain
  parser bugs run extraction under a separate OS user or sandbox.
- **R6. REST downloads are separate.** This spec does not change the REST
  download routes of ADR 0008. A deployment with no authentication at all
  already serves raw files there, without these limits; public read adds no
  protection for that route.

## 9. Code paths a build touches

| Path | Change |
|---|---|
| `backend/api_host/config.py` | New `AppConfig` fields for the settings in §1, with strict parsing of `MCP_ATTACHMENT_PUBLIC_READ`. |
| `backend/runtime/attachment_access.py` | A `PublicReadPolicy` (node types, limits, buckets, character budget, anonymous slot) and one function that applies the §2 table and returns the policy, `None`, or raises. |
| `backend/api_host/server.py` | `create_app`: replace the `MCP_ATTACHMENT_TOOLS requires authenticated MCP paths` check with the §2 table; `_create_app`: pass the policy to `register_mcp_tools`; extend the boot log line. `_build_runtime`: whenever `MCP_ATTACHMENT_PUBLIC_READ` is `true` (rows 7 to 9, effective or inert), build the shared `GraphSkillProvider` with `attachment_settings=None`, as for `MCP_ATTACHMENT_TOOLS=off` (§3); this needs the §2 decision before the runtime is built. |
| `backend/service/mcp_tools.py` | `register_mcp_tools` takes the policy; `register_tool` drops `search_node_attachments` and, for the two public tools, takes the client key from the per-message request or else the bound `public_read_client_key` (§4), runs the policy checks of §3 before `attachment_tool_refusal` and binds `auth_source`; `AttachmentMetadata.call_fn` runs the same rate check and anonymous binding before its `invalid_arguments` audit and answer. |
| `backend/service/attachment_tools.py` | `AttachmentReadTools.list`/`read` take the policy: node-type check, size check before the cache lookup, `max_chars` clamp, anonymous slot, redacted response fields, character accounting; `audit` adds `access` and the new outcomes and, for public calls, uses a server-generated correlation id instead of the `X-Correlation-Id` header; the throttling summary record. |
| `backend/api_host/tool_routes.py` | Compute the same key from the endpoint's request and bind it in `public_read_client_key` around the tool call (no bucket charge here); map `rate_limited` to `429`. `SAFE_TOOLS` unchanged. |
| `backend/core/session_manager.py`, `backend/service/rest_api.py` | Move `_TokenBucket` and the client-key rule into a shared module and import them from there; no behaviour change for their current callers. |
| `backend/DEVELOPMENT.md` | Settings table and the "Node attachments" section. |
| `.env.example` | The new settings, commented out, with the warning that enabling publishes the files. |
| `docs/adr/0010-…md` | Per-caller table row and §2 paragraph point here. |
| `docs/governance/threat-models/mcp-server.md` | The boundary, entry points, controls and residual risks of §8. |
| `docs/USER_GUIDE.md` | Operator note on what public read publishes. |

## 10. Test plan for the build PR

Tests extend the existing files: boot rules in
`backend/api_host/tests/test_attachment_settings.py`, tool behaviour in
`backend/service/tests/test_attachment_tools.py`, transport and route
behaviour in `backend/api_host/tests/test_mcp_integration.py`. Each name
states the invariant. Assertions use error codes, structured fields and
mock calls, never message text.

Boot and configuration:

1. `test_public_read_unset_keeps_auth_requirement_for_mcp_attachment_tools`:
   `MCP_ATTACHMENT_TOOLS=read` with unauthenticated MCP paths and the flag
   unset or `false` still fails at boot.
2. `test_public_read_rejects_unparseable_values`: `1`, `yes`, `on`, empty
   string each fail at boot.
3. `test_public_read_requires_mcp_attachment_tools_read`: `off` and
   `read_write` each fail at boot, under both no authentication at all and
   `MCP_AUTH_ENABLED=0` with authentication active.
4. `test_public_read_refused_when_mcp_paths_authenticated`.
5. `test_public_read_requires_valid_public_node_types`: unset, empty, an
   unknown type and a system type (`Skill`, `Agent`) each fail at boot.
6. `test_public_read_limits_out_of_bounds_fail_at_boot`: `0`, negative,
   non-integer, `MAX_FILE_BYTES` above `ATTACHMENT_MAX_FILE_BYTES`,
   `READ_MAX_CHARS` above `ATTACHMENT_READ_MAX_CHARS`, each with the flag
   `true` and again with it unset and `false`; with the flag unset, an
   unknown type in `MCP_ATTACHMENT_PUBLIC_NODE_TYPES` also fails at boot.
7. `test_public_read_inert_when_content_ceiling_off`: boots, no attachment
   tool registered, boot log record carries reason `content_access_off`.

Exposure:

8. `test_public_read_registers_only_list_and_read`: the tool map, and so
   both `/mcp` and `/execute_tool`, contain exactly those two attachment
   tools; `search_node_attachments`, `add_node_attachment` and
   `delete_node_attachment` are absent.
9. `test_public_read_write_tools_unknown_and_store_unchanged`: calling
   `add_node_attachment` and `delete_node_attachment` over `/mcp` and
   `/execute_tool` reaches no store method.
10. `test_public_read_leaves_skill_provider_without_attachment_access`,
    parametrized over row 9 (public read effective) and row 7 (flag `true`,
    `MCP_ATTACHMENT_TOOLS=read`, unauthenticated, an attachment store
    configured, `ATTACHMENT_CONTENT_ACCESS=off`): the shared
    `runtime.skill_provider` has `attachment_settings` `None`, as with
    `MCP_ATTACHMENT_TOOLS=off`; the MCP skill catalog serves no Skill
    attachment file to an anonymous client and its core skill's
    `enabled_tools` lacks `read_node_attachment`.
11. `test_public_read_execute_tool_still_refused_without_any_auth`:
    `SAFE_TOOLS` unchanged, `403`.

Readability:

12. `test_public_read_non_public_type_answers_not_found_without_extraction`:
    same `error_code` as a missing node, extractor mock not called, audit
    outcome `not_public_type`.
13. `test_public_read_respects_hook_and_visibility`: a hook refusing
    `read_node_attachment_content` gives `access_denied`; an invisible node
    gives `not_found`; the recording hook sees `auth_source` set to
    `mcp_public_read` and no actor id even when actor headers and a bearer
    token are sent with `TRUST_FRONT_LAYER_ACTOR=true`.
14. `test_public_read_refuses_oversized_file_before_cache_and_extraction`:
    including when a cached extraction of the file exists.
15. `test_public_read_clamps_max_chars`.
16. `test_public_read_redacts_uploader_and_digest`: `uploaded_by` is
    `null`, `sha256` absent, `uploads_allowed` false, `limits` has exactly
    the keys `max_file_bytes` and `max_read_chars` with the public values,
    envelope present; an authenticated list's `limits` has no
    `max_read_chars`.

Limits:

17. `test_public_read_per_client_bucket_refuses_then_refills`: with a fake
    clock, call 21 within a minute is `rate_limited` with
    `retry_after_seconds >= 1`; another client key is still served; refill
    restores service.
18. `test_public_read_client_key_ignores_spoofed_forwarded_entries`: with
    `TRUSTED_PROXY_HOPS=1`, through the mounted app on `/mcp` (streamable
    HTTP) and on `/mcp/messages`, from one socket peer standing in for the
    proxy: calls whose right-most `X-Forwarded-For` entries differ consume
    different client buckets, and calls that vary only the left-hand
    entries share one; with `0`, the header is ignored and the socket peer
    is the key; on one legacy SSE session, `POST /mcp/messages` calls from
    two different peers consume two different client buckets, not the
    bucket of the peer that opened the session.
19. `test_public_read_global_bucket_holds_across_clients`: with a fake
    clock and the defaults, one client key making 200 calls gets 20 served
    and 180 `rate_limited`; five further client keys then get all of their
    100 calls served (the per-client refusals took no global token); the
    next call from a fresh key is `rate_limited` with the global bucket
    empty.
20. `test_public_read_hourly_char_budget_refuses_before_extraction`:
    an exhausted budget gives `rate_limited` with the extractor mock not
    called; and, with the budget set to three clamped windows and a cached
    extraction of the file, eight concurrent reads (threads released
    together by a barrier inside the cache lookup) serve at most three, the
    rest answer `rate_limited`, and the budget's remaining value never goes
    below zero; after a read that returns fewer characters than it reserved,
    the difference is available again.
21. `test_public_read_uses_one_extraction_slot`: a second concurrent
    anonymous cache-miss read answers `busy` while an Agent or assistant
    extraction still gets a slot.
22. `test_public_read_execute_tool_charges_each_bucket_once_per_call`:
    over `/execute_tool` with a fake clock, a public call is served and
    takes exactly one token from the per-client and one from the global
    bucket (asserted on the buckets' remaining tokens); once the client
    bucket is empty the next call answers `429` with `error_code`
    `rate_limited`.
23. `test_public_read_missing_client_key_is_refused`: a call to the
    wrapped tool with neither an MCP message request nor a bound
    `public_read_client_key` answers `failed` and takes no bucket token.

24. `test_public_read_invalid_arguments_are_metered_and_audited_as_public`,
    parametrized over `/mcp` (wrong argument type, answered by
    `AttachmentMetadata.call_fn`) and `/execute_tool` (unknown argument):
    each malformed anonymous call takes one per-client token; once the
    bucket is empty it answers `rate_limited` instead of
    `invalid_arguments`; the `invalid_arguments` audit record has `access`
    `"public"`, `actor.id` null and a `correlation_id` that is not the
    `X-Correlation-Id` header sent.

Logging:

25. `test_public_read_audit_record_fields`: `actor.id` null, `access`
    `"public"`, and no field holds the client address, a header value, the
    file name or text (asserted on the record's structured fields); with
    an `X-Correlation-Id` header sent, `correlation_id` is not that value.
26. `test_public_read_throttling_is_aggregated`: many refused calls in one
    window give one summary record with the right `count` and `scope`, and
    no per-call record.

Regression:

27. The existing ADR 0010 tests for authenticated MCP attachment tools pass
    unchanged with the flag unset.

## Options considered

- **Authenticate MCP through the OAuth gateway** (`services/mcp_oauth_gateway`,
  with upstream authentication to the host). Satisfies today's rule with no
  new flag and is the preferred route wherever the client supports OAuth.
  Not enough on its own for deployments that run without any authentication.
- **Add the read tools to `SAFE_TOOLS`.** Rejected: it would open
  `/execute_tool` on every deployment without authentication, with no opt-in
  and none of the limits.
- **Public read of every attachment, no node-type list.** Rejected: it turns
  the flag into "publish everything", including attachments added later on
  node types nobody intended to publish.
- **Ignore conflicting flags instead of refusing boot.** Rejected except for
  the content ceiling (§2).
- **Expose `search_node_attachments` with tighter budgets.** Deferred to the
  owner (open question 2); its cost per call is the hardest to bound for an
  anonymous caller.

## Open questions for the owner

1. **Graph writes on the same unauthenticated mount.** Public read feeds
   attacker-plantable text into clients of a mount that, under the default
   permissive hook, also accepts anonymous graph writes. Should public read
   require that anonymous MCP calls cannot write, for example by refusing
   boot unless `COMMUNITYOVERVIEW_AUTHORIZATION_MODE` is `read-only` (which
   also stops writes through the UI and REST), or by a separate setting that
   keeps graph write tools out of an unauthenticated mount? This spec only
   warns at boot.
2. **`search_node_attachments` for anonymous clients.** Leave it out, as
   specified, or expose it with public budgets (for example at most 5 files
   and 20 seconds per call, counted as 5 tokens)?
3. **Per-process limits.** Accept that limits multiply by the worker count,
   documented, or require a shared limiter store before public read may run
   with more than one worker?
4. **Abuse investigation without personal data.** The spec logs no client
   address. Is an aggregate count enough for operators, or should a
   per-process keyed hash of the client key be logged, accepting that it is
   pseudonymous personal data?
5. **Default numbers.** Confirm 5 MiB, 20,000 characters per call, 20 and
   120 calls per minute, and 4,000,000 characters per hour, or set others.
6. **File names.** Should public responses also replace author-chosen file
   names with a neutral label (`attachment-1.pdf`), at the cost of worse
   citations?
7. **ADR status.** Should this spec
   become an ADR amendment to ADR 0010 (it relaxes one of its §2 rules), or
   stay a design spec referenced from ADR 0010?
