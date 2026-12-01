# Sessions and templates in PostgreSQL, part 3b: authority marker and boot guard

**Status:** Design (target state). Nothing here is implemented yet.
**Date:** 2026-12-01
**Scope:** Open-source core only.
**Part of:** [Sessions and templates in the graph's PostgreSQL database](session-template-postgres-store.md)
(part 1: overview, schema and write rules).
**Builds on:** part 2a, *locking, connections and joined transactions*
(`session-template-postgres-store-locking.md`), part 2b, *unit-of-work
commit and failure semantics* (`session-template-postgres-store-unit-of-work.md`),
and part 3a, *migration, authority and cut-over*
(`session-template-postgres-store-migration.md`). Part 3a's `authority` row,
`migration` row, sync point *B*, fingerprints *F*, *R* and *E*, migration and
export apply here unchanged except where
[Differences from part 3a](#differences-from-part-3a) says otherwise; where
part 3a's boot guards and marker rules differ from this document, this
document holds.

**Merge order.** Parts 2a and 3a are proposed in their own pull requests
(#1313 and #1315) and are not yet on `main`; part 2b, already on `main`,
references part 2a the same way. This document merges after both. Until
part 3a lands, part 1 on `main` still names the release flags
`--release-authority`, `--abort` and `--export-in-place`; part 3a replaces
them with one `--export` (its D3 and D4), and this document uses only
`--export`. [Terms from part 3a](#terms-from-part-3a) restates what this
document uses from part 3a, so it can be read and checked on its own; if
part 3a changes before it merges, this document is re-checked against it.

Line references are to `main` at `26b04403`. Paths without a directory are
under `backend/core/`, except `server.py`, `config.py` and `persistence.py`,
which are under `backend/api_host/`.

## Terms from part 3a

- **Scripts.** The migration script `scripts/migrate_sessions_to_postgres.py`
  copies a scope's files to its rows and cuts over; `--export` on the same
  script writes the rows back to the files and releases the scope. Both run
  with every instance stopped, hold both directories' `.sessions.lock` from
  setup to exit, and exit 0 (done), 1 (verify failed, rolled back) or 2
  (refused, nothing changed by that decision).
- **Fingerprints.** SHA-256 over the canonical JSON of the sorted
  `[kind, id, sha256(bytes)]` of every record: *F* for the files
  (`_session_files` in both directories), *R* for the scope's
  `session_records` rows, *E* for the empty set. Equal fingerprints mean the
  same records with the same bytes.
- **The `migration` row** *M* in `session_store_state`: `synced` with
  fingerprint *B*, the sync point at which both replicas last held the same
  records (no row means *B* = *E*); or `to_rows` / `to_files`, a migration or
  export in progress, carrying the *B* it started from.
- **The `authority` row** *A*: present exactly while the rows are served.
  The migration inserts it in its last step (step 4), in the same
  transaction as `synced`; `--export` deletes it in its first decision,
  in the same transaction as `to_files`.
- **The migration** refuses to overwrite rows that equal neither *B* nor
  *F*, and **`--export`** refuses to overwrite files that equal neither *B*
  nor *R*; each such refusal names the backups, since no script merges two
  replicas. **Step numbers** (migration steps 0-4, export steps 0-3) are
  part 3a's.
- **Fence 1 and Fence 2** are part 3a's write-time checks against an
  instance left running across a cut-over; see
  [Offline cut-over](#offline-cut-over-no-live-fencing).

## What part 3b decides

1. the `SESSION_BACKEND` setting and where the boot guard runs in the
   server ([Configuration and wiring](#configuration-and-wiring));
2. the per-directory authority markers and the `scope_digest` check that
   tells this scope's marker from another's ([The markers](#the-markers));
3. the boot-guard state table: what an instance does at startup for every
   combination of markers, `authority` row and `migration` row, including a
   half-finished migration, export or fresh claim ([Boot guard](#boot-guard));
4. what each refusal tells the operator to run, and what that run then does
   ([Resume and release guidance](#resume-and-release-guidance));
5. returning a scope to the file stores with every instance stopped
   ([Rollback to the file stores](#rollback-to-the-file-stores));
6. the tests ([Test plan](#test-plan)).

## Offline cut-over: no live fencing

Owner decision 2026-12-01: migration and export run with every instance of
the scope stopped. The live multi-instance fencing that was to be part 3c
(a presence check that refuses the scripts while an instance runs, fences
bound to one specific `authority` row, a lock held across a fresh claim
against a file instance booting at the same moment, release and abort
while instances serve, a live backup script) is dropped and not specified
anywhere.

Accordingly, the boot guard is the only enforcement this part adds. It
decides once, at startup, from state that only a stopped-instance run of
the scripts or another booting instance can change. It does not watch a
running instance, and nothing here detects an instance the operator failed
to stop. Part 3a's Fence 1 and Fence 2 stay as part 3a specifies them; this
part neither extends nor relies on them (open question 1).

## Differences from part 3a

| # | Part 3a | Part 3b |
|---|---|---|
| D1 | *K* means "either marker exists" (part 3a, Boot guards) | Markers are judged per directory: absent, ours, foreign or damaged. *K* is "at least one ours and none foreign or damaged", *K2* "both ours". Refusals use *K*; serving rows needs *K2*, which a boot or the migration restores where that is safe ([Notation](#notation)). |
| D2 | `scope_digest` is written but nothing compares it | The boot guard and both scripts compare it. A foreign or damaged marker refuses every boot and every script run of this scope, and no boot or script removes it: a foreign one is released by its own scope, a damaged one is removed by the operator ([The markers](#the-markers)). |
| D3 | `postgres` boot, *A*, *Files* without *K*: "refuse: files were written outside the cut-over" | With no files, the boot writes the missing markers and serves the rows. With files, it refuses naming the migration script, which restores the markers when *F* = *R* or *F* = *B* and refuses naming the backups otherwise. A directory copy taken after the last write before the migration (*F* = *B*) is therefore accepted, not misdiagnosed; an older copy is refused naming the backups. |
| D4 | Migration step 2, *A* present: *R* = *F* exits 0, otherwise exit 2 naming `--export`; markers are not checked | *A* present: the scope is cut over. Missing markers are restored as in D3, then exit 0, printing that `--export` returns the scope to files. So "on exit 0, *A* and both markers exist" holds ([Script changes](#script-changes)). |
| D5 | `file` boot, *K*: refuse naming the migration script, for every state without *A* | Split by the `migration` row: `to_rows` names the migration script; no `migration` row (an interrupted fresh claim) names `--export`, which drops it, or a `postgres` boot, which finishes it. |
| D6 | No rule for an `authority` row without a `synced` `migration` row | Neither the scripts nor the boot ever write one. Every boot and both scripts refuse it, naming the backups. |
| D7 | Migration step 0 creates the tables, then opens the directories | Step 0 opens the directories and checks the markers first, so a foreign marker exits 2 having created nothing. |
| D8 | Backup and restore prose and test 17: a marked directory copy restored after an export is refused by a file boot, the migration and `--export`, "naming the backups"; a pre-migration copy restored while the rows are served is refused by `--export` | A file boot refuses naming `--export`; `--export` removes the markers when *F* = *R* and refuses naming the backups otherwise. A pre-migration copy taken after the last write before the migration has *F* = *B*, so the migration restores its markers (D3) and `--export` accepts and overwrites it, which is correct; an older one equals neither *B* nor *R* and both scripts refuse it naming the backups ([Restored directory copies](#restored-directory-copies)). |

## Current state the design relies on

- **Server wiring.** `create_app` validates the staged-session settings
  first (`session_settings = build_session_settings(config)`,
  `server.py:437`), builds the graph storage (`_build_runtime`,
  `:465-468`), then resolves `sessions_dir` and constructs the session file
  backend (`:551-552`), the template file backend over
  `<sessions_dir>/templates` (`:560-564`), the profile-template collision
  check (`:565-570`) and the shape library with the session backend
  (`:573-580`).
- **Settings.** `build_session_settings` (`persistence.py:73-132`) trims and
  lower-cases each value, reads empty as the default and raises
  `PersistenceConfigurationError` (`:37`) naming the setting and its allowed
  values; `SessionSettings` is a frozen dataclass (`:46-53`).
  `build_persistence_backend` refuses an empty scope and a scope on a file
  graph (`:160-175`) and a pool size below 1 (`:216-222`).
  `GRAPH_POSTGRES_SCHEMA` defaults to `public` (`config.py:94-96`) and is
  always quoted as an identifier (`postgres_backend.py:429`), so two
  spellings that differ in case are two schemas.
- **The directory lock.** `FileSessionPersistenceBackend.transaction()`
  creates the directory and takes an exclusive lock on
  `<directory>/.sessions.lock` (`session_store.py:535-555`). The lock is per
  handle, so a nested `transaction()` in the same thread only counts depth
  (`:538-546`) rather than open a second handle that would wait on the first; the constructor takes it to remove leftover temp files
  `session_*.json` (`:505-512`).
- **What counts as a record.** `_session_files` lists the files with suffix
  `.json` whose stem is a valid id and that exist (`session_store.py:488-494`;
  `SESSION_ID_RE`, `:80`). `list_ids` uses it (`:629-634`), `list_meta`
  globs `*.json` and skips invalid stems (`:636-655`), and erasure's
  preflight lists the same files and the `session_*.json` leftovers
  (`:514-533`). A file named `.session-authority` is none of these, and a
  temp file `session_<random>.json` has a stem that is not a valid id.
- **Temp files.** `_replace_locked` writes through `tempfile.mkstemp(
  suffix=".json", prefix="session_", dir=...)` (`session_store.py:601-621`).
- **Scope binding.** `_bind_scope` sets the scope for the policy, and
  nothing when unscoped (`postgres_backend.py:1076-1091`).

## Configuration and wiring

| Setting | Values | Default |
|---|---|---|
| `SESSION_BACKEND` | `file`, `postgres` | `file` |

- `AppConfig` gains `session_backend` from `SESSION_BACKEND`, and
  `SessionSettings` gains `session_backend`. `build_session_settings`
  validates it as it does `SESSION_WRITE_MODE_DEFAULT`: trimmed and
  lower-cased, empty meaning `file`, any other value a
  `PersistenceConfigurationError` naming the two allowed ones. `postgres`
  with `GRAPH_BACKEND` other than `postgres` is refused there, naming both
  settings (part 1, Decision summary).
- `postgres` reuses the graph's DSN, schema, scope and pool. Part 2a's pool
  floor (refuse `GRAPH_POSTGRES_POOL_SIZE` below 2) sits beside the existing
  pool-size check (`persistence.py:216-222`).
- The boot guard runs in `create_app` after the graph storage is built
  (`server.py:465-468`, so a `postgres` boot has already created the session
  tables through the graph backend's boot migration, part 1) and before the
  first session backend is constructed (`:551-552`). It then builds either
  the two file backends, as today, or the two PostgreSQL backends over the
  graph storage's persistence backend (part 1, part 2a). The collision check
  and the shape library read whichever were built; the shape library keeps
  its directory.
- The startup log names the session backend, whether
  `cross_store_transactions` is active (part 2a), and for `postgres` the
  `authority` row's `origin` and whether this boot claimed the scope or
  restored a marker.

Every instance of a scope runs the same `SESSION_BACKEND`. The guard does
not prevent a mixed deployment; it refuses, at its next boot, every instance
whose setting does not match the scope's state.

## The markers

`<sessions_dir>/.session-authority` and
`<sessions_dir>/templates/.session-authority`, as part 3a defines them:

```json
{"store": "postgres", "scope_digest": "<64 lower-case hex>"}
```

`scope_digest` is `sha256(schema_utf8 + b"\x00" + scope_key_utf8)`, hex,
where `schema` is `GRAPH_POSTGRES_SCHEMA` exactly as configured and
`scope_key` is `GRAPH_POSTGRES_SCOPE`, or `''` when unset (part 1's
`scope_key`). The file names neither.

**Reading.** Each directory's marker is in one of four states:

- *absent*: no file of that name;
- *ours*: a JSON object with exactly the keys `store` and `scope_digest`,
  `store` equal to `"postgres"`, and `scope_digest` equal to this
  instance's digest;
- *foreign*: the same shape with another digest. The directory belongs to
  another scope's cut-over (two scopes sharing one `sessions_dir`, or
  `GRAPH_POSTGRES_SCOPE` or `GRAPH_POSTGRES_SCHEMA` changed while the scope
  was cut over);
- *damaged*: anything else (not JSON, other keys, another `store`).

A foreign or damaged marker refuses every boot of this scope, both
`SESSION_BACKEND` values, and both scripts run for this scope, with exit 2
and nothing changed. The refusal names the path and, for a foreign marker,
both digests, so the operator can tell which scope's settings release it.
No boot and no script removes or overwrites either:

- **A foreign marker** (`foreign_marker`) is released by the scope it
  belongs to: `--export` under that scope's settings. Rows, *A* and *M* are
  keyed by `scope_key` and nothing in parts 1-3 renames them, so after a
  changed setting the old settings still find the old scope's *A* and *M*,
  and `--export` there releases it as from any cut-over state. To rename a
  scope: `--export` under the old settings, change the setting, migrate
  under the new one.
- **A damaged marker** (`damaged_marker`) belongs to no scope the guard can
  name, so no automated run may assume it is this scope's. The operator
  inspects it and removes the file by hand, then boots or runs the scripts
  under the settings of the scope the directory belongs to (on a file
  graph: that PostgreSQL scope's settings, if any; otherwise boot on
  files). Removing it loses nothing: every state in which a marker is
  needed is decided without it (*A* and *M* `to_files` refuse a `file`
  boot on their own; with *A*, a `postgres` boot or the migration writes
  the marker again under the *F* = *R* or *F* = *B* check), and every other
  marked state means the files are served once the marker is gone (an
  interrupted claim, a migration killed before its commit in step 4, an
  export killed after its verify).

**Writing.** A marker is written under its directory's lock through the
file backend's temp-file sequence: `mkstemp(prefix="session_",
suffix=".json")` in the directory, write, fsync, rename to
`.session-authority`, directory fsync. A temp file left by a crash is
therefore removed by the next file backend constructor (`session_store.py:505-512`)
and is never a record. A marker is removed by unlink and a directory fsync.
Writers write only missing markers and remove only markers that are ours;
each directory is handled on its own, so an interruption between the two
leaves one marker, a state the guard reads as *K* without *K2*.

**The invariant.** Part 3a's order holds per directory: a marker is written
before *A* is inserted and removed after *A* is deleted. So *A* implies
*K2*, unless a directory was replaced from outside (a restore, a new
volume). The `postgres` boot and the migration restore *K2* in that case
when it is safe ([Boot guard](#boot-guard), [Script changes](#script-changes)).

The digest does not include the database: a `sessions_dir` shared by two
databases whose schema and scope are spelled the same is not detected
(open question 2).

## Boot guard

### Notation

As part 3a, per scope: *A* the `authority` row, *M* the `migration` row
(absent, `synced`, `to_rows` or `to_files`), *Rows* any `session_records`
row, *Files* either directory holding a record (`_session_files`), *F*,
*R*, *B*, *E* the fingerprints. An absent table reads as no rows (part 1).
For the markers:

- *X*: either marker foreign or damaged;
- *K*: no *X*, and at least one marker ours;
- *K2*: both markers ours.

### How the guard reads

The guard is one function, `check_session_authority`, in a new module
`backend/core/session_authority.py`, beside the marker helpers both scripts
use. The decision is a pure function of the observed state, so the table
below is tested row by row without a database ([Test plan](#test-plan)).

1. Take both directories' `.sessions.lock` as `transaction()` takes it,
   through a helper factored out of `transaction()` (`session_store.py:547-555`)
   so both share one implementation. Hold them for the whole evaluation.
   The scripts hold the same locks from setup to exit (part 3a), so a boot
   started while a script runs waits for it and decides on the state it
   left. This is ordering against a script, not a live fence.
2. Read both markers and enumerate *Files*.
3. On a PostgreSQL graph, read *A*, *M* and whether *Rows* exist in one
   transaction on one pooled connection, with part 2a's setup statements
   and part 1's predicate *S*. A `postgres` boot takes the scope's session
   advisory key (part 2a, key 4) after the setup statements, so booting
   instances decide one at a time; a `file` boot takes no key and only reads
   the catalog before reading the tables.
4. Decide by the first matching row below; write markers or claim where
   the row says so.
5. Commit, release both directory locks, and return. Refusals raise
   `SessionAuthorityRefused`, a `PersistenceConfigurationError` subclass
   carrying `rule` (the row's identifier) and `remedy` (`export`,
   `migrate`, `backups`, `foreign_marker`, `damaged_marker`,
   `postgres_settings`), which the
   message renders and the tests assert.

The guard releases the directory locks before any file backend is
constructed, since the constructor takes them on a new handle.

### File graph (`GRAPH_BACKEND=file`)

`SESSION_BACKEND` can only be `file` here, and there is no database to
read, so a well-formed marker cannot be judged ours or foreign.

| Rule | State | Boot |
|---|---|---|
| `file-graph-damaged` | a marker that is not well-formed (*damaged* above) | refuse, `damaged_marker` |
| `file-graph-marker` | any other marker | refuse, `postgres_settings`: the directory was cut over to, or is mid-transition with, the PostgreSQL scope whose digest the message prints. Boot with that graph's settings so the guard can read the scope's state, or run `--export` with them |
| `file-graph-ok` | no marker | boot on files |

### `SESSION_BACKEND=file` on a PostgreSQL graph

| Rule | State | Boot |
|---|---|---|
| `damaged` | a damaged marker | refuse, `damaged_marker` |
| `foreign` | *X* | refuse, `foreign_marker` |
| `authority-unsynced` | *A*, *M* not `synced` | refuse, `backups`: no script or boot writes this state |
| `served-rows` | *A* | refuse, `export`: the rows are served |
| `export-interrupted` | *M* `to_files` | refuse, `export`: an export stopped after its decision committed; it must be finished |
| `export-markers-left` | *M* `synced`, *K* | refuse, `export`: an export stopped after its verify committed, or a directory copy taken while the rows were served was restored after an export |
| `migration-in-step-4` | *M* `to_rows`, *K* | refuse, `migrate`: a migration stopped while cutting over |
| `claim-interrupted` | no *M*, *K* | refuse, `export`: a fresh claim stopped after its markers. `--export` drops it; a `postgres` boot finishes it |
| `files` | otherwise | boot on files |

`files` covers no marker with *M* absent, `synced` or `to_rows`: never
migrated, released, or a migration that exited without cutting over, whose
files stayed authoritative (part 3a, Resume).

### `SESSION_BACKEND=postgres`

| Rule | State | Boot |
|---|---|---|
| `damaged` | a damaged marker | refuse, `damaged_marker` |
| `foreign` | *X* | refuse, `foreign_marker` |
| `authority-unsynced` | *A*, *M* not `synced` | refuse, `backups` |
| `rows` | *A*, *K2* | boot on rows |
| `rows-restore-markers` | *A*, not *K2*, no *Files* | write the missing markers, boot on rows. Nothing in the directories can be lost; this is a new or emptied `sessions_dir`, one restored from before a fresh claim, or another instance's own directory, empty as the claim requires, after a fresh claim |
| `rows-unmarked-files` | *A*, not *K2*, *Files* | refuse, `migrate`: the directory was replaced since the cut-over. The migration restores the markers when the files are a replica it knows, and otherwise names the backups |
| `export-interrupted` | *M* `to_files` | refuse, `export` |
| `export-markers-left` | *M* `synced`, *K* | refuse, `export` |
| `migration-unfinished` | *M* `to_rows` | refuse, `migrate`: a migration started and has not cut over |
| `not-migrated` | *Files*, *Rows* or *M* | refuse, `migrate`: the files hold the scope's records, or did since the last export |
| `claim` | otherwise | fresh claim, below |

**Fresh claim** (`claim`): no *A*, no *M*, no *Rows*, no *Files*, and no
marker or only this scope's (an interrupted claim). Still holding both
directory locks, write the missing markers. Then, in the guard's
transaction, still holding the session key, insert *A*
`{"store": "postgres", "origin": "fresh", "fingerprint": E, "at": ...}` and
*M* `{"state": "synced", "fingerprint": E, "records": 0, "at": ...}`, and
commit. Instances booting together are serialized by the session key and,
on a shared `sessions_dir`, by the directory locks; the second re-reads in
its own transaction after the first committed. On a shared `sessions_dir`
it finds the first's markers and takes `rows`. With per-instance
directories the first wrote markers only into its own, so the second finds
*A*, no markers and no *Files* and takes `rows-restore-markers`: it writes
its own markers and serves the rows. Killed
after the markers and before the commit, the scope is left with markers
and nothing else: `claim-interrupted` for a file boot, `claim` again for a
`postgres` boot.

**The claim sees one directory.** *Files* is read in the booting
instance's own `sessions_dir` and `templates_dir` only; no instance can see
another's directories. A fresh claim is therefore correct only when every
instance of the scope shares one `sessions_dir`, or every instance's
directory is empty. Per-instance directories holding files are not
supported for a claim, nor by the scripts, which read one directory too:
merge them into one shared `sessions_dir` before the scope's first
`postgres` boot. The guard cannot
detect a violation. If one happens, which instance claims depends on boot
order (one booting first from a directory with files is refused
`not-migrated`), and an instance whose files the claim never saw is refused
`rows-unmarked-files`, after which the migration exits 2 `backups`: the
files equal neither *R* nor *B* (= *E*). That remedy's premise, a replica
changed outside the scripts, does not hold, and restoring a backup does not
help. Instead, with every instance stopped, run `--export` from the
claiming instance's directory (it releases the scope, *F* = *B* = *E*
there, and writes every record served since the claim into that
directory), merge the directories by hand into one shared `sessions_dir`
holding no marker, and run the migration on it (*R* = *B* after the
export, so it overwrites the rows).

### What the table covers

Every state the scripts and the guard write, and where each one is
decided:

| State | Written by | `file` boot | `postgres` boot |
|---|---|---|---|
| never migrated | | `files` | `claim`, or `not-migrated` with files |
| migration exited without cut-over (`to_rows`, no marker) | part 3a, Leaving without a cut-over | `files` | `migration-unfinished` |
| migration killed in step 4 (`to_rows`, one or both markers) | part 3a, step 4 | `migration-in-step-4` | `migration-unfinished` |
| cut over (*A*, `synced`, *K2*) | part 3a, step 4; `claim` | `served-rows` | `rows` |
| export after its decision (`to_files`, *K*) | part 3a, export step 1 | `export-interrupted` | `export-interrupted` |
| export after its verify (`synced`, *K*) | part 3a, export step 3 | `export-markers-left` | `export-markers-left` |
| released (`synced`, no marker) | part 3a, export step 3 | `files` | `not-migrated` |
| claim killed after its markers (*K*, nothing else) | `claim` | `claim-interrupted` | `claim` |

## Script changes

These amend part 3a's `scripts/migrate_sessions_to_postgres.py` and its
`--export`; everything else there stands.

- **Setup, both scripts.** Open both directories with `fenced_ok=True` and
  enter both `transaction()`s first; then read the markers, and with *X*
  exit 2 naming them and the remedy (`damaged_marker` or `foreign_marker`),
  before the migration creates any table (D7).
- **Migration step 2, *A* present** (replaces part 3a's rule, D4). The
  scope is cut over. With *K2*, exit 0. Otherwise, if *F* = *R* or *F* =
  *B*, write the missing markers and exit 0: the files are the served rows'
  copy or the sync point's, and `--export` overwrites either. Otherwise exit
  2 naming the backups: the files changed outside the cut-over, for example
  served by an instance on a file graph after their markers were lost, and
  no script merges two replicas. Exit 0 prints that `--export` returns the
  scope to files.
- **Migration step 2, *A* present and *M* not `synced`; `--export` step 1,
  the same.** Exit 2 naming the backups (D6).
- **`--export` step 1, no *A* and no `to_files`, *R* = *F*** (part 3a)
  removes the markers that are ours, whichever of the two remain. With no
  *M* and no *Rows* this is the drop of an interrupted claim (*R* = *E*; the
  claim found no files in its directory, and by its precondition in no
  other instance's; see *The claim sees one directory* in
  [Boot guard](#boot-guard)).
- **Markers in part 3a's steps** (migration step 4 and "Leaving without a
  cut-over", export step 3) are written and removed per directory as
  [The markers](#the-markers) describes.

## Resume and release guidance

What each `remedy` asks for, and what the named run does from each state
that names it:

| `remedy` | Run | Outcome |
|---|---|---|
| `migrate` | the migration script | From `to_rows`: resumes and cuts over, or exits removing its markers so the files are served again (part 3a, Resume). Under *A* with an unmarked directory: restores the markers (exit 0) or names the backups. With files and no *M*, or after a release: migrates. |
| `export` | `--export` | From `to_files`: finishes the export. From `synced` with markers: removes them when *F* = *R*, else names the backups. From an interrupted claim: removes the markers. From *A*: releases the scope to files (part 3a, Export). |
| `backups` | none | A replica changed outside the scripts (under a fresh claim, a directory the claim never saw is the exception: see *The claim sees one directory* in [Boot guard](#boot-guard)). Restore the replica to drop from its backup taken in the runbook's step 2 (part 3a, Runbook), then run the script again. |
| `foreign_marker` | `--export` under the marker's scope's settings | Releases that scope's cut-over from the directory (two scopes sharing a `sessions_dir`, or a setting changed while cut over: the old settings still find the old scope's *A* and *M*). Or give this scope its own `sessions_dir`. |
| `damaged_marker` | none; the operator removes the file | Inspect it, remove it by hand, then boot or run the scripts again; the state is decided without it ([The markers](#the-markers)). |
| `postgres_settings` | none on a file graph | Boot or run the scripts with the PostgreSQL graph's settings the marker belongs to. |

A half-finished migration may be left as it is once no marker remains: the
files stay authoritative and `file` instances boot (`files`). One killed
inside step 4 must be re-run before any instance boots. A half-finished
export must be finished before any instance of either backend boots. Apart
from `damaged_marker`, no refusal is cleared by deleting a marker by hand:
every state with a marker that is ours has a run of this scope's scripts
that removes it once that is safe, and a foreign marker has its own scope's
`--export`.

## Rollback to the file stores

With every instance of the scope stopped:

- **Served rows back to files.** Part 3a's release runbook: back up both
  replicas, `--export` until exit 0, copy `sessions_dir`, start the
  instances with `SESSION_BACKEND=file` (`files`). An instance still
  configured `postgres` is refused (`not-migrated`), so a missed setting
  cannot serve rows the files have replaced.
- **A migration that should not have run.** If it never cut over, leave it:
  `files`. If it cut over, `--export` (nothing written since, so *F* = *R*
  and no file changes), then boot `file`.
- **A fresh claim.** `--export` deletes *A* and finds *F* = *E* = *B* (the
  claim found no files, given its precondition that it saw every
  instance's directory), so it starts; it writes to files
  every record served since the claim (none, and no file changes, only if
  nothing was written since), records the sync point and removes the
  markers; boot `file`.
- **An interrupted export** has only one way out: finish it. Part 3a keeps
  that no interruption of an export cuts back over to rows.
- **Downgrade** to a build without this guard: run `--export` first. Such a
  build reads neither the markers nor *A*, and would serve the files as of
  the last sync point without warning.

### Restored directory copies

Part 3a, Backup and restore, restores a `sessions_dir` copy as a whole into
an emptied directory. With this part's rules (D8):

- **Copy taken while the files were served** (no markers), restored while
  the files are served: `files`. The next migration syncs the rows to it.
- **Copy taken while the rows were served** (both markers), restored after
  an export: a file boot refuses (`export-markers-left`). Files are never
  written while the rows are served, so the copy's files are those of the
  cut-over (the migration's *B*), whenever during that period it was taken.
  `--export` removes the markers when they equal the rows (*F* = *R*, which
  holds only if nothing was written between the cut-over and the export),
  and otherwise names the backups; then restore the dump taken with the
  copy, and `--export` returns that point to files.
- **Copy taken before the migration** (no markers), restored while the rows
  are served: a `postgres` boot refuses (`rows-unmarked-files`). A copy
  taken after the last write before the migration has *F* = *B*, so the
  migration restores the markers and the rows stay served; a later
  `--export` overwrites the copy's files. An older copy equals neither *B*
  nor (unless nothing changed) *R*, and the migration exits 2 naming the
  backups: the guard cannot tell it from files changed outside the
  cut-over. Restore the directory copy taken in the runbook's step 2,
  which has *F* = *B*, and run the migration again.

## Test plan

Part 3a's tests 15-18 stand, with test 17's restored-copy assertions and
test 18's boot-guard rows read as this part states them (D8, D5). These
follow part 2b's 20-22. PostgreSQL tests use the per-test schema convention
and skip without a DSN. Assertions are on `rule`, `remedy`, exit codes,
rows and file bytes, never message text.

23. **Guard table.** For every row of the three tables, a state built for
    it yields that `rule` and `remedy` or boot, through the pure decision
    function, including first-match order: *A* with *M* `to_files` is
    `authority-unsynced`, not `served-rows`; one marker ours and one absent
    refuses where *K* is listed and does not boot `rows`; a foreign marker
    refuses a state that would otherwise boot (`files`, `rows`, `claim`);
    a damaged marker beside a foreign one is `damaged`, and on a file graph
    `file-graph-damaged`.
24. **Markers.** A written marker has exactly the two keys and the digest
    of schema and scope; scopes `a` and `b`, an unscoped instance and a
    schema differing only in case give four digests. A temp file left by a
    crash mid-write is not listed by `list_ids` and is removed by the next
    file backend constructor. With scope `a` migrated over a directory,
    scope `b`'s boots of both backends and both scripts refuse with
    `foreign_marker`, exit 2, and leave the marker, the rows and the files
    byte-identical; `--export` under scope `a`'s settings then releases
    the directory and scope `b` boots. The same holds with scope `a`'s
    setting changed to `b` while cut over. A damaged marker is refused
    the same way with `damaged_marker`; once it is removed, a `postgres`
    boot of the scope that owns the directory boots on rows with both
    markers written, from the cut-over state and from an emptied
    directory.
25. **Interrupted states, end to end.** Each state of
    [What the table covers](#what-the-table-covers) is produced by killing
    a real run at that point (between the two marker writes and between
    the two marker removals included), and each boot then refuses or boots
    as listed; the named run then reaches a state where a boot of the
    intended backend succeeds. A `postgres` boot with *A* over an emptied
    `sessions_dir` writes both markers and serves the rows. A pre-migration
    copy restored while the rows are served is refused by a `postgres`
    boot; the migration exits 0 with both markers and no row changed, and
    a later `--export` leaves the files equal to the rows. A copy taken
    before a write that preceded the migration, and files changed from
    both *R* and *B* under an unmarked directory, make the migration exit
    2 naming the backups, changing nothing. A copy taken while the rows
    were served, restored after an export, has the cut-over's files:
    `--export` removes its markers when nothing was written between the
    cut-over and the export, and names the backups when a write came
    before the copy was taken.
26. **Setting and claim.** `SESSION_BACKEND` trimmed and case-folded;
    empty is `file`; another value, and `postgres` on a file graph, are
    `PersistenceConfigurationError`. A `file` boot on a PostgreSQL graph
    without the session tables boots and creates neither. Two `postgres`
    instances booting together on an empty scope both boot, and exactly
    one *A* and one *M* exist, parametrized over a shared `sessions_dir`
    (the second takes `rows`) and empty per-instance directories (the
    second takes `rows-restore-markers` and both directories end with
    *K2*). With per-instance directories where only the second holds
    files, the recovery of *The claim sees one directory* (export from the
    claiming directory, merge by hand, migrate) ends with every record of
    both directories in the rows, each once, and a `postgres` boot on the
    merged directory takes `rows`. A
    session written after a fresh claim is
    in the files after `--export`, and a `file` boot serves it. A boot
    started while a script holds the directory locks decides only after
    the script exits.

## Build tasks

Part 3a's task 10 (setting, wiring, boot guards, markers) is built as this
document specifies it, and its task 11 (the scripts) gains
[Script changes](#script-changes). One more task, numbered after part 2b's
14-16:

17. `backend/core/session_authority.py` (digest, marker read and write, the
    decision function, `SessionAuthorityRefused`), the directory-lock helper
    factored out of `transaction()`; tests 23-26. Docs:
    `PERSISTENCE_BACKENDS.md` (the setting and what each refusal means) and
    the operator steps in `docs/MIGRATION_NOTES.md`.

## Not in this part

Actor erasure over the session rows and the retained replica, and the
PostgreSQL backup and restore integrations, stay where part 3a's Later
parts puts them. Live cut-over and multi-instance fencing are dropped
([Offline cut-over](#offline-cut-over-no-live-fencing)).

## Open questions for the owner

1. **Part 3a's fences under an offline cut-over.** Fence 1 (a `stat` of the
   marker in every file transaction, and `fenced()` checks in every cached
   `SessionStore` entry) and Fence 2 (an `authority` read in every
   PostgreSQL session transaction) only matter for an instance the operator
   failed to stop. Without them, such an instance's writes after the
   cut-over are not refused at write time; they surface later as a replica
   that changed outside the scripts (`backups`). Keep them as a safety net,
   or drop them to keep the build smaller?
2. **Database in the digest.** `scope_digest` covers schema and scope only.
   Adding the database name would catch a `sessions_dir` shared by two
   databases with the same schema and scope, but makes every marker
   foreign after a dump is restored into a database with another name.
   Leave it out?
3. **Marker restore at boot.** `rows-restore-markers` writes markers into a
   new or emptied `sessions_dir` without an operator step. Acceptable, or
   should that boot refuse and name the migration script, as it does when
   the directory holds files?
