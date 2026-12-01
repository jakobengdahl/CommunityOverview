# Sessions and templates in PostgreSQL, part 2: locking, connections and joined transactions

**Status:** Design (target state). Nothing here is implemented yet.
**Date:** 2026-12-01
**Scope:** Open-source core only.
**Part of:** [Sessions and templates in the graph's PostgreSQL database](session-template-postgres-store.md)
(part 1: overview, schema and write rules). This document specifies part 2,
which part 1 summarizes in its "Part 2 design" section. Part 1's schema and
write rules apply here unchanged. Where part 1's part 2 summary differs, this
document holds; [Settled findings](#settled-findings) lists every difference.
**Builds on:** [PERSISTENCE_BACKENDS.md](../PERSISTENCE_BACKENDS.md),
[SESSION_OVERLAY_CONTRACT.md](../SESSION_OVERLAY_CONTRACT.md),
[TEMPLATES_CONTRACT.md](../TEMPLATES_CONTRACT.md),
[MULTI_USER_SESSIONS_DESIGN.md](../MULTI_USER_SESSIONS_DESIGN.md).

Line references are to `main` at the commit that added this document. Paths
without a directory are under `backend/core/`, except `templates.py`,
`service.py` and `staging.py`, which are under `backend/service/`.

## What part 2 decides

Part 1 moves the session and template documents into the graph's PostgreSQL
schema and fixes the statements and conditional-write rules. Part 2 decides
how those statements share connections and transactions with each other and
with the graph and layer-store writes:

1. how a `transaction()` and the protocol methods outside one obtain their
   connection, and who issues the transaction's setup statements
   ([Transactions and connections](#transactions-and-connections));
2. the global lock order and why it cannot deadlock
   ([Lock order](#lock-order-and-deadlock-avoidance));
3. pool sizing ([Pool sizing](#connection-pool-sizing));
4. when events, op broadcasts and notifications are sent
   ([After commit only](#after-commit-only-broadcasts-and-notifications));
5. layer writes and `retire()` on the session-creation paths
   ([Session creation](#session-creation-layer-writes-and-retire));
6. the unit of work that makes copy insertion one transaction
   ([Unit of work](#unit-of-work));
7. the order of the shape library's writes
   ([Shape library](#shape-library-write-ordering));
8. behaviour across instances
   ([Multi-instance behaviour](#multi-instance-behaviour)).

## Settled findings

The review of the combined spec left these open for part 2. Each is
settled in the section named.

| # | Finding | Settlement |
|---|---|---|
| F1 | Joined calls must not issue `SET TRANSACTION` (PostgreSQL rejects it after any statement) | Only the connection's *opener* issues the isolation level and scope binding, as its first two statements; joined `_apply_batch_once` and `_run_layer` start at their first data statement ([Setup statements](#setup-statements-are-issued-once)). |
| F2 | Isolation level of a backend method's own or joined transaction | `READ COMMITTED`, set by the opener; a joined call inherits it and never sets one ([Setup statements](#setup-statements-are-issued-once)). |
| F3 | The "at most one pooled connection" claim, and the pool default (5) and minimum (2) derived from it | The claim is restated as an instrumented invariant of the store-lock holder. Deadlock freedom does not depend on pool size; 2 is a liveness floor and 5 keeps the graph's 4 ([Pool sizing](#connection-pool-sizing)). |
| F4 | Lock order of the shape library's lock and `library.lock` | Not leaf locks: lock 9, taken only after locks 4 and 5 or with nothing held, as part 1 already says ([Lock order](#lock-order-and-deadlock-avoidance)). |
| F5 | Session-creation paths that join a shared transaction lose their layer-write deadlock retry and their compensating `retire()` | No retry inside a joined call: a deadlock makes the transaction rollback-only and the create fails. The compensating `retire()` calls are skipped when the creation transaction joins the layer store, since the record and entries roll back with the document ([Session creation](#session-creation-layer-writes-and-retire)). |
| F6 | When graph events, staged events (`before_broadcast`) and op publishes happen | After the owning transaction commits, in registration order; dropped on rollback; on an unknown outcome replaced by eviction. This covers every session transaction, not only the unit ([After commit only](#after-commit-only-broadcasts-and-notifications)). |
| F7 | Part 1 says both that a joined `_run_layer` retries deadlocks per savepoint and that a deadlock aborts the whole unit | One rule for every joined call: a savepoint per call, no retry, rollback-only on deadlock or serialization failure ([Joined layer calls](#joined-layer-calls)). A retry inside a savepoint cannot release locks taken before the savepoint, so it can repeat the cycle. |
| F8 | Part 1 says a whole-graph save "holds lock 3 and lock 6" | The save snapshots under lock 3 and writes on the I/O worker, which holds lock 6 on its own connection and no ordered in-process lock ([Lock order](#lock-order-and-deadlock-avoidance)). |
| F9 | "Assert the template advisory lock is held on a session insert" | Replaced by: every `session_records` INSERT asserts that its connection holds the scope's **session** key. Template transactions take that key first (part 1), so it alone serializes every insert of either kind ([Lock order](#lock-order-and-deadlock-avoidance)). |
| F10 | Test 8's "another instance created that id first" branch is unreachable | Under `READ COMMITTED` and lock 4, `create_with_capacity`'s `get()` sees the committed row before any INSERT. Part 1 already dropped that case from test 8. The branch stays as a backstop with no test of its own; test 14 covers the observable result ([Test plan](#test-plan)). |
| F11 | Test for lock order and pool | Test 9 ([Test plan](#test-plan)). |
| F12 | The binding is per thread, but entity writes and merges run on the I/O worker (`storage.py:1472-1477`, `:4221`), so a unit's graph batch would commit on its own connection and the unit's thread would wait on the worker holding a connection | Inside a unit, `_commit` drains the I/O queue before checkout and then runs its batch on the calling thread; the binding never crosses threads, and no thread waits on the worker while holding a connection. The outside-a-unit guard runs in `GraphStorage` on the calling thread ([Unit of work](#unit-of-work), [Why there is no cycle](#lock-order-and-deadlock-avoidance)). |
| F13 | Part 1 resolves the unit's unknown `COMMIT` on the graph write's `read_write_evidence` | The session row is the primary evidence when the unit saved one: the `row_version` its `UPDATE` returned proves the commit, the base version it was conditioned on proves none, and any other reading is unknown. `read_write_evidence`, with the unit's write token, serves only when no session was saved ([Unit of work](#unit-of-work)). |
| F14 | Inside a unit `_commit` set `_last_write` to a completed result, so a lock-free `get_related_nodes` traversed a store without the unit's uncommitted writes, on a second connection from the unit's thread | `_last_write` stays pending until the unit commits or rolls back, so traversals inside a unit use the in-memory walk ([Unit of work](#unit-of-work)). |
| F15 | A joined batch that raised after writing rows marked the binding rollback-only only on deadlock, so a caller that swallowed the error let the owner commit a partial batch | Any failed joined batch marks the binding rollback-only, and a rollback-only unit rolls back and raises at exit even when its body returned ([Unit of work](#unit-of-work)). |

## Current state the design relies on

- **The file backend locks every call.** `FileSessionPersistenceBackend.load`,
  `save` and `delete` each enter `transaction()` (`session_store.py:572`,
  `:584`, `:625`). `list_ids` and `list_meta` take no store lock
  (`:629-660`). `transaction()` takes the backend's `RLock`, then the
  `.sessions.lock` `flock`; nested entries only count depth
  (`session_store.py:536-554`).
- **`SessionStore` calls the backend outside `transaction()`.** `persist`,
  `persist_snapshot`, `rename` and `delete` hold only `SessionStore._lock`
  (`session_store.py:1105-1146`). `writing()` holds `transaction()` and the
  leaf `_writers_lock` only while it registers the writer (`:1158`).
- **Paths that open the session transaction and then the template one.**
  `_creating_session` (`session_manager.py:991-997`), `save_template`
  (`templates.py:614-618`), `update_template` (`templates.py:788-792`),
  copy insertion (`templates.py:941-947`), and the shape library's
  `usage_snapshot` and `_mutate` (`shape_library.py:207`, `:373`).
- **Paths that hold the session transaction and take the graph write
  lock.** The staged write path (`service.py:165-169`) and copy insertion
  (`templates.py:942-946`, which also takes `node_lifecycle_lock`).
- **The graph backend's writes open their own transaction.**
  `_apply_batch_once` and `_run_layer` each check out a pooled connection and
  open with `SET TRANSACTION ISOLATION LEVEL READ COMMITTED` and
  `_bind_scope` (`postgres_backend.py:1617-1630`; `_layer_transaction`,
  `:2188-2190`; `_run_layer`, `:2245-2256`). Both retry `DeadlockDetected` by
  re-running the whole transaction (`:1591-1598`, `:2254-2256`).
- **Layer calls made under a session transaction today.** `_new_id`'s and
  `_refuse_retired`'s `staged_status` (`session_store.py:946-952`,
  `:958-962`), the `on_allocate` callbacks (`record_staged`, `stage`, and
  `retire` on failure; `session_manager.py:1010-1019`, `:1106-1145`,
  `:1244-1246`), `save_template`'s `staged_status` (`templates.py:626-628`),
  copy insertion's `is_retired` and `staged_status` (`templates.py:956-968`),
  and the layer writes of the staged write path.
- **Broadcasts happen before the enclosing transaction ends.**
  `_apply_op_sync` publishes after `writing()` exits but on the calling
  thread (`session_manager.py:3275-3285`), which is still inside the caller's
  session transaction for copy and reference insertion
  (`templates.py:941-947`, `:1286`, `:1347`). `stage_graph_change` publishes
  at `session_manager.py:1532-1535`, inside the staged write path's
  transaction. `create_with_capacity` calls `on_publish` inside its
  transaction (`session_store.py:1030-1031`; `publish_initial`,
  `session_manager.py:1298-1308`). The shape library's invalidation already
  runs after its transaction (`shape_library.py:396-402`).
- **Graph failure resolution reads evidence on a second connection.**
  `_resolve_failed_write` calls `read_write_evidence`
  (`storage.py:1603-1686`), which checks out a pooled connection
  (`postgres_backend.py:2083`).
- **Entity writes and merges run on the I/O worker, not the caller.**
  `GraphStorage._commit` submits `_do_apply` to the single I/O worker and
  blocks on `future.result()` (`storage.py:1472-1477`); `_persist`
  (`:2251`) and `merge` (`:4221-4232`) do the same. So `apply_batch` and
  `_apply_batch_once` run on the worker thread, while the caller waits
  holding whatever it holds. Every graph write is submitted under the write
  lock, and the worker never takes it (`storage.py:537-542`, `:1743-1749`).
  Layer writes are not submitted: `stage` and `record_staged` reach
  `_run_layer` on the calling thread (`staging.py:420`,
  `session_manager.py:1128`).
- **Whole-graph saves.** `GraphStorage.save` snapshots under `_lock`, which
  is the write lock (`storage.py:1699`, `:4084-4089`), and writes on the
  single I/O worker (`storage.py:534-535`). On PostgreSQL that write is
  `save_graph_data` (`postgres_backend.py:1364`), which takes `SAVE_LOCK_KEY`
  exclusively (`:1394-1397`).
- **Pool.** `ConnectionPool(min_size=0, max_size=pool_size)`
  (`postgres_backend.py:400`), default size 4 (`:198`), plus one listening
  connection outside the pool (`:182-197`). psycopg's default checkout
  timeout applies, since the pool is built without one.

## Transactions and connections

### The binding

One per-thread object, the **binding**, is owned by the graph backend and
shared by both session backends and `unit_of_work()`. It holds:

- the connection, once checked out;
- the advisory keys taken on it (`session`, `template`);
- whether the database transaction was opened and by which context (its
  **owner**);
- the after-commit callbacks
  ([After commit only](#after-commit-only-broadcasts-and-notifications)) and
  the registered in-memory undo ([Unit of work](#unit-of-work));
- part 1's pending `remembered` changes;
- a **rollback-only** flag.

Because it is per thread, a statement joins only when it runs on the thread
that opened the binding. Layer calls already do. Graph batches do not today
(they run on the I/O worker), so inside a unit `_commit` runs its batch on
the calling thread instead ([Unit of work](#unit-of-work)). The binding is
never handed to another thread.

### Store lock and lazy checkout

The session and template backends of one instance share one `RLock`, the
*store lock* (part 1, [The backends](session-template-postgres-store.md#the-backends)).
`transaction()` on either backend takes the store lock and records the
kind it opened. It checks out nothing. The first statement issued on the
thread while the store lock is held checks out one connection. The
**owner** of the database transaction is then the open `unit_of_work()`
if there is one, else the outermost open `transaction()` on the thread,
never a nested context that happened to issue the statement (a `get()`
inside `create_with_capacity` does not commit it). Before that statement
runs, the connection gets:

1. `BEGIN` and `SET TRANSACTION ISOLATION LEVEL READ COMMITTED`;
2. `_bind_scope` (`postgres_backend.py:1076-1091`);
3. the advisory keys of the kinds whose `transaction()` is open on the
   thread, `session` before `template` (locks 4 and 5 below). A template-only
   transaction takes the `session` key too, as part 1 requires.

A nested `transaction()` on the other kind, entered after checkout, takes
only its key. The owner commits when its context exits. A context that
joined never commits. A `transaction()` that issued no statement, such as
`SessionStore.writing()`'s registration (`session_store.py:1158`), checks
out nothing and commits nothing: it costs only the store lock, which is
all `is_writing` needs, since the writer map is per instance.

### Calls outside `transaction()`

A protocol method called with no `transaction()` open on the thread runs
as one: it takes the store lock, checks out, issues the setup, takes its
kind's key, runs its statement and commits. That matches the file backend,
whose `load`, `save` and `delete` each enter `transaction()`. The op-persist
path (`persist`, `persist_snapshot`) is therefore covered by the same lock
and connection rules. Lock order is kept: these callers hold
`SessionStore._lock` (lock 1) before the store lock (lock 2), as `get()`
does.

### Setup statements are issued once

PostgreSQL accepts `SET TRANSACTION` only before the transaction's first
query, and the advisory locks, the template read and part 1's loads run
first. So:

- `_apply_batch_once` and `_run_layer` check the binding. With a bound
  connection, they check out nothing and open no top-level transaction (a
  joined `_run_layer` runs in a savepoint, see
  [Joined layer calls](#joined-layer-calls)).
  They skip `SET TRANSACTION` and `_bind_scope`, since the opener already set
  the same level and scope (`postgres_backend.py:1629-1630`, `:2189-2190`),
  and start at their first data statement.
- `staged_status`, `load_layer`, `record_staged`, `stage`, `retire` and the
  other layer methods reach the connection only through `_run_layer`, so
  they inherit that rule. So does `staged_status` reached from
  `create_with_capacity` inside a plain `transaction()`.
- `read_write_evidence` never joins: it is called only after the owning
  transaction has ended ([Unit of work](#unit-of-work)).
- `_ensure_schema` (`postgres_backend.py:471`) checks out its own connection
  on first use. The session backend calls it at construction, during boot,
  so a joined call never reaches the migration path. A joined call that
  finds `_migrated` false is a programming error, which the instrumentation
  reports.

The isolation level is `READ COMMITTED` for every owner, the level the
graph's writes already pin. Each statement then reads the rows committed
when it starts, which part 1's `SessionIdTaken` read and conflict checks rely
on. A joined call inherits that level and never sets its own.

### Joined layer calls

A layer call on a bound connection runs `work(conn)` inside a savepoint
(`conn.transaction()` nested, which psycopg issues as `SAVEPOINT`). A
failure there rolls back only that call, as a failed layer call changes
nothing today. Its writes commit or roll back with the owner.

A joined call does not retry. When it raises `DeadlockDetected` or a
serialization failure, the savepoint is rolled back, the binding is marked
rollback-only, and the call raises. A retry inside the savepoint would not
help. Locks the transaction took before the savepoint stay held: the session
advisory lock, an earlier call's record row. The peer in the cycle keeps
waiting on them, so the retry can only re-enter the same cycle. While the
binding is rollback-only, every later statement raises without running. The
owner's exit then rolls back and raises `SessionStoreError` instead of
committing, even when a caller caught the error, so the locks are released
at once and no partial transaction commits.

Such deadlocks need a peer outside the scope's session transactions. Lock 4
serializes every session transaction of a scope across instances, so two
joined transactions of one scope never run at once. The peer is a merge,
discard, purge or entity write that is not under lock 4. Every layer write
takes the record row first, then the entry rows (`postgres_backend.py:2328-2332`,
`:2210-2219`), and graph writes take lock 6 before rows. The remaining
cycles are entity-row orders, which PostgreSQL detects. The peer's own
transaction keeps its existing retry (`:1591-1598`, `:2254-2256`).

### Graph writes join only inside a unit

`_apply_batch_once` joins the binding only inside `unit_of_work()`. A graph
write issued on a thread whose binding holds a connection outside a unit is
a programming error. The check runs in `GraphStorage` on the calling
thread, at the entry of `_commit`, `_persist`, `merge` and `save`, before
anything is submitted to the I/O worker: the worker thread never has a
binding, so a check there could not fire. The instrumentation reports it,
and in production it raises before any statement. Graph writes then cannot
become part of a session transaction by accident, nor silently commit on a
separate connection beside one: the graph's in-memory undo and events are
wired to the unit, not to a plain session transaction.

## Lock order and deadlock avoidance

Ordered in-process locks, taken in this order, before any connection, each
only if needed:

1. `SessionStore._lock`;
2. the store lock;
3. the graph `node_lifecycle_lock`, then the write lock (`GraphStorage._lock`,
   `storage.py:519-521`, `:4084-4089`).

Then, on the one connection, at the first statement:

4. the session advisory key of the scope;
5. the template advisory key of the scope;
6. the graph save lock (`SAVE_LOCK_KEY`), shared for entity writes;
7. staged-session record row `FOR UPDATE`, then layer entry rows;
8. entity rows.

Then, only after 4 and 5, or by a thread holding no connection and no
ordered lock:

9. the shape library's `RLock`, then `library.lock`
   (`shape_library.py:63-67`).

Leaf lock: `SessionStore._writers_lock` (`session_store.py:926`). Its holders
only update the writer map (`:1158-1170`, `:1180-1181`, `:1191-1193`) and
never wait for a connection or an ordered lock.

**The rule.** No thread waits on lock 1, 2 or 3 while it holds a pooled
connection. A thread holding the store lock never checks out a second
connection. Lock 9's holder issues statements only on the connection it
already holds, under keys it already holds. These three statements are what
the instrumentation asserts.

**Why there is no cycle.**

- *In-process locks 1-3* are acquired in one order by every path, so they
  form no cycle among themselves.
- *In-process waits against connections.* A thread waiting on the pool holds
  no lock 1-3 that the connection holders need. The store-lock holder never
  waits on lock 1-3 again (it took them first). A graph writer holding lock 3
  never takes lock 1 or 2 (order). The I/O worker holds no ordered lock.
  Lock-free layer reads hold a connection only for plain SQL that waits on no
  row lock. Every connection holder therefore progresses, and a pool wait
  ends.
- *In-process waits on the I/O worker.* A thread blocked on a worker future
  waits for every write queued ahead of it, and those may need a pooled
  connection and lock 6 exclusive. So **no thread waits on the I/O worker
  while it holds a connection.** A unit drains the queue at entry, before
  it checks out, and after checkout runs its graph batch on its own thread
  and submits nothing ([Unit of work](#unit-of-work)). Outside a unit, a
  graph writer waits on the worker holding lock 3 and no connection (the
  guard above refuses a write from a thread with a bound connection). The
  worker itself holds no ordered lock and never takes lock 3, so a drain
  under lock 3 ends. Handing the binding to the worker instead was rejected:
  a whole-graph save queued first-in-first-out ahead of a later batch of the
  unit would wait on lock 6 exclusive behind the shared lock 6 an earlier
  batch of the unit took, while the unit waited on the queue, a cycle half
  of which PostgreSQL cannot see.
- *PostgreSQL locks 4-8* are acquired in the listed order on one connection
  per thread. A cycle among them across instances can only involve row
  orders (7, 8), which PostgreSQL detects and breaks
  ([Joined layer calls](#joined-layer-calls)).
- *Lock 9 across processes.* `library.lock` is a file lock, so it is shared
  by instances that share `sessions_dir` on one filesystem. A thread holding
  it and waiting on lock 4 would deadlock with another instance's lock-4
  holder waiting on it, and PostgreSQL could not see half of that cycle. So
  lock 9 is taken only after 4 and 5. `_mutate` and `usage_snapshot` check
  out at entry, by an explicit `checkout()` on the session backend, before
  their first library read. `save_template` and `update_template` reach the
  library (`capture_template`'s `library.snapshot()`, `templates.py:413`)
  after their first statement. Insertion of either mode reads it
  (`templates.py:1028`) only after its entry checkout: the unit's setup in
  copy mode, an explicit `checkout()` in reference mode. `get_template`
  (`:948`) is not enough, because a profile template issues no load
  (`template_store.py:289-290`), a cached session none either
  (`session_store.py:1071-1073`), and without a layer store neither does
  `is_retired` (`write_modes.py:161-162`), so reference mode would reach
  lock 9 holding locks 1 and 2 and no key. Threads outside any
  transaction (`library_revision`, `session_manager.py:3357-3369`) take
  lock 9 holding nothing else.

**Path audit.** Each path takes every ordered lock before its first
statement. Build task 5 checks the bodies for a later acquisition of locks
1-3 and moves any it finds to the entry.

| Path | In-process, in order | First statement |
|---|---|---|
| `get()`, `create_with_capacity` (`session_store.py:1001`, `:1071-1077`) | 1, 2 | the load or `_new_id` |
| `persist`, `persist_snapshot`, `rename`, `delete` | 1, 2 (own transaction) | the save or delete |
| `writing()` (`session_store.py:1158`) | 2, leaf | none |
| `_creating_session` callers (`session_manager.py:1010`, `:1148`, `:1249`, `:1311`) | 1, 2 | `create_with_capacity`'s first load |
| `TemplateStore.get/list/save/delete` (`template_store.py:285-337`) | 2 | the load |
| `save_template`, `update_template` (`templates.py:614-618`, `:788-792`) | 1, 2 | `holds` / `get`, before lock 9 |
| `usage_snapshot`, `_mutate` (`shape_library.py:207`, `:373`) | (1 when a session is given, part 1), 2 | explicit checkout, then lock 9 |
| staged write path (`service.py:165-169`) | 1, 2, write lock | inside `run` |
| copy insertion (`templates.py:941-947`) | 1, 2, lifecycle, write lock; I/O queue drained | the unit's setup |
| reference insertion (same block, no lock 3) | 1, 2 | explicit checkout, then lock 9 |
| whole-graph save | snapshot under 3; the worker holds none | `save_graph_data`, lock 6 exclusive |

The whole-graph save holds lock 6 exclusively on its own connection while
holding no ordered in-process lock. Part 1's statement that it "holds lock
3 and lock 6" describes two threads. An insertion holding lock 3 and
waiting for lock 6 shared therefore waits for a worker that waits on
nothing it holds.

**Insert assertion.** Every `session_records` INSERT, of either kind,
asserts that its connection holds the scope's session key. Template
transactions take the session key first, so this one key serializes every
insert of the scope across instances. `id_reserved` and the template-id
checks then read a namespace no one else can insert into until commit.

## Connection pool sizing

**Invariant.** Per instance, the thread holding the store lock holds at
most one pooled connection for session, template, layer and (inside a unit)
graph statements. Every other thread that wants session or template work
waits on lock 1 or 2 without a connection. So session work takes one
connection at most, whatever the number of concurrent insertions, creations,
library commits, template reads and op persists.

The pool's other users are:

- one graph writer at a time under lock 3 (when that is not the store-lock
  holder);
- the I/O worker's whole-graph save;
- lock-free layer and graph reads outside any session transaction.

**Deadlock freedom does not depend on the size.** Per
[Why there is no cycle](#lock-order-and-deadlock-avoidance), every
connection holder progresses and none waits on the I/O worker, so a pool
wait ends even at size 1. That holds only because a unit runs its graph
batch on its own thread: were the batch on the worker, the worker would
wait on the pool for the connection the waiting unit holds, and at size 1
the unit would stall until the checkout timeout.

**Liveness floor: 2.** At size 1 a graph writer holding lock 3 waits for the
session holder's connection. That holder's transaction can be long: a
library commit loads every session (`shape_library.py:231-240`), and
`save_template`, `update_template`, `_copy_session`, template insertion
and the library's `_mutate` run authorization hooks inside it (listed in
[open question 2](#open-questions-for-the-owner)). Every graph and staged write
queues behind it and can hit the checkout timeout. With 2, the session
holder and one graph writer never wait on the pool for each other. Boot
refuses `GRAPH_POSTGRES_POOL_SIZE` below 2 when `SESSION_BACKEND=postgres`.

**Default: 5.** Session statements move from files onto the graph pool and
take at most one connection, so the default rises from 4 to 5 when
`SESSION_BACKEND=postgres`, and graph writers keep the four they have today.
The server-wide bound stays `instance_count * (pool_size + 1)`
(`postgres_backend.py:182-189`). `PERSISTENCE_BACKENDS.md` states the new
default, the minimum and that bound.

## After commit only: broadcasts and notifications

**Rule.** Anything a client or another component observes is sent only
after the database transaction that wrote it has committed. This covers
graph events, session op publishes, staged events, `on_publish` and session
or graph `pg_notify`.

- **`pg_notify`** is transactional in PostgreSQL. A notify issued on a bound
  connection (the graph's `_announce`, `postgres_backend.py:2808-2810`, and
  the session channel's notify, part 1) is delivered at commit and discarded
  on rollback, in the order sent. No code is needed beyond issuing it on the
  bound connection.
- **In-process publishes** go through `SessionStore.after_commit(callback)`.
  When the thread's binding has no open database transaction (nothing
  checked out yet, or the owner has already committed), and always on the
  file backend, it runs the callback at once, so file-backed behaviour is
  unchanged. Otherwise it appends the callback to the binding.
  `SessionManager` routes its publishes through it: `_apply_op_sync`'s
  `before_broadcast` and op publish (`session_manager.py:3275-3285`), in that
  order; `stage_graph_change`'s publish (`:1532-1535`); and `create_with_capacity`'s
  `on_publish` (`session_store.py:1030-1031`). The staged write path's
  `on_staged` (`staging.py:435-436`), which schedules
  `_embed_in_background` (`:1190`, `:1251-1256`), is registered the same
  way. Its job reads the layer on another pooled connection (`:1234-1239`,
  `layer_vectors.py:122-129`). Run before the joined `stage` commits, it
  would miss the new entries under `READ COMMITTED` and is never
  re-scheduled; today `stage` commits before scheduling. `GraphStorage` registers its
  held events the same way inside a unit ([Unit of work](#unit-of-work)).
- **On commit**, the owner runs the callbacks in registration order after
  `COMMIT` returns, on the calling thread, before the owner's context
  returns. In-process locks the caller took outside the owner (for copy
  insertion, locks 1-3) are still held, as they are around today's
  publishes. Each runs in its own `try`. A callback that raises is logged, and the
  session it was registered for gets `{"type": "resync"}` on its bus
  (`session_hub.py:138-143`), so subscribers re-snapshot instead of missing
  an op. A raising callback never turns a committed write into an error.
- **On rollback**, the callbacks are dropped.
- **On an unknown `COMMIT` outcome**, the callbacks are dropped and every
  session the transaction wrote is evicted (part 1, eviction also publishes
  `resync`). The [unit of work](#unit-of-work) adds a graph evidence read.

Ordering with the existing deferral: copy insertion collects staged events
in `defer_staged_events` (`session_manager.py:1455-1466`, `templates.py:1268`)
and publishes them in `before_broadcast`. That callback is now itself
deferred until after commit, and the `bus.publish` it makes then runs with
no transaction open, so it runs at once. The resulting order on commit is:
graph events, staged events, op publish.

Part 1 discusses a raising `before_broadcast` running after the op's persist
inside the session transaction (part 1, [Eviction on conflict](session-template-postgres-store.md#eviction-on-conflict)).
On PostgreSQL that callback now runs after commit, so a raise there no longer
rolls back the op. It is logged and followed by `resync`. On the file path,
part 1's text applies unchanged.

## Session creation: layer writes and `retire()`

The four creation paths run inside `_creating_session`: `create_session`,
`_copy_session`, `save_session_view` and `get_or_create`
(`session_manager.py:1010`, `:1148`, `:1249`, `:1311`). Their layer writes,
made from `on_allocate`, join the creation transaction: `record_staged`
(`:1016-1018`, `:1120`, `:1245`) and the copied entries' `stage` (`:1127-1145`).

**Retry.** A joined layer write does not retry
([Joined layer calls](#joined-layer-calls)). A deadlock makes the creation
transaction rollback-only, and the create fails with `SessionStoreError`,
which the REST routes answer as `storage_error`. Nothing of it remains: the
record, the entries and the document roll back together. The client may
retry, and the retry draws a new id. Generated ids are never redrawn inside
one create (part 1).

**`retire()`.** Today's compensation retires a staged record whose document
was never saved:

- in `allocate`, when `assign_access` or `stage` fails
  (`session_manager.py:1114`, `:1144`);
- after `_creating_session` exits with an error (`:1158-1162`, `:1259-1261`).

When the creation transaction joins the layer store (the graph backend
declares `cross_store_transactions`, [Unit of work](#unit-of-work)), these
calls are skipped:

- Inside the transaction they would add writes that the re-raise rolls back
  anyway.
- After it, `retire(require_empty=False)` inserts a retired record when none
  exists (`postgres_backend.py:2338-2352`). After a rollback that would
  create a record for an id that never existed. After an unknown `COMMIT`
  outcome whose commit landed, it would retire a published, complete
  session.

An unknown outcome is therefore left as it landed. Either the document, the
record and the entries all committed, which leaves a complete session that
is listed and evicted from the cache (part 1). Or none of them did. The
create answers `storage_error` in both cases.

`save_session_view`'s second compensation (`session_manager.py:1263-1271`)
runs after the creation committed, when `assign_access` fails. It deletes
the session and retires its record as separate transactions, and stays as
it is. Without the capability (file-backed sessions), every `retire()` call
stays as today.

## Unit of work

`PostgresGraphPersistenceBackend.unit_of_work()` makes the binding's
database transaction one that graph writes may join. Entered with no
connection bound, it becomes the owner. It first drains the I/O worker's
queue, running a pending heal as `flush()` does (`storage.py:2336-2339`),
while the caller holds lock 3 and no connection; since every graph write is
submitted under lock 3, nothing can be queued behind the drain until the
unit exits. Only then does it check out, issue the setup and take the keys
of the open kinds. It commits or rolls back at its own exit,
while the caller still holds lock 3, so the in-memory graph undo runs under
the lock that guards the graph. Entering it after a statement has already
bound the connection is a programming error and raises: that transaction's
owner may sit outside lock 3. The graph backend
declares the capability `cross_store_transactions` only when the session
backend is the PostgreSQL one on the same backend instance, and therefore
the same pool.

Inside a unit:

- `GraphStorage._commit` calls `_do_apply` directly on the calling thread
  instead of submitting it to the I/O worker (`storage.py:1472-1477`), and
  sets `_last_write` to a pending future that the unit resolves at its exit,
  after `COMMIT` or rollback, not to a completed result. The thread that
  holds the binding is therefore the one that reaches `apply_batch`. The queue is
  empty (drained at entry, and lock 3 keeps it so), so running inline
  cannot land this batch ahead of an earlier queued write. No other path
  inside a unit submits to or waits on the worker; one that would (a
  `save()`, a heal, `merge`) is a programming error that the
  instrumentation reports and production refuses before submitting.
- `_last_write` stays pending for the whole unit because the store does not
  hold the unit's writes until the owner commits, while memory already
  does. `_store_traversal_is_current()` (`storage.py:3134-3151`) is
  therefore false inside a unit, so the lock-free `get_related_nodes`
  (`storage.py:3030-3124`) answers from the in-memory walk. A completed
  result there would let it traverse the store, which lacks the unit's
  uncommitted rows, and on the unit's own thread `traverse` would check out
  a second pooled connection (`postgres_backend.py:1209`), breaking the
  store-lock holder's one-connection invariant
  ([Pool sizing](#connection-pool-sizing)). On an unknown outcome the
  future is resolved only once the evidence below is read, and the
  still-unknown case sets `_resync_pending` as `_do_apply` does today.
- `_apply_batch_once` joins the bound connection
  ([Setup statements](#setup-statements-are-issued-once)), without its
  retry loop. **Any** exception from a joined batch marks the binding
  rollback-only, not only a deadlock. The batch runs without a savepoint,
  and it can raise after earlier rows were written: `_apply_one` succeeds
  and `_refuse_dangling_edges_on_create` then raises
  `EntityRevisionConflict` (`postgres_backend.py:1656-1660`), or the driver
  refuses a later statement, surfaced as `GraphWriteFailed`
  (`storage.py:1484-1489`). Memory is undone, but callers may swallow the
  error: `add_nodes`' `persist_landed` logs non-conflict failures and
  returns a result (`storage.py:3294-3307`). Without the flag the owner
  would commit a partial batch that memory no longer holds. A savepoint per
  batch would instead let the owner commit the rest of the unit, such as a
  session row that references nodes that were never stored, so rollback-only
  is the rule.
- A unit whose binding is rollback-only rolls back at its exit and raises
  `GraphWriteFailed`, even when its body returned normally, so a swallowed
  batch failure still fails the operation.
- `GraphStorage._commit` registers its in-memory undo (`_Undo`) with the
  binding and holds the write's events as after-commit callbacks. A joined
  batch that raises has certainly not committed, because nothing commits
  before the owner. `_commit` therefore marks the binding rollback-only,
  undoes memory and raises `GraphWriteFailed` without `_resolve_failed_write`'s evidence read
  (`storage.py:1603`), which would need a second connection.
- The session save, the staged layer writes and the template read run on
  the same connection under part 1's rules.

**Copy insertion with the capability.**

```
locks 1, 2, lifecycle, write lock                 # templates.py:942-946, no connection
template transaction()                            # :947, re-enters lock 2
with unit_of_work():                              # drain I/O queue; owner: BEGIN, SET, scope, keys 4, 5
    get_template, get_session, checks             # :948-968
    library read                                  # :1028, lock 9 after 4, 5
    add_nodes or stage                            # :1271, on this thread: lock 6 shared, rows
    _apply_op_sync                                # :1286, session UPDATE on the same connection
COMMIT
-> callbacks: graph events, staged events, op publish
```

The undo block (`templates.py:1298-1345`) is not entered. On any exception
inside the unit, the unit rolls back, runs the registered in-memory graph
undo under lock 3 (the `ExitStack` releases lock 3 after the unit exits),
and restores the in-memory session and ring from the saved copy, with part
1's `source` guard. The original error is answered. Reference-mode
insertion writes only the session and needs no unit: its plain session
transaction holds its op publish until commit by the
[after-commit rule](#after-commit-only-broadcasts-and-notifications).

**Unknown `COMMIT` outcome.** The unit's connection is discarded, and the
evidence is read on a fresh checkout once the binding is released:

- If the unit saved a session row, the evidence is that row's `row_version`.
  Versions come from a sequence and are never reused (part 1), so the
  version the unit's `UPDATE` returned is a token unique to the unit: a row
  at that version proves the commit. A row still at the base version the
  `UPDATE` was conditioned on, in both readings, proves it did not commit,
  because a landed commit moved the row off that version for good. Any
  other reading, a third version or no row, proves nothing: the advisory
  keys were released with the dropped connection, so another instance may
  have updated or deleted the row after a commit that landed. It is
  *still unknown*.
- With no session save, `read_write_evidence` over the unit's graph keys
  serves, judged as `_resolve_failed_write` judges it
  (`storage.py:1636-1670`): every upserted entity carrying its batch's write
  token proves the commit, every entity unchanged from before the unit in
  both readings proves none, and anything else is still unknown.

Both are read twice, as `_resolve_failed_write` does.

- *Landed:* the held graph events run, the session is evicted (part 1;
  subscribers get `resync` instead of the held op and staged events), and
  the insertion answers success.
- *Not landed:* the in-memory undo runs, callbacks are dropped, the session
  is evicted, and the insertion answers `storage_error`.
- *Still unknown:* callbacks are dropped, `GraphStorage` re-reads the graph
  (`load(bootstrap_if_missing=False)`, as `storage.py:1676-1683`), the
  session is evicted, and the insertion answers `storage_error`.

A deadlock or serialization failure inside the unit aborts it, and the
insertion answers `storage_error`, the failed-write answer part 1 states.

Without the capability, the insertion keeps today's compensating path plus
part 1's never-silent residue report.

## Shape library write ordering

`_mutate` on PostgreSQL runs:

1. `SessionStore._lock` when a session is given (part 1);
2. the session `transaction()`, then the template `transaction()`
   (`shape_library.py:369-373`);
3. explicit checkout: setup, keys 4 and 5;
4. the `is_writing` check (`:376-381`);
5. lock 9: `backend.update(change)` (`:382`), whose usage reads
   (`:344-346`, through `references()` and the template store) run on the
   bound connection. The library file is durable when it returns;
6. `users` and the `after_writes` registration, computed before the save
   (part 1);
7. `writers.persist_snapshot(snapshot, source=session)` on the bound
   connection (part 1), then adoption into the cached session (`:386-388`);
8. the owner's `COMMIT` on leaving the `with` block;
9. `invalidate(key, revision, users)` (`:396-402`), after commit, outside
   every lock, as today.

The library change is a file and is not part of the transaction. A rollback
or unknown outcome at step 8 leaves the library change standing and evicts
the session (part 1). The exception propagates, so step 9 does not run, and
clients learn the new revision on their next connect, as part 1 accepts. The
`after_writes` callback (`_invalidate_late`) concerns only the library
change, which stands, so it runs whatever the session outcome.

`usage_snapshot` follows steps 2, 3 and 5 (read only) and commits nothing.

## Multi-instance behaviour

Part 1's multi-instance section stands. Part 2 adds what is and is not
serialized across instances:

- **Serialized per scope across instances:** every session or template
  transaction (lock 4, then lock 5 for templates), including reads through
  the protocol. That covers id allocation, the capacity count in
  `create_with_capacity` (`session_store.py:1034-1037`) and every insert
  (the insert assertion).
- **Serialized per instance only:** the store lock, `SessionStore._lock`,
  the writer map behind `is_writing`, op rings and the session bus. A peer
  instance's writes reach this instance by part 1's conditional writes and
  notify-driven eviction, not by these locks.
- **Shared filesystem only:** the shape library's `library.lock`. Lock 9's
  rule keeps it out of cycles with lock 4.
- **Notifications** are sent on commit only. A rolled-back or unknown
  transaction notifies no peer. An unknown one that landed is seen by peers,
  and this instance evicts its own copy.
- **Live fan-out** between instances is still not provided
  (`docs/MULTI_USER_SESSIONS_DESIGN.md:969`).

## Test plan

These replace part 1's tests 9-14. PostgreSQL tests use the per-test schema
convention and skip without a DSN. Each names the guarantee it falsifies.

9. **Lock order, pool and joined setup.** With order instrumentation on and
   `pool_size=2`, these run concurrently and all complete without deadlock
   or pool timeout: eight copy insertions, two staged insertions, a
   reference insertion of a profile template into a cached session, a staged
   write, a whole-graph save, `create_session` and `copy_session` of a
   staged session with entries, `save_template`, `TemplateStore.get`, a
   shape library commit with a session, `usage_snapshot`,
   `SessionStore.writing`, `apply_ops` (the op-persist path outside
   `transaction()`) and `library_revision`. The instrumentation asserts
   that:
   - no thread waited on lock 1-3 while holding a connection;
   - the store-lock holder never checked out a second connection;
   - lock 9 was taken only by a thread holding keys 4 and 5, or holding
     nothing;
   - every `session_records` INSERT ran holding the session key;
   - no thread waited on an I/O worker future while holding a connection,
     and every joined `apply_batch` ran on the thread that owns the
     binding;
   - a `get_related_nodes` issued from inside a copy insertion's unit,
     after its graph write, answers from the in-memory walk, returns the
     unit's new nodes and checks out no connection;
   - the connection's statement log shows `SET TRANSACTION` and `set_config`
     only as the first two statements of each transaction.

   The same run with the boot minimum bypassed at `pool_size=1` completes
   too, which shows the minimum is not what prevents deadlock. A layer
   deadlock forced from a second connection, which holds an entry row the
   joined `stage` needs and then waits on a row the creation transaction
   holds, fails `copy_session` with `storage_error`: no record, entry or
   document remains, no statement ran after the deadlock, and the peer
   commits.
10. **One transaction, after-commit only.**
    - A copy insertion whose session save fails after the graph write leaves
      no node, edge or layer entry, fires no graph event, staged event or
      op, and leaves the in-memory graph and session as they were. A second
      backend on the same schema never observes the created nodes. Same
      for a `COMMIT` failure after `_apply_op_sync` returned.
    - A graph write issued on a thread whose binding holds a connection,
      outside a unit, raises before anything reaches the I/O worker, and
      no row changes.
    - A joined batch that writes its nodes and then raises (a dangling-edge
      refusal injected after `_apply_one`), inside a unit whose body
      swallows the error as `add_nodes`' `persist_landed` does and returns
      normally, rolls back at unit exit and raises: no row of the batch and
      no session change is committed, and memory equals the database.
    - Without injection, a copy insertion into a staged session commits.
    - A reference insertion and a staged write whose `COMMIT` fails publish
      no op, and the staged write schedules no embedding job. On success,
      each subscriber callback and the embedding job's layer read find the
      rows committed, read from a second connection at delivery.
    - A `copy_session` of a staged session whose document save fails leaves
      no staged record, no entry and no retired record.
11. **Unknown commit outcome.** Drop the connection at the insertion's
    `COMMIT`:
    - with the commit landed, the held graph events are published once,
      subscribers receive `resync`, the response is success, and the next
      op saves without conflict;
    - not landed, memory equals the database, and no event and no op is
      published;
    - evidence unreadable, or the commit landed and a second backend
      updated the session row before the read, the graph is re-read, the
      in-memory undo does not run, and the session is evicted.

    The same failure on `create_session` of a staged session leaves either
    a complete session with an active record or nothing, and never a
    retired record.
12. **Never silent.** On a file-backed graph, an insertion whose session save
    and then one undo step fail answers `storage_error` with
    `rollback_incomplete: true` and the residue ids as structured fields.
13. **Notify eviction.** As part 1's test 13. In addition, a rolled-back
    session write on B causes no eviction on A.
14. **Id taken under a lock wait.** As part 1's test 14. In addition, the
    insert assertion fires for a `session_records` INSERT issued, in a test
    hook, on a connection without the session key.

## Build tasks

These replace part 1's part 2 items 5-9.

5. The binding, the shared store lock and lazy checkout, owner-only setup
   statements, the explicit `checkout()` (shape library, reference
   insertion), and `_ensure_schema` at
   construction. Joined `_run_layer` in a savepoint without retry, and
   rollback-only. The lock-order instrumentation and insert assertion. The
   pool default and minimum, and the path audit (`service.py:165-169`,
   `templates.py:941-947`, the four creation paths, `shape_library.py:207`,
   `:373`).
6. `unit_of_work()` and `cross_store_transactions`. The queue drain at
   unit entry, `_commit` running its batch on the calling thread inside a
   unit, `_last_write` held pending until the unit exits, and the
   outside-a-unit guard on the calling thread. Joined `_apply_batch_once`,
   with rollback-only on any failure and the raising exit of a
   rollback-only unit. `GraphStorage._commit`'s registered undo and held
   events, and the failed-joined-batch path without the evidence read. The
   after-commit callbacks and `SessionStore.after_commit`, with
   `SessionManager`'s publishes routed through it. The unknown-outcome
   evidence read.
7. Copy insertion in one unit. Creation paths skip `retire()` under the
   capability. Never-silent residue on the compensating path.
   `TEMPLATES_CONTRACT.md:123-126` as part 1 specifies, and
   `backend/DEVELOPMENT.md`.
8. Session notify channel, routing by channel, eviction, meta-cache
   invalidation and reconnect eviction (part 1).
9. Tests 9-14.

## Open questions for the owner

1. **Store-wide advisory lock** (part 1, question 3). Every protocol call,
   including `list_meta` and `session_count`'s refill, takes the scope's
   exclusive session key, so reads on one instance wait behind any session
   transaction on any instance. Is that acceptable for the first release,
   or should reads run without the key (one `SELECT` sees one committed
   state) and only writes take it?
2. **Authorization hooks under the lock.** These hooks run while their
   caller holds the store lock, a connection and the scope's session key:
   - `save_template`'s copied-access hook (`templates.py:655`);
   - `capture_template`'s graph-read, access and capture-refs hooks
     (`templates.py:342`, `:375`, `:399`), reached from `save_template` and
     `update_template` (`:633`, `:817`) under locks 1 and 2;
   - `_copy_session`'s access hook (`session_manager.py:1111`);
   - template insertion's hooks under locks 1 and 2: in reference mode the
     authorization hook through `resolve_session_node_semantics` and
     `_read` (`templates.py:983-986`, `service.py:210`), after the explicit
     checkout; in copy mode `get_template`'s `_authorize`
     (`templates.py:739`), run after the unit's setup, and
     `evaluate_mutation` in the `_commit` that `add_nodes` reaches
     (`storage.py:1426`), inside the unit;
   - the shape library's `authorize` (`shape_library.py:340`), run inside
     `_mutate`'s `backend.update` under lock 9 and keys 4 and 5, so it also
     holds `library.lock` across instances sharing `sessions_dir`.

   A slow hook then stalls session work in the whole scope across
   instances. Move the hook calls before the transaction, or accept this
   for the first release?
3. **Deadlock answer.** A deadlock inside a unit or a creation transaction
   answers `storage_error` without a retry. Should it answer `session_busy`
   (retry-safe) instead, or should the caller retry the whole operation once?
4. **Orphan on unknown outcome.** A create whose `COMMIT` outcome stays
   unknown may leave a complete session that the caller was told failed.
   Leave it (it is listed and can be deleted), or read it back and delete
   it?
5. **Pool default.** Raise the default to 5 under `SESSION_BACKEND=postgres`
   (operators who sized `max_connections` for 4 + 1 per instance must
   recheck), or keep 4 and let session work share the graph's four?
6. **`resync` after a failing callback.** Is a `resync` the right answer to
   an after-commit publish that raises, or should the failure only be
   logged?
