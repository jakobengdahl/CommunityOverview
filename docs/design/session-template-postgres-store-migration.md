# Sessions and templates in PostgreSQL, part 3a: migration and export

**Status:** Design (target state). Nothing here is implemented yet.
**Date:** 2026-12-01
**Scope:** Open-source core only.
**Part of:** [Sessions and templates in the graph's PostgreSQL database](session-template-postgres-store.md)
(part 1: overview, schema and write rules). Part 1's "Part 3 design" section
summarizes part 3 as a whole; this document specifies its first piece,
part 3a. Where the summary differs on what this part covers, this document
holds; [Settled findings](#settled-findings) lists every difference.
[Later parts](#later-parts) lists what part 3 still has to specify.
**Builds on:** part 2a,
[locking, connections and joined transactions](session-template-postgres-store-locking.md),
and part 2b,
[unit-of-work commit and failure semantics](session-template-postgres-store-unit-of-work.md).
Their binding, setup statements, lock order and owner exits apply here
unchanged. Also [SESSION_BACKUP.md](../SESSION_BACKUP.md) and
[PERSISTENCE_BACKENDS.md](../PERSISTENCE_BACKENDS.md).

Line references are to `main` at the commit that added this document. Paths
without a directory are under `backend/core/`, except `server.py` and
`config.py`, which are under `backend/api_host/`, and `session_backup.py` and
`session_restore.py`, which are under `backend/service/`.

## What part 3a decides

How a scope's sessions and templates are copied between the file stores and
the PostgreSQL tables, in either direction, without losing a record or
bringing back a deleted one:

1. the replica model and the `migration` row that records the last point
   both stores were equal ([Replicas and the sync point](#replicas-and-the-sync-point));
2. the migration, files to rows: idempotent, resumable, verified both ways,
   and removing rows whose record was deleted at the source, matched by
   `(kind, id)` ([Migration](#migration-files-to-rows));
3. the export, rows to files, with the same properties
   ([Export](#export-rows-to-files));
4. what stays in `sessions_dir` in both directions: the shape library, user
   preferences and the conversation taint registry
   ([Stores that stay in `sessions_dir`](#stores-that-stay-in-sessions_dir));
5. which backup to take before and after each step, and how a backup is
   restored ([Backup and restore](#backup-and-restore)).

**Offline cut-over.** Every step here runs with every instance of the scope
stopped, the precondition the offline backup already has
(`docs/SESSION_BACKUP.md`). Part 3a states the precondition and relies on
the operator to meet it; nothing in this part detects an instance that was
missed. Which store an instance serves from, and refusing a boot that would
serve the wrong one, are [later parts](#later-parts).

## Settled findings

| # | Finding | Settlement |
|---|---|---|
| A1 | Re-migration that removes records deleted in file mode | The migration makes the scope's rows equal the files, by `(kind, id)`: a row whose `(kind, id)` has no file is deleted. It does so only while the rows still equal the last sync point, so it never overwrites a write made through PostgreSQL ([Migration](#migration-files-to-rows)). |
| A2 | Part 1 copies only into an empty scope or resumes over identical files | Replaced by the sync point: the migration may run over rows that equal the last sync, which a re-migration after an export needs. Part 1's `--release-authority` and `--abort` are not part of 3a ([Later parts](#later-parts)). |
| A3 | Export removing files by id alone | Sessions and templates share the row key `(scope_key, record_id)`, so after a session is deleted in PostgreSQL mode a template may take its id. Export removes a file when no row of *that kind* has its id; matching on the id alone would keep the retained session file and fail verify on every run ([Export](#export-rows-to-files)). |
| A4 | Keeping the shape library and the other `sessions_dir` stores | `sessions_dir` is never repointed. Both scripts read and write only top-level `<id>.json` files and `templates/<id>.json` ([Stores that stay](#stores-that-stay-in-sessions_dir)). |
| A5 | Byte identity of `doc` with the file | `doc` holds the file's bytes verbatim, decoded as strict UTF-8, not a re-encoding; the fingerprint and both verify directions compare those bytes. For a file the backend wrote, that equals part 1's encoder output (`session_store.py:591`). |
| A6 | Part 1's `--replace-conflicting` | Dropped, as part 1 already did. A row that differs from its file is overwritten only when the sync point proves the file changed and the row did not; otherwise the run is refused. |
| A7 | Path references | `session_backup.py` and `session_restore.py` are under `backend/service/` (convention above). |

## Current state the design relies on

- **Session files.** `FileSessionPersistenceBackend` (`session_store.py:497`)
  keeps one `<id>.json` per record in its directory. A session file is
  `json.dumps(session, indent=2, ensure_ascii=False)` (`:591`), written to a
  temp file `session_*.json`, fsynced and renamed, then the directory
  fsynced, restoring the previous file if that fsync fails (`:587-621`); the
  constructor removes leftover temp files (`:505-512`). `delete` unlinks
  without a directory fsync (`:623-627`). Records are the files whose stem is
  a valid id (`SESSION_ID_RE`, `:80`) and that exist (`_session_files`,
  `:488-494`). `transaction()` takes the backend's `RLock` and an exclusive
  lock on `<directory>/.sessions.lock` (`:536-554`).
- **Template files.** The server builds the template store on a second file
  backend over `<sessions_dir>/templates` (`server.py:560-564`). A live
  record is `{"id", "document"}`, a deletion a tombstone
  `{"id", "deleted": true, "revision"}` (`template_store.py:304-337`). So a
  template deleted in file mode is a file, not an absence. The two
  directories are separate backends, so in file mode a template may take the
  id of a deleted session, or a session and a template may hold one id.
- **`sessions_dir`** is `SESSIONS_DIR`, else `sessions` beside the graph file
  (`config.py:56`, `:307-319`). Besides the two backends, the server puts
  three stores under it: the shape library in `shape-library/`
  (`server.py:573-580`; `library.json` under `library.lock`,
  `shape_library.py:56-86`), user preferences in `user-preferences/`
  (`server.py:673`) and the conversation taint registry in
  `conversation-taint/` (`server.py:686`;
  `backend/ui/conversation_state.py:50-51`).
- **Schema creation.** `_ensure_schema` creates what the catalog lacks under
  `pg_advisory_xact_lock(MIGRATION_LOCK_KEY)` (`postgres_backend.py:100`,
  `:471-490`), and a role that may not create a table gets an error naming
  what to provision (`:678-696`).
- **Backup and restore.** `create_backup` (`session_backup.py:81`) checks
  every record twice while holding the session backend's `transaction()`
  (`:147-200`). `restore_backup` (`session_restore.py:97`) refuses a
  non-empty target (`:373-402`). The supplied integrations are offline file
  snapshots (`scripts/session_backup_file_snapshot.py:53`,
  `scripts/session_restore_file_snapshot.py:53`).

## Replicas and the sync point

Once a scope has been migrated, it has two replicas of its sessions and
templates: the files and the scope's `session_records` rows. One of them is
served at a time (which one is the operator's choice in this part); the
other is left as it was. The scripts copy one replica onto the other, and
need to know which of the two has changed since they were last equal.

### The source fingerprint

SHA-256 over the canonical JSON (`json.dumps(..., separators=(",", ":"))`)
of the sorted list of `[kind, id, sha256_hex(bytes)]`, one entry per record:
for files, each record `_session_files` enumerates, `kind` `session` in
`sessions_dir` and `template` in `templates/`; for rows, each
`session_records` row of the scope, `bytes` being `doc` encoded as UTF-8.
The empty set has a fingerprint too, written *E*. Since `doc` holds the
file's bytes (A5), a row set and a file set have the same fingerprint
exactly when they hold the same `(kind, id)` records with the same content.
Below, *F* is the files' fingerprint and *R* the rows'.

### The `migration` row

`session_store_state` (part 1) holds, per `scope_key`, at most one row with
key `migration`:

```json
{"state": "synced", "fingerprint": "<hex>", "records": <int>, "at": "<ISO-8601 UTC>"}
{"state": "to_rows" | "to_files", "base": "<hex>", "target": "<hex>",
 "done": <int>, "total": <int>, "at": "<ISO-8601 UTC>"}
```

`synced` records the sync point *B*: both replicas held exactly the records
with fingerprint *B* when the last run finished. A missing row (or missing
tables) means *B* = *E*: nothing was ever copied. `to_rows` and `to_files`
mark a run in progress, carrying the *B* it started from as `base`.

The rule both scripts follow: **copy from a replica onto the other only
while the other still equals *B*.** A replica that differs from *B* has been
written since the last sync, by an instance serving it; overwriting it would
lose those writes, so the run is refused. When both differ from *B*, both
were served and the scripts refuse either direction; the operator decides
with the backups ([Runbook](#runbook)).

## Migration: files to rows

`scripts/migrate_sessions_to_postgres.py`. It reads `GRAPH_POSTGRES_DSN`,
`GRAPH_POSTGRES_SCHEMA` and `GRAPH_POSTGRES_SCOPE` from the environment,
never argv (as erasure does, `backend/service/actor_erasure.py:158-161`),
and `sessions_dir` from `--sessions-dir`, else
`AppConfig.resolve_sessions_dir()`. Exit 0: done or nothing to do; 2:
refused, nothing changed; 1: failed after a write, re-run to resume. Every
statement runs after `_bind_scope` and with part 1's predicate *S*, and
every transaction holds the scope's session and template advisory keys
(part 2a), so it reads and writes only the scope's rows.

0. **Setup.** Create the tables and sequence through the guarded DDL (part
   1); a role without CREATE stops here, naming them. Open both directories
   with `FileSessionPersistenceBackend` and enter both `transaction()`s,
   held until the script exits, so the files cannot change under the run.
1. **Preflight the files.** Enumerate them as `_session_files` does. For
   every file: strict UTF-8; `json.loads` (whose strict mode rejects raw
   control characters, so `doc` never holds a NUL that PostgreSQL `text`
   would refuse); the record's `id` equals the file stem; a session passes
   `Session.from_dict` and its `meta()`; a template record is a tombstone or
   passes `validate_template` with `template_id` equal to the stem, the
   checks `create_backup` applies (`session_backup.py:191-205`). No id is
   both a session and a template, since the rows share one key. Any failure
   exits 2, listing the files. Compute *F*.
2. **Decide**, in one transaction reading *R* and the `migration` row:
   - *R* = *F*: the replicas are equal; write `synced` with *F* if the row
     says otherwise, exit 0.
   - `to_files`: an export was interrupted; exit 2, naming `--export`. The
     rows are the newer replica, and the files are part-way to them.
   - `to_rows`: resume; set `target` to *F* and continue at step 3.
   - `synced` or no row, *R* = *B*: start; write `to_rows` with `base` *B*
     and `target` *F*.
   - otherwise *R* ≠ *B*: the rows were written since the last sync; exit 2,
     naming `--export` when *F* = *B*, and both replicas changed otherwise.
3. **Sync.** Compute the plan from the files and the rows' `(kind, id,
   sha256(doc))`: a row whose `(kind, id)` has no file is deleted; a file
   with no row of its `(kind, id)`, or whose bytes differ from the row's
   `doc`, is written. All deletions run first, so a template that takes a
   deleted session's id finds the key free. Then, in sorted `(kind, id)`
   order, `INSERT ... VALUES (..., nextval(...), ...) ON CONFLICT
   (scope_key, record_id) DO UPDATE SET doc, meta, row_version =
   nextval(...), updated_at = now()`, with `meta` computed by the backend's
   own `save` helper. Batches of 100, one transaction each, each updating
   the row's `done` and `total`.
4. **Verify both ways and record the sync point**, in one transaction:
   re-read every file from disk and every row of the scope. The `(kind, id)`
   sets are equal, each `doc` equals its file's text, each session's `meta`
   equals the one computed from its `doc`, and *R* = *F* = the step-1 *F*.
   Any difference exits 1. Otherwise write `synced` with `fingerprint` *F*
   and `records`, and commit.

The files are never modified or deleted.

**Resume.** An interruption anywhere leaves `to_rows`, and a re-run resumes:
step 2 keeps `base`, step 3 writes only what still differs, step 4 runs
again. Since the files stay the source, a re-run after the files changed in
between (an instance started on the files meanwhile) syncs to the new files:
the rows hold nothing but *B* and copies of files, so nothing served from
them is lost.

### Why a deleted record cannot come back

- Step 3 deletes every row whose `(kind, id)` has no file, so a session file
  deleted in file mode since the last sync loses its row; step 4 refuses to
  record the sync point while any such row remains, whatever left it there.
- A template deleted in file mode is a tombstone file and syncs as a
  tombstone row, so its id stays unusable, as it is in file mode.
- A session deleted in file mode whose id a template then took leaves a
  `(session, id)` row with no session file: it is deleted before the
  `(template, id)` row is inserted under the same key.
- Rows are never merged with files of unknown age: a run starts only over
  rows equal to *B*, and *B* was a state the files also held.

## Export: rows to files

`scripts/migrate_sessions_to_postgres.py --export`, with the same
environment, exit codes, binding and keys. Tables absent: there are no rows
and no `migration` row; exit 0, creating nothing.

0. **Setup.** Open both directories and enter both `transaction()`s, held
   until the script exits. Enumerate the files and compute *F*; no file
   content is validated, since the files are the replica being replaced.
1. **Decide**, in one transaction reading every row of the scope and the
   `migration` row, and computing *R*:
   - *F* = *R*: write `synced` with *R* if the row says otherwise, exit 0.
   - `to_rows`: a migration was interrupted; exit 2, naming the migration.
     The files are the newer replica.
   - `to_files`: resume; set `target` to *R*.
   - `synced` or no row, *F* = *B*: start; write `to_files` with `base` *B*
     and `target` *R*.
   - otherwise *F* ≠ *B*: the files were written since the last sync; exit 2,
     naming the migration when *R* = *B*, and both replicas changed
     otherwise.
2. **Write.** For each row, write `doc` to `<sessions_dir>/<id>.json` (kind
   `session`) or `<sessions_dir>/templates/<id>.json` (kind `template`,
   tombstones included) where the file is missing or its bytes differ.
   The write goes through a new `FileSessionPersistenceBackend.save_text(id,
   text)` that runs `_save_locked`'s sequence (`session_store.py:587-599`)
   with the given text instead of an encoding of a dict, so a file holds
   exactly `doc`. Then remove each `<id>.json` in `sessions_dir` with no row
   of kind `session` and that id, and each in `templates/` with no row of
   kind `template` and that id (A3), each removal followed by a directory
   fsync, which `delete` alone does not do (`:623-627`).
3. **Verify both ways and record the sync point**, in one transaction: as
   migration step 4, with *R* = *F* = the step-1 *R*. Write `synced` with
   `fingerprint` *R* and commit.

The rows are never modified or deleted; after an export both replicas hold
the same records and the scope keeps its rows.

**Resume.** An interruption leaves `to_files` and some files rewritten; a
re-run writes and removes only what still differs, then verifies.

## Stores that stay in `sessions_dir`

The shape library (`shape-library/`), user preferences (`user-preferences/`)
and the conversation taint registry (`conversation-taint/`) are file-backed
in both modes and are not migrated (part 1's non-goals). Both scripts read
and write only the two directories' top-level `<id>.json` files, so these
subdirectories, `.sessions.lock` and anything else there are left
byte-identical, and `sessions_dir` keeps its meaning in both directions.

The shape library stays consistent with the sessions across both
directions: sessions hold their library references in their own documents,
copied byte for byte each way, and `library.json` is authoritative in both
modes. A library commit that touched a session while the rows were served
changed that row, and the export brings the session file to the same
library revision.

## Backup and restore

Both replicas are backed up with tools that exist today, offline:

- **Files:** the offline file backup (`scripts/backup_sessions.py` with
  `scripts/session_backup_file_snapshot.py`), authorization-checked and
  portable.
- **Rows:** a database-level dump of the graph schema. Graph, session rows
  and the `migration` row share the schema, so one dump in one snapshot
  captures them consistently.

A logical session backup straight from the rows (a PostgreSQL integration
for `scripts/backup_sessions.py`) is a later part. Until then a logical
backup of the rows is an export followed by a file backup.

**Restoring.** A file backup is restored with the file integration into an
empty `sessions_dir`, as today, and reaches the rows by a migration: with
the rows still at *B*, it syncs them to the restored set, deleting rows the
backup does not hold. If the rows have changed since *B*, it is refused
like any migration, and the operator chooses between the replicas. A
database-level dump is restored with the database's own tools; it brings
the `migration` row back with the rows, so the scripts' decisions stay
consistent with the rows it restores, and a file replica that has moved on
since is reported as changed.

## Runbook

Migration:

1. Stop every instance of the scope.
2. Back up both replicas: the offline file backup, and a dump of the graph
   schema.
3. Run `scripts/migrate_sessions_to_postgres.py`; re-run until exit 0.
4. Back up the schema again, then start the instances serving the rows.

Back to files, at any time later:

1. Stop every instance of the scope.
2. Back up both replicas: a dump of the schema, and the offline file backup
   of the files the export will replace.
3. Run `--export`; re-run until exit 0.
4. Take an offline file backup, then start the instances serving the files.

An interrupted migration may be left as it is: the files were not touched
and stay current, and the next migration resumes. An interrupted export
must be finished before any instance starts, since the files are part-way
between the replicas. Never start an instance while the `migration` row is
`to_rows` serving the rows, or `to_files` serving the files; part 3b turns
this into a boot guard. A refusal naming both replicas means both were
served since the last sync: restore the one to drop from its backup taken
in step 2, then run the script again.

## Test plan

These replace part 1's tests 15-19 and keep their numbers; part 2b numbers
its tests from 20. PostgreSQL tests use the per-test schema convention and
skip without a DSN. Each names what it falsifies.

15. **Migration resumes and verifies.** A run killed after the first batch,
    re-run, leaves rows whose `doc` equals each file's bytes (including a
    session with `\u0000` and non-ASCII text, and a template tombstone) and
    a `synced` row with *F*. A second run exits 0 and changes no row. A
    preflight failure (an id in both directories, an invalid session, a file
    that is not strict UTF-8) exits 2 and writes no row.
16. **Per scope.** Migrating and exporting scope A leave scope B's and the
    unscoped instance's rows and `migration` rows byte-identical.
17. **Re-migration removes records deleted at the source.** After a
    migration, deleting a session file, deleting a template in file mode,
    and creating in file mode a template with a deleted session's id, a
    re-migration leaves no row for the deleted session, a tombstone row for
    the deleted template and a `template` row under the reused id, and
    verifies.
18. **Export.** After a session is updated, one deleted, one created, and a
    template created under the deleted session's id through the PostgreSQL
    backends, `--export` leaves the directories equal to the rows by
    `(kind, id)` (the deleted session's file gone, the template's written),
    keeps `shape-library`, `user-preferences`, `conversation-taint` and
    `.sessions.lock` byte-identical, and a file backend then loads every
    row's record with the same shape library revision. Killed after its
    first file write, a re-migration is refused with exit 2 and a re-run of
    the export completes.
19. **Sync point.** With rows written since the last sync, a migration exits
    2 and changes no row; with files written since, an export exits 2 and
    changes no file; with both written, both exit 2; with both changed to
    the same records, both exit 0 and record the sync point. A file backup
    taken before a migration, restored into an empty directory after rows
    were synced from it and the files changed, migrates back to rows equal
    to the backup.

## Build tasks

These replace part 1's tasks 11 and 13 for part 3a and keep their numbers;
part 2b numbers its tasks from 14. Part 1's tasks 10 (setting, wiring, boot
guards) and 12 (PostgreSQL backup and restore integrations, erasure) move to
the later parts.

11. `scripts/migrate_sessions_to_postgres.py`: preflight, the sync-point
    decision, the resumable sync, two-way verify and `--export`;
    `FileSessionPersistenceBackend.save_text`.
13. Tests 15-19. Docs: `PERSISTENCE_BACKENDS.md` (migration, export,
    grants), `SESSION_BACKUP.md` (which backup around each step), and the
    operator steps in `docs/MIGRATION_NOTES.md`.

## Later parts

- **Part 3b: authority and boot guards.** Which replica is authoritative
  per scope, recorded where both a file instance and a PostgreSQL instance
  see it; per-directory markers; the boot-guard state table, including
  refusing a boot while the `migration` row is mid-run and the guidance each
  refusal gives; the `SESSION_BACKEND` setting and server wiring.
- **Part 3c: live multi-instance fencing and rollback**, needed only if an
  offline cut-over is not acceptable (open question 2): fencing an instance
  missed by a cut-over, per-scope release and abort with instances running,
  and the live PostgreSQL backup and restore integrations.
- **Actor erasure** over the session rows and the replica not being served.

## Open questions for the owner

1. **Default.** Should `SESSION_BACKEND=postgres` become the default for
   PostgreSQL-graph deployments in a later release, or stay opt-in?
2. **Offline window.** Migration and export need every instance of the scope
   stopped. Is that acceptable? If yes, part 3c can be dropped.
3. **Retained replica.** After a migration the files stay, and after an
   export the rows stay, as the base for the next run in either direction.
   They are a stale copy of user data. Keep them, or add a prune step (after
   which the next run copies everything)?
4. **Shape library.** Should the shape library, and with it user preferences
   and the taint registry, follow sessions into PostgreSQL in a later part,
   so a PostgreSQL deployment no longer needs a shared `sessions_dir`?
