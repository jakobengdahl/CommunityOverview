# Sessions and templates in PostgreSQL, part 3: migration, cut-over and rollback

**Status:** Design (target state). Nothing here is implemented yet.
**Date:** 2026-12-01
**Scope:** Open-source core only.
**Part of:** [Sessions and templates in the graph's PostgreSQL database](session-template-postgres-store.md)
(part 1: overview, schema and write rules). This document specifies part 3,
which part 1 summarizes in its "Part 3 design" section. Where that summary
differs, this document holds; [Settled findings](#settled-findings) lists
every difference.
**Builds on:** part 2a,
[locking, connections and joined transactions](session-template-postgres-store-locking.md),
and part 2b,
[unit-of-work commit and failure semantics](session-template-postgres-store-unit-of-work.md).
Their binding, setup statements, lock order and owner exits apply here
unchanged except for the one setup statement this part adds
([Fence 2](#fence-2-the-authority-read-in-every-session-transaction)).
Also [SESSION_BACKUP.md](../SESSION_BACKUP.md),
[PERSISTENCE_BACKENDS.md](../PERSISTENCE_BACKENDS.md) and
[CAPACITY.md](../CAPACITY.md).

Line references are to `main` at the commit that added this document. Paths
without a directory are under `backend/core/`, except `server.py`,
`config.py` and `persistence.py`, which are under `backend/api_host/`, and
`session_backup.py` and `session_restore.py`, which are under
`backend/service/`.

## What part 3 decides

Parts 1 and 2 make a PostgreSQL session and template store correct while it
is the store. Part 3 decides how a deployment gets there and back, without
losing a record in either store:

1. the `SESSION_BACKEND` setting and the server wiring
   ([Configuration and wiring](#configuration-and-wiring));
2. which store is authoritative for a scope, recorded where both a file
   instance and a PostgreSQL instance will see it
   ([Authority](#authority-per-scope));
3. how a running instance that was missed is kept from writing to the store
   that is no longer authoritative
   ([Multi-instance safety](#multi-instance-safety-during-cut-over));
4. the boot guards ([Boot guards](#boot-guards));
5. the migration: idempotent, resumable, verified both ways, and unable to
   bring back a record deleted at the source
   ([Migration](#migration-file-to-postgresql));
6. abort and release back to the file stores, per scope, with or without
   writes since cut-over ([Abort](#abort-an-uncut-migration),
   [Release](#release-postgresql-back-to-files));
7. what stays in `sessions_dir` in both modes: the shape library, user
   preferences and the conversation taint registry
   ([Stores that stay in `sessions_dir`](#stores-that-stay-in-sessions_dir));
8. backup and restore integrations and when to take a backup around each
   step ([Backup and restore](#backup-and-restore),
   [Runbook](#runbook));
9. actor erasure ([Actor erasure](#actor-erasure)).

## Settled findings

The combined spec's review left the first four open for part 3. The rest
came from checking the draft against the code.

| # | Finding | Settlement |
|---|---|---|
| P1 | Authority marker per scope | One `authority` row per scope in `session_store_state`, keyed by `scope_key` (part 1), plus a marker file in the scope's session directories. The row decides; the file fences file instances that never ask the database ([Authority](#authority-per-scope)). |
| P2 | Release per scope | Release deletes only the scope's `session_records` rows and its `migration` and `authority` rows, in one transaction holding the scope's session and template advisory keys; other scopes in the schema are not read ([Release](#release-postgresql-back-to-files)). |
| P3 | Re-migration that removes records deleted in file mode | Release and abort always leave the scope with no rows; a migration copies only into an empty scope or resumes a run over byte-identical sources; verify fails on a row without a source file. No path merges old rows into a new migration ([Why a deleted record cannot come back](#why-a-deleted-record-cannot-come-back)). |
| P4 | Keeping the shape library and the other `sessions_dir` stores | `sessions_dir` is never repointed. Migration reads, and export writes, only top-level `<id>.json` files and `templates/<id>.json`; `shape-library/`, `user-preferences/` and `conversation-taint/` stay where they are, file-backed, in both modes ([Stores that stay](#stores-that-stay-in-sessions_dir)). |
| P5 | The draft relied on "every instance stopped" alone | Three mechanisms: a presence lock that refuses the scripts while an instance of the scope runs, and two fences that make a missed instance fail its session work instead of writing to the store that lost authority ([Multi-instance safety](#multi-instance-safety-during-cut-over)). |
| P6 | Byte identity of `doc` with the file | `doc` holds the file's bytes verbatim (decoded as strict UTF-8), not a re-encoding; the fingerprint and both verify directions compare those bytes. For a file the backend wrote, that equals part 1's encoder output (`session_store.py:591`). |
| P7 | The draft's `--replace-conflicting` | Dropped, as part 1 already did. A conflicting row stops the run; `--abort` and a fresh run are the only way past it. |
| P8 | Restore "publish is the commit" | `restore_backup` enters and leaves both backends' `transaction()` before `restore_sessions.py` calls `publish()` (`session_restore.py:373-402`, `scripts/restore_sessions.py:58-66`). The integration therefore holds an outer `transaction()` across the call, so those contexts join it, and `publish()` commits ([Restore](#restore-into-postgresql)). |
| P9 | Retained session files keep actor ids after cut-over | Erasure scrubs the retained files as well as the rows ([Actor erasure](#actor-erasure)). |
| P10 | A fresh-install claim left `sessions_dir` unfenced, and a PostgreSQL boot ignored session files it had never migrated | The claim writes the marker; a PostgreSQL boot with an `authority` row refuses a directory holding session or template files and no marker ([Boot guards](#boot-guards)). |
| P11 | Part 1's `server.py` references are stale | The wiring moved: session store `server.py:551-556`, template store `:560-564`, profile collision `:565-570`, shape library `:573-580`, user preferences `:673`, taint registry `:686`. |

## Current state the design relies on

- **Session files.** `FileSessionPersistenceBackend` (`session_store.py:497`)
  keeps one `<id>.json` per record in its directory. A session file is
  `json.dumps(session, indent=2, ensure_ascii=False)` (`:591`), written to a
  temp file `session_*.json`, fsynced, renamed, then the directory fsynced
  (`:587-621`); the constructor removes leftover temp files (`:505-512`).
  Records are the files whose stem is a valid id (`SESSION_ID_RE`, `:80`)
  and that exist (`_session_files`, `:488-494`); `list_meta` skips files it
  cannot parse (`:636-659`). `transaction()` takes the backend's `RLock`
  and an exclusive lock on `<directory>/.sessions.lock` (`:536-554`), and
  `load`, `save` and `delete` each enter it (`:572`, `:584`, `:625`).
- **Template files.** The server builds the template store on a second
  file backend over `<sessions_dir>/templates` (`server.py:560-564`). A
  live record is `{"id", "document"}`, a deletion a tombstone
  `{"id", "deleted": true, "revision"}` (`template_store.py:304-337`). So a
  template deleted in file mode is a file, not an absence.
- **`sessions_dir`** is `SESSIONS_DIR`, else `sessions` beside the graph
  file (`config.py:56`, `:307-319`). Besides the two backends, the server
  puts three stores under it: the shape library in `shape-library/`
  (`server.py:573-580`; `library.json` under `library.lock`,
  `shape_library.py:56-86`), user preferences in `user-preferences/`
  (`server.py:673`) and the conversation taint registry in
  `conversation-taint/` (`server.py:686`;
  `backend/ui/conversation_state.py:50-51`). Nothing else reads
  `sessions_dir`.
- **Boot order.** The graph storage is built first (`server.py:218`). A
  PostgreSQL graph backend declares `change_notification`
  (`postgres_backend.py:1099`), so `GraphStorage` starts listening in its
  constructor, before the load (`storage.py:596-604`). The listener runs
  on its own autocommit connection outside the pool, for the life of the
  instance (`postgres_backend.py:186-197`, `:2975-2985`). A failure to
  connect or `LISTEN` before the first success is a boot error; after it,
  the loop retries with backoff (`:2986-3005`). The session wiring comes
  later (`server.py:551`).
- **Config validation.** `build_session_settings` (`persistence.py:73`)
  and `build_persistence_backend` (`:135`) refuse inconsistent settings
  with `PersistenceConfigurationError` (`:37`), naming the variables; an
  empty `GRAPH_POSTGRES_SCOPE` is refused (`:161-167`).
- **Schema creation.** `_ensure_schema` creates what the catalog lacks
  under `pg_advisory_xact_lock(MIGRATION_LOCK_KEY)`
  (`postgres_backend.py:100`, `:471-490`), and a role that may not create a
  table gets an error naming what to provision (`:678-696`).
- **Backup and restore.** `create_backup` (`session_backup.py:81`) needs a
  `write_modes.backup_snapshot()` (`:96-101`), holds the session backend's
  `transaction()` while it collects (`:147-200`) and checks every record
  twice. `restore_backup` (`session_restore.py:97`) refuses a non-empty
  target and writes everything inside both backends' `transaction()`
  (`:373-402`). The supplied integrations are offline file snapshots
  (`scripts/session_backup_file_snapshot.py:53`,
  `scripts/session_restore_file_snapshot.py:53`); "No PostgreSQL integration
  is supplied" (`docs/SESSION_BACKUP.md:48`).
- **Actor erasure** runs offline over named stores, preflighting every store
  before any is opened, with exit 2 when nothing was touched and exit 1 once
  a store may have changed (`backend/service/actor_erasure.py:71-200`). The
  session entry opens `--sessions-dir` with `FileSessionPersistenceBackend`
  (`:136-141`) and scrubs `activity_log` (`session_store.py:2166-2206`).
  Its PostgreSQL entry, `--postgres-schema`, covers merge records only, with
  the DSN and scope from the environment (`actor_erasure.py:157-187`).

## Configuration and wiring

| Setting | Values | Default |
|---|---|---|
| `SESSION_BACKEND` | `file`, `postgres` | `file` |

- `AppConfig` gains `session_backend` from `SESSION_BACKEND`, and
  `build_session_settings` validates it beside the staged-session settings:
  trimmed and lower-cased as they are, empty meaning `file`, any other value
  a `PersistenceConfigurationError` naming the two allowed ones.
  `postgres` with a `GRAPH_BACKEND` other than `postgres` is refused there,
  naming both settings. `postgres` reuses the graph's DSN, schema, scope and
  pool; there is no separate DSN.
- `SESSION_BACKEND=postgres` switches on part 2a's pool default (5) and
  minimum (2).
- Wiring, in `server.py` after the graph storage is built: run the
  [boot guards](#boot-guards) before any session backend is constructed
  (the file backend's constructor already takes its lock, `:505-512`); then
  build either the two file backends, as today (`:551-564`), or the two
  PostgreSQL backends over the graph storage's persistence backend, sharing
  one binding (part 2a). The profile-template collision check
  (`server.py:565-570`, and `TemplateStore`'s own,
  `template_store.py:259-271`) then reads whichever backends were built.
  The shape library receives the selected session backend
  (`server.py:573-580`) and keeps its directory.
- The startup log names the session backend, the authority row's `origin`
  (below) and whether `cross_store_transactions` is active.

Every instance of a scope must run the same `SESSION_BACKEND`. The boot
guards refuse a mismatch at the next boot of the instance that differs; a
mixed boot race is caught by the fences below, not prevented, because a
`postgres` boot checks the session files and writes the marker under the
directories' own lock ([Boot guards](#boot-guards)).

## Authority per scope

### The `authority` row

`session_store_state` (part 1) holds, per `scope_key`, at most one row with
key `authority`:

```json
{"store": "postgres", "origin": "migration" | "fresh" | "restore",
 "fingerprint": "<hex>" | null, "records": <int>, "at": "<ISO-8601 UTC>"}
```

Its presence means PostgreSQL is authoritative for the scope's sessions and
templates; its absence means the files are. There is no `"store": "file"`
value: release deletes the row. `fingerprint` is the
[source fingerprint](#the-source-fingerprint) the scope's rows equalled
when authority was taken: the migrated files', the empty set's for a fresh
claim, and `null` after a restore (no file source).

### The marker file

`<sessions_dir>/.session-authority` and
`<sessions_dir>/templates/.session-authority`, each holding
`{"store": "postgres", "scope_digest": "<hex>"}`, where `scope_digest` is
SHA-256 over `schema`, a NUL byte and `scope_key`, so the file names
neither. The name is not a record (no `.json` suffix, not a valid id), so
`list_ids`, `list_meta` and erasure's preflight ignore it. It is written
like a session file (temp file, fsync, rename, directory fsync) and removed
with a directory fsync.

The row decides authority; the marker exists for instances that never ask
the database: a file instance's session transactions (Fence 1) and a file
boot on a file graph. Every writer of the marker keeps one order: **the
marker is written before the `authority` row is inserted, and removed after
the row is deleted.** So at every instant the row exists, so does the
marker in the directory the transition used.

### The source fingerprint

SHA-256 over the sorted list of `(kind, id, sha256(bytes))`, one entry per
record: for files, each `<id>.json` the file backends enumerate, with
`kind` `session` or `template` by directory; for rows, each
`session_records` row of the scope, `bytes` being `doc` encoded as UTF-8.
Since `doc` holds the file's bytes (P6), a row set and a file set have the
same fingerprint exactly when they hold the same records with the same
content.

## Multi-instance safety during cut-over

Migration, abort, release and restore run with every instance of the scope
stopped, as the offline backup requires today. Three mechanisms make that
precondition checked rather than trusted, and make a missed instance fail
loudly instead of writing to the store that has lost authority.

### Presence lock

Every instance with a PostgreSQL graph takes, on its listening connection
right after `LISTEN`, the session-level
`pg_try_advisory_lock_shared(PRESENCE_LOCK_KEY, hashtext(schema || ':' ||
scope_key))`. `PRESENCE_LOCK_KEY` is a new int4 constant beside
`SAVE_LOCK_KEY` (`postgres_backend.py:210`). Not granted is handled as a
failed `LISTEN` (`:2986-3005`): a boot error on the first connect, naming
a running migration or release; a retry with backoff on a reconnect. The
lock is held for the connection's life and released by the server when it
ends, so a crashed instance never leaves it held. Instances of both
session backends take it: the migration must exclude file instances too.

Every script in this part that changes the scope (migration, `--abort`,
release and the restore integration) takes the exclusive
`pg_try_advisory_lock(PRESENCE_LOCK_KEY, ...)` on its own connection first
and exits 2, having touched nothing, when it is not granted: an instance of
the scope is running. It holds the lock until it exits. A hash collision
between two scopes can only refuse a script while the other scope runs.
The [PostgreSQL snapshot backup](#backup-from-postgresql) is the
exception: it only reads, from one snapshot, and is meant to run with the
instances live, so it takes no exclusive presence lock; its graph view's
listener takes the shared one, as an instance's does, so it cannot run
during a migration or release.

The presence lock does not cover an instance whose listening connection
was down when the script took the lock, nor a build that predates this
part. The fences cover both.

### Fence 1: the marker in every file transaction

`FileSessionPersistenceBackend.transaction()`, after it takes
`.sessions.lock` (`session_store.py:549-550`), checks for
`.session-authority` in its directory and, if present, releases the lock
and raises `SessionStoreFenced`, an `OSError` subclass defined in
`session_store.py` (so the file path imports nothing from the PostgreSQL
module). REST callers already answer `OSError` with `storage_error` (part
1, [Conditional writes](session-template-postgres-store.md#conditional-writes)).
Every load, save and delete enters `transaction()`. `list_ids` and
`list_meta` do not (`session_store.py:629-659`), so they make the same
check first. The check costs one `stat`.

That alone would still let a fenced instance serve what it holds in
memory: `SessionStore.get` returns a cached session without reading the
backend (`session_store.py:1071-1074`), and `SessionStore.list_meta` answers
from its meta cache and its cached sessions (`:1089-1103`). So both
persistence backends gain `fenced()`: the file backend's checks the marker;
either backend's is true for the rest of its life once it has raised
`SessionStoreFenced`, which for the PostgreSQL backend makes it a flag read
with no round trip. Every `SessionStore` entry that can answer from
`_sessions` or `_meta_cache` calls `fenced()` first and, when true, clears
both caches and raises `SessionStoreFenced`. Templates are never cached
(part 1), so `TemplateStore` needs nothing beyond the backend checks. A
file instance sharing the directory therefore reads and writes no session
or template once the marker exists.

The migration writes the marker while it holds `.sessions.lock` of both
directories, which it holds from preflight to cut-over, so a file
transaction either ran before preflight (its write is in the fingerprint)
or starts after the marker exists (refused). The operator scripts open
fenced directories with a constructor flag, `fenced_ok=True`, that skips
the check; the server never passes it.

### Fence 2: the authority read in every session transaction

Part 2a's setup for a PostgreSQL session or template transaction is `BEGIN`
with `READ COMMITTED`, `_bind_scope`, then the advisory keys (part 2a,
[Store lock and lazy checkout](session-template-postgres-store-locking.md#store-lock-and-lazy-checkout)).
Part 3 adds one statement after the keys: `SELECT 1 FROM
session_store_state WHERE scope_key = %s AND key = 'authority'`. No row
raises `SessionStoreFenced` and the owner rolls back. Release deletes that
row in a transaction that holds the same session key, so every instance
transaction either committed before the release (and the release saw its
write) or starts after it and is refused. The statement comes after the
setup statements, so part 2a's check that `SET TRANSACTION` and
`set_config` are the first two statements still holds. The one caller that
must write before *A* exists, the [restore integration](#restore-into-postgresql),
builds its backends with this read off (`fenced_ok=True`, as for Fence 1).

A fenced instance answers every session request with `storage_error` until
it is restarted, when the boot guards tell the operator what to do.

## Boot guards

Evaluated per scope at boot, after the graph storage is built (so the
presence lock is held) and before any session backend is constructed.
*Tables* means the catalog shows `session_records` and
`session_store_state`; a `SESSION_BACKEND=file` boot only reads the
catalog and never creates them (part 1). *A*, *M*, *R* are the scope's
`authority` row, `migration` row and any `session_records` row. *F* means
`sessions_dir` holds a session file or `templates/` a template file (the
enumeration of `_session_files`). *K* means either marker exists.

| `SESSION_BACKEND` | State | Boot |
|---|---|---|
| `file` | *K* | refuse, naming `--release-authority` (no database read needed, so this also covers a file graph) |
| `file` | tables, *A* | refuse, naming `--release-authority` |
| `file` | tables, no *A*, *M* or *R* | refuse, naming a re-run of the migration or `--abort` |
| `file` | otherwise | boot on files |
| `postgres` | *A*, *F* without *K* | refuse: the files were never migrated into this scope |
| `postgres` | *A*, otherwise | write *K* if absent, boot on tables |
| `postgres` | no *A*, and *F*, *M* or *R* | refuse, naming the migration script (and `--abort` for *M* or *R*) |
| `postgres` | no *A*, none of those | claim: write *K*, then insert *A* with `origin: "fresh"` and the empty set's fingerprint, `ON CONFLICT DO NOTHING` under the session key, so instances booting together agree; boot on tables |

A `postgres` boot evaluates *F* and *K*, and writes *K* when a row above
says so, while holding both directories' `.sessions.lock`, taken as
`transaction()` takes it (no backend is constructed yet). It releases them
only after *K* exists, before it inserts *A*. A file instance of the same
directories, whose presence lock is shared, either committed its session
file before the check, so *F* holds and the boot is refused, or starts its
transaction after *K* exists and is fenced (Fence 1). No file can land
between the check and the marker, where the claim's empty fingerprint
would orphan it and a later `--export-in-place` would delete it.

A marker without a row, with nothing else in the scope (a release that
committed and stopped before removing the marker), boots `postgres` as a
fresh claim and is refused on `file` until `--release-authority` or
`--abort` removes it. Profile templates are configuration and are never
migrated; the collision check reads the selected backends (above).

## Migration: file to PostgreSQL

`scripts/migrate_sessions_to_postgres.py`. It reads `GRAPH_POSTGRES_DSN`,
`GRAPH_POSTGRES_SCHEMA` and `GRAPH_POSTGRES_SCOPE` from the environment,
never argv (as erasure does, `actor_erasure.py:158-161`), and
`sessions_dir` from `--sessions-dir`, else `AppConfig.resolve_sessions_dir()`.
Exit 0: done or nothing to do; 2: refused, nothing changed; 1: failed after a
write, re-run to resume. Every statement runs after `_bind_scope` and with
part 1's predicate *S*, so it reads and writes only the scope's rows.

0. **Locks.** Take the presence lock exclusively (above). Create the tables
   and sequence through the guarded DDL (part 1); a role without CREATE
   stops here, naming them. Open both directories with
   `FileSessionPersistenceBackend(..., fenced_ok=True)` and enter both
   `transaction()`s, held until step 5 commits.
1. **Preflight.** Enumerate *F* as the file backends do. For every file:
   strict UTF-8; `json.loads` (whose strict mode rejects raw control
   characters, so `doc` never holds a NUL that PostgreSQL `text` would
   refuse); the record's `id` equals the file stem; a session passes
   `Session.from_dict` and its `meta()`; a template record is a tombstone
   or passes `validate_template` with `template_id` equal to the stem, the
   checks `create_backup` applies (`session_backup.py:191-205`). No id is
   both a session and a template. Compute the fingerprint. Then the
   database, inside one transaction holding the scope's session and template
   keys:
   - *A* with `origin: "migration"` and this fingerprint: already migrated;
     write *K* if absent, exit 0.
   - any other *A*: exit 2.
   - *M* with another fingerprint: the source changed since an
     interrupted run; exit 2, naming `--abort`.
   - *R* without *M*: exit 2, naming `--abort`.
   - otherwise: proceed (empty scope, or a resume over identical files).
2. **Copy.** In sorted `(kind, id)` order, batches of 100, one transaction
   per batch holding both keys: `INSERT ... VALUES (..., nextval(...), ...)
   ON CONFLICT (scope_key, record_id) DO NOTHING RETURNING record_id`, with
   `meta` computed by the backend's own `save` helper; for ids not returned,
   `SELECT kind, doc` and compare. Equal is a resumed row; anything else is
   a conflict: the script lists the ids, writes nothing more and exits 1.
   Each batch upserts *M* `{"fingerprint", "done", "total"}`.
3. **Verify both ways**, in the final transaction holding both keys: re-read
   every file from disk and every row of the scope. The `(kind, id)` sets
   are equal, each `doc` equals its file's text, each `meta` equals the one
   computed from it, and both fingerprints equal the preflight one. Any
   difference exits 1 without cutting over.
4. **Fence.** Write both markers (Fence 1).
5. **Cut over.** In the same transaction as step 3, insert *A*
   `{"store": "postgres", "origin": "migration", "fingerprint", "records"}`
   and commit. Release the file locks and the presence lock.

The files are never modified or deleted. They stay as the source of a
[release without writes](#release-postgresql-back-to-files) and are fenced
by the markers.

**Resume.** Any interruption leaves *M* (and from step 4 the markers), so
both boots are refused, and a re-run over the same files resumes: step 1
accepts the matching *M*, step 2 skips equal rows, steps 3-5 run again.
`--abort` is the way out when the files must change first.

### Why a deleted record cannot come back

- Release and abort end with no row in the scope, so the next migration
  starts from an empty scope (P2, P3).
- A run only adds to rows whose *M* records the same fingerprint, so the
  file set has not changed since those rows were copied; a session file
  deleted in between changes the fingerprint and the run is refused.
- Step 3 fails on a row whose file is missing, whatever left it there.
- A template deleted in file mode is a tombstone file and migrates as a
  tombstone row, so its id stays unusable as it is in file mode.

## Abort an uncut migration

`--abort`, under the presence lock. Tables absent: change no row, create
nothing, remove a marker if one exists, exit 0. *A* present: exit 2,
naming `--release-authority`. Otherwise, in one transaction holding both
keys, delete the scope's rows and *M*; commit; then remove both markers
under the directories' locks. The rows were never served, so the files
are current and nothing is exported.

## Release: PostgreSQL back to files

Under the presence lock and both directories' `transaction()`
(`fenced_ok=True`). With no *A*: remove any marker and exit 0 if the scope
has no rows and no *M* (an interrupted release); otherwise exit 2, naming
`--abort`. With *A*, everything below runs in one transaction holding the
scope's session and template keys, and both forms end the same way: delete
every `session_records` row of the scope, *M* and *A*; commit; remove both
markers. Afterwards the scope has no rows (P2, P3) and Fence 2 refuses any
instance still running on tables.

**`--release-authority` (no writes since cut-over).** Compute the rows'
fingerprint and, from disk, the files'. Release only if both equal *A*'s
`fingerprint`: the rows hold exactly the files' content, so the unchanged
files are current. Otherwise exit 2, naming `--export-in-place`. After a
restore (`fingerprint: null`) this form always refuses.

**`--export-in-place --release-authority` (after writes).** For each row,
write `doc` to `<sessions_dir>/<id>.json` (kind `session`) or
`<sessions_dir>/templates/<id>.json` (kind `template`, tombstones
included), only where the file's bytes differ, through the file backend's
atomic write (`session_store.py:587-621`). Remove each `<id>.json` in
`<sessions_dir>` with no row of kind `session` and that id, and each in
`templates/` with no row of kind `template` and that id. Sessions and
templates share the row key `(scope_key, record_id)`, so after a session is
deleted in PostgreSQL mode a template may take its id; matching on
`(kind, id)` removes the retained session file, which matching on the id
alone would keep, failing the two-way verify on every run. Verify both ways as in migration
step 3, then release. Interrupted anywhere before the commit, *A* and the
markers remain, so a file boot is refused, a PostgreSQL boot still serves
the unchanged rows, and a re-run writes only the files that still differ.

Release never repoints `sessions_dir` and never touches anything but those
files and the markers.

## Stores that stay in `sessions_dir`

The shape library (`shape-library/`), user preferences (`user-preferences/`)
and the conversation taint registry (`conversation-taint/`) are file-backed
in both modes and are not migrated (part 1's non-goals). Migration reads
and export writes only the two directories' top-level `<id>.json` files and
the markers, so these subdirectories, `.sessions.lock` and anything else
there are left byte-identical, and `sessions_dir` keeps its meaning in both
directions.

The shape library stays consistent with the sessions across both
transitions: sessions hold their library references in their own
documents, copied byte for byte each way, and `library.json` is
authoritative in both modes. A library commit that touched a session while
PostgreSQL was authoritative changed that row, so release needs the export,
which brings the session file up to the same library revision.

With `SESSION_BACKEND=postgres`, sessions and templates no longer need a
shared `sessions_dir` across instances, but these three stores still do:
CAPACITY.md's criterion 2 (`docs/CAPACITY.md:395-411`) keeps its condition
for them, and part 2a's `library.lock` is shared through that directory.

## Backup and restore

### Backup from PostgreSQL

`scripts/session_backup_postgres_snapshot.py` implements `open_backup(hook)`
for `scripts/backup_sessions.py`. It refuses unless the scope has *A*.

- It opens one `REPEATABLE READ READ ONLY` transaction, binds the scope and
  installs it as the thread's binding (part 2a), a new opener kind that sets
  that level instead of `READ COMMITTED`. Read-only session and template
  backends serve `load`, `list_ids` and `list_meta` from it; their `save`
  and `delete` raise; their `transaction()` takes no advisory key and
  conforms because the snapshot cannot change under it. A `WriteModes`
  over the graph backend reaches its layer reads (`staged_status`,
  `load_layer`, `holds_staged_sessions`) through the binding as joined
  calls, in savepoints, which a read-only transaction allows.
  `backup_snapshot()` yields those modes.
- That meets `backup_snapshot()`'s requirement (`session_backup.py:96-101`)
  with writers running: a PostgreSQL merge is one transaction
  (`docs/SESSION_OVERLAY_CONTRACT.md:912`), and a session, template and
  layer change made in one unit (part 2) is seen whole or not at all.
- The graph used to authorize references is loaded live, outside the
  snapshot; the artifact holds no graph data (`docs/SESSION_BACKUP.md:58`).
  A reference made inaccessible after the snapshot is refused fail-closed,
  and the operator retries.
- `create_backup` is unchanged: format version 2, the deduplicated asset
  table and per-asset SHA-256. `doc` holds the file backend's bytes, so the
  embedded data URLs are the ones a file backup would see. Unmerged staged
  changes are still refused.

### Restore into PostgreSQL

`scripts/session_restore_postgres.py` implements `open_restore(hook,
output)`. Its target is the scope named by the `GRAPH_POSTGRES_*`
variables; `restore_sessions.py` accepts a missing `--output` for an
integration that sets `RESTORE_TARGET_FROM_ENV = True`.

- It takes the presence lock exclusively and refuses unless the scope has
  no rows, no *M* and no *A*. It builds the graph view for reference checks
  over the target schema with the presence lock switched off for its own
  listener (a backend flag only the scripts pass), since it holds the
  exclusive lock itself.
- It opens an outer session `transaction()` and yields; `restore_backup`'s
  own `transaction()` contexts and `modes.record_staged` join it (part 2a).
  `publish()` inserts *A* (`origin: "restore"`, `fingerprint: null`) and
  commits; leaving without `publish()` rolls back, so a refused restore
  leaves the scope as it was (P8).
- It writes no marker: it does not know the instances' `sessions_dir`, so
  it is the one exception to the marker-first order. A file boot is still
  refused by *A*, a PostgreSQL boot over a directory holding session files
  and no marker is refused (boot guards) until the operator moves those
  files away, and the first PostgreSQL boot over an empty directory writes
  the marker.
- Restore the paired graph first (a database-level restore of the schema,
  or the graph's own restore), so the reference checks see it.

### Database-level backup

Graph and sessions share one schema, so a database-level dump of it, taken
in one snapshot, captures both consistently. The logical backup stays the
portable, authorization-checked export. `SESSION_BACKUP.md` says which to
use for what, and the session backup threat model
(`docs/governance/threat-models/session-backup-restore.md:34-50`) gains a
boundary beside boundary 2: a live PostgreSQL snapshot into backup, with
the role used, its read-only transaction and the scope binding.

## Actor erasure

- `--postgres-schema` also covers the scope's session rows when the
  session tables exist: in one transaction holding the session key, for each
  row of kind `session`, scrub `activity_log` with `replace_attribution`
  as `SessionStore.erase_actor` does (`session_store.py:2180-2191`) and
  write it with part 1's conditional `UPDATE`. Templates are not scrubbed,
  as they are not today.
- A `--sessions-dir` that holds markers is opened with `fenced_ok=True` and
  scrubbed as today, so the retained pre-migration files lose the actor id
  too (P9). That changes their bytes, so a later release needs the export;
  the rows changed anyway.
- Erasure keeps its precondition that writers are stopped and its exit
  codes; preflight checks the session tables' privileges before anything
  is opened.

## Runbook

Migration:

1. Deploy a build containing part 3 to every instance of the scope, still on
   `SESSION_BACKEND=file`. Older builds take no presence lock and check no
   fence.
2. Stop every instance of the scope.
3. Back up: the offline file backup (`docs/SESSION_BACKUP.md`) and a
   database-level backup of the graph schema.
4. Run `scripts/migrate_sessions_to_postgres.py`; re-run until exit 0.
5. Set `SESSION_BACKEND=postgres` on every instance and start them.
6. Back up again with the PostgreSQL snapshot integration and check it
   restores into an empty scratch scope.

Rollback, at any time later:

1. Back up with the PostgreSQL snapshot integration, and the schema.
2. Stop every instance of the scope.
3. Run `--release-authority`; if it names `--export-in-place`, run
   `--export-in-place --release-authority`.
4. Set `SESSION_BACKEND=file` and start the instances.
5. Take an offline file backup.

An interrupted migration that should not be completed: `--abort`, then
start on `SESSION_BACKEND=file`.

## Test plan

These replace part 1's tests 15-19 and keep their numbers; part 2b numbers
its tests from 20. Two tests are added after part 2b's, as 23 and 24.
PostgreSQL tests use the per-test schema convention and skip without a DSN.
Each names what it falsifies.

15. **Migration resumes and verifies.** A run killed after the first batch,
    re-run, leaves rows whose `doc` equals each file's bytes (including a
    session with `\u0000` and non-ASCII text, and a template tombstone) and
    the same *M*. A run after a session file is deleted in between is
    refused with exit 2 and changes no row. A row altered between runs stops
    the copy with its id listed. A row added without a file fails verify
    and no *A* is written. A second run after cut-over exits 0 and changes
    no row.
16. **Per scope.** Migrating, aborting and releasing scope A leave scope B's
    and the unscoped instance's rows, *M* and *A* byte-identical.
17. **Release and re-migration.**
    - With no writes, `--release-authority` empties the scope's rows, *M*
      and *A*, removes the markers and changes no other file; a file boot
      succeeds.
    - After a session is updated, one deleted and one created through
      PostgreSQL, `--release-authority` exits 2 and changes nothing;
      `--export-in-place --release-authority` leaves the directories equal
      to the rows (the deleted session's file gone), keeps `shape-library`,
      `user-preferences`, `conversation-taint` and `.sessions.lock`
      byte-identical, and a file boot serves the rows' sessions and
      templates with the same shape library. With a template then created
      in PostgreSQL mode under the deleted session's id, the export removes
      the session file, writes the template file and verifies. Killed after its first file
      write, a file boot is refused and a re-run completes.
    - Then deleting a session file and deleting a template in file mode,
      and migrating again, leaves no row for the session and a tombstone
      row for the template.
    - A run killed after its first batch refuses a file boot; `--abort`
      empties the scope's rows and *M*, leaves every file byte-identical,
      and a file boot succeeds. `--abort` after cut-over exits 2 and changes
      no row.
18. **Boot guards.** Each row of the guard table refuses or boots as listed.
    A `SESSION_BACKEND=file` boot on a PostgreSQL graph without the session
    tables succeeds and creates neither; the migration creates them before
    its preflight; `--abort` there creates nothing. Two instances claiming a
    fresh scope at once both boot and one *A* exists. `SESSION_BACKEND=postgres`
    with a file graph, and an unknown value, are boot errors naming the
    settings.
19. **Backup and restore.** A snapshot backup taken while a unit commits a
    session and a template change, with a barrier between the integration's
    session read and its template read, holds both new versions or both
    old ones; it restores into an empty scope with every session, template,
    tombstone and asset hash equal and *A* `origin: "restore"`. A restore
    into a scope with rows, *M* or *A* is refused; a restore that fails
    validation leaves no row and no *A*.
23. **Presence and fences.**
    - With an instance of the scope running (either backend), migration,
      `--abort`, release and restore exit 2 and change nothing; with an
      instance of another scope running, they proceed. The snapshot backup
      succeeds with an instance of the scope running.
    - An instance started while a script holds the presence lock fails to
      boot.
    - A file instance whose listener is down while the migration runs,
      sharing the directory, has its next session save, `get` of a session
      it cached before the migration, and session list after the migration
      refused with `storage_error`, and no file written.
    - A file instance that saves a session while a `postgres` instance
      makes a fresh claim, with a barrier between the claim's *F* check and
      its marker write, either has its file seen (the claim refused) or its
      save fenced; no session file exists beside an *A* with the empty
      fingerprint.
    - A PostgreSQL instance missed by a release has its next session read
      and save refused with `storage_error`, and after that a `get` of a
      cached session too, and no row is written; the statement log still
      shows `SET TRANSACTION` and `set_config` only as the first two
      statements.
24. **Erasure.** With the scope migrated, erasure scrubs the actor in every
    session row and in the retained files; after it, `--release-authority`
    names the export.

## Build tasks

These replace part 1's tasks 10-13 and keep their numbers; part 2b numbers
its tasks from 14.

10. `SESSION_BACKEND` in `AppConfig` and `build_session_settings`, the pool
    default and minimum switch, the presence lock on the listening
    connection with the scripts' opt-out, `SessionStoreFenced` and both
    fences, the boot guards and the fresh claim, server wiring and the
    startup log.
11. `scripts/migrate_sessions_to_postgres.py`: preflight, resumable copy,
    two-way verify, markers and cut-over; `--abort`, `--release-authority`
    and `--export-in-place`; the `fenced_ok` flag.
12. `scripts/session_backup_postgres_snapshot.py` with the read-only opener,
    `scripts/session_restore_postgres.py` and the `restore_sessions.py`
    target change; the erasure entry for session rows and fenced
    directories.
13. Tests 15-19, 23 and 24. Docs: `PERSISTENCE_BACKENDS.md` (setting,
    migration, release, grants), `SESSION_BACKUP.md` and the threat model,
    `CAPACITY.md` criterion 2, and the operator steps in
    `docs/MIGRATION_NOTES.md`.

## Open questions for the owner

1. **Default.** Should `SESSION_BACKEND=postgres` become the default for
   PostgreSQL-graph deployments in a later release, or stay opt-in?
2. **Offline window.** Migration and release need every instance of the
   scope stopped. Is that acceptable, or is a live mode needed (copy with
   writers running, then a short fenced cut-over)?
3. **Retained files.** After cut-over the pre-migration files stay, fenced,
   as the source of a release without writes. They are a stale copy of user
   data. Keep them until release, or add a `--prune-retained` step (after
   which only the export can release)?
4. **Shape library.** Should the shape library, and with it user
   preferences and the taint registry, follow sessions into PostgreSQL in a
   later part, so a PostgreSQL deployment no longer needs a shared
   `sessions_dir`?
5. **Builds without the presence lock.** The runbook requires every
   instance to run a part-3 build before migrating; older builds are not
   detected. Accept that as a documented precondition, or have the script
   also refuse while any connection is listening on the graph's channel
   (visible in `pg_stat_activity` only to a role with
   `pg_read_all_stats`)?
6. **Template attribution.** Erasure does not scrub templates' `created_by`
   in either mode today. Keep parity in this part, or add it here?
