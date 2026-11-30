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
(`<sessions_dir>/shape-library`, `backend/api_host/server.py:555-562`), user
preferences (`<sessions_dir>/user-preferences`, `:656`) or the conversation
taint registry (`<sessions_dir>/conversation-taint`, `:669`), which stay in
`sessions_dir` in either mode; a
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
  graph rows they reference. Unscoped stores leave it NULL. The backend's own
  predicate is the layer tables' stricter one, `scope_id IS NOT DISTINCT FROM`
  the instance's scope (`PERSISTENCE_BACKENDS.md`, layer store), so a record
  belongs to exactly the scope that wrote it. Ids stay unique across scopes;
  see the id-taken rules under [The backends](#the-backends).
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
read or wrote *and saw commit*. A `load` or `save` inside a transaction or
unit records its version in that transaction's pending map, not in the
remembered map; commit promotes the pending entries, a rollback discards
them, and an unknown commit outcome discards them and evicts the session
(below), which also drops its remembered entry. So after a rolled-back unit
the remembered version is the one the unchanged row still carries, and after
an unknown outcome the next `get()` reloads row and version together; the
next save on the session is never checked against a version that never
committed. An `UPDATE` or `delete` that affects no row raises
`SessionWriteConflict`: the row changed or was deleted by another instance.
An upsert is never used, so a stale instance cannot resurrect a record
another instance deleted.

`SessionWriteConflict` subclasses `OSError`, so every caller that already
answers a failed session save answers it the same way, with no new error
code: the REST routes catch `OSError` and return `storage_error`
(`rest_api.py:1879-1880`, `staging.py:1259-1260`, HTTP 503 per
`rest_api.py:738`), and an insertion maps it to `storage_error` as it does
any failed save. Before re-raising, `SessionStore` *evicts* the session:

- it drops the cached `Session` **and** its op ring (`_sessions` and
  `_rings`, `session_store.py:919-920`) under `SessionStore._lock`, so the
  next `get()` reloads the row and starts an empty ring. The caller's own
  in-memory rollback (`_apply_op_sync`, `session_manager.py:3261-3270`) then
  restores fields on the detached object, and its `restore_ring` finds no
  ring and does nothing (`session_store.py:2124-2140`);
- it publishes `{"type": "resync"}` on the session's bus, the sentinel the
  slow-consumer path already sends (`session_hub.py:138-143`). Every stream
  handler already turns it into a full `catch_up` snapshot
  (`_resolve_stream_event`, `rest_api.py:666-679`; `:2440`), so connected
  clients that applied the op optimistically reload the persisted state.

The client therefore sees `storage_error` for the op and a fresh snapshot on
its stream; a retry applies against the reloaded session. The same eviction
is used for every other reason a cached session may be stale (cache
freshness and an unknown commit outcome, below).

An `INSERT` that affects no row is a different case, because the id was taken
rather than changed, and it is never routed to evict-and-resync. In the same
transaction the backend reads the existing row's `kind` under the same scope
predicate as `load` and raises `SessionIdTaken(kind)`, where `kind` is
`None` when that read finds no row:

- `kind` differs (a session insert hit a template, or the reverse): creation
  fails as an id held by the other store does today. A session create raises
  `SessionRetired`, the error `id_reserved` already produces
  (`session_store.py:1007-1008`); `save_template` draws a fresh id, as its
  allocation loop does on a collision (`templates.py:619-631`).
- `kind` is the same (another instance created that id first): an explicit-id
  create reloads the row and returns `(existing, False)`, as
  `create_with_capacity` does for an existing id (`session_store.py:1003-1005`);
  a generated id is redrawn.
- `kind` is `None` (the id is held by a row of another scope, or by an
  unscoped row a scoped instance may not use, which the row-level policy or
  the predicate hides): handled as the differing-kind case, so an
  explicit-id session create raises `SessionRetired` and a generated session
  or template id is redrawn. The error says only that the id is unavailable
  and never which scope or kind holds it. This is the outcome
  `record_staged` already gives for the same situation on
  `graph_staged_sessions` (`postgres_backend.py:2300-2320`).

The primary key is `record_id` alone, not `(scope_id, record_id)`, as
`graph_staged_sessions` is keyed by `session_id` alone: a session id is also its staged-session record's key
and the authorization key of a template, so two scopes in one schema must not
hold the same id. The `INSERT` runs under a savepoint, so when row-level
security rejects it outright (the privilege error `PERSISTENCE_BACKENDS.md`
describes for the layer tables) the backend rolls back to the savepoint and
takes the `kind` is `None` branch; the transaction, its advisory locks and,
inside a unit, the graph writes survive.

The taken id is never retried; a redraw inserts a fresh id in the same
transaction, which the savepoint keeps usable. Both stores' advisory locks
make a same-scope collision rare rather than possible only by races: every
creation path holds the session and then the template transaction (`_creating_session`,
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

The two PostgreSQL backends of one instance (session and template kind) share
**one** in-process `RLock`, the *store lock*, instead of one per backend as
the file backend has (`session_store.py:535-554`). `transaction()` on either
backend takes the store lock and, on the outermost entry in the thread, checks
out one connection; nested entries in the same thread, on either backend,
re-enter the store lock and reuse the bound connection, taking that kind's
advisory lock on it if not yet held. So at most one thread per instance holds
a pooled connection for session or template work, and every other thread
waits on the store lock without holding one. Callers that enter
`transaction()` without an outer lock (`TemplateStore.get/list/save/delete`,
`template_store.py:285-324`; `SessionStore.writing`, `session_store.py:1158`)
therefore cannot drain the pool. The bound connection is published as the
[unit of work](#unit-of-work) connection, so graph-backend reads made inside
the transaction (for example `staged_status` through `_run_layer`,
`postgres_backend.py:2265`, called from `create_with_capacity`) run on it
instead of checking out a second connection.

Most backend calls are made **outside** `transaction()`. `SessionStore`
calls `save`, `delete`, `load` and `list_meta` under its own
`SessionStore._lock` only: `persist` and `persist_snapshot` (the save of
every applied op, `session_manager.py:3260`), `rename`, `delete` and
`_ensure_meta_cache` (`session_store.py:1089-1146`); `writing()` holds
`transaction()` only while it registers the writer (`:1158`), not around the
persist. The file backend relies on per-file atomic replace for these. The
PostgreSQL backend therefore runs every protocol method called outside a
`transaction()` as one of its own: it enters `transaction()` (store lock,
the bound connection or one checked out, the kind's advisory lock), runs the
statement, and commits on exit. Inside an open `transaction()` or unit it
joins it and does not commit. So every session or template read and write,
on every path, runs under the store lock and the kind's advisory lock and on
the one connection the store lock admits; the "at most one connection"
claim above covers the op-persist path too. The lock order is unchanged:
`SessionStore._lock` (lock 1) is taken before the store lock (lock 2) on
these paths, as in `get()`.

One lock for both kinds is what makes the paths that hold the session
transaction and then enter the template transaction safe: `_creating_session`
(`session_manager.py:990-997`) and the shape library's `usage_snapshot` and
commit (`shape_library.py:207`, `:373`) re-enter a lock they already hold
instead of waiting for a second one with a connection checked out. The cost
is that, within one instance, template reads wait behind session
transactions and the reverse; across instances the two kinds still use
separate advisory locks.

Store-wide is deliberate for the first release: it is what the existing
callers were written against (`SessionStore.writing`, the shape library's
`is_writing` check, `create_with_capacity`'s capacity count). Narrowing it to
a per-record row lock is an open question below.

The rule that keeps the pool from draining: **no thread waits on an ordered
in-process lock while it holds a pooled connection.** Every ordered lock a
path needs is taken first; only then is a connection checked out (by the
backend's `transaction()` or by [`unit_of_work()`](#unit-of-work)). After
that the thread takes only PostgreSQL locks, re-entries of ordered locks it
already holds, and *leaf* locks. A leaf lock's holder never waits for a
pooled connection or an ordered lock while holding it, so waiting on one is
bounded by in-memory or local file work. The global order, which every path
follows and a test asserts:

Ordered in-process locks, all before any connection:

1. session store lock (`SessionStore._lock`)
2. the store lock (session and template backends)
3. graph node-lifecycle lock and write lock (copy mode only)

PostgreSQL, on the one connection checked out after them:

4. session advisory lock (`kind='session'`)
5. template advisory lock (`kind='template'`)
6. graph shared save lock (`SAVE_LOCK_KEY`, taken by `apply_batch`)
7. staged-session record row `FOR UPDATE`, then layer entry rows
8. entity rows `FOR UPDATE`

Leaf locks, which may be taken while a connection is held:

- `SessionStore._writers_lock` (`session_store.py:926`), held only for the
  writer-count bookkeeping (`:1158-1170`, `:1180`, `:1191`); callbacks run
  after it is released.
- the shape library backend's `RLock` and its `library.lock` file lock
  (`shape_library.py:61-93`). Its holders either only read or write
  `library.json` (`revision`, `snapshot`, `templates.py:1028`), or run a
  commit's `change` (`shape_library.py:326-368`), whose usage reads go
  through `sessions.transaction()` and the template transaction that the
  enclosing commit (`:373`) already holds, so they re-enter the store lock
  and reuse its connection.

`insert_template` today takes the session store lock, the session backend
transaction, the graph locks, then the template backend transaction
(`templates.py:942-947`). Under PostgreSQL the backend's `transaction()` is
split into the store lock and the connection binding: the copy path takes
locks 1-3 bare, then opens the unit, and the backend `transaction()` calls
inside it re-enter the held store lock, join the unit's connection and take
locks 4 and 5 on it. Any other path that takes a graph lock after the store
lock (staged writes) uses the same split. Every other path takes no graph
lock, so a plain `transaction()` (store lock, then connection) already
follows the rule: `_creating_session` re-enters the store lock for the
template kind, the shape library takes leaf locks only, and
`SessionStore.writing` takes the leaf `_writers_lock`. A whole-graph save
holds lock 3 and takes lock 6 exclusively, and never lock 2. An insertion
waiting for lock 3 holds no connection, so the save that holds lock 3 always
finds one (see pool sizing below), and the two cannot form a cycle through
the pool or through the locks.

### Unit of work

`PostgresGraphPersistenceBackend` gains `unit_of_work()`, a context manager
that takes one pooled connection, begins a READ COMMITTED transaction, binds
the scope, and publishes the connection in a thread-local. While it is bound:

- `_apply_batch_once`, `_run_layer`, `read_write_evidence`-free reads, and the
  session and template backends run their statements on that connection and do
  not commit;
- joined calls skip their own transaction setup. `_apply_batch_once` and
  `_layer_transaction` (used by `_run_layer`) open with `SET TRANSACTION
  ISOLATION LEVEL READ COMMITTED` (`postgres_backend.py:1629`, `:2189`),
  which PostgreSQL rejects once the transaction has run any statement, and
  the advisory locks and template read run first. So the isolation level and
  `_bind_scope` are issued once, as the first statements, by whoever opens
  the transaction: `unit_of_work()`, or the session backend's outermost
  `transaction()` when it checks out its own connection. A call that finds a
  bound connection opens neither `conn.transaction()` nor the `SET` and
  starts at its first data statement; the same holds for `staged_status`
  through `_run_layer` inside a plain `transaction()`;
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
back with `read_write_evidence`: if it committed, the held callbacks run as
on a normal commit; if it did not, the unit is handled as rolled back; if it
is still unknown, the held callbacks are dropped, the existing
`GraphWriteOutcomeUnknown` path re-reads the graph, and the session is
evicted (cached session, op ring and a `resync` on its bus, see
[The backends](#the-backends)), so its clients reload whatever the database
holds.

The session side needs the same hold. `_apply_op_sync` persists and then, on
the same thread, runs `before_broadcast` (the staged events of an insertion
into a staged session, `templates.py:1292-1296`) and publishes the op on the
session bus (`session_manager.py:3275-3285`). Inside a unit that is before
`COMMIT`, so a rolled-back or unknown commit would already have sent clients
an op seq the database does not hold. While a unit is bound,
`_apply_op_sync` therefore registers `before_broadcast` and the op publish
with the unit as after-commit callbacks instead of running them, in the
order it would have run them; they run after the graph events on commit and
are dropped on rollback or unknown outcome like the graph events. Outside a
unit nothing changes.

The backends declare a new capability `cross_store_transactions`.
`insert_template` checks it: when true, the copy path becomes

```
in-process locks 1-3           # no connection held while waiting
with unit_of_work():          # one connection, one transaction
    advisory locks 4-5         # backend transaction() joins the unit
    read template
    add_nodes / stage          # same connection
    _apply_op_sync             # session save on the same connection
commit -> held callbacks, in order: graph events, staged events
          (before_broadcast), session op broadcast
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
  it and, if the cached version is older, `SessionStore` evicts the session as
  a CAS conflict does ([The backends](#the-backends)): cached session and op
  ring together, then a `resync` on its bus. No new connection is needed.
  When the listening connection is re-established, notifications sent while
  it was down are lost, so the store evicts every cached session and ring.
- **Op rings** stay per instance and in memory (`session_store.py:920`).
  Dropping the ring with the session is what keeps catch-up correct: `get()`
  only creates a ring when none exists (`setdefault`, `session_store.py:1083`)
  and `ops_since` checks only `since_seq` against `session.seq` and the ring's
  oldest seq (`:2142-2162`), so a ring kept across a reload would hide the
  seqs a peer instance wrote and return an incomplete op list. With the ring
  dropped, a client behind the reloaded `seq` meets an empty ring, or one
  whose oldest seq is past its own, and `ops_since` returns `None`; the
  caller falls back to a full snapshot (`catch_up`,
  `session_manager.py:3391-3401`). A client reconnecting to another instance
  gets the same, since that instance's ring never held its ops.
- **Live fan-out** between instances is not provided: the core guarantees
  per-session serialization within one instance
  (`docs/MULTI_USER_SESSIONS_DESIGN.md:969`). Deployments with several
  instances keep using sticky routing per session or a hosted event bus.
- **Pool sizing.** Session and template transactions now draw from the graph
  pool. The server-wide formula `instance_count * (pool_size + 1)`
  (`postgres_backend.py:182-198`) still bounds connections, but one of an
  instance's `pool_size` connections can be held by the session stores: the
  one bound by the holder of the store lock (a session or template
  transaction, or an insertion's unit). Threads waiting on locks 1-3 hold
  none, by the rule above, so any number of concurrent insertions, session
  creations, shape library commits and template reads hold at most one
  connection between them, leaving `pool_size - 1` for graph writers. With
  `SESSION_BACKEND=postgres` the default pool rises to 5, so graph writers
  keep the four they have today, and boot refuses a pool smaller than 2;
  `PERSISTENCE_BACKENDS.md` documents both.

### Migration from file-backed stores

A new operator script `scripts/migrate_sessions_to_postgres.py`, run with all
instances stopped (the same precondition as the offline backup):

1. **Preflight.** Opens the session directory and `templates` subdirectory with
   `FileSessionPersistenceBackend` under `transaction()`, and refuses if any
   document fails `Session.from_dict` or `validate_template`, if a session and
   a template share an id, or if `session_store_state.authority` is already
   `postgres` with a different source fingerprint. It also refuses unless
   `session_records` is empty, or `session_store_state.migration` records
   the same source fingerprint (a resumed run over unchanged files); rows
   left by any other run are never merged into a new migration.
2. **Copy, resumable.** Inserts records in batches of 100, one transaction per
   batch, with `INSERT ... ON CONFLICT (record_id) DO NOTHING`. Each batch also
   upserts `session_store_state.migration` with the source fingerprint
   (sha256 over sorted `(id, sha256(file bytes))`) and the count done. A
   re-run after a crash continues; already-copied identical rows are skipped.
3. **Idempotent and conflict-safe.** A row that exists with different bytes
   is a conflict: the script lists the ids and stops. It never overwrites
   unless `--replace-conflicting` is given.
4. **Verify.** Re-reads every row and compares bytes with the file, and
   checks the reverse direction: a row with no source file fails the
   verify, so the table holds exactly the directory's records.
5. **Cut over.** Writes `session_store_state.authority = {"store": "postgres",
   "fingerprint": ...}` in the last transaction. Only then does a boot with
   `SESSION_BACKEND=postgres` accept the store.
6. **Rollback**, with all instances stopped as for the migration. Steps 1-5
   never modify or delete the files. Because step 5 already wrote the
   authority row, every rollback clears it with `--release-authority` before
   `SESSION_BACKEND=file` can boot (see the boot guards below). Release
   always ends with the table empty: in its last transaction it deletes every
   `session_records` row of the instance's scope and the `migration` and
   `authority` rows together, so the files are the only copy while the file
   backend is authoritative, and a later migration starts from an empty
   table and cannot bring back a record deleted in file mode. Before any
   write through the new store, `--release-authority` alone is enough: it
   re-reads every row, and releases only if the table still matches the
   fingerprint recorded at cut-over, so the unchanged files are still current.
   After writes, the table no longer matches; the operator runs
   `--export-in-place --release-authority`. Under both file backends'
   `transaction()` it writes every session row to `<sessions_dir>` and every
   template row (tombstones included) to `<sessions_dir>/templates` (row
   bytes, atomic per file as the file backend writes), removes the session
   and template files whose ids the table no longer holds, verifies the
   directory against the table, and releases last, as above. The
   export stays in `sessions_dir` because that directory also holds stores
   that never moved and kept being written while PostgreSQL was
   authoritative: the shape library (`shape-library`, `server.py:556-557`),
   user preferences (`user-preferences`, `:656`) and the conversation taint
   registry (`conversation-taint`, `:669`;
   `backend/ui/conversation_state.py:51`). The export touches only `*.json`
   session files at the top level and the `templates` directory, so those
   stores are kept as they are and `sessions_dir` is not repointed. A run
   interrupted before the last step leaves the authority row and the rows
   set, so a file boot is still refused and a re-run rewrites the same files.

Boot guards, so neither store is lost silently:

- `SESSION_BACKEND=postgres`, no authority row, and `sessions_dir` holds a
  session file or a template file: refuse, naming the migration script.
- `SESSION_BACKEND=postgres`, no authority row, and `session_records` holds
  rows or a `migration` row exists (an interrupted migration): refuse, naming
  the migration script.
- `SESSION_BACKEND=postgres`, no authority row, and none of these: claim
  authority (fresh install). The other stores in the directory (shape library, user
  preferences, conversation taint) do not count; they stay file-backed in
  either mode.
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
   graph and session equal their pre-call state, no NOTIFY was delivered, and
   no subscriber of the session bus received the op. A second case fails the
   `COMMIT` itself, after `_apply_op_sync` returned: still no op event and no
   graph event. In both cases the next op applied to the session afterwards
   persists without `SessionWriteConflict` or `resync` (the rolled-back
   `row_version` was not remembered).
2. **Atomic copy, staged target.** Same, for a staged session: no layer entry,
   no staged event (`before_broadcast` never ran), no op event. Without an
   injected failure the same insertion commits, so `_apply_batch_once` and
   `staged_status` through `_run_layer`, joined after the advisory locks and
   template read, issued no transaction setup of their own; likewise
   `create_with_capacity` on a staged session inside a plain `transaction()`.
3. **Commit outcome unknown.** Drop the connection at `COMMIT`: the result is
   `storage_error`, no op, staged or graph event was published, and after the
   evidence read the graph and the session in memory match the database; when
   the evidence stays unknown, subscribers receive a `resync` and the next
   catch-up is a full snapshot, and the next op on the session saves against
   the reloaded `row_version` without a conflict. With evidence that the
   commit landed, the held events are published once, in order.
4. **Never silent (file path).** Make one undo step fail: the response carries
   `rollback_incomplete: true` and the residue ids.
5. **Protocol conformance.** Run the existing `SessionPersistenceBackend` and
   `TemplateStore` tests against both backends (parametrized), including
   `transaction()` exclusivity from two processes. With another process
   holding `transaction()`, a `SessionStore.persist`, `rename`, `delete` and
   `list_meta` (none of which enter `transaction()`) block until it ends.
6. **Id collisions.** From a second instance, creating a session with a
   template's id raises `SessionRetired`, and the first instance's cached
   template is not evicted; creating a session whose id another instance
   created first returns `(existing, False)`. With the `id_reserved` check
   stubbed to pass, the same two inserts reach the primary key and give the
   same two outcomes (`SessionIdTaken`, never `SessionWriteConflict`). With
   two scopes in one schema, an explicit-id session create of an id the other
   scope holds raises `SessionRetired`, a template save whose generated id the
   other scope holds commits under a redrawn id, and the other scope's row is
   unchanged. A session insert in a transaction without the template advisory
   lock fails its assertion.
7. **CAS.** Two backends cache one session; the second save raises
   `SessionWriteConflict` and the notification evicts the stale cache.
   Through `SessionManager`, an op whose save conflicts is answered
   `storage_error`, its subscribers receive a `resync`, and the next `get()`
   returns the row's state. After instance B writes seqs 6-8 to a session
   instance A holds at seq 5 with ops 1-5 in its ring, A's notify-driven
   eviction makes `ops_since(id, 3)` return `None`, never `[4, 5]`. After
   one backend deletes the session, the other's save raises
   `SessionWriteConflict` and the row stays absent; a delete of a stale
   version fails likewise.
8. **Lock order and pool.** An insertion and a whole-graph save run
   concurrently without deadlock; an insertion and a template save likewise.
   With `pool_size=2`, eight concurrent copy insertions, a whole-graph save
   holding the graph write lock, and twenty threads calling
   `TemplateStore.get`, `SessionManager.create_session`, the shape library's
   `usage_snapshot` and commit, `SessionStore.writing`, and `apply_ops`
   (the op-persist path outside `transaction()`) all complete
   without a pool timeout. Instrumented locks record that no thread acquired
   an ordered in-process lock it did not already hold while holding a pooled
   connection, that every lock taken under a connection is a PostgreSQL lock,
   a re-entry or a listed leaf lock, and that the session stores never held
   more than one connection.
9. **Round trip of hostile bytes.** A session with `\u0000` and non-ASCII text
   in an annotation, in its `name` and in its `description` is byte-identical
   after save/load and after migration, and `list_meta` returns the name and
   description unchanged.
10. **Migration.** Interrupt after one batch and re-run: completes, no
    duplicates; a differing row stops with the conflict list; verify detects a
    corrupted row; boot guards refuse each mismatched state they list. After
    `--release-authority` the table is empty; deleting a session file and a
    template file in file mode and migrating again leaves neither id in the
    table after cut-over, and a migration over rows left with a different
    fingerprint is refused. After
    writes through the new store, `--export-in-place --release-authority`
    leaves `shape-library`, `user-preferences` and `conversation-taint`
    byte-identical, removes the file of a session deleted in PostgreSQL, and
    a file boot then serves the table's sessions, templates and the same
    shape library.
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

Delivered as three items, each with its own PR and review, in this order.
The design above stays one document so the items share one lock order and
one table definition.

**Item A: schema and write rules.** Tables, keys and scope rules; the
conditional update and delete; `text` columns for documents; the id-taken
outcomes.

1. Tables and boot migration (`session_records`, `session_store_state`), scope
   policy, DML-only role error; DDL and grants in `PERSISTENCE_BACKENDS.md`.
2. `backend/core/postgres_session_store.py`: session and template backends,
   `transaction()` as the shared store lock, then one connection, then the
   kind's advisory lock; protocol methods called outside it run as their own
   `transaction()`; CAS, `SessionWriteConflict` (an `OSError`) and
   `SessionIdTaken` (savepoint, hidden-row case) and their handling in
   `SessionStore` and `save_template`; remembered `row_version`s promoted
   only on commit.
3. Session eviction (cached session and op ring together, then a `resync`
   on the session bus) on a CAS conflict, over the existing listener channel,
   and of every cached session when the listener reconnects.
4. `SESSION_BACKEND` setting, boot validation, server wiring in
   `backend/api_host/server.py:534-552`, startup log line.
5. Tests 5, 6, 7, 9 and 12.

**Item B: locking and connection order.** One global lock order across every
path that touches a session, a template or the shape library, the pool
sizing, and the unit of work.

6. `transaction()` split into store lock and connection binding for paths
   that take graph locks; leaf-lock declarations; lock-order instrumentation
   ("no ordered in-process lock wait while holding a connection"); pool
   default and minimum.
7. `PostgresGraphPersistenceBackend.unit_of_work()` with the thread-local
   connection, isolation level and scope set once by whoever opens the
   transaction (joined `_apply_batch_once` and `_run_layer` skip their
   own), retries disabled inside a unit, and the
   `cross_store_transactions` capability.
8. `GraphStorage` unit seam: registered in-memory undo, events held until
   commit, evidence read on unknown commit outcome; `_apply_op_sync`
   registers `before_broadcast` and the op publish as after-commit callbacks
   while a unit is bound.
9. `insert_template` copy path: ordered locks, then the unit.
10. Never-silent residue response on the compensating path;
    `TEMPLATES_CONTRACT.md` update.
11. Tests 1, 2, 3, 4 and 8.

**Item C: migration, cut-over and rollback.** The authority marker, release,
and keeping the stores that stay in `sessions_dir`.

12. Authority guards at boot, including the interrupted-migration guard.
13. `scripts/migrate_sessions_to_postgres.py` with resume (same fingerprint
    or empty table only), two-way verify, in-place export, and release that
    empties `session_records` with the authority row.
14. PostgreSQL backup and restore integrations; `SESSION_BACKUP.md` and the
    session backup threat model.
15. Actor erasure for `session_records`.
16. Tests 10 and 11; `backend/DEVELOPMENT.md` and release notes.
