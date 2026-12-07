# Sessions and templates in the graph's PostgreSQL database

**Status:** Design (target state). Part 1 build items 1-4 are implemented
(`backend/core/postgres_session_store.py`), part 2a's items 5-8
([locking](session-template-postgres-store-locking.md)), part 2b
([unit of work](session-template-postgres-store-unit-of-work.md)) and part
3a's selection and migration
([migration](session-template-postgres-store-migration.md)): copy insertion
under `SESSION_BACKEND=postgres` is one transaction, and elsewhere its
compensating path reports any residue. The rest is not implemented.
**Date:** 2026-11-30
**Scope:** Open-source core only.
**Decision:** Owner decision 2026-11-30, option 1: when the graph uses
PostgreSQL, sessions and templates move into the same database, so that a
copy-mode template insertion writes its graph and session changes in one
transaction.
**This document:** the whole design, delivered in three parts (see
[Build tasks](#build-tasks)). Part 1, schema and write rules, is specified
down to its statements; parts 2 and 3 are specified to the decisions their
PRs implement.
**Later parts:**
- [Part 2: locking, connections and joined transactions](session-template-postgres-store-locking.md)

**Builds on:** [PERSISTENCE_BACKENDS.md](../PERSISTENCE_BACKENDS.md) (graph
backends, the layer store, scopes),
[SESSION_OVERLAY_CONTRACT.md](../SESSION_OVERLAY_CONTRACT.md) (staged sessions),
[TEMPLATES_CONTRACT.md](../TEMPLATES_CONTRACT.md) (template insertion),
[MULTI_USER_SESSIONS_DESIGN.md](../MULTI_USER_SESSIONS_DESIGN.md) §4 and the
persistence contract obligations,
[SESSION_BACKUP.md](../SESSION_BACKUP.md) (backup artifact).

## Problem

Copy-mode template insertion (`insert_template` in
`backend/service/templates.py:890`) creates graph nodes and edges and then
applies a `nodes_replaced` op to the target session. The two writes go to two
stores that share no transaction:

- the graph goes through `GraphStorage.add_nodes`
  (`backend/core/storage.py:3177`), or, for a staged target, through the layer
  store's `stage()` (`backend/core/postgres_backend.py:2432`);
- the session goes through `SessionManager._apply_op_sync`
  (`backend/core/session_manager.py:3202`) into a JSON file.

If the session write fails after the graph write committed, the function
undoes by hand (`backend/service/templates.py:1298-1345`). Each undo step can
fail on its own; the contract says so (`docs/TEMPLATES_CONTRACT.md:123-126`):
"Undo failures are logged and may leave residual graph or session changes". A
second instance can also observe the created nodes before they are undone.

## Goal

1. When `GRAPH_BACKEND=postgres` and the operator opts in, session documents
   and mutable templates are stored in the graph's PostgreSQL database, in the
   graph's schema, behind the existing `SessionPersistenceBackend` protocol.
2. A copy-mode insertion into such a deployment runs the graph write, the
   session save and the template read in **one** PostgreSQL transaction.
3. A file-backed graph keeps file-backed sessions and templates; a partial
   insertion there is reported, never silent
   ([File-backed graph](#file-backed-graph)).
4. No change to the session document shape, the template document shape, the
   REST or MCP surface (beyond the additive residue fields of goal 3), or the
   backup artifact format.

Non-goals: moving the graph history sidecar, the shape library
(`<sessions_dir>/shape-library`, `backend/api_host/server.py:555-562`), user
preferences or the conversation taint registry; a cross-instance session
event bus (`docs/MULTI_USER_SESSIONS_DESIGN.md:347`).

## Current state

### Session store

- `SessionPersistenceBackend` (`backend/core/session_store.py:383-405`):
  `load`, `save`, `delete`, `list_meta`, `list_ids` and `transaction()`, an
  exclusive lock, reentrant within one thread, that excludes other threads
  and processes.
- `FileSessionPersistenceBackend` (`session_store.py:497`) stores one file
  `<session_id>.json` per session in `sessions_dir` (`SESSIONS_DIR`, else
  `sessions` beside the graph; `backend/api_host/config.py:57`, `:310`). Each
  file is `json.dumps(session, indent=2, ensure_ascii=False)` (`:591`),
  written atomically: a temp file `session_*.json` in the same directory,
  `fsync`, `os.replace` (`:601-615`). `list_meta` returns
  `Session.from_dict(data).meta()` per file (`:653`). `Session.meta()`
  carries `id`, `name`, `description`, `created_at`, `updated_at`, `seq`,
  `write_mode` and `write_mode_source` (`:341-351`).
- **Locking: `.sessions.lock`.** `transaction()` takes the backend's
  in-process `RLock`, then an exclusive `flock` (on Windows a retried
  `msvcrt` lock on byte zero) on `<directory>/.sessions.lock`
  (`session_store.py:536-555`, `_lock_file` `:434-451`); nested entries in
  the same thread only count depth (`:539-546`). Reads take a shared lock on
  the session file itself (`:576`), writes an exclusive one on the temp file
  (`:607`). The lock is store-wide: one transaction excludes every other on
  that directory, across processes that share the filesystem, and across
  nothing else. Actor erasure preflights the lock file (`:528-530`).
- `SessionStore` (`:891`) caches every loaded session (`_sessions`, `:919`)
  and keeps a per-session op ring in memory only (`_rings`, `:920`); `get()`
  fills both from `backend.load` (`:1068-1084`).
- `SessionStore.persist`, `persist_snapshot`, `rename` and `delete`
  (`:1105-1146`) call the backend under `SessionStore._lock` without entering
  `transaction()`. `persist_snapshot` receives a detached dict that
  `apply_ops` took on the loop thread and saves it on a worker thread
  (`session_manager.py:2046`, `:2192`).
- `SessionStore.erase_actor` (`session_store.py:2166`) calls `backend.load`
  for ids that may also be cached, and scrubs both copies.
- `SessionStore.id_reserved` refuses a session id a template holds
  (`session_manager.py:836`); an explicit-id create of such an id raises
  `SessionRetired` (`session_store.py:1007-1008`), and an explicit id that
  already exists returns `(existing, False)` (`:1003-1005`).

### Template store

- `TemplateStore` (`backend/core/template_store.py:250`) uses a dedicated
  `SessionPersistenceBackend`. `save` (`:304`) and `delete` (`:321`) load the
  record and write it inside one `transaction()`; `delete` writes a tombstone
  `{"id", "deleted": true, "revision"}` through `save`. Live records are
  `{"id", "document"}`.
- The server builds it on `<sessions_dir>/templates`, a second
  `FileSessionPersistenceBackend` with its own `.sessions.lock`
  (`backend/api_host/server.py:543-546`). Profile templates are read-only
  files held in memory; boot refuses a profile template id that collides
  with a session (`server.py:547-552`).
- Session and template ids share one namespace: templates authorize as
  sessions by id. `save_template` draws a template id that no session,
  template or staged-session record holds, under the session store lock and
  both backend transactions (`backend/service/templates.py:614-631`).
- Copy insertion takes, in order, the session store lock, the session
  backend transaction, the graph node-lifecycle and write locks, and the
  template backend transaction (`templates.py:942-947`).

### Graph storage and history backends

- `FileGraphPersistenceBackend` (`backend/core/storage_backends.py:792`):
  `graph.json`, written whole and atomically, plus an append-only NDJSON
  journal `<stem>.journal.ndjson` beside it (`:795-834`). With staged
  sessions, two sidecars: `<stem>.layers.json`, rewritten whole, and the
  merge log `<stem>.merges.ndjson`, whose `pending`/`applied` lines around
  one journal record make a merge a write-ahead sequence (`:976-995`). It
  locks with its own `_lock_file` helper (`:82`). It is a single-writer store
  (`docs/SESSION_OVERLAY_CONTRACT.md:53`).
- `GraphHistoryStore` (`backend/core/history_store.py:200`): the mutation
  history, one JSON record per line in `<stem>.history.ndjson`, appended
  under an OS file lock plus an in-process lock (`:1-15`). It exists only
  with the file graph backend (`_init_history_store`,
  `backend/core/storage.py:728-740`).
- `PostgresGraphPersistenceBackend` (`backend/core/postgres_backend.py:343`),
  built by `build_persistence_backend` (`backend/api_host/persistence.py:135`)
  from `GRAPH_POSTGRES_DSN`, `GRAPH_POSTGRES_SCHEMA`, `GRAPH_POSTGRES_SCOPE`
  and the pool size (default 4, `postgres_backend.py:198`): one
  `ConnectionPool` per instance (`:400`); an idempotent boot migration
  creating only what the catalog lacks (`_create_missing`, `:445`); the
  layer tables (`:129-153`); `apply_batch` in its own pooled transaction
  under a shared advisory save lock (`_apply_batch_once`, `:1617`;
  `SAVE_LOCK_KEY`, `:210`); layer operations in their own transaction
  (`_run_layer`, `:2245`); write evidence for an unknown commit outcome
  (`read_write_evidence`, `:2070`); and `pg_notify` inside each writing
  transaction (`:2809`) on a per-schema channel (`_channel_for`, `:285`).

### Graph backend: keys and scopes

- `graph_nodes`, `graph_edges` and the layer tables key rows by id alone
  (`postgres_backend.py:129-153`, `:520-525`); an id is unique across scopes
  (`:2061-2067`).
- Each scoped table carries a nullable `scope_id` and, when a scope is
  configured, the policy `scope_id IS NULL OR scope_id =
  current_setting('app.graph_scope', true)` (`:877-879`).
- The layer tables' own predicate is stricter, `scope_id IS NOT DISTINCT FROM`
  the instance's scope (`_layer_scope`, `:2155-2172`).
- A `GRAPH_POSTGRES_SCOPE` that is empty or only whitespace is refused at
  boot (`backend/api_host/persistence.py:160-167`), so no configured scope is
  `''`.
- JSONB rejects `\u0000` in strings and non-finite numbers
  (`postgres_backend.py:58-63`).

### Backup and restore

- `create_backup` (`backend/service/session_backup.py:81`) and
  `restore_backup` (`backend/service/session_restore.py:97`) are
  store-agnostic: they take a session backend, a template backend and a
  read-only `backup_snapshot()` coordinated with every layer writer
  (`session_backup.py:96-101`).
- The supplied integrations are offline file snapshots
  (`scripts/session_backup_file_snapshot.py:53`,
  `scripts/session_restore_file_snapshot.py:53`); "No PostgreSQL integration
  is supplied" (`docs/SESSION_BACKUP.md:48`).
- The artifact (format version 2) holds every session, mutable templates and
  tombstones, and a deduplicated asset table of embedded image data URLs with
  a SHA-256 per asset (`SESSION_BACKUP.md:60-64`).

## Decision summary

| Graph backend | `SESSION_BACKEND` | Sessions and templates | Copy insertion |
|---|---|---|---|
| file | `file` (only allowed value) | files, as today | compensating undo, never silent |
| postgres | `file` (default) | files, as today | compensating undo, never silent |
| postgres | `postgres` | tables in the graph's schema | one transaction |

`SESSION_BACKEND=postgres` with `GRAPH_BACKEND=file` is refused at boot with a
`PersistenceConfigurationError` naming both settings, as
`build_session_settings` already refuses inconsistent settings
(`backend/api_host/persistence.py:73-120`).

### File-backed graph

Option 1 is not extended to a file-backed graph. Reasons:

- The file graph backend is a single-writer store
  (`SESSION_OVERLAY_CONTRACT.md:53`). No second instance can observe the
  graph between the write and its undo, so the window one transaction would
  close is local to one process.
- An atomic commit across `graph.json`'s journal, the layers file and two
  session directories needs a new write-ahead record spanning all of them: a
  second transaction manager beside the merge log the graph backend already
  runs (`storage_backends.py:976-995`). That is more code and more recovery
  states than the defect warrants for a single-process deployment.
- Moving sessions into SQLite or another embedded database would still share
  no transaction with the graph files.

So the file path keeps the compensating undo, and it is made never silent.
The same applies to a PostgreSQL graph with `SESSION_BACKEND=file`:

- Every undo step succeeds: behaviour is unchanged, the original error is
  returned and no graph or session change remains.
- Any undo step fails: the response is `storage_error` with
  `rollback_incomplete: true` and a structured `residue` object listing the
  node and edge ids not deleted, the staged keys not discarded, and whether
  the session was re-persisted; the ERROR log record carries the same fields.
  This replaces the original error, whatever it was (a refused edge, a stale
  revision, a failed session save).

`TEMPLATES_CONTRACT.md:123-126` changes with it: its closing sentence ("Undo
failures are logged and may leave residual graph or session changes; the
original error is returned") contradicts the second case and is replaced by
the two cases above, with the response shape; `backend/DEVELOPMENT.md`
documents the fields.

There is no path on which an insertion returns success, or a bare error,
while graph or session changes it made remain.

## Part 1 design: schema and write rules

### Tables

Created in the graph's schema by the graph backend's boot migration, behind
its catalog guard (`_create_missing`, `postgres_backend.py:445`) and migration
advisory lock, when the session backend is selected and by the migration
script (part 3) before its preflight. A graph-only deployment gets neither
table. Every reader outside those two paths (the `SESSION_BACKEND=file` boot
guards, `--release-authority`, `--abort`) first asks the catalog whether the
tables exist, never creates them, and treats an absent table as a scope with
no rows and no state row:

```sql
CREATE SEQUENCE session_record_version_seq;

session_records (
  record_id   text NOT NULL,
  kind        text NOT NULL CHECK (kind IN ('session', 'template')),
  doc         text NOT NULL,          -- the exact JSON the file backend writes
  meta        text,                   -- JSON of Session.meta(); NULL for templates
  row_version bigint NOT NULL,        -- nextval of the sequence on every write
  updated_at  timestamptz NOT NULL DEFAULT now(),
  scope_id    text,
  scope_key   text GENERATED ALWAYS AS (COALESCE(scope_id, '')) STORED,
  PRIMARY KEY (scope_key, record_id)
)

session_store_state (
  key       text NOT NULL,            -- 'authority', 'migration' (part 3)
  doc       jsonb NOT NULL,
  scope_id  text,
  scope_key text GENERATED ALWAYS AS (COALESCE(scope_id, '')) STORED,
  PRIMARY KEY (scope_key, key)
)
```

**Every key includes the scope.** Both tables are keyed by `scope_key`, the
scope with NULL (unscoped) mapped to `''`. A primary key column cannot hold
NULL, and `''` cannot collide with a configured scope because an empty scope
is refused at boot. So:

- two scopes in one schema, and an unscoped instance beside them, each hold
  their own session and template ids; one scope creating `abcd-...` does not
  take that id from another;
- each scope has its own `authority` and `migration` row in
  `session_store_state`, so a cut-over or release in one scope (part 3) never
  reads or overwrites another scope's state.

This is deliberately not the graph tables' rule (an id unique across scopes).
It is the rule file-backed sessions follow today: two scoped instances sharing
a schema keep sessions in their own `sessions_dir`, and nothing stops both
from creating the same id. One table stays global: `graph_staged_sessions`
is keyed by `session_id` alone (`postgres_backend.py:135`). A staged create
in one scope of an id another scope has recorded there fails in
`record_staged` with `CrossScopeWriteRefused` (`:2300-2320`) before any
session row is written, as it does today; part 1 does not change that table.

**Scope column and policy.** `scope_id` gets the same policy as the graph and
layer tables. The backend's own predicate on every statement is the layer
tables' stricter one, `scope_id IS NOT DISTINCT FROM` the instance's scope
(written *S* below), so a record belongs to exactly the scope that wrote it,
and an unscoped row is not visible to a scoped instance through the backend
even though the policy admits it. Because the key includes the scope, every
row an `INSERT` can conflict with is one *S* selects and the policy admits.

**`doc` and `meta` are `text`, not `jsonb`.** A session annotation, name or
description may contain `\u0000` or a non-finite number; the REST models bound
only the length of a name and description (`rest_api.py:512-513`,
`:567-568`), and the file backend stores both today. As `jsonb` they would
fail the save. Both columns hold the text the file backend's encoder produces
(`json.dumps(..., indent=2, ensure_ascii=False)`, which writes `\u0000` as the
six-character escape), so the stored bytes equal the file's. `meta` is
`json.dumps(Session.from_dict(doc).meta())` for kind `session`, written in
the same statement as `doc`; `list_meta` parses it in Python. Nothing queries
inside either column. `session_store_state.doc` is `jsonb`: it holds only
values the backend writes itself.

**One table, `kind` column.** The primary key makes the session/template id
collision a constraint the server enforces across instances. The session
backend and the template backend are two views of the table filtered by
`kind`.

**Row versions come from a sequence.** Every `INSERT` and `UPDATE` sets
`row_version = nextval('session_record_version_seq')`. A version is never
issued twice in a schema, so a version remembered for a row can never match a
different row that later takes the same key (a session deleted and recreated
by another instance, or a row deleted and copied again by a migration re-run
in part 3).

Document size stays bounded by `DEFAULT_MAX_SESSION_DOCUMENT_BYTES` (25 MiB,
`backend/core/image_ingest.py:58`). A DML-only role gets a boot error naming
the tables and sequence to provision, as `_create_layer_tables` does
(`postgres_backend.py:689-697`); `PERSISTENCE_BACKENDS.md` documents the DDL
and grants (`SELECT, INSERT, UPDATE, DELETE` on both tables, `USAGE` on the
sequence).

### The backends

`PostgresSessionPersistenceBackend(graph_backend, kind)` lives in a new module
`backend/core/postgres_session_store.py`, imported only when selected (the
psycopg import stays off the base path). It uses the graph backend's pool,
schema and scope. It implements the protocol unchanged and adds one method,
`remember(session_id)`, which `SessionStore` calls when it fills its cache
(below); the file backend does not need it, and `SessionStore` calls it only
when the backend has it.

A method called inside an open `transaction()` joins it; otherwise it runs
as its own transaction and commits on return. Every such transaction starts
with `SET TRANSACTION ISOLATION LEVEL READ COMMITTED`, stated rather than
inherited, as the graph's writes do (`_apply_batch_once`,
`postgres_backend.py:1629`; `_layer_transaction`, `:2189`): each statement
below then reads the rows committed when it starts, which is what the
`SessionIdTaken` read and the conflict checks rely on. A role or database
default of `REPEATABLE READ` would instead turn an `ON CONFLICT` against a
row committed after the snapshot into a serialization failure.

It then holds the kind's exclusive lock for the instance's scope:
`pg_advisory_xact_lock(SESSION_LOCK_KEY, hashtext(schema || ':' ||
COALESCE(scope, '') || ':' || kind))`. A template transaction takes the
`session` key first and then the `template` key, so every transaction that
can insert a `session_records` row of the scope holds the `session` key, and
two inserts of one key never wait on each other's uncommitted row. A hash
collision between two scopes only makes them wait for each other.

The session and template backends of one instance share one in-process
`RLock`, the *store lock*, and one connection per thread. The outermost
`transaction()` on either backend takes the store lock, then checks out a
connection and takes its advisory keys; a nested `transaction()` on either
backend joins that connection and takes only a key not yet held. So the
paths that open the template transaction inside the session one (a shape
library commit, `shape_library.py:205-207`, `:371-373`; `save_template`;
copy insertion; `_creating_session`, `session_manager.py:991`) take the
`template` key on the connection that already holds the `session` key,
instead of waiting on a second connection for a key their own thread
holds. The store lock is taken before the checkout, so an instance holds at
most one connection for session and template transactions; layer-store
calls made under it still use their own in part 1. Lazy checkout, layer
calls joining the connection and the full lock order are
[part 2](#what-replaces-sessionslock).

| Method | Statement (all with *S* and `kind = %s`) |
|---|---|
| `load(id)` | `SELECT doc, row_version WHERE record_id = %s` |
| `save(doc)`, base version known | `UPDATE SET doc, meta, row_version = nextval(...), updated_at = now() WHERE record_id = %s AND row_version = %s RETURNING row_version` |
| `save(doc)`, no base version | `INSERT (record_id, kind, doc, meta, row_version, scope_id) VALUES (..., nextval(...), %s) ON CONFLICT (scope_key, record_id) DO NOTHING RETURNING row_version` |
| `delete(id)`, base version known | `DELETE WHERE record_id = %s AND row_version = %s` |
| `delete(id)`, no base version | `SELECT 1 WHERE record_id = %s`; no row: no-op, as the file backend |
| `list_ids()` / `list_meta()` | one `SELECT record_id` / `SELECT meta` |

An upsert is never used, so a stale instance cannot resurrect a record
another instance deleted.

### Conditional writes

- An `UPDATE` or `DELETE` that affects no row raises `SessionWriteConflict`:
  the row changed or was deleted since this instance last saw it.
- `delete(id)` with no base version and a row present also raises
  `SessionWriteConflict`: this instance would delete a version it never saw.
- An `INSERT` that affects no row raises `SessionIdTaken` (below).

Both exceptions subclass a common `SessionStoreError(OSError)`, and any
`psycopg.Error` from a protocol method is re-raised as `SessionStoreError`.
So every caller that answers a failed file save answers these the same way,
with no new error code: the REST routes catch `OSError` and return
`storage_error` (for example `rest_api.py:1879-1880`, `staging.py:1259-1260`;
HTTP 503 per `rest_api.py:738`).

### Remembered `row_version`

Each backend keeps two maps from record id to `row_version`:

- **`loaded`**, transaction-local: every `load` inside a `transaction()`
  records the version it read (or that the id was absent), and every
  successful `save` the version its statement returned. The map is
  dropped when the outermost transaction ends; a `load` outside any
  `transaction()` records nothing. So a load that only reads
  (`ShapeLibrary.references`, `shape_library.py:231-240`; `_new_id`,
  `session_store.py:941-956`) never leaves a version behind.
- **`remembered`**, the version of the document `SessionStore` caches, kept
  only for cached ids. Only two things set it: `remember(id)`, which
  `SessionStore` calls inside the transaction that loaded or created the
  session it caches (`get`, `session_store.py:1077-1083`;
  `create_with_capacity`, `:1027`), copying that transaction's `loaded`
  entry; and a successful session `save` of an id that already has an
  entry, which replaces it with the version its statement returned. A save
  of an id with no entry (an uncached id in `erase_actor`, or its re-save
  after eviction removed the entry) records only into `loaded`, so no
  version outlives the transaction for a session `SessionStore` does not
  cache. The template
  backend's `save` never records into `remembered`, so its map stays empty
  and a template write after another instance updated the row is checked
  against the version loaded in the same transaction, not one this instance
  saved earlier. A plain `load` never touches it, so a later load of a
  cached id cannot make the cached, older document pass the check.

The **base version** of a `save(doc)` or `delete(id)` is `remembered[id]` if
present, else `loaded[id]` from the same transaction, else none (insert, or
the `SELECT 1` delete). So a save of the cached document is checked against
the version it was loaded or last saved at, and a read-modify-write of an
uncached record (`erase_actor`, `SessionStore.delete`, `TemplateStore.save`
and `delete`) is checked against the version read in the same transaction.

1. **Pending until commit.** Changes to `remembered` made in a transaction
   (by `remember` or `save`) are pending; commit promotes them and a rollback
   discards them, so the remembered version stays the one the unchanged row
   still carries and the next save is never checked against a version that
   did not commit. A successful `delete` removes the entry on commit. When the
   outcome of `COMMIT` is unknown (the connection was lost during it), the
   pending entries are discarded and every session the transaction wrote is
   evicted (below), so the next `get()` reloads the row and its version
   together.

   `SessionStore`'s cache fill is not transactional: `get` and
   `create_with_capacity` put the session in `_sessions` whatever the
   enclosing transaction's outcome, and a `get()` can run nested in a
   transaction that later rolls back (copy insertion's `get_session`,
   `templates.py:956`, inside the session transaction opened at `:943`) or
   be the read-only transaction whose `COMMIT` outcome is unknown. A cached
   session without a remembered version would take the `INSERT` path on its
   next persist, hit its own row and raise `SessionIdTaken`, which is never
   routed to eviction, so every later save of it would fail. So when the
   outermost transaction rolls back or its `COMMIT` outcome is unknown, the
   backend hands `SessionStore` every id whose pending `remember` it
   discarded, and `SessionStore` evicts (below) each of them that is still
   cached with no remembered version, after the transaction ends and under
   `SessionStore._lock` (an `RLock`, already held by the paths that fill the
   cache). An id another thread reloaded and remembered in the meantime keeps
   its entry. The invariant is that a cached session always has a remembered
   version once its filling transaction has ended.
2. **Read-modify-write runs in one transaction.** `SessionStore.delete`
   (`session_store.py:1116-1126`) runs its existence load and its delete in
   one `transaction()`, and `erase_actor` (`:2166-2206`) runs each id's load
   and save in one. `SessionStore.delete` today pops `_sessions` and `_rings`
   (`:1122-1123`) before `backend.delete` (`:1124`); it instead pops them,
   under `SessionStore._lock`, only after that transaction commits, when the
   backend drops the remembered entry too. A conflict evicts (below); any
   other failure rolls back with the cached session, its ring and its
   remembered version all kept, matching the unchanged row; an unknown
   `COMMIT` outcome evicts. So no failed delete leaves a remembered version
   for an uncached id. A cached id is checked against its remembered version:
   when a peer wrote the row, `erase_actor`'s save of the freshly loaded row
   raises `SessionWriteConflict`, `erase_actor` evicts the stale cached copy
   (below) and, still inside that transaction, saves the row again, now
   checked against `loaded`. Erasure therefore succeeds
   whenever a peer wrote the session, the row keeps the peer's write, and the
   in-memory scrub is skipped for the evicted copy.
3. **Templates are never cached.** The template backend's `remember` is never
   called and its `save` records nothing (above), so every template write is checked against the version loaded in
   the same `transaction()` (`TemplateStore.save` and `delete` load and write
   in one).

### Eviction on conflict

`SessionStore` catches `SessionWriteConflict` from a session save or delete
and, before re-raising, *evicts* the session under `SessionStore._lock`:

- it drops the cached `Session`, its op ring (`_sessions`, `_rings`) and the
  backend's remembered version, and clears the meta cache, so the next `get()`
  reloads the row and starts an empty ring. The caller's own in-memory
  rollback (`_apply_op_sync`, `session_manager.py:3261-3270`; `apply_ops`,
  `:2068-2076`) then restores fields on the detached object and calls
  `restore_ring`, which must not touch a ring it did not save from. The
  caller holds only `store.writing()` (`session_store.py:1149-1161`), not
  `SessionStore._lock`, between the failed `persist` and `restore_ring`, so
  a concurrent `get()` can reload the row and `setdefault` a fresh ring
  (`:1083`) in that gap; today's `restore_ring` (`:2124-2140`) would refill
  that ring with the stale saved ops, or pop it when `saved` is `None`.
  `restore_ring` therefore takes the op's session object,
  `restore_ring(session_id, saved, source=session)`, and under
  `SessionStore._lock` does nothing unless `_sessions.get(session_id) is
  source`. All three callers pass the session they mutated: `_apply_op_sync`,
  `apply_ops`, and copy insertion's undo (`templates.py:1311-1314`), which
  passes the inserted-into `session`. That undo then calls
  `manager.store.persist(session)` (`:1315-1318`), which after an eviction
  meets the detached-object guard below and raises without a statement. That
  guarded `persist` is not a failed undo step and adds no residue, whether or
  not the op's own `store.persist` succeeded (a raising `before_broadcast`,
  for a staged target `publish_staged_events`, `templates.py:1292-1296`, runs
  after the persist, `session_manager.py:3275-3276`). Only the PostgreSQL
  session backend evicts, and there the insertion runs inside the session
  backend `transaction()` it entered at `templates.py:943`; the op's persist
  joins that transaction, and the insertion's re-raise (`:1345`) leaves the
  `ExitStack` with the exception, so the transaction rolls back with the
  op's persist in it and the row keeps its pre-op state. No `on_persisted`
  callback is needed: an op persisted inside a rolled-back transaction does
  not remain;
- it calls an `on_evict(session_id)` hook, which `SessionManager` sets (as it
  sets `id_reserved`) to publish `{"type": "resync"}` on the session's bus,
  the sentinel the slow-consumer path already sends (`session_hub.py:138-143`);
  stream handlers turn it into a full snapshot (`_resolve_stream_event`,
  `rest_api.py:662`).

A ring kept across a reload would be wrong: `get()` creates a ring only when
none exists (`setdefault`, `session_store.py:1083`) and `ops_since` checks only
`since_seq` against `session.seq` and the ring's oldest seq (`:2142`), so it
would return an op list missing the seqs another instance wrote. With the ring
dropped, `ops_since` returns `None` for a client behind the reloaded seq and
the caller sends a snapshot.

**Every save of a cached session goes through `SessionStore`.**
`ShapeLibrary._mutate` today saves the staged session snapshot through the raw
session backend (`shape_library.py:385`; wired with `session_backend` at
`server.py:556-558`). It instead calls
`writers.persist_snapshot(snapshot, source=session)` (`writers` is the
`SessionStore`), so a `SessionWriteConflict` there evicts and publishes
`resync`, and the detached-object guard below applies.

That save is the last fallible step of `_mutate`'s session transaction.
Today the file-backed library commits at `shape_library.py:382`, the session
save follows at `:385`, the cached `Session` is mutated at `:386-388`, and
the `references()` backend loads (`:389`) and `after_writes` registration
(`:393`) run after it. On PostgreSQL a raise from either would roll back the
saved session row while the library change, which no session transaction
undoes, and the in-memory adoption stood, leaving the cached object ahead of
both its row and its remembered version (**Pending until commit** keeps the
committed one). So `_mutate` computes `users` and registers the
`after_writes` callback before the save. `users` is `references()` over the
rows as they are before the save, with the session's own id removed and then
added back only when `key` is in `_saved_refs(snapshot["state"])`; that is
what the reverse index returns once the save has written the snapshot, also
when the apply removed the session's own reference to `key`.

Adoption stays where it is today: the snapshot's `state` and `updated_at` are
copied into the cached `Session` right after the save returns, inside the
session transaction. `writing()` waits on that transaction
(`session_store.py:1158`), so no writer can start on the session between the
`is_writing` check and the adoption, on either backend. Should the outermost
transaction then roll back or its `COMMIT` outcome be unknown, the cached
object would be ahead of its row; so the backend reports, with the ids whose
pending `remember` it discarded, the ids whose pending `save` it discarded,
and `SessionStore` evicts (below) such an id when `_sessions.get(id)` is
still the object `_mutate` passed as `source`. A writer that enters in the
gap before that eviction holds a detached object afterwards, and its next
save raises (the detached-object guard below). A failure from the save itself
rolls back before adoption and leaves the cached object matching the
committed row and its remembered version. The library change stands in every
case, as it does today when the session save fails, and its invalidation
reaches clients on their next connect.

`persist_snapshot` takes `SessionStore._lock` (`session_store.py:1144`), and
`_mutate` holds the session backend's `transaction()` when it saves
(`shape_library.py:373`), while `create_with_capacity`, `get` and
`_creating_session` take `SessionStore._lock` first and the backend
transaction second (`session_store.py:1001`, `:1071-1077`;
`session_manager.py:991-997`). So that the new call cannot deadlock with
them, on either backend, `_mutate` enters `writers._lock` before
`self.sessions.transaction()` whenever a session is given; the save inside
re-enters that `RLock`.

**A detached object is never saved.** Eviction leaves callers holding the old
`Session` object, and after a reload the remembered version is the new row's,
so a save of the old object would pass the check. Therefore `persist(session)`
and `rename` raise `SessionWriteConflict` without a statement when
`self._sessions.get(session.id) is not session`, and `persist_snapshot` gains
a `source` argument, the session the snapshot was taken from, checked the same
way; `apply_ops` and `ShapeLibrary._mutate` pass it.

### `SessionIdTaken`

An `INSERT` that affects no row means the key was taken rather than changed,
and it is never routed to eviction. In the same transaction the backend reads
the existing row's `kind` under *S* and raises `SessionIdTaken(kind)`. The key
includes the scope, so the conflicting row is always one *S* selects; the read
finds no row only when that row was deleted between the two statements, and
then `kind` is `None`.

- **`kind` differs** (a session insert hit a template, or the reverse): an
  explicit-id session create raises `SessionRetired`, as `id_reserved`
  already does (`session_store.py:1007-1008`); a template save fails as a
  failed save (`save_template` answers any exception with `storage_error`,
  `templates.py:688-689`).
- **`kind` is the same** (another instance created that id first): an
  explicit-id create reloads the row and returns `(existing, False)`, as
  `create_with_capacity` does for an existing id (`:1003-1005`).
- **Generated ids are not redrawn.** A generated session or template id that
  hits the key fails the create as the allocation loops fail when they find
  no free id (`RuntimeError` in `_new_id`, `session_store.py:941-956`;
  `storage_error` in `save_template`). The ids are drawn from 10^16 values
  after a check under the stores' locks, so the key is a backstop, and a
  create that reached `on_allocate` (a staged session's record) must not
  continue under a different id.
- **`kind` is `None`**: the create fails with `SessionWriteConflict`
  (`storage_error`); a retry finds the id free.

Under `READ COMMITTED` (above), `INSERT ... ON CONFLICT DO NOTHING` against
a committed row affects no row without an error and does not abort the
transaction, and the `kind` read, a new statement, sees that row. The policy
admits every row the instance writes (it carries the instance's own scope),
so the transaction and anything joined to it stay usable after a
`SessionIdTaken`.

## Part 2 design: concurrency, unit of work, multi-instance

### What replaces `.sessions.lock`

`transaction()` stays exclusive across processes, as the protocol requires
(`session_store.py:397-405`). On PostgreSQL it opens, or joins, a
`READ COMMITTED` transaction on one pooled connection and takes the advisory
lock of the instance's scope and kind (part 1,
[The backends](#the-backends)). That is the store-wide exclusion
`.sessions.lock` gives today, per scope, now across instances that share no
filesystem; commit or rollback releases it, so a crashed process cannot
leave it held. The shared per-file read lock has no counterpart: one
`SELECT` sees one committed row.

The session and template backends of one instance share **one** store lock
and one connection per thread (part 1, [The backends](#the-backends)), where
the file backends have one lock each (`session_store.py:536-555`). Part 2
makes the checkout lazy: the outermost `transaction()` in a thread takes
the store lock but checks out its connection only at its first statement,
when it also sets the isolation level and takes the advisory locks; nested
entries on either backend re-enter it and reuse that connection, taking an
advisory lock not yet held in the order below.

From that checkout until the outermost `transaction()` ends, the connection
is bound to the thread, and every layer-store call the thread makes joins it
instead of checking out its own. Today each such call runs `_run_layer`
(`postgres_backend.py:2245-2256`) on a second pooled connection while the
first holds the session advisory lock: `_new_id`'s `staged_status` check
(`session_store.py:946-951`), `_refuse_retired` and the `on_allocate`
record write in `create_with_capacity`, `save_template`'s `staged_status`
check (`templates.py:626-628`), and the layer writes of the staged write
path. A joined `_run_layer` runs `work(conn)` in a savepoint on the bound
connection, keeping its deadlock retry per savepoint; it skips the
isolation setting and scope binding (`_layer_transaction`,
`postgres_backend.py:2188-2190`), which the outer transaction already set
to the same values. A failed layer call so rolls back only itself, as
today, but its writes commit or roll back with the session transaction; a
caller that publishes a layer change before that commit moves the
publication to an after-commit callback (build task 5 audits them). Graph
writes (`_apply_batch_once`) join only inside a unit of work (below); one
issued on a thread with a bound connection outside a unit is a programming
error that the instrumentation reports. So an instance holds at most one
pooled connection for session and template work, including the layer calls
made under it.

Paths that hold the session transaction and then enter the template
transaction (`_creating_session`, `session_manager.py:991`; copy insertion;
`save_template`; a shape library commit) re-enter a lock they hold instead
of waiting for a second one.

**Lock order.** No thread waits on in-process locks 1-3 below while it
holds a pooled connection; the one in-process lock taken after the
connection, lock 9, is waited on only by threads that already hold every
other lock they will need. Every path takes, in this order and skipping what it
does not need:

1. `SessionStore._lock`;
2. the store lock;
3. the graph node-lifecycle lock and write lock (copy mode);

and only then, at the first statement, checks out one connection and takes,
on it:

4. the session advisory lock;
5. the template advisory lock;
6. the graph shared save lock (`SAVE_LOCK_KEY`);
7. staged-session record rows, then layer entry rows;
8. entity rows.

A template-only transaction takes 4 before 5 (part 1), so it never waits on
the session advisory lock while holding the template one.
`SessionStore._writers_lock` (`session_store.py:926`) is a *leaf* lock: its
holders never wait for a connection or an ordered lock.

The shape library's lock and `library.lock` are not leaf locks. Their
holder in `ShapeLibrary._mutate` (`backend.update(change)`,
`shape_library.py:382`, taking both at `:64-67`) runs `change()`, which
reads `usage` and then `references` (`:231-240`, `:344-346`): with lazy
checkout that `sessions.load` would be the transaction's first statement,
checking out a connection and waiting on the session advisory lock while
the library locks are held. `save_template` meanwhile holds that advisory
lock (its `staged_status` check is a statement) and then takes the library
lock in `capture_template`'s `library.snapshot()` (`templates.py:413`), so
the two would deadlock. The rule is therefore:

9. the shape library's lock, then `library.lock`, are taken only after
   locks 4 and 5 by a thread inside a session or template transaction.
   `ShapeLibrary._mutate` and `usage_snapshot` (`shape_library.py:203-216`)
   check out the connection at entry (an explicit `checkout()` on the
   session backend, which takes lock 4, then lock 5 on entering the
   template transaction) before reading the library. A holder of lock 9
   then issues statements only on the connection it already holds, under
   locks it already holds, and never waits for a connection or an ordered
   lock. Threads outside any transaction (`library_revision`,
   `session_manager.py:3366`; the REST reads) take lock 9 holding nothing
   else.

Lazy checkout is what lets the existing paths keep their order. The staged
write path (`backend/service/service.py:165-169`) enters `SessionStore._lock`,
the session `transaction()` and then the graph write lock; copy insertion
(`templates.py:942-947`) enters `SessionStore._lock`, the session
`transaction()`, the node-lifecycle and write locks, then the template
`transaction()`; a shape library commit enters `SessionStore._lock` and then
both transactions (part 1), checks out the connection, and only then takes
lock 9. Entering `transaction()` takes only lock 2, so all of them take
locks 1, 2, 3 in order and issue their first statement after the last of
them. The rule a path must keep is that it takes every
ordered lock it needs before its first statement; part 2 audits the bodies
run under those locks (the staged `run`, the copy insertion) for a later
lock-3 acquisition and moves it to the entry. A whole-graph save holds lock
3 and lock 6 exclusively and never takes lock 2. An instrumented test
asserts the order.

**Pool sizing.** With `SESSION_BACKEND=postgres` the default pool is 5, so
graph writers keep the four connections they have today, and boot refuses a
pool smaller than 2. The server-wide bound `instance_count * (pool_size + 1)`
(`postgres_backend.py:188`) is unchanged in form; `PERSISTENCE_BACKENDS.md`
states the new default.

### Unit of work

`PostgresGraphPersistenceBackend.unit_of_work()` binds the store lock's
connection to the thread and opens one `READ COMMITTED` transaction on it,
bound to the scope, the level the graph writes already pin. Inside it,
`_apply_batch_once` and `_run_layer` join that connection and skip their own
`BEGIN`, isolation setting, scope binding and retry loop; whoever opened the
unit set those once, and a deadlock or serialization failure aborts the
whole unit, which the caller answers as a failed write. The graph backend
declares a `cross_store_transactions` capability only when the session
backend is the PostgreSQL one on the same pool.

The copy insertion with that capability: locks 1-3, open the unit, read the
template, write the graph (or stage), save the session, commit. Events, op
broadcasts and in-memory graph changes are held as after-commit callbacks; a
rollback runs the registered in-memory undo and publishes nothing. When the
`COMMIT` outcome is unknown, the insertion reads the graph write's evidence
(`read_write_evidence`) and, either way, evicts the session (part 1), so
memory follows what the database holds. Without the capability the
insertion keeps the never-silent compensating path above.

### Multi-instance behaviour

- **Ids and capacity.** The per-scope primary key makes an id unique in a
  scope across instances; `create_with_capacity` (`session_store.py:984`)
  counts sessions under the session advisory lock, so two instances cannot
  both pass the limit.
- **Lost updates and resurrection** are refused by the conditional writes
  (part 1); the losing instance answers `storage_error` and evicts.
- **Notify-driven eviction.** Each session or template write sends
  `pg_notify`, delivered on commit, on a **separate** channel: `co_sess_`
  plus the same schema digest `_channel_for` uses (`postgres_backend.py:285-296`).
  It never uses the graph's channel: the graph listener `_handle`
  (`postgres_backend.py:3086-3092`) reads `announcement["o"]` and answers
  any payload it cannot parse with `ExternalChange.unknown()`, a
  whole-graph reload, on purpose for rolling deploys, so session writes
  there would make every peer that predates this change, or any build that
  failed to dispatch them first, reload the graph on every session op. The
  payload is `{"o": origin, "scope", "kind", "record_id", "row_version",
  "deleted"}`, `origin` being the instance's `_origin` (`:410`), so an
  instance skips its own writes as the graph listener does. A save sends the
  version its statement returned and `deleted: false`; a delete sends the
  deleted row's version and `deleted: true`. The listening connection issues
  `LISTEN` on both channels, and the listen loop routes each notification
  by its channel name before `_handle`: graph-channel payloads reach
  `_handle` unchanged, session-channel ones a session handler. An instance
  whose cached version of that record is older than a save's version, or
  not newer than a delete's (a delete writes no new version, so a copy
  cached at the deleted version is stale; a re-create after it draws a
  higher one), evicts it as on a conflict (part 1), so its subscribers get
  `resync`. Every peer notification of kind `session`, cached record or
  not, also clears `SessionStore._meta_cache` (`session_store.py:934`,
  filled by `_ensure_meta_cache`, `:1089-1092`, for `list_meta`
  and `session_count`, `:1094`, `:1195`) under
  `SessionStore._lock`, since a peer's create or delete of a session this
  instance never cached changes the list too. A session-channel payload it
  cannot parse evicts every cached session, clears the meta cache and
  never touches the graph. An
  instance without the session handler does not listen on the channel and
  never receives these payloads. When the listening connection is
  re-established, notifications sent meanwhile are lost, so the instance
  evicts every cached session and clears the meta cache.
- **Op rings** stay per instance and in memory. Eviction drops the ring with
  the session, so a client behind the reloaded `seq`, or one reconnecting to
  another instance, gets `None` from `ops_since` and a full snapshot
  (`catch_up`, `session_manager.py:3371`).
- **Live fan-out** between instances is not provided; the core guarantees
  per-session serialization only within one instance
  (`MULTI_USER_SESSIONS_DESIGN.md:969`). Several instances keep sticky
  routing per session or a deployment-supplied event bus; notify-driven
  eviction keeps a non-sticky request correct, not live.

## Part 3 design: migration, backup, configuration and rollout

### Configuration and rollout

| Setting | Values | Default |
|---|---|---|
| `SESSION_BACKEND` | `file`, `postgres` | `file` |

- Opt-in. `postgres` requires `GRAPH_BACKEND=postgres` and reuses its DSN,
  schema, scope and pool; there is no separate DSN, since another database
  could not share the transaction.
- The setting and the server wiring (`backend/api_host/server.py:534-552`)
  land in part 3, after the locking of part 2, so no deployment selects the
  new backend before it is safe to.
- The startup log names the session backend and whether
  `cross_store_transactions` is active. Release notes and
  `PERSISTENCE_BACKENDS.md` describe the setting and the migration.

### Migration from file-backed stores

`scripts/migrate_sessions_to_postgres.py`, run with every instance of the
scope stopped (the precondition of the offline backup), using the instance's
DSN, schema and scope. It never modifies or deletes a file until a rollback
asks it to. Before step 1 it creates the two tables and the sequence through
the same guarded, advisory-locked DDL as the backend's boot; a role without
CREATE on the schema stops it there, naming the missing tables, before any
row is written. `--release-authority` and `--abort` create nothing: with the
tables absent there is no authority or migration row, and they report that
and exit.

1. **Preflight.** Under both file backends' `transaction()`, every session
   must pass `Session.from_dict` and every template `validate_template`, and
   no session and template may share an id. The scope's `session_records`
   rows must be absent, or the scope's `migration` row must record the same
   source fingerprint (sha256 over sorted `(id, sha256(file bytes))`); rows
   from any other run are never merged into a new one.
2. **Copy, resumable.** Batches of 100 records, one transaction each,
   `INSERT ... ON CONFLICT (scope_key, record_id) DO NOTHING`, each batch
   also writing the scope's `migration` row (fingerprint, count done). A
   re-run after a crash continues where the last committed batch ended.
3. **Idempotent and conflict-safe.** A row present with the same bytes is
   skipped; a row with different bytes is a conflict: the script lists the
   ids and stops, writing nothing more.
4. **Verify both ways.** Every file's bytes equal its row's `doc`, and no
   row of the scope lacks a file.
5. **Cut over.** The last transaction writes the scope's `authority` row
   `{"store": "postgres", "fingerprint": ...}`.
6. **Rollback**, instances stopped. `--release-authority` re-reads every row
   and, if the scope's rows still match the cut-over fingerprint, deletes in
   one transaction every `session_records` row of the scope and its
   `migration` and `authority` rows; the unchanged files are current again.
   After writes through PostgreSQL the rows no longer match, and the operator
   runs `--export-in-place --release-authority`: under both file backends'
   `transaction()` it writes every session row to `sessions_dir` and every
   template row, tombstones included, to `sessions_dir/templates` (atomic per
   file, as the file backend writes), removes session and template files
   whose ids the rows no longer hold, verifies the directory against the rows,
   and releases last. It touches only top-level `*.json` session files and
   `templates`, so the shape library, user preferences
   (`server.py:656`) and the conversation taint registry, which stayed
   file-backed, are kept. A run interrupted before release leaves the
   authority row, so a file boot is still refused and a re-run rewrites the
   same files.
7. **Abort**, instances stopped. `--abort` ends a migration that never cut
   over: if the scope has no `authority` row, it deletes in one transaction
   every `session_records` row of the scope and its `migration` row, and
   touches no file; with an `authority` row it refuses, naming
   `--release-authority`. Rows of an uncut migration were never served, so
   the files are current and nothing is exported.

**Boot guards**, per scope, so neither store is lost silently. A
`SESSION_BACKEND=file` boot reads `session_store_state` only after the
catalog shows the table exists; absent tables (no migration ever ran) pass
both file guards, so the default file-session boot on a PostgreSQL graph
needs no session tables and no CREATE privilege:

- `SESSION_BACKEND=postgres`, no `authority` row, and `sessions_dir` holds a
  session or template file, or the scope has rows or a `migration` row:
  refuse, naming the migration script.
- `SESSION_BACKEND=postgres`, none of these: claim authority (fresh install).
- `SESSION_BACKEND=file` and the scope's `authority` row says `postgres`:
  refuse, naming `--release-authority`.
- `SESSION_BACKEND=file`, no `authority` row, and the scope has a
  `migration` row: refuse, naming a re-run of the migration and `--abort`.
  Otherwise files written after an interrupted run would leave its rows
  unmatchable: a re-run is refused (fingerprint differs) and a PostgreSQL
  boot is refused (rows present).

Profile templates are configuration and are not migrated; the boot collision
check (`server.py:547-552`) reads the table instead of the directory.

### Backup and restore

- `scripts/session_backup_postgres_snapshot.py` implements `open_backup`. It
  opens one `REPEATABLE READ READ ONLY` transaction bound to the scope and
  serves the session backend, the template backend and a read-only
  `WriteModes` over the layer tables from that one snapshot. That satisfies
  `backup_snapshot()` (`session_backup.py:96-101`) without stopping writers:
  a PostgreSQL merge is one transaction, so no half-applied merge is visible.
- `create_backup` is unchanged. The artifact keeps format version 2, the
  deduplicated asset table and the per-asset SHA-256; `doc` holds the file
  backend's bytes, so the embedded image data URLs the asset table is built
  from are the ones a file backup would see. Unmerged staged changes are
  still refused.
- `scripts/session_restore_postgres.py` implements `open_restore`: it
  restores into a scope with no `session_records` rows (refused otherwise),
  writing every record and the `authority` row in one transaction, which is
  `publish()`.
- With graph and sessions in one schema, a database-level backup captures
  both consistently. `SESSION_BACKUP.md` says when to use it and when the
  logical, authorization-checked backup; the session backup threat model
  gains the PostgreSQL snapshot role and its read-only, scope-bound
  transaction as a trust boundary.
- Actor erasure (`backend/service/actor_erasure.py:139-140`) gains a
  PostgreSQL entry that rewrites actor ids in the scope's session rows in one
  transaction under the session advisory lock (part 1,
  [The backends](#the-backends)).

## Fit with a shared PostgreSQL session backend

The core records a shared PostgreSQL session backend behind the
`SessionPersistenceBackend` seam as designed outside this repository
(`MULTI_USER_SESSIONS_DESIGN.md:345-347`). This design fits such a backend:

- The protocol signatures do not change (contract obligation 1,
  `MULTI_USER_SESSIONS_DESIGN.md:967`); the core backend is one
  implementation a deployment may use or replace.
- Rows hold exactly the `Session` document (obligation 2) and no graph
  internals.
- Isolation uses the existing opaque scope seam: per-scope keys, the graph's
  row-level policy, and advisory locks keyed by scope and kind (part 1). The
  core never interprets a scope.
- The unit of work and `cross_store_transactions` (part 2) are additive. A
  backend that cannot join the graph's transaction does not declare the
  capability and gets the never-silent compensating path.
- Nothing here depends on, or describes, features beyond the seam.

## Test plan

### Part 1 tests

PostgreSQL tests use the existing per-test schema convention
(`postgres_backend.py:351-353`) and skip without a DSN, as the graph
backend's tests do. Each names the guarantee it falsifies.

1. **Protocol conformance.** The existing `SessionPersistenceBackend` and
   `TemplateStore` tests run against the file and PostgreSQL backends
   (parametrized) for `load`, `save`, `delete`, `list_ids` and `list_meta`.
2. **Hostile bytes.** A session with `\u0000` and non-ASCII text in an
   annotation, its `name` and its `description` round-trips byte-identical
   to the file backend's encoding, and `list_meta` returns name and
   description unchanged.
3. **Keys per scope.** In one schema, scope A, scope B and an unscoped
   backend each create a session and a template with the same id; each loads
   only its own, and each writes its own `session_store_state` row with key
   `authority` without touching the others.
4. **Conditional writes.** Two backends cache one session; the second save
   raises `SessionWriteConflict`. After one deletes it, the other's save
   raises and the row stays absent; a delete of a stale version fails.
   A row deleted and recreated by B with the same id rejects A's save of its
   remembered version.
5. **Versions after rollback.** A save inside a transaction that rolls back,
   and one whose `COMMIT` outcome is unknown, leave the remembered version at
   the committed row's, so the next save on that session commits without
   `SessionWriteConflict`. A `get()` that fills the cache inside a
   transaction that rolls back (a copy insertion failing after its
   `get_session`), and a `get()` whose `COMMIT` outcome is unknown, leave the
   session uncached, so the next `get()` reloads it and its persist commits
   an `UPDATE` without `SessionIdTaken`.
   A `ShapeLibrary._mutate` whose session transaction rolls back after its
   session save succeeded (an injected `COMMIT` failure) evicts the session:
   the next `get()` returns the committed row's `state` and `updated_at`, and
   its persist commits without `SessionWriteConflict`. A `_mutate` whose apply
   removes the session's own reference to `key` leaves that session's id out
   of `users`.
6. **Loads do not advance.** With a session cached at one version, B saves a
   newer one and A runs `erase_actor`: erasure succeeds, the row keeps B's
   write with the actor scrubbed, and A's persist of its old cached object
   raises `SessionWriteConflict` with B's write still in the row. With
   session X cached at one version and B saving a newer one, A's
   `ShapeLibrary.references` load of X leaves A's persist of its cached X
   raising `SessionWriteConflict` with B's write still in the row; with X
   reloaded and cached and B saving again, A's `SessionStore.delete` of X
   raises `SessionWriteConflict` after its existence load and the row keeps
   B's write. After A's `erase_actor` saves an uncached session
   Y, and after its evict-and-re-save of a conflicting cached session Z, B
   saves Y and Z, and A's `SessionStore.delete` of each commits. A
   `SessionStore.delete` of a cached session whose delete statement fails
   with a non-conflict error keeps the session cached with its remembered
   version, and the next persist of it commits an `UPDATE`.
7. **Eviction.** Through `SessionManager`, an op whose save conflicts is
   answered `storage_error`, subscribers receive a `resync`, the next `get()`
   returns the row's state, and `ops_since(id, 3)` on a session A held at
   seq 5 after B wrote seqs 6-8 returns `None`, never `[4, 5]`, also when a
   `get()` on another thread reloads the row between the eviction and
   `restore_ring` (through `_apply_op_sync`, `apply_ops` and copy
   insertion's undo). A copy insertion on a session evicted before its undo,
   with every other undo step succeeding, answers its original error without
   `rollback_incomplete`, and the next `get()` returns the row's pre-op
   state, both when its op save conflicted and when its op persisted, then
   failed, also when the failure is a raising `before_broadcast` (staged
   target's `publish_staged_events`) after the persist. A `persist`
   or `persist_snapshot` of the evicted object raises and issues no statement.
   A shape library commit whose session save conflicts evicts and publishes
   `resync`, and one given an evicted `Session` raises without a statement.
   On the file and PostgreSQL backends, shape library commits with a session
   and `save_template` run concurrently with `get()` of uncached sessions
   and session creation without deadlock, each nested template transaction
   on its thread's one connection.
8. **Id taken.** With `id_reserved` stubbed to pass, a session insert over
   a template's id raises `SessionRetired` and evicts nothing, and a
   generated id that hits the key fails the create without a second id being
   tried. The transaction is still usable after each. A template save after
   another instance updated that template commits.

### Part 2 tests

9. **Lock order.** With order instrumentation on, copy insertion, staged
   insertion, session creation, `save_template`, a shape library commit and
   a whole-graph save run concurrently on a pool of 2 without deadlock. The
   instrumentation asserts that no thread waits on locks 1-3 while holding
   a connection, that a thread holding a bound connection never checks out
   a second one (the `staged_status` checks in `_new_id` and
   `save_template`, the `on_allocate` record write), and that lock 9 is
   taken only by a thread holding no connection or already holding locks 4
   and 5 (`ShapeLibrary._mutate`, `usage_snapshot`, `capture_template`).
10. **One transaction.** A copy insertion whose session save fails (injected
    after the graph write) leaves no node, edge or layer entry, publishes no
    event, and leaves the session as it was; a second backend on the same
    schema never observes the created nodes.
11. **Unknown commit outcome.** A connection lost during the insertion's
    `COMMIT` leaves the in-memory graph and the session equal to the
    database after the evidence read and eviction.
12. **Never silent.** On a file-backed graph, an insertion whose session save
    and then one undo step fail answers `storage_error` with
    `rollback_incomplete: true` and the residue ids as structured fields.
13. **Notify eviction.** Instance B saves a session A has cached; A evicts,
    its subscribers receive `resync`, and A's next `get()` returns B's state,
    and A's graph listener delivers no `ExternalChange` for it. B deletes a
    session A has cached at the deleted row's version; A evicts and its next
    `get()` returns `None`. With A's `list_meta` filled, B creates a session
    and deletes another that A never cached; A's next `list_meta` includes
    the first and omits the second. B does not evict on its own
    notification. An unparseable session-channel payload evicts every cached
    session and clears the meta cache without a graph reload. A listener
    reconnect evicts every cached session and clears the meta cache.
14. **Id taken under a lock wait.** With the role's default isolation set to
    `REPEATABLE READ`, instance B holds the session advisory lock and
    commits a session with id X while A's explicit-id create of X waits on
    that lock in its first locking statement; A's create returns
    `(existing, False)` and its transaction is still usable. The lock
    serializes every session insert of the scope, so this wait is the only
    window in which a row can commit after A's snapshot.

### Part 3 tests

15. **Migration resumes.** A run killed after the first batch, re-run,
    yields rows byte-equal to the files and the same `migration` row; a run
    over a changed directory is refused, and a conflicting row stops it.
16. **Migration per scope.** Migrating scope A leaves scope B's rows and
    state rows untouched.
17. **Rollback.** Release with no writes empties the scope's rows; after
    writes, `--export-in-place --release-authority` leaves the directory
    equal to the rows, keeps `shape-library`, `user-preferences` and
    `conversation-taint` byte-identical, and a file boot then succeeds.
    A run killed after its first batch refuses a file boot; `--abort` then
    empties the scope's rows and `migration` row, leaves every file
    byte-identical, and a file boot succeeds; `--abort` after cut-over is
    refused and changes no row.
18. **Boot guards.** Each guard refuses or claims as listed. A
    `SESSION_BACKEND=file` boot on a PostgreSQL graph whose schema lacks
    both session tables succeeds and creates neither; the migration script
    run against that schema creates them before its preflight, and
    `--abort` there creates nothing and changes no row.
19. **Backup round-trip.** A PostgreSQL snapshot backup taken while a writer
    runs restores into an empty scope with every session, template,
    tombstone and asset hash equal; a restore into a non-empty scope is
    refused.

## Open questions for the owner

1. For several instances, is the conditional write plus notify-driven
   eviction enough for a multi-instance deployment, or should the
   spec require sticky routing per session explicitly?
2. Should the default flip to `SESSION_BACKEND=postgres` for PostgreSQL-graph
   deployments in a later release, or stay opt-in?
3. Is the store-wide advisory lock per scope and kind acceptable, or should
   `transaction()` move to per-record row locks now? That needs the callers
   relying on store-wide exclusion (capacity count, shape library
   `is_writing`) reworked.
4. Is `rollback_incomplete` / `residue` on the file-backed path acceptable as
   an additive response change, or should it be an activity-log record only?
5. Should the shape library follow sessions into PostgreSQL in the same
   release?
6. Is an offline window acceptable for the migration, or is a live mode
   needed?

## Build tasks

Three items, each its own PR and review, in this order.

**Part 1: schema and write rules.**

1. Tables, sequence and boot migration behind the catalog guard; scope
   policy; DML-only role error; DDL and grants in `PERSISTENCE_BACKENDS.md`.
2. `backend/core/postgres_session_store.py`: both backends, the statements
   above, `SessionWriteConflict`, `SessionIdTaken`, `SessionStoreError`,
   the shared store lock and one connection per thread joined by nested
   transactions, and the remembered `row_version` kept for cached ids and
   promoted only on commit.
3. `SessionStore` eviction, the detached-object guard, `restore_ring`'s
   `source` guard (all three callers) and `remember` on cache fill;
   `SessionStore.delete` popping its cache only after commit;
   `SessionStore.delete` and `erase_actor` in one transaction per id,
   with `erase_actor` evicting and re-saving on conflict; `ShapeLibrary`
   session saves through `persist_snapshot(source=...)` under
   `SessionStore._lock` taken before its transactions; `SessionIdTaken`
   handling in session creation and `save_template`; `remember` on session
   creation's cache fill, and eviction of cache fills whose `remember` a
   rollback or unknown `COMMIT` outcome discarded.
4. Tests 1-8.

**Part 2: concurrency, unit of work, multi-instance.**

5. Lazy connection checkout at the first statement,
   connection binding with layer-store calls joining the bound connection
   in a savepoint, lock-order instrumentation, pool default and minimum;
   audit the staged write path (`service.py:165-169`) and copy insertion
   (`templates.py:942-947`) so every ordered lock is taken before the first
   statement, and their layer-change publications for after-commit
   callbacks; explicit checkout at entry in `ShapeLibrary._mutate` and
   `usage_snapshot`.
6. `unit_of_work()`, joined graph writes, `cross_store_transactions`,
   after-commit callbacks and the unknown-outcome path.
7. Copy insertion in one unit; never-silent residue on the compensating
   path; `TEMPLATES_CONTRACT.md:123-126` closing sentence replaced as
   specified; `backend/DEVELOPMENT.md`.
8. Session notify channel with save and delete payloads, routing by
   channel in the listen loop, cache eviction, meta cache invalidation on
   every peer session notification, and reconnect eviction.
9. Tests 9-14.

**Part 3: migration, backup, configuration and rollout.**

10. `SESSION_BACKEND`, boot validation and guards, server wiring, startup
    log.
11. `scripts/migrate_sessions_to_postgres.py`: resume, two-way verify,
    release, abort and in-place export.
12. PostgreSQL backup and restore integrations, actor erasure entry;
    `SESSION_BACKUP.md` and the threat model.
13. Tests 15-19.
