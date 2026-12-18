// covers: frontend/web/src/services/sessionSyncClient.js, frontend/web/src/utils/sessionAnnotations.js
import { describe, it, expect, beforeEach, vi } from 'vitest';
import {
  computeOps,
  normalizeMirror,
  applyOpToMirror,
  predictAnnotationVersionsForSend,
  foldAckedAnnotationOp,
  foldRemoteAnnotationOp,
  isAnnotationOpStale,
  hydrateAddedNodes,
  SessionSyncClient,
} from '../src/services/sessionSyncClient';
import {
  annotationsToOverlays,
  annotationsToGroups,
  groupsToAnnotations,
} from '../src/utils/sessionAnnotations';

// ── Fakes ────────────────────────────────────────────────────────────────
class FakeEventSource {
  constructor(url) {
    this.url = url;
    this.onmessage = null;
    this.onerror = null;
    this.closed = false;
    this.readyState = 1; // OPEN — stream connected successfully
    FakeEventSource.instances.push(this);
  }
  emit(obj) {
    this.onmessage?.({ data: JSON.stringify(obj) });
  }
  // terminal=false simulates a transient drop of an open stream (native reconnect);
  // terminal=true simulates a handshake-level failure (e.g. 429, readyState CLOSED).
  error(terminal = false) {
    if (terminal) this.readyState = 2;
    this.onerror?.();
  }
  close() {
    this.closed = true;
    this.readyState = 2;
  }
}
FakeEventSource.instances = [];

function makeFetch(responses = []) {
  const calls = [];
  const queue = [...responses];
  const fn = vi.fn(async (url, opts) => {
    calls.push({ url, body: JSON.parse(opts.body) });
    const next = queue.shift();
    if (next instanceof Error) throw next;
    return next || { ok: true, status: 200, json: async () => ({ applied: [], seq: 1 }) };
  });
  fn.calls = calls;
  return fn;
}

const flush = () => new Promise((r) => setTimeout(r, 0));

function makeClient(overrides = {}) {
  const handlers = {};
  const fetchImpl = overrides.fetchImpl || makeFetch();
  const client = new SessionSyncClient({
    sessionId: '1234-5678',
    clientId: 'client-me',
    streamUrl: '/api/sessions/1234-5678/stream',
    opsUrl: '/api/sessions/1234-5678/ops',
    handlers,
    flushIntervalMs: 1,
    fetchImpl,
    EventSourceImpl: FakeEventSource,
    ...overrides,
  });
  return { client, fetchImpl, handlers };
}

beforeEach(() => {
  FakeEventSource.instances = [];
});

// ── computeOps ───────────────────────────────────────────────────────────
describe('computeOps', () => {
  it('never derives a membership op from a snapshot', () => {
    expect(computeOps({ node_refs: ['a', 'b'] }, { node_refs: ['b', 'c'] })).toEqual([]);
  });

  it('emits node_moved only for positions that actually changed', () => {
    const prev = { node_refs: ['a', 'b'], positions: { a: { x: 0, y: 0 }, b: { x: 5, y: 5 } } };
    const next = { node_refs: ['a', 'b'], positions: { a: { x: 0, y: 0.2 }, b: { x: 50, y: 5 } } };
    const ops = computeOps(prev, next);
    // 'a' moved less than epsilon → ignored; 'b' moved → one op
    expect(ops.filter((o) => o.op === 'node_moved')).toEqual([
      { op: 'node_moved', node_id: 'b', position: { x: 50, y: 5 } },
    ]);
  });

  it('collapses a bulk position change into a single layout_applied op', () => {
    const node_refs = Array.from({ length: 25 }, (_, i) => `n${i}`);
    const positions = {};
    node_refs.forEach((id, i) => {
      positions[id] = { x: i, y: i };
    });
    const ops = computeOps({ node_refs, positions: {} }, { node_refs, positions });
    const layout = ops.filter((o) => o.op === 'layout_applied');
    expect(layout).toHaveLength(1);
    expect(Object.keys(layout[0].positions)).toHaveLength(25);
    expect(ops.some((o) => o.op === 'node_moved')).toBe(false);
  });

  it('emits hidden / shown set ops for nodes and edges', () => {
    const ops = computeOps(
      { hidden_node_ids: ['a'], hidden_edge_ids: ['e1'] },
      { hidden_node_ids: ['b'], hidden_edge_ids: [] }
    );
    expect(ops).toContainEqual({ op: 'nodes_hidden', node_ids: ['b'] });
    expect(ops).toContainEqual({ op: 'nodes_shown', node_ids: ['a'] });
    expect(ops).toContainEqual({ op: 'edges_shown', edge_ids: ['e1'] });
  });

  it('creates, updates and deletes annotations by id', () => {
    const prev = {
      annotations: [
        { id: 'n1', kind: 'note', text: 'hi' },
        { id: 'n2', kind: 'label', text: 'x' },
      ],
    };
    const next = {
      annotations: [
        { id: 'n1', kind: 'note', text: 'bye' },
        { id: 'n3', kind: 'note', text: 'new' },
      ],
    };
    const ops = computeOps(prev, next);
    expect(ops).toContainEqual({
      op: 'annotation_updated',
      annotation: { id: 'n1', kind: 'note', text: 'bye' },
    });
    expect(ops).toContainEqual({
      op: 'annotation_created',
      annotation: { id: 'n3', kind: 'note', text: 'new' },
    });
    expect(ops).toContainEqual({ op: 'annotation_deleted', annotation_id: 'n2' });
  });

  it('routes group membership changes through group_membership_changed', () => {
    const prev = { annotations: [{ id: 'g1', kind: 'group', label: 'G', member_node_ids: ['a'] }] };
    const next = {
      annotations: [{ id: 'g1', kind: 'group', label: 'G', member_node_ids: ['a', 'b'] }],
    };
    const ops = computeOps(prev, next);
    expect(ops).toContainEqual({
      op: 'group_membership_changed',
      group_id: 'g1',
      member_node_ids: ['a', 'b'],
    });
    expect(ops.some((o) => o.op === 'annotation_updated')).toBe(false);
  });

  it('emits annotation_updated for a group label change without a phantom membership op', () => {
    const prev = {
      annotations: [{ id: 'g1', kind: 'group', label: 'Old', member_node_ids: ['a'] }],
    };
    const next = {
      annotations: [{ id: 'g1', kind: 'group', label: 'New', member_node_ids: ['a'] }],
    };
    const ops = computeOps(prev, next);
    expect(ops.some((o) => o.op === 'group_membership_changed')).toBe(false);
    // member_node_ids is deliberately absent: it did not change (unlike
    // label), and group membership always goes through its own op — a
    // field-diff patch never re-sends a field it did not touch, even one
    // that happens to still be present on the full local object.
    expect(ops).toContainEqual({
      op: 'annotation_updated',
      annotation: { id: 'g1', kind: 'group', label: 'New' },
      base_version: undefined,
    });
  });

  // --- Field patches (smallfix-whole-annotation-clobber-on-concurrent-
  // different-field-edit, dec-annotation-field-patches-and-conflicts): the
  // browser now diffs by field, not by whole-object equality, and carries
  // base_version — see diffAnnotationFields below and
  // docs/ANNOTATION_CONTRACT.md's "Two-client conflict matrix".
  it('emits annotation_updated with only the fields that actually changed, plus base_version', () => {
    const prev = {
      annotations: [
        {
          id: 'shape-1',
          type: 'shape',
          kind: 'shape',
          text: 'orig',
          geometry: { x: 0, y: 0, w: 160, h: 96 },
          style: { fill: '#94a3b8' },
          version: 3,
        },
      ],
    };
    // The local canvas still carries every field (its own full copy) — only
    // geometry actually moved; text/style are untouched, possibly even
    // stale relative to a concurrent peer's edit this client has not
    // received yet.
    const next = {
      annotations: [
        {
          id: 'shape-1',
          type: 'shape',
          kind: 'shape',
          text: 'orig',
          geometry: { x: 40, y: 40, w: 160, h: 96 },
          style: { fill: '#94a3b8' },
          version: 3,
        },
      ],
    };
    const ops = computeOps(prev, next);
    expect(ops).toEqual([
      {
        op: 'annotation_updated',
        annotation: {
          id: 'shape-1',
          type: 'shape',
          kind: 'shape',
          geometry: { x: 40, y: 40, w: 160, h: 96 },
        },
        base_version: 3,
      },
    ]);
  });

  it('omits base_version when the baseline annotation has no version yet', () => {
    const prev = { annotations: [{ id: 'n1', kind: 'note', text: 'hi' }] };
    const next = { annotations: [{ id: 'n1', kind: 'note', text: 'bye' }] };
    const [op] = computeOps(prev, next);
    // JSON.stringify drops an `undefined`-valued key entirely, so this
    // never reaches the server as a literal null/0 that could be mistaken
    // for a real version.
    expect(JSON.parse(JSON.stringify(op))).not.toHaveProperty('base_version');
  });

  it('ignores updated_at churn on annotations', () => {
    const prev = { annotations: [{ id: 'n1', kind: 'note', text: 'hi', updated_at: '2020' }] };
    const next = { annotations: [{ id: 'n1', kind: 'note', text: 'hi', updated_at: '2021' }] };
    expect(computeOps(prev, next)).toEqual([]);
  });

  it('normalizeMirror dedupes and drops malformed positions', () => {
    const m = normalizeMirror({
      node_refs: ['a', 'a', 'b'],
      positions: { a: { x: 1, y: 2 }, bad: { x: 'z' } },
    });
    expect(m.node_refs).toEqual(['a', 'b']);
    expect(m.positions).toEqual({ a: { x: 1, y: 2 } });
  });
});

// ── applyOpToMirror ─────────────────────────────────────────────────────────
describe('applyOpToMirror', () => {
  it('folds set ops and moves into the mirror', () => {
    let m = { node_refs: ['a'] };
    m = applyOpToMirror(m, { op: 'nodes_added', node_ids: ['b'] });
    m = applyOpToMirror(m, { op: 'node_moved', node_id: 'b', position: { x: 3, y: 4 } });
    m = applyOpToMirror(m, { op: 'nodes_hidden', node_ids: ['a'] });
    expect(m.node_refs).toEqual(['a', 'b']);
    expect(m.positions.b).toEqual({ x: 3, y: 4 });
    expect(m.hidden_node_ids).toEqual(['a']);
  });

  it('removing a node also drops its position, hidden flag and group membership', () => {
    const m0 = {
      node_refs: ['a', 'b'],
      positions: { a: { x: 1, y: 1 } },
      hidden_node_ids: ['a'],
      annotations: [{ id: 'g', kind: 'group', member_node_ids: ['a', 'b'] }],
    };
    const m = applyOpToMirror(m0, { op: 'nodes_removed', node_ids: ['a'] });
    expect(m.node_refs).toEqual(['b']);
    expect(m.positions).toEqual({});
    expect(m.hidden_node_ids).toEqual([]);
    expect(m.annotations[0].member_node_ids).toEqual(['b']);
  });

  it('a replace keeps annotations it does not name and applies the ones it changes or removes', () => {
    const m0 = {
      node_refs: ['a'],
      annotations: [
        { id: 'kept', kind: 'note', text: 'k' },
        { id: 'edited', kind: 'note', text: 'old' },
        { id: 'dropped', kind: 'note' },
      ],
    };
    const m = applyOpToMirror(m0, {
      op: 'nodes_replaced',
      node_ids: ['a', 'b'],
      inserted_shape_overrides: { b: { builtin: true } },
      inserted_shape_revisions: { 'node:b': 1 },
      annotations: [{ id: 'edited', kind: 'note', text: 'new' }],
      removed_annotation_ids: ['dropped'],
    });
    expect(Object.fromEntries(m.annotations.map((a) => [a.id, a.text]))).toEqual({
      kept: 'k',
      edited: 'new',
    });
    expect(m.shape_overrides.b).toEqual({ builtin: true });
    expect(m.shape_revisions['node:b']).toBe(1);
  });

  it('upserts and deletes annotations and updates group membership', () => {
    let m = { annotations: [] };
    m = applyOpToMirror(m, {
      op: 'annotation_created',
      annotation: { id: 'n1', kind: 'note', text: 'x' },
    });
    m = applyOpToMirror(m, {
      op: 'annotation_updated',
      annotation: { id: 'n1', kind: 'note', text: 'y' },
    });
    expect(m.annotations).toEqual([{ id: 'n1', kind: 'note', text: 'y' }]);
    m = applyOpToMirror(m, {
      op: 'annotation_created',
      annotation: { id: 'g', kind: 'group', member_node_ids: [] },
    });
    m = applyOpToMirror(m, {
      op: 'group_membership_changed',
      group_id: 'g',
      member_node_ids: ['a'],
    });
    expect(m.annotations.find((a) => a.id === 'g').member_node_ids).toEqual(['a']);
    m = applyOpToMirror(m, { op: 'annotation_deleted', annotation_id: 'n1' });
    expect(m.annotations.map((a) => a.id)).toEqual(['g']);
  });

  it('a remote group created without textColor diffs equal to its canvas round-trip', () => {
    // Shape of build_group_annotation's output when text_color is not given.
    const annotation = {
      id: 'g',
      type: 'group',
      kind: 'group',
      position: { x: 0, y: 0 },
      geometry: { x: 0, y: 0, w: 300, h: 200, rotation: 0 },
      size: { w: 300, h: 200 },
      label: 'G',
      description: '',
      z: 0,
      locked: false,
      color: '#10B981',
      style: { color: '#10B981' },
      member_node_ids: [],
    };
    const baseline = applyOpToMirror({ annotations: [] }, { op: 'annotation_created', annotation });
    const { groups, parentIds } = annotationsToGroups(baseline.annotations);
    const local = { ...baseline, annotations: groupsToAnnotations(groups, parentIds) };
    expect(computeOps(baseline, local)).toEqual([]);
    expect(annotation).not.toHaveProperty('textColor');
  });

  it('a layout then a server-side grouping leaves the loaded canvas nothing to save', () => {
    // The ops an assistant turn broadcasts: absolute targets, then a group
    // that adopts the nodes and rebases them to its origin (-40, -60).
    let baseline = applyOpToMirror(
      { node_refs: ['a', 'b'] },
      { op: 'layout_applied', positions: { a: { x: 0, y: 0 }, b: { x: 260, y: 0 } } }
    );
    baseline = applyOpToMirror(baseline, {
      op: 'annotation_created',
      annotation: {
        id: 'g',
        type: 'group',
        kind: 'group',
        position: { x: -40, y: -60 },
        geometry: { x: -40, y: -60, w: 580, h: 380, rotation: 0 },
        size: { w: 580, h: 380 },
        label: 'G',
        description: '',
        z: 0,
        locked: false,
        color: '#10B981',
        style: { color: '#10B981' },
        member_node_ids: ['a', 'b'],
      },
      member_positions: { a: { x: 40, y: 60 }, b: { x: 300, y: 60 } },
    });
    expect(baseline.positions).toEqual({ a: { x: 40, y: 60 }, b: { x: 300, y: 60 } });

    // The canvas parents each member onto its group at the stored relative
    // position, so it renders inside the box and saves the same membership.
    const { groups, parentIds } = annotationsToGroups(baseline.annotations);
    expect(parentIds).toEqual({ a: 'g', b: 'g' });
    const [box] = groups;
    for (const id of ['a', 'b']) {
      const { x, y } = baseline.positions[id];
      expect(x >= 0 && x < box.style.width && y >= 0 && y < box.style.height).toBe(true);
    }
    const local = { ...baseline, annotations: groupsToAnnotations(groups, parentIds) };
    expect(computeOps(baseline, local)).toEqual([]);
  });

  it('resetting a group to automatic publishes textColor as an empty string', () => {
    const annotation = {
      id: 'g',
      type: 'group',
      kind: 'group',
      label: 'G',
      color: '#10B981',
      textColor: '#ffffff',
      member_node_ids: [],
    };
    const baseline = applyOpToMirror({ annotations: [] }, { op: 'annotation_created', annotation });
    const { groups, parentIds } = annotationsToGroups(baseline.annotations);
    const reset = groups.map((g) => ({ ...g, textColor: '' }));
    const local = { ...baseline, annotations: groupsToAnnotations(reset, parentIds) };
    const ops = computeOps(baseline, local);
    expect(ops).toHaveLength(1);
    expect(ops[0].op).toBe('annotation_updated');
    expect(ops[0].annotation.textColor).toBe('');
  });
});

// ── SessionSyncClient transport ────────────────────────────────────────────
describe('SessionSyncClient', () => {
  it('opens the stream with client_id and buffers ops until the first snapshot', async () => {
    const { client, fetchImpl } = makeClient();
    client.connect();
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(FakeEventSource.instances[0].url).toContain('client_id=client-me');

    client.syncState({ hidden_node_ids: ['a'] });
    await flush();
    expect(fetchImpl.calls).toHaveLength(0); // not ready yet

    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    await flush();
    expect(fetchImpl.calls).toHaveLength(1);
    expect(fetchImpl.calls[0].body.ops).toContainEqual({ op: 'nodes_hidden', node_ids: ['a'] });
    expect(fetchImpl.calls[0].body.client_id).toBe('client-me');
  });

  // task fbd32fc9: the reconnect path reads this list before reloading the
  // canvas from the server, so it can replay whatever never reached the
  // server instead of silently discarding it.
  it('getPendingOps reports queued-but-unsent ops and clears once they flush', async () => {
    const { client } = makeClient();
    client.connect();
    // Not ready yet (no snapshot delivered) — same "offline" condition as the
    // buffering test above, so the op sits in the queue rather than flushing.
    client.syncState({ hidden_node_ids: ['a'] });
    expect(client.getPendingOps()).toContainEqual({ op: 'nodes_hidden', node_ids: ['a'] });

    // Returns a copy: mutating it must not reach into the live queue.
    const snapshot = client.getPendingOps();
    snapshot.push({ op: 'nodes_hidden', node_ids: ['bogus'] });
    expect(client.getPendingOps()).not.toContainEqual({ op: 'nodes_hidden', node_ids: ['bogus'] });

    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    await flush();
    expect(client.getPendingOps()).toEqual([]);
  });

  // Review round 5 (PR #496 / task fbd32fc9): _takeBatch() splices an op out
  // of _queue *before* its POST resolves, so a connection can drop while that
  // batch is mid-flight — narrower than "never sent at all", but the same
  // vanishing-edit risk if getPendingOps only looked at _queue.
  it('getPendingOps also reports an op whose POST is still in flight, not just queued ones', async () => {
    let releasePost;
    const postGate = new Promise((resolve) => {
      releasePost = resolve;
    });
    const fetchImpl = vi.fn(async () => {
      await postGate;
      return { ok: true, status: 200, json: async () => ({ applied: [], seq: 1 }) };
    });
    const { client } = makeClient({ fetchImpl });
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    await flush();

    client.syncState({ hidden_node_ids: ['a'] });
    await flush(); // lets the 1ms-debounced flush start the (gated) POST

    expect(fetchImpl).toHaveBeenCalledTimes(1);
    // Spliced out of _queue already (the POST is in flight) — still reported.
    expect(client.getPendingOps()).toContainEqual({ op: 'nodes_hidden', node_ids: ['a'] });

    releasePost();
    await flush();
    expect(client.getPendingOps()).toEqual([]);
  });

  it('calls onReady on the first snapshot and onResync on a later one', async () => {
    const onReady = vi.fn();
    const onResync = vi.fn();
    const { client } = makeClient({ handlers: { onReady, onResync } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 3, session: { state: {} } });
    expect(onReady).toHaveBeenCalledWith(3);
    expect(onResync).not.toHaveBeenCalled();
    es.emit({ type: 'snapshot', seq: 5, session: { state: {} } });
    expect(onResync).toHaveBeenCalledTimes(1);
    // Without a session id: a reconnect resyncs whatever session the host is on.
    expect(onResync).toHaveBeenLastCalledWith();
    expect(client.seq).toBe(5);
  });

  it('resyncs without a session id on a catch_up that carries ops, and not on an empty one', () => {
    const onResync = vi.fn();
    const { client } = makeClient({ handlers: { onResync } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'catch_up', seq: 4, ops: [] });
    expect(onResync).not.toHaveBeenCalled();
    es.emit({ type: 'catch_up', seq: 6, ops: [{ op: 'nodes_added', node_ids: ['x'] }] });
    expect(onResync).toHaveBeenCalledTimes(1);
    expect(onResync).toHaveBeenLastCalledWith();
    // A read started before the reconnect is stale against what it carried.
    expect(client.membershipVersion).toBe(6);
  });

  it.each([
    { op: 'type_shape_set', type: 'Actor', selection: { ref: 'saved:card' } },
    {
      op: 'nodes_replaced',
      node_ids: ['n8'],
      inserted_shape_overrides: { n8: { ref: 'saved:card' } },
    },
  ])(
    'handles nothing after a library revision until its fetch settles, nor once closed: $op',
    async (shapeOp) => {
      let settle;
      const onLibraryRevision = vi.fn(() => new Promise((resolve) => (settle = resolve)));
      const onResync = vi.fn();
      const onRemoteOps = vi.fn();
      const { client, fetchImpl } = makeClient({
        handlers: { onLibraryRevision, onResync, onRemoteOps },
      });
      client.connect();
      const es = FakeEventSource.instances[0];
      const added = (seq) => ({
        type: 'op',
        seq,
        client_id: 'client-other',
        op: { op: 'nodes_added', node_ids: [`n${seq}`] },
      });
      es.emit({ type: 'catch_up', seq: 6, ops: [added(6).op], library_revision: 4 });
      es.emit(added(7));
      expect(onLibraryRevision).toHaveBeenLastCalledWith(4, '1234-5678');
      expect(onResync).not.toHaveBeenCalled();
      expect(onRemoteOps).not.toHaveBeenCalled();
      settle();
      await flush();
      expect(onResync).toHaveBeenCalledTimes(1);
      expect(onRemoteOps).toHaveBeenCalledTimes(1);
      // An op adding a saved reference fetches the current library first: the
      // entry may have changed while this session did not reference it.
      es.emit({
        type: 'op',
        seq: 8,
        client_id: 'client-other',
        op: shapeOp,
      });
      expect(onLibraryRevision).toHaveBeenLastCalledWith(null, '1234-5678');
      expect(onRemoteOps).toHaveBeenCalledTimes(1);
      settle();
      await flush();
      es.emit({ type: 'library_invalidated', key: 'card', revision: 5 });
      es.emit(added(9));
      expect(onLibraryRevision).toHaveBeenLastCalledWith(5, '1234-5678');
      client.close();
      settle();
      await flush();
      expect(onRemoteOps).toHaveBeenCalledTimes(2);
      expect(onLibraryRevision).toHaveBeenCalledTimes(3);
      expect(fetchImpl).not.toHaveBeenCalled();
    }
  );

  // smallfix-late-joiner-misses-ops-before-stream-20260924: the first snapshot
  // only adopts its seq, so ops that landed between the host's initial load
  // and the stream subscribe must be recovered through onResync.
  it.each([
    ['a loaded session', { node_refs: ['a'] }, 2],
    ['a 404 load (session created by the stream)', {}, 0],
  ])('resyncs on a first snapshot newer than %s', async (_label, baseline, loadedSeq) => {
    const onReady = vi.fn();
    const onResync = vi.fn();
    const { client } = makeClient({ handlers: { onReady, onResync } });
    client.connect();
    client.setBaseline(baseline, { seq: loadedSeq });
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 5, session: { state: {} } });
    expect(onReady).toHaveBeenCalledWith(5);
    expect(onResync).toHaveBeenCalledTimes(1);
    // Its own session, not whatever the host's handler is still bound to.
    expect(onResync).toHaveBeenCalledWith('1234-5678');
  });

  it('does not resync on a first snapshot at the seq the load already reflected', () => {
    const onResync = vi.fn();
    const { client } = makeClient({ handlers: { onResync } });
    client.connect();
    client.setBaseline({ node_refs: ['a'] }, { seq: 5 });
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 5, session: { state: {} } });
    expect(onResync).not.toHaveBeenCalled();
  });

  it('does not resync on a first snapshot when the baseline carries no load seq', () => {
    const onResync = vi.fn();
    const { client } = makeClient({ handlers: { onResync } });
    client.connect();
    client.setBaseline({ node_refs: ['a'] });
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 5, session: { state: {} } });
    expect(onResync).not.toHaveBeenCalled();
  });

  it('checks the load seq only on the first snapshot, not on a later one', () => {
    const onResync = vi.fn();
    const { client } = makeClient({ handlers: { onResync } });
    client.connect();
    client.setBaseline({ node_refs: ['a'] }, { seq: 5 });
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 5, session: { state: {} } });
    expect(onResync).not.toHaveBeenCalled();
    // A later snapshot resyncs as it always did, even at or below the load seq.
    es.emit({ type: 'snapshot', seq: 5, session: { state: {} } });
    expect(onResync).toHaveBeenCalledTimes(1);
    expect(onResync).toHaveBeenLastCalledWith();
  });

  it('keeps the load seq when a later setBaseline carries none', () => {
    const onResync = vi.fn();
    const { client } = makeClient({ handlers: { onResync } });
    client.connect();
    client.setBaseline({ node_refs: ['a'] }, { seq: 2 });
    client.setBaseline({ node_refs: ['a', 'b'] });
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 5, session: { state: {} } });
    expect(onResync).toHaveBeenCalledTimes(1);
  });

  it('forwards command events (MCP pushes broadcast via the hub, design R5)', async () => {
    const onCommand = vi.fn();
    const { client } = makeClient({ handlers: { onCommand } });
    client.connect();
    const es = FakeEventSource.instances[0];
    const command = {
      type: 'tool_result',
      tool: 'search_graph',
      result: { action: 'add_to_visualization' },
    };
    es.emit({ type: 'command', command });
    expect(onCommand).toHaveBeenCalledWith(command);
  });

  // The four hydration races of review rounds 1-4: with the server as the only
  // writer of membership, an autosave cannot remove a member and a read
  // settling across a newer membership version cannot restore one.
  const gatedReads = () => {
    let release;
    const gate = new Promise((resolve) => (release = resolve));
    const read = async (id) => {
      await gate;
      return { node: { id }, edges: [{ id: `e-${id}` }] };
    };
    return { read, release };
  };
  const membershipOp = (es, clientId, op, nodeIds, seq) =>
    es.emit({ type: 'op', client_id: clientId, op: { op, node_ids: nodeIds }, seq });

  it('an autosave writes no membership while a member is still being read', async () => {
    const { client, fetchImpl } = makeClient();
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    client.setBaseline({ node_refs: ['old'], positions: { new: { x: 7, y: 8 } } }, { seq: 0 });
    membershipOp(es, 'other', 'nodes_added', ['new'], 1);
    client.syncState({ node_refs: [] }); // 'new' is still being read, 'old' never was
    client.syncState({ node_refs: ['old', 'mine'] }); // 'mine' not yet confirmed
    await flush();
    expect(fetchImpl.calls).toHaveLength(0);
    expect(['old', 'new', 'mine'].map((id) => client.isMember(id))).toEqual([true, true, false]);
    expect(client.baselinePosition('new')).toEqual({ x: 7, y: 8 });
  });

  it('saves only layout its user changed, never what drawing a broadcast computed', async () => {
    const onHeldSaveReleased = vi.fn();
    const { client, fetchImpl } = makeClient({ handlers: { onHeldSaveReleased } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    const note = { id: 'n1', type: 'note', kind: 'note', text: 'x', version: 1 };
    const op = {
      op: 'nodes_replaced',
      node_ids: ['a', 'b'],
      positions: { a: { x: 1, y: 2 } },
      hidden_node_ids: ['a'],
      annotations: [note],
    };
    es.emit({ type: 'op', client_id: 'other', seq: 1, op });
    const release = client.holdLayoutSave();
    // Half drawn: nothing hidden or annotated yet, 'a' still at its old place.
    client.syncState({ node_refs: ['a'], positions: { a: { x: 50, y: 50 } } });
    expect(onHeldSaveReleased).not.toHaveBeenCalled();
    release();
    release();
    // The skipped snapshot is asked for again, once; a hold nothing skipped asks none.
    expect(onHeldSaveReleased).toHaveBeenCalledTimes(1);
    client.holdLayoutSave()();
    expect(onHeldSaveReleased).toHaveBeenCalledTimes(1);
    // Drawn: the canvas placed 'b' itself, which the server never had.
    const drawn = { positions: { a: { x: 1, y: 2 }, b: { x: 9, y: 9 } }, annotations: [note] };
    client.syncState({ ...drawn, node_refs: ['a', 'b'], hidden_node_ids: ['a'] });
    await flush();
    expect(fetchImpl.calls).toHaveLength(0);
    client.noteUserMoved(['b']);
    const moved = { ...drawn.positions, b: { x: 10, y: 10 } };
    client.syncState({ ...drawn, positions: moved, node_refs: ['a', 'b'], hidden_node_ids: ['a'] });
    await flush();
    expect(fetchImpl.calls[0].body.ops).toEqual([
      { op: 'node_moved', node_id: 'b', position: { x: 10, y: 10 } },
    ]);
  });

  it.each([
    ['a user removal', 'nodes_removed', ['a'], [{ id: 'b' }]],
    ['a local clear', 'nodes_replaced', [], []],
  ])(
    '%s is one explicit op, applied on its echo, past which a read keeps only members',
    async (_l, op, ids, left) => {
      const onRemoteOps = vi.fn();
      const { client, fetchImpl } = makeClient({ handlers: { onRemoteOps } });
      client.connect();
      const es = FakeEventSource.instances[0];
      es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      membershipOp(es, 'other', 'nodes_added', ['a', 'b'], 1);
      const { read, release } = gatedReads();
      const hydration = hydrateAddedNodes(client, ['a', 'b'], read);
      client.sendMembership(op, ids); // no autosave runs before the flush
      await flush();
      expect(fetchImpl.calls[0].body.ops).toEqual([{ op, node_ids: ids }]);
      expect(client.isMember('a')).toBe(true); // nothing changes before the echo
      membershipOp(es, 'client-me', op, ids, 2);
      expect(onRemoteOps.mock.calls.at(-1)[0]).toEqual([{ op, node_ids: ids }]);
      release();
      expect((await hydration).nodes).toEqual(left);
    }
  );

  it('a read across a server-applied replace keeps only the replacement', async () => {
    const onRemoteOps = vi.fn();
    const { client, fetchImpl } = makeClient({ handlers: { onRemoteOps } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    membershipOp(es, 'other', 'nodes_added', ['old'], 1);
    const { read, release } = gatedReads();
    const hydration = hydrateAddedNodes(client, ['old'], read);
    membershipOp(es, 'mcp-agent', 'nodes_replaced', ['new'], 2); // a saved-view push
    release();
    expect(await hydration).toEqual({ nodes: [], edges: [] });
    client.syncState({ node_refs: ['new'] }); // the push rendered it
    await flush();
    expect(fetchImpl.calls).toHaveLength(0);
    expect(onRemoteOps.mock.calls.map(([[op]]) => op.op)).toEqual([
      'nodes_added',
      'nodes_replaced',
    ]);
  });

  it.each(['graph_changes_discarded', 'graph_changes_merged'])(
    'a read across a %s that drops a node does not return it',
    async (op) => {
      const { client } = makeClient();
      client.connect();
      const es = FakeEventSource.instances[0];
      es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      membershipOp(es, 'other', 'nodes_added', ['gone', 'kept'], 1);
      const { read, release } = gatedReads();
      const hydration = hydrateAddedNodes(client, ['gone', 'kept'], read);
      es.emit({
        type: 'op',
        client_id: 'server',
        op: { op, removals: [], merge_id: 'm1', dropped_node_ids: ['gone'] },
        seq: 2,
      });
      expect([client.isMember('gone'), client.isMember('kept')]).toEqual([false, true]);
      release();
      expect((await hydration).nodes).toEqual([{ id: 'kept' }]);
    }
  );

  it('an own add is drawn only from its broadcast, from what it was sent with', async () => {
    const onRemoteOps = vi.fn();
    const { client, fetchImpl } = makeClient({ handlers: { onRemoteOps } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    const onDrawn = vi.fn();
    const edge = { id: 'e-x', source: 'x', target: 'y' };
    client.sendMembership('nodes_added', ['x'], { nodes: [{ id: 'x' }], edges: [edge], onDrawn });
    await flush();
    membershipOp(es, 'other', 'nodes_replaced', [], 1); // sequenced before the add
    expect([client.isMember('x'), onDrawn.mock.calls.length]).toEqual([false, 0]);
    membershipOp(es, 'client-me', 'nodes_added', ['x'], 2); // own broadcast is applied
    expect(onRemoteOps.mock.calls.map(([[op]]) => op.op)).toEqual([
      'nodes_replaced',
      'nodes_added',
    ]);
    const read = vi.fn();
    const sent = client.takeSentNodes(['x']);
    expect(await hydrateAddedNodes(client, ['x'], read, sent)).toEqual({
      nodes: [{ id: 'x' }],
      edges: [edge],
    });
    expect(read).not.toHaveBeenCalled();
    sent.onDrawn();
    expect(onDrawn).toHaveBeenCalledTimes(1);
    expect(client.takeSentNodes(['x']).nodes.size).toBe(0); // taken once
    // A replace the server found unchanged is not broadcast: its ack draws
    // the membership then held, a remote add broadcast before the ack included.
    // A loaded view's layout rides the replace, for the server to store with it.
    const view = { positions: { x: { x: 1, y: 2 } }, hidden_node_ids: ['x'], annotations: [] };
    client.sendMembership('nodes_replaced', ['x'], { nodes: [{ id: 'x' }], view });
    membershipOp(es, 'other', 'nodes_added', ['y'], 3);
    await flush();
    expect(fetchImpl.calls[1].body.ops).toEqual([
      { op: 'nodes_replaced', node_ids: ['x'], ...view },
    ]);
    expect(onRemoteOps.mock.calls.at(-1)[0]).toEqual([
      { op: 'nodes_replaced', node_ids: ['x', 'y'] },
    ]);
  });

  it('a resync runs the follow-ups of own adds it holds and lets go of lost ones', async () => {
    const { client } = makeClient();
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    const [held, lost, waiting] = [vi.fn(), vi.fn(), vi.fn()];
    client.sendMembership('nodes_added', ['x'], { nodes: [{ id: 'x' }], onDrawn: held });
    client.sendMembership('nodes_added', ['z'], { nodes: [{ id: 'z' }], onDrawn: lost });
    await flush(); // applied, but their broadcasts are lost to the reconnect
    client.sendMembership('nodes_added', ['y'], { nodes: [{ id: 'y' }], onDrawn: waiting });
    const pending = client.getPendingOps();
    client.setBaseline({ node_refs: ['x', 'y'] }, { seq: 9 });
    client.takeResyncedSentNodes(pending).onDrawn();
    expect([held, lost, waiting].map((f) => f.mock.calls.length)).toEqual([1, 0, 0]);
    expect([...client.takeSentNodes(['x', 'y', 'z']).nodes.keys()]).toEqual(['y']);
  });

  it('forwards a summon from another client and skips its own echo', () => {
    const onViewportSummoned = vi.fn();
    const { client } = makeClient({ handlers: { onViewportSummoned } });
    client.connect();
    const es = FakeEventSource.instances[0];
    const bounds = { x: 1, y: 2, width: 300, height: 200 };
    es.emit({ type: 'viewport_summoned', client_id: 'client-me', summoned_by: 'Me', bounds });
    expect(onViewportSummoned).not.toHaveBeenCalled();
    es.emit({ type: 'viewport_summoned', client_id: 'client-other', summoned_by: 'Ada', bounds });
    expect(onViewportSummoned).toHaveBeenCalledWith({
      bounds,
      summonedBy: 'Ada',
      sessionId: '1234-5678',
    });
  });

  it('forwards remote ops but suppresses echoes of its own client', async () => {
    const onRemoteOps = vi.fn();
    const { client } = makeClient({ handlers: { onRemoteOps } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'op', client_id: 'client-me', op: { op: 'node_moved', node_id: 'a' }, seq: 1 });
    expect(onRemoteOps).not.toHaveBeenCalled();
    es.emit({
      type: 'op',
      client_id: 'client-other',
      op: { op: 'node_moved', node_id: 'a' },
      seq: 2,
    });
    expect(onRemoteOps).toHaveBeenCalledWith([{ op: 'node_moved', node_id: 'a' }], {
      clientId: 'client-other',
      sessionId: '1234-5678',
    });
    expect(client.seq).toBe(2);
  });

  // Regression for the image-ingest echo-attribution fix: the browser that
  // pasted an image is the same browser that made the underlying HTTP POST
  // (backend/service/rest_api.py's ingest_session_image), but the server
  // broadcasts that op under a dedicated marker client id
  // (_HUMAN_IMAGE_INGEST_CLIENT_ID), not the pasting browser's own client_id —
  // specifically so this echo is NOT treated as a self-authored op and
  // dropped by the guard just above. Confirms the initiating client still
  // receives and applies the server's actual embedded/optimized result over
  // its own SSE subscription, rather than needing a bespoke response-body
  // round-trip.
  it('applies an image-ingest op even though the receiving client is the one that "sent" it, because the op carries a dedicated server client id', async () => {
    const onRemoteOps = vi.fn();
    const { client } = makeClient({ clientId: 'client-me', handlers: { onRemoteOps } });
    client.connect();
    const es = FakeEventSource.instances[0];
    const imageOp = {
      op: 'annotation_created',
      annotation: { id: 'img-1', type: 'image', image: { url: 'data:image/webp;base64,AA==' } },
    };
    // The pasting browser is 'client-me' — the same id whose fetch() reached
    // the ingest endpoint — but the broadcast is attributed to the server's
    // marker, not to 'client-me'.
    es.emit({ type: 'op', client_id: 'human-image-ingest', op: imageOp, seq: 1 });
    expect(onRemoteOps).toHaveBeenCalledWith([imageOp], {
      clientId: 'human-image-ingest',
      sessionId: '1234-5678',
    });
  });

  // Regression for the undo self-echo-drop fix
  // (smallfix-undo-inverse-op-dropped-as-own-echo): the browser that presses
  // Undo is the same browser whose fetch() reached the undo endpoint
  // (backend/core/session_manager.py's undo_last_action), but the server
  // broadcasts the replayed inverse op under a dedicated marker client id
  // (_UNDO_REPLAY_CLIENT_ID = "undo-replay"), not the undoing browser's own
  // client_id — mirroring the image-ingest fix just above, for the identical
  // reason: emitting it under the undoing browser's own client_id would make
  // this echo indistinguishable from a self-authored op and the guard above
  // would drop it, so the user who pressed Undo would be told "Action
  // undone" while their own canvas silently never changed (even though the
  // undo succeeded server-side and every other client saw it correctly).
  it('applies an undo-replay op even though the receiving client is the one that requested the undo, because the op carries a dedicated server client id', async () => {
    const onRemoteOps = vi.fn();
    const { client } = makeClient({ clientId: 'client-me', handlers: { onRemoteOps } });
    client.connect();
    const es = FakeEventSource.instances[0];
    const inverseOp = { op: 'annotation_created', annotation: { id: 'note-1', type: 'note' } };
    // The undoing browser is 'client-me' — the same id whose fetch() reached
    // the undo endpoint — but the broadcast is attributed to the server's
    // marker, not to 'client-me'.
    es.emit({ type: 'op', client_id: 'undo-replay', op: inverseOp, seq: 1 });
    expect(onRemoteOps).toHaveBeenCalledWith([inverseOp], {
      clientId: 'undo-replay',
      sessionId: '1234-5678',
    });
  });

  // foldLocalOp is App.jsx's other half of the image-ingest fix: applied
  // directly, ahead of the SSE echo above, so the sync baseline reflects the
  // new annotation immediately (see foldLocalOp's own docstring for why a
  // stale baseline would re-emit a redundant create). These cover the flip
  // side — that the *echo*, when it does arrive afterwards, does not then
  // re-fold the same (by-then possibly stale) creation-time content over a
  // baseline a local edit already advanced.
  describe('foldLocalOp', () => {
    it('advances the baseline immediately, so re-syncing the same state emits nothing', async () => {
      const { client, fetchImpl } = makeClient();
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      const annotation = { id: 'img-1', type: 'image', position: { x: 1, y: 1 } };
      client.foldLocalOp({ op: 'annotation_created', annotation });

      client.syncState({ annotations: [annotation] });
      await flush();
      expect(fetchImpl.calls).toHaveLength(0);
    });

    it('marks the annotation so the following echo does not re-fold stale content over a newer local edit', async () => {
      const { client, fetchImpl } = makeClient();
      client.connect();
      const es = FakeEventSource.instances[0];
      es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      const created = { id: 'img-1', type: 'image', position: { x: 1, y: 1 } };
      client.foldLocalOp({ op: 'annotation_created', annotation: created });

      // The user drags the just-created image before the echo arrives; the
      // normal edit-sync path advances the baseline to the new position.
      const moved = { id: 'img-1', type: 'image', position: { x: 99, y: 99 } };
      client.syncState({ annotations: [moved] });
      await flush();
      fetchImpl.calls.length = 0; // clear the move's own POST for a clean count below

      // The confirming echo now arrives, carrying the stale, pre-drag
      // position — folding it over the baseline again would revert the move.
      es.emit({
        type: 'op',
        client_id: 'human-image-ingest',
        op: { op: 'annotation_created', annotation: created },
        seq: 1,
      });

      // If the echo had wrongly re-folded the stale position, the baseline
      // would now disagree with the still-current (moved) canvas state and
      // this sync would emit a redundant correction. It must not.
      client.syncState({ annotations: [moved] });
      await flush();
      expect(fetchImpl.calls).toHaveLength(0);
    });

    it('only guards the one echo immediately following a local fold — a later, unrelated update for the same id folds normally', async () => {
      const { client, fetchImpl } = makeClient();
      client.connect();
      const es = FakeEventSource.instances[0];
      es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      const created = { id: 'img-1', type: 'image', position: { x: 1, y: 1 } };
      client.foldLocalOp({ op: 'annotation_created', annotation: created });
      // The one echo this guards against:
      es.emit({
        type: 'op',
        client_id: 'human-image-ingest',
        op: { op: 'annotation_created', annotation: created },
        seq: 1,
      });

      // A genuine later edit from a different collaborator must still fold —
      // the guard is one-shot, not a permanent block on this annotation id.
      const editedByOther = { id: 'img-1', type: 'image', position: { x: 50, y: 50 } };
      es.emit({
        type: 'op',
        client_id: 'client-other',
        op: { op: 'annotation_updated', annotation: editedByOther },
        seq: 2,
      });

      // Re-syncing the *original* (pre-edit) content is now a real change
      // from the baseline's point of view (which the collaborator's edit
      // should have advanced to `editedByOther`), so it must emit a
      // correcting op — proving the baseline picked up their update rather
      // than the guard having swallowed it.
      client.syncState({ annotations: [created] });
      await flush();
      expect(fetchImpl.calls).toHaveLength(1);
      expect(fetchImpl.calls[0].body.ops).toContainEqual({
        op: 'annotation_updated',
        annotation: created,
      });
    });
  });

  // task fbd32fc9 review round 7: resyncFromServer (App.jsx) folds recovered
  // ops that will flush under this client's own id — unlike foldLocalOp's
  // documented caller (image ingest, broadcast under a shared client id), so
  // foldLocalOp's echo-skip marker would never be consumed and could wrongly
  // swallow a *different* collaborator's later genuine edit to the same
  // annotation. foldOpIntoBaseline is the marker-free variant for that case.
  describe('foldOpIntoBaseline', () => {
    it('advances the baseline the same way foldLocalOp does', async () => {
      const { client, fetchImpl } = makeClient();
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      const annotation = { id: 'note-1', type: 'note', text: 'hi' };
      client.foldOpIntoBaseline({ op: 'annotation_created', annotation });

      client.syncState({ annotations: [annotation] });
      await flush();
      expect(fetchImpl.calls).toHaveLength(0); // baseline already matches; no redundant op
    });

    it('does not poison a later genuine remote edit to the same annotation, unlike foldLocalOp would', async () => {
      const { client, fetchImpl } = makeClient();
      client.connect();
      const es = FakeEventSource.instances[0];
      es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      const created = { id: 'note-1', type: 'note', text: 'hi' };
      client.foldOpIntoBaseline({ op: 'annotation_created', annotation: created });

      // A different collaborator edits the same annotation. If this had used
      // foldLocalOp instead, its marker would still be set (nothing had
      // consumed it — this client's own echo for `created` was never even
      // sent here), and this echo's fold would be wrongly skipped.
      const editedByOther = { id: 'note-1', type: 'note', text: 'edited by someone else' };
      es.emit({
        type: 'op',
        client_id: 'client-other',
        op: { op: 'annotation_updated', annotation: editedByOther },
        seq: 1,
      });

      // Re-syncing the *original* (pre-their-edit) content is now a real
      // change from the baseline's point of view — proving the baseline
      // picked up their update rather than a stale marker having swallowed it.
      client.syncState({ annotations: [created] });
      await flush();
      expect(fetchImpl.calls).toHaveLength(1);
      expect(fetchImpl.calls[0].body.ops).toContainEqual({
        op: 'annotation_updated',
        annotation: created,
      });
    });
  });

  describe('whenReady', () => {
    it('resolves immediately once the client is already ready', async () => {
      const { client } = makeClient();
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      await expect(client.whenReady()).resolves.toBeUndefined();
    });

    it('resolves once the first snapshot arrives for a not-yet-ready client', async () => {
      const { client } = makeClient();
      client.connect();
      let resolved = false;
      const p = client.whenReady().then(() => {
        resolved = true;
      });
      expect(resolved).toBe(false);
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      await p;
      expect(resolved).toBe(true);
    });

    it('resolves on a reconnect catch_up as well as a fresh snapshot', async () => {
      const { client } = makeClient();
      client.connect();
      let resolved = false;
      const p = client.whenReady().then(() => {
        resolved = true;
      });
      FakeEventSource.instances[0].emit({ type: 'catch_up', seq: 4, ops: [] });
      await p;
      expect(resolved).toBe(true);
    });

    it('resolves every pending waiter, not just the first', async () => {
      const { client } = makeClient();
      client.connect();
      const results = [];
      const p1 = client.whenReady().then(() => results.push(1));
      const p2 = client.whenReady().then(() => results.push(2));
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      await Promise.all([p1, p2]);
      expect(results.sort()).toEqual([1, 2]);
    });

    // Regression: without this, a caller awaiting whenReady() when the
    // session is switched away before the first snapshot ever arrives (e.g.
    // App.jsx's handleImageIngest, mid-paste) would hang forever, keeping
    // this whole client — and its closed EventSource — reachable and alive.
    it('resolves pending waiters on close(), never leaving one hanging', async () => {
      const { client } = makeClient();
      client.connect();
      let resolved = false;
      const p = client.whenReady().then(() => {
        resolved = true;
      });
      client.close();
      await p;
      expect(resolved).toBe(true);
    });
  });

  it('sendEdgesAdded enqueues and POSTs an edges_added op carrying the edges', async () => {
    const { client, fetchImpl } = makeClient();
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    const edge = { id: 'e1', source: 'a', target: 'b', type: 'RELATES_TO' };
    client.sendEdgesAdded([edge]);
    await flush();
    const posted = fetchImpl.calls.at(-1).body.ops;
    expect(fetchImpl.mock.calls.at(-1)[1].headers['X-Requested-With']).toBe('XMLHttpRequest');
    expect(posted).toContainEqual({ op: 'edges_added', edges: [edge] });
  });

  it('sendEdgesAdded ignores an empty or id-less edge list', () => {
    const { client, fetchImpl } = makeClient();
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    client.sendEdgesAdded([]);
    client.sendEdgesAdded([{ source: 'a', target: 'b' }]);
    expect(fetchImpl.calls).toHaveLength(0);
  });

  it('forwards a remote edges_added op to the host and never folds it into the mirror', async () => {
    const onRemoteOps = vi.fn();
    const { client, fetchImpl } = makeClient({ handlers: { onRemoteOps } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: { node_refs: ['a', 'b'] } } });
    const op = { op: 'edges_added', edges: [{ id: 'e1', source: 'a', target: 'b' }] };
    es.emit({ type: 'op', client_id: 'client-other', op, seq: 1 });
    expect(onRemoteOps).toHaveBeenCalledWith([op], {
      clientId: 'client-other',
      sessionId: '1234-5678',
    });
    // Edges are graph-derived, not mirror state: re-syncing the same node set
    // must emit nothing (the edge op left no residue that could echo back out).
    client.setBaseline({ node_refs: ['a', 'b'] });
    client.syncState({ node_refs: ['a', 'b'] });
    await flush();
    expect(fetchImpl.calls).toHaveLength(0);
  });

  it('applyOpToMirror leaves the mirror unchanged for an edges_added op', () => {
    const before = normalizeMirror({ node_refs: ['a', 'b'], hidden_edge_ids: ['x'] });
    const after = applyOpToMirror(before, {
      op: 'edges_added',
      edges: [{ id: 'e1', source: 'a', target: 'b' }],
    });
    expect(after).toEqual(before);
  });

  it('sendEdgesRemoved enqueues and POSTs an edges_removed op carrying the ids', async () => {
    const { client, fetchImpl } = makeClient();
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    client.sendEdgesRemoved(['e1', 'e2']);
    await flush();
    const posted = fetchImpl.calls.at(-1).body.ops;
    expect(posted).toContainEqual({ op: 'edges_removed', edge_ids: ['e1', 'e2'] });
  });

  it('sendEdgesRemoved ignores an empty or non-string id list', () => {
    const { client, fetchImpl } = makeClient();
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    client.sendEdgesRemoved([]);
    client.sendEdgesRemoved([null, 5]);
    expect(fetchImpl.calls).toHaveLength(0);
  });

  it('sendEdgesUpdated enqueues and POSTs an edges_updated op carrying the edges', async () => {
    const { client, fetchImpl } = makeClient();
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    const edge = { id: 'e1', type: 'DEPENDS_ON' };
    client.sendEdgesUpdated([edge]);
    await flush();
    const posted = fetchImpl.calls.at(-1).body.ops;
    expect(posted).toContainEqual({ op: 'edges_updated', edges: [edge] });
  });

  it('sendEdgesUpdated ignores an empty or id-less edge list', () => {
    const { client, fetchImpl } = makeClient();
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    client.sendEdgesUpdated([]);
    client.sendEdgesUpdated([{ type: 'DEPENDS_ON' }]);
    expect(fetchImpl.calls).toHaveLength(0);
  });

  it('forwards remote edges_removed / edges_updated ops without folding them into the mirror', async () => {
    const onRemoteOps = vi.fn();
    const { client, fetchImpl } = makeClient({ handlers: { onRemoteOps } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: { node_refs: ['a', 'b'] } } });
    const removed = { op: 'edges_removed', edge_ids: ['e1'] };
    const updated = { op: 'edges_updated', edges: [{ id: 'e1', type: 'DEPENDS_ON' }] };
    es.emit({ type: 'op', client_id: 'client-other', op: removed, seq: 1 });
    es.emit({ type: 'op', client_id: 'client-other', op: updated, seq: 2 });
    expect(onRemoteOps).toHaveBeenCalledWith([removed], {
      clientId: 'client-other',
      sessionId: '1234-5678',
    });
    expect(onRemoteOps).toHaveBeenCalledWith([updated], {
      clientId: 'client-other',
      sessionId: '1234-5678',
    });
    // Edges are graph-derived, not mirror state: re-syncing the same node set
    // must emit nothing (neither op left residue that could echo back out).
    client.setBaseline({ node_refs: ['a', 'b'] });
    client.syncState({ node_refs: ['a', 'b'] });
    await flush();
    expect(fetchImpl.calls).toHaveLength(0);
  });

  it('applyOpToMirror leaves the mirror unchanged for edges_removed / edges_updated ops', () => {
    const before = normalizeMirror({ node_refs: ['a', 'b'], hidden_edge_ids: ['x'] });
    expect(applyOpToMirror(before, { op: 'edges_removed', edge_ids: ['e1'] })).toEqual(before);
    expect(
      applyOpToMirror(before, { op: 'edges_updated', edges: [{ id: 'e1', type: 'DEPENDS_ON' }] })
    ).toEqual(before);
  });

  it('delivers an agent layout_applied op with its animation hint intact', () => {
    // The canvas animation seam (contract §9-§10) depends on the animation hint
    // and the originating client id surviving delivery: the frontend routes an
    // op carrying `animation` to the tweening channel and shows an "agent is
    // arranging" indicator for the reserved mcp-agent client.
    const onRemoteOps = vi.fn();
    const { client } = makeClient({ handlers: { onRemoteOps } });
    client.connect();
    const op = {
      op: 'layout_applied',
      positions: { a: { x: 10, y: 20 } },
      animation: { animate: true, duration_ms: 400, easing: 'ease-in-out' },
      seq: 3,
    };
    FakeEventSource.instances[0].emit({ type: 'op', client_id: 'mcp-agent', op, seq: 3 });
    expect(onRemoteOps).toHaveBeenCalledWith([op], {
      clientId: 'mcp-agent',
      sessionId: '1234-5678',
    });
    expect(onRemoteOps.mock.calls[0][0][0].animation).toEqual({
      animate: true,
      duration_ms: 400,
      easing: 'ease-in-out',
    });
  });

  it('advances seq from the ops POST response', async () => {
    const fetchImpl = makeFetch([
      { ok: true, status: 200, json: async () => ({ applied: [], seq: 42 }) },
    ]);
    const { client } = makeClient({ fetchImpl });
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    client.syncState({ hidden_node_ids: ['a'] });
    await flush();
    expect(client.seq).toBe(42);
  });

  it('setBaseline suppresses ops for state already on the server', async () => {
    const { client, fetchImpl } = makeClient();
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    client.setBaseline({ node_refs: ['a', 'b'] });
    client.syncState({ node_refs: ['a', 'b'] });
    await flush();
    expect(fetchImpl.calls).toHaveLength(0);
  });

  it('requeues ops on a 500 and drops them on a 400', async () => {
    vi.useFakeTimers();
    try {
      const fetchImpl = makeFetch([
        { ok: false, status: 500 },
        { ok: true, status: 200, json: async () => ({ seq: 1 }) },
      ]);
      const { client } = makeClient({ fetchImpl });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      client.syncState({ hidden_node_ids: ['a'] });
      await vi.advanceTimersByTimeAsync(30);
      expect(fetchImpl.calls).toHaveLength(1); // requeued, waiting out the backoff
      await vi.advanceTimersByTimeAsync(500); // _scheduleRetry's 500ms floor elapses
      expect(fetchImpl.calls).toHaveLength(2);
      expect(fetchImpl.calls[1].body.ops).toContainEqual({ op: 'nodes_hidden', node_ids: ['a'] });

      const dropFetch = makeFetch([{ ok: false, status: 400 }]);
      const onDropped = vi.fn();
      const { client: c2 } = makeClient({ fetchImpl: dropFetch, handlers: { onDropped } });
      c2.connect();
      FakeEventSource.instances[1].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      c2.syncState({ hidden_node_ids: ['x'] });
      await vi.advanceTimersByTimeAsync(30);
      expect(onDropped).toHaveBeenCalled();
      expect(dropFetch.calls).toHaveLength(1); // not retried
    } finally {
      vi.useRealTimers();
    }
  });

  // Review round 9 (PR #496 / task fbd32fc9): onDropped is invoked
  // synchronously from inside _flush(), before _flush's own `finally` gets a
  // chance to strip the batch out of _inFlightOps. A caller that reads
  // getPendingOps() from within its onDropped handler (App.jsx's
  // resyncFromServer, triggered by onDropped to converge the canvas back to
  // server truth) must see the dropped op already gone — otherwise the very
  // resync meant to drop it would instead resurrect it.
  it('a dropped op is already gone from getPendingOps by the time onDropped fires', async () => {
    vi.useFakeTimers();
    try {
      const dropFetch = makeFetch([{ ok: false, status: 400 }]);
      let pendingDuringDrop = null;
      const onDropped = vi.fn(() => {
        pendingDuringDrop = client.getPendingOps();
      });
      const { client } = makeClient({ fetchImpl: dropFetch, handlers: { onDropped } });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      client.syncState({ hidden_node_ids: ['x'] });
      await vi.advanceTimersByTimeAsync(30);

      expect(onDropped).toHaveBeenCalled();
      expect(pendingDuringDrop).toEqual([]);
    } finally {
      vi.useRealTimers();
    }
  });

  // Regression for the review finding on PR #527 (task-annotation-exclusive-
  // edit-leases): before the fix, 409/LeaseConflict fell into the generic
  // "429 / 5xx / unknown" branch, so a queued op rejected by another client's
  // live edit lease was requeued with its original, aging content and retried
  // on the backoff timer forever — silently, since onDropped only ever fired
  // for 400/413/404/410. Once the lease that was blocking it finally cleared,
  // that stale content would then replay unconditionally against whatever the
  // annotation's current state had become, silently overwriting real work.
  it('drops a 409/LeaseConflict op instead of retrying it forever, and never replays it once the conflict clears', async () => {
    vi.useFakeTimers();
    try {
      const fetchImpl = vi.fn(async () => ({ ok: false, status: 409 }));
      const onDropped = vi.fn();
      const { client } = makeClient({ fetchImpl, handlers: { onDropped } });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });

      client.syncState({ hidden_node_ids: ['a'] });
      await vi.advanceTimersByTimeAsync(30); // let the first flush's fetch settle

      // Terminal handling: onDropped fires with the 409 status so the UI can
      // tell the user their edit didn't apply, and the op is gone from the
      // queue rather than sitting there to be resent.
      expect(onDropped).toHaveBeenCalledTimes(1);
      expect(onDropped.mock.calls[0][1]).toBe(409);
      expect(onDropped.mock.calls[0][0][0].op).toBe('nodes_hidden');
      expect(client.getPendingOps()).toEqual([]);
      expect(fetchImpl).toHaveBeenCalledTimes(1);

      // Wait well past the retry-backoff window (500ms floor). If the silent-
      // infinite-retry bug were still present, the op would be resent here with
      // its original, now-stale content — exactly the replay this fix rules out.
      await vi.advanceTimersByTimeAsync(700);
      expect(fetchImpl).toHaveBeenCalledTimes(1);
      expect(onDropped).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not permanently wedge outbound delivery when a POST /ops never settles', async () => {
    vi.useFakeTimers();
    try {
      // Regression for the shared-session "moves silently stop persisting over
      // time" data-loss bug: a single hung POST (a half-open request held by a
      // proxy) used to leave `_flushing` stuck true forever, so every later op —
      // moves, node adds, everything — silently never reached the server, the
      // batch in flight was lost, and a reload showed none of it stored. The
      // request timeout must abort the stuck POST so delivery resumes.
      const bodies = [];
      let hang = true;
      const fetchImpl = vi.fn((url, opts) => {
        bodies.push(JSON.parse(opts.body));
        if (hang) {
          hang = false;
          return new Promise(() => {}); // first POST never settles
        }
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({ applied: [], seq: bodies.length }),
        });
      });
      const { client } = makeClient({ fetchImpl, requestTimeoutMs: 20 });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });

      // First move → its POST hangs.
      client.syncState({ node_refs: ['n0'], positions: { n0: { x: 1, y: 1 } } });
      await vi.advanceTimersByTimeAsync(10);
      // A later move made while the first request is still hung must still get out.
      client.syncState({ node_refs: ['n0'], positions: { n0: { x: 2, y: 2 } } });
      await vi.advanceTimersByTimeAsync(600); // past the 20ms timeout + the 500ms retry backoff

      expect(fetchImpl.mock.calls.length).toBeGreaterThan(1); // not wedged
      const allOps = bodies.flatMap((b) => b.ops || []);
      // Neither move is lost: the hung batch's op is requeued, the later one sent.
      expect(allOps).toContainEqual({ op: 'node_moved', node_id: 'n0', position: { x: 1, y: 1 } });
      expect(allOps).toContainEqual({ op: 'node_moved', node_id: 'n0', position: { x: 2, y: 2 } });
    } finally {
      vi.useRealTimers();
    }
  });

  // A failing server must not be re-hit on the flush debounce: after a
  // 429/5xx/network error the requeued batch — and any op enqueued meanwhile —
  // waits for _scheduleRetry's backoff (max(500, 4 * flushIntervalMs)).
  it.each([
    ['429', { ok: false, status: 429 }],
    ['503', { ok: false, status: 503 }],
    ['network error', new Error('network down')],
  ])('waits out the retry backoff before resending after a %s', async (_label, failure) => {
    vi.useFakeTimers();
    try {
      const fetchImpl = makeFetch([failure]);
      const { client } = makeClient({ fetchImpl });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      client.syncState({ hidden_node_ids: ['a'] });
      await vi.advanceTimersByTimeAsync(10);
      expect(fetchImpl.calls).toHaveLength(1);

      client.syncState({ hidden_node_ids: ['a', 'b'] }); // enqueued during the backoff
      await vi.advanceTimersByTimeAsync(480);
      expect(fetchImpl.calls).toHaveLength(1);

      await vi.advanceTimersByTimeAsync(40);
      expect(fetchImpl.calls).toHaveLength(2);
      expect(fetchImpl.calls[1].body.ops).toEqual([
        { op: 'nodes_hidden', node_ids: ['a'] },
        { op: 'nodes_hidden', node_ids: ['b'] },
      ]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('a flush debounced while the failing request was in flight does not pre-empt the backoff', async () => {
    vi.useFakeTimers();
    try {
      let failFirst;
      const firstSettled = new Promise((r) => {
        failFirst = r;
      });
      const fetchImpl = vi.fn(async () => {
        if (fetchImpl.mock.calls.length === 1) {
          await firstSettled;
          return { ok: false, status: 500 };
        }
        return { ok: true, status: 200, json: async () => ({ seq: 1 }) };
      });
      // Backoff is max(500, 4 * 100) = 500ms; the debounce is 100ms.
      const { client } = makeClient({ fetchImpl, flushIntervalMs: 100 });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      client.syncState({ hidden_node_ids: ['a'] });
      await vi.advanceTimersByTimeAsync(100);
      expect(fetchImpl).toHaveBeenCalledTimes(1); // in flight

      client.syncState({ hidden_node_ids: ['a', 'b'] }); // schedules a 100ms debounce
      await vi.advanceTimersByTimeAsync(10);
      failFirst();
      await vi.advanceTimersByTimeAsync(480);
      expect(fetchImpl).toHaveBeenCalledTimes(1);

      await vi.advanceTimersByTimeAsync(40);
      expect(fetchImpl).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('releases the flush guard and retries after a hung ops request times out', async () => {
    vi.useFakeTimers();
    try {
      // The heart of the wedge fix: a request that never settles must not leave
      // `_flushing` stuck true (which permanently blocks every later flush). After
      // the timeout it is released and the op is retried on a fresh request.
      const fetchImpl = vi.fn(() => new Promise(() => {})); // every POST hangs
      const { client } = makeClient({ fetchImpl, requestTimeoutMs: 20 });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      client.syncState({ hidden_node_ids: ['a'] });
      await vi.advanceTimersByTimeAsync(1200); // two 20ms timeouts, each followed by a 500ms backoff
      // Each hung POST times out and releases `_flushing`, so the client keeps
      // reattempting instead of freezing on the first hung request forever. If the
      // guard were never released, exactly one attempt would ever be made.
      expect(fetchImpl.mock.calls.length).toBeGreaterThan(1);
    } finally {
      vi.useRealTimers();
    }
  });

  // smallfix-sessionsync-backoff-residue-20260924: the catch path (network
  // error, request timeout) must cancel an in-flight debounce just like 5xx.
  it.each([
    ['network error', {}],
    ['request timeout', { requestTimeoutMs: 50 }],
  ])(
    'a flush debounced while a request failing with a %s was in flight does not pre-empt the backoff',
    async (label, overrides) => {
      vi.useFakeTimers();
      try {
        let failFirst;
        const firstSettled = new Promise((r) => {
          failFirst = r;
        });
        const fetchImpl = vi.fn(async () => {
          if (fetchImpl.mock.calls.length === 1) {
            if (label === 'request timeout') return new Promise(() => {});
            await firstSettled;
            throw new Error('network down');
          }
          return { ok: true, status: 200, json: async () => ({ seq: 1 }) };
        });
        // Backoff is max(500, 4 * 100) = 500ms; the debounce is 100ms.
        const { client } = makeClient({ fetchImpl, flushIntervalMs: 100, ...overrides });
        client.connect();
        FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
        client.syncState({ hidden_node_ids: ['a'] });
        await vi.advanceTimersByTimeAsync(100);
        expect(fetchImpl).toHaveBeenCalledTimes(1); // in flight

        client.syncState({ hidden_node_ids: ['a', 'b'] }); // schedules a 100ms debounce
        await vi.advanceTimersByTimeAsync(10);
        failFirst(); // the timeout variant fails at +50ms on its own
        await vi.advanceTimersByTimeAsync(480);
        expect(fetchImpl).toHaveBeenCalledTimes(1);

        await vi.advanceTimersByTimeAsync(80);
        expect(fetchImpl).toHaveBeenCalledTimes(2);
      } finally {
        vi.useRealTimers();
      }
    }
  );

  it('scales the retry backoff with flushIntervalMs above the 500ms floor', async () => {
    vi.useFakeTimers();
    try {
      const fetchImpl = makeFetch([{ ok: false, status: 503 }]);
      // Backoff is max(500, 4 * 200) = 800ms after the failure at +200ms.
      const { client } = makeClient({ fetchImpl, flushIntervalMs: 200 });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      client.syncState({ hidden_node_ids: ['a'] });
      await vi.advanceTimersByTimeAsync(200);
      expect(fetchImpl.calls).toHaveLength(1);

      await vi.advanceTimersByTimeAsync(780);
      expect(fetchImpl.calls).toHaveLength(1);

      await vi.advanceTimersByTimeAsync(40);
      expect(fetchImpl.calls).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('sends a new op on the normal debounce once a retry has succeeded', async () => {
    vi.useFakeTimers();
    try {
      const fetchImpl = makeFetch([{ ok: false, status: 503 }]);
      const { client } = makeClient({ fetchImpl });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      client.syncState({ hidden_node_ids: ['a'] });
      await vi.advanceTimersByTimeAsync(10);
      await vi.advanceTimersByTimeAsync(500); // the retry resends and succeeds
      expect(fetchImpl.calls).toHaveLength(2);

      client.syncState({ hidden_node_ids: ['a', 'b'] });
      await vi.advanceTimersByTimeAsync(10);
      expect(fetchImpl.calls).toHaveLength(3);
      expect(fetchImpl.calls[2].body.ops).toEqual([{ op: 'nodes_hidden', node_ids: ['b'] }]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('an op enqueued while the retry POST is in flight is sent once that POST settles', async () => {
    vi.useFakeTimers();
    try {
      let releaseRetry;
      const retrySettled = new Promise((r) => {
        releaseRetry = r;
      });
      const bodies = [];
      const fetchImpl = vi.fn(async (_url, opts) => {
        bodies.push(JSON.parse(opts.body));
        if (bodies.length === 1) return { ok: false, status: 503 };
        if (bodies.length === 2) await retrySettled;
        return { ok: true, status: 200, json: async () => ({ seq: bodies.length }) };
      });
      // Backoff is max(500, 4 * 20) = 500ms; the debounce is 20ms.
      const { client } = makeClient({ fetchImpl, flushIntervalMs: 20 });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      client.syncState({ hidden_node_ids: ['a'] });
      await vi.advanceTimersByTimeAsync(20);
      expect(bodies).toHaveLength(1);

      await vi.advanceTimersByTimeAsync(500); // the retry POST starts and hangs
      expect(bodies).toHaveLength(2);

      client.syncState({ hidden_node_ids: ['a', 'b'] });
      await vi.advanceTimersByTimeAsync(100);
      expect(bodies).toHaveLength(2);

      releaseRetry();
      await vi.advanceTimersByTimeAsync(20);
      expect(bodies).toHaveLength(3);
      expect(bodies[2].ops).toEqual([{ op: 'nodes_hidden', node_ids: ['b'] }]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('a snapshot arriving during the backoff does not pre-empt it', async () => {
    vi.useFakeTimers();
    try {
      const fetchImpl = makeFetch([{ ok: false, status: 503 }]);
      const { client } = makeClient({ fetchImpl });
      client.connect();
      const es = FakeEventSource.instances[0];
      es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      client.syncState({ hidden_node_ids: ['a'] });
      await vi.advanceTimersByTimeAsync(10);
      expect(fetchImpl.calls).toHaveLength(1);

      es.emit({ type: 'snapshot', seq: 1, session: { state: {} } });
      await vi.advanceTimersByTimeAsync(480);
      expect(fetchImpl.calls).toHaveLength(1);

      await vi.advanceTimersByTimeAsync(40);
      expect(fetchImpl.calls).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('a retry that fires while the stream is down keeps the op and sends it once the stream is back', async () => {
    vi.useFakeTimers();
    try {
      const fetchImpl = makeFetch([{ ok: false, status: 503 }]);
      const { client } = makeClient({ fetchImpl });
      client.connect();
      const es = FakeEventSource.instances[0];
      es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      client.syncState({ hidden_node_ids: ['a'] });
      await vi.advanceTimersByTimeAsync(10);
      es.error(false); // transient drop: not ready until the stream catches up
      await vi.advanceTimersByTimeAsync(1000);
      expect(fetchImpl.calls).toHaveLength(1);
      expect(client.getPendingOps()).toEqual([{ op: 'nodes_hidden', node_ids: ['a'] }]);

      es.emit({ type: 'catch_up', seq: 0, ops: [] });
      await vi.advanceTimersByTimeAsync(10);
      expect(fetchImpl.calls).toHaveLength(2);
      expect(fetchImpl.calls[1].body.ops).toEqual([{ op: 'nodes_hidden', node_ids: ['a'] }]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('close() during an armed backoff sends nothing more', async () => {
    vi.useFakeTimers();
    try {
      const fetchImpl = makeFetch([{ ok: false, status: 503 }]);
      const { client } = makeClient({ fetchImpl });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      client.syncState({ hidden_node_ids: ['a'] });
      await vi.advanceTimersByTimeAsync(10);
      client.close();
      await vi.advanceTimersByTimeAsync(2000);
      expect(fetchImpl.calls).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('folds a remote op into the baseline so re-syncing the same state emits nothing (echo-safe)', async () => {
    const onRemoteOps = vi.fn();
    const { client, fetchImpl } = makeClient({ handlers: { onRemoteOps } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    client.setBaseline({ node_refs: ['a'] });
    // Another client adds node 'b'; the host applies it locally.
    es.emit({
      type: 'op',
      client_id: 'client-other',
      op: { op: 'nodes_added', node_ids: ['b'] },
      seq: 1,
    });
    expect(onRemoteOps).toHaveBeenCalledTimes(1);
    // The host's resulting snapshot now contains 'b' — but it must not echo back.
    client.syncState({ node_refs: ['a', 'b'] });
    await flush();
    expect(fetchImpl.calls).toHaveLength(0);
  });

  it('exposes the baseline position a node was moved to (for placing async-added nodes)', () => {
    const { client } = makeClient();
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    es.emit({ type: 'op', client_id: 'other', op: { op: 'nodes_added', node_ids: ['a'] }, seq: 1 });
    es.emit({
      type: 'op',
      client_id: 'other',
      op: { op: 'node_moved', node_id: 'a', position: { x: 7, y: 8 } },
      seq: 2,
    });
    expect(client.baselinePosition('a')).toEqual({ x: 7, y: 8 });
    expect(client.baselinePosition('missing')).toBeNull();
  });

  it('isolates a poison-pill op: a rejected multi-op batch resends singly, dropping only the bad op', async () => {
    vi.useFakeTimers();
    try {
      const onDropped = vi.fn();
      // The server rejects any batch containing the annotation op; valid ops pass.
      const fetchImpl = vi.fn(async (url, opts) => {
        const ops = JSON.parse(opts.body).ops;
        if (ops.some((o) => o.op === 'annotation_created')) return { ok: false, status: 400 };
        return { ok: true, status: 200, json: async () => ({ seq: 1 }) };
      });
      fetchImpl.calls = () => fetchImpl.mock.calls.map(([, o]) => JSON.parse(o.body).ops);
      const { client } = makeClient({ fetchImpl, handlers: { onDropped } });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      client.syncState({
        hidden_node_ids: ['a'],
        annotations: [{ id: 'n1', kind: 'note', text: 'x' }],
      });
      await vi.advanceTimersByTimeAsync(60);
      // The valid nodes_added was delivered in its own batch; the annotation was dropped.
      const sent = fetchImpl.calls();
      expect(sent.some((ops) => ops.length === 1 && ops[0].op === 'nodes_hidden')).toBe(true);
      expect(onDropped).toHaveBeenCalled();
      expect(onDropped.mock.calls.at(-1)[0][0].op).toBe('annotation_created');
    } finally {
      vi.useRealTimers();
    }
  });

  it('teardown flush drains every queued op in force-single mode (close() loses none)', async () => {
    vi.useFakeTimers();
    try {
      // First POST (the multi-op batch) is terminally rejected, flipping the client
      // into force-single recovery with the whole batch requeued.
      const fetchImpl = makeFetch([{ ok: false, status: 400 }]);
      // Long debounce so no automatic re-flush races the explicit teardown flush.
      const { client } = makeClient({ fetchImpl, flushIntervalMs: 60_000 });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      client.syncState({ hidden_node_ids: ['a'], hidden_edge_ids: ['h'] }); // 2 ops in one batch
      await client.flush();
      expect(fetchImpl.calls).toHaveLength(1); // rejected batch, both ops requeued

      client.flush();
      client.close();
      await vi.advanceTimersByTimeAsync(10);
      // Both requeued ops left as their own single-op batches despite close().
      const singles = fetchImpl.calls.slice(1).map((c) => c.body.ops);
      expect(singles).toEqual([
        [{ op: 'nodes_hidden', node_ids: ['a'] }],
        [{ op: 'edges_hidden', edge_ids: ['h'] }],
      ]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('teardown force-single flush reports the current single-op POST as pending', async () => {
    let releasePost;
    const postGate = new Promise((resolve) => {
      releasePost = resolve;
    });
    let call = 0;
    const fetchImpl = vi.fn(async (url, opts) => {
      fetchImpl.calls.push({ url, body: JSON.parse(opts.body) });
      call += 1;
      if (call === 1) return { ok: false, status: 400 };
      if (call === 2) await postGate;
      return { ok: true, status: 200, json: async () => ({ applied: [], seq: call }) };
    });
    fetchImpl.calls = [];
    const { client } = makeClient({ fetchImpl, flushIntervalMs: 60_000 });
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    client.syncState({ hidden_node_ids: ['a'], hidden_edge_ids: ['h'] });
    await client.flush(); // batch rejected -> force-single, both ops requeued

    const flushPromise = client.flush();
    expect(fetchImpl.calls).toHaveLength(2);
    expect(fetchImpl.calls[1].body.ops).toEqual([{ op: 'nodes_hidden', node_ids: ['a'] }]);
    expect(client.getPendingOps()).toEqual([{ op: 'nodes_hidden', node_ids: ['a'] }]);

    releasePost();
    await flushPromise;
    expect(client.getPendingOps()).toEqual([]);
    expect(fetchImpl.calls[2].body.ops).toEqual([{ op: 'edges_hidden', edge_ids: ['h'] }]);
  });

  it('teardown flush drains the remainder even while a force-single op is in flight', async () => {
    vi.useFakeTimers();
    try {
      let release;
      const gate = new Promise((r) => {
        release = r;
      });
      let call = 0;
      // Call 1: the multi-op batch, terminally rejected (enters force-single).
      // Call 2: the debounced single-op resend, held in flight across teardown.
      const fetchImpl = vi.fn(async (url, opts) => {
        fetchImpl.sent.push(JSON.parse(opts.body).ops);
        call += 1;
        if (call === 1) return { ok: false, status: 400 };
        if (call === 2) await gate;
        return { ok: true, status: 200, json: async () => ({ seq: 1 }) };
      });
      fetchImpl.sent = [];
      const { client } = makeClient({ fetchImpl, flushIntervalMs: 1 });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      client.syncState({ hidden_node_ids: ['a'], hidden_edge_ids: ['h'], dimmed_node_ids: ['e'] }); // 3 ops
      await client.flush(); // batch rejected → force-single, all 3 requeued
      await vi.advanceTimersByTimeAsync(10); // debounce resends op 1, which now hangs
      expect(fetchImpl.sent).toHaveLength(2);

      client.flush();
      client.close();
      await vi.advanceTimersByTimeAsync(10);
      release();
      expect(fetchImpl.sent.slice(2)).toEqual([
        [{ op: 'edges_hidden', edge_ids: ['h'] }],
        [{ op: 'nodes_dimmed', node_ids: ['e'] }],
      ]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('teardown flush sends queued ops even if the stream never became ready', async () => {
    // A client can be swapped out (session switch) before its stream ever
    // delivers a first snapshot. flush() must not drop ops queued in that
    // window — only the debounced auto-flush should wait for _ready.
    const { client, fetchImpl } = makeClient({ flushIntervalMs: 60_000 });
    client.connect();
    client.syncState({ hidden_node_ids: ['a'] });
    await flush();
    expect(fetchImpl.calls).toHaveLength(0); // never-ready: auto-flush stays quiet

    await client.flush();
    expect(fetchImpl.calls).toHaveLength(1);
    expect(fetchImpl.calls[0].body.ops).toContainEqual({ op: 'nodes_hidden', node_ids: ['a'] });
  });

  it('dispatches session lifecycle events to handlers', () => {
    const onSessionRenamed = vi.fn();
    const onSessionDeleted = vi.fn();
    const { client } = makeClient({ handlers: { onSessionRenamed, onSessionDeleted } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'session_renamed', name: 'Team map' });
    es.emit({ type: 'session_deleted', deleted_by: 'client-other' });
    expect(onSessionRenamed).toHaveBeenCalledWith('Team map');
    expect(onSessionDeleted).toHaveBeenCalledWith('client-other', null);
  });

  it('delivers a server-only staged op even when it carries this client id (another tab)', () => {
    const onRemoteOps = vi.fn();
    const { client } = makeClient({ handlers: { onRemoteOps } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, roster: [] });
    es.emit({
      type: 'op',
      seq: 1,
      client_id: client.clientId,
      op: { op: 'write_mode_changed', write_mode: 'staged' },
    });
    expect(onRemoteOps).toHaveBeenCalledWith(
      [{ op: 'write_mode_changed', write_mode: 'staged' }],
      expect.anything()
    );
  });

  it('passes the deleted session write mode on, so a staged one is replaced staged', () => {
    const onSessionDeleted = vi.fn();
    const { client } = makeClient({ handlers: { onSessionDeleted } });
    client.connect();
    FakeEventSource.instances[0].emit({
      type: 'session_deleted',
      deleted_by: 'client-other',
      write_mode: 'staged',
    });
    expect(onSessionDeleted).toHaveBeenCalledWith('client-other', 'staged');
  });

  it('passes since_seq once a seq is known and stops after close', async () => {
    const { client, fetchImpl } = makeClient();
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 7, session: { state: {} } });
    client.close();
    client.syncState({ node_refs: ['a'] });
    await flush();
    expect(fetchImpl.calls).toHaveLength(0);
    expect(FakeEventSource.instances[0].closed).toBe(true);
  });

  it('schedules a backoff reconnect when the handshake is rejected (readyState CLOSED)', () => {
    vi.useFakeTimers();
    try {
      const { client } = makeClient();
      client.connect();
      expect(FakeEventSource.instances).toHaveLength(1);

      // Simulate a 429 handshake failure: EventSource moves to readyState CLOSED.
      FakeEventSource.instances[0].error(true);

      // The dead source must be torn down immediately.
      expect(client.connected).toBe(false);
      expect(FakeEventSource.instances[0].closed).toBe(true);

      // No new connection yet — reconnect is on a backoff timer.
      expect(FakeEventSource.instances).toHaveLength(1);

      // After the backoff fires a fresh EventSource is opened.
      vi.advanceTimersByTime(5000);
      expect(FakeEventSource.instances).toHaveLength(2);
      expect(client.connected).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not schedule a backoff reconnect for transient errors on an open stream', () => {
    vi.useFakeTimers();
    try {
      const { client } = makeClient();
      client.connect();
      const es = FakeEventSource.instances[0];
      es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });

      // Transient drop on already-open stream — native reconnect handles it.
      es.error(false);

      // Source is still registered (browser is reconnecting natively).
      expect(client.connected).toBe(true);
      // No new EventSource is created by our code.
      vi.advanceTimersByTime(5000);
      expect(FakeEventSource.instances).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('cancels the scheduled backoff reconnect when close() is called', () => {
    vi.useFakeTimers();
    try {
      const { client } = makeClient();
      client.connect();
      FakeEventSource.instances[0].error(true); // schedules reconnect
      client.close();

      // Reconnect timer was cancelled; no new connection fires.
      vi.advanceTimersByTime(5000);
      expect(FakeEventSource.instances).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('proactively chunks an oversized queue against the server batch caps (R9)', async () => {
    vi.useFakeTimers();
    try {
      const fetchImpl = makeFetch([
        { ok: true, status: 200, json: async () => ({ seq: 200 }) },
        { ok: true, status: 200, json: async () => ({ seq: 400 }) },
        { ok: true, status: 200, json: async () => ({ seq: 600 }) },
      ]);
      const { client } = makeClient({ fetchImpl });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });

      // 600 distinct annotation_created ops — one op per annotation id — well
      // over the server's 200-op rate burst (and its 500-op batch cap) but
      // nowhere near the byte cap.
      const annotations = Array.from({ length: 600 }, (_, i) => ({
        id: `ann-${i}`,
        kind: 'note',
        text: 'x',
        position: { x: 0, y: 0 },
      }));
      client.syncState({ annotations });

      // Let the debounced flush chain run to completion (each flush's `finally`
      // reschedules the next one while the queue is non-empty).
      await vi.advanceTimersByTimeAsync(50);

      expect(fetchImpl.calls).toHaveLength(3);
      expect(fetchImpl.calls[0].body.ops).toHaveLength(200);
      expect(fetchImpl.calls[1].body.ops).toHaveLength(200);
      expect(fetchImpl.calls[2].body.ops).toHaveLength(200);
    } finally {
      vi.useRealTimers();
    }
  });

  // A 429 between chunks requeues that chunk at the front, so the backlog
  // behind it still drains in order once the backoff has passed. 600 ops,
  // not 400: with a chunk still queued behind the rejected one, requeueing it
  // at the back instead would reorder delivery.
  it('drains a chunked queue in order across a 429 on a middle chunk (R9)', async () => {
    vi.useFakeTimers();
    try {
      const fetchImpl = makeFetch([
        { ok: true, status: 200, json: async () => ({ seq: 200 }) },
        { ok: false, status: 429 },
        { ok: true, status: 200, json: async () => ({ seq: 400 }) },
        { ok: true, status: 200, json: async () => ({ seq: 600 }) },
      ]);
      const { client } = makeClient({ fetchImpl });
      client.connect();
      FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
      const ops = Array.from({ length: 600 }, (_, i) => ({
        op: 'nodes_added',
        node_ids: [`n${i}`],
      }));
      client.sendOps(ops);

      await vi.advanceTimersByTimeAsync(600); // past the 500ms retry backoff

      expect(fetchImpl.calls.map((c) => c.body.ops.length)).toEqual([200, 200, 200, 200]);
      expect(fetchImpl.calls[2].body.ops).toEqual(fetchImpl.calls[1].body.ops);
      const delivered = [0, 2, 3].flatMap((i) => fetchImpl.calls[i].body.ops);
      expect(delivered).toEqual(ops);
      expect(client.getPendingOps()).toEqual([]);
    } finally {
      vi.useRealTimers();
    }
  });

  // The client's byte cap (MAX_BATCH_BYTES, 240 KiB of JSON.stringify output,
  // below the server's 256 KiB) is not exported, so it is restated here.
  const CLIENT_BATCH_BYTES = 240 * 1024;
  const opOfBytes = (bytes) => {
    const shell = JSON.stringify({ op: 'nodes_hidden', node_ids: [''] }).length;
    return { op: 'nodes_hidden', node_ids: ['x'.repeat(bytes - shell)] };
  };
  const opsBytes = (ops) => ops.reduce((sum, op) => sum + JSON.stringify(op).length, 0);

  it('splits a queue by the byte cap, keeping every POST under it', async () => {
    const fetchImpl = makeFetch();
    const { client } = makeClient({ fetchImpl });
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    const ops = [0, 1, 2].map(() => opOfBytes(100 * 1024));
    client.sendOps(ops);

    await client.flush();
    await client.flush();

    expect(fetchImpl.calls.map((c) => c.body.ops.length)).toEqual([2, 1]);
    expect(fetchImpl.calls.flatMap((c) => c.body.ops)).toEqual(ops);
    for (const call of fetchImpl.calls) {
      expect(opsBytes(call.body.ops)).toBeLessThanOrEqual(CLIENT_BATCH_BYTES);
    }
  });

  it('sends a batch that exactly fills the byte cap as one POST', async () => {
    const fetchImpl = makeFetch();
    const { client } = makeClient({ fetchImpl });
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    const ops = [opOfBytes(CLIENT_BATCH_BYTES / 2), opOfBytes(CLIENT_BATCH_BYTES / 2)];
    expect(opsBytes(ops)).toBe(CLIENT_BATCH_BYTES);
    client.sendOps(ops);

    await client.flush();

    expect(fetchImpl.calls).toHaveLength(1);
    expect(fetchImpl.calls[0].body.ops).toEqual(ops);
  });

  // An op over the byte cap on its own can never fit a batch; it is still
  // sent alone, so the server's 413 drops it through onDropped and the ops
  // behind it are not stalled.
  it('sends an op over the byte cap alone and drains past it on its 413', async () => {
    const fetchImpl = makeFetch([{ ok: false, status: 413, json: async () => ({}) }]);
    const onDropped = vi.fn();
    const { client } = makeClient({ fetchImpl, handlers: { onDropped } });
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    const oversized = opOfBytes(CLIENT_BATCH_BYTES + 1024);
    const small = { op: 'nodes_added', node_ids: ['after'] };
    client.sendOps([oversized, small]);

    await client.flush();
    await client.flush();

    expect(fetchImpl.calls.map((c) => c.body.ops)).toEqual([[oversized], [small]]);
    expect(onDropped).toHaveBeenCalledTimes(1);
    expect(onDropped).toHaveBeenCalledWith([oversized], 413, {});
    expect(client.getPendingOps()).toEqual([]);
  });

  it('ignores a duplicate or stale sequenced op event (R15)', () => {
    const onRemoteOps = vi.fn();
    const { client } = makeClient({ handlers: { onRemoteOps } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 5, session: { state: {} } });

    es.emit({
      type: 'op',
      client_id: 'client-other',
      op: { op: 'nodes_added', node_ids: ['a'] },
      seq: 6,
    });
    expect(onRemoteOps).toHaveBeenCalledTimes(1);
    expect(client.seq).toBe(6);

    // A duplicate delivery of the same seq (e.g. queued before catch-up and
    // replayed again by catch-up) must not be re-applied.
    es.emit({
      type: 'op',
      client_id: 'client-other',
      op: { op: 'nodes_added', node_ids: ['a'] },
      seq: 6,
    });
    expect(onRemoteOps).toHaveBeenCalledTimes(1);
    expect(client.seq).toBe(6);

    // A stale seq (older than what's already applied) is ignored too.
    es.emit({
      type: 'op',
      client_id: 'client-other',
      op: { op: 'nodes_added', node_ids: ['b'] },
      seq: 4,
    });
    expect(onRemoteOps).toHaveBeenCalledTimes(1);
    expect(client.seq).toBe(6);
  });

  it('reconnect since_seq reflects applied stream events, not the POST-inflated _seq', async () => {
    // Scenario: our own ops POST response advances _seq to 11, but a concurrent op
    // at seq 10 from another client hasn't arrived on the SSE stream yet.
    // If a disconnect/reconnect happens in that gap and uses _seq (11) as since_seq,
    // the server's ops_since(11) returns nothing — the missing seq-10 op is silently
    // dropped forever. since_seq must use _appliedSeq (highest seq actually delivered
    // from the stream) so the server's catch_up includes seq 10.
    const fetchImpl = makeFetch([
      { ok: true, status: 200, json: async () => ({ applied: [], seq: 11 }) },
    ]);
    const { client } = makeClient({ fetchImpl });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 9, session: { state: {} } });

    // Our own op is assigned seq 11 by the server — _seq advances to 11 via POST
    // response, but _appliedSeq stays at 9 (no stream event for 10 or 11 yet).
    client.syncState({ hidden_node_ids: ['mine'] });
    await flush();
    expect(client.seq).toBe(11); // _seq = 11 (POST-inflated)

    // Disconnect: terminal error tears down the source and nulls _source.
    es.error(true);
    expect(client.connected).toBe(false);

    // Reconnect (bypassing the backoff timer — we fire connect() directly as the
    // timer callback would).
    client.connect();

    expect(FakeEventSource.instances).toHaveLength(2);
    const reconnectUrl = new URL(FakeEventSource.instances[1].url, 'http://x');
    // Must use _appliedSeq (9), not _seq (11), so the server replays seq 10.
    expect(reconnectUrl.searchParams.get('since_seq')).toBe('9');
  });

  // App.jsx's resyncFromServer refetches a reload payload whose seq is below
  // this, so it must track what the stream applied, not the POST-inflated seq.
  it('appliedSeq reports the highest seq applied from the stream, not the POST-inflated seq', async () => {
    const fetchImpl = makeFetch([
      { ok: true, status: 200, json: async () => ({ applied: [], seq: 11 }) },
    ]);
    const { client } = makeClient({ fetchImpl });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 5, session: { state: {} } });
    expect(client.appliedSeq).toBe(5);

    es.emit({
      type: 'op',
      client_id: 'client-other',
      op: { op: 'nodes_hidden', node_ids: ['a'] },
      seq: 6,
    });
    expect(client.appliedSeq).toBe(6);

    client.syncState({ hidden_node_ids: ['mine'] });
    await flush();
    expect(client.seq).toBe(11);
    expect(client.appliedSeq).toBe(6);

    es.emit({ type: 'catch_up', seq: 12, ops: [], roster: [], claims: {} });
    expect(client.appliedSeq).toBe(12);
  });

  it('reconnect since_seq tracks the highest seq delivered by the stream, including remote ops', () => {
    const { client } = makeClient();
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 5, session: { state: {} } });

    // A remote op at seq 6 arrives via the stream — _appliedSeq advances to 6.
    es.emit({
      type: 'op',
      client_id: 'client-other',
      op: { op: 'nodes_added', node_ids: ['a'] },
      seq: 6,
    });

    // Disconnect and reconnect.
    es.error(true);
    client.connect();

    expect(FakeEventSource.instances).toHaveLength(2);
    const reconnectUrl = new URL(FakeEventSource.instances[1].url, 'http://x');
    expect(reconnectUrl.searchParams.get('since_seq')).toBe('6');
  });

  it('still applies a concurrent op whose broadcast arrives after our own POST response advanced _seq ahead of it (R15)', async () => {
    // Two clients editing at once: another client's op lands at seq 10 and its
    // broadcast is in flight; our own op is assigned seq 11 by the server, and
    // the POST response for it (a separate HTTP round-trip from the SSE
    // stream) arrives *before* the other client's seq-10 broadcast does. The
    // dedup guard must not mistake "our own _seq is already past 10" for
    // "we've already applied 10" — that op was never delivered to us yet.
    const onRemoteOps = vi.fn();
    const fetchImpl = makeFetch([
      { ok: true, status: 200, json: async () => ({ applied: [], seq: 11 }) },
    ]);
    const { client } = makeClient({ fetchImpl, handlers: { onRemoteOps } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 9, session: { state: {} } });

    client.syncState({ hidden_node_ids: ['mine'] });
    await flush();
    expect(client.seq).toBe(11); // advanced eagerly by the POST response

    // The other client's earlier (lower-seq) op now arrives over the still-open
    // SSE stream — it must still be applied, not dropped as "stale".
    es.emit({
      type: 'op',
      client_id: 'client-other',
      op: { op: 'nodes_hidden', node_ids: ['theirs'] },
      seq: 10,
    });
    expect(onRemoteOps).toHaveBeenCalledTimes(1);
    expect(onRemoteOps).toHaveBeenCalledWith([{ op: 'nodes_hidden', node_ids: ['theirs'] }], {
      clientId: 'client-other',
      sessionId: '1234-5678',
    });
  });
});

// ── Presence + selection claims (design step 7) ────────────────────────────
describe('SessionSyncClient presence + claims', () => {
  const roster = [
    { client_id: 'client-me', display_name: 'Me', color: '#111' },
    { client_id: 'client-other', display_name: 'Ada', color: '#e6194b' },
  ];

  it('seeds roster and claims from a snapshot, excluding own claims', () => {
    const onPresence = vi.fn();
    const onSelections = vi.fn();
    const { client } = makeClient({ handlers: { onPresence, onSelections } });
    client.connect();
    FakeEventSource.instances[0].emit({
      type: 'snapshot',
      seq: 0,
      session: { state: {} },
      roster,
      claims: { 'node-a': 'client-other', 'node-b': 'client-me' },
    });
    expect(onPresence).toHaveBeenLastCalledWith(roster);
    // Own claim on node-b is excluded; the remote claim is resolved to colour+name.
    expect(client.getRemoteSelections()).toEqual({
      'node-a': { clientId: 'client-other', color: '#e6194b', displayName: 'Ada' },
    });
    expect(onSelections).toHaveBeenLastCalledWith(client.getRemoteSelections());
  });

  it('adds and removes roster members on join / leave and drops departed claims', () => {
    const onPresence = vi.fn();
    const onSelections = vi.fn();
    const { client } = makeClient({ handlers: { onPresence, onSelections } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({
      type: 'snapshot',
      seq: 0,
      session: { state: {} },
      roster,
      claims: { 'node-a': 'client-other' },
    });
    expect(client.getRemoteSelections()['node-a']).toBeTruthy();

    es.emit({ type: 'presence_left', client_id: 'client-other' });
    expect(client.getRoster().map((m) => m.client_id)).toEqual(['client-me']);
    // The departed member's claim marker is released.
    expect(client.getRemoteSelections()).toEqual({});

    es.emit({
      type: 'presence_joined',
      member: { client_id: 'client-3', display_name: 'Zoe', color: '#3cb44b' },
    });
    expect(client.getRoster().map((m) => m.client_id)).toContain('client-3');
  });

  it('tracks remote claim / release ops but ignores its own echoes', () => {
    const { client } = makeClient();
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} }, roster, claims: {} });

    es.emit({
      type: 'op',
      client_id: 'client-other',
      op: { op: 'selection_claimed', element_ids: ['node-a', 'node-b'] },
    });
    expect(Object.keys(client.getRemoteSelections()).sort()).toEqual(['node-a', 'node-b']);

    es.emit({
      type: 'op',
      client_id: 'client-other',
      op: { op: 'selection_released', element_ids: ['node-a'] },
    });
    expect(Object.keys(client.getRemoteSelections())).toEqual(['node-b']);

    // Our own claim echo must not render as a remote marker.
    es.emit({
      type: 'op',
      client_id: 'client-me',
      op: { op: 'selection_claimed', element_ids: ['node-c'] },
    });
    expect(client.getRemoteSelections()['node-c']).toBeUndefined();
  });

  it('setLocalSelection emits claim for added and release for removed ids', async () => {
    const { client, fetchImpl } = makeClient();
    client.connect();
    FakeEventSource.instances[0].emit({
      type: 'snapshot',
      seq: 0,
      session: { state: {} },
      roster,
      claims: {},
    });

    client.setLocalSelection(['node-a', 'node-b']);
    await flush();
    const first = fetchImpl.calls.at(-1).body.ops;
    expect(first).toContainEqual({ op: 'selection_claimed', element_ids: ['node-a', 'node-b'] });

    client.setLocalSelection(['node-b', 'node-c']);
    await flush();
    const ops = fetchImpl.calls.flatMap((c) => c.body.ops);
    expect(ops).toContainEqual({ op: 'selection_released', element_ids: ['node-a'] });
    expect(ops).toContainEqual({ op: 'selection_claimed', element_ids: ['node-c'] });

    // Re-declaring the same selection is a no-op (no new ops).
    const before = fetchImpl.calls.length;
    client.setLocalSelection(['node-b', 'node-c']);
    await flush();
    expect(fetchImpl.calls.length).toBe(before);
  });

  it('re-advertises the local selection on reconnect (server dropped it on disconnect)', async () => {
    const { client, fetchImpl } = makeClient();
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} }, roster, claims: {} });
    client.setLocalSelection(['node-a']);
    await flush();

    // Reconnect delivers a catch_up: the local selection is re-advertised so
    // other clients get the marker back.
    es.emit({ type: 'catch_up', seq: 1, ops: [], roster, claims: {} });
    await flush();
    const reclaims = fetchImpl.calls
      .flatMap((c) => c.body.ops)
      .filter((o) => o.op === 'selection_claimed' && o.element_ids.includes('node-a'));
    expect(reclaims.length).toBeGreaterThanOrEqual(2); // initial claim + reconnect re-advertise
  });

  it('does not queue renewal claims while the stream is disconnected', () => {
    vi.useFakeTimers();
    try {
      const { client, fetchImpl } = makeClient();
      client.connect();
      const es = FakeEventSource.instances[0];
      es.emit({ type: 'snapshot', seq: 0, session: { state: {} }, roster, claims: {} });
      client.setLocalSelection(['node-a']);
      vi.advanceTimersByTime(5); // let the initial claim flush
      const afterClaim = fetchImpl.calls.length;
      expect(afterClaim).toBeGreaterThan(0);

      es.error(); // stream drops → not ready
      vi.advanceTimersByTime(60_000); // several renewal intervals pass
      // No new ops were sent while disconnected (renewals are skipped).
      expect(fetchImpl.calls.length).toBe(afterClaim);
    } finally {
      vi.useRealTimers();
    }
  });

  it('expires a remote claim client-side once its TTL passes', () => {
    let now = 1000;
    const { client } = makeClient({ nowFn: () => now });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} }, roster, claims: {} });
    es.emit({
      type: 'op',
      client_id: 'client-other',
      op: { op: 'selection_claimed', element_ids: ['node-a'] },
    });
    expect(client.getRemoteSelections()['node-a']).toBeTruthy();
    // Advance beyond the 30 s TTL: the claim no longer renders.
    now += 31_000;
    expect(client.getRemoteSelections()).toEqual({});
  });
});

// task-annotation-exclusive-edit-leases: beginEditing/endEditing are a
// separate protocol from the selection claims above — first-actual-editor-
// wins, refused rather than taken over, never acquired by a mere selection.
describe('SessionSyncClient edit leases', () => {
  const roster = [
    { client_id: 'client-me', display_name: 'Me', color: '#111' },
    { client_id: 'client-other', display_name: 'Ada', color: '#e6194b' },
  ];

  it('seeds remote leases from a snapshot, excluding its own', () => {
    const onLeases = vi.fn();
    const { client } = makeClient({ handlers: { onLeases } });
    client.connect();
    FakeEventSource.instances[0].emit({
      type: 'snapshot',
      seq: 0,
      session: { state: {} },
      roster,
      claims: {},
      leases: { 'node-a': 'client-other', 'node-b': 'client-me' },
    });
    expect(client.getRemoteLeases()).toEqual({
      'node-a': { clientId: 'client-other', color: '#e6194b', displayName: 'Ada' },
    });
    expect(onLeases).toHaveBeenLastCalledWith(client.getRemoteLeases());
  });

  it('beginEditing acquires via a direct POST (bypassing the debounced queue) and grants locally', async () => {
    const fetchImpl = makeFetch([
      {
        ok: true,
        status: 200,
        json: async () => ({
          applied: [{ op: 'edit_lease_acquired', element_ids: ['node-a'], denied: {} }],
        }),
      },
    ]);
    const { client } = makeClient({ fetchImpl });
    client.connect();
    FakeEventSource.instances[0].emit({
      type: 'snapshot',
      seq: 0,
      session: { state: {} },
      roster,
      claims: {},
      leases: {},
    });

    const result = await client.beginEditing(['node-a']);
    expect(result).toEqual({ granted: ['node-a'], denied: {} });
    // Sent immediately, not through the debounced op queue setLocalSelection uses.
    expect(fetchImpl.calls).toHaveLength(1);
    expect(fetchImpl.calls[0].body.ops).toEqual([
      { op: 'edit_lease_acquired', element_ids: ['node-a'] },
    ]);
  });

  it("beginEditing reports a denial with the holder's display name", async () => {
    const fetchImpl = makeFetch([
      {
        ok: true,
        status: 200,
        json: async () => ({
          applied: [
            { op: 'edit_lease_acquired', element_ids: [], denied: { 'node-a': 'client-other' } },
          ],
        }),
      },
    ]);
    const { client } = makeClient({ fetchImpl });
    client.connect();
    FakeEventSource.instances[0].emit({
      type: 'snapshot',
      seq: 0,
      session: { state: {} },
      roster,
      claims: {},
      leases: {},
    });

    const result = await client.beginEditing(['node-a']);
    expect(result).toEqual({ granted: [], denied: { 'node-a': 'Ada' } });
  });

  it('fails open (grants without a round trip) before the stream is ready', async () => {
    const fetchImpl = makeFetch();
    const { client } = makeClient({ fetchImpl });
    // Never connected — no live session yet.
    const result = await client.beginEditing(['node-a']);
    expect(result).toEqual({ granted: ['node-a'], denied: {} });
    expect(fetchImpl.calls).toHaveLength(0);
  });

  it('endEditing sends edit_lease_released for ids actually held, ignoring the rest', async () => {
    const fetchImpl = makeFetch([
      {
        ok: true,
        status: 200,
        json: async () => ({
          applied: [{ op: 'edit_lease_acquired', element_ids: ['node-a'], denied: {} }],
        }),
      },
    ]);
    const { client } = makeClient({ fetchImpl });
    client.connect();
    FakeEventSource.instances[0].emit({
      type: 'snapshot',
      seq: 0,
      session: { state: {} },
      roster,
      claims: {},
      leases: {},
    });
    await client.beginEditing(['node-a']);
    fetchImpl.calls.length = 0;

    client.endEditing(['node-a', 'node-never-held']);
    await flush();
    expect(fetchImpl.calls).toHaveLength(1);
    expect(fetchImpl.calls[0].body.ops).toEqual([
      { op: 'edit_lease_released', element_ids: ['node-a'] },
    ]);
  });

  it('an endEditing that lands while the matching beginEditing is still in flight releases the lease once it resolves, instead of leaking it', async () => {
    // Regression for a real race found in review: a fast Escape right after
    // double-click (or any edit-start/end pair shorter than the acquire
    // round trip) used to have nothing in `_activeEditIds` yet for
    // `endEditing` to find, so the release was silently dropped — and the
    // later-resolving `beginEditing` then committed a lease nobody wanted,
    // held until the 30 s TTL expired and wrongly refusing a genuine second
    // editor in the meantime.
    let resolveFetch;
    const fetchImpl = vi.fn((url, opts) => {
      fetchImpl.calls.push({ url, body: JSON.parse(opts.body) });
      return new Promise((resolve) => {
        resolveFetch = resolve;
      });
    });
    fetchImpl.calls = [];
    const { client } = makeClient({ fetchImpl });
    client.connect();
    FakeEventSource.instances[0].emit({
      type: 'snapshot',
      seq: 0,
      session: { state: {} },
      roster,
      claims: {},
      leases: {},
    });

    const beginPromise = client.beginEditing(['node-a']);
    // The caller changes its mind (Escape, a cancelled drag, a closed menu)
    // before the acquire round trip has resolved.
    client.endEditing(['node-a']);
    // Nothing to release yet from the caller's point of view — the id was
    // never actually held — so no op is enqueued for it here.
    expect(fetchImpl.calls.filter((c) => c.body.ops[0]?.op === 'edit_lease_released')).toHaveLength(
      0
    );

    // The server now grants the acquisition the caller no longer wants.
    resolveFetch({
      ok: true,
      status: 200,
      json: async () => ({
        applied: [{ op: 'edit_lease_acquired', element_ids: ['node-a'], denied: {} }],
      }),
    });
    const result = await beginPromise;
    // The direct caller of beginEditing still sees it as granted — this is a
    // race between two calls the caller itself made, not a server refusal.
    expect(result).toEqual({ granted: ['node-a'], denied: {} });

    // But the lease is released again immediately rather than held locally.
    await flush();
    const released = fetchImpl.calls.filter((c) => c.body.ops[0]?.op === 'edit_lease_released');
    expect(released).toHaveLength(1);
    expect(released[0].body.ops).toEqual([{ op: 'edit_lease_released', element_ids: ['node-a'] }]);
  });

  it('tracks remote lease acquire/release ops but ignores its own echoes', () => {
    const onLeases = vi.fn();
    const { client } = makeClient({ handlers: { onLeases } });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} }, roster, claims: {}, leases: {} });

    es.emit({
      type: 'op',
      client_id: 'client-other',
      op: { op: 'edit_lease_acquired', client_id: 'client-other', element_ids: ['node-a'] },
    });
    expect(client.getRemoteLeases()['node-a']).toBeTruthy();

    es.emit({
      type: 'op',
      client_id: 'client-other',
      op: { op: 'edit_lease_released', client_id: 'client-other', element_ids: ['node-a'] },
    });
    expect(client.getRemoteLeases()).toEqual({});

    // Our own acquire echo must not render as a remote marker (beginEditing
    // already updated local state from the direct response).
    es.emit({
      type: 'op',
      client_id: 'client-me',
      op: { op: 'edit_lease_acquired', client_id: 'client-me', element_ids: ['node-c'] },
    });
    expect(client.getRemoteLeases()['node-c']).toBeUndefined();
  });

  it("drops a departed client's leases on presence_left", () => {
    const { client } = makeClient();
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({
      type: 'snapshot',
      seq: 0,
      session: { state: {} },
      roster,
      claims: {},
      leases: { 'node-a': 'client-other' },
    });
    expect(client.getRemoteLeases()['node-a']).toBeTruthy();

    es.emit({ type: 'presence_left', client_id: 'client-other' });
    expect(client.getRemoteLeases()).toEqual({});
  });

  it('re-acquires actively-held edit leases on reconnect (server dropped them on disconnect)', async () => {
    const fetchImpl = makeFetch([
      {
        ok: true,
        status: 200,
        json: async () => ({
          applied: [{ op: 'edit_lease_acquired', element_ids: ['node-a'], denied: {} }],
        }),
      },
    ]);
    const { client } = makeClient({ fetchImpl });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} }, roster, claims: {}, leases: {} });
    await client.beginEditing(['node-a']);
    fetchImpl.calls.length = 0;

    es.emit({ type: 'catch_up', seq: 1, ops: [], roster, claims: {}, leases: {} });
    await flush();
    const reacquires = fetchImpl.calls
      .flatMap((c) => c.body.ops)
      .filter((o) => o.op === 'edit_lease_acquired' && o.element_ids.includes('node-a'));
    expect(reacquires.length).toBeGreaterThanOrEqual(1);
  });

  it('renews a held lease on a timer, but skips renewal while the stream is disconnected', async () => {
    const fetchImpl = makeFetch(
      Array.from({ length: 10 }, () => ({
        ok: true,
        status: 200,
        json: async () => ({
          applied: [{ op: 'edit_lease_acquired', element_ids: ['node-a'], denied: {} }],
        }),
      }))
    );
    const { client } = makeClient({ fetchImpl });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} }, roster, claims: {}, leases: {} });

    // Fake timers engaged before beginEditing — `_startLeaseRenewTimer`'s
    // `setInterval` is only created once its acquire resolves, and a
    // `setInterval` created under real timers is invisible to a fake clock
    // engaged afterward. `advanceTimersByTimeAsync` (unlike the sync
    // variant) also flushes the microtask queue between ticks, which is
    // what actually lets the mocked fetch's resolved Promise settle.
    vi.useFakeTimers();
    try {
      const beginPromise = client.beginEditing(['node-a']);
      await vi.advanceTimersByTimeAsync(0);
      await beginPromise;
      const afterAcquire = fetchImpl.calls.length;
      expect(afterAcquire).toBeGreaterThan(0);

      await vi.advanceTimersByTimeAsync(15_000); // one LEASE_RENEW_MS interval
      expect(fetchImpl.calls.length).toBeGreaterThan(afterAcquire);
      const afterRenew = fetchImpl.calls.length;

      es.error(); // stream drops → not ready
      await vi.advanceTimersByTimeAsync(60_000); // several renewal intervals pass
      expect(fetchImpl.calls.length).toBe(afterRenew);
    } finally {
      vi.useRealTimers();
    }
  });

  it('expires a remote lease client-side once its TTL passes', () => {
    let now = 1000;
    const { client } = makeClient({ nowFn: () => now });
    client.connect();
    const es = FakeEventSource.instances[0];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} }, roster, claims: {}, leases: {} });
    es.emit({
      type: 'op',
      client_id: 'client-other',
      op: { op: 'edit_lease_acquired', client_id: 'client-other', element_ids: ['node-a'] },
    });
    expect(client.getRemoteLeases()['node-a']).toBeTruthy();
    now += 31_000;
    expect(client.getRemoteLeases()).toEqual({});
  });
});

// smallfix-annotation-version-dropped-by-browser-pipeline: end-to-end
// reproduction of the bug an independent review found and traced through
// this exact pipeline. `computeOps`/`diffAnnotationFields` themselves were
// never broken — they already correctly excluded `version`/`field_versions`
// from the outgoing content diff and read `before.version` for
// `base_version` (see the "Field patches" tests above, which pin that in
// isolation). The break was upstream: `annotationsToOverlays` (frontend/web/
// src/utils/sessionAnnotations.js) — the function `useSharedSession.js`'s
// serverStateToMirror calls to build a browser's hydration baseline — used
// to silently drop `version`/`field_versions` off every server annotation,
// so `before.version` was always `undefined` for a real browser and
// `base_version` never reached the server at all. These tests go through
// `annotationsToOverlays` for real (not a hand-built mirror object, unlike
// every test above it) and a fake server implementing the identical
// field-version-conflict rule `session_store.py` enforces, so the assertions
// below fail on the pre-fix code and pass on the fixed code — see this
// task's PR/commit message for the before/after run this was verified with.
describe('two-client same-field race through the real browser pipeline (smallfix-annotation-version-dropped-by-browser-pipeline)', () => {
  // Mirrors SessionStore.apply_state_op's annotation_updated branch
  // (backend/core/session_store.py): a field is "touched" only when its
  // incoming value actually differs, `base_version` given but omitted from a
  // field's history defaults to version 1, and any touched field newer than
  // `base_version` refuses the whole op with a 409 shaped like the real
  // `AnnotationFieldConflict` HTTP detail (rest_api.py).
  function makeFieldVersionServer(initialAnnotations) {
    const store = new Map(initialAnnotations.map((a) => [a.id, { ...a }]));
    const fetchImpl = vi.fn(async (_url, opts) => {
      const body = JSON.parse(opts.body);
      const applied = [];
      for (const op of body.ops) {
        if (op.op !== 'annotation_updated') continue;
        const target = store.get(op.annotation.id);
        const changedFields = Object.keys(op.annotation).filter(
          (k) =>
            !['id', 'type', 'kind'].includes(k) &&
            JSON.stringify(op.annotation[k]) !== JSON.stringify(target[k])
        );
        if (op.base_version != null) {
          const conflicts = {};
          for (const field of changedFields) {
            const fieldVersion = (target.field_versions || {})[field] ?? 1;
            if (fieldVersion > op.base_version) conflicts[field] = fieldVersion;
          }
          if (Object.keys(conflicts).length) {
            return {
              ok: false,
              status: 409,
              json: async () => ({
                detail: {
                  error: 'field_conflict',
                  annotation_id: target.id,
                  conflicting_fields: conflicts,
                  server_version: target.version,
                },
              }),
            };
          }
        }
        const newVersion = (target.version || 1) + 1;
        Object.assign(target, op.annotation);
        target.version = newVersion;
        target.field_versions = { ...(target.field_versions || {}) };
        for (const field of changedFields) target.field_versions[field] = newVersion;
        applied.push({ op: 'annotation_updated', annotation: { ...target } });
      }
      return { ok: true, status: 200, json: async () => ({ applied, seq: 1 }) };
    });
    return { fetchImpl, store };
  }

  function makeReadyClient(fetchImpl, overrides = {}) {
    const { client } = makeClient({ fetchImpl, ...overrides });
    client.connect();
    const es = FakeEventSource.instances[FakeEventSource.instances.length - 1];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    return client;
  }

  it('a hydrated overlay carries the real server version into base_version, not undefined', async () => {
    const serverAnnotation = {
      id: 'shape-1',
      type: 'shape',
      kind: 'shape',
      shape: 'rectangle',
      position: { x: 0, y: 0 },
      geometry: { x: 0, y: 0, w: 160, h: 96, rotation: 0 },
      style: {},
      z: 0,
      locked: false,
      version: 7,
      field_versions: { shape: 5 },
    };
    // The exact hydration call useSharedSession.js's serverStateToMirror makes.
    const [overlay] = annotationsToOverlays([serverAnnotation]);
    const { fetchImpl } = makeFieldVersionServer([serverAnnotation]);
    const client = makeReadyClient(fetchImpl);
    client.setBaseline({ annotations: [overlay] });

    client.syncState({ annotations: [{ ...overlay, fill: '#60A5FA' }] });
    await flush();

    expect(fetchImpl).toHaveBeenCalledTimes(1);
    const sentOp = JSON.parse(fetchImpl.mock.calls[0][1].body).ops[0];
    expect(sentOp.op).toBe('annotation_updated');
    expect(sentOp.base_version).toBe(7); // not undefined
  });

  it('two browsers racing the same field: the second genuinely gets 409 field_conflict, not a silent clobber', async () => {
    const serverAnnotation = {
      id: 'shape-1',
      type: 'shape',
      kind: 'shape',
      shape: 'rectangle',
      text: 'orig',
      position: { x: 0, y: 0 },
      geometry: { x: 0, y: 0, w: 160, h: 96, rotation: 0 },
      style: {},
      z: 0,
      locked: false,
      version: 1,
      field_versions: {},
    };
    const { fetchImpl, store } = makeFieldVersionServer([serverAnnotation]);

    // Both browsers hydrate independently from the same server state, through
    // the real translator — the exact path the review traced.
    const [overlayForA] = annotationsToOverlays([serverAnnotation]);
    const [overlayForB] = annotationsToOverlays([serverAnnotation]);

    const onDroppedB = vi.fn();
    const clientA = makeReadyClient(fetchImpl);
    const clientB = makeReadyClient(fetchImpl, { handlers: { onDropped: onDroppedB } });
    clientA.setBaseline({ annotations: [overlayForA] });
    clientB.setBaseline({ annotations: [overlayForB] });

    // A publishes first and wins.
    clientA.syncState({ annotations: [{ ...overlayForA, text: 'A wins' }] });
    await flush();

    // B never saw A's update (it is still working off the original
    // version-1 hydration) and now publishes a conflicting edit to the same
    // field.
    clientB.syncState({ annotations: [{ ...overlayForB, text: 'B loses' }] });
    await flush();

    expect(onDroppedB).toHaveBeenCalledTimes(1);
    const [, status, body] = onDroppedB.mock.calls[0];
    expect(status).toBe(409);
    expect(body.detail.error).toBe('field_conflict');
    expect(body.detail.conflicting_fields).toHaveProperty('text');

    // A's write genuinely stands — the server-side store still holds A's text.
    expect(store.get('shape-1').text).toBe('A wins');
  });
});

// dec-annotation-field-patches-and-conflicts / round 2 review: the two-client
// tests above cover a stale `base_version` from a genuinely different
// collaborator. This describe block covers the narrower, same-client race the
// round-2 reviewer found: annotationChangeScheduler.js publishes
// style/geometry/create/delete immediately (no debounce), so a single user
// can fire two rapid edits to the *same* field of the *same* annotation
// before the first op's round trip completes. Before the fix, both edits are
// computed while `this._baseline` still carries the pre-first-edit version
// (syncState assigned it straight from the canvas snapshot, whose own copy of
// `version`/`field_versions` only catches up asynchronously through the ack),
// so both carry the identical, now-stale `base_version` — the server refuses
// the batch as a conflict against no one but this client's own prior write.
describe('same-client self-conflict race (round 2 follow-up to smallfix-annotation-version-dropped-by-browser-pipeline)', () => {
  // Unlike makeFieldVersionServer above (which short-circuits a batch on the
  // first conflicting op, leaving any earlier op in that same request already
  // committed to `store`), this fake stages every op in the request against a
  // scratch copy and only commits it to `store` if every op in the batch
  // succeeds — mirroring session_manager.py's apply_ops: a mid-batch
  // AnnotationFieldConflict rolls back the *whole* request, including an
  // earlier op in it that would otherwise have applied cleanly. Getting this
  // right matters here specifically: the bug this test drives at reproduces
  // as two same-client ops landing in one batch, and a fake that quietly lets
  // the first one through regardless of the second would pass for the wrong
  // reason.
  function makeSequentialAnnotationServer(initialAnnotations = []) {
    const store = new Map(initialAnnotations.map((a) => [a.id, { ...a }]));
    const changedFieldsOf = (incoming, target) =>
      Object.keys(incoming).filter(
        (k) =>
          !['id', 'type', 'kind'].includes(k) &&
          JSON.stringify(incoming[k]) !== JSON.stringify(target[k])
      );
    const fetchImpl = vi.fn(async (_url, opts) => {
      const body = JSON.parse(opts.body);
      // Scratch copy: only merged into `store` once every op below succeeds.
      const staged = new Map([...store].map(([id, a]) => [id, { ...a }]));
      const applied = [];
      for (const op of body.ops) {
        if (op.op === 'annotation_created') {
          const incoming = op.annotation;
          const existing = staged.get(incoming.id);
          if (existing) {
            const changed = changedFieldsOf(incoming, existing);
            const newVersion = (existing.version || 1) + 1;
            const target = { ...existing, ...incoming, version: newVersion };
            target.field_versions = { ...(existing.field_versions || {}) };
            for (const f of changed) target.field_versions[f] = newVersion;
            staged.set(target.id, target);
            applied.push({ op: 'annotation_created', annotation: { ...target } });
          } else {
            const target = { ...incoming, version: 1, field_versions: {} };
            staged.set(target.id, target);
            applied.push({ op: 'annotation_created', annotation: { ...target } });
          }
          continue;
        }
        if (op.op !== 'annotation_updated') continue;
        const target = staged.get(op.annotation.id);
        const changed = changedFieldsOf(op.annotation, target);
        if (op.base_version != null) {
          const conflicts = {};
          for (const field of changed) {
            const fieldVersion = (target.field_versions || {})[field] ?? 1;
            if (fieldVersion > op.base_version) conflicts[field] = fieldVersion;
          }
          if (Object.keys(conflicts).length) {
            // Whole batch refused — `staged` is discarded, nothing this
            // request touched (including an earlier, otherwise-valid op in
            // it) reaches `store`.
            return {
              ok: false,
              status: 409,
              json: async () => ({
                detail: {
                  error: 'field_conflict',
                  annotation_id: target.id,
                  conflicting_fields: conflicts,
                  server_version: target.version,
                  message: 'conflict',
                },
              }),
            };
          }
        }
        const newVersion = (target.version || 1) + 1;
        const merged = { ...target, ...op.annotation, version: newVersion };
        merged.field_versions = { ...(target.field_versions || {}) };
        for (const f of changed) merged.field_versions[f] = newVersion;
        staged.set(merged.id, merged);
        applied.push({ op: 'annotation_updated', annotation: { ...merged } });
      }
      for (const [id, a] of staged) store.set(id, a);
      return { ok: true, status: 200, json: async () => ({ applied, seq: 1 }) };
    });
    return { fetchImpl, store };
  }

  function makeReadyClient(fetchImpl, overrides = {}) {
    const { client } = makeClient({ fetchImpl, ...overrides });
    client.connect();
    const es = FakeEventSource.instances[FakeEventSource.instances.length - 1];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    return client;
  }

  // `text` and `position` are the two fields to drive these edits through:
  // both survive `annotationsToOverlays`/the shape overlay translator with
  // the *same* name and shape as the server-side annotation (see
  // `genericAnnotationToOverlay` — `overlay.text = a.text`, `overlay.position
  // = a.position`), unlike e.g. a shape's fill colour (server `style.fill`
  // vs. overlay `fill`, a rename this fake server's plain field-name diff
  // does not need to know about, matching the existing hydrated-overlay
  // tests above which use `text` for the same reason).
  function makeShapeAnnotation(overrides = {}) {
    return {
      id: 'shape-1',
      type: 'shape',
      kind: 'shape',
      shape: 'rectangle',
      position: { x: 0, y: 0 },
      geometry: { x: 0, y: 0, w: 160, h: 96, rotation: 0 },
      style: {},
      text: 'orig',
      z: 0,
      locked: false,
      version: 1,
      field_versions: {},
      ...overrides,
    };
  }

  it('two rapid same-field edits (a fast double edit, e.g. two quick color picks) both land instead of the second spuriously conflicting with the first', async () => {
    const serverAnnotation = makeShapeAnnotation();
    const { fetchImpl, store } = makeSequentialAnnotationServer([serverAnnotation]);
    const [overlay] = annotationsToOverlays([serverAnnotation]);
    const client = makeReadyClient(fetchImpl);
    client.setBaseline({ annotations: [overlay] });

    // Two edits to the SAME field, both computed before either op's ack
    // lands — annotationChangeScheduler.js publishes most annotation field
    // changes immediately (no debounce), so a fast double edit produces
    // exactly this.
    client.syncState({ annotations: [{ ...overlay, text: 'edit 1' }] });
    client.syncState({ annotations: [{ ...overlay, text: 'edit 2' }] });
    await flush();

    // Both ops went out together in one batch...
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    const sentOps = JSON.parse(fetchImpl.mock.calls[0][1].body).ops;
    expect(sentOps).toHaveLength(2);
    expect(sentOps[0].base_version).toBe(1);
    // ...and the second op's base_version reflects the optimistic bump from
    // the first — NOT the stale pre-send value of 1 (the bug: both ops
    // would otherwise carry an identical base_version and the server would
    // refuse the whole batch as a same-annotation conflict).
    expect(sentOps[1].base_version).toBe(2);

    // Nothing was dropped, and the second (most recent) edit genuinely won.
    expect(store.get('shape-1').text).toBe('edit 2');
    expect(store.get('shape-1').version).toBe(3);
  });

  it('three rapid edits, interleaving a different field in between, all land (closes the general class, not just the two-edit case)', async () => {
    const serverAnnotation = makeShapeAnnotation();
    const { fetchImpl, store } = makeSequentialAnnotationServer([serverAnnotation]);
    const [overlay] = annotationsToOverlays([serverAnnotation]);
    const onDropped = vi.fn();
    const client = makeReadyClient(fetchImpl, { handlers: { onDropped } });
    client.setBaseline({ annotations: [overlay] });

    // text -> position -> text again, all before any ack. The third op
    // re-touches the field the first op already touched, with an unrelated
    // field's edit interleaved in between — the case a fix that only
    // special-cases two back-to-back edits to the same field would miss.
    client.syncState({ annotations: [{ ...overlay, text: 'edit 1' }] });
    client.syncState({
      annotations: [{ ...overlay, text: 'edit 1', position: { x: 40, y: 0 } }],
    });
    client.syncState({
      annotations: [{ ...overlay, text: 'edit 2', position: { x: 40, y: 0 } }],
    });
    await flush();

    expect(fetchImpl).toHaveBeenCalledTimes(1);
    const sentOps = JSON.parse(fetchImpl.mock.calls[0][1].body).ops;
    expect(sentOps).toHaveLength(3);
    expect(sentOps.map((op) => op.base_version)).toEqual([1, 2, 3]);

    expect(onDropped).not.toHaveBeenCalled();
    const finalAnnotation = store.get('shape-1');
    expect(finalAnnotation.text).toBe('edit 2');
    expect(finalAnnotation.position.x).toBe(40);
    expect(finalAnnotation.version).toBe(4);
  });
});

// Round 3 review, following the same-client race fix above: every test up
// to here — including the two-client tests further up this file — is
// single-client only from `_handleEvent`'s point of view; none of them
// injects a genuinely remote SSE 'op' event. This block closes that gap by
// driving a real remote broadcast through the real
// SessionSyncClient/_handleEvent path, reproducing the round-3 reviewer's
// scenario: the SSE stream and this client's own POST-ack channel have no
// cross-ordering guarantee, so a genuinely different client's broadcast for
// a chronologically EARLIER op can arrive after this client's own
// already-acked LATER op on the same annotation.
describe('remote broadcast reordering vs. an already-acked own write (round 3 follow-up)', () => {
  function makeReadyClient(fetchImpl, overrides = {}) {
    const { client } = makeClient({ fetchImpl, ...overrides });
    client.connect();
    const es = FakeEventSource.instances[FakeEventSource.instances.length - 1];
    es.emit({ type: 'snapshot', seq: 0, session: { state: {} } });
    return { client, es };
  }

  function makeInitialAnnotation(overrides = {}) {
    return {
      id: 'shape-1',
      type: 'shape',
      kind: 'shape',
      style: 'red',
      geometry: { x: 0 },
      version: 1,
      field_versions: {},
      ...overrides,
    };
  }

  it("a stale/reordered remote broadcast for a chronologically earlier op never regresses a baseline already advanced by this client's own ack", async () => {
    const initial = makeInitialAnnotation();
    // 2. Server-side ordering being reproduced: B's op (geometry) lands
    // first, bumping version 1 -> 2; A's own op (style) lands second,
    // bumping version 2 -> 3. A's ack — carrying that real, already-
    // cumulative version-3 state — is what the POST response below returns.
    const fetchImpl = makeFetch([
      {
        ok: true,
        status: 200,
        json: async () => ({
          applied: [
            {
              op: 'annotation_updated',
              annotation: {
                ...initial,
                style: 'blue',
                geometry: { x: 1 },
                version: 3,
                field_versions: { geometry: 2, style: 3 },
              },
            },
          ],
          seq: 3,
        }),
      },
    ]);
    const onRemoteOps = vi.fn();
    const { client, es } = makeReadyClient(fetchImpl, { handlers: { onRemoteOps } });
    client.setBaseline({ annotations: [initial] });

    // 1. Client A edits style and sends its op.
    client.syncState({ annotations: [{ ...initial, style: 'blue' }] });
    await flush();
    // 3. A's POST ack arrives and is correctly folded (foldAckedAnnotationOp,
    // unmodified by this fix) — baseline reaches version 3 / style 'blue'.
    expect(fetchImpl).toHaveBeenCalledTimes(1);

    // 4. B's SSE broadcast for its own earlier (lower-version, lower-seq)
    // op arrives late, after A's own ack already landed. Its seq (2) is
    // still above `_appliedSeq` (0 — only stream events advance it, never
    // the POST-ack's optimistic `_seq`), so the R15 dedup guard does not
    // itself drop it; this is a genuinely new, merely late delivery, not a
    // duplicate.
    es.emit({
      type: 'op',
      seq: 2,
      client_id: 'client-B',
      op: {
        op: 'annotation_updated',
        annotation: {
          ...initial,
          style: 'red', // stale — B's snapshot predates A's style edit
          geometry: { x: 1 },
          version: 2,
          field_versions: { geometry: 2 },
        },
      },
    });

    // The baseline must still be at version 3 with A's edit intact. Proven
    // behaviourally, the same way the same-client race tests above do: the
    // *next* local edit's outgoing `base_version` reflects the un-regressed
    // baseline, not the stale broadcast's version 2 — which the server
    // would otherwise genuinely reject as a conflict against A's own prior,
    // already-succeeded write (the consequence this fix closes).
    client.syncState({ annotations: [{ ...initial, style: 'blue', text: 'caption' }] });
    await flush();
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    const secondBatch = fetchImpl.calls[1].body.ops;
    const updateOp = secondBatch.find((o) => o.op === 'annotation_updated');
    expect(updateOp.base_version).toBe(3); // not regressed to 2
    expect(updateOp.annotation.text).toBe('caption');

    // 5. Round 5 (smallfix-applyremoteop-canvas-no-version-guard): the stale
    // broadcast must never reach onRemoteOps either — the exact handler
    // App.jsx wires straight onto the live canvas with no version check of
    // its own (see applyRemoteOp/applyAnnotationUpsertToCanvas). Before this
    // fix, onRemoteOps fired for B's stale op regardless of the baseline
    // guard above, so the canvas would flash to B's reverted style even
    // though the sync baseline (asserted above) correctly never moved. The
    // only 'op' event this test emitted was that stale broadcast, so the
    // handler must not have been called at all.
    expect(onRemoteOps).not.toHaveBeenCalled();
  });

  it('a genuinely newer remote broadcast still applies normally (not a license to ignore real remote updates)', async () => {
    const initial = makeInitialAnnotation();
    const fetchImpl = makeFetch();
    const onRemoteOps = vi.fn();
    const { client, es } = makeReadyClient(fetchImpl, { handlers: { onRemoteOps } });
    client.setBaseline({ annotations: [initial] });

    // A genuinely different, and genuinely newer, collaborator edit.
    const newerOp = {
      op: 'annotation_updated',
      annotation: {
        ...initial,
        geometry: { x: 5 },
        version: 2,
        field_versions: { geometry: 2 },
      },
    };
    es.emit({ type: 'op', seq: 1, client_id: 'client-B', op: newerOp });

    // The next local edit's base_version must reflect the applied
    // broadcast's version 2 — proving it was folded into the baseline,
    // not dropped by the new guard.
    client.syncState({ annotations: [{ ...initial, geometry: { x: 5 }, style: 'green' }] });
    await flush();
    const sentOps = fetchImpl.calls[0].body.ops;
    const updateOp = sentOps.find((o) => o.op === 'annotation_updated');
    expect(updateOp.base_version).toBe(2);
    expect(updateOp.annotation.style).toBe('green');

    // A genuinely newer broadcast must still reach onRemoteOps — round 5's
    // fix must not turn into a "collaboration doesn't work" regression by
    // over-suppressing delivery of real updates.
    expect(onRemoteOps).toHaveBeenCalledWith([newerOp], {
      clientId: 'client-B',
      sessionId: '1234-5678',
    });
  });

  it('a stale broadcast followed by a genuinely newer one: the stale one is dropped but the newer one still applies', async () => {
    const initial = makeInitialAnnotation();
    const fetchImpl = makeFetch();
    const onRemoteOps = vi.fn();
    const { client, es } = makeReadyClient(fetchImpl, { handlers: { onRemoteOps } });
    // Baseline already at version 3 (as if this client's own ack, or an
    // earlier remote op, already advanced it) — mirrors the point reached
    // right after step 3 of the scenario above, isolated from the POST/ack
    // machinery so this test can focus purely on two out-of-order
    // broadcasts arriving back to back.
    client.setBaseline({
      annotations: [{ ...initial, style: 'blue', version: 3, field_versions: { style: 3 } }],
    });

    // A stale broadcast (version 2) arrives first...
    const staleOp = {
      op: 'annotation_updated',
      annotation: { ...initial, style: 'red', version: 2, field_versions: { style: 2 } },
    };
    es.emit({ type: 'op', seq: 2, client_id: 'client-B', op: staleOp });
    // ...then a genuinely newer one (version 4) arrives right after.
    const newerOp = {
      op: 'annotation_updated',
      annotation: {
        ...initial,
        style: 'blue',
        geometry: { x: 9 },
        version: 4,
        field_versions: { style: 3, geometry: 4 },
      },
    };
    es.emit({ type: 'op', seq: 4, client_id: 'client-C', op: newerOp });

    // The stale one must not have won, and the newer one must have: the
    // next local edit's base_version reflects version 4, not 2 or 3.
    client.syncState({
      annotations: [{ ...initial, style: 'blue', geometry: { x: 9 }, text: 'z' }],
    });
    await flush();
    const sentOps = fetchImpl.calls[0].body.ops;
    const updateOp = sentOps.find((o) => o.op === 'annotation_updated');
    expect(updateOp.base_version).toBe(4);

    // onRemoteOps sees only the genuinely newer broadcast — the stale one
    // never reaches it (and so never reaches a canvas wired to it either).
    expect(onRemoteOps).toHaveBeenCalledTimes(1);
    expect(onRemoteOps).toHaveBeenCalledWith([newerOp], {
      clientId: 'client-C',
      sessionId: '1234-5678',
    });
  });
});

// Pure-function coverage for `foldRemoteAnnotationOp`, the guard the tests
// above drive end-to-end — see its own docstring in sessionSyncClient.js for
// why it rejects a stale remote op atomically rather than merging it in
// field-by-field, unlike `foldAckedAnnotationOp` just below.
describe('foldRemoteAnnotationOp', () => {
  it('drops a stale remote op atomically — neither version/field_versions nor content regress', () => {
    const baseline = {
      annotations: [
        {
          id: 'a',
          type: 'shape',
          kind: 'shape',
          style: 'blue',
          geometry: { x: 1 },
          version: 3,
          field_versions: { geometry: 2, style: 3 },
        },
      ],
    };
    const staleOp = {
      op: 'annotation_updated',
      annotation: {
        id: 'a',
        type: 'shape',
        kind: 'shape',
        style: 'red', // stale content
        geometry: { x: 1 },
        version: 2,
        field_versions: { geometry: 2 },
      },
    };
    const result = foldRemoteAnnotationOp(baseline, staleOp);
    const a = result.annotations.find((x) => x.id === 'a');
    expect(a.version).toBe(3);
    expect(a.field_versions).toEqual({ geometry: 2, style: 3 });
    expect(a.style).toBe('blue'); // not regressed to the stale op's 'red'
  });

  it('applies a version tie normally', () => {
    const baseline = {
      annotations: [
        { id: 'a', type: 'shape', kind: 'shape', style: 'blue', version: 3, field_versions: {} },
      ],
    };
    const tieOp = {
      op: 'annotation_updated',
      annotation: { id: 'a', type: 'shape', kind: 'shape', style: 'green', version: 3 },
    };
    const result = foldRemoteAnnotationOp(baseline, tieOp);
    expect(result.annotations.find((x) => x.id === 'a').style).toBe('green');
  });

  it('applies a genuinely newer remote op normally', () => {
    const baseline = {
      annotations: [
        { id: 'a', type: 'shape', kind: 'shape', style: 'blue', version: 3, field_versions: {} },
      ],
    };
    const newerOp = {
      op: 'annotation_updated',
      annotation: { id: 'a', type: 'shape', kind: 'shape', style: 'green', version: 4 },
    };
    const result = foldRemoteAnnotationOp(baseline, newerOp);
    expect(result.annotations.find((x) => x.id === 'a').style).toBe('green');
  });

  it('applies a create for an id the baseline does not know yet, unconditionally', () => {
    const baseline = { annotations: [] };
    const createOp = {
      op: 'annotation_created',
      annotation: { id: 'new', type: 'shape', kind: 'shape', style: 'blue', version: 1 },
    };
    const result = foldRemoteAnnotationOp(baseline, createOp);
    expect(result.annotations.find((x) => x.id === 'new').style).toBe('blue');
  });

  it('leaves non-annotation ops untouched (passthrough to applyOpToMirror)', () => {
    const baseline = { node_refs: ['a'] };
    const result = foldRemoteAnnotationOp(baseline, { op: 'nodes_added', node_ids: ['b'] });
    expect(result.node_refs).toEqual(['a', 'b']);
  });
});

// Pure-function coverage for `isAnnotationOpStale` — the predicate
// `foldRemoteAnnotationOp` (above) and `_handleEvent`'s `'op'` case (which
// gates `onRemoteOps`, and so ultimately App.jsx's canvas write, on it) both
// consult, so the two can never independently drift on the same question
// (round 5, smallfix-applyremoteop-canvas-no-version-guard).
describe('isAnnotationOpStale', () => {
  const baseline = {
    annotations: [{ id: 'a', type: 'shape', kind: 'shape', style: 'blue', version: 3 }],
  };

  it('is true for a lower incoming version', () => {
    const op = {
      op: 'annotation_updated',
      annotation: { id: 'a', type: 'shape', kind: 'shape', version: 2 },
    };
    expect(isAnnotationOpStale(baseline, op)).toBe(true);
  });

  it('is false for a version tie', () => {
    const op = {
      op: 'annotation_updated',
      annotation: { id: 'a', type: 'shape', kind: 'shape', version: 3 },
    };
    expect(isAnnotationOpStale(baseline, op)).toBe(false);
  });

  it('is false for a genuinely higher incoming version', () => {
    const op = {
      op: 'annotation_updated',
      annotation: { id: 'a', type: 'shape', kind: 'shape', version: 4 },
    };
    expect(isAnnotationOpStale(baseline, op)).toBe(false);
  });

  it('is false for an id the baseline has no entry for yet (a fresh annotation)', () => {
    const op = {
      op: 'annotation_created',
      annotation: { id: 'new', type: 'shape', kind: 'shape', version: 1 },
    };
    expect(isAnnotationOpStale(baseline, op)).toBe(false);
  });

  it('is false when the incoming version cannot be compared', () => {
    const op = {
      op: 'annotation_updated',
      annotation: { id: 'a', type: 'shape', kind: 'shape' }, // no version field
    };
    expect(isAnnotationOpStale(baseline, op)).toBe(false);
  });

  it('is false for a non-annotation op', () => {
    expect(isAnnotationOpStale(baseline, { op: 'nodes_added', node_ids: ['b'] })).toBe(false);
  });

  it('is false for an annotation op with no id', () => {
    expect(
      isAnnotationOpStale(baseline, { op: 'annotation_updated', annotation: { version: 1 } })
    ).toBe(false);
  });
});

// Pure-function coverage for the two building blocks the tests above drive
// end-to-end. These pin the invariants precisely (including a scenario that
// is impractical to force deterministically through the full async
// send/flush/ack pipeline) rather than only exercising them incidentally.
describe('predictAnnotationVersionsForSend', () => {
  it('advances a touched annotation by one version and bumps only the fields the outgoing patch touches', () => {
    const baseline = {
      annotations: [
        {
          id: 'a',
          type: 'shape',
          kind: 'shape',
          style: { fill: 'red' },
          geometry: { x: 0 },
          version: 2,
          field_versions: { style: 2 },
        },
      ],
    };
    const next = {
      annotations: [
        {
          id: 'a',
          type: 'shape',
          kind: 'shape',
          style: { fill: 'blue' },
          geometry: { x: 0 },
          version: 2,
          field_versions: { style: 2 },
        },
      ],
    };
    const ops = computeOps(baseline, next);
    const result = predictAnnotationVersionsForSend(baseline, next, ops);
    const a = result.annotations.find((x) => x.id === 'a');
    expect(a.version).toBe(3);
    expect(a.field_versions).toEqual({ style: 3 }); // geometry untouched, not bumped
  });

  it('predicts version 1 and empty field_versions for a brand new annotation_created', () => {
    const baseline = { annotations: [] };
    const next = { annotations: [{ id: 'new', type: 'note', kind: 'note', text: 'hi' }] };
    const ops = computeOps(baseline, next);
    const result = predictAnnotationVersionsForSend(baseline, next, ops);
    const a = result.annotations.find((x) => x.id === 'new');
    expect(a.version).toBe(1);
    expect(a.field_versions).toEqual({});
  });

  it('keeps the baseline version for an annotation not touched this round, even when the canvas snapshot still carries a stale one', () => {
    const baseline = {
      annotations: [
        {
          id: 'a',
          type: 'shape',
          kind: 'shape',
          style: {},
          version: 5,
          field_versions: { style: 5 },
        },
      ],
    };
    // `next` (the live canvas snapshot) has not yet learned about a prior
    // edit's ack — its version/field_versions are still what they were on
    // load.
    const next = {
      annotations: [
        { id: 'a', type: 'shape', kind: 'shape', style: {}, version: 1, field_versions: {} },
      ],
    };
    const ops = computeOps(baseline, next); // content unchanged -> no ops
    const result = predictAnnotationVersionsForSend(baseline, next, ops);
    const a = result.annotations.find((x) => x.id === 'a');
    expect(a.version).toBe(5);
    expect(a.field_versions).toEqual({ style: 5 });
  });
});

describe('foldAckedAnnotationOp', () => {
  it('never regresses a version/field_versions the client has already optimistically predicted past this ack', () => {
    // The baseline already predicts version 3 (a later, still-unacked local
    // op already advanced it via predictAnnotationVersionsForSend) — the ack
    // being folded here is only authoritative as of an EARLIER op (version
    // 2, and it only ever touched 'style').
    const baseline = {
      annotations: [
        {
          id: 'a',
          type: 'shape',
          kind: 'shape',
          style: { fill: 'red' },
          geometry: { x: 10 },
          version: 3,
          field_versions: { style: 2, geometry: 3 },
        },
      ],
    };
    const ackOp = {
      op: 'annotation_updated',
      annotation: {
        id: 'a',
        type: 'shape',
        kind: 'shape',
        style: { fill: 'red' },
        geometry: { x: 0 }, // stale — as of the acked op, before geometry moved
        version: 2,
        field_versions: { style: 2 },
      },
    };
    const result = foldAckedAnnotationOp(baseline, ackOp);
    const a = result.annotations.find((x) => x.id === 'a');
    expect(a.version).toBe(3); // not regressed to the ack's 2
    // geometry:3 survives even though this ack's field_versions never
    // mentions 'geometry' at all.
    expect(a.field_versions).toEqual({ style: 2, geometry: 3 });
  });

  it('adopts the ack when it is newer than anything the client already knew', () => {
    const baseline = {
      annotations: [
        { id: 'a', type: 'shape', kind: 'shape', style: {}, version: 1, field_versions: {} },
      ],
    };
    const ackOp = {
      op: 'annotation_updated',
      annotation: {
        id: 'a',
        type: 'shape',
        kind: 'shape',
        style: { fill: 'red' },
        version: 2,
        field_versions: { style: 2 },
      },
    };
    const result = foldAckedAnnotationOp(baseline, ackOp);
    const a = result.annotations.find((x) => x.id === 'a');
    expect(a.version).toBe(2);
    expect(a.field_versions).toEqual({ style: 2 });
  });
});

describe('SessionSyncClient — a stream that never opens', () => {
  const probing = (status, body = { detail: 'session not found' }) =>
    vi.fn(async () => ({ ok: status < 400, status, json: async () => body }));

  it('tells the host once when the stream answers 404: the session id is retired', async () => {
    const fetchImpl = probing(404);
    const { client, handlers } = makeClient({ fetchImpl });
    handlers.onStreamRefused = vi.fn();
    client.connect();
    FakeEventSource.instances[0].error(true);
    await flush();
    expect(fetchImpl).toHaveBeenCalledWith(
      expect.stringContaining('/api/sessions/1234-5678/stream?'),
      expect.objectContaining({ headers: { Accept: 'text/event-stream' } })
    );
    expect(handlers.onStreamRefused).toHaveBeenCalledWith(404);
    // The next failed connect does not ask again.
    client.connect();
    FakeEventSource.instances.at(-1).error(true);
    await flush();
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(handlers.onStreamRefused).toHaveBeenCalledTimes(1);
    client.close();
  });

  it('says nothing for a refusal that is not a 404, or a network failure', async () => {
    for (const fetchImpl of [
      // A 404 from something in front of the server, not the stream route's.
      probing(404, { message: 'Not Found' }),
      vi.fn(async () => ({
        ok: false,
        status: 404,
        json: async () => Promise.reject(new Error('html')),
      })),
      probing(429),
      probing(503),
      vi.fn(async () => {
        throw new TypeError('Failed to fetch');
      }),
    ]) {
      FakeEventSource.instances = [];
      const { client, handlers } = makeClient({ fetchImpl });
      handlers.onStreamRefused = vi.fn();
      client.connect();
      FakeEventSource.instances[0].error(true);
      await flush();
      expect(handlers.onStreamRefused).not.toHaveBeenCalled();
      client.close();
    }
  });

  it('does not ask about a stream that was open before it dropped', async () => {
    const fetchImpl = probing(404);
    const { client, handlers } = makeClient({ fetchImpl });
    handlers.onStreamRefused = vi.fn();
    client.connect();
    FakeEventSource.instances[0].emit({ type: 'snapshot', seq: 1, session: { state: {} } });
    FakeEventSource.instances[0].error(true);
    await flush();
    expect(fetchImpl).not.toHaveBeenCalled();
    expect(handlers.onStreamRefused).not.toHaveBeenCalled();
    client.close();
  });

  it('does not tell a client whose stream opened while the probe was asked', async () => {
    let answer;
    const fetchImpl = vi.fn(() => new Promise((resolve) => (answer = resolve)));
    const { client, handlers } = makeClient({ fetchImpl });
    handlers.onStreamRefused = vi.fn();
    client.connect();
    FakeEventSource.instances[0].error(true);
    client.connect();
    FakeEventSource.instances.at(-1).emit({ type: 'snapshot', seq: 1, session: { state: {} } });
    answer({ ok: false, status: 404, json: async () => ({ detail: 'session not found' }) });
    await flush();
    expect(handlers.onStreamRefused).not.toHaveBeenCalled();
    client.close();
  });

  it('aborts a probe still waiting when the client closes', async () => {
    let signal;
    const fetchImpl = vi.fn((url, opts) => {
      signal = opts.signal;
      return new Promise(() => {});
    });
    const { client, handlers } = makeClient({ fetchImpl });
    handlers.onStreamRefused = vi.fn();
    client.connect();
    FakeEventSource.instances[0].error(true);
    expect(signal.aborted).toBe(false);
    client.close();
    expect(signal.aborted).toBe(true);
  });

  it('aborts the probe once a non-404 answer is read, so its stream is not left open', async () => {
    let signal;
    const fetchImpl = vi.fn(async (url, opts) => {
      signal = opts.signal;
      return { ok: true, status: 200, json: async () => ({}) };
    });
    const { client, handlers } = makeClient({ fetchImpl });
    handlers.onStreamRefused = vi.fn();
    client.connect();
    FakeEventSource.instances[0].error(true);
    await flush();
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(signal.aborted).toBe(true);
    expect(handlers.onStreamRefused).not.toHaveBeenCalled();
    client.close();
  });

  it('does not tell a closed client', async () => {
    let answer;
    const fetchImpl = vi.fn(() => new Promise((resolve) => (answer = resolve)));
    const { client, handlers } = makeClient({ fetchImpl });
    handlers.onStreamRefused = vi.fn();
    client.connect();
    FakeEventSource.instances[0].error(true);
    client.close();
    answer({ ok: false, status: 404, json: async () => ({ detail: 'session not found' }) });
    await flush();
    expect(handlers.onStreamRefused).not.toHaveBeenCalled();
  });
});

describe('server attribution', () => {
  it('folds full annotation snapshots including removal on replay and ignores attribution in diffs', () => {
    const initial = { annotations: [{ id: 'n', kind: 'note', version: 1, created_by: 'author' }] };
    const edited = applyOpToMirror(initial, {
      op: 'annotation_created',
      annotation: { id: 'n', kind: 'note', version: 2, created_by: 'author', updated_by: 'editor' },
    });
    expect(edited.annotations[0].updated_by).toBe('editor');
    const undone = foldRemoteAnnotationOp(edited, {
      op: 'annotation_updated',
      annotation: { id: 'n', kind: 'note', version: 3, created_by: 'author' },
    });
    expect(undone.annotations[0]).not.toHaveProperty('updated_by');
    expect(
      computeOps(edited, { annotations: [{ ...edited.annotations[0], updated_by: 'other' }] })
    ).toEqual([]);
    const group = applyOpToMirror(
      { annotations: [{ id: 'g', kind: 'group' }] },
      { op: 'group_membership_changed', group_id: 'g', member_node_ids: [], updated_by: 'editor' }
    );
    expect(group.annotations[0].updated_by).toBe('editor');
  });

  it('delivers create, upsert, update, membership and replay broadcasts to the canvas', () => {
    const onRemoteOps = vi.fn();
    const { client } = makeClient({ handlers: { onRemoteOps } });
    const ops = [
      {
        op: 'annotation_created',
        annotation: { id: 'n', kind: 'note', version: 1, created_by: 'author' },
      },
      {
        op: 'annotation_created',
        annotation: {
          id: 'n',
          kind: 'note',
          version: 2,
          created_by: 'author',
          updated_by: 'upserter',
        },
      },
      {
        op: 'annotation_updated',
        annotation: {
          id: 'n',
          kind: 'note',
          version: 3,
          created_by: 'author',
          updated_by: 'editor',
        },
      },
      {
        op: 'group_membership_changed',
        group_id: 'g',
        member_node_ids: [],
        updated_by: 'member-editor',
      },
      {
        op: 'annotation_updated',
        annotation: { id: 'n', kind: 'note', version: 4, created_by: 'author' },
      },
      {
        op: 'annotation_updated',
        annotation: {
          id: 'n',
          kind: 'note',
          version: 5,
          created_by: 'author',
          updated_by: 'editor',
        },
      },
    ];
    client._baseline = normalizeMirror({ annotations: [{ id: 'g', kind: 'group' }] });
    ops.forEach((op, index) =>
      client._handleEvent({ type: 'op', client_id: 'peer', seq: index + 1, op })
    );
    expect(onRemoteOps.mock.calls.map(([entries]) => entries[0])).toEqual(ops);
    expect(client._baseline.annotations.find((a) => a.id === 'n').updated_by).toBe('editor');
    expect(client._baseline.annotations.find((a) => a.id === 'g').updated_by).toBe('member-editor');
    client.close();
  });

  it('strips attribution from outgoing ops and never takes it from a late acknowledgement', async () => {
    let respond;
    const fetchImpl = vi.fn(
      (url, opts) =>
        new Promise((resolve) => {
          fetchImpl.body = JSON.parse(opts.body);
          respond = resolve;
        })
    );
    const onLocalAnnotationsApplied = vi.fn();
    const { client } = makeClient({ fetchImpl, handlers: { onLocalAnnotationsApplied } });
    client._ready = true;
    client.setBaseline({
      annotations: [{ id: 'g', kind: 'group', version: 1, created_by: 'author' }],
    });
    client._queue = [
      { op: 'annotation_updated', annotation: { id: 'g', kind: 'group', updated_by: 'fake' } },
      { op: 'group_membership_changed', group_id: 'g', member_node_ids: [], updated_by: 'fake' },
      {
        op: 'nodes_replaced',
        node_ids: [],
        annotations: [{ id: 'g', created_by: 'fake', updated_by: 'fake' }],
      },
    ];
    const flushing = client._flushBatch();
    client._handleEvent({
      type: 'op',
      client_id: 'peer',
      seq: 3,
      op: {
        op: 'group_membership_changed',
        group_id: 'g',
        member_node_ids: [],
        updated_by: 'peer',
      },
    });
    const applied = [
      {
        op: 'annotation_updated',
        seq: 1,
        annotation: { id: 'g', kind: 'group', version: 2, created_by: 'author', updated_by: 'me' },
      },
      {
        op: 'group_membership_changed',
        seq: 2,
        group_id: 'g',
        member_node_ids: [],
        updated_by: 'me',
      },
    ];
    respond({ ok: true, json: async () => ({ seq: 2, applied }) });
    await flushing;
    expect(JSON.stringify(fetchImpl.body.ops)).not.toMatch(/created_by|updated_by/);
    expect(client._baseline.annotations[0]).toMatchObject({
      version: 2,
      created_by: 'author',
      updated_by: 'peer',
    });
    expect(onLocalAnnotationsApplied).toHaveBeenCalledTimes(1);
    const [[acked]] = onLocalAnnotationsApplied.mock.calls;
    expect(acked).toHaveLength(1);
    expect(acked[0].annotation.updated_by).toBe('peer');
    client.close();
  });

  it('takes attribution from own echoes in seq order and ignores replayed seqs', () => {
    const onAnnotationAttribution = vi.fn();
    const onRemoteOps = vi.fn();
    const { client } = makeClient({ handlers: { onAnnotationAttribution, onRemoteOps } });
    client.setBaseline({ annotations: [{ id: 'n', kind: 'note', version: 2 }] });
    const echo = (seq, updated_by) =>
      client._handleEvent({
        type: 'op',
        client_id: client.clientId,
        seq,
        op: {
          op: 'annotation_updated',
          annotation: { id: 'n', kind: 'note', version: 1, created_by: 'author', updated_by },
        },
      });
    echo(5, 'me');
    echo(4, 'older');
    expect(client._baseline.annotations[0]).toMatchObject({
      version: 2,
      created_by: 'author',
      updated_by: 'me',
    });
    expect(onAnnotationAttribution.mock.calls).toEqual([
      [{ id: 'n', created_by: 'author', updated_by: 'me' }],
    ]);
    expect(onRemoteOps).not.toHaveBeenCalled();
    client.close();
  });

  it('applies an own echo after an earlier deferred peer broadcast, never before it', () => {
    const onAnnotationAttribution = vi.fn();
    const queued = [];
    const { client } = makeClient({
      deferRemoteOps: true,
      handlers: { onAnnotationAttribution, onRemoteOps: (ops, meta) => queued.push(meta) },
    });
    client.setBaseline({ annotations: [{ id: 'n', kind: 'note', version: 1 }] });
    const annotation = (version, updated_by) => ({
      op: 'annotation_updated',
      annotation: { id: 'n', kind: 'note', version, created_by: 'author', updated_by },
    });
    client._handleEvent({ type: 'op', client_id: 'peer', seq: 1, op: annotation(2, 'peer') });
    client._handleEvent({
      type: 'op',
      client_id: client.clientId,
      seq: 2,
      op: annotation(3, 'me'),
    });
    expect(onAnnotationAttribution).not.toHaveBeenCalled();
    queued.forEach((meta) => meta.applyBaseline());
    expect(client._baseline.annotations[0].updated_by).toBe('me');
    expect(onAnnotationAttribution.mock.calls).toEqual([
      [{ id: 'n', created_by: 'author', updated_by: 'me' }],
    ]);
    client.close();
  });
});
