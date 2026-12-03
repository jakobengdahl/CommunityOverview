# Sessions and templates in PostgreSQL, part 3a: migration, authority and cut-over

**Status:** Implemented: `SESSION_BACKEND`, `backend/core/session_authority.py`
and `scripts/migrate_sessions_to_postgres.py`. Fence 1, Fence 2, `fenced()` and `fenced_ok` are not built (owner decision 2026-12-01: offline cut-over; part 3b, open question 1).
**Date:** 2026-12-01
**Scope:** Open-source core only.
**Part of:** [Sessions and templates in the graph's PostgreSQL database](session-template-postgres-store.md)
(part 1: overview, schema and write rules). Part 1's "Part 3 design" section
summarizes part 3 as a whole; this document specifies part 3a. Where the
summary differs, this document holds, and
[Differences from part 1](#differences-from-part-1) lists every difference.
[Later parts](#later-parts) lists what part 3 still has to specify.
**Builds on:** part 2a, *locking, connections and joined transactions*
(`session-template-postgres-store-locking.md`), and part 2b, *unit-of-work
commit and failure semantics* (`session-template-postgres-store-unit-of-work.md`).
Their binding, setup statements, lock order and owner exits apply here
unchanged except for the one statement [Fence 2](#fence-2-the-authority-read-in-every-postgresql-session-transaction)
adds after the setup statements. Also [SESSION_BACKUP.md](../SESSION_BACKUP.md)
and [PERSISTENCE_BACKENDS.md](../PERSISTENCE_BACKENDS.md).

Line references are to `main` at the commit that added this document. Paths
without a directory are under `backend/core/`, except `server.py` and
`config.py`, which are under `backend/api_host/`, and `session_backup.py`,
`session_restore.py`, `actor_erasure.py` and `templates.py`, which are under
`backend/service/`.

## What part 3a decides

How a scope's sessions and templates move between the file stores and the
PostgreSQL tables, in either direction, without losing a record or bringing
back a deleted one:

1. which store is authoritative for a scope, recorded where a file instance
   and a PostgreSQL instance both see it
   ([Authority per scope](#authority-per-scope));
2. the replica model and the `migration` row that records the last point
   both stores were equal ([Replicas and the sync point](#replicas-and-the-sync-point));
3. how a running instance that was missed by the cut-over is kept from
   writing to the store that is no longer authoritative
   ([Multi-instance safety](#multi-instance-safety-during-cut-over)), and the
   boot guards ([Boot guards](#boot-guards));
4. the migration, files to rows: idempotent, resumable, verified both ways,
   and removing rows whose record was deleted at the source
   ([Migration](#migration-files-to-rows));
5. the export, rows to files, which is the per-scope release back to the
   file stores ([Export](#export-and-release-rows-to-files));
6. what stays in `sessions_dir` in both directions: the shape library, user
   preferences and the conversation taint registry
   ([Stores that stay in `sessions_dir`](#stores-that-stay-in-sessions_dir));
7. which backup to take before and after each step, and how a backup is
   restored ([Backup and restore](#backup-and-restore), [Runbook](#runbook)).

**Offline cut-over.** Migration and export run with every instance of the
scope stopped, the precondition the offline session backup already has
(`docs/SESSION_BACKUP.md`). The operator meets it; the fences make an
instance that was missed fail its session work instead of writing to the
store that lost authority, and the boot guards refuse an instance that
would serve the wrong store.

## Differences from part 1

| # | Part 1 | Part 3a |
|---|---|---|
| D1 | Source fingerprint over sorted `(id, sha256(file bytes))` (part 1, "Migration from file-backed stores", step 1) | Over sorted `[kind, id, sha256]` ([The source fingerprint](#the-source-fingerprint)). Sessions and templates share the row key, so after a session is deleted a template may take its id; without `kind` a session and a template with the same id and bytes would fingerprint alike. |
| D2 | A migration copies only into an empty scope or resumes over identical files; `ON CONFLICT DO NOTHING`, a differing row stops the run | The migration may run over rows that equal the last sync point *B*, deleting rows whose `(kind, id)` has no file and overwriting rows whose file changed; a re-migration after an export needs that. Rows that differ from *B* refuse the run. |
| D3 | `--release-authority` deletes the scope's rows; `--export-in-place --release-authority` writes them to files first | One `--export`: it writes the rows to the files where they differ (none when nothing was written since the cut-over), then releases authority. The rows stay as the unserved replica. |
| D4 | `--abort` deletes the rows of an uncut migration | Dropped. Authority stays with the files during a migration, so an interrupted one is left as it is and the files are served; the next migration resumes. A run that stops after writing the markers removes them, or its re-run does ([Resume](#resume)). |
| D5 | File boot refuses with no `authority` row and any `migration` row | File boot refuses on a marker, an `authority` row, or a `migration` row in `to_files`; without those it boots on `synced` and `to_rows` ([Boot guards](#boot-guards)). |
| D6 | No live protection | Marker files and two fences ([Multi-instance safety](#multi-instance-safety-during-cut-over)). |
| D7 | PostgreSQL backup and restore integrations and the erasure entry (part 1 task 12) | Moved to a later part; part 3a uses an offline copy of `sessions_dir` and a database-level dump ([Backup and restore](#backup-and-restore)). |
| D8 | `doc` byte-equal to the file | Unchanged, made explicit: `doc` holds the file's bytes decoded as strict UTF-8, never a re-encoding; export writes `doc` as bytes ([Export](#export-and-release-rows-to-files)). |
| D9 | `server.py:534-552` for the wiring | The wiring has moved: session store `server.py:551-556`, template store `:560-564`, profile collision `:565-570`, shape library `:573-580`. |

## Current state the design relies on

- **Session files.** `FileSessionPersistenceBackend` (`session_store.py:497`)
  keeps one `<id>.json` per record in its directory. A session file is
  `json.dumps(session, indent=2, ensure_ascii=False)` (`:591`) written by
  `_replace_locked` to a temp file `session_*.json` opened in text mode
  without `newline=""` (`:606`), so on Windows (`:614`) each `\n` is written
  as `\r\n`; then fsynced and renamed, and the directory fsynced, restoring
  the previous file if that fsync fails (`:587-599`). The constructor removes
  leftover temp files under the lock (`:505-512`). `delete` unlinks without a
  directory fsync (`:623-627`). Records are the files whose stem is a valid
  id (`SESSION_ID_RE`, `:80`) and that exist (`_session_files`, `:488-494`).
  `transaction()` takes the backend's `RLock` and an exclusive lock on
  `<directory>/.sessions.lock` (`:536-554`); `list_ids` and `list_meta` do
  not enter it (`:629-659`).
- **Session cache.** `SessionStore.get` answers a cached session without
  reading the backend (`session_store.py:1068`), and `list_meta` answers from
  its meta cache (`:1094`).
- **Template files.** The server builds the template store on a second file
  backend over `<sessions_dir>/templates` (`server.py:560-564`). A live
  record is `{"id", "document"}`, a deletion a tombstone
  `{"id", "deleted": true, "revision"}` (`template_store.py:304-337`). So a
  template deleted in file mode is a file, not an absence.
- **Ids across the two kinds.** Session creation refuses an id a template
  holds (`id_reserved`, `session_store.py:937`, `:953`, `:1007`, wired at
  `session_manager.py:836`), and a new template id must name no live or
  retired session (`templates.py:623-628`). So no id is ever a live session
  and a template at once; a template may take the id of a deleted session
  that staging has not retired.
- **`sessions_dir`** is `SESSIONS_DIR` (`config.py:57`), else `sessions`
  beside the graph file (`:307-319`). Besides the two backends, the server
  puts three stores under it: the shape library in `shape-library/`
  (`server.py:573-580`; `library.json` under `library.lock`,
  `shape_library.py:56-86`), user preferences in `user-preferences/`
  (`server.py:673`) and the conversation taint registry in
  `conversation-taint/` (`server.py:686`;
  `backend/ui/conversation_state.py:50-51`).
- **Schema creation.** `_ensure_schema` creates what the catalog lacks under
  `pg_advisory_xact_lock(MIGRATION_LOCK_KEY)` (`postgres_backend.py:100`,
  `:471-490`), and a role that may not create a table gets an error naming
  what to provision (`:678-696`).
- **Backup and restore.** `create_backup` (`session_backup.py:81`) reads
  every record and authorizes it (`:103-143`), then re-checks the list and
  each record while holding the session backend's `transaction()`
  (`:147-200`). `restore_backup` (`session_restore.py:97`) refuses a
  non-empty target (`:373-402`). The supplied integrations are offline file
  snapshots (`scripts/session_backup_file_snapshot.py:53`,
  `scripts/session_restore_file_snapshot.py:53`). The backup integration
  requires a JSON graph file and refuses without one
  (`scripts/session_backup_file_snapshot.py:62-70`), and no PostgreSQL
  integration is supplied (`docs/SESSION_BACKUP.md:43-48`). Since
  `SESSION_BACKEND=postgres` requires a PostgreSQL graph (part 1), no
  supplied integration serves a scope this document covers.
- **Erasure** reads the DSN only from the environment, never argv, since
  argv is visible to other local users (`actor_erasure.py:158-161`).

## Authority per scope

### The `authority` row

`session_store_state` (part 1) holds, per `scope_key`, at most one row with
key `authority`, as part 1 defines it:

```json
{"store": "postgres", "origin": "migration" | "fresh", "fingerprint": "<hex>", "at": "<ISO-8601 UTC>"}
```

Present: PostgreSQL is authoritative for the scope's sessions and
templates. Absent, or the tables absent: the files are. The migration
inserts it in its last transaction; the export deletes it in its first.
Each runs under the scope's session and template advisory keys (part 2a),
after `_bind_scope` and with part 1's predicate *S*, so it reads and writes
only that scope's rows: authority is taken and released per scope, and the
other scopes in the schema are not read.

### The marker files

`<sessions_dir>/.session-authority` and
`<sessions_dir>/templates/.session-authority`, each
`{"store": "postgres", "scope_digest": "<hex>"}` with `scope_digest` the
SHA-256 of schema, a NUL byte and `scope_key`, so the file names neither.
The name has no `.json` suffix and is not a valid id, so the record
enumeration, `list_ids` and erasure's preflight ignore it. A marker is
written like a session file (temp file, fsync, rename, directory fsync) and
removed with a directory fsync.

The row decides; the markers exist for what never asks the database: a file
instance's transactions (Fence 1) and a file boot on a file graph. Every
writer keeps one order: **the markers are written before the row is
inserted, and removed after the row is deleted**, so whenever the row
exists, so do both markers.

## Replicas and the sync point

Once a scope has been migrated, it has two replicas of its sessions and
templates: the files and the scope's `session_records` rows. The
authoritative one is served; the other is left as it was. The scripts copy
the authoritative replica onto the other, and check that the other has not
changed since the two were last equal.

### The source fingerprint

SHA-256 over the canonical JSON (`json.dumps(..., separators=(",", ":"))`)
of the sorted list of `[kind, id, sha256_hex(bytes)]`, one entry per record:
for files, each record `_session_files` enumerates, `kind` `session` in
`sessions_dir` and `template` in `templates/`; for rows, each
`session_records` row of the scope, `bytes` being `doc` encoded as UTF-8.
The empty set's fingerprint is written *E*. Since `doc` holds the file's
bytes (D8), a row set and a file set have the same fingerprint exactly when
they hold the same `(kind, id)` records with the same bytes. Below, *F* is
the files' fingerprint and *R* the rows'.

### The `migration` row

`session_store_state` holds, per `scope_key`, at most one row with key
`migration`:

```json
{"state": "synced", "fingerprint": "<hex>", "records": <int>, "at": "<ISO-8601 UTC>"}
{"state": "to_rows" | "to_files", "base": "<hex>", "target": "<hex>",
 "done": <int>, "total": <int>, "at": "<ISO-8601 UTC>"}
```

`synced` records the sync point *B*: both replicas held exactly the records
with fingerprint *B* when the last run finished. A missing row, or missing
tables, means *B* = *E*. `to_rows` and `to_files` mark a run in progress,
carrying the *B* it started from as `base`.

A run starts only while the replica it overwrites still equals *B*. With
the fences, the unserved replica cannot be written by an instance; *B*
catches what the fences do not see, such as a dump or directory copy
restored into it.

## Multi-instance safety during cut-over

### Fence 1: the marker in every file transaction

`FileSessionPersistenceBackend.transaction()`, after it takes
`.sessions.lock` (`session_store.py:549-550`), checks for
`.session-authority` in its directory and, if present, releases the lock
and raises `SessionStoreFenced`, an `OSError` subclass in `session_store.py`
(REST callers already answer `OSError` with `storage_error`). `list_ids`
and `list_meta` make the same check first. The check is one `stat`.

Both persistence backends gain `fenced()`: true while the marker exists for
the file backend, and for either backend for the rest of its life once it
has raised `SessionStoreFenced`. Every `SessionStore` entry that can answer
from its caches calls `fenced()` first and, when true, clears them and
raises. Templates are not cached (part 1). A fenced instance answers every
session and template request with `storage_error` until it is restarted,
when the boot guards tell the operator what to do.

The scripts open the directories with a constructor flag, `fenced_ok=True`,
that skips the check; the server never passes it.

### Fence 2: the authority read in every PostgreSQL session transaction

After part 2a's setup statements and advisory keys, every PostgreSQL
session or template transaction runs `SELECT 1 FROM session_store_state
WHERE scope_key = %s AND key = 'authority' FOR KEY SHARE`. No row raises
`SessionStoreFenced` and the owner rolls back. The export deletes the row
in its decision transaction before it reads the rows, and `DELETE` waits for
every transaction holding the row `FOR KEY SHARE`. So every instance write
either committed before the export read the rows, and is in *R*, or starts
after the delete committed and is refused. Coming after the setup
statements, the read keeps part 2a's check that `SET TRANSACTION` and
`set_config` are the first two statements.

### What this gives each direction

- **Migration.** Authority stays with the files until the last transaction,
  so a PostgreSQL instance writes no row during the run (Fence 2), and the
  script holds both directories' `.sessions.lock` from setup to exit, so a
  file instance waits, then finds the markers and is fenced (Fence 1), or,
  after a run that ended without a cut-over, finds none and serves the
  files, which stayed authoritative. The rows therefore change only through the script, which is what makes a
  resume over part-way rows safe ([Resume](#resume)).
- **Export.** Its first transaction deletes the row (Fence 2 from then on);
  the markers stay until the files are written and verified, so a file
  instance is fenced throughout (Fence 1).

Nothing here detects an instance that never writes. The fences make an
instance that was missed fail loudly rather than lose writes; a presence
check that refuses the scripts while an instance runs is a later part.

## Boot guards

Evaluated per scope in `server.py` before any session backend is
constructed, with `SESSION_BACKEND` as part 1 defines it. *Tables* means the
catalog shows `session_records` and `session_store_state`; a file boot only
reads the catalog and never creates them (part 1). *A* is the scope's
`authority` row, *M* its `migration` row, *Rows* any of its
`session_records` rows. *Files* means either directory holds a record;
*K* means either marker exists.

| `SESSION_BACKEND` | State | Boot |
|---|---|---|
| `file` | tables, *A* | refuse, naming `--export` |
| `file` | tables, *M* is `to_files` | refuse, naming `--export` |
| `file` | tables, *K*, *M* is `synced` | refuse, naming `--export`: a release stopped after its verify, and a re-run removes the markers (or, after a directory restore, refuses naming the backups) |
| `file` | *K* | refuse, naming the migration script: a cut-over stopped before *A* committed, and a re-run finishes it or removes the markers. On a file graph, which reads no database, it names both scripts; each refuses the other's interrupted run, naming it |
| `file` | otherwise (including *M* `synced` or `to_rows`) | boot on files |
| `postgres` | *A*, *Files* without *K* | refuse: files were written outside the cut-over |
| `postgres` | *A*, otherwise | boot on rows |
| `postgres` | no *A*, and *Files*, *Rows* or *M* | refuse, naming `--export` when *M* is `to_files`, or `synced` with *K*; otherwise the migration script |
| `postgres` | no *A*, none of those | fresh claim: write *K*, then insert *A* with `origin: "fresh"` and *E* and a `synced` row with *E*, `ON CONFLICT DO NOTHING` under the session key, so instances booting together agree; boot on rows |

A `postgres` boot evaluates *Files* and *K* and writes *K* while holding
both directories' `.sessions.lock`, taken as `transaction()` takes it, so no
file can land between the check and the markers.

## Migration: files to rows

`scripts/migrate_sessions_to_postgres.py`. It reads `GRAPH_POSTGRES_DSN`,
`GRAPH_POSTGRES_SCHEMA` and `GRAPH_POSTGRES_SCOPE` from the environment,
the DSN never from argv (as erasure, `actor_erasure.py:158-161`), and
`sessions_dir` from `--sessions-dir`, else
`AppConfig.resolve_sessions_dir()`. Exit 0: done or nothing to do; 2:
refused, nothing changed; 1: failed after a write, re-run to resume. Every
statement runs after `_bind_scope` and with part 1's predicate *S*, and
every transaction holds the scope's session and template advisory keys
(part 2a).

0. **Setup.** Create the tables and sequence through the guarded DDL (part
   1); a role without CREATE stops here, naming them. Open both directories
   with `FileSessionPersistenceBackend(..., fenced_ok=True)` and enter both
   `transaction()`s, held until the script exits.
1. **Preflight the files.** Enumerate them as `_session_files` does. For
   every file: strict UTF-8; `json.loads` (whose strict mode rejects raw
   control characters, so `doc` never holds a NUL that PostgreSQL `text`
   would refuse); the record's `id` equals the file stem; a session passes
   `Session.from_dict` and its `meta()`; a template record is a tombstone or
   passes `validate_template` with `template_id` equal to the stem, the
   checks `create_backup` applies (`session_backup.py:191-205`). No id is
   both a session and a template, which the code never produces (see
   [Current state](#current-state-the-design-relies-on)) and the shared row
   key cannot hold. Any failure exits 2, listing the files. Compute *F*.
2. **Decide**, in one transaction reading *A*, the `migration` row and *R*,
   the first rule that matches:
   - `to_files`: an export was interrupted; exit 2, naming `--export`.
   - *A* present: the rows are served. *R* = *F*: exit 0 (already cut
     over). Otherwise exit 2, naming `--export`.
   - `synced` and a marker exists: the markers outlived a release, since a
     migration writes them only after `to_rows` ([Export](#export-and-release-rows-to-files)).
     *R* = *F*: an export stopped after its verify committed; exit 2,
     naming `--export`, which removes them. Otherwise the directory was
     restored from a copy taken while the rows were served; exit 2, naming
     the backups ([Backup and restore](#backup-and-restore)).
   - `to_rows`: resume; set `target` to *F*.
   - *R* = *B* or *R* = *F*: start; write `to_rows` with `base` *B* and
     `target` *F* (step 3 then has nothing to write when *R* = *F*).
   - otherwise the rows changed since the last sync without being served
     (a restored dump, say); exit 2, naming the backups.
3. **Sync.** Compute the plan from the files and the rows' `(kind, id,
   sha256(doc))`: a row whose `(kind, id)` has no file is deleted; a file
   with no row of its `(kind, id)`, or whose bytes differ from the row's
   `doc`, is written. Deletions run first, so a template that took a
   deleted session's id finds the key free. Then, in sorted `(kind, id)`
   order, `INSERT ... VALUES (..., nextval(...), ...) ON CONFLICT
   (scope_key, record_id) DO UPDATE SET doc, meta, row_version =
   nextval(...), updated_at = now()`, with `meta` computed by the backend's
   own `save` helper. Batches of 100, one transaction each, each updating
   `done` and `total`.
4. **Verify, record the sync point and cut over.** Write both markers, so
   they exist before *A* can commit (a `postgres` boot refuses *A* without
   *K*). Then, in one transaction: re-read every file from disk and every
   row of the scope; the `(kind, id)` sets are equal, each `doc` equals its
   file's bytes, each session's `meta` equals the one computed from its
   `doc`, and *R* = *F* = the step-1 *F*. Any difference rolls back and
   exits 1. Otherwise write `synced` with *F* and `records`, insert *A* with
   `origin: "migration"` and *F*, and commit.

**Leaving without a cut-over.** Every exit other than 0 after step 0, a
verify failure included, ends with one transaction reading *A* and the
`migration` row; with no *A* and `to_rows`, the script removes both
markers before it releases the directory locks, so the files stay
authoritative and a file boot succeeds. A marker is removed only while no
*A* exists, so an instance that boots on files never meets rows that were
served. Markers found with `synced` or `to_files` belong to an export and
are left for `--export`.

No record file is modified or deleted; in `sessions_dir` the script writes
and removes only the markers. If it cannot read *A* and the `migration`
row as it exits, it leaves the markers, and the re-run decides.

### Resume

An interruption before step 4 commits leaves `to_rows` (or no change) and
no *A*. If the script exited, it removed any markers; if it was killed
inside step 4, the markers remain and a file boot is refused, naming the
migration script. Either way a re-run resumes: step 2 keeps `base`, step 3
writes only what still differs, step 4 runs again, and a re-run that
cannot cut over removes the markers as it exits. Resume does not compare *R* with *B*,
since part-way rows differ from it; it does not need to, because without
*A* no instance can write a row (Fence 2), so every row differing from *B*
was written by the script from a file. If the files changed in between (an
instance served them meanwhile, as the boot guards allow), the re-run syncs
to the new files and nothing served is lost: the files were the served
replica the whole time. An interrupted migration may also be left as it
is once no marker remains; the files stay authoritative.

### Why a deleted record cannot come back

- Step 3 deletes every row whose `(kind, id)` has no file, so a session file
  deleted in file mode since the last sync loses its row; step 4 refuses to
  cut over while any such row remains, whatever left it there.
- A template deleted in file mode is a tombstone file and syncs as a
  tombstone row, so its id stays unusable, as it is in file mode.
- A session deleted in file mode whose id a template then took leaves a
  `(session, id)` row with no session file: it is deleted before the
  `(template, id)` row is written under the same key.
- Rows are never merged with files of unknown age: a run starts only over
  rows equal to *B*, a state the files also held, or already equal to the
  files, and only the script writes rows until it cuts over.

## Export and release: rows to files

`scripts/migrate_sessions_to_postgres.py --export`, with the same
environment, exit codes, binding and keys. This is the per-scope release
back to the file stores. With the tables absent it creates nothing and
decides as below with no *A*, no `migration` row and *R* = *E*: exit 0 when
there are no files, else exit 2 naming the migration, exactly as for empty
tables.

0. **Setup.** Open both directories with `fenced_ok=True` and enter both
   `transaction()`s, held until the script exits. Enumerate the files and
   compute *F*; no file content is validated, since the files are the
   replica being replaced.
1. **Decide**, in one transaction, the first rule that matches:
   - `to_rows`: a migration was interrupted; exit 2, naming the migration.
   - no *A* and no `to_files`: the files are served. *R* = *F*: remove any
     markers, exit 0. Otherwise, with a marker present, the directory was
     restored from a copy taken while the rows were served; exit 2, naming
     the backups ([Backup and restore](#backup-and-restore)). Otherwise
     exit 2, naming the migration.
   - `to_files`: resume; read *R* and set `target` to it.
   - *A* present: delete *A* (Fence 2), then read *R*. *F* = *B* or *F* =
     *R*: start; write `to_files` with `base` *B* and `target` *R* (step 2
     then has nothing to write when *F* = *R*). Otherwise the files changed
     while the rows were served; roll back and exit 2, naming the backups.
2. **Write.** For each row, write `doc` to `<sessions_dir>/<id>.json` (kind
   `session`) or `<sessions_dir>/templates/<id>.json` (kind `template`,
   tombstones included) where the file is missing or its bytes differ.
   The write goes through a new `FileSessionPersistenceBackend.save_text(id,
   text)` that runs `_save_locked`'s sequence (`session_store.py:587-599`)
   but writes `text.encode("utf-8")` to a temp file opened in binary mode,
   so a file holds exactly `doc`'s bytes on every platform; `_replace_locked`
   itself stays a text-mode write. Then remove each `<id>.json` in
   `sessions_dir` with no row of kind `session` and that id, and each in
   `templates/` with no row of kind `template` and that id (D1), each
   removal followed by a directory fsync, which `delete` alone does not do
   (`:623-627`).
3. **Verify and record the sync point**, in one transaction: as migration
   step 4, with *R* = *F* = the step-1 *R*, then write `synced` with *R*
   and commit. Then remove both markers.

The rows are never modified or deleted; after an export both replicas hold
the same records and the scope keeps its rows. Releasing a scope never
reads or writes another scope's rows.

**Resume.** Every run that deletes *A* writes `to_files` in the same
transaction, so an interruption after step 1 leaves `to_files` and the
markers; a file boot and a migration are refused, naming `--export`, and a
re-run writes and removes only what still differs, then verifies. An
interruption after step 3 commits leaves `synced`, no *A* and the markers;
a file boot and a migration are refused, naming `--export` (a migration
never leaves markers beside `synced` without *A*), and a re-run takes the
"no *A*" rule, finds *R* = *F* and removes them. No interruption of an
export leaves a state from which a migration cuts back over.

## Stores that stay in `sessions_dir`

The shape library (`shape-library/`), user preferences (`user-preferences/`)
and the conversation taint registry (`conversation-taint/`) are file-backed
in both modes and are not migrated (part 1's non-goals). Both scripts read
and write only the two directories' top-level `<id>.json` files and the
markers, so these subdirectories, `.sessions.lock` and anything else there
are left byte-identical, and `sessions_dir` keeps its meaning in both
directions.

The shape library stays consistent with the sessions across both
directions: sessions hold their library references in their own documents,
copied byte for byte each way, and `library.json` is authoritative in both
modes. A library commit that touched a session while the rows were served
changed that row, and the export brings the session file to the same
library revision.

## Backup and restore

The logical session backup (`scripts/backup_sessions.py`) cannot run here:
its only integration needs a JSON graph file (see
[Current state](#current-state-the-design-relies-on)). Once the markers
exist, an integration that opened the directories as that one does
(`FileSessionPersistenceBackend(...).list_ids()`,
`scripts/session_backup_file_snapshot.py:110-114`) would also be refused by
Fence 1. Both replicas are therefore backed up offline, with every instance
of the scope stopped, by tools outside the application:

- **Files:** a filesystem-level copy of the whole `sessions_dir` (an
  archive or a volume snapshot), preserving permissions. It holds both
  directories, the markers and the stores that stay there
  ([Stores that stay in `sessions_dir`](#stores-that-stay-in-sessions_dir)),
  as one consistent state, since no instance and no script runs. It is
  user data under the same access rules as the directory itself.
- **Rows:** a database-level dump of the graph schema. Graph, session rows,
  the `authority` row and the `migration` row share the schema, so one dump
  in one snapshot captures them consistently.

The PostgreSQL backup and restore integrations for
`scripts/backup_sessions.py` and `scripts/restore_sessions.py` are a later
part; they read the served replica and open a fenced directory with
`fenced_ok=True`.

**Restoring.** A directory copy is restored as a whole into an emptied
`sessions_dir`, with every instance of the scope stopped, and brings back
the markers it was taken with. While the files are served (no *A*), a copy
taken while the files were served (no markers) is served as restored, and
its files reach the rows by the next migration: the rows are still at *B*,
so it syncs them to the restored set, deleting rows the copy does not hold.
A copy taken while the rows were served (before an export, say) holds the
markers and the unserved replica of that time, not served data: restored
after an export, a file boot, the migration and `--export` all refuse it,
naming the backups, and change nothing. It is restored only together with the dump taken in the
same step, which brings back *A* and the rows of that time; a later
`--export` then returns that point to files. To keep the current files
served instead, restore a copy taken after the export (release step 4).
While the rows are served, a copy taken before the migration has no
markers, so a `postgres` boot refuses, and an export refuses it as files
changed since *B*; the operator restores the dump instead, or exports
first. A dump is restored with the database's own tools; it brings back
*A* and the `migration` row with the rows, so the guards and the scripts
stay consistent with the rows it restores, and a file replica that has
moved on since is reported as changed.

## Runbook

Migration:

1. Stop every instance of the scope.
2. Back up both replicas: a copy of `sessions_dir`, and a dump of the
   graph schema.
3. Run `scripts/migrate_sessions_to_postgres.py`; re-run until exit 0. On
   exit 0, *A* and the markers exist.
4. Back up the schema again, then start the instances with
   `SESSION_BACKEND=postgres`.

Back to files (release), at any time later:

1. Stop every instance of the scope.
2. Back up both replicas: a dump of the schema, and a copy of
   `sessions_dir`, which holds the files the export will replace.
3. Run `--export`; re-run until exit 0. On exit 0, *A* and the markers are
   gone.
4. Copy `sessions_dir` again, then start the instances with
   `SESSION_BACKEND=file`.

An interrupted migration may be left as it is: the files are still
authoritative and current, and file instances may start. If a file boot
refuses naming the migration script, the run was killed while cutting over:
re-run it; it either cuts over (exit 0) or exits removing the markers,
after which file instances may start. An interrupted
export must be finished before any instance starts; the boot guards refuse
both backends, and the migration refuses, naming `--export`, until it is. A
refusal naming the backups means the replica a run would overwrite has
changed outside the scripts: restore the one to drop from its backup taken
in step 2, then run the script again. After a directory restore that
brought back markers, restore the dump taken in the same step with it
([Backup and restore](#backup-and-restore)).

## Test plan

These replace part 1's tests 15-18 and keep their numbers. Part 1's test 19
(the PostgreSQL backup round-trip) keeps its number and moves to a later
part with the integrations it tests; part 3a has no test 19, and part 2b
numbers its tests from 20. PostgreSQL tests use the per-test schema
convention and skip without a DSN. Each names what it falsifies.

15. **Migration resumes, verifies and cuts over.** A run killed after the
    first batch leaves no *A*, and a file boot then succeeds; a re-run
    leaves rows whose `doc` equals each file's bytes (including a session
    with `\u0000` and non-ASCII text, and a template tombstone), a `synced`
    row with *F*, *A* and both markers. A second run exits 0 and changes no
    row. A preflight failure (an id in both directories, an invalid
    session, a file that is not strict UTF-8) exits 2 and writes no row. A
    verify that finds a row differing from its file exits 1 with no *A* and
    no marker, and a file boot then succeeds; a run killed after writing
    the markers and before the verify commits leaves no *A*, a file boot is
    refused naming the migration script, and a re-run cuts over, or, with a
    row made to differ, exits 1 removing the markers.
16. **Per scope.** Migrating and exporting scope A leave scope B's and the
    unscoped instance's rows, `authority` and `migration` rows
    byte-identical.
17. **Re-migration and the sync point.** After a migration and an export,
    deleting a session file, deleting a template in file mode, and creating
    in file mode a template with the deleted session's id, a re-migration
    leaves no row for the deleted session, a tombstone row for the deleted
    template and a `template` row under the reused id, and verifies. With
    rows changed since the last sync outside the scripts, a migration exits
    2 and changes no row; with files changed while the rows were served, an
    export exits 2 and changes no file or row. A copy of `sessions_dir`
    taken before a migration, restored into an emptied directory after an
    export and file writes, migrates to rows equal to the copy. A copy
    taken while the rows were served, restored the same way, is refused by
    a file boot, the migration and `--export`, each changing nothing;
    restoring the dump taken with it, `--export` then completes and a file
    boot serves the copy's point.
18. **Export, fences and boot guards.** After a session is updated, one
    deleted, one created, and a template created under the deleted
    session's id through the PostgreSQL backends, `--export` leaves the
    directories byte-equal to the rows by `(kind, id)` (including a `doc`
    with `\r\n` in a string and on a platform whose text mode translates
    newlines), keeps `shape-library`, `user-preferences`,
    `conversation-taint` and `.sessions.lock` byte-identical, removes *A*
    and the markers, and a file boot then loads every record with the same
    shape library revision. Killed after its first file write, a file boot,
    a `postgres` boot and a migration are refused and a re-run completes.
    An export over files already equal to the rows (*F* = *R*), killed
    after its decision commits and again after its verify commits, leaves
    `to_files` and then `synced` with the markers; in both states a file
    boot and a `postgres` boot are refused naming `--export`, a migration
    exits 2 inserting no *A*, and a re-run of `--export` ends with no *A*
    and no marker.
    A PostgreSQL backend that was serving fails its next write with
    `SessionStoreFenced` once the export has deleted *A*, and that write is
    in no replica; a file backend opened before the migration fails its
    next write and `get` once the markers exist. Each boot-guard row
    refuses or boots as listed; with the tables absent, `--export` exits 0
    over an empty directory and 2 over one holding a record, creating
    nothing.

## Build tasks

These replace part 1's tasks 10, 11 and 13 and keep their numbers; part 1's
task 12 (PostgreSQL backup and restore integrations, erasure) moves to a
later part, and part 2b numbers its tasks from 14.

10. `SESSION_BACKEND` validation and server wiring as part 1 describes; the
    boot guards; the markers, `SessionStoreFenced`, `fenced()`, Fence 1 and
    Fence 2.
11. `scripts/migrate_sessions_to_postgres.py`: preflight, the decisions,
    the resumable sync, two-way verify, cut-over and `--export`;
    `FileSessionPersistenceBackend.save_text` and `fenced_ok`.
13. Tests 15-18. Docs: `PERSISTENCE_BACKENDS.md` (setting, migration,
    export, grants), `SESSION_BACKUP.md` (which backup around each step),
    and the operator steps in `docs/MIGRATION_NOTES.md`.

## Later parts

- **PostgreSQL backup and restore integrations** for
  `scripts/backup_sessions.py` and `scripts/restore_sessions.py`, and the
  session backup threat model's PostgreSQL entry.
- **Actor erasure** over the session rows and the unserved replica.
- **Presence check and live cut-over**, needed only if an offline cut-over
  is not acceptable (open question 2): refusing the scripts while an
  instance of the scope runs, and migrating or exporting with instances
  running.

## Open questions for the owner

1. **Default.** Should `SESSION_BACKEND=postgres` become the default for
   PostgreSQL-graph deployments in a later release, or stay opt-in?
2. **Offline window.** Migration and export need every instance of the scope
   stopped. Is that acceptable? If yes, the live cut-over part can be
   dropped.
3. **Retained replica.** After a migration the files stay, and after an
   export the rows stay, as the base for the next run in either direction.
   They are a stale copy of user data. Keep them, or add a prune step (after
   which the next run copies everything)?
4. **Shape library.** Should the shape library, and with it user preferences
   and the taint registry, follow sessions into PostgreSQL in a later part,
   so a PostgreSQL deployment no longer needs a shared `sessions_dir`?
