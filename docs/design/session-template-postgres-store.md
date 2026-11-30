# Sessions and templates in the graph's PostgreSQL database

**Status:** Design (target state). Nothing here is implemented yet.
**Date:** 2026-11-30
**Scope:** Open-source core only.
**Decision:** Owner decision 2026-11-30, option 1: when the graph uses
PostgreSQL, sessions and templates move into the same database, so that a
copy-mode template insertion writes its graph and session changes in one
transaction.
**Builds on:** [PERSISTENCE_BACKENDS.md](../PERSISTENCE_BACKENDS.md) (graph
backends, the layer store, scopes),
[SESSION_OVERLAY_CONTRACT.md](../SESSION_OVERLAY_CONTRACT.md) (staged sessions),
[TEMPLATES_CONTRACT.md](../TEMPLATES_CONTRACT.md) (template insertion),
[MULTI_USER_SESSIONS_DESIGN.md](../MULTI_USER_SESSIONS_DESIGN.md) §4 and the
persistence contract obligations, [SESSION_BACKUP.md](../SESSION_BACKUP.md) and
the [session backup threat model](../governance/threat-models/session-backup-restore.md).

## Problem

Copy-mode template insertion (`insert_template` in
`backend/service/templates.py:890`) creates graph nodes and edges and then
applies a `nodes_replaced` op to the target session. The two writes go to two
stores that share no transaction:

- the graph goes through `GraphStorage.add_nodes`
  (`backend/core/storage.py:3177`), which persists one entity batch per call
  (`backend/core/storage.py:2284`), or, for a staged target, through the layer
  store's `stage()` (`backend/core/postgres_backend.py:2432`);
- the session goes through `SessionManager._apply_op_sync`
  (`backend/core/session_manager.py:3202`) into a JSON file.

If the session write fails after the graph write committed, the function
undoes by hand (`backend/service/templates.py:1296-1345`): it restores the
in-memory session and op ring, re-persists the old session, and deletes the
created nodes in batches of ten or discards the staged entries. Each undo step
can fail on its own; a failure is only logged ("Template insertion rollback
failed") and the caller receives the original error. The contract says so
(`docs/TEMPLATES_CONTRACT.md:123-126`): "Undo failures are logged and may leave
residual graph or session changes". A second instance can also observe the
created nodes before they are undone, because they were committed.

## Goal

1. When `GRAPH_BACKEND=postgres` and the operator opts in, session documents
   and mutable templates are stored in the graph's PostgreSQL database, in the
   graph's schema, behind the existing `SessionPersistenceBackend` protocol.
2. A copy-mode insertion into such a deployment runs the graph write (direct
   `apply_batch` or staged `stage`), the session save, and the template read in
   **one** PostgreSQL transaction. Either all of it commits or none of it does;
   the hand-written undo is not used on this path.
3. A file-backed graph keeps file-backed sessions and templates, and a
   partial insertion is never silent (see [File-backed graph](#file-backed-graph)).
4. No change to the session document shape, the template document shape, the
   REST or MCP surface, or the backup artifact format.

Non-goals: moving the graph history sidecar (`graph.history.ndjson`), which
exists only for the file graph backend (`backend/core/storage.py:728-731`
returns no history store for any other backend); moving the shape library
(`<sessions_dir>/shape-library`, `backend/api_host/server.py:555-562`); a
cross-instance session event bus (out of scope for the open core,
`docs/MULTI_USER_SESSIONS_DESIGN.md:347`).

## Current state

### Session store

- `SessionPersistenceBackend` (`backend/core/session_store.py:384-405`):
  `load`, `save`, `delete`, `list_meta`, `list_ids` and `transaction()`, whose
  docstring requires an exclusive lock, reentrant within one thread, that
  excludes other threads and processes.
- `FileSessionPersistenceBackend` (`backend/core/session_store.py:497-656`):
  one file `<session_id>.json` per session in `sessions_dir`
  (`SESSIONS_DIR`, else `sessions` beside the graph;
  `backend/api_host/config.py:56` and `:307-318`). The file is the
  `Session.to_dict()` document (`backend/core/session_store.py:327-339`:
  `id`, `name`, `description`, `created_at`, `updated_at`, `seq`,
  `write_mode`, `write_mode_source`, `state`, `activity_log`), written as
  indented UTF-8 JSON (`:591`).
- Writes are atomic: a temp file `session_*.json` in the same directory,
  `fsync`, `os.replace` (`:601-615`), then a directory fsync (`:454`).
  Leftover temp files are removed at construction (`:510`).
- Locking: `transaction()` takes an in-process `RLock` and then an exclusive
  `flock` (or a retried `msvcrt` lock on byte zero) on `.sessions.lock` in the
  directory (`:536-555`, `:416-451`). Reads take a shared lock on the session
  file itself (`:570-580`). The lock is store-wide: every transaction on the
  store excludes every other one, across processes that share the directory.
- `SessionStore` (`:891`) caches every loaded session in memory with no
  eviction (`get`, `:1068-1084`) and keeps a per-session op ring in memory only
  (`_rings`, `:920`). It holds a cached `list_meta` result invalidated on its
  own saves (`:927-934`).
- `InMemorySessionPersistenceBackend` (`:658`) is the default when nothing is
  configured (`backend/core/session_manager.py:832`).

### Template store

- `TemplateStore` (`backend/core/template_store.py:250`) uses a *dedicated*
  `SessionPersistenceBackend`; its `transaction()` serialises the revision CAS
  in `save` (`:304`) and `delete` (`:321`). Records are
  `{"id", "document"}` or a tombstone `{"id", "deleted": true, "revision"}`.
- The server builds it on `<sessions_dir>/templates`, a second
  `FileSessionPersistenceBackend` with its own `.sessions.lock`
  (`backend/api_host/server.py:543-546`).
- Profile templates are read-only files from the profile's `templates`
  directory, held in memory (`backend/core/template_store.py:256-272`).
- Session and template ids share one namespace: templates authorize as
  sessions by id. `SessionStore.id_reserved` refuses a session id a template
  holds (`backend/core/session_manager.py:836`), and boot refuses a profile
  template id that collides with a session (`backend/api_host/server.py:547-552`).
- `validate_template` round-trips a document through `json.dumps(...,
  allow_nan=False)` "as the file backend stores it" (`template_store.py:229`).

### Graph backends

- `FileGraphPersistenceBackend` (`backend/core/storage_backends.py:792`):
  `graph.json` snapshot, an NDJSON journal, and for staged sessions the
  `.layers.json` file and `.merges.ndjson` log; locking via the same
  `_lock_file` helper (`storage_backends.py:82`).
- `PostgresGraphPersistenceBackend` (`backend/core/postgres_backend.py:343`),
  built by `build_persistence_backend` (`backend/api_host/persistence.py:135`,
  `:245`) from `GRAPH_POSTGRES_DSN`, `GRAPH_POSTGRES_SCHEMA`,
  `GRAPH_POSTGRES_SCOPE` and `GRAPH_POSTGRES_POOL_SIZE`
  (`backend/api_host/config.py:84-120`). Relevant properties:
  - one `psycopg_pool.ConnectionPool` per instance, default size 4, plus one
    listening connection (`postgres_backend.py:182-198`, `:400`);
  - an idempotent boot migration under a transaction-scoped advisory lock,
    creating only what the catalog lacks so a DML-only role can boot
    (`_create_missing`, `:445`; `_ensure_schema`, `:471`);
  - the layer tables `graph_staged_sessions`, `graph_layer_entries`,
    `graph_merge_records`, created only with `staged_sessions=True`
    (`:129-153`, `_create_layer_tables`, `:678`);
  - an optional opaque `scope_id` column with a row-level security policy
    (`:96-127`, `_bind_scope`, `:1076`);
  - `apply_batch` runs each batch in its own pooled transaction at READ
    COMMITTED under a shared advisory save lock (`_apply_batch_once`,
    `:1617-1640`); layer operations run `work(conn)` in their own transaction
    with deadlock retry (`_run_layer`, `:2245`);
  - every write carries a write token so a writer can read back whether a
    failed write committed (`read_write_evidence`, `:2070`), and announces
    itself with `pg_notify` inside the writing transaction (`:2809`).
- The insertion already takes the locks in a fixed order
  (`templates.py:942-947`): session store lock, session backend transaction,
  graph node-lifecycle lock and write lock (copy mode), template backend
  transaction.

### Backup and restore

- `create_backup` (`backend/service/session_backup.py:81`) and
  `restore_backup` (`backend/service/session_restore.py:97`) are
  store-agnostic; they need a `SessionPersistenceBackend`, a template backend,
  and a read-only `modes.backup_snapshot()` coordinated with all layer writers
  (`session_backup.py:96-101`).
- The only supplied integrations are offline file snapshots
  (`scripts/session_backup_file_snapshot.py:53-127`,
  `scripts/session_restore_file_snapshot.py:53`); "No PostgreSQL integration is
  supplied" (`docs/SESSION_BACKUP.md:48`).
- The artifact (format version 2) holds every session, mutable templates and
  tombstones, and a deduplicated asset table of embedded image data URLs with
  per-asset SHA-256 (`session_backup.py:37-60`; `SESSION_BACKUP.md:60-64`).

### Other readers of the session directory

- Actor erasure opens the session directory with
  `FileSessionPersistenceBackend` (`backend/service/actor_erasure.py:139-140`),
  preflighting `.sessions.lock` and every session file
  (`session_store.py:515-532`).

## Design

### Decision summary

| Graph backend | `SESSION_BACKEND` | Sessions and templates | Copy insertion |
|---|---|---|---|
| file | `file` (only allowed value) | files, as today | compensating undo, never silent (below) |
| postgres | `file` (default in the first release) | files, as today | compensating undo, never silent |
| postgres | `postgres` | tables in the graph's schema | one transaction |

`SESSION_BACKEND=postgres` with `GRAPH_BACKEND=file` is refused at boot with a
`PersistenceConfigurationError` naming both settings, as
`build_session_settings` already does for a staged default without a layer
store (`backend/api_host/persistence.py:73`).

### File-backed graph

Option 1 is not extended to the file backend. Reasons:

- The file graph backend is a single-writer store
  (`docs/SESSION_OVERLAY_CONTRACT.md:53`); there is no second instance that can
  observe the intermediate state, so the window the transaction closes is
  local only.
- A cross-file atomic commit would need a new write-ahead record spanning the
  graph journal, the layers file and two session directories, i.e. a second
  transaction manager next to the one the file graph backend already has
  (`storage_backends.py:989-995`). That is more code than the defect warrants
  for the clone-and-run deployment.
- Putting sessions into SQLite would still not share a transaction with the
  graph file.

What changes for the file path (and for postgres with `SESSION_BACKEND=file`)
is that a partial write is never silent:

- When every undo step succeeds, behaviour is unchanged: the original error.
- When any undo step fails, the response is `storage_error` with
  `rollback_incomplete: true` and a structured `residue` object listing the
  node ids not deleted, the staged keys not discarded, and whether the session
  was re-persisted. The ERROR log carries the same structured fields.
- `TEMPLATES_CONTRACT.md` is updated to say so; the sentence "may leave
  residual graph or session changes" stays, with the response shape added.

### Tables

Created in the graph's schema by the same boot migration, behind the same
catalog guard and advisory lock, only when `SESSION_BACKEND=postgres`:

```sql
-- One namespace for session and template ids, enforced by the primary key.
session_records (
  record_id   text PRIMARY KEY,
  kind        text NOT NULL CHECK (kind IN ('session', 'template')),
  doc         text NOT NULL,          -- the exact JSON the file backend writes
  meta        text,                   -- JSON of Session.meta(); NULL for templates
  row_version bigint NOT NULL,        -- +1 on every save, CAS token
  updated_at  timestamptz NOT NULL DEFAULT now(),
  scope_id    text
)
session_store_state (
  key   text PRIMARY KEY,             -- 'authority', 'migration'
  doc   jsonb NOT NULL,
  scope_id text
)
```

- **`doc` and `meta` are `text`, not `jsonb`.** JSONB rejects `\u0000` in
  strings and non-finite numbers (`postgres_backend.py:51-62`), both of which
  a session annotation can contain and the file backend stores. `meta` is no
  safer: `Session.meta()` carries the session `name` and `description`
  (`session_store.py:341-351`), and the REST models bound only their length
  (`rest_api.py:512-513`, `:567-568`), so a name with `\u0000` is accepted
  and stored by the file backend today; as `jsonb` it would fail the save and
  the migration. Both columns hold the JSON text the file backend's encoder
  produces (`\u0000` stays the six-character escape, which `text` stores), and
  the backend parses `meta` in Python for `list_meta`. `text` keeps the stored
  bytes identical to the file format, which also makes migration verification
  a byte comparison. Nothing queries inside either column. `meta` is written
  from `Session.meta()` in the same statement as `doc`.
- **One table, `kind` column.** A primary key on `record_id` makes the
  session/template id collision a constraint the server enforces across
  instances, instead of the check-then-create done under two separate file
  locks today (`session_store.py:941-956`). The session backend and the
  template backend are two views of the table filtered by `kind`.
- **Scope.** `scope_id` with the same policy as `SCOPED_TABLES` and
  `LAYER_TABLES`, so a scoped deployment keeps sessions as isolated as the
  graph rows they reference. Unscoped stores leave it NULL.
- Document size stays bounded by `DEFAULT_MAX_SESSION_DOCUMENT_BYTES`
  (25 MiB, `backend/core/image_ingest.py:58`); TOAST holds it out of line.
- A DML-only role gets a boot error naming the tables to provision, as
  `_create_layer_tables` does (`postgres_backend.py:689-697`), and
  `PERSISTENCE_BACKENDS.md` documents the DDL and grants.

### The backends

`PostgresSessionPersistenceBackend(graph_backend, kind)` lives in a new module
`backend/core/postgres_session_store.py`, imported only when selected (the
psycopg import stays off the base path, `postgres_backend.py:15-17`). It uses
the graph backend's pool, schema and scope, because the transaction it must
join is a connection of that pool. It implements the protocol unchanged:

| Method | Statement |
|---|---|
| `load(id)` | `SELECT doc, row_version ... WHERE record_id = %s AND kind = %s` |
| `save(doc)` | read a version: `UPDATE ... WHERE record_id = %s AND kind = %s AND row_version = %s`; read none: `INSERT ... ON CONFLICT (record_id) DO NOTHING` |
| `delete(id)` | `DELETE ... WHERE record_id = %s AND kind = %s AND row_version = %s` (the version this instance last read) |
| `list_ids()` / `list_meta()` | one `SELECT` filtered by `kind` |
| `transaction()` | see below |

The backend remembers, per record id, the `row_version` this instance last
read or wrote. An `UPDATE` or `delete` that affects no row raises
`SessionWriteConflict`: the row changed or was deleted by another instance.
An upsert is never used, so a stale instance cannot resurrect a record
another instance deleted. `SessionStore` evicts the cached session and the op
fails with the existing resync path.

An `INSERT` that affects no row is a different case, because the id was taken
rather than changed, and it is never routed to evict-and-resync. In the same
transaction the backend reads the existing row's `kind` and raises
`SessionIdTaken(kind)`:

- `kind` differs (a session insert hit a template, or the reverse): creation
  fails as an id held by the other store does today. A session create raises
  `SessionRetired`, the error `id_reserved` already produces
  (`session_store.py:1007-1008`); `save_template` draws a fresh id, as its
  allocation loop does on a collision (`templates.py:619-631`).
- `kind` is the same (another instance created that id first): an explicit-id
  create reloads the row and returns `(existing, False)`, as
  `create_with_capacity` does for an existing id (`session_store.py:1003-1005`);
  a generated id is redrawn.

Neither is retried inside the transaction. Both stores' advisory locks make the
collision rare rather than possible only by races: every creation path holds
the session and then the template transaction (`_creating_session`,
`session_manager.py:990-997`; `save_template`, `templates.py:614-618`), so the
`id_reserved` and `holds` checks run under both advisory locks across
instances. The direct `SessionStore.create` / `get_or_create` entry points
(`session_store.py:974`, `:1058`) have no production caller outside
`_creating_session` (`session_manager.py:1010-1312`); with
`SESSION_BACKEND=postgres` a session insert asserts that its transaction holds
the template advisory lock, so a caller that checks the template namespace
under the session lock alone fails a test instead of racing. The
primary key stays the backstop, and its outcome is the defined error above.

### Concurrency: what replaces `.sessions.lock`

`transaction()` must stay exclusive across processes (`session_store.py:397-405`).
In PostgreSQL it opens (or joins, see unit of work) a transaction on one pooled
connection and takes `pg_advisory_xact_lock(SESSION_LOCK_KEY, hashtext(schema || ':' || kind))`.
That is the same store-wide exclusion `.sessions.lock` gives today, now across
instances that share no filesystem, and released by commit or rollback so it
cannot leak.

As in the file backend (`session_store.py:535-554`), the backend first takes a
per-store in-process `RLock` and only then checks out a connection; nested
entries in the same thread increase a depth count and reuse the bound
connection. So at most one thread per store (and kind) holds a pooled
connection for a session or template transaction, and other threads wait on
the in-process lock without holding a connection. Callers that enter
`transaction()` without an outer lock (`TemplateStore.get/list/save/delete`,
`template_store.py:285-324`; `SessionStore.writing`, `session_store.py:1158`)
therefore cannot drain the pool. The bound connection is published as the
[unit of work](#unit-of-work) connection, so graph-backend reads made inside
the transaction (for example `staged_status` through `_run_layer`,
`postgres_backend.py:2265`, called from `create_with_capacity`) run on it
instead of checking out a second connection.

Store-wide is deliberate for the first release: it is what the existing
callers were written against (`SessionStore.writing`, the shape library's
`is_writing` check, `create_with_capacity`'s capacity count). Narrowing it to
a per-record row lock is an open question below.

The rule that keeps the pool from draining: **no thread waits on an
in-process lock while it holds a pooled connection.** Every in-process lock a
path needs is taken first; only then is a connection checked out (by the
backend's `transaction()` or by [`unit_of_work()`](#unit-of-work)), and only
PostgreSQL locks are taken on it afterwards. The global order, which every
path follows and a test asserts:

In-process, all before any connection:

1. session store lock (`SessionStore._lock`)
2. session backend in-process lock
3. graph node-lifecycle lock and write lock (copy mode only)
4. template backend in-process lock

PostgreSQL, on the one connection checked out after them:

5. session advisory lock (`kind='session'`)
6. template advisory lock (`kind='template'`)
7. graph shared save lock (`SAVE_LOCK_KEY`, taken by `apply_batch`)
8. staged-session record row `FOR UPDATE`, then layer entry rows
9. entity rows `FOR UPDATE`

Steps 1-4 are the in-process order `insert_template` already uses
(`templates.py:942-947`). What changes is where the connection is taken: today
the session backend's `transaction()` at step 2 would check one out before the
graph locks at step 3. Under PostgreSQL the backend's `transaction()` is split
into its in-process lock and its connection binding: the copy path takes locks
1-4 bare, then opens the unit, and the backend `transaction()` calls inside it
re-enter their (held, re-entrant) in-process locks, join the unit's connection
and take locks 5 and 6 on it. Any other path that takes a graph lock after a
session or template lock (staged writes) uses the same split. Template writes
(`TemplateStore.save`) take only steps 4 and 6 and never wait on a graph lock.
A whole-graph save holds lock 3 and takes lock 7 exclusively, and never
lock 2 or 4. An insertion waiting for lock 3 holds no connection, so the save that holds
lock 3 always finds one (see pool sizing below), and the two cannot form a
cycle through the pool or through the locks.

### Unit of work

`PostgresGraphPersistenceBackend` gains `unit_of_work()`, a context manager
that takes one pooled connection, begins a READ COMMITTED transaction, binds
the scope, and publishes the connection in a thread-local. While it is bound:

- `_apply_batch_once`, `_run_layer`, `read_write_evidence`-free reads, and the
  session and template backends run their statements on that connection and do
  not commit;
- their own deadlock retries are disabled; a `DeadlockDetected` or
  serialization failure aborts the whole unit and surfaces as `session_busy`
  (an existing insertion error code), so the caller retries the insertion;
- `pg_notify` calls queue inside the transaction and are delivered on commit
  only, as today.

`GraphStorage` gains the matching seam: inside a unit, `_commit` registers its
in-memory undo with the unit instead of treating the persist as final, and
graph events are held until commit. On rollback the in-memory undo runs (pure
memory, cannot fail on I/O) and the held events are dropped. On a commit whose
outcome is unknown (connection lost during `COMMIT`), the write token is read
back with `read_write_evidence`; if it is still unknown, the existing
`GraphWriteOutcomeUnknown` path re-reads the graph and the session is evicted
from the cache.

The backends declare a new capability `cross_store_transactions`.
`insert_template` checks it: when true, the copy path becomes

```
in-process locks 1-4           # no connection held while waiting
with unit_of_work():          # one connection, one transaction
    advisory locks 5-6         # backend transaction() joins the unit
    read template
    add_nodes / stage          # same connection
    _apply_op_sync             # session save on the same connection
commit -> publish events, staged events, session broadcast
```

and the undo block at `templates.py:1296-1345` is not entered; the in-memory
session and ring are still restored from the saved copy if the unit rolls
back. When false, the current path plus the
[never-silent](#file-backed-graph) residue report applies.

Reference-mode insertion writes only the session and needs no unit; it gets
the same backend and lock order.

### Multi-instance behaviour

- **Id uniqueness and capacity** are enforced by the primary key and by
  counting under the session advisory lock, across instances.
- **Lost updates and resurrection** are prevented by the `row_version` CAS.
  Two instances that both cached a session can no longer overwrite each
  other's save: the second save fails and that instance reloads. A save from
  an instance whose cached version predates another instance's delete matches
  no row and fails, and a delete of a version another instance has since
  changed fails likewise.
- **Cache freshness.** Each save sends `pg_notify` on a channel derived from
  the schema (as `_channel_for`, `postgres_backend.py:285`) with
  `{kind, record_id, row_version}`. The existing listening connection receives
  it and `SessionStore` evicts the entry if its cached version is older. No new
  connection is needed.
- **Op rings** stay per instance and in memory (`session_store.py:920`). A
  client reconnecting to another instance gets a full snapshot: `ops_since`
  returns `None` when the ring cannot prove continuity
  (`session_store.py:2142-2161`), and the caller already falls back to it.
- **Live fan-out** between instances is not provided: the core guarantees
  per-session serialization within one instance
  (`docs/MULTI_USER_SESSIONS_DESIGN.md:969`). Deployments with several
  instances keep using sticky routing per session or a hosted event bus.
- **Pool sizing.** Session and template transactions now draw from the graph
  pool. The server-wide formula `instance_count * (pool_size + 1)`
  (`postgres_backend.py:182-198`) still bounds connections, but up to two of
  an instance's `pool_size` connections can be held by the session stores:
  one by the holder of lock 2 (a session transaction, or an insertion's unit,
  whose holder also holds lock 4) and one by a holder of lock 4 alone (a
  template transaction). Threads waiting on locks 1-4 hold none, by the rule
  above, so any number of concurrent insertions still hold at most one
  connection between them, leaving `pool_size - 2` for graph writers. With
  `SESSION_BACKEND=postgres` the default pool rises to 6 and boot refuses a
  pool smaller than 3; `PERSISTENCE_BACKENDS.md` documents both.

### Migration from file-backed stores

A new operator script `scripts/migrate_sessions_to_postgres.py`, run with all
instances stopped (the same precondition as the offline backup):

1. **Preflight.** Opens the session directory and `templates` subdirectory with
   `FileSessionPersistenceBackend` under `transaction()`, and refuses if any
   document fails `Session.from_dict` or `validate_template`, if a session and
   a template share an id, or if `session_store_state.authority` is already
   `postgres` with a different source fingerprint.
2. **Copy, resumable.** Inserts records in batches of 100, one transaction per
   batch, with `INSERT ... ON CONFLICT (record_id) DO NOTHING`. Each batch also
   upserts `session_store_state.migration` with the source fingerprint
   (sha256 over sorted `(id, sha256(file bytes))`) and the count done. A
   re-run after a crash continues; already-copied identical rows are skipped.
3. **Idempotent and conflict-safe.** A row that exists with different bytes
   is a conflict: the script lists the ids and stops. It never overwrites
   unless `--replace-conflicting` is given.
4. **Verify.** Re-reads every row and compares bytes with the file.
5. **Cut over.** Writes `session_store_state.authority = {"store": "postgres",
   "fingerprint": ...}` in the last transaction. Only then does a boot with
   `SESSION_BACKEND=postgres` accept the store.
6. **Rollback.** The script never modifies or deletes the files. Because
   step 5 already wrote the authority row, every rollback clears it with
   `--release-authority` before `SESSION_BACKEND=file` can boot (see the boot
   guards below). Before any write through the new store,
   `--release-authority` alone is enough: it re-reads every row, and clears
   the row only if the table still matches the fingerprint recorded at
   cut-over, so the unchanged files are still current. After writes, the
   table no longer matches; the operator runs `--export-to-dir <empty dir>
   --release-authority`, which writes the file layout (atomic per file, the
   same bytes) and clears the row in the same run, and points `sessions_dir`
   at the exported directory.

Boot guards, so neither store is lost silently:

- `SESSION_BACKEND=postgres`, no authority row, non-empty `sessions_dir`:
  refuse, naming the migration script.
- `SESSION_BACKEND=postgres`, no authority row, empty directory: claim
  authority (fresh install).
- `SESSION_BACKEND=file` with a postgres graph whose authority row says
  `postgres`: refuse, naming `--release-authority`.

Profile templates are configuration and are not migrated; the boot collision
check (`server.py:547-552`) runs against the table instead of the directory.

### Backup and restore

- Add `scripts/session_backup_postgres_snapshot.py` implementing
  `open_backup(hook)`. It opens one `REPEATABLE READ READ ONLY` transaction and
  serves the session backend, the template backend, and a read-only
  `WriteModes` over layer tables from that single snapshot. This satisfies the
  `backup_snapshot()` requirement (`session_backup.py:96-101`) without stopping
  writers, because a merge in PostgreSQL is one transaction
  (`SESSION_OVERLAY_CONTRACT.md:912`) and no pending merge can be observed.
- `create_backup` is unchanged; the artifact keeps format version 2, the
  embedded-asset table and per-asset SHA-256. Unmerged staged changes are
  still refused.
- Add `scripts/session_restore_postgres.py` implementing `open_restore`:
  restore into a target schema whose `session_records` is empty (refused
  otherwise), all records in one transaction, so `publish()` is that commit.
- Graph and sessions now share one database, so a database-level backup of the
  schema captures both consistently. The logical session backup stays the
  portable, authorization-checked export; `SESSION_BACKUP.md` says which to
  use for what.
- The threat model gains a trust boundary for the PostgreSQL snapshot (the
  role used, its read-only transaction, the scope binding) next to boundary 2.

### Actor erasure

`backend/service/actor_erasure.py:139-140` gains a PostgreSQL entry: rewrite
`activity_log` actor ids in `session_records` (kind `session`) in one
transaction under the session advisory lock, with the same
`validate_erasure` checks the graph backend uses.

### Configuration and rollout

| Setting | Values | Default |
|---|---|---|
| `SESSION_BACKEND` | `file`, `postgres` | `file` |

- Opt-in in the first release. `postgres` requires `GRAPH_BACKEND=postgres`
  and reuses its DSN, schema, scope and pool; there is no separate DSN, since a
  different database could not share the transaction.
- The startup log states the session backend and whether
  `cross_store_transactions` is active.
- Release notes and `PERSISTENCE_BACKENDS.md` describe the migration. Whether
  the default flips to `postgres` for postgres-graph deployments in a later
  release is an open question.

### Fit with the shared storage plan

A hosted deployment's shared storage plan (phase 1) expects session
persistence to sit behind the core's `SessionPersistenceBackend` seam in a
shared PostgreSQL database, with scope isolation at the row level
(`docs/MULTI_USER_SESSIONS_DESIGN.md:347` names a shared Postgres-backed
session backend as designed out-of-tree). This design fits that:

- The protocol signatures do not change (contract obligation 1,
  `MULTI_USER_SESSIONS_DESIGN.md:966`); the core backend is one
  implementation a host may use or replace.
- The stored document is the `Session` shape (obligation 2); no graph
  internals in session rows.
- The scope column is the existing opaque seam; the core never interprets it.
- The unit of work and `cross_store_transactions` are additive. A host backend
  that cannot join the graph's transaction simply does not declare the
  capability and gets the never-silent compensating path.
- Nothing here depends on, or describes, hosted features beyond the seam.

## Test plan

Each test names the guarantee it falsifies. PostgreSQL tests use the existing
per-test schema convention (`postgres_backend.py:351-353`) and skip without a DSN,
as the graph backend's tests do.

1. **Atomic copy, direct target.** Inject a failure in the session save inside
   the unit: no node or edge row exists, no graph event fired, the in-memory
   graph and session equal their pre-call state, and no NOTIFY was delivered.
2. **Atomic copy, staged target.** Same, for a staged session: no layer entry,
   no staged event.
3. **Commit outcome unknown.** Drop the connection at `COMMIT`: the result is
   `storage_error`, and after the evidence read the graph and the session in
   memory match the database.
4. **Never silent (file path).** Make one undo step fail: the response carries
   `rollback_incomplete: true` and the residue ids.
5. **Protocol conformance.** Run the existing `SessionPersistenceBackend` and
   `TemplateStore` tests against both backends (parametrized), including
   `transaction()` exclusivity from two processes.
6. **Id collisions.** From a second instance, creating a session with a
   template's id raises `SessionRetired`, and the first instance's cached
   template is not evicted; creating a session whose id another instance
   created first returns `(existing, False)`. With the `id_reserved` check
   stubbed to pass, the same two inserts reach the primary key and give the
   same two outcomes (`SessionIdTaken`, never `SessionWriteConflict`). A
   session insert in a transaction without the template advisory lock fails
   its assertion.
7. **CAS.** Two backends cache one session; the second save raises
   `SessionWriteConflict` and the notification evicts the stale cache. After
   one backend deletes the session, the other's save raises
   `SessionWriteConflict` and the row stays absent; a delete of a stale
   version fails likewise.
8. **Lock order and pool.** An insertion and a whole-graph save run
   concurrently without deadlock; an insertion and a template save likewise.
   With `pool_size=3`, eight concurrent copy insertions, a whole-graph save
   holding the graph write lock, and twenty threads calling
   `TemplateStore.get` and `create_with_capacity` all complete without a pool
   timeout, and instrumented locks record that no thread acquired an
   in-process lock while holding a pooled connection and that the session
   stores never held more than two connections.
9. **Round trip of hostile bytes.** A session with `\u0000` and non-ASCII text
   in an annotation, in its `name` and in its `description` is byte-identical
   after save/load and after migration, and `list_meta` returns the name and
   description unchanged.
10. **Migration.** Interrupt after one batch and re-run: completes, no
    duplicates; a differing row stops with the conflict list; verify detects a
    corrupted row; boot guards refuse the three mismatched states.
11. **Backup snapshot.** One transaction updates a session record and a
    template record; with a barrier between the integration's session read
    and its template read, a backup taken while it commits contains either
    both new versions or both old ones (the logical backup holds no graph
    data, so graph consistency is covered by the database-level backup, not
    this test). Restore into a non-empty target is refused.
12. **Config.** `SESSION_BACKEND=postgres` with a file graph is a boot error.

## Open questions for the owner

1. Should the default flip to `SESSION_BACKEND=postgres` for postgres-graph
   deployments in a later release, or stay opt-in permanently?
2. Is the store-wide advisory lock acceptable for the first release, or
   should `transaction()` move to per-record row locks now? Per-record locks
   need the callers that rely on store-wide exclusion (capacity count, shape
   library `is_writing`) to be reworked.
3. Is the new `rollback_incomplete` / `residue` response field on the
   file-backed path acceptable as an additive API change, or should it be an
   activity-log record only?
4. Should the shape library (`<sessions_dir>/shape-library`) follow sessions
   into PostgreSQL in the same release? Insertion only reads it today.
5. For several instances, is the CAS plus notify-driven eviction enough for
   phase 1, or should the spec require sticky routing per session explicitly?
6. Should `migrate_sessions_to_postgres.py` also support a live (writers
   running) mode, or is an offline window acceptable?

## Build tasks

1. `PostgresGraphPersistenceBackend.unit_of_work()` with the thread-local
   connection, retries disabled inside a unit, and the
   `cross_store_transactions` capability.
2. `GraphStorage` unit seam: registered in-memory undo, events held until
   commit, evidence read on unknown commit outcome.
3. Tables and boot migration (`session_records`, `session_store_state`), scope
   policy, DML-only role error; DDL and grants in `PERSISTENCE_BACKENDS.md`.
4. `backend/core/postgres_session_store.py`: session and template backends,
   advisory-lock `transaction()` split into in-process lock and connection
   binding, CAS, `SessionWriteConflict` and `SessionIdTaken` and their
   handling in `SessionStore` and `save_template`.
5. Cache eviction over the existing listener channel.
6. `SESSION_BACKEND` setting, boot validation, authority guards, server wiring
   in `backend/api_host/server.py:534-552`, startup log line.
7. `insert_template` copy path: in-process locks, then the unit; lock-order
   assertion including "no in-process lock wait while holding a connection".
8. Never-silent residue response on the compensating path;
   `TEMPLATES_CONTRACT.md` update.
9. `scripts/migrate_sessions_to_postgres.py` with resume, verify, export and
   release.
10. PostgreSQL backup and restore integrations; `SESSION_BACKUP.md` and the
    session backup threat model.
11. Actor erasure for `session_records`.
12. Tests 1-12 above; `backend/DEVELOPMENT.md` and release notes.
