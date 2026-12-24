# User Function Contract

**Contract versions:** 1 through 8
**Status:** Draft contract, adopted by
[ADR 0011](adr/0011-sandboxed-user-functions.md). It is normative for the first
implementation slices. Implemented so far, in `backend/functions/`: the broker
and its protocol session (§6, §7, §9 attribution, the per-message and tool-call
limits of §8), and the default hardened-subprocess runner of ADR 0012 with the
Python helper library (§3.1, the time, memory, disk and log limits of §8, §10). Also implemented: manifest validation, manual REST and CLI invocation through a
shared admission service, graph-bound inbound webhooks, and function run records in the existing history store.
**Scope:** Open-source core. These versions cover manual, webhook, scheduled and graph-change invocation of functions that
read and write the graph through a broker, and version 8 permits host-registered
tools. Other triggers, tools and bindings are out of scope (see [§13](#13-reserved-for-later-versions)); the fields they
will need are reserved here so that adding them is not a breaking change.

**Related:**
[ADR 0012](adr/0012-user-function-isolation.md) (the default runner and the
isolation levels in §3.1),
[`DURABLE_EXECUTION_CONTRACT.md`](DURABLE_EXECUTION_CONTRACT.md) (run state,
idempotency and run history this contract reuses),
[`EVENT_SUBSCRIPTIONS.md`](EVENT_SUBSCRIPTIONS.md) (the event envelope and the
origin-based loop prevention reused here),
[`SECRET_PROVIDER_CONTRACT.md`](SECRET_PROVIDER_CONTRACT.md) (the seam a later
version binds secrets through),
[`SESSION_OVERLAY_CONTRACT.md`](SESSION_OVERLAY_CONTRACT.md) (the staged-write
model `write_target: session` follows),
[`EXTERNAL_ADMIN_AND_AUTOMATION_SEAMS.md`](EXTERNAL_ADMIN_AND_AUTOMATION_SEAMS.md)
(actor classes and correlation forwarding).

---

## 1. Purpose

A **user function** is a small, versioned program, written by whoever operates
an instance, that reacts to an invocation by reading and changing the graph. A
typical example: "when a threshold changes, recompute the derived values on the
nodes that depend on it".

User functions are deliberately narrow:

- **Deterministic code, not an AI agent.** A function runs no model loop. It is
  invoked, does its work through tools and returns a result. Agents remain the
  mechanism for open-ended, model-driven work.
- **Short-lived, not a process engine.** A run is bounded by a hard wall-clock
  limit (§8). There is no multi-step orchestration, no waiting on external
  events and no state carried between runs other than what the function writes
  to the graph.
- **Isolated, not a plugin.** Function code runs outside the application process
  and never imports, calls or depends on application modules. Everything it
  does crosses the broker described in §6.

## 2. Terms

| Term | Meaning |
|---|---|
| **Function** | A versioned package: a manifest plus code. Identified by `id` and `version`. |
| **Manifest** | `function.json`, the declarative description of a function (§4). |
| **Host** | The application side: validates manifests, starts runs, runs the broker, records results. |
| **Runner** | The isolation adapter that starts the function's process and enforces limits (§8). The isolation technology is chosen outside this contract. |
| **Broker** | The host component that answers the function's tool calls, checking grants and scope on every call (§6). |
| **Run** | One execution of one function version for one invocation. |
| **Invocation** | The request that starts a run, together with the actor and scope it carries (§5). |
| **Grant** | A permission the manifest declares and the operator enables (§7). |

## 3. Invariants

These hold for every run and every runner, with one qualification: invariant 2,
invariants 4, 6 and 7 insofar as they rest on it, and the part of invariant 5
that covers processes a run starts, hold in full only at isolation level
`full`. Below it, a function may reach files and process information directly
instead of through the broker, and, without the `processes` and `isolation`
controls, a process it starts may escape termination; a runner reports which
controls it could not enforce (§3.1). An implementation slice is tested against
them.

1. **No in-process code.** Function code never runs inside the application
   process and never receives a reference to an application object, module,
   database handle or service credential.
2. **Every effect goes through the broker.** A function's only channel to the
   host is the protocol in §6. A runner provides no network access. The only
   writable filesystem is a private, temporary working directory; read access
   is limited to the runtime itself, the helper library (§10) and the
   function's own directory.
3. **Grants are a ceiling, not a request.** A tool call outside the function's
   enabled grants fails, whatever the call claims about itself.
4. **Scope is fixed by the host.** The graph a run may touch and the actor it
   acts as are set when the run starts. The function cannot name another graph,
   another actor or another session.
5. **The time limit is absolute.** A run that has not returned by its deadline is
   terminated (§8), together with every process it started: nothing a run
   starts outlives it. No configuration raises the platform maximum.
6. **Writes are attributed.** Every write a run makes carries the function's
   origin and the run's correlation id (§9).
7. **No secret material in v1.** No secret value is reachable from a function in
   this contract version; see §13 for how a later version adds them.

### 3.1 Isolation levels

How much of invariant 2 a runner can enforce depends on the host: the kernel
features available, and whether the application itself runs unprivileged
inside a container. A runner therefore probes the host when it starts and
reports the controls it enforces:

| Control | Enforced means |
|---|---|
| `filesystem` | The process can read only the runtime, the helper library and the function's directory, and write only its working directory. |
| `network` | The process can create no socket other than a connected pair (`socketpair`), so it can reach neither the network nor any socket outside the run. |
| `processes` | The process can start no other process and cannot leave its session, so termination reaches everything it runs. |
| `isolation` | The process cannot signal, trace or read the memory or `/proc` entries of any process outside the run, the application included. |

The **isolation level** of a runner is `full` when it enforces all four
controls, and `degraded` otherwise. Independent of the level, every runner:

- runs the function in a separate process with an empty environment and no
  inherited file descriptors besides its standard streams;
- enforces the wall-clock limit and terminates everything the run started
  (invariant 5); where it cannot prevent new processes (`processes` missing), a
  per-run supervisor process that adopts orphaned descendants terminates every
  descendant it can see before the run is recorded as finished. Without the
  `isolation` control the function can kill that supervisor, so this
  termination is best-effort, and a runner that loses its supervisor records
  the run as `failed` with `runner_lost`;
- applies the memory limit (§8) and reads the process's output with the size
  limits of §8, terminating the run when they are exceeded rather than
  buffering further.

An instance setting, `isolation_minimum`, is `degraded` (the default) or
`full`. A run is `rejected` with `isolation_below_minimum` when the runner's
level is below it. When a runner starts at level `degraded`, the host logs a
warning naming the missing controls, and every run record carries the level and
the missing controls (§11).

At level `degraded` the function may be able to read files and process
information that the application's own user can read, which can include
configuration and credentials. Operators who run functions from authors they do
not fully trust set `isolation_minimum: full`.

## 4. Package and manifest

### 4.1 Layout

Functions are loaded from configuration, without a database or a hosted control
plane. Each function lives in its own directory under the configured functions
root (default `config/functions/`):

```
config/functions/
  recompute-derived-values/
    function.json        # the manifest
    main.py              # entry module named by the manifest
    ...                  # further source files, if any
```

The directory name equals the manifest `id`. The host reads only the directory
of a function that is enabled (§4.4).

### 4.2 Manifest fields

`function.json` is a JSON object:

```json
{
  "contract_version": "1",
  "id": "recompute-derived-values",
  "version": "1.2.0",
  "name": "Recompute derived values",
  "description": "Recomputes values on nodes that depend on a changed threshold.",
  "runtime": "python",
  "entry_point": "main.py",
  "input_schema": {
    "type": "object",
    "properties": {"node_id": {"type": "string"}},
    "required": ["node_id"]
  },
  "output_schema": {"type": "object"},
  "triggers": [{"kind": "manual"}],
  "grants": ["graph:read", "graph:write"],
  "write_target": "graph",
  "limits": {"timeout_seconds": 60}
}
```

| Field | Required | Meaning |
|---|---|---|
| `contract_version` | yes | The version of this contract the manifest targets: `"1"` through `"8"`. |
| `id` | yes | Stable identifier: lowercase letters, digits and `-`, 3–64 characters. Equals the directory name. |
| `version` | yes | Semantic version of the function. Recorded on every run. |
| `name` | yes | Human-readable name. |
| `description` | no | What the function does. |
| `runtime` | yes | `python` or `node` (§10). |
| `entry_point` | yes | Path, relative to the function directory, of the file the runner starts. Must not leave the directory. |
| `input_schema` | no | JSON Schema the invocation `input` is validated against before the run starts. Absent means `input` must be an empty object. |
| `output_schema` | no | JSON Schema the function's `result.output` is validated against. A mismatch fails the run. |
| `triggers` | yes | List of trigger objects. Version 1 accepts exactly `[{"kind": "manual"}]`. Version 2 adds `webhook`; version 5 adds `schedule` and version 6 adds `graph_change`; version 7 adds batching (§12). |
| `grants` | yes | List of grants the function needs (§7). May be empty. |
| `write_target` | no | Where writes land. Versions 1–3 accept only `"graph"`, the default; version 4 also accepts `"session"` (§12). |
| `limits` | no | Per-function limits, each at most the platform maximum (§8). |
| `retry` | no | Version 5/6 trigger retry policy (§12); absent in earlier versions. |
| `secrets` | reserved | Secret references (§13). Must be absent in version 1. |
| `egress` | reserved | Outbound network allowlist (§13). Must be absent in version 1. |

### 4.3 Validation

The host validates a manifest when it loads it and again before every run.
A manifest is **rejected**, and the function cannot run, when:

- `contract_version` is not one the host supports;
- a required field is missing, or a field has the wrong type;
- a field holds a value this contract version does not allow, such as a trigger
  kind unsupported by the declared version, a `write_target` unsupported by the declared version, an unknown
  grant, a limit above the contract maximum in §8, or any reserved field;
- `entry_point` does not resolve to a file inside the function directory.

Top-level fields this contract does not name are ignored, so that tooling may
add its own annotations. A field §4.2 lists as reserved is not unknown: it is
rejected, because accepting it silently would suggest a behaviour version 1
does not provide.

### 4.4 Enablement

Loading a manifest does not make it runnable. An operator enables a function,
and each grant it declares, explicitly in instance configuration. A function
that is not enabled, or that declares a grant the operator has not enabled, is
listed with its validation state (§11.2) and every invocation of it is
`rejected` (§11). Enabling a function is an operator action; a function cannot enable
itself or another function. An operator can also disable an enabled function at
run time (§11.1).

## 5. Invocation

### 5.1 Manual trigger

Version 1 has one trigger: an explicit, manual invocation through the host's
API (and any CLI built on it). The invocation names the function `id`, carries
an `input` object and, optionally, an `idempotency_key` and a `correlation_id`.

The invocation is authorized as the calling actor: the host evaluates the
caller's graph access through the existing authorization hook before the run
starts. A caller without read access cannot start any function, and a caller
without mutate access cannot start a function whose manifest declares
`graph:write`; such an invocation is `rejected`.

### 5.2 Envelope

The function receives one envelope, built by the host. It reuses the event
envelope from `EVENT_SUBSCRIPTIONS.md` (`schema_version`, `event_id`,
`event_type`, `occurred_at`, `origin`, `entity`) and adds an `invocation`
block:

```json
{
  "schema_version": "1.0",
  "event_id": "evt-…",
  "event_type": "function.invoke",
  "occurred_at": "2026-10-14T09:00:00Z",
  "origin": {
    "event_origin": "web-ui",
    "event_session_id": null,
    "event_correlation_id": "corr-…",
    "attribution": {"actor": {"…": "…"}, "scope": {"…": "…"}}
  },
  "entity": null,
  "invocation": {
    "contract_version": "1",
    "run_id": "job-…",
    "function_id": "recompute-derived-values",
    "function_version": "1.2.0",
    "trigger": "manual",
    "input": {"node_id": "…"},
    "idempotency_key": "…",
    "chain_depth": 0,
    "deadline": "2026-10-14T09:01:00Z"
  }
}
```

- `entity` is `null` for a manual invocation. Graph-change triggers (§12) fill
  it with declared, non-sensitive triggering entity fields from
  the event payload.
- `origin` describes **who started the run**. The origin the run's own writes
  carry is defined in §9.
- `deadline` is informative: the function may use it to stop early. The runner
  enforces the limit regardless (§8).
- Secrets resolved by the runtime never enter the envelope. For graph-change
  values, operators must mark sensitive schema paths and avoid declaring fields
  that contain secrets (§12).

### 5.3 Idempotency

A run is a durable job in the `ExecutionStore`
([`DURABLE_EXECUTION_CONTRACT.md`](DURABLE_EXECUTION_CONTRACT.md) §5). Its
idempotency key is `fn:<function_id>:<key>`, where `<key>` is the invocation's
`idempotency_key`, or a fresh id when none is given. An invocation that repeats
a key returns the existing run instead of starting a new one, in any state,
until retention purges that run. Callers that retry a manual invocation after a
network failure therefore pass the same key. A `rejected` run also holds its
key: after fixing the cause (for example, enabling the function), invoke with a
new key. The host validates the write target and session binding before replay; a
key previously used with a different target or session is refused. A graph-targeted
invocation carrying a session is refused before a run or key is recorded.

## 6. Broker protocol (ABI)

### 6.1 Transport

The function and the host speak **JSON-RPC 2.0 over the function process's
standard input and output**, one JSON object per line (newline-delimited, UTF-8).
Standard error is captured as the run's log (§11) and is never parsed as
protocol. This transport needs no network inside the isolation boundary and is
the same for every runtime and every runner.

### 6.2 Sequence

1. The runner starts the process. The host writes one notification:
   `{"jsonrpc": "2.0", "method": "invoke", "params": <envelope>}`.
2. The function sends zero or more **tool calls**, each a request:
   `{"jsonrpc": "2.0", "id": 1, "method": "tool", "params": {"name": "graph.search", "arguments": {…}}}`.
   The host answers each with a response carrying `result` or `error`, in the
   order of the requests. A function makes one call at a time; a request sent
   while another is unanswered is answered with the error `concurrent_call`.
3. The function ends with one notification:
   `{"jsonrpc": "2.0", "method": "result", "params": {"status": "ok", "output": {…}}}`
   or `{"jsonrpc": "2.0", "method": "result", "params": {"status": "error", "error": {"code": "…", "message": "…"}}}`,
   and then exits.

A process that exits without sending `result` fails the run with
`no_result`. Output on standard output that is not valid JSON-RPC, or a
message the sequence above does not allow, fails the run with
`protocol_error`. Anything after `result` is ignored. Run-level error codes are
listed in §11.

### 6.3 Tools in version 1

| Tool | Grant | Maps to |
|---|---|---|
| `graph.search` | `graph:read` | `search_graph` |
| `graph.get_node` | `graph:read` | `get_node_details` |
| `graph.get_related` | `graph:read` | `get_related_nodes` |
| `graph.find_similar` | `graph:read` | `find_similar_nodes` |
| `graph.add` | `graph:write` | `add_nodes` (nodes and edges) |
| `graph.update_node` | `graph:write` | `update_node` |
| `graph.attach_run_file` | `graph:write` | `add_node_attachment` (version 3 only, §12) |

Arguments and results follow the mapped MCP tool, with these restrictions.
Argument validation failures return `invalid_arguments`; endpoint resolution
failures return `tool_failed`:

- Each tool accepts only its documented arguments. Arguments that would change
  scope are rejected: a graph or session id, an event origin or correlation id
  (those come from the run, §3, §9), federation depth, and visualization
  actions.
- A function cannot set, change or clear a node's or edge's graph scope or
  provenance. The federation and provenance keys (`origin_graph_id`,
  `origin_node_id`, `federation_distance`, `is_federated`, `read_only`,
  `adopted_from` and the related keys) are refused at the top level of a node
  or edge and inside its `metadata`, and `metadata` must be an object; node ids
  in the reserved `federated::` namespace are refused, whether created, updated
  or used as an edge endpoint. Endpoint names are resolved under the storage
  lock; names resolving to federated reference nodes return `tool_failed` with
  the same message as missing or hidden endpoints. A local endpoint resolved
  by id or name, including a node created in the same call, is allowed; and
  `graph.update_node` changes `metadata` only
  with `metadata_merge: true`, so keys the function does not name are kept.
- Work per call is bounded: `limit` is an integer from 0 to 500 and `depth`
  from 0 to 3.

Deletion is not available in version 1 (§13).

### 6.4 Tool errors

A tool call the broker refuses returns a JSON-RPC error with the numeric
`code` `-32000` and a `data.code` that is one of:

| `data.code` | Meaning |
|---|---|
| `unknown_tool` | The tool does not exist in this contract version. |
| `grant_denied` | The function's enabled grants do not cover the tool. |
| `access_denied` | The run's actor may not perform this action on this graph. |
| `invalid_arguments` | The arguments failed validation, including a scope-changing argument. |
| `limit_exceeded` | The run has used its tool-call budget (§8), or a dry run its budget for writes (§11.2). |
| `concurrent_call` | A request arrived while an earlier one was unanswered (§6.2). |
| `tool_failed` | The underlying operation failed; `message` carries a sanitized reason. |
| `isolation_below_minimum` | The run does not meet a host tool’s minimum isolation level (version 8). |

A refused tool call does not end the run; the function decides how to react.

### 6.5 Host-registered tools (version 8)

A host may register named tools with `HostToolRegistry` and pass the registry to
`FunctionInvocationService`. Core registers none. Names consist of lowercase
identifier components separated by dots; the `graph` and `run_files` namespaces
are reserved. Duplicate registrations are refused. Each tool has the grant
`host:<tool-name>`, which the version 8 manifest must declare and the operator
must enable. Unregistered tools return `unknown_tool`; missing or revoked grants
return `grant_denied` on every call. Earlier contract versions cannot use them.

The host supplies a handler and may require `full` isolation (the default is
`degraded`). A handler receives only its call arguments and a bound scope with
run, function, correlation, workspace, graph and actor identifiers, and the
run's chain depth. The broker binds function causation context while the handler
runs; the handler must apply any additional authorization and attribution its
effects require. It
receives no authorization headers or process environment. The usual message and
call limits and tool-call records apply; handler exceptions are not exposed or
logged. Host tools do not enable raw network access or secret bindings for the
function; those capabilities remain reserved in §13.
Host handlers must bound their own execution time.

## 7. Grants and scope

### 7.1 Grants

| Grant | Allows |
|---|---|
| `graph:read` | The read tools in §6.3. |
| `graph:write` | The write tools in §6.3. Implies nothing about read; a function that writes usually declares both. |

A function's grants are the grants its manifest declares. Every declared grant
must be enabled by the operator before the function can run (§4.4); a tool call
covered by no declared grant returns `grant_denied`. Revoking a grant while a
run is in progress takes effect at that run's next tool call, which returns
`grant_denied`; later invocations are `rejected` until the grant is enabled
again.

### 7.2 Scope

A run acts on exactly one graph, the one the invocation targets, and as exactly
one actor, the one that invoked it. Every tool call is evaluated against both:
the broker checks the grant (§7.1) and then the actor's access through the
authorization hook, read or mutate, exactly as a direct request from that actor
would be checked. A function therefore never has more access than the person or
system that started it.

## 8. Limits

| Limit | Platform maximum | Behaviour when reached |
|---|---|---|
| Wall-clock time | **120 seconds** | The runner terminates the process. The run ends `timed_out`. |
| Memory | 256 MiB | Allocation beyond the limit fails, or the runner terminates the process. The run ends `failed` with `memory_exceeded`. |
| Working-directory bytes | 256 MiB | The supervisor terminates the run when a scan detects excess usage. The run ends `failed` with `disk_exceeded`. |
| Working-directory entries | 10,000 | As above, counting files, directories and other entries recursively, excluding the work directory itself. |
| Size of one file | 16 MiB | `RLIMIT_FSIZE` refuses further growth; the function may handle the resulting error. |
| Tool calls per run | 200 | Further calls return `limit_exceeded`. |
| Size of one tool call or response | 1 MiB | The call is refused with `invalid_arguments`, or the response is replaced by a `tool_failed` error. |
| Size of `result.output` | 256 KiB | The run ends `failed` with `output_too_large`. |
| Captured log | 256 KiB | Further log output is dropped and the truncation is recorded. |
| Concurrent runs per function | 1 | A further invocation is `rejected` with `busy`. |

- The maximums in this table are contract maximums. An operator may lower any
  of them for an instance; no setting raises one. These limits keep functions
  short, so that long-running work does not move into them.
- A manifest may set a lower value through `limits` (`timeout_seconds`,
  `memory_mib`, `max_tool_calls`). A value above the contract maximum rejects
  the manifest (§4.3). The limit a run gets is the smaller of the manifest
  value and the instance value.
- The memory limit may be enforced as a limit on the process's address space,
  or, for a runtime that reserves address space it does not use, as the
  runtime's own heap limit under a larger address-space ceiling.
  The helper library (§10) reports an allocation failure as a `result` with
  `status: error` and code `memory_exceeded`, which the host records as
  `failed` with `memory_exceeded`. A process that exits without a result after
  reaching the limit is recorded the same way wherever the runner can tell.
- Working-directory quotas default to the maximums above. The default runner
  accepts lower instance values through `HardenedSubprocessRunner`'s
  `max_disk_bytes` and `max_disk_files` constructor settings, validated at
  startup as positive integers no greater than the contract maximums. These
  are instance settings, not manifest `limits` fields.
  Each scan sums the larger of apparent size and allocated bytes for each
  entry, including directories, without following symbolic links. Scans also
  count unlinked regular files held open by the run and its descendants.
  Each inode counts once per scan, whatever its names and descriptors. The
  supervisor polls every 100 ms and checks again after termination; a detected
  quota violation takes precedence over a function's result. Each scan has a
  one-second deadline so it cannot indefinitely delay supervision or the final
  report. A directory listed but not scanned because it moved or was deleted
  during a scan causes a rescan; the scan remembers such directories by device
  and inode across up to five attempts, and treats one absent from two later
  rescans as deleted or moved out. If usage cannot be checked, including a scan
  timeout or directories still missed after every attempt, the run is
  terminated and fails with `disk_check_failed`.
  Polling is best-effort: usage may overshoot between scans. Transient files
  closed between scans, memory-mapped files, and FIFO or pipe transfers may
  escape accounting; unlinked regular files the run still holds open are
  counted once per inode. The scan cannot be complete against a function that
  times renames to race it: an entry or directory moved into an
  already-scanned directory before the scan reaches it is not counted by that
  scan, and a missed directory whose inode number is reused by a new directory
  counts as scanned.
  The 16 MiB per-file limit remains in force. Operators should also cap the backing
  container/host storage (see [Deployment Guide](DEPLOYMENT_GUIDE.md#user-function-temporary-storage)).
- Termination is forced. The runner does not wait for the function to clean up,
  and writes the function made before it was terminated stay in the graph.
  Functions that make several writes should make them idempotent, so that a
  second run repairs what a terminated run left behind.

## 9. Attribution and loop prevention

Every write a run makes carries an event context set by the host:

- `event_origin` = `function:<function_id>@<function_version>`;
- `event_correlation_id` = the run's correlation id: the invocation's, when it
  carried one, otherwise a new id;
- `event_session_id` = `null` in version 1;
- `attribution` = the invoking actor and scope.

Graph-change triggers follow these loop prevention rules:

- **Self-exclusion is mandatory.** A function is never triggered by an event
  whose origin is its own `function:<id>@…`. Unlike event subscriptions, where
  self-exclusion is opt-in, this is not configurable.
- **Chain depth is bounded.** A run started by an event that another function
  run caused gets `chain_depth` = the causing run's depth + 1. The host refuses
  to start a run whose depth would exceed the instance limit (default 3), and
  records the refusal.
- **Correlation is forwarded, not regenerated**, so a chain of runs can be
  traced through one id (as in `EXTERNAL_ADMIN_AND_AUTOMATION_SEAMS.md`).

For manual, webhook and schedule triggers, `chain_depth` is always 0. The rules are
part of this version so that the trigger slice implements them, not designs them.

## 10. Runtimes

The protocol in §6 is language-neutral. Version 1 names two runtimes:

| `runtime` | Entry point | Notes |
|---|---|---|
| `python` | A `.py` file run with the runner's Python interpreter. | First runtime implemented. |
| `node` | A `.js` or `.mjs` file run with the runner's Node.js. | Contracted here; implemented in a later slice. A host without it rejects `node` manifests as unsupported. |

A thin helper library per runtime hides the protocol. The function only writes
a handler:

```python
from communityoverview_function import run

def handle(envelope, tools):
    node = tools.graph.get_node(node_id=envelope["invocation"]["input"]["node_id"])
    # … compute …
    tools.graph.update_node(node_id=node["id"], updates={"metadata": {"derived": 42}})
    return {"updated": [node["id"]]}

run(handle)
```

The helper library is part of the open core. Third-party dependencies of a
function are outside this contract: version 1 runs a function with only its
own source files and the helper library on its module path. How a later
version installs dependencies is an isolation decision (§13).

## 11. Run records

A run is an `ExecutionJob` with `kind = function`, recorded in the run-history
store that agent runs use, with the same retention. Like an agent run record,
it is history, not queued work: it is enqueued already `RUNNING` when the run
starts and is never claimed, leased or reclaimed by a worker. That store's
retry policy allows one attempt, so a run is executed at most once: there is
no automatic retry in version 1, and a host crash never re-executes a run whose
writes may already have landed. A record a crash leaves `RUNNING` is closed by
the run-history retention sweep, which abandons it with a fixed reason.

The run record exposes:

| Field | Meaning |
|---|---|
| `id` | Run id (`job-…`). |
| `function_id`, `function_version` | What ran. |
| `trigger` | `manual` in version 1; `manual` or `webhook` in version 2. |
| `status` | `running`, `succeeded`, `failed`, `timed_out`, `cancelled` or `rejected`. |
| `error` | For `failed` and `rejected`: a code and a sanitized message. |
| `output` | The validated `result.output`, for `succeeded`. |
| `correlation_id`, `origin`, `actor` | Who started it and the id its writes carry. |
| `tool_calls` | The count, and per call the tool name, outcome and duration, without arguments or results. |
| `usage` | Wall-clock time and peak memory, where the runner can measure it. |
| `isolation` | The runner's isolation level and, at `degraded`, the missing controls (§3.1). |
| `log` | The captured standard error, truncated per §8. |
| `created_at`, `started_at`, `finished_at` | Timestamps. |

Status meanings:

- `rejected`: the run never started, because the manifest failed validation, the
  function or one of its declared grants is not enabled, the invoking actor
  lacks the required access, the input failed `input_schema`, another run of
  the function is in progress, the runner's isolation level is below the
  instance minimum, the chain-depth limit was reached, or an operator control
  (§11.1) holds the function.
- `failed`: the function returned `status: error`, exited without a result,
  broke the protocol, exceeded memory or disk quotas, or produced output that
  is too large or fails `output_schema`.
- `timed_out`: the wall-clock limit was reached.
- `cancelled`: the run was cancelled (§11.1). Cancelling a running run
  terminates its process as in §8; writes already made stay. A cancelled run
  has no `error`.

The host adds no secret value, credential or token to a record, and replaces
those it recognizes in what the function reports with `[redacted]`:

- in `log`, `output` and `error`, every value of at least 8 characters that the
  host's environment holds under a credential name (one with a word such as `KEY`,
  `TOKEN`, `SECRET`, `PASSWORD` or `DSN`), as the password in a URL or in a
  `password=` field of a libpq connection string, also as written in JSON or a URL
  (each run of backslashes in it written either with backslashes or
  percent-encoded throughout);
- in `log` and `error`, also text shaped like a credential: PEM private keys, JSON
  web tokens, common API key formats, and a password or long user name in a URL;
  `Bearer` and `Basic` values with a digit or `=` in them; and the rest of the line
  after `Authorization:` where it holds a digit or `=`, or is only a `Bearer` or
  `Basic` value.

Where a log or an error was cut off, an ending of at least 4 characters that could
be the start of such an environment value goes too. `output_schema` is checked
before this. A secret that the function has encoded or split, or that is not in the
host's environment and, in `log` and `error`, has no such shape, is not recognized.
A function must therefore not report secrets. Tool arguments and results are not
recorded, because they may hold graph content the run record's readers should not
see.

Run-level error codes are a closed set:

| Status | Code | Cause |
|---|---|---|
| `rejected` | `invalid_manifest` | The manifest failed validation (§4.3). |
| `rejected` | `not_enabled` | The function or one of its declared grants is not enabled (§4.4). |
| `rejected` | `access_denied` | The invoking actor lacks the access §5.1 requires. |
| `rejected` | `invalid_input` | `input` failed `input_schema`. |
| `rejected` | `chain_depth_exceeded` | The chain-depth limit was reached (§9). |
| `rejected` | `busy` | Another run of the same function is in progress (§8). |
| `rejected` | `disabled` | An operator has disabled the function at run time (§11.1). |
| `rejected` | `circuit_open` | The function's circuit is open for this trigger (§11.1). |
| `rejected` | `isolation_below_minimum` | The runner's isolation level is below the instance's `isolation_minimum` (§3.1). |
| `failed` | `function_error` | The function returned `status: error`; its code and message are kept, sanitized. A result with code `memory_exceeded` is recorded as `memory_exceeded` instead (§8); the code is reported by the function's own process. |
| `failed` | `runner_lost` | The runner lost control of the run, for example because its supervisor process died (§3.1). |
| `failed` | `no_result` | The process exited without sending `result`. |
| `failed` | `protocol_error` | The function broke the protocol (§6.2). |
| `failed` | `memory_exceeded` | The memory limit was reached (§8). |
| `failed` | `disk_exceeded` | A scan detected excess working-directory bytes or entries (§8), regardless of any result the function sent. |
| `failed` | `disk_check_failed` | Working-directory usage could not be checked within the scan deadline (§8); the run was terminated. |
| `failed` | `output_too_large` | `result.output` exceeded its limit (§8). |
| `failed` | `invalid_output` | `result.output` failed `output_schema`. |
| `timed_out` | `timeout` | The wall-clock limit was reached (§8). |

The store's states and methods do not change. In the run-history store:

- `succeeded` is `SUCCEEDED`, recorded with `complete`;
- `failed` and `timed_out` are `DEAD_LETTER`, recorded with `fail`, whose
  `error` (stored as `last_error`) starts with the code (`timeout: …`). The
  run-history view reads the code from that prefix to tell `timed_out` from
  `failed`;
- `rejected` and `cancelled` are `CANCELLED`, recorded with `cancel`, whose
  `result` keeps the outcome and code.

### 11.1 Operator controls

These controls belong to the host. They apply to every contract version, no
manifest can set or avoid them, and their state survives a restart.

- **Cancellation.** The actor who started a run, or an administrator, can cancel
  it while it runs. The host terminates the process and everything it started,
  as for a timeout. A tool call already being served completes; no later call
  has any effect. A result the function sent before it was stopped stands, and
  the run then ends with that result's status. Only the process that runs the
  function can cancel the run.
- **Disablement.** An administrator can disable a function at run time. Its
  running runs are cancelled, new invocations are `rejected` with `disabled`,
  its webhook answers as if webhooks were off, and schedule slots and graph
  changes that occur while it is disabled are not queued. Deliveries queued
  earlier are rejected when they come due, and rejection is final. When it is
  enabled again its latest missed schedule slot runs, as after downtime.
- **Circuit breaker.** After a number of consecutive `failed` or `timed_out`
  runs (5 by default) from one automatic trigger kind (`webhook`, `schedule` or
  `graph_change`), the circuit for that function and trigger kind opens for a
  cooldown (300 seconds by default). Webhook invocations are then `rejected`
  with `circuit_open`. Queued graph-change deliveries stay queued, using no
  attempt. Afterwards a retry runs in due order, but those not yet attempted run
  after newer deliveries, as the rate budget those leave allows, so they can
  arrive out of order. One that came due more than 15 minutes ago no longer
  yields and runs in due order within the function's budget, so newer
  deliveries at the rate limit cannot hold it back indefinitely. While held
  deliveries use up that budget, newer graph changes join them and a due
  schedule slot waits, so a later slot can supersede it. Schedule slots stay
  queued too, but as after downtime only the latest due slot then runs. After
  the cooldown runs are admitted again: a
  success closes the circuit, and one more failure opens it for another
  cooldown. `rejected` and `cancelled` runs do not count, and neither do manual
  runs, which an open circuit does not hold. An administrator can reset the
  circuit.

An administrator here is a caller the authorization hook allows to administer
every graph the function is bound to, including the graph of its webhook token,
or the instance's own graph when it is bound to none. An operator with access to
the host can also disable a function and reset its circuit there. The host keeps
the latest 50 control actions of each kind per function with their actor, reason
and time.

### 11.2 Validation, dry runs and replay

These too belong to the host and apply to every contract version. "Administrator"
means the same as in §11.1.

- **Validation.** An administrator can list every installed or enabled function
  with its state: `invalid` with the reason the manifest failed (§4.3),
  `not_enabled` with the grants that are missing, `disabled` (§11.1) or `ready`.
  Unless `invalid`, it also shows whether an empty input is accepted, which is
  what a schedule slot or graph change gives it. An `input_schema` that refers to
  a definition it does not have is `invalid` when an empty input reaches the
  reference; otherwise only an input that reaches it is rejected.
- **Dry run.** The host runs the function as usual but makes none of its writes.
  A write call passes the same grant, argument and access checks, and is then
  answered as if it had succeeded. Only the form and limits of each node and edge
  are validated: a conflict with the schema, with the rules for system node types
  or with what the graph holds, such as a missing endpoint or a failed
  `expected_revision`, is not found. The answer holds `success`, the ids and the
  nodes and edges, whose `revision` does not advance, and no other field. A later
  write can build on the change, but a read does not show it. Host tools and
  `graph.attach_run_file` fail with `tool_failed`, and so does a write whose text
  is not valid Unicode. The response lists the write calls that would have been
  made; past 4 MiB of arguments, further writes fail with `limit_exceeded`. The
  run record is marked `dry_run` and does not hold that list. The run has its own
  correlation id and no idempotency key. The function is not told that the run is
  a dry run, and network or file access that its isolation leaves open (§3.1) is
  not simulated.
  - A `manual` dry run needs the access that invoking a graph-targeted function
    needs, also when the function targets a session. For another
    trigger the caller must be an administrator, and the run acts with the
    caller's own access, confined to the graph the trigger is bound to. A
    `graph_change` dry run takes either an `entity` written by the caller, which
    is delivered as given, or a captured delivery, which is filtered as its
    replay would be now. A session-targeted function has only a `manual` dry run.
  - It never uses a staged session. It is `rejected` for a function that is not
    enabled or is disabled. An open circuit and the webhook switches do not hold
    it, and its outcome does not count toward the circuit. It counts as the
    function's one running run (§8).
- **Replay.** An administrator can list the graph-change deliveries the host
  still keeps, without the graph content they captured, and replay one that ended
  as `dead_letter` or `cancelled`. The replay is a new delivery of the same
  captured change with its own attempts, each filtered by the manifest and schema
  of that moment; the original keeps its record. Repeating
  the request returns the same replay, so a delivery is replayed at most once; to
  try again, replay the replay. The rate limit delays a replay and never skips it.
  A replay, and a replay of it, is deleted 30 days after the original delivery
  captured the change, so replays do not keep captured content longer; one still
  running then loses its captured content and keeps only its record. A delivery
  whose captured content an actor erasure removed is skipped and cannot be dry-run
  or replayed.
  A function that ran and failed may already have made some of its writes, and
  a replay makes them again unless the function guards against that. Schedule slots
  cannot be replayed.

## 12. Compatibility

- `contract_version` is a single integer string. A host lists the versions it
  supports and rejects others. The text of a contract version does not change
  once a host implements it, so two hosts that support the same version accept
  and run the same manifests the same way. Until a host implements a version,
  its text may be amended in place.
- Once a version is implemented, any change to what a manifest may contain or
  what a run may do, including
  enabling a capability reserved in §13, is a new contract version.
- A new version is **additive** when every manifest valid under the previous
  version is valid under it and behaves the same: adding a tool, a grant, a
  trigger kind, a `write_target` value or an optional field. A host that
  supports an additive version also accepts manifests that declare the
  versions before it.
- Removing or changing the meaning of a field, a tool, a grant or a status is
  **breaking**. A host may support more than one breaking line at a time.
- The envelope's `schema_version` follows `EVENT_SUBSCRIPTIONS.md`; the
  `invocation` block follows `contract_version`.

### Version 2: inbound webhooks

Version 2 adds `triggers[].kind = "webhook"` to version 1. Each function has
one bearer token bound to a graph, shown only when minted or rotated and stored
as a hash. `POST /functions/{id}/webhook` accepts this token only in the
Authorization header and a JSON input object up to 64 KiB. It uses the token's
graph and the `function_webhook` system actor with the function id. The instance
switch and graph-admin function switch must both be enabled. A separate
admin-controlled write switch allows graph writes and trusts the external caller;
otherwise the broker denies `graph:write`. Existing grants and graph authorization
still apply. A function accepts at most 60 webhook requests per minute. The route
uses `Idempotency-Key` and the normal single-run and timeout limits. Uploaded
attachment references in input do not grant access to attachments. Multipart
upload and HMAC authentication are not supported by this version.

### Version 3: webhook files and attachment writes

Version 3 adds multipart webhook inputs and the `run_files.list` and
`run_files.read` tools. These expose only the current run's files, as untrusted
content, without requiring a graph grant; actor authorization still applies.
Files are temporary and are removed when the run ends. `run_files.read` uses
the attachment type policy and extraction limits.

`graph.attach_run_file(node_id, file_id)` attaches a current run file to a
node through the normal attachment upload path, including its authorization,
type policy and limits, and is refused unless the instance allows attachment
writes (`ATTACHMENT_CONTENT_ACCESS=read_write`). It requires `graph:write`, including the webhook's
per-function write switch, and is recorded in the run's tool calls and the
attachment audit. Attachment content remains untrusted. File ids are scoped
to the run; filesystem paths and files belonging to another run are not accepted.
Accepting files into a run does not require the write switch.

### Version 4: session-staged writes

A manifest may set `write_target` to `"session"`. The host binds the staged
session from the authenticated invocation request context; function arguments
and output cannot select or change it. Admission requires an existing staged
session and authorization to write in it. The broker acts in that session for
all graph calls, and every staged entry records the function id and version,
run id and correlation id. The main graph changes only through the session's
existing review and merge path. Attachment writes cannot be staged and are
refused for session-targeted runs. Webhooks do not bind a session and therefore
cannot invoke a session-targeted function.

### Version 5: schedule slots and retries

Version 5 adds `{"kind": "schedule", "interval_seconds": 60}`; the interval
is an integer from 1 to 86400 seconds. The optional `retry` object contains
`max_attempts` (integer 1–10), `base_seconds` (0–86400), `factor` (1–10),
and `max_seconds` (0–86400). Backoff after attempt N is
`min(base_seconds * factor ** (N - 1), max_seconds)`. Without `retry`, a
failed slot is attempted once. Only confirmed failed or timed-out attempts
are eligible for retry; rejected attempts are terminal. Each attempt is a
separate run, with the slot correlation id and depth zero. A successful slot
never runs again. Slot identities are retained separately from run history.
An attempt with an uncertain outcome after a crash is not automatically reclaimed.
Schedule triggers require the graph write target; a session-targeted manifest
cannot declare a schedule trigger.

The ledger admits at most 60 scheduled attempts per function per rolling minute by
default; a rate-limited initial slot is recorded as skipped. A retry waits pending
until budget is available. On recovery the latest due initial slot per function is selected,
and older due slots, including those subsequently queued through the recovery
time, are recorded as skipped. Pending retries remain independent.

The application scheduler discovers enabled functions with configured graph bindings.
Fire times are aligned to the Unix epoch at the declared interval; each poll
generates only the latest due slot. The scheduler starts and stops with the
application and uses a graph-bound `function_schedule` system actor.

### Version 6: graph-change triggers

Version 6 adds `{"kind": "graph_change", "node_types": ["Task"],
"fields": ["metadata.status"], "before": {"metadata.status": "open"},
"after": {"metadata.status": "done"}}`. `node_types` and `fields` are
nonempty lists. Fields and predicate keys are dot-separated paths into the
node snapshots. At least one listed field must change, and all optional
`before` and `after` equality predicates must match. A missing path is distinct
from null. Creates and deletes match when a listed field changes between absent
and present; edge events do not match. The trigger requires a graph target and the `graph:read` grant. Fields and
predicate paths may not overlap a schema-sensitive path, including its parents
and descendants; triggers are checked against the current schema at delivery.
A queued event whose trigger has changed since it was queued is matched again
only when every path the changed trigger reads lies within a declared path the
stored projection holds whole (no omitted sensitive part at, above or below it);
otherwise it is skipped with reason `trigger_changed`.

The invocation entity carries the entity kind, id, type and `changed_fields`
(dot-separated names of changed paths, stopping at sensitive paths). Its `data.before`, `data.after` and
`data.patch` contain only paths declared in the matching triggers' `fields` or
predicate keys. Values are preserved, except that paths listed in the node type's
schema `sensitive_fields` are omitted, including from declared parent objects.
Operators must mark sensitive paths and avoid declaring fields containing secrets.
The projection is applied before persistence. Both present snapshots must have
an origin graph tag matching the bound graph; untagged snapshots are excluded.
Self-originated writes are excluded across all
versions of the same function. A function-origin event forwards its correlation
id and increases the causing run's depth by one. Agent-origin events also
increase the causing event's depth by one; other events start at depth zero.
Admission records refusals above the configured depth limit. One event has one
durable delivery identity per function, retained independently of run history.
A delivery that has finished (succeeded, dead-lettered or skipped, including
rate-limited) is deleted with its identity 30 days after it finished, a replay
30 days after its original captured the change (§11.2); pending, running and
uncertain deliveries are kept. Actor erasure (`backend/service/actor_erasure.py
--schedule-ledger-db`) removes the captured content of every delivery holding
the erased actor id as a value. Only events emitted by writes on the
instance that runs the scheduler are delivered: changes reported from another
writer (`external-change`) carry no reliable causation and never trigger a function.
Graph events use the same retry policy, rate budget and delivery ledger as
schedules; triggers without batching deliver each matching event individually. Enabled functions use the configured schedule graph binding and
are restricted to events in that graph.

### Version 7: graph-change batching

A graph-change trigger may opt in by declaring both integer fields
`debounce_seconds` (1–300) and `batch_size` (1–100). A batch closes when
its fixed window from the first event elapses or it reaches its declared size,
whichever comes first. Further events start another batch. An open batch is
persisted and remains eligible for delivery after restart.

The invocation `entity` is `{"events": [{"event_id": "...",
"correlation_id": "...", "entity": {...}}]}`. Each inner entity has the
version 6 projected shape, except sensitive changed-field names are omitted.
Only declared values are persisted, and no batch summary contains sensitive
paths. The run record includes all member correlation IDs in `correlation_ids`.
While its batch is retained, each event belongs to at most one durable batch per
function; the batch has one stable delivery identity independent of run history.
Batches follow the version 6 retention rule: a finished batch is deleted with its
member event identities 30 days after it finished, after which a re-seen event
may join a new batch; pending, running and uncertain batches are kept. The existing retry and
rate-limit rules apply to the batch. Self-origin events are excluded before
batching; its chain depth is the maximum derived member depth and the normal
admission limit applies. Triggers without these fields retain version 6 behavior.

## 13. Reserved for later versions

These are deliberately outside version 1. Each is listed with the field or rule
already reserved for it, so that adding it is an additive contract version
(§12) instead of a redesign.

| Capability | Reserved now | Constraint already fixed |
|---|---|---|
| Deletion | grant `graph:delete` | A separate grant, never implied by `graph:write`. |
| Outbound network | `egress`, a broker HTTP tool | Through the broker only, with a per-function allowlist and the existing SSRF guard; never raw sockets. |
| Secrets | `secrets` | References resolved by the broker at the point of use through the `SecretProvider` seam; never placed in the envelope, the environment of the function process, logs or run records. |
| Third-party dependencies | — | Decided with the isolation runtime. |
| Hosted management | — | Workspace-scoped storage, quotas and administration belong to a hosted layer, outside this repository. |

The isolation runtime itself (hardened subprocess, container, microVM or
WebAssembly) is not chosen by this contract; ADR 0012 picks the default runner.
Every runner must satisfy §3, report its level per §3.1, and enforce §8.
