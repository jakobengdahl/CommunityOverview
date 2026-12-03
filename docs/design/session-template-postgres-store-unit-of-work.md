# Sessions and templates in PostgreSQL, part 2b: unit-of-work commit and failure semantics

**Status:** Design (target state). Build items 14 and 16 are implemented,
and of item 15 the unit's rollback and unknown-outcome paths. Copy
insertion's except block without statements waits for part 2a's item 7
(copy insertion in one unit), so tests 20-22 drive copy insertion's shape
through `unit_of_work()` directly. The unit's undos and graph evidence are
held by `GraphStorage` for the open unit, not on the binding.
**Date:** 2026-12-01
**Scope:** Open-source core only.
**Part of:** [Sessions and templates in the graph's PostgreSQL database](session-template-postgres-store.md)
(part 1: overview, schema and write rules).
**Builds on:** [part 2a: locking, connections and joined transactions](session-template-postgres-store-locking.md).
Part 2a's binding, lazy checkout, spent mark, setup statements, joined layer
calls, lock order, pool sizing and the unit's entry, thread and connection
rules ([Unit of work](session-template-postgres-store-locking.md#unit-of-work))
apply here unchanged. Its after-commit rule applies too, except on an
unknown `COMMIT` outcome whose evidence proves the commit (F23). Part 2a
leaves the unit's commit and failure semantics to this document; where
part 1's [Unit of work](session-template-postgres-store.md#unit-of-work)
summary or part 2a differs, this document holds, and
[Settled findings](#settled-findings) lists every difference.

Line references are to `main` at the commit that added this document. Paths
without a directory are under `backend/core/`, except `templates.py`,
`service.py` and `mutations.py`, which are under `backend/service/`.

## What part 2b decides

How a transaction owner, and above all a `unit_of_work()`, ends:

1. when the unit commits, and what holds `_last_write` until then
   ([`_last_write` inside a unit](#_last_write-inside-a-unit));
2. what a failed joined graph batch does to the transaction, and which
   error it raises ([Failed joined batch](#failed-joined-batch));
3. how a rollback-only owner exits
   ([Rollback-only exit](#rollback-only-exit));
4. how copy insertion recovers from an exception inside its unit
   ([Copy insertion on an exception](#copy-insertion-on-an-exception));
5. how an unknown `COMMIT` outcome is resolved
   ([Unknown `COMMIT` outcome](#unknown-commit-outcome));
6. the spent mark and the after-commit callbacks on each of those exits
   ([Every owner's exit](#every-owners-exit)).

## Requirements

Carried forward from the review of the combined part 2. Any design here
must keep them.

| # | Requirement | Why |
|---|---|---|
| R1 | `_last_write` stays pending until the unit ends: its commit, its rollback, or, on an unknown outcome, the end of the evidence read. | Completed earlier, the lock-free `get_related_nodes` would ask a store that lacks the unit's uncommitted rows, and on the unit's own thread would need a second pooled connection. |
| R2 | A failed joined batch marks the transaction rollback-only. | The batch can raise after writing rows. Without the mark, an owner whose body went on would commit a partial batch that memory no longer holds. |
| R3 | The unknown-outcome path never sets `_resync_pending`; a still-unknown outcome re-reads the graph only. | `_resync_pending` makes the next write re-issue the whole graph over a store another writer may be committing to. The re-read already brings memory in line with the store. |
| R4 | A failed joined batch raises `EntityRevisionConflict` and `ExternalChangeRefused` as themselves, and every other failure as `GraphWriteFailed`. | Callers tell them apart today (`storage.py:1478-1489`, `:3496-3504`; `mutations.py:259-262`). |

## Settled findings

Numbered after part 2a's F1-F17.

| # | Finding | Settlement |
|---|---|---|
| F18 | Part 1 decides a unit's unknown `COMMIT` on the graph write's `read_write_evidence` ([part 1](session-template-postgres-store.md#unit-of-work)). A copy insertion into a staged session writes no graph row, so that evidence would be empty, and a unit with several graph batches has several tokens | The session row the unit saved is the evidence; `read_write_evidence` serves only a unit that saved no session ([Unknown outcome](#unknown-commit-outcome)). |
| F19 | Inside a unit, `_commit` set `_last_write` to a completed result, so a lock-free `get_related_nodes` asked a store without the unit's uncommitted writes, on a second connection when on the unit's thread | R1 ([`_last_write`](#_last_write-inside-a-unit)). |
| F20 | A joined batch that raised after writing rows marked the binding rollback-only only on a deadlock, so a body that went on let the owner commit a partial batch | R2: any failed joined batch marks the binding rollback-only, and a rollback-only owner rolls back and raises at exit even when its body returned ([Failed joined batch](#failed-joined-batch), [Rollback-only exit](#rollback-only-exit)). |
| F21 | The unknown-outcome path set `_resync_pending` | R3. |
| F22 | A failed joined batch was said to raise `GraphWriteFailed` for every error, and `add_nodes`' `persist_landed` was said to carry the dangling-edge refusal to the insertion | R4. The refusal leaves `GraphStorage.add_nodes` through its own re-raise (`storage.py:3496-3504`), not `persist_landed`, and `mutations.add_nodes` turns it into a result (`mutations.py:259-262`), so it never leaves copy insertion's unit as itself. That is why R2 holds for every failure, not only for one a caller swallowed by mistake. |
| F23 | Part 2a drops every after-commit callback on an unknown outcome and leaves the unit's evidence read to part 2b | For a unit whose evidence proves the commit, the held callbacks run except the bus publishes of the sessions it wrote, which eviction's `resync` replaces; memory already holds the graph writes, and their events, history included, would otherwise never be emitted. Every other unknown outcome drops them, as part 2a states ([Unknown outcome](#unknown-commit-outcome)). |
| F24 | Judged across batches with `_resolve_failed_write`'s rules (`storage.py:1626-1634`, `:1668-1670`), a key the unit created and then deleted is absent before and after a landed `COMMIT`, so it counted as unchanged; a landed unit with no surviving upsert token was judged not landed and its committed events and history dropped | A key absent before the unit whose last write is a delete is left out of both proofs, and an empty remainder proves no absence ([Unknown outcome](#unknown-commit-outcome)). |
| F25 | Part 1 holds a unit's in-memory graph changes as after-commit callbacks ([part 1](session-template-postgres-store.md#unit-of-work)) | Each joined batch changes memory when it runs and registers its `_Undo`; a rollback runs the undos, and an unknown outcome runs them or re-reads the graph as its evidence decides ([Failed joined batch](#failed-joined-batch), [Copy insertion on an exception](#copy-insertion-on-an-exception), [Unknown outcome](#unknown-commit-outcome)). Part 2a's binding already holds that undo ([The binding](session-template-postgres-store-locking.md#the-binding)) and leaves its semantics here, so the difference is with part 1 only. |
| F26 | Any `COMMIT` the server answered with an error counted as rolled back, though a `FATAL` answer can follow a `COMMIT` that committed locally, and `refused_outright` treats only listed SQLSTATE classes as having applied nothing | Only an `ERROR`-severity answer with a known-rollback SQLSTATE (a refusal class, `40001` or `40P01`) on a usable connection rolls back; everything else is unknown and reads the evidence ([Unknown outcome](#unknown-commit-outcome)). |

## Current state the design relies on

- **`_commit` waits for its write on the I/O worker.** On a store that
  assigns revisions it submits `_do_apply` with a fresh write token, sets
  `_last_write` to that future and blocks on it (`storage.py:1472-1477`).
  `EntityRevisionConflict` undoes memory and re-raises;
  `ExternalChangeRefused` re-raises; a refusal that provably applied
  nothing (`refused_outright`, `storage_backends.py:524-529`) undoes memory
  and raises `GraphWriteFailed`; anything else goes to
  `_resolve_failed_write` (`storage.py:1478-1490`).
- **`_resolve_failed_write`** reads `read_write_evidence` twice
  (`storage.py:1602-1686`) on a pooled connection
  (`postgres_backend.py:2083`). Every upserted entity carrying the token
  proves the write landed; every entity unchanged in both readings proves
  it did not, and memory is undone; otherwise it re-reads the graph
  (`load(bootstrap_if_missing=False)`, `storage.py:1676-1683`) and raises
  `GraphWriteOutcomeUnknown`. It never sets `_resync_pending`.
- **The batch is one transaction that can raise after writing.**
  `_apply_batch_once` (`postgres_backend.py:1617-1667`) verifies
  conditions and incident edges, writes each operation (`_apply_one`), then
  runs `_refuse_dangling_edges_on_create` (`:1660`), which raises
  `EntityRevisionConflict` from Python (`:1754-1789`) after rows were
  written, and finally issues the graph `pg_notify` in the same transaction
  (`_announce`, `:1666`, `:2795-2810`). Today the batch's own transaction
  rolls those rows back; joined, it has none of its own.
- **The traversal guard.** `get_related_nodes` (`storage.py:3030-3132`)
  takes no lock and asks the store only when `_store_traversal_is_current()`
  (`:3134-3151`): the last write is done and `_resync_pending` is false.
  The store traversal checks out its own connection
  (`postgres_backend.py:1209`); if it raises, the walk answers
  (`storage.py:3064-3067`).
- **Errors become results above `GraphStorage`.** `GraphStorage.add_nodes`
  re-raises `EntityRevisionConflict`, `GraphWriteFailed` and
  `GraphWriteOutcomeUnknown` from its main commit (`storage.py:3496-3504`);
  any other exception, `ExternalChangeRefused` included, reaches
  `except Exception` (`:3505-3507`), which persists what landed through
  `persist_landed` (a second `_commit`, `:3290-3307`) and returns a failed
  result. `mutations.add_nodes` turns the three re-raised errors into a
  result (`mutations.py:259-262`): an `EntityRevisionConflict` goes to
  `_create_conflict_result` (`:114-129`), which drops the revision and
  keeps the code `entity_revision_conflict`; the other two go to
  `write_error_result` (`:95-111`). Both build the result through
  `write_error_result`, so the `error` field is the exception's `code`.
  Copy insertion reads only `success` and that code, and raises
  `_CopyRefused` (`templates.py:1277-1285`).
- **`ExternalChangeRefused`** is raised at a backend that reports a change
  from the thread a write runs on (`storage_backends.py:543-551`). The guard
  compares with the I/O worker's thread id (`storage.py:533`, `:639-640`,
  `:2393-2406`).
- **Graph events are emitted after the write** (`storage.py:3452-3487`),
  through `_emit_event` (`:952-975`), which records history, then calls the
  system listeners, then dispatches (`storage_events.py:45-46`).
- **Copy insertion's compensating path.** On any exception after the graph
  write it restores the session and ring, re-persists the session, deletes
  the created nodes or discards the staged entries, and re-raises
  (`templates.py:1298-1345`). The response is built inside the `ExitStack`
  (`:941-947`, `:1350-1358`), so a raise from the `ExitStack`'s exit
  replaces it, and every other exception answers `storage_error`
  (`:1369-1371`).

## `_last_write` inside a unit

Inside a unit, `GraphStorage._commit` runs its batch on the calling thread
(part 2a) and gets the revisions back at once. It still sets `_last_write`,
to a future that the unit resolves, not to a completed one. The unit
resolves it once its outcome is decided and memory matches it, and before
any after-commit callback runs:

- after `COMMIT` returns;
- after a rollback, once the registered in-memory undo has run;
- on an unknown outcome, once the evidence read has decided it and the undo
  or the graph re-read it calls for has run.

So `_store_traversal_is_current()` is false for the whole unit, and
`get_related_nodes` answers from the in-memory walk, which already holds
the unit's writes. That is the state today between a write's submission
and its landing. A store answer instead would lack the unit's uncommitted
rows. On the unit's own thread the traversal's checkout
(`postgres_backend.py:1209`) would also be a second checkout by the
store-lock holder, which part 2a's checkout helper refuses and its
instrumentation reports; the walk would answer only by way of that failure
(`storage.py:3064-3067`). Every later batch in the same unit replaces
`_last_write` with the same pending future. Nothing else sets it while the
unit is open: every other write needs lock 3, which the unit's caller holds.

The future always resolves with a result, never an exception: the guard
reads only `done()` and `_resync_pending`, and the write's outcome reaches
the caller through the unit's exit.

## Failed joined batch

`_apply_batch_once` joins the bound connection without its retry loop and
without a savepoint (part 2a). **Any** exception out of a joined batch marks
the binding rollback-only, not only a deadlock:

- a Python-level refusal such as the dangling-edge check
  (`postgres_backend.py:1660`) leaves the PostgreSQL transaction usable
  with the batch's earlier rows written in it;
- a statement error aborts the PostgreSQL transaction, and PostgreSQL
  answers a later `COMMIT` of an aborted transaction with a rollback, so
  without the mark an owner would report a commit that did not happen.

A savepoint per batch was rejected. It would let the owner commit the rest
of the unit after a failed batch, such as a session row whose op names
nodes that were never stored.

`GraphStorage._commit` inside a unit:

1. runs the batch on the bound connection;
2. on success, stamps the revisions, registers its `_Undo` with the binding
   (`storage.py:369-387`), and leaves the write's events to its caller,
   which registers them as after-commit callbacks
   ([Every owner's exit](#every-owners-exit));
3. on failure, marks the binding rollback-only, undoes memory for this
   batch at once and does not register its undo, then raises.

A joined batch that raised has certainly not committed: nothing commits
before the owner. So `_commit` does not call `_resolve_failed_write` and
reads no evidence, which would need a second connection. The error keeps
today's types (R4):

- `EntityRevisionConflict` is raised as itself, after the undo;
- `ExternalChangeRefused` is raised as itself, after the undo (today it is
  raised without one, `storage.py:1481-1482`, because the write may have
  landed (`storage_backends.py:543-551`); a joined batch never has);
- any other failure, a refusal or not, is raised as `GraphWriteFailed`.
  `GraphWriteOutcomeUnknown` never comes out of a joined batch.

A `_commit` on a binding that is already rollback-only runs no statement:
it undoes memory and raises `GraphWriteFailed`. `add_nodes` reaches that
case when its main commit raised `ExternalChangeRefused`, which takes its
`except Exception` path and `persist_landed`'s second `_commit`
(`storage.py:3505-3507`, `:3290-3307`).

**`ExternalChangeRefused` inside a unit.** The guard
(`storage.py:2393-2406`) compares the reporting thread with the I/O
worker's. Inside a unit the batch runs on the unit's thread, so the guard
also refuses a report from a thread that has a unit open. Without that, a
backend reporting from inside `apply_batch` would re-enter `GraphStorage`'s
`RLock`, which that thread holds, and refresh memory in the middle of the
unit.

`mutations.add_nodes` answers `EntityRevisionConflict` and
`GraphWriteFailed` as a failed result (`mutations.py:259-262`), and
`GraphStorage.add_nodes` has already turned `ExternalChangeRefused` into a
failed `AddNodesResult` (`storage.py:3505-3514`). Copy insertion raises
`_CopyRefused` with today's mapping (`templates.py:1277-1285`), so the unit
exits with that exception and rolls back. The rollback-only mark is what keeps the write
from committing when a body, like `mutations.add_nodes`, turns the failure
into a value and goes on.

## Rollback-only exit

When the binding is rollback-only at the owner's exit, the owner rolls
back instead of committing:

- if its body raised, that exception propagates unchanged;
- if its body returned, the owner raises: `GraphWriteFailed` when a failed
  joined graph batch set the mark, `SessionStoreError` when a joined layer
  or session statement did (part 2a,
  [Joined layer calls](session-template-postgres-store-locking.md#joined-layer-calls)).

So a failure a caller turned into a value still fails the operation. Copy
insertion answers both with `storage_error` (`templates.py:1369-1371`);
the response it built inside the `ExitStack` is discarded.

## Copy insertion on an exception

With the capability, the insertion's except block (`templates.py:1298-1345`)
issues no statement. The transaction is about to roll back, so it neither
re-persists the session, deletes the created nodes nor discards staged
entries. It restores the in-memory session and ring from the saved copy,
with part 1's `source` guard, and re-raises. Without the capability the
block stays as it is, plus part 1's never-silent residue report.

The unit then exits with the exception, inside the `ExitStack` and so
still under locks 1-3:

1. it rolls back and marks the binding spent;
2. it runs the registered `_Undo`s in reverse registration order, under
   lock 3;
3. it resolves `_last_write`;
4. it drops the after-commit callbacks, and part 2a's rollback eviction
   evicts every session persisted in the transaction (the thread already
   holds `SessionStore._lock`, so it re-enters it).

The `ExitStack` then exits the template and session `transaction()`
contexts, which commit nothing (spent), and releases lock 3 and then locks
2 and 1. The insertion answers as it does today for the original error.

A deadlock or serialization failure inside the unit is a failed joined call
like any other: the unit rolls back and the insertion answers
`storage_error`, part 1's failed-write answer (part 2a,
[open question 3](session-template-postgres-store-locking.md#open-questions-for-the-owner)).

## Unknown `COMMIT` outcome

A `COMMIT` counts as rolled back only when the server answered it with an
`ERROR`-severity error whose SQLSTATE is known to roll back - a
class in `REFUSAL_SQLSTATE_CLASSES` (`storage_backends.py:521`), which a
deferred constraint raises at `COMMIT`, or exactly `40001` (serialization
failure) or `40P01` (deadlock); not class `40` as a whole, since `40003`
(statement completion unknown) leaves the outcome unknown - and the connection is
still usable afterwards. Only then does the unit take the rollback path
above. Every other failed `COMMIT` is unknown: no answer (the connection
was lost during it), a `FATAL` or `PANIC` answer, a broken connection or
an error with no SQLSTATE. The server can send `FATAL` for a `COMMIT`
that already committed locally, for example an administrator shutdown
(`57P01`) of a backend waiting for synchronous replication, so a rollback
on that answer would undo committed rows in memory and drop their events.
This is the rule `refused_outright` (`storage_backends.py:521-529`)
applies to a single write today (`storage.py:1482-1490`): only the listed
classes count as having applied nothing, and anything else reads the
evidence. For an unknown `COMMIT`:

1. the connection is discarded, the binding is cleared and marked spent;
2. the evidence is read twice, as `_resolve_failed_write` reads it, on a
   fresh checkout outside any transaction (part 2a: `read_write_evidence`
   never joins), while the caller still holds locks 1-3 and no
   connection;
3. the outcome is applied, `_last_write` resolved and the callbacks run or
   dropped as below, before the unit's exit returns or raises.

**Evidence.**

- *The unit saved a session row.* Each such row is read by key, without the
  advisory key. Versions come from a sequence and are never reused (part
  1), so the version the unit's last save of a row returned is unique to
  the unit. Every saved row at that version proves the commit. Every saved
  row still at the base version its first save in the unit was conditioned
  on in both readings proves no commit, because a landed commit moves a
  row off its base version for good. An inserted row (base: absent) has no
  such proof: a row missing in both readings looks the same whether the
  insert never landed or landed and another instance then deleted it.
  Anything else, a third version or a missing row, inserted or not, proves
  nothing: the advisory keys were released with the lost connection, so
  another instance may have updated or deleted the row after a commit that
  landed. The outcome is *still unknown*. So a unit that only inserted
  session rows can prove a commit but never its absence.
- *The unit saved no session row.* `read_write_evidence` over the union of
  the unit's graph keys, judged as `_resolve_failed_write` judges one batch
  (`storage.py:1625-1670`), with each key judged against the last batch in
  the unit that wrote it: the unit commits atomically, so an entity a later
  batch overwrote carries that batch's token, never the earlier one's. Every
  key whose last write is an upsert carrying that write's token proves the
  commit. A key absent before the unit whose last write in the unit is a
  delete proves nothing either way: it is absent whether or not the unit
  landed, so it is left out of both proofs, which a single batch never
  needs because it writes each key once. Every remaining key unchanged
  from before the unit (its value before the unit's first write of it) in
  both readings proves none; if no key remains, nothing proves none.
  Anything else is still unknown.

**Outcome.**

- *Landed.* Memory already holds the unit's writes. `_last_write` resolves
  and the held callbacks run, except the publishes on the bus of a session
  the unit wrote (its staged events and op publish): that session is
  evicted (part 1), and its subscribers get `resync` instead. The unit
  exits normally, so the insertion answers success.
- *Not landed.* The registered `_Undo`s run, `_last_write` resolves, the
  callbacks are dropped, the sessions are evicted, and the unit raises
  `GraphWriteFailed`. The insertion answers `storage_error`.
- *Still unknown.* The `_Undo`s do not run: `GraphStorage` re-reads the
  graph (`load(bootstrap_if_missing=False)`, as `storage.py:1676-1683`),
  `_last_write` resolves, the callbacks are dropped, the sessions are
  evicted, and the unit raises `GraphWriteOutcomeUnknown`. The insertion
  answers `storage_error`. `_resync_pending` is not set (R3).

A failed evidence read counts as still unknown, as in
`_resolve_failed_write`. The re-read runs with the binding spent and no
connection held, so its checkout is a call outside any transaction, and it
submits nothing to the I/O worker (`bootstrap_if_missing=False`).

## Every owner's exit

Part 2a marks the binding spent when any owner commits or rolls back. Part
2b applies the mark on every exit of every owner, failed ones included:
the unit, and an outermost `transaction()` that owns its database
transaction (the staged write path, `service.py:165-169`;
`_creating_session`, `session_manager.py:990-997`; `save_template`,
`templates.py:614-618`; `TemplateStore.save` and `delete`,
`template_store.py:304-337`; `ShapeLibrary._mutate`,
`shape_library.py:369-396`; reference insertion).

| Exit | Database | Binding | After-commit callbacks | Sessions |
|---|---|---|---|---|
| Commit | committed | spent once `COMMIT` returns and the connection is back in the pool | run in order | kept |
| Rollback (body raised) | rolled back | spent after the rollback | dropped | evicted (part 2a) |
| Rollback-only, body returned | rolled back | spent after the rollback | dropped | evicted; the owner raises |
| `COMMIT` refused: `ERROR` severity, known-rollback SQLSTATE (refusal class, `40001`, `40P01`), connection usable | rolled back | spent | dropped | evicted |
| Unknown outcome: no answer, `FATAL`/`PANIC`, broken connection or no SQLSTATE | unknown | spent once the connection is discarded | unit: per the evidence; other owners: dropped | evicted |

The mark comes first on every row. Everything after it, the in-memory
undo, the evidence read, the graph re-read, the evictions and the
callbacks, then runs with no connection bound: a statement it issues runs
as a call outside `transaction()`, and the still-open `transaction()`
contexts around a unit bind nothing and commit nothing when they exit.
Only a unit reads evidence; another owner wrote no graph rows and holds no
in-memory graph state, so evicting its sessions is enough (part 1).

**After commit only.** Nothing a client or another component observes
leaves before the commit:

- the graph's `pg_notify` from a joined batch (`postgres_backend.py:1666`)
  and the session channel's notify are part of the owner's transaction:
  delivered at `COMMIT`, discarded on rollback, delivered to peers if an
  unknown outcome landed;
- inside a unit, `GraphStorage` registers each write's events as one
  after-commit callback per `_emit_event` call, so history, system
  listeners and dispatch (`storage_events.py:45-46`) all see only
  committed writes;
- the session publishes (`before_broadcast`'s staged events, the op
  publish, `on_publish`, `on_staged`) are registered as part 2a states;
- on commit the order is graph events, staged events, op publish (part
  2a), each after `_last_write` resolved, so a listener that traverses
  sees the store answer with the committed rows.

## Test plan

Numbered after part 1's tests 15-19 (part 3). PostgreSQL tests use the
per-test schema convention and skip without a DSN. Each names what it
falsifies.

20. **Traversal inside a unit (R1).** A `get_related_nodes` from inside a
    copy insertion's unit, after its graph write, returns the unit's new
    nodes and checks out no connection, with checkout instrumentation on.
    After the unit commits, `_store_traversal_is_current()` is true; after
    it rolls back, it is true again and the in-memory graph equals the
    database.
21. **Failure inside a unit.**
    - A copy insertion whose session save fails after the graph write, and
      one whose `COMMIT` the server refuses after `_apply_op_sync` returned,
      leave no node, edge or layer entry, fire no graph event, record no
      history, publish no staged event or op, leave the in-memory graph and
      session equal to the database, and issue no statement after the
      rollback on the unit's connection. A second backend on the same
      schema never sees the created nodes.
    - (R2) Inside a unit, a joined batch that writes its nodes and then
      fails on a later statement (a driver error injected after
      `_apply_one`), in a body that catches the `GraphWriteFailed` and
      returns, makes the unit roll back and raise `GraphWriteFailed`: no
      row of the batch and no session change is committed, and a later
      `_commit` in that body runs no statement.
    - (R4) Inside a unit, `GraphStorage.add_nodes` refused by the
      dangling-edge check raises `EntityRevisionConflict`, and the
      insertion's answer equals today's for that conflict; no row of the
      batch and no session change is committed. A joined batch whose
      backend reports a change from the unit's thread raises
      `ExternalChangeRefused`, memory is undone, and the unit rolls back.
22. **Unknown commit outcome.** Drop the connection at a copy insertion's
    `COMMIT`, for a graph target and for a staged target:
    - landed: graph events are published once, the session's subscribers
      receive `resync` and no op, the answer is success, and the next op
      saves without conflict;
    - not landed: memory equals the database, and no event or op is
      published;
    - evidence unreadable, or landed and a second backend updated the
      session row before the read, or a unit whose only session save was
      an insert and whose row is missing in both readings: the graph is
      re-read, the `_Undo`s do not run, the session is evicted,
      `_resync_pending` is false (R3) and the answer is `storage_error`;
    - a unit driven directly, saving no session row, in which two
      batches upsert the same entity, with the `COMMIT` landed: the evidence proves the commit
      from the later batch's token on that entity and the outcome is
      landed, not still unknown;
    - a unit driven directly, saving no session row, whose one batch
      creates an entity and a later batch deletes it, with the `COMMIT`
      landed and no other key written: the outcome is still unknown, not
      not landed, so the graph is re-read and the answer is
      `GraphWriteOutcomeUnknown`; with a second, pre-existing entity
      updated and the `COMMIT` not landed, the outcome is not landed;
    - a `COMMIT` that commits and then answers `FATAL` `57P01` (an
      `OperationalError`) takes the evidence path, not the rollback path:
      the `_Undo`s do not run, the outcome is landed and graph events and
      history are emitted; a `COMMIT` answered `ERROR` `23505` (a deferred
      unique constraint) or `40001` on a usable connection takes the
      rollback path and reads no evidence; a `COMMIT` answered `ERROR`
      `40003` and an error with no SQLSTATE take the evidence path.

    In each case the evidence read and the re-read run with no connection
    bound before them, and the statement log shows no `BEGIN` or advisory
    lock between the lost `COMMIT` and the `ExitStack`'s exit other than
    those reads' own.

## Build tasks

Numbered after part 1's tasks 10-13 (part 3). They follow part 2a's tasks
5 and 6; part 2a's task 7 (copy insertion in one unit) waits for them.

14. The pending `_last_write` resolved at unit exit. `_commit`'s joined path:
    registered `_Undo`, events held as after-commit callbacks, rollback-only
    on any failed batch with the R4 error types, no statement on a
    rollback-only binding. The external-change guard extended to the unit's
    thread. The raising rollback-only exit, and the spent mark on every exit
    of every owner.
15. The unit's rollback path and the unknown-outcome path: session-row and
    graph evidence, landed / not landed / still unknown, the graph re-read
    without `_resync_pending`. Copy insertion's except block without
    statements under the capability.
16. Tests 20-22.

## Open questions for the owner

1. **Landed unknown outcome answers success.** When the evidence proves the
   commit, the insertion answers success and the session is evicted, as
   `_resolve_failed_write` completes a landed graph write today. Part 2a
   answers a creation's unknown outcome with `storage_error` either way.
   Keep the two different, or answer `storage_error` here too?
2. **Re-read under locks 1-3.** A still-unknown outcome reloads the whole
   graph while the insertion holds the session and graph locks, so every
   session and graph writer on the instance waits for the load. Today's
   `_resolve_failed_write` already does this under lock 3. Acceptable, or
   should the re-read be deferred until the locks are released?
3. **Dangling-edge conflict answer.** Copy insertion answers a refused
   create (`entity_revision_conflict`) with `invalid_request`, since the
   code is not in `ERROR_STATUS` (`templates.py:524-543`, `:1277-1285`).
   This spec keeps that. Should it answer `revision_conflict` (409) in the
   same build?
