# Sessions and templates in the graph's PostgreSQL database

**Status:** Design (target state). Nothing here is implemented yet.
**Date:** 2026-11-30
**Scope:** Open-source core only.
**Decision:** Owner decision 2026-11-30, option 1: when the graph uses
PostgreSQL, sessions and templates move into the same database, so that a
copy-mode template insertion writes its graph and session changes in one
transaction.
**This document:** the overview and **part 1, schema and write rules**. Parts 2
and 3 are specified and reviewed separately (see [Later parts](#later-parts)).
**Builds on:** [PERSISTENCE_BACKENDS.md](../PERSISTENCE_BACKENDS.md) (graph
backends, the layer store, scopes),
[SESSION_OVERLAY_CONTRACT.md](../SESSION_OVERLAY_CONTRACT.md) (staged sessions),
[TEMPLATES_CONTRACT.md](../TEMPLATES_CONTRACT.md) (template insertion),
[MULTI_USER_SESSIONS_DESIGN.md](../MULTI_USER_SESSIONS_DESIGN.md) §4 and the
persistence contract obligations.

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
3. A file-backed graph keeps file-backed sessions and templates.
4. No change to the session document shape, the template document shape, the
   REST or MCP surface, or the backup artifact format.

Non-goals: moving the graph history sidecar, the shape library
(`<sessions_dir>/shape-library`, `backend/api_host/server.py:555-562`), user
preferences or the conversation taint registry; a cross-instance session
event bus (`docs/MULTI_USER_SESSIONS_DESIGN.md:347`).

The work is delivered in three parts, each with its own spec, PR and review:

1. **Schema and write rules** (this document): tables and keys, the
   statements each protocol method issues, the conditional writes, the
   remembered `row_version`, `SessionWriteConflict` and `SessionIdTaken`.
2. **Locking, connections and joined transactions.**
3. **Migration, cut-over and rollback.**

Part 1 ships the tables and the two backend classes, tested directly against
PostgreSQL. The `SESSION_BACKEND` setting and the server wiring land with
part 3, so no deployment selects the new backend before its locking (part 2)
and its cut-over guards (part 3) exist.

## Current state

### Session store

- `SessionPersistenceBackend` (`backend/core/session_store.py:383-405`):
  `load`, `save`, `delete`, `list_meta`, `list_ids` and `transaction()`, an
  exclusive lock, reentrant within one thread.
- `FileSessionPersistenceBackend` (`session_store.py:497`) writes one file per
  session as `json.dumps(session, indent=2, ensure_ascii=False)` (`:591`);
  `list_meta` returns `Session.from_dict(data).meta()` per file (`:653`).
  `Session.meta()` carries `id`, `name`, `description`, `created_at`,
  `updated_at`, `seq`, `write_mode` and `write_mode_source` (`:341-351`).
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
  `{"id", "deleted": true, "revision"}` through `save`.
- Session and template ids share one namespace: templates authorize as
  sessions by id. `save_template` draws a template id that no session,
  template or staged-session record holds, under the session store lock and
  both backend transactions (`backend/service/templates.py:614-631`).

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

## Part 1 design: schema and write rules

### Tables

Created in the graph's schema by the graph backend's boot migration, behind
its catalog guard (`_create_missing`, `postgres_backend.py:445`) and migration
advisory lock, and only when the session backend is selected:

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
schema and scope. It implements the protocol unchanged.

Every method runs in a transaction that holds the kind's exclusive lock for
the instance's scope: `pg_advisory_xact_lock(SESSION_LOCK_KEY,
hashtext(schema || ':' || COALESCE(scope, '') || ':' || kind))`. A method
called inside an open `transaction()` joins it; otherwise it runs as its own
transaction and commits on return. A hash collision between two scopes only
makes them wait for each other. How that transaction obtains and shares its
connection, and its place in the lock order, is part 2.

| Method | Statement (all with *S* and `kind = %s`) |
|---|---|
| `load(id)` | `SELECT doc, row_version WHERE record_id = %s` |
| `save(doc)`, version remembered | `UPDATE SET doc, meta, row_version = nextval(...), updated_at = now() WHERE record_id = %s AND row_version = %s RETURNING row_version` |
| `save(doc)`, none remembered | `INSERT (record_id, kind, doc, meta, row_version, scope_id) VALUES (..., nextval(...), %s) ON CONFLICT (scope_key, record_id) DO NOTHING RETURNING row_version` |
| `delete(id)`, version remembered | `DELETE WHERE record_id = %s AND row_version = %s` |
| `delete(id)`, none remembered | `SELECT 1 WHERE record_id = %s`; no row: no-op, as the file backend |
| `list_ids()` / `list_meta()` | one `SELECT record_id` / `SELECT meta` |

An upsert is never used, so a stale instance cannot resurrect a record
another instance deleted.

### Conditional writes

- An `UPDATE` or `DELETE` that affects no row raises `SessionWriteConflict`:
  the row changed or was deleted since this instance last saw it.
- `delete(id)` with no remembered version and a row present also raises
  `SessionWriteConflict`: this instance would delete a version it never saw.
- An `INSERT` that affects no row raises `SessionIdTaken` (below).

Both exceptions subclass a common `SessionStoreError(OSError)`, and any
`psycopg.Error` from a protocol method is re-raised as `SessionStoreError`.
So every caller that answers a failed file save answers these the same way,
with no new error code: the REST routes catch `OSError` and return
`storage_error` (for example `rest_api.py:1879-1880`, `staging.py:1259-1260`;
HTTP 503 per `rest_api.py:738`).

### Remembered `row_version`

Each backend keeps a map from record id to the `row_version` this instance
last saw **committed**:

1. **Pending until commit.** A `load` or `save` records its version in the
   current transaction's pending map. Commit promotes the pending entries; a
   rollback discards them, so the remembered version stays the one the
   unchanged row still carries and the next save is never checked against a
   version that did not commit. A successful `delete` removes the entry on
   commit. When the outcome of `COMMIT` is unknown (the connection was lost
   during it), the pending entries are discarded and every session the
   transaction wrote is evicted (below), so the next `get()` reloads the row
   and its version together.
2. **A load never advances a remembered version.** A `load` records a version
   only for an id with no entry. `SessionStore` caches the document the first
   load returned, and a later load of a cached id (`erase_actor` loads every
   id, cached or not) returns the newer row; if they advanced the entry, the cached, older document
   would then pass the check and overwrite a peer's write. A stale entry
   fails safe: the next save conflicts and evicts.
3. **Saves advance it.** A successful `save` records the version its
   statement returned.
4. **Templates keep versions only inside a transaction.** The template
   backend has no cache; `TemplateStore.save` and `delete` load and write in
   one `transaction()`. Its remembered map is cleared when the outermost
   transaction ends, so each template write is checked against the version
   loaded in the same transaction.

### Eviction on conflict

`SessionStore` catches `SessionWriteConflict` from a session save or delete
and, before re-raising, *evicts* the session under `SessionStore._lock`:

- it drops the cached `Session`, its op ring (`_sessions`, `_rings`) and the
  backend's remembered version, and clears the meta cache, so the next `get()`
  reloads the row and starts an empty ring. The caller's own in-memory
  rollback (`_apply_op_sync`, `session_manager.py:3261-3270`) then restores
  fields on the detached object, and `restore_ring` finds no ring and does
  nothing (`session_store.py:2124-2140`);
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

**A detached object is never saved.** Eviction leaves callers holding the old
`Session` object, and after a reload the remembered version is the new row's,
so a save of the old object would pass the check. Therefore `persist(session)`
and `rename` raise `SessionWriteConflict` without a statement when
`self._sessions.get(session.id) is not session`, and `persist_snapshot` gains
a `source` argument, the session the snapshot was taken from, checked the same
way; `apply_ops` passes it.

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

`INSERT ... ON CONFLICT DO NOTHING` does not abort the transaction, and the
policy admits every row the instance writes (it carries the instance's own
scope), so the transaction and anything joined to it stay usable after a
`SessionIdTaken`.

## Part 1 tests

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
   `SessionWriteConflict`.
6. **Loads do not advance.** With a session cached at one version, B saves a
   newer one and A runs `erase_actor`; A's next persist of its cached
   document raises `SessionWriteConflict` and B's write stays in the row.
7. **Eviction.** Through `SessionManager`, an op whose save conflicts is
   answered `storage_error`, subscribers receive a `resync`, the next `get()`
   returns the row's state, and `ops_since(id, 3)` on a session A held at
   seq 5 after B wrote seqs 6-8 returns `None`, never `[4, 5]`. A `persist`
   or `persist_snapshot` of the evicted object raises and issues no statement.
8. **Id taken.** With `id_reserved` stubbed to pass, a session insert over a
   template's id raises `SessionRetired` and evicts nothing; an explicit-id
   create over a session another instance created returns
   `(existing, False)`; a generated id that hits the key fails the create
   without a second id being tried. The transaction is still usable after
   each.

## Later parts

Specified outside this document and delivered as their own PRs, in order:

- **Part 2: locking, connections and joined transactions.** How
  `transaction()` binds a connection; one lock order and pool sizing; the
  unit of work in which joined calls skip `SET TRANSACTION`; layer writes and
  the compensating `retire()` on session-creation paths; when graph, staged
  and op broadcasts happen; cache freshness over `pg_notify`; the
  never-silent compensating path for file-backed sessions.
- **Part 3: migration, cut-over and rollback.** The per-scope authority
  marker and boot guards; the migration script; release per scope; a
  re-migration that drops records deleted in file mode; keeping the shape
  library and other `sessions_dir` stores; the `SESSION_BACKEND` setting;
  PostgreSQL backup, restore and actor erasure.

## Open question for the owner

For several instances, is the conditional write plus eviction enough for
phase 1, or should the spec require sticky routing per session explicitly?
