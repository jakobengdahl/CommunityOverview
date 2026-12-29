# Collaboration Session Write-Path Inventory

**Status:** Reference inventory, verified against the code on `main` as of
2026-12-06. It lists every path that changes a collaboration session, and
every read whose answer depends on data held only in one process. It is
groundwork for running several server instances against one session, and it
describes the code as it is now. §1-§8 describe the paths; §9 records how the
owner-routing seam intercepts them, and §10 how their writes are fenced.
Parent design: [`MULTI_USER_SESSIONS_DESIGN.md`](MULTI_USER_SESSIONS_DESIGN.md)
(§9 catalogues the extension seams).

Paths are given as `file:function`. Line numbers are left out because they
drift.

## 1. The write primitives

Every sequenced session mutation (one that gets a `seq`) ends in
`SessionStore.apply_state_op` (`backend/core/session_store.py`). That call checks the op, changes
`session.state` (or the name or description), increments `session.seq`, stamps
the op with that seq, adds it to the per-session ring buffer and, when asked,
appends an activity record. Three kinds of caller drive it. Each one
persists the result and publishes it on the bus, but not all of them make the
publish depend on the persist: `announce_layer_change` logs a failed
`store.persist` and still publishes the op, so subscribers can see a seq that
was never durably written. Unsequenced mutations do not go through
`apply_state_op` at all: the rows marked **bypass** below (creation, copy and
capture, delete, actor erasure via `_erase_actor_in`, the ephemeral bus
events), and the presence roster, selection claims and edit leases, which
`apply_ops`, the stream handler and the disconnect path change in memory and
publish without a seq (§2, §5).

| Primitive | Serialisation | Persist | Broadcast | Rollback on failure |
|---|---|---|---|---|
| `SessionManager.apply_ops` (async) | Holds the per-session `asyncio.Lock` (`_lock`), plus the `store.writing` marker | `_persist_uncancellable` → `store.persist_snapshot` in an executor thread | `bus.publish` per op, after persist, in arrival order | state, seq, name, description, updated_at, activity log, deleted-id memory, ring |
| `SessionManager._apply_op_sync` (sync) | Never awaits. Callers refuse with `LayoutBusy` while `_lock` is held. Runs inside `store.writing` | `store.persist` on the calling thread | `store.after_commit(broadcast)` | same set as `apply_ops` |
| `stage_graph_change`, `announce_layer_change` (direct `apply_state_op`) | Refuse while `_lock` is held; inside `store.writing` | `store.persist` | `bus.publish` or `after_commit`; `announce_layer_change` publishes even when persist fails | none |
| `get_or_create(initial_op=…)` (direct `apply_state_op`) | Does not check the per-session `_lock`; the initial op runs in the store creation transaction for a newly created session | create's `backend.save` | `bus.publish` via `after_commit` | Backend-dependent; file and in-memory transactions do not roll back a save if an immediate publish fails, so the session can remain present |

**Legend for "State touched":** **seq**: `session.seq`. **state**: the
persisted document (`state`, `name`, `description`, `activity_log`).
**ring**: the per-session op ring (`SessionStore._rings`, 500 ops).
**roster**: `PresenceRegistry`. **claims** and **leases**: `ClaimMap` and
`LeaseMap`. **persist**: a write to the session persistence backend. **bus**:
a publish on the `SessionEventBus`. **graph**, **layer** and **files** mean
writes outside the session document: the graph store, the staged-change layer
store, and attachment or other files. **mem**: other in-process memory, such
as the cache, the deleted-id memory, token buckets, the legacy registry or
auto-add rules.

**Route** column values: **apply_ops**, **sync** (through `_apply_op_sync`),
**direct** (calls `apply_state_op` itself) and **bypass** (changes session
data or persistence without any of the three).

## 2. In-process state the paths depend on

All of this lives in one process and is lost on restart. Nothing here is shared
between instances today.

| Holder | Data | Where |
|---|---|---|
| `SessionManager._locks` | per-session `asyncio.Lock`; `.locked()` is the `LayoutBusy` test | `session_manager.py` |
| `SessionStore._sessions` / `_rings` | cached `Session` objects (whose `seq` is the next sequence source) and op rings | `session_store.py` |
| `SessionStore._writers` / `_after_write` | the `writing` marker read by the shape library, and callbacks deferred until a write ends | `session_store.py` |
| `Session._deleted_annotation_ids` | the last 200 deleted annotation ids, which keep a create retry from bringing one back. Not persisted | `session_store.py` |
| `SessionManager._bucket`, `_lookup_bucket`, `_image_bucket`, `_mcp_bucket` | token buckets; keys are dropped after 1 h idle, checked when a token is spent | `session_manager.py` |
| `SessionManager._pending_pushes` | queued `push_command` tasks waiting behind a batch | `session_manager.py` |
| `InProcessEventBus._subscribers` | per-subscriber `asyncio.Queue` (1000); when full, the queue is dropped and the subscriber gets `resync` | `session_hub.py` |
| `PresenceRegistry` | roster, reference-counted per `client_id`, plus colours | `session_hub.py` |
| `ClaimMap` / `LeaseMap` | selection claims and edit leases, 30 s TTL, pruned lazily when read or written. No timer, and no event is sent when one expires | `session_hub.py` |
| `SessionRegistry` (legacy push channel) | per-session command queue, consumer count, trigger token, `last_seen` | `session_registry.py` |
| `SessionAutoAddRegistry` | auto-add rules keyed by session | `session_auto_add.py` |
| `WriteModes` / layer store | staged-session record and staged entries. These are **persistent**, in the graph backend, and listed here because session paths write them | `write_modes.py`, `layer_store.py` |

On the PostgreSQL session backend (`postgres_session_store.py`), every
`save` and `delete` is conditional on `row_version`. A stale cache gets
`SessionWriteConflict`, the store evicts the cached copy (`_evict`, which
drops the ring and publishes `resync`), and LISTEN/NOTIFY peer events evict
copies that another instance has written (`_peer_changed` and
`_peers_unknown`). The file backend has no version check.

## 3. REST routes

All routes are under `config.api_prefix` (default `/api`), in
`backend/service/rest_api.py` → `_register_session_endpoints`, unless noted.

| Route | Handler → manager call | State touched | Route |
|---|---|---|---|
| `POST /sessions` | `create_session` → `SessionManager.create_session` | persist (new doc), layer (`record_staged` when staged) | bypass (create, no op) |
| `POST /sessions/{id}/copy` | `copy_session` → `copy_session_async` → `_copy_session` | reads source state under `_lock`; persist (new doc); layer (`record_staged`, `layer_store.stage` copies); auth-hook side effect (`assign_access`) | bypass (create, no op) |
| `POST /sessions/{id}/save-view` | `save_session_view` → `session_capture.save_session_view` → `SessionManager.save_session_view` | reads source at `expected_revision` (`capture_source` refuses while `_lock` is held); persist (new doc); layer; auth hook; on failure `store.delete` | bypass (create, no op) |
| `POST /sessions/{id}/templates` | `create_template_route` → `templates.save_template` → `capture_template` → `capture_source` | reads session under `store._lock` and the backend transaction; writes the template store only | read |
| `PATCH /templates/{id}`, `DELETE /templates/{id}` | `templates.update_template` / `delete_template` | template store only; `update_template` takes `store._lock` | n/a (no session write) |
| `POST /sessions/{id}/insert-template` | `insert_template_route` → `templates.insert_template` | seq, state, ring, persist, bus. In copy mode also graph (`service.add_nodes`, staged or direct) and layer. On failure: `session.__dict__` restore, `store.restore_ring`, `store.persist`, `layer_store.discard`, graph `delete_nodes` | sync (`manager._apply_op_sync`, called directly) plus bypass for the rollback |
| `GET /sessions` | `list_sessions` → `store.list_meta` | read: backend meta merged with cached sessions | read |
| `GET /sessions/{id}` | `get_session` → `check_lookup_rate`, `get_session`, `describe`, `roster` | read: cache, roster, lookup bucket | read (in-process) |
| `PATCH /sessions/{id}` | `rename_session` → `set_write_mode` (async, under `_lock` → `_set_write_mode` → `_apply_op_sync`) and `rename_session` → `get_or_create(initial_op)` or `apply_ops` | seq, state, ring, persist, bus; layer (`record_staged`); `_bucket` | apply_ops / sync / direct (materialise) |
| `DELETE /sessions/{id}` | `delete_session` (under `_lock`) → `_retire_for_delete`, `store.delete` | persist (delete), layer (`retire`), bus (`session_deleted`). Cache and ring are dropped | bypass (no op) |
| `POST /sessions/{id}/ops` | `apply_session_ops` → `apply_ops` | seq, state, ring, persist, bus, claims, leases, `_bucket` | apply_ops |
| `POST /sessions/{id}/summon` | `summon_session_viewport` → `summon_viewport` | bus only (`viewport_summoned`, not sequenced); reads roster; `_bucket` | bypass (ephemeral) |
| `POST /sessions/{id}/annotations/image` | `ingest_session_image` → leases pre-check (`leases.snapshot`), image fetch and optimise, `upsert_image_annotation` | seq, state, ring, persist, bus; reads leases; `_image_bucket` | sync |
| `POST /sessions/{id}/undo`, `/redo` | `undo_session_action` → `undo_last_action` / `redo_last_action` → `_replay_action` | seq, state, ring, persist, bus; activity-record flags and appearance history changed in place; deleted-id memory; reads leases; `_bucket` | sync (plus record edits around it, under `store.writing`) |
| `GET /sessions/{id}/activity` | `get_session_activity` → `list_activity` | read: cached activity log | read |
| `GET /sessions/{id}/staged` | `service.get_staged_changes` | read: layer store | read |
| `POST /sessions/{id}/staged/merge` | `service.merge_staged_changes` → `check_layer_op`, `storage.apply_session_merge`, attachment quarantine and delete, `announce_layer_change` | graph, layer, files; then seq, state, ring, persist, bus | direct (after a bypassing commit) |
| `POST /sessions/{id}/staged/discard` | `service.discard_staged_changes` → `check_layer_op`, `_discard_in_view` (`layer_store.discard`), `announce_layer_change` | layer; then seq, state, ring, persist, bus | direct (after a bypassing commit) |
| `GET /sessions/{id}/stream` | `stream_session` → see §5 | roster, bus, claims, leases, ring | stream |
| `POST /nodes`, `PATCH /nodes/{id}`, `DELETE /nodes`, `POST /nodes/archive`, `POST /edges`, `PATCH /edges/{id}`, `DELETE /edges/{id}`, `POST /edges/archive` | `GraphService._write` → `SessionGate.for_write`. When the bound session is staged: `StagedWrite._commit` → `stage_graph_change` | `for_write` first resolves the mode (§7, `SessionGate._mode`) and, for a direct session, compares `expected_session_seq` with the cached `session.seq`. Staged session: layer, then seq, state, ring, persist, bus. Direct session: graph, plus the `node.create` event that can feed the auto-add reactor (§6) | direct (staged) / none, or sync via auto-add (direct) |
| `POST /federation/adopt` | `adopt_federated_node` → `GraphService._write` → `mutations.adopt_federated_node` | as the graph-write row above. The node is **not** added to the canvas; the client does that | direct (staged) / none |
| `POST /shape-library`, `PUT` / `DELETE /shape-library/{key}` | `_library_write` → `ShapeLibrary.put` / `delete` → `_mutate` | library file; `publish_library_invalidation` publishes `library_invalidated` to each session that references the key (not sequenced) | bypass (ephemeral bus) |

Import routes are registered in `rest_api.py:_register_import_endpoints` under
`config.api_prefix`. They do not reconcile `node_refs` or staged layers;
`event_session_id` only tags the embedding job.

| Route | Handler → service call | State touched | Route |
|---|---|---|---|
| `POST /import` | `import_graph` → `GraphService.import_graph` → `storage.replace_all_nodes_and_edges` | graph replacement and embedding job; no graph events | bypass (no session write) |
| `POST /import/archive` | `import_graph_archive` → `GraphService.import_graph_archive` → `storage.replace_all_nodes_and_edges` | graph replacement and embeddings; no graph events | bypass (no session write) |
| `POST /import/merge/preview` | `preview_merge_import` → `GraphService.preview_merge_import` | graph read only; no write | read |
| `POST /import/merge` | `commit_merge_import` → `GraphService.commit_merge_import` → `storage.apply_import_merge` | graph and embedding job; each created node emits `node.create`, which can match an auto-add rule and trigger `_push_to_session` (§6): seq, state, ring, persist, bus | bypass (graph), then sync / direct (auto-add) |

`backend/api_host/session_stream.py` holds the legacy MCP-push routes, at
the root rather than under `/api`:

| Route | Handler | State touched | Route |
|---|---|---|---|
| `GET /sessions/{id}/stream` | `session_stream` → `SessionRegistry.stream` | mem: registry queue, consumers, `last_seen`; lookup bucket | n/a (no session write) |
| `POST /sessions/{id}/trigger-token` | `mint_pulse_trigger_token` | mem: registry token | n/a |
| `POST /sessions/{id}/pulse` | `pulse_node` → `session_registry.verify_trigger_token` (in-process token), `session_registry.push_command`, then `SessionManager.push_command` | mem: registry queue; bus (`command`) when the session exists. The `node_pulse` command has no `result`, so `_apply_command_membership` returns without a session mutation | bypass (ephemeral) |
| `POST`, `GET`, `DELETE /sessions/{id}/auto-add-agents…` | `create_auto_add_agent`, `list_auto_add_agents`, `delete_auto_add_agent` | mem: auto-add rules, registry entry | n/a |

## 4. MCP tools

All tools are in `backend/service/mcp_tools.py`, registered under their
function names.

| Tool(s) | Manager call | State touched | Route |
|---|---|---|---|
| `apply_visualization_layout` | `apply_layout` | seq, state, ring, persist, bus, `_mcp_bucket` | sync |
| `add_nodes_to_session` | `consume_mcp_rate_budget` → `add_node_refs` | same | sync |
| `remove_nodes_from_session` | `remove_node_refs` | same | sync |
| `create_sticky_note`, `create_annotation`, `duplicate_annotation`, `create_group_annotation` | `upsert_annotation` | same, plus reads leases (`_reject_if_leased`) | sync |
| `create_image_annotation` | `fetch_image_bytes` / `decode_image_data` → `optimize_image` → `upsert_image_annotation` | same. The image is stored inline as a WebP data URL inside the session document, with no separate file | sync |
| `update_sticky_note`, `update_annotation`, `reorder_annotation`, `set_annotation_lock` | `update_annotation` | same, plus reads leases | sync |
| `delete_sticky_note`, `delete_annotation`, `delete_group_annotation` | `delete_annotation` | same, plus reads leases | sync |
| `update_group_members` | `set_group_members` | same, plus reads leases | sync |
| `rename_visualization_session`, `describe_visualization_session` | `rename_session_sync`, `describe_session_sync` → `get_or_create(initial_op)` or `_apply_op_sync` | same | sync / direct (materialise) |
| `set_session_write_mode` | `set_write_mode_sync` → `_set_write_mode` | layer (`record_staged`), then seq, state, ring, persist, bus | sync |
| `delete_visualization_session` | `delete_session_sync` | persist (delete), layer (`retire`), bus | bypass (no op) |
| `create_visualization_session`, `copy_visualization_session`, `save_session_view` | `create_session`, `copy_session`, `session_capture.save_session_view` | as the REST rows in §3 | bypass (create) |
| `save_template`, `update_template`, `delete_template`, `insert_template` (plus `list_templates`, `get_template`) | `templates.*` | as the REST rows in §3 | as in §3 |
| `summon_session_viewport` | `summon_viewport_sync` | bus only; `_mcp_bucket` | bypass (ephemeral) |
| `search_graph`, `get_related_nodes`, `clear_visualization` (and other tools using `_push`) | `_push_to_session` → `session_registry.push_command_sync`, `materialize_command` (`get_or_create(initial_op)`), `push_command` → `_publish_command` → `_apply_command_membership` (`_apply_op_sync`, `_add_node_refs` or `_remove_node_refs`) | mem: legacy queue, `_pending_pushes`; seq, state, ring, persist, bus | sync / direct (materialise) |
| `add_nodes`, `update_node`, `batch_update_nodes`, `delete_nodes`, `update_edge`, `delete_edges`, `archive_nodes`, `unarchive_nodes`, `archive_edges`, `unarchive_edges`, plus the system create tools (`create_agent`, `create_event_subscription`, `create_skill`, `create_active_knowledge_collection`, `create_collection_response`; also exposed to chat by `system_nodes.make_system_create_tools`) | `GraphService._write` | as the graph-write REST row | direct (staged) / none |
| `merge_staged_changes`, `discard_staged_changes` | `GraphService.*` | as the REST rows in §3 | direct after bypass |
| `create_session_auto_add_agent`, `list_session_auto_add_agents`, `remove_session_auto_add_agent` | auto-add registry, `session_registry.get_or_create` | mem | n/a |
| `connect_to_visualization_session`, `get_visualization_session_state`, `get_visualization_layout`, `get_visualization_session`, `list_visualization_sessions`, `list_sticky_notes`, `list_annotations`, `get_session_activity`, `search_reference_target_sessions` | `get_session`, `list_sessions`, `connected_count`, `claimed_elements` (`_claimed_node_ids`), `list_activity`, `session_registry.has_consumer` | read: cached session, roster count, claims, legacy consumers | read (in-process) |

No MCP tool calls undo or redo, `connect`, `disconnect` or `catch_up`.

### Graph reads that resolve session mode

`GraphService._read` calls `SessionGate.read_session` and `_mode` before
choosing the main graph or a composed staged view. With a bound session this
normally reads the authoritative staged-session record via
`write_modes.staged_status` and the layer store (with a process-local retired
cache). Where staging is off on this instance, `store_holds_unreadable_records`
first asks whether the shared store holds staged-session records another
instance wrote; a positive answer is cached process-locally (`_saw_unreadable`,
never cleared) and a failed check refuses the session request, so bound reads
can be refused before any staged status is read. If there is no record, it also consults the cached session's write
mode and, when there is no session document, the legacy registry (§7). REST paths below are under `config.api_prefix` unless
marked root. The session binding middleware rejects the header on unsupported
routes; a session-named route can also explicitly bind its source session.

| REST entry point | Read path |
|---|---|
| `POST /search` | `search_graph` |
| `GET /nodes/{id}` | `get_node_details` |
| `POST /nodes/{id}/related` | `get_related_nodes` |
| `POST /similar` | `find_similar_nodes` |
| `POST /similar/batch` | `find_similar_nodes_batch` |
| `GET /stats` | `get_graph_stats` |
| `GET /meta/subtypes` | `get_subtypes` |
| `GET /meta/type-conventions` | `get_type_conventions` |
| `GET /meta/relationship-applicability/audit` | `audit_relationship_applicability` |
| `GET /meta/content-warnings` | `list_content_warnings` |
| `GET /export` | `export_graph` |
| `GET /export_graph` (root) | `export_graph` |
| `POST /execute_tool` (root) | dispatches MCP tools, including the graph-read tools listed below |
| `POST /ui/chat` (root) | `chat` → `chat_service.process_message` → dispatched graph tools |
| `POST /ui/chat/stream` (root) | `chat_stream` → `chat` → dispatched graph tools |
| `POST /ui/chat/simple` (root) | `chat_simple` → `chat_service.process_chat_request` → dispatched graph tools |
| `GET /agents/modes` (root, with `agent_id`) | `get_agent_modes` → `get_node_details` |
| `GET /{configured interface path}` | `list_typed_nodes` or `list_typed_edges` for a configured typed interface |
| `GET /sessions/{id}?resolve=true` | `resolve_session_nodes` in `reading_in(id)` |
| `POST /sessions/{id}/insert-template` | `templates.insert_template` → `resolve_session_node_semantics` where needed |

| MCP tool | Read path |
|---|---|
| `search_graph` | `search_graph` |
| `show_graph_widget` | `search_graph` |
| `get_node_details` | `get_node_details` |
| `get_related_nodes` | `get_related_nodes` |
| `find_similar_nodes` | `find_similar_nodes` |
| `find_similar_nodes_batch` | `find_similar_nodes_batch` |
| `get_agent_modes` (with `agent_id`) | `get_agent_modes` → `get_node_details` |
| `describe_graph` (and the graph profile resource built from it) | `service._read` |
| `get_graph_stats` | `get_graph_stats` |
| `get_subtypes` | `get_subtypes` |
| `get_type_conventions` | `get_type_conventions` |
| `audit_relationship_applicability` | `audit_relationship_applicability` |
| `list_content_warnings` | `list_content_warnings` |
| `get_visualization_layout` | `resolve_session_node_semantics` in `reading_in(session_id)` |
| `summon_session_viewport` | `resolve_session_node_semantics` in `reading_in(session_id)` when resolving nodes |
| `add_nodes_to_session` | `resolve_session_node_semantics` in `reading_in(session_id)` |
| `insert_template` | `templates.insert_template` → `resolve_session_node_semantics` where needed |

Some tools also push results or write session state, as recorded above.
Session view and template capture call `authorize_capture_refs` through `_read`,
but explicitly clear the session binding for those graph reads.
`get_saved_view` and `list_saved_views` also use `_read`, but have no REST or
MCP callers in this code. Archive export uses a separate path, not `_read`.

## 5. Stream handlers

`rest_api.py` → `stream_session` (`GET /api/sessions/{id}/stream`):

1. `check_lookup_rate`, then `get_or_create(session_id)`. An unknown id is
   **materialised** as an empty session: a write with persist, but no op and
   no seq.
2. `SessionManager.connect`: `bus.subscribe`, then `presence.join`, then
   publish `presence_joined` (roster, bus).
3. The first frame is `catch_up(session_id, since_seq, library_revision)`.
   It reads the cached session, roster, claims and leases, and
   `store.ops_since` from the **ring**. It returns missed ops, or a full
   snapshot when the ring cannot prove there is no gap.
4. Loop: `subscription.get()` with a 25 s timeout (sends a `: ping`). A
   `resync` event becomes a fresh snapshot `catch_up`.
5. On close, `disconnect`: `bus.unsubscribe`, `presence.leave`. When the
   client's last connection closes, `claims.release_all` and
   `leases.release_all` run, each publishing a release op (not sequenced),
   then `presence_left`.

`session_stream.py` → `session_stream` is the legacy push channel. It has no
seq, ring or catch-up: commands wait in a bounded drop-oldest queue for the
next consumer.

## 6. Background jobs and timers

| Job | File:function | State touched | Route |
|---|---|---|---|
| Legacy registry sweep (every 300 s) | `session_stream.py:_periodic_cleanup` → `SessionRegistry.cleanup_stale` (1 h TTL), `SessionAutoAddRegistry.prune_to_sessions` | mem only; never touches `SessionStore` | n/a |
| Claim and lease expiry | `session_hub.py:ClaimMap._prune`, `LeaseMap._prune` | claims and leases. Lazy, on read or write; no timer and no broadcast | n/a |
| Token-bucket idle eviction | `session_manager.py:_TokenBucket._evict` | mem; lazy, on consume | n/a |
| Auto-add reactor (graph `node.create` system listener, may run on a worker thread) | `session_auto_add.py:build_node_create_listener` → `server.py:_auto_add_push` → `mcp_tools._push_to_session` | as the `_push` row in §4. Off-loop callers hop onto the loop with `call_soon_threadsafe` (`push_command`) | sync / direct |
| Queued push behind a batch | `SessionManager._push_command_after_batch` (task in `_pending_pushes`) | waits for `_lock`, then `_publish_command` | sync |
| Staged-entry embedding | `staging.py:StagedWrite._commit` → `store.after_commit(on_staged)` → `SessionGate._embed_in_background` → `layer_vectors.schedule` (thread pool) | mem: layer vectors. Reads the layer and never writes the session | n/a |
| Merge-record retention | `merge_record_retention.py:MergeRecordRetention` (own thread) | layer store: merge records of deleted staged sessions | n/a |
| Peer-change eviction (PostgreSQL backend listener thread) | `SessionStore._peer_changed`, `_peers_unknown` → `_evict` → `on_evict` | drops cache and ring; bus (`resync`) | bypass (cache only) |
| Write-behind flush | none exists: every write persists inline (`apply_ops` waits for its executor save) and shutdown flushes nothing | — | — |
| Session TTL expiry | none exists: sessions live until deleted (D13) | — | — |

## 7. Other paths

| Path | File:function | State touched | Route |
|---|---|---|---|
| Undo and redo | `session_manager.py:_replay_action` | see the REST undo row. The record flags (`undone`, `undone_at`, `redo_seq`) and appearance-history snapshots are changed before `_apply_op_sync` and restored if seq did not move | sync plus record edits |
| Image ingest | `core/image_ingest.py` (`fetch_image_bytes`, `decode_image_data`, `optimize_image`) | outbound HTTP fetch (allow-list checked); no storage write. The bytes reach the session only through `upsert_image_annotation` | sync (via caller) |
| Shape library adopting into a session | `shape_library.py:ShapeLibrary._mutate` with `session=`/`apply=` → `SessionStore.persist_snapshot`, then `session.state` replaced in place | state, persist; no seq, ring or bus. **No production caller** passes `session`; the seam exists only in tests | bypass |
| Library invalidation | `SessionManager.publish_library_invalidation` (and `_invalidate_late` via `store.after_writes`) | bus only | bypass (ephemeral) |
| Actor erasure | `service/actor_erasure.py` → `SessionStore.erase_actor` → `_erase_actor_in` | persist (`backend.save` of the raw document) and the cached activity log; no seq or bus | bypass |
| Backup restore (offline script) | `session_restore.py:restore_backup` | persist (`backend.save`), layer (`record_staged`), template backend | bypass |
| Backup (offline script) | `session_backup.py:create_backup` | read: persistence backend | read |
| Capture and copy source reads | `SessionManager.capture_source`, `_copy_session` | read the cached state and seq | read (in-process) |
| Chat session list | `ui/chat_service.py:_list_visualization_sessions` | read | read |
| Session mode resolution for graph calls | `service/staging.py:SessionGate._mode` | reads the staged-session record (`write_modes.staged_status`, backed by the layer store and a local retired cache); if absent, the cached `session.write_mode` and, without a session document, the legacy registry (`push_target_known` = `SessionRegistry.session_exists`, wired in `server.py`) | read (store and in-process) |
| Composed graph reads in a bound session | `GraphService._read` → `SessionGate.read_session` → `_mode`, then `compose` (layer store); `GraphService.reading_in` → `SessionGate.is_staged` (session tools resolving node ids on their canvas) | read: as `_mode`, plus staged entries from the layer store for composed reads. `is_staged` checks the record and cached session mode | read (store and in-process) |
| Direct graph write with `expected_session_seq` | `SessionGate.for_write` | read: cached `session.seq`; refuses with `SessionSeqConflict` on mismatch. Writes the graph only | read (in-process) |
| Function invocation and broker in a session | `functions/invocation.py`, `functions/broker.py` → `SessionGate.named_mode` | read: as `_mode`; refuses a session that is not staged | read (store and in-process) |
| MCP session facts | `mcp_tools._session_facts` | read: cached session, `connected_count`, `SessionRegistry.has_consumer` (legacy consumer count) | read (in-process) |

## 8. Where interception and fencing would be needed

This section is general: it names the code points that would matter if one
instance at a time owned each session's writes. It does not pick a mechanism.

### 8.1 Interception points (calls that would have to reach the owning instance)

Ordering depends on in-process data: the seq comes from the cached
`session.seq`, `_lock` and `.locked()` serialise writes, and the ring and
`_deleted_annotation_ids` exist in one place. So every path that assigns a
seq, or reads or writes that data, needs one place to route it:

- **The public manager entry points, not only the primitives.** Routing
  `apply_ops` and `_apply_op_sync` alone is too late: the sync callers decide
  on cached data before they reach `_apply_op_sync`. `apply_layout` refuses on
  `_lock(...).locked()`, compares `expected_revision` with the cached
  `session.seq`, and resolves `deltas` against the cached
  `state["positions"]` into absolute targets. `add_node_refs`,
  `remove_node_refs`, `upsert_annotation`, `upsert_image_annotation`,
  `update_annotation`, `delete_annotation` and `set_group_members` make the
  same revision check, and the annotation writes call `_reject_if_leased`
  first. So each such method (every **apply_ops** and **sync** row above)
  has to run whole on the owner, as do the private `_apply_op_sync` calls in
  `templates.insert_template`, which skip the public methods.
- **`SessionGate`** (`_mode`, `for_write`, `read_session`, `is_staged`,
  `named_mode`): every graph read and write bound to a session resolves its
  mode from the staged-session record and, when absent, the cached document
  or legacy registry; a direct write with `expected_session_seq` compares it
  with the cached `session.seq`.
- **The three direct `apply_state_op` callers**, which skip both primitives:
  `stage_graph_change` (every staged graph write and federation adoption),
  `announce_layer_change` (merge and discard), and `get_or_create` with an
  `initial_op` (rename and describe materialisation, `materialize_command`).
  `get_or_create` without an op (the stream handshake) also creates a
  document.
- **Session lifecycle that skips the op path:** `create_session`,
  `copy_session` / `copy_session_async`, `save_session_view`,
  `delete_session` / `delete_session_sync`, `_set_write_mode`. Copy, capture
  and templates read the source at a revision, so they need the owner's seq.
- **Ephemeral and in-process reads and writes:** `connect`, `disconnect`,
  `catch_up` (ring, roster, claims, leases), the claim and lease branch of
  `apply_ops`, `_reject_if_leased` and the `leases.snapshot` pre-check in
  `ingest_session_image`, `summon_viewport(_sync)`, `push_command` and
  `_pending_pushes`, `roster`, `connected_count`, `claimed_elements`. These
  need the owner's data, or that data moved into a shared store.
- **Undo and redo** (`_replay_action`), because they edit activity records
  around the op.
- **Legacy push registry** (`SessionRegistry`): `stream` and its consumer
  count (`has_consumer`, read by `_session_facts`), `session_exists` (the
  gate's `push_target_known`), `mint_trigger_token` / `verify_trigger_token`
  (a token minted on one instance does not verify on another), `push_command`
  and `push_command_sync`, `get_or_create` and `cleanup_stale`.
- **Auto-add rules** (`SessionAutoAddRegistry`): `add_rule`, `remove_rule`,
  `list_rules` (REST and MCP), `prune_to_sessions` in the sweep, and
  `matching_agents` in the `node.create` listener. The listener runs on the
  instance that committed the graph write, so the rules must be visible
  there, and the push it makes must reach the session's owner.
- **Rate limits:** the four token buckets are per instance, so with N
  instances a caller can get up to N times the budget.

### 8.2 Ownership-epoch (fencing) checks

A deposed owner can still be running a write when ownership moves. Every
durable write and every external side effect it can issue would need to be
checked against the current epoch, in the same operation that commits it
(§10 records which of these the epoch check now covers):

- **Session document writes:** `SessionStore._save` (from `persist` and
  `persist_snapshot`), `SessionStore.delete`, `create_with_capacity`'s
  `backend.save`. On PostgreSQL, the `row_version` condition already refuses
  a write based on a stale read. That check is optimistic per document, not
  an ownership fence. The file backend has no check at all.
- **Writes that skip `SessionStore`:** `_erase_actor_in` (`backend.save`),
  `session_restore.restore_backup` (offline, so it assumes no instance is
  running), and `ShapeLibrary._mutate`'s `persist_snapshot` seam.
- **Layer-store and write-mode writes made on a session's behalf:**
  `layer_store.stage` (inside the `stage_graph_change` commit callback and
  `_copy_session`), `layer_store.discard` (discard and the template rollback),
  `storage.apply_session_merge`, `WriteModes.record_staged` / `retire`. When
  the session store does not join the layer store's transaction
  (`SessionStore.joins`), these commit separately from the session document.
- **Direct-mode graph writes bound to a session:** `GraphService._write`
  (REST graph routes, the MCP write tools, federation adoption, the system
  create tools). `SessionGate.for_write` decides "direct" from
  `SessionGate._mode` and checks `expected_session_seq` against the cached
  `session.seq`, then the graph write runs without the session lock or any
  session write. A deposed owner can commit the graph write after the session
  turned staged, or after its seq moved on, so the mode and seq check would
  need to be fenced together with the graph commit.
- **Graph and file side effects driven by a session op:**
  `templates.insert_template` (graph `add_nodes`, compensating
  `delete_nodes`), merge (graph writes, attachment quarantine and delete), and
  auth-hook access assignment in copy, capture and template save.
- **Bus publishes:** `bus.publish` and `store.after_commit` broadcasts, and
  `_resync_evicted`. Subscribers would need to drop events from an old epoch,
  or a deposed owner could fan out ops that were never durably sequenced.
- **Lease grants:** a deposed owner granting `edit_lease_acquired` would
  break the exclusivity rule that `apply_ops`, undo and the sync MCP writes
  rely on.

## 9. The owner-routing seam

`backend/core/session_routing.py` is the one interception point §8.1 asks
for. Every routed operation calls `SessionManager.route` (or `route_async`),
which builds a `SessionCall` - operation name, `write` or `read`, session id,
the caller, and the operation's keyword arguments as plain JSON values - and
hands it with a `local` callable to the installed router.
`LocalSessionRouter`, the default, calls `local` and nothing else, so one
instance behaves as without the seam. An embedder installs another router
with `RuntimeExtensions(session_router=...)`; it either runs `local` or
sends the call to the instance that owns the session, which runs it with
`SessionManager.execute` (`execute_async`) and returns that result. Core
holds no transport, ownership record or identity: the caller is whatever the
embedder bound with `caller_context` in its own request middleware, passed
through unread.

Both paths run the same thing: `local` is `execute` on this instance. Each
operation name is an entry in `SessionManager.operations`: the routed
`SessionManager` methods register themselves, and `GraphService` registers
its session-bound graph writes, merge and discard, template insert and saved
views when sessions are attached (`attach_sessions`, through
`SessionManager.bind_service`). That happens once: a manager serves one
service, a second service binding it raises `SessionServiceBound`, and no
request path writes the registry or `access`. Until a service is bound there
is nothing to route to, and those operations run on the calling service.

A `SessionCall` carries no callable. The request-local checks an operation
used to receive as callbacks are flags in its arguments (`copy_session`'s
`authorize`, `apply_ops`' `authorize_appearance`, `delete_session`'s
`authorize_staged`), which the executing side re-derives through
`SessionManager.access` (`SessionAccess`, installed by `attach_sessions` as
`access.RequestSessionAccess`): the authorization hook judges the request
authorization bound where the call runs - the request's own on the local
path, the one the embedder binds from `SessionCall.caller` on the owner.
A direct caller may still pass those checks as callables, as before the
seam: the call then carries the flag, and the callable runs when the call
executes in the caller's own context; on another instance the flag's
`SessionAccess` check runs instead.
Operations whose callbacks need more than a flag are routed whole and build
them inside: `save_session_view` (the capture, relink and access callbacks)
and every graph write that reaches `stage_graph_change` (its `commit`). The
only callback that stays out of the call by design is `push_command`'s
`on_published`, the pushing request's gated legacy send, as the legacy
channel is local (§9.2): when the push executes here it runs once the
command is published, and when it executes on the owner it runs here once
the owner reports it published. An owner that only queued the push behind a
batch returns a ticket instead, and the pushing instance follows it with the
routed read `push_published`, which answers once the queued push published
or failed; the legacy send runs only after a publish. Only when no event loop
here can follow it is the legacy send withheld (`on_withheld`) rather than
rendered ahead of the membership. `test_session_routing.py` round-trips the call of every
entry-point class through `json.dumps`/`json.loads` and executes it with
`execute`, with the same outcome as the local call.

The router decides once per session, at the outermost routed call for it on
each manager.
Routed calls for the same session made while one runs locally on that manager
(`rename_session` materialising through `get_or_create`, a staged graph write
reaching `check_session_seq`, a push task spawned by `push_command`) are part
of it and run locally without asking again; a call for another session inside
it, such as an auto-add push a bound graph write triggers, or for the same
session through another manager in the same context, is asked. A copy or saved
view is decided twice: by its source, where the copy is prepared, and as a new
session (`create_copy`, with no session id), so the router chooses the copy's
owner as it does for `create_session`.

Fencing persistence against a deposed owner (§8.2) is §10.

### 9.1 Routed

| Entry-point class | Operation reaching the router |
|---|---|
| REST session routes (§3) | each `SessionManager` method the handler calls: `create_session`, `copy_session(_async)`, `capture_source`, `get_session`, `roster`, `get_or_create`, `set_write_mode`, `rename_session`, `delete_session`, `apply_ops`, `summon_viewport`, `list_activity`, `lease_holder` (the image-ingest lease pre-check) |
| MCP tools (§4) | the same methods' sync forms (`apply_layout`, `add_node_refs`, `remove_node_refs`, `upsert_annotation`, `upsert_image_annotation`, `update_annotation`, `delete_annotation`, `set_group_members`, `rename_session_sync`, `describe_session_sync`, `set_write_mode_sync`, `delete_session_sync`, `summon_viewport_sync`), and the reads `get_session`, `connected_count`, `claimed_elements` |
| Stream (§5) | `get_or_create`, `mark_opened` (also on a REST session read), `catch_up`, and `join_presence` and `leave_presence`: the presence, claims and leases `connect` and `disconnect` change, which are the owner's; the subscription itself stays local (§9.2) |
| Auto-add reactor and queued pushes (§6) | `materialize_command`, `push_command`, and `push_published` for a push queued on its owner |
| Undo and redo (§7) | `undo_last_action`, `redo_last_action` |
| Image ingest | `upsert_image_annotation`; fetch and optimise touch no session state |
| Imports (§3) | a merge import's `node.create` reaches the session only through the auto-add push above |
| Graph writes, federation adoption and staging | each public `GraphService` write (`add_nodes`, `adopt_federated_node`, `update_node`, `delete_edges`, …) under its own name with every argument it was given, whenever the request is bound to a session, direct or staged, so `SessionGate.for_write`, `check_session_seq` and `stage_graph_change` run inside it and a forwarding router can replay the call |
| Merge and discard | `merge_staged_changes`, `discard_staged_changes`, routed whole: `check_layer_op`, the layer commit and `announce_layer_change` run inside |
| Template insert | `insert_template`, routed whole (it calls `_apply_op_sync` directly) |
| Saved views (REST and MCP) | `save_session_view`, routed whole: its capture, relink and access callbacks are built inside, and `SessionManager.save_session_view` and `capture_source` run within it |
| Copy and saved-view destinations | `create_copy`, routed as a new session: the copy's document, staged record and copied entries, and the copy's access assignment (`authorize`, re-derived as `SessionAccess.assign_copy_access`); `discard_copy`, routed by the new session, when a saved view's access assignment fails |
| Graph reads in a bound session | the session-mode resolution reads `get_session`; the layer store is shared and read where the call runs |
| Library invalidation | `publish_library_invalidation`, routed per referencing session |
| Empty-session cleanup | `delete_if_unused`, routed per candidate session; the listing that finds candidates is `list_sessions` (§9.2) |

### 9.2 Intentionally local

| Path | Why it stays on the instance that received it |
|---|---|
| `route`, `route_async`, `execute`, `execute_async`, `set_event_loop`, `bind_service` | the seam itself and its wiring |
| `connect`, `disconnect` and the stream's subscription queue | a stream subscription is a live queue on the instance holding the connection, not a forwardable object: every instance serves its own subscribers from the events the owner fans out over the event bus, so subscribing, unsubscribing and draining the queue happen where the stream is. The presence, claims and leases they change go through the routed `join_presence` and `leave_presence`, so they are the owner's, which routed reads and writes consult |
| `SessionManager.save_session_view`, `stage_graph_change` | steps that take request-local callbacks; they run only inside the routed operation that builds them (the saved view, the graph write), which the bypass test below holds every caller to |
| `consume_mcp_rate_budget`, `check_lookup_rate`, the token buckets | rate limits are per instance and keyed by caller, not session (§8.1) |
| `max_op_batch_bytes` and the other limit properties | configuration |
| `write_mode_of`, `describe` | pure functions of a `Session` the caller already holds |
| `defer_staged_events`, `publish_staged_events` | the deferral scope of a staged write; they run inside the routed graph write that opened it |
| `list_sessions` | lists the persistence backend for every session; not scoped to one |
| `library_revision` | the instance-wide shape library's revision |
| `publish_library_invalidation` | the method fans out over several sessions; each per-session publish inside it is routed |
| Template save, update and delete (`templates.save_template`, `update_template`, `delete_template`) | write the template store only; save reads its source session through the routed `capture_source` |
| Legacy push channel (`SessionRegistry`, `session_stream.py`) | a separate, unsequenced transport whose queue, consumers and trigger tokens live with the stream that drains them; the session write a push makes is routed (`materialize_command`, `push_command`) |
| Auto-add rules (`SessionAutoAddRegistry`) | not session state: a graph write's `node.create` is matched against them on the instance where the write runs, which for a write bound to a session is its owner. The default registry is in-process; an embedder whose router runs writes on another instance installs one every instance reads with `RuntimeExtensions(auto_add_registry=...)`, so a rule matches wherever the write lands. Only the default registry is pruned to this instance's live legacy channels; an installed one is shared, so dropping the rules of ended sessions is the embedder's |
| Actor erasure (`SessionStore.erase_actor`) and backup restore and backup (offline scripts) | run as operator commands with every writer stopped (`service/actor_erasure.py`), so no instance serves or caches the sessions they change. Erasure changes cached activity as well as the persisted records, but only in the store the command opened itself; the bypass test holds its only caller to that command |
| `ShapeLibrary._mutate` with `session=` | no production caller |
| Peer-change eviction | drops this instance's own cache |
| Graph replacement imports, staged-entry embedding, merge-record retention | write no session state |

`backend/api_host/tests/test_session_routing.py` enforces this section: every
public `SessionManager` method is routed or named in §9.2, no code outside
the session core reaches past the routed methods into the manager's store,
bus, presence, claims, leases, lock or callback-taking steps except inside a
routed operation, and one request per entry-point class reaches the router
before the session changes, carrying the caller its middleware bound, as a
call that survives a JSON round trip.

## 10. Ownership epoch fencing

A router that elects one owner per session binds that owner's epoch with
`session_routing.fencing_epoch(session_id, epoch)` around `local` (or around
`execute` on the owner). The epoch is opaque to core and lives in a context
variable, so the routed operation, the nested calls that run locally inside
it, the push tasks it spawns and the executor thread `apply_ops` persists on
all carry it. Without a bound epoch nothing is checked.

`SessionPersistenceBackend.check_epoch(session_id, epoch)` is optional: a
backend without it accepts every epoch, so the file and in-memory backends
behave as before. `SessionStore` calls it inside the backend transaction,
before the write, on every document write of §8.2: `_save` (from `persist`,
`persist_snapshot` and `rename`, so `apply_ops`, `_apply_op_sync`,
`stage_graph_change`, `announce_layer_change`, the template insert and the
shape library seam), `delete`, the `backend.save` of `create_with_capacity`
(`get_or_create` and its `initial_op`), and `_erase_actor_in`.
A side effect made on the session's behalf runs inside
`SessionStore.fenced(session_id)`: the store's lock and backend transaction,
the same check, then the side effect, with the transaction - and so the
fence, which a fencing backend holds until it ends - kept open until the side
effect is done. A newer owner raises the fence before the side effect starts
or after it ends, never in between. Fenced so: `_set_write_mode`'s
`record_staged` and its `write_mode_changed` op; a delete's `retire` and
document delete; `discard_copy`'s document delete and `retire`, when a
copy's access cannot be assigned; `stage_graph_change`'s layer commit and op; a discard's
`check_layer_op`, layer change and `announce_layer_change`; and
`GraphService._write`'s direct graph write bound to the session, inside a unit
of work (graph locks, then `unit_of_work`) where the graph store joins the
session store's transaction (`SessionStore.joins`). `templates.insert_template`
already holds the session store's lock and transaction across a copy and calls
`SessionStore.check_epoch` inside it, and its compensation on failure runs
inside that same lock and transaction. Where the side effect's store joins that
transaction, the check and the writes commit or roll back together. A merge
cannot be held so: `storage.apply_session_merge` writes on the I/O worker,
which a thread holding a session-store connection may not wait on. It is
checked by `check_layer_op` before the merge, again inside the layer store's
own merge unit - the `fence` from `SessionStore.merge_fence`, called first in
that unit: the backend's `check_epoch_in` on the unit's connection where it
has one, so the fence is held until the graph and layer changes commit, else
`check_epoch` - and the op that follows by `announce_layer_change`'s persist.
A deposed owner's merge is refused with nothing written. A newer owner that
raises the fence after the merge committed under the then-current epoch sees
its graph and layer changes, the `graph_changes_merged` op refused and its
subscribers resynced. The attachment quarantine and delete that follow a
merge reflect graph changes already committed, not a further session write,
and are not fenced.

A refused epoch raises `SessionEpochRejected`, a `SessionWriteConflict`.
The store evicts the session (its cached document and ring, with `resync`
to its subscribers) and calls `on_epoch_rejected`, where `SessionManager`
drops the session's presence, claims and leases. The rolled-back write leaves
nothing behind: `apply_ops` and `_apply_op_sync` publish only after a
successful persist, `announce_layer_change` raises instead of publishing (so
a discard or merge never reports success with an unsequenced op), and a
refused side effect never starts. `erase_actor` treats a refusal of one
session's scrub the same way (eviction and `on_epoch_rejected`) and stops
there. The next access reloads the document from
storage.

A call that creates a session without an id (`create_session`,
`create_copy`, and so a copy's or saved view's staged record and entries)
carries the epoch the router bound under None (`fencing_epoch(None,
epoch)`), as the generated id's: `create_with_capacity` checks it before
the staged record, entries or document are written, in the transaction that
saves the document, and the router learns the id from the result.

Not fenced: bus publishes of ephemeral events; the
authorization hook's access assignment; template-store writes
(`save_template`, `update_template`, `delete_template`), keyed by template
and not written on any session's behalf; and the offline backup restore. The
PostgreSQL session store's check is described in
[`PERSISTENCE_BACKENDS.md`](PERSISTENCE_BACKENDS.md), *Ownership epoch
fencing*.
