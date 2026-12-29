/**
 * Realtime sync client for shared visualization sessions (design step 6).
 *
 * Owns the op-protocol SSE subscription and the upstream op POST channel that
 * together replace step 4's full-state PUT (see
 * `docs/MULTI_USER_SESSIONS_DESIGN.md` §3.3/§3.7). Responsibilities:
 *
 *  - Subscribe to `GET /api/sessions/{id}/stream` and dispatch parsed events
 *    (snapshot, catch_up, applied ops, presence, rename, delete, MCP command)
 *    to handlers that `App.jsx` binds to the Zustand store and canvas signals.
 *  - Derive the minimal op set from a full-state snapshot (`syncState`) by
 *    diffing against the last-synced baseline, batch ops and POST them to
 *    `/ops`. This keeps every layout and annotation path (drag, hide, dim,
 *    annotations) converging without wiring an explicit op emitter into each.
 *  - Node membership is the exception: the server is its only writer. A
 *    snapshot never carries it; this browser's own adds, removals and
 *    replacements go out as explicit ops (`sendMembership`), and the baseline
 *    and the canvas change membership only on the server's broadcasts, this
 *    client's own included.
 *  - Stay echo-safe: the baseline mirrors what the server already has, so a
 *    remote op the host re-applies (updating the baseline) never bounces back
 *    out as a fresh local op — no store guard flag needed.
 *  - Reconnect + catch up: the browser `EventSource` auto-reconnects; the client
 *    passes `since_seq` so the server replays missed ops or sends a snapshot,
 *    which the host treats as a resync signal.
 *
 * The module is framework-agnostic (no React, no direct store import): fetch and
 * EventSource are injectable so it unit-tests against fakes.
 */

// Positions are floats from ReactFlow; ignore sub-pixel jitter so idle canvases
// do not emit a stream of no-op node_moved ops.
const POSITION_EPSILON = 0.5;

// Ops only the server emits (docs/SESSION_OVERLAY_CONTRACT.md §15), never
// echoes of a client's own batch.
const SERVER_ONLY_OPS = new Set([
  'graph_change_staged',
  'graph_changes_discarded',
  'graph_changes_merged',
  'write_mode_changed',
]);

// Ops that change which nodes are in the session. The server is their only
// writer: they are sent explicitly, never derived from a snapshot, and their
// broadcasts are applied even when this client sent them.
export const MEMBERSHIP_OPS = new Set(['nodes_added', 'nodes_removed', 'nodes_replaced']);

// Above this many changed positions in one snapshot, collapse them into a single
// layout_applied op instead of one node_moved each — keeps bulk layouts and
// initial materialisation within the server's per-batch op cap.
const LAYOUT_BATCH_THRESHOLD = 20;

// Mirror the server's per-batch caps (design §3.9) so an oversized queue is
// chunked proactively (R9) instead of only after the server rejects a
// too-large batch and the client falls back to one-op-at-a-time recovery.
// The op count is the server's per-client rate-bucket burst (200), not its
// 500-op batch cap: a batch costing more than the whole bucket is refused as
// 413 however long the client waits. The byte cap is kept comfortably under
// the server's 256 KB to leave margin for JSON encoding differences between
// JSON.stringify and the server's json.dumps.
const MAX_OPS_PER_BATCH = 200;
const MAX_BATCH_BYTES = 240 * 1024;

// A single `POST /ops` that never settles (a hung connection through a proxy —
// SSE deployments commonly sit behind Cloud Run / an ingress that can hold a
// half-open request open indefinitely) must not wedge the outbound channel
// forever. Without a bound, `_flush`'s `await this._fetch(...)` never returns,
// the `finally` that clears `_flushing` never runs, and every later flush
// short-circuits on the `_flushing` guard — so all subsequent ops (moves, node
// adds, everything) silently stop reaching the server for the life of the tab.
// A timeout aborts the stuck request so the batch is requeued and retried —
// the same at-least-once retry the pre-existing network-error path already did.
// Resends are safe: set ops and moves are idempotent and annotation_created is
// an upsert-by-id server-side (R3), so a resend after a lost response converges.
// Exported so App.jsx's reconnect-resync reentrancy guard (resyncFromServer,
// task fbd32fc9) can bound its own api.getSession() call by the same value
// rather than duplicating the number — the two exist for the same reason
// (api.js's fetch has no timeout of its own) and must not silently drift
// apart (review round 6).
export const DEFAULT_REQUEST_TIMEOUT_MS = 20_000;

// Selection claims are a purely cosmetic presence marker (design 3.5) — never
// an edit lock (task-annotation-exclusive-edit-leases). The server expires a
// claim 30 s after its last renewal; the local client renews well inside that
// window and mirrors the same TTL so a departed collaborator's marker never
// lingers even if its disconnect event is missed.
const CLAIM_TTL_MS = 30_000;
const CLAIM_RENEW_MS = 15_000;

// Edit leases are the exclusive mechanism a write is actually checked
// against (task-annotation-exclusive-edit-leases): acquired only when real
// editing starts, first-actual-editor-wins, never on mere selection. Same
// TTL/renewal cadence as the (unrelated) selection claim above — both mirror
// the server's 30 s lease/claim TTL — but tracked and renewed independently,
// since a client can select something without editing it and vice versa
// (briefly, for an edit-start entry point like a bulk action that never
// shows a selection outline at all).
const LEASE_TTL_MS = 30_000;
const LEASE_RENEW_MS = 15_000;

// The edge intensity a new session starts at (the server's
// NEW_SESSION_EDGE_INTENSITY): connections stay quiet until their node is
// selected or hovered. A session stored without one keeps full strength.
export const NEW_SESSION_EDGE_INTENSITY = 0.4;

const EMPTY_MIRROR = Object.freeze({
  node_refs: [],
  positions: {},
  hidden_node_ids: [],
  hidden_edge_ids: [],
  // Session-local focus (task-session-focus-dimming-controls): dimmed ids
  // stay on the canvas (unlike hidden_*) but render at reduced prominence;
  // edge_intensity is the session's global baseline opacity for every
  // non-dimmed edge. Diffed/applied the same way as the hidden_* sets below.
  // A session the server does not hold yet is created at the new-session
  // intensity, so a fresh canvas there has nothing to send.
  dimmed_node_ids: [],
  dimmed_edge_ids: [],
  edge_intensity: NEW_SESSION_EDGE_INTENSITY,
  annotations: [],
  // Frozen too: before setBaseline every client shares this one object.
  shape_overrides: Object.freeze({}),
  type_shapes: Object.freeze({}),
  shape_revisions: Object.freeze({}),
});

function roundPos(p) {
  return { x: Math.round((p?.x || 0) * 100) / 100, y: Math.round((p?.y || 0) * 100) / 100 };
}

function samePos(a, b) {
  return (
    Math.abs((a?.x || 0) - (b?.x || 0)) <= POSITION_EPSILON &&
    Math.abs((a?.y || 0) - (b?.y || 0)) <= POSITION_EPSILON
  );
}

/**
 * Normalise a host state object into the comparable baseline mirror shape.
 * A missing field is the empty baseline's (EMPTY_MIRROR), the edge intensity
 * included; a stored server document reaches here through
 * serverStateToMirror, which reads a missing intensity as full strength.
 */
export function normalizeMirror(state) {
  const s = state || {};
  const positions = {};
  for (const [id, pos] of Object.entries(s.positions || {})) {
    if (pos && typeof pos.x === 'number' && typeof pos.y === 'number') {
      positions[id] = roundPos(pos);
    }
  }
  const intensity = Number(s.edge_intensity);
  return {
    node_refs: Array.from(new Set(s.node_refs || [])),
    positions,
    hidden_node_ids: Array.from(new Set(s.hidden_node_ids || [])),
    hidden_edge_ids: Array.from(new Set(s.hidden_edge_ids || [])),
    dimmed_node_ids: Array.from(new Set(s.dimmed_node_ids || [])),
    dimmed_edge_ids: Array.from(new Set(s.dimmed_edge_ids || [])),
    edge_intensity: Number.isFinite(intensity)
      ? Math.max(0, Math.min(1, intensity))
      : EMPTY_MIRROR.edge_intensity,
    annotations: Array.isArray(s.annotations) ? s.annotations : [],
    shape_overrides: { ...s.shape_overrides },
    type_shapes: { ...s.type_shapes },
    shape_revisions: { ...s.shape_revisions },
  };
}

function diffAdded(prev, next) {
  const before = new Set(prev);
  return next.filter((id) => !before.has(id));
}

// Stable serialisation for annotation equality (key order can vary between the
// load path and the canvas snapshot path, so JSON.stringify alone is unsafe).
function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === 'object') {
    const out = {};
    for (const key of Object.keys(value).sort()) out[key] = canonical(value[key]);
    return out;
  }
  return value;
}

// Server-owned bookkeeping (dec-annotation-field-patches-and-conflicts,
// session_store.py's _ANNOTATION_META_FIELDS): never diffed as "content" —
// `version`/`field_versions` change on every remote op regardless of what
// this client edited, and `updated_at`/`created_by` were already excluded
// for the same reason. Diffing them would make every incoming remote update
// look like a further local change and re-publish a no-op patch forever.
const ANNOTATION_META_FIELDS = new Set([
  'id',
  'type',
  'kind',
  'version',
  'field_versions',
  'updated_at',
  'created_by',
  'updated_by',
]);

function annotationsEqual(a, b, { ignoreMembers = false } = {}) {
  const strip = (ann) => {
    const copy = { ...ann };
    delete copy.updated_at;
    delete copy.created_by;
    delete copy.updated_by;
    delete copy.version;
    delete copy.field_versions;
    if (ignoreMembers) delete copy.member_node_ids;
    return copy;
  };
  return JSON.stringify(canonical(strip(a))) === JSON.stringify(canonical(strip(b)));
}

/**
 * Compute the field-level patch that turns `before` (the last-synced
 * baseline) into `next` (the current local canvas value) — only the keys
 * that actually differ, plus the id/type/kind every `annotation_updated` op
 * must carry to identify and validate its target.
 *
 * This is the fix for the whole-annotation clobber
 * (smallfix-whole-annotation-clobber-on-concurrent-different-field-edit):
 * the browser previously always resent the *whole* `next` object on any
 * change, so a field this client never touched — but whose local mirror
 * simply had not yet caught up with a concurrent peer's edit — rode along
 * and silently overwrote that peer's change. Sending only genuinely-changed
 * keys means an untouched field is never in the outgoing patch at all, so
 * there is nothing for it to clobber. Paired with `base_version` (the
 * annotation's version as of `before`), the server can additionally tell a
 * field this client is *trying* to change apart from one merely present —
 * see docs/ANNOTATION_CONTRACT.md's "Two-client conflict matrix".
 */
export function diffAnnotationFields(before, next, { ignoreMembers = false } = {}) {
  const patch = { id: next.id, type: next.type, kind: next.kind };
  const keys = new Set([...Object.keys(before || {}), ...Object.keys(next || {})]);
  for (const key of keys) {
    if (ANNOTATION_META_FIELDS.has(key)) continue;
    if (ignoreMembers && key === 'member_node_ids') continue;
    const beforeValue = canonical(before ? before[key] : undefined);
    const nextValue = canonical(next[key]);
    if (JSON.stringify(beforeValue) !== JSON.stringify(nextValue)) {
      patch[key] = next[key];
    }
  }
  return patch;
}

/**
 * Compute the ordered op batch that turns `prev` (last synced) into `next`.
 * Pure — exported for unit testing. Order: creates before the changes that
 * depend on them, deletions last. Never a membership op: `next.node_refs`
 * only scopes which positions are compared.
 */
export function computeOps(prevState, nextState) {
  const prev = normalizeMirror(prevState);
  const next = normalizeMirror(nextState);
  const ops = [];

  // Positions: only for nodes on the canvas. New-with-position and moved
  // both count. Bulk changes collapse into one layout_applied op.
  const movedIds = next.node_refs.filter((id) => {
    const np = next.positions[id];
    if (!np) return false;
    const pp = prev.positions[id];
    return !pp || !samePos(pp, np);
  });
  if (movedIds.length > LAYOUT_BATCH_THRESHOLD) {
    const positions = {};
    movedIds.forEach((id) => {
      positions[id] = next.positions[id];
    });
    ops.push({ op: 'layout_applied', positions });
  } else {
    movedIds.forEach((id) =>
      ops.push({ op: 'node_moved', node_id: id, position: next.positions[id] })
    );
  }

  const hiddenAdded = diffAdded(prev.hidden_node_ids, next.hidden_node_ids);
  const hiddenRemoved = diffAdded(next.hidden_node_ids, prev.hidden_node_ids);
  if (hiddenAdded.length) ops.push({ op: 'nodes_hidden', node_ids: hiddenAdded });
  if (hiddenRemoved.length) ops.push({ op: 'nodes_shown', node_ids: hiddenRemoved });

  const edgeHiddenAdded = diffAdded(prev.hidden_edge_ids, next.hidden_edge_ids);
  const edgeHiddenRemoved = diffAdded(next.hidden_edge_ids, prev.hidden_edge_ids);
  if (edgeHiddenAdded.length) ops.push({ op: 'edges_hidden', edge_ids: edgeHiddenAdded });
  if (edgeHiddenRemoved.length) ops.push({ op: 'edges_shown', edge_ids: edgeHiddenRemoved });

  const nodeDimmedAdded = diffAdded(prev.dimmed_node_ids, next.dimmed_node_ids);
  const nodeDimmedRemoved = diffAdded(next.dimmed_node_ids, prev.dimmed_node_ids);
  if (nodeDimmedAdded.length) ops.push({ op: 'nodes_dimmed', node_ids: nodeDimmedAdded });
  if (nodeDimmedRemoved.length) ops.push({ op: 'nodes_undimmed', node_ids: nodeDimmedRemoved });

  const edgeDimmedAdded = diffAdded(prev.dimmed_edge_ids, next.dimmed_edge_ids);
  const edgeDimmedRemoved = diffAdded(next.dimmed_edge_ids, prev.dimmed_edge_ids);
  if (edgeDimmedAdded.length) ops.push({ op: 'edges_dimmed', edge_ids: edgeDimmedAdded });
  if (edgeDimmedRemoved.length) ops.push({ op: 'edges_undimmed', edge_ids: edgeDimmedRemoved });

  if (next.edge_intensity !== prev.edge_intensity) {
    ops.push({ op: 'edge_intensity_set', value: next.edge_intensity });
  }

  // Annotations, keyed by id.
  const prevAnn = new Map(prev.annotations.filter((a) => a && a.id).map((a) => [a.id, a]));
  const nextAnn = new Map(next.annotations.filter((a) => a && a.id).map((a) => [a.id, a]));
  for (const [id, ann] of nextAnn) {
    const before = prevAnn.get(id);
    if (!before) {
      ops.push({ op: 'annotation_created', annotation: ann });
      continue;
    }
    // A group's membership has its own op; other fields go through annotation_updated.
    if (ann.kind === 'group') {
      const beforeMembers = before.member_node_ids || [];
      const nextMembers = ann.member_node_ids || [];
      if (JSON.stringify([...beforeMembers].sort()) !== JSON.stringify([...nextMembers].sort())) {
        ops.push({ op: 'group_membership_changed', group_id: id, member_node_ids: nextMembers });
      }
      if (!annotationsEqual(before, ann, { ignoreMembers: true })) {
        ops.push({
          op: 'annotation_updated',
          annotation: diffAnnotationFields(before, ann, { ignoreMembers: true }),
          base_version: before.version,
        });
      }
    } else if (!annotationsEqual(before, ann)) {
      ops.push({
        op: 'annotation_updated',
        annotation: diffAnnotationFields(before, ann),
        base_version: before.version,
      });
    }
  }
  for (const id of prevAnn.keys()) {
    if (!nextAnn.has(id)) ops.push({ op: 'annotation_deleted', annotation_id: id });
  }

  return ops;
}

/**
 * Read nodes a membership broadcast added, for the canvas. A node this client
 * sent with its add (`sent`, from takeSentNodes) is taken from there, not
 * read. A result read across a newer membership version is stale: it keeps
 * only the nodes the server still holds, since a later removal or replace
 * must not be undone by a late read, while a node still held has no other op
 * left to render it. Edges come only from the kept nodes.
 */
export async function hydrateAddedNodes(client, nodeIds, getNodeDetails, sent = null) {
  const version = client.membershipVersion;
  const reads = await Promise.all(
    nodeIds.map((id) => {
      const node = sent?.nodes.get(id);
      if (node)
        return { node, edges: sent.edges.filter((e) => e.source === id || e.target === id) };
      return getNodeDetails(id).catch(() => null);
    })
  );
  const stale = client.membershipVersion !== version;
  const kept = reads.filter((r) => r?.node && (!stale || client.isMember(r.node.id)));
  return { nodes: kept.map((r) => r.node), edges: kept.flatMap((r) => r.edges || []) };
}

// The server omits a group's unset textColor, but the canvas side
// (createAnnotation) always carries ''; without this the next local diff would
// publish a phantom `textColor: ''` patch.
function withGroupTextColor(ann) {
  const merged = { ...ann };
  if ((merged.type ?? merged.kind) === 'group' && typeof merged.textColor !== 'string') {
    merged.textColor = '';
  }
  return merged;
}

/**
 * Apply a single applied op to the baseline mirror (client-side mirror of the
 * server's state transforms). Keeping the baseline current for *remote* ops is
 * what makes the outgoing diff echo-safe: once a remote change is folded into
 * the baseline, the next local snapshot no longer looks like it added it.
 * Pure — exported for unit testing. Returns a new mirror.
 */
// The shape library revision an event needs fetched before it is handled:
// a number, null for "fetch the current one" (the server could not read it, or
// an op adds a saved reference whose entry may have changed while this session
// did not reference it, so no invalidation reached it), else undefined.
function libraryRevisionOf(event) {
  if (event.type === 'library_invalidated') {
    return typeof event.revision === 'number' ? event.revision : null;
  }
  if (event.type === 'snapshot' || event.type === 'catch_up') {
    if (!('library_revision' in event)) return undefined;
    return typeof event.library_revision === 'number' ? event.library_revision : null;
  }
  const op = event.type === 'op' ? event.op : null;
  const saved = (selection) =>
    typeof selection?.ref === 'string' && selection.ref.startsWith('saved:');
  if (op?.op === 'nodes_replaced') {
    return Object.values(op.inserted_shape_overrides || {}).some(saved) ? null : undefined;
  }
  if (op?.op !== 'node_shape_set' && op?.op !== 'type_shape_set') return undefined;
  return saved(op.selection) || saved(op.restore_selection) ? null : undefined;
}

// A type change and its optional node override change have separate revisions.
function currentAppearanceOp(baseline, op, requireRevision = false) {
  const revisions = op.revisions || {};
  const isCurrent = (key) =>
    (revisions[key] == null && !requireRevision) ||
    (Number.isInteger(revisions[key]) && revisions[key] >= (baseline.shape_revisions[key] || 0));
  const target = op.op === 'node_shape_set' ? `node:${op.node_id}` : `type:${op.type}`;
  const targetCurrent = isCurrent(target);
  const nodeKey =
    op.op === 'type_shape_set' && op.clear_node_id != null ? `node:${op.clear_node_id}` : null;
  const nodeCurrent = nodeKey && isCurrent(nodeKey);
  if (!targetCurrent && !nodeCurrent) return null;
  if (!targetCurrent) {
    return {
      op: 'node_shape_set',
      node_id: op.clear_node_id,
      selection: op.restore_selection ?? null,
      revisions: revisions[nodeKey] == null ? {} : { [nodeKey]: revisions[nodeKey] },
    };
  }
  const current = { ...op, revisions: { ...revisions } };
  if (nodeKey && !nodeCurrent) {
    delete current.clear_node_id;
    delete current.restore_selection;
    delete current.revisions[nodeKey];
  }
  return current;
}

export function applyOpToMirror(mirrorState, op) {
  const m = normalizeMirror(mirrorState);
  const type = op && op.op;
  switch (type) {
    case 'nodes_added':
      m.node_refs = Array.from(new Set([...m.node_refs, ...(op.node_ids || [])]));
      // The server places every node it adds in the same op.
      for (const [id, pos] of Object.entries(op.positions || {})) m.positions[id] = roundPos(pos);
      break;
    case 'nodes_removed':
    case 'nodes_replaced': {
      // A replace names the nodes it keeps; everything else leaves.
      const named = new Set(op.node_ids || []);
      const replace = type === 'nodes_replaced';
      const drop = replace ? new Set(m.node_refs.filter((id) => !named.has(id))) : named;
      for (const id of m.node_refs) {
        if (drop.has(id)) {
          const key = `node:${id}`;
          m.shape_revisions[key] = (m.shape_revisions[key] || 0) + 1;
        }
      }
      m.node_refs = replace ? [...named] : m.node_refs.filter((id) => !drop.has(id));
      m.positions = Object.fromEntries(Object.entries(m.positions).filter(([id]) => !drop.has(id)));
      m.hidden_node_ids = m.hidden_node_ids.filter((id) => !drop.has(id));
      m.dimmed_node_ids = m.dimmed_node_ids.filter((id) => !drop.has(id));
      m.shape_overrides = Object.fromEntries(
        Object.entries(m.shape_overrides).filter(([id]) => !drop.has(id))
      );
      m.annotations = m.annotations.map((a) =>
        Array.isArray(a.member_node_ids)
          ? { ...a, member_node_ids: a.member_node_ids.filter((id) => !drop.has(id)) }
          : a
      );
      // A replace carries the layout it leaves: every member's position, the
      // hidden set and, for a loaded view, the annotations it changed or removed.
      if (replace) {
        m.shape_overrides = { ...m.shape_overrides, ...op.inserted_shape_overrides };
        m.shape_revisions = { ...m.shape_revisions, ...op.inserted_shape_revisions };
        for (const [id, pos] of Object.entries(op.positions || {})) m.positions[id] = roundPos(pos);
        if (Array.isArray(op.hidden_node_ids)) m.hidden_node_ids = [...op.hidden_node_ids];
        if (Array.isArray(op.annotations)) {
          const changed = new Map(op.annotations.map((a) => [a.id, withGroupTextColor(a)]));
          const removed = new Set(op.removed_annotation_ids || []);
          m.annotations = [
            ...m.annotations.filter((a) => !removed.has(a.id) && !changed.has(a.id)),
            ...changed.values(),
          ];
        }
      }
      break;
    }
    case 'graph_changes_discarded':
    case 'graph_changes_merged':
      // Nodes the change took out of the graph left the session with it.
      return op.dropped_node_ids?.length
        ? applyOpToMirror(m, { op: 'nodes_removed', node_ids: op.dropped_node_ids })
        : m;
    case 'node_shape_set':
    case 'type_shape_set': {
      const node = type === 'node_shape_set';
      const target = node ? op.node_id : op.type;
      const map = node ? m.shape_overrides : m.type_shapes;
      if (op.selection == null) delete map[target];
      else
        Object.defineProperty(map, target, {
          value: op.selection,
          enumerable: true,
          configurable: true,
          writable: true,
        });
      if (!node && op.clear_node_id != null) {
        delete m.shape_overrides[op.clear_node_id];
        if (op.restore_selection != null) {
          Object.defineProperty(m.shape_overrides, op.clear_node_id, {
            value: op.restore_selection,
            enumerable: true,
            configurable: true,
            writable: true,
          });
        }
      }
      for (const [key, revision] of Object.entries(op.revisions || {})) {
        m.shape_revisions[key] = Math.max(m.shape_revisions[key] || 0, revision);
      }
      break;
    }
    case 'node_moved':
      if (op.node_id && op.position)
        m.positions = { ...m.positions, [op.node_id]: roundPos(op.position) };
      break;
    case 'layout_applied':
      for (const [id, pos] of Object.entries(op.positions || {})) m.positions[id] = roundPos(pos);
      break;
    case 'nodes_hidden':
      m.hidden_node_ids = Array.from(new Set([...m.hidden_node_ids, ...(op.node_ids || [])]));
      break;
    case 'nodes_shown': {
      const drop = new Set(op.node_ids || []);
      m.hidden_node_ids = m.hidden_node_ids.filter((id) => !drop.has(id));
      break;
    }
    case 'edges_added':
    case 'edges_removed':
    case 'edges_updated':
      // Edges are graph-derived, not part of the mirror (see sendEdgesAdded):
      // there is no edge set to fold, so these ops never affect the outgoing
      // diff — they are pure fan-out signals.
      break;
    case 'edges_hidden':
      m.hidden_edge_ids = Array.from(new Set([...m.hidden_edge_ids, ...(op.edge_ids || [])]));
      break;
    case 'edges_shown': {
      const drop = new Set(op.edge_ids || []);
      m.hidden_edge_ids = m.hidden_edge_ids.filter((id) => !drop.has(id));
      break;
    }
    case 'nodes_dimmed':
      m.dimmed_node_ids = Array.from(new Set([...m.dimmed_node_ids, ...(op.node_ids || [])]));
      break;
    case 'nodes_undimmed': {
      const drop = new Set(op.node_ids || []);
      m.dimmed_node_ids = m.dimmed_node_ids.filter((id) => !drop.has(id));
      break;
    }
    case 'edges_dimmed':
      m.dimmed_edge_ids = Array.from(new Set([...m.dimmed_edge_ids, ...(op.edge_ids || [])]));
      break;
    case 'edges_undimmed': {
      const drop = new Set(op.edge_ids || []);
      m.dimmed_edge_ids = m.dimmed_edge_ids.filter((id) => !drop.has(id));
      break;
    }
    case 'edge_intensity_set':
      if (typeof op.value === 'number') m.edge_intensity = Math.max(0, Math.min(1, op.value));
      break;
    case 'annotation_created':
    case 'annotation_updated': {
      const ann = op.annotation;
      if (ann && ann.id) {
        const idx = m.annotations.findIndex((a) => a.id === ann.id);
        const next = m.annotations.slice();
        const merged = withGroupTextColor(idx === -1 ? ann : { ...next[idx], ...ann });
        // Server results are full snapshots; an absent updated_by clears it on undo.
        if (ann.version != null && !Object.hasOwn(ann, 'updated_by')) delete merged.updated_by;
        if (idx === -1) next.push(merged);
        else next[idx] = merged;
        m.annotations = next;
      }
      break;
    }
    case 'annotation_deleted':
      m.annotations = m.annotations.filter((a) => a.id !== op.annotation_id);
      break;
    case 'group_membership_changed':
      m.annotations = m.annotations.map((a) =>
        a.id === op.group_id && a.kind === 'group'
          ? {
              ...a,
              member_node_ids: [...(op.member_node_ids || [])],
              ...(Object.hasOwn(op, 'updated_by') ? { updated_by: op.updated_by } : {}),
            }
          : a
      );
      break;
    default:
      break; // session_renamed etc. carry no mirror state
  }
  // A server-side group write rebases the nodes it adopts or releases.
  for (const [id, pos] of Object.entries(op.member_positions || {}))
    m.positions[id] = roundPos(pos);
  return m;
}

/**
 * Return `nextState` with every annotation's `version`/`field_versions` set
 * to what this client will treat as current once `ops` (about to be
 * enqueued — see `syncState`) are sent.
 *
 * A touched annotation (one `ops` carries an `annotation_created` or
 * `annotation_updated` for) gets the version the server is expected to bump
 * it to — mirroring `session_store.py`'s own bump exactly: new version =
 * the baseline's prior version + 1; `field_versions[k]` = that new version
 * for every key the outgoing patch actually touches, never one it does not.
 * A brand new `annotation_created` (no baseline entry for the id yet)
 * predicts version 1 / empty `field_versions`, matching the server's
 * fresh-annotation branch — `group_membership_changed` never bumps version
 * server-side and is not one of the two op types this function acts on.
 *
 * This closes the same-client self-conflict race (round 2 review,
 * dec-annotation-field-patches-and-conflicts): `annotationChangeScheduler.js`
 * publishes `style`/`geometry`/`create`/`delete` immediately, with no
 * debounce, so two rapid edits to the *same* field both get computed before
 * either's ack lands. Assigning `this._baseline = nextState` verbatim (the
 * pre-fix behaviour) would leave the baseline's version/field_versions at
 * whatever the *canvas* last had — which only learns the fresh value
 * asynchronously, through the ack round-trip (`onLocalAnnotationsApplied`)
 * — so the second edit would read back the same pre-send version and send
 * an identical, already-stale `base_version`, and the server would refuse
 * the batch as a conflict against no one but this client's own prior write.
 *
 * An annotation `ops` does *not* touch this round keeps the *baseline's*
 * own version/field_versions rather than `nextState`'s: the internal
 * baseline is updated synchronously the moment either a local send is
 * predicted (this function, on the previous call) or a remote op arrives
 * (`_handleEvent`'s `'op'` case), so it is always at least as current as the
 * canvas for these two fields — taking the canvas's copy here instead would
 * silently undo whatever an earlier call already predicted for it before
 * the canvas caught up.
 */
export function predictAnnotationVersionsForSend(baselineState, nextState, ops) {
  const baseline = normalizeMirror(baselineState);
  const next = normalizeMirror(nextState);
  const baselineAnn = new Map(baseline.annotations.filter((a) => a && a.id).map((a) => [a.id, a]));
  const predicted = new Map();
  for (const op of ops || []) {
    if (op.op !== 'annotation_created' && op.op !== 'annotation_updated') continue;
    const patch = op.annotation;
    if (!patch || !patch.id) continue;
    const before = baselineAnn.get(patch.id);
    if (op.op === 'annotation_created' && !before) {
      predicted.set(patch.id, { version: 1, field_versions: {} });
      continue;
    }
    const version = (Number(before?.version) || 1) + 1;
    const field_versions = { ...(before?.field_versions || {}) };
    for (const key of Object.keys(patch)) {
      if (key === 'id' || key === 'type' || key === 'kind') continue;
      field_versions[key] = version;
    }
    predicted.set(patch.id, { version, field_versions });
  }
  next.annotations = next.annotations.map((a) => {
    if (!a || !a.id) return a;
    const override = predicted.get(a.id);
    if (override) return { ...a, ...override };
    const known = baselineAnn.get(a.id);
    if (!known) return a;
    return { ...a, version: known.version, field_versions: known.field_versions };
  });
  return next;
}

/**
 * Fold one just-acked `annotation_created`/`annotation_updated` result onto
 * the baseline the same way `applyOpToMirror` always has — except `version`
 * and `field_versions` are merged to the *higher* of what the baseline
 * already holds and what this ack reports, never regressed to the ack's
 * value outright.
 *
 * A later, still-unacked local edit to the *same* annotation may already
 * have advanced the baseline past what this ack knows about: the ack is
 * only authoritative as of the *earlier* op it is acking, computed and sent
 * before that later op existed (see `predictAnnotationVersionsForSend`,
 * which is what put that further-advanced value there). Overwriting it here
 * would wipe an already-baked, already-sent prediction — including a
 * `field_versions` entry for a field only that later op touched, which this
 * ack's response never mentions at all — and reintroduce the same
 * self-conflict race this whole mechanism exists to close, once the later
 * op's own ack arrives and the server's per-field check runs against a
 * version this client had already moved past locally.
 *
 * Every other field (the annotation's actual content) is still taken from
 * the ack as-is via `applyOpToMirror`, unchanged from before this function
 * existed — a real content-ordering question `_flush`'s success branch
 * already had before this task and out of this fix's scope.
 */
export function foldAckedAnnotationOp(mirrorState, op) {
  const mirror = normalizeMirror(mirrorState);
  const ann = op && op.annotation;
  if (!ann || !ann.id) return applyOpToMirror(mirror, op);
  const current = mirror.annotations.find((a) => a.id === ann.id);
  if (!current) return applyOpToMirror(mirror, op);
  const version = Math.max(Number(current.version) || 0, Number(ann.version) || 0);
  const field_versions = { ...(current.field_versions || {}) };
  for (const [field, v] of Object.entries(ann.field_versions || {})) {
    const nv = Number(v) || 0;
    if (nv > (field_versions[field] || 0)) field_versions[field] = nv;
  }
  return applyOpToMirror(mirror, { ...op, annotation: { ...ann, version, field_versions } });
}

/**
 * Whether an `annotation_created`/`annotation_updated` op is stale/reordered
 * relative to what `mirrorState`'s baseline already holds for that
 * annotation — the exact predicate `foldRemoteAnnotationOp` (below) uses to
 * decide whether to drop an incoming remote op atomically, factored out on
 * its own (round 5, smallfix-applyremoteop-canvas-no-version-guard) so
 * `_handleEvent`'s `'op'` case can gate delivery to `onRemoteOps` — and so
 * ultimately reach the *canvas* App.jsx renders from it — on the very same
 * decision, rather than adding a second, independently-drifting
 * reimplementation of this comparison at the canvas layer (a third one,
 * after `foldAckedAnnotationOp`'s own differently-scoped merge, would have
 * been a fourth-order repeat of the same bug class this whole four-round
 * chain exists to close: two guards that *should* always agree but are
 * free, by construction, to quietly stop agreeing).
 *
 * A non-annotation op, an op with no `annotation.id`, an id the mirror has
 * no entry for yet (a fresh annotation — round 3's "no baseline entry"
 * rule), or a version that cannot be compared as a finite number, all read
 * as "not stale": the caller should apply normally. See
 * `foldRemoteAnnotationOp`'s own docstring below for the full reasoning on
 * why a strictly lower version means the whole incoming record — content
 * included — is already superseded.
 */
export function isAnnotationOpStale(mirrorState, op) {
  const type = op && op.op;
  if (type !== 'annotation_created' && type !== 'annotation_updated') return false;
  const ann = op.annotation;
  if (!ann || !ann.id) return false;
  const mirror = normalizeMirror(mirrorState);
  const current = mirror.annotations.find((a) => a.id === ann.id);
  if (!current) return false;
  const incomingVersion = Number(ann.version);
  const currentVersion = Number(current.version) || 0;
  return Number.isFinite(incomingVersion) && incomingVersion < currentVersion;
}

/**
 * Apply a remote `annotation_created`/`annotation_updated` broadcast to the
 * baseline, refusing to let it regress an annotation this client already
 * has newer data for. Sole caller: `_handleEvent`'s `'op'` case, for an op
 * attributed to a genuinely different client — never this client's own
 * (that echo is filtered before reaching here, see the "echo of our own
 * op" check just above that call site).
 *
 * Round 3 review, following the same-client race fix in
 * `foldAckedAnnotationOp` (round 2): the SSE stream and this client's own
 * POST-ack channel have no cross-ordering guarantee (see the R15 comment on
 * `_appliedSeq` above — a concurrent op's broadcast can still be in flight
 * on a separate HTTP connection when this client's own later op's ack
 * already landed). So a genuinely different client's broadcast for a
 * chronologically EARLIER op can arrive after this client's own
 * already-acked LATER op on the same annotation, and — applied
 * unconditionally via plain `applyOpToMirror`, as before this fix — would
 * silently regress both `version`/`field_versions` and content back to that
 * earlier point, reintroducing the exact spurious `field_conflict` the
 * whole round-2 mechanism exists to close, this time from a genuine
 * two-client interleaving rather than a same-client race.
 *
 * This function is deliberately NOT `foldAckedAnnotationOp` reused
 * unmodified: that function max-merges `version`/`field_versions` but still
 * overwrites content unconditionally (documented in its own docstring as an
 * accepted, separately-tracked gap for the ack path, where the content is
 * always this client's own trustworthy write). Reusing it here would fix
 * the version regression but still let a stale broadcast's stale content
 * overwrite fresher confirmed fields — version:3 but a field's value
 * reverted to its version-2 content, an internally inconsistent record.
 * Every `annotation_created`/`annotation_updated` op the server emits
 * carries the FULL current record (`session_store.py` mutates the one
 * server-side object in place and hands back the whole thing, never a
 * diff — see `applied["annotation"] = target`), so a lower `version` than
 * the baseline already holds means the ENTIRE incoming record is already a
 * strictly older, superseded snapshot: there is no field in it the
 * baseline's newer snapshot does not already have at least as current,
 * because the server applies ops for one annotation strictly in sequence
 * against that single shared object — whichever of two ops actually landed
 * first server-side is already folded into whichever landed second. So
 * rejecting the whole stale op atomically (rather than merging it in
 * field-by-field against its own `field_versions`) is not just simpler but
 * more correct here: a per-field merge would compare the incoming op's
 * server-assigned version numbers against a baseline that can itself be a
 * locally *predicted*, not-yet-confirmed version
 * (`predictAnnotationVersionsForSend`, possibly still in flight when this
 * op arrives) — mixing fields from two different, not-necessarily-aligned
 * numbering schemes risks synthesizing a record no real server snapshot
 * ever actually was. Dropping the whole op instead only ever keeps a
 * complete, real snapshot already applied; if the drop was itself
 * over-cautious (this client's own predicted baseline overshot true server
 * order), this client's own next ack — always a full, cumulative snapshot
 * too, via `foldAckedAnnotationOp` — recovers anything the rejected
 * broadcast would have contributed, for the same reason: full-object state
 * for one annotation is cumulative, never lost by ignoring an earlier,
 * already-superseded echo of it.
 *
 * A version tie, an annotation this baseline has no entry for yet (a fresh
 * id), or an op whose version cannot be compared, all apply normally
 * through the ordinary `applyOpToMirror` path — this only ever changes
 * behaviour for a genuine regression. Non-annotation ops are untouched.
 * The staleness test itself is `isAnnotationOpStale` (above) — kept as one
 * pure predicate so `_handleEvent` can consult the exact same answer this
 * function acts on, without recomputing its own version of it.
 */
export function foldRemoteAnnotationOp(mirrorState, op) {
  const mirror = normalizeMirror(mirrorState);
  const type = op && op.op;
  if (type !== 'annotation_created' && type !== 'annotation_updated') {
    return applyOpToMirror(mirror, op);
  }
  if (isAnnotationOpStale(mirror, op)) {
    // Stale/reordered broadcast — this client's baseline is already at
    // least this current for this annotation (see docstring above). Drop
    // the whole op atomically rather than partially merge it in.
    return mirror;
  }
  return applyOpToMirror(mirror, op);
}

const ATTRIBUTION_FIELDS = ['created_by', 'updated_by'];

/**
 * The attribution a broadcast op carries for one annotation, or null.
 * Annotation ops carry full snapshots, so an absent field is a removal.
 */
function attributionOf(op) {
  if ((op?.op === 'annotation_created' || op?.op === 'annotation_updated') && op.annotation?.id) {
    const { id, created_by, updated_by } = op.annotation;
    return { id, created_by, updated_by };
  }
  if (op?.op === 'group_membership_changed' && op.group_id && Object.hasOwn(op, 'updated_by')) {
    return { id: op.group_id, updated_by: op.updated_by };
  }
  return null;
}

function withAttribution(target, attribution) {
  const next = { ...target };
  for (const key of ATTRIBUTION_FIELDS) {
    if (!Object.hasOwn(attribution, key)) continue;
    if (attribution[key] === undefined) delete next[key];
    else next[key] = attribution[key];
  }
  return next;
}

export class SessionSyncClient {
  /**
   * @param {Object} opts
   * @param {string} opts.sessionId
   * @param {string} opts.clientId
   * @param {string|null} [opts.displayName]
   * @param {string} opts.streamUrl  Full SSE URL (query appended by the client).
   * @param {string} opts.opsUrl     Full POST URL for op batches.
   * @param {Object} [opts.handlers] onReady, onResync, onRemoteOps (never
   *   called for a stale/reordered annotation_created/annotation_updated
   *   broadcast — `isAnnotationOpStale`/`foldRemoteAnnotationOp` reject it at
   *   the same point they keep it out of the internal sync baseline, so a
   *   caller applying these ops straight onto a live canvas, as App.jsx
   *   does, is protected by construction rather than needing its own version
   *   check — see `_handleEvent`'s `'op'` case), onPresence, onSelections,
   *   onLeases, onPresenceJoined, onPresenceLeft, onSessionRenamed,
   *   onSessionDeleted, onDropped, onCommand, onViewportSummoned,
   *   onAnnotationAttribution ({id, created_by?, updated_by?} from the
   *   broadcast stream, the only source of annotation attribution),
   *   onStreamRefused (the stream answered 404 before it ever opened: the
   *   session id is retired), onHeldSaveReleased (a snapshot arrived while a
   *   broadcast held autosave; the host takes a fresh one now),
   *   onLibraryRevision (the shape library revision a snapshot, catch-up or
   *   library invalidation carries; a returned promise holds that event and
   *   every later one until it settles, so the host fetches the library
   *   before it resolves session state),
   *   onLocalAnnotationsApplied (fired
   *   with the acked annotation_created/annotation_updated `applied` entries
   *   after this client's own op batch lands, so the caller can thread the
   *   server's confirmed version/field_versions back onto the live canvas —
   *   see `_flush`'s success branch).
   * @param {number} [opts.flushIntervalMs]
   * @param {Function} [opts.fetchImpl]
   * @param {Function} [opts.EventSourceImpl]
   * @param {Function} [opts.nowFn] Monotonic clock for claim TTLs (injectable for tests).
   */
  constructor({
    sessionId,
    clientId,
    displayName = null,
    streamUrl,
    opsUrl,
    handlers = {},
    flushIntervalMs = 150,
    requestTimeoutMs = DEFAULT_REQUEST_TIMEOUT_MS,
    fetchImpl,
    EventSourceImpl,
    nowFn,
    deferRemoteOps = false,
  }) {
    this.sessionId = sessionId;
    this.clientId = clientId;
    this.displayName = displayName;
    this.streamUrl = streamUrl;
    this.opsUrl = opsUrl;
    this.handlers = handlers;
    this._deferRemoteOps = deferRemoteOps;
    this.flushIntervalMs = flushIntervalMs;
    // Upper bound on how long a single ops POST may stay in flight before it is
    // aborted and retried; <= 0 disables the bound. See DEFAULT_REQUEST_TIMEOUT_MS.
    this._requestTimeoutMs = requestTimeoutMs;
    this._fetch = fetchImpl || (typeof fetch !== 'undefined' ? fetch.bind(globalThis) : null);
    this._EventSource =
      EventSourceImpl || (typeof EventSource !== 'undefined' ? EventSource : null);
    this._now = nowFn || (() => Date.now());

    this._baseline = EMPTY_MIRROR;
    this._queue = [];
    // Ops _takeBatch() has already spliced out of _queue for a POST that has
    // not yet settled — tracked separately so getPendingOps() (the reconnect
    // path's "what did this client edit that the server doesn't have yet"
    // read — see that method) still reports them. Without this, an op whose
    // batch happened to be mid-flight at the exact moment a connection drop
    // and reconnect landed would be invisible to that read (spliced out of
    // _queue already, not yet confirmed delivered), reproducing the same
    // vanishing-edit bug on a narrower trigger.
    this._inFlightOps = [];
    this._seq = 0;
    // Highest seq actually applied from a stream event (snapshot/catch_up/op),
    // as opposed to `_seq` — which `_flush` also optimistically advances to the
    // POST response's `body.seq`, the server's *global* seq right after our
    // batch landed. That global value can be ahead of what our own SSE stream
    // has delivered yet (a concurrent op from another client that committed
    // just before ours, whose broadcast is still in flight on a different HTTP
    // connection). The R15 duplicate/stale guard must dedupe against what we've
    // actually seen, not that optimistic ceiling, or a legitimately-not-yet-
    // -received op arriving after our own POST response would be silently
    // dropped forever instead of applied late.
    this._appliedSeq = 0;
    this._ready = false; // stream has delivered its first event (session exists)
    // Resolvers for whenReady() callers (image ingest — see that method):
    // posts directly rather than through the op queue, so it needs its own
    // wait for the same "session exists server-side" fact _flush() already
    // guards on, instead of racing the stream's own lazy materialisation.
    this._readyWaiters = [];
    this._hadSnapshot = false;
    // Whether the baseline holds server state: setBaseline() was given loaded
    // or seq-less state, or a snapshot confirmed the seq a `{}` placeholder
    // was seeded at.
    this._baselineWritten = false;
    this._refusalProbed = false; // asked once why the stream never opened
    this._probeController = null;
    // Seq the host's initial REST load reflected (setBaseline's `seq`), or
    // null when the baseline did not come from a load. The first stream
    // snapshot carries no content the host applies, so a snapshot newer than
    // this means ops landed between that load and the stream subscribe.
    this._loadedSeq = null;
    this._source = null;
    this._flushTimer = null;
    this._retryTimer = null;
    this._reconnectTimer = null;
    this._closed = false;
    // Stream events held while the host fetches the shape library.
    this._eventBacklog = [];
    this._libraryWait = false;
    this._flushing = false;
    this._forceSingle = false;

    // Annotation ids folded into the baseline directly via foldLocalOp,
    // awaiting the one echo delivery that would otherwise fold the same
    // (by-then possibly stale) creation-time content over it a second time —
    // see foldLocalOp and _handleEvent's 'op' case.
    this._locallyFoldedAnnotationIds = new Set();
    // Acknowledged appearance writes ({seq, entry}) whose stream position has
    // not been reached yet; see _releaseAppearanceAcks.
    this._appearanceAcks = [];
    // Captured pending operations keep their own server receipt without retaining
    // settled operations for the lifetime of the session.
    this._appearanceReceipts = new WeakMap();
    this._appearanceEchoes = new WeakSet();
    // The session's membership version: the stream seq of the last
    // membership op applied, or the seq a loaded baseline, snapshot or
    // catch-up reflects. A hydration read across a change of it is stale
    // (hydrateAddedNodes).
    this._membershipVersion = 0;
    // What this client's own adds and replaces were sent with, so drawing
    // their broadcast needs no read: node id -> {node, sent}, where `sent` is
    // the op's {edges, onDrawn}. Data only: the canvas still takes the node
    // from the broadcast (takeSentNodes).
    this._sentNodes = new Map();
    // Broadcasts still being drawn (holdLayoutSave), and the nodes this
    // browser's user moved since the last snapshot (noteUserMoved).
    this._renderHolds = 0;
    // Bumped by every hold, so a hold that began and ended unseen still shows.
    this._renderHoldGeneration = 0;
    this._localEditHolds = 0;
    this._localEditWaiters = [];
    this._savePendingRelease = false;
    this._userMoved = new Set();

    // Presence + selection claims (design 3.4 / 3.5), all ephemeral.
    this._roster = new Map(); // client_id -> member {client_id, display_name, color}
    this._claims = new Map(); // element_id -> { clientId, expiresAt }
    this._localSelection = []; // element ids this client currently claims
    this._renewTimer = null;
    this._pruneTimer = null;

    // Edit leases (task-annotation-exclusive-edit-leases), also ephemeral but
    // tracked separately from selection claims above — see LEASE_TTL_MS.
    this._leases = new Map(); // element_id -> { clientId, expiresAt }
    this._activeEditIds = new Set(); // element ids this client is actively editing
    // Ids the caller currently *wants* held, set synchronously the instant
    // beginEditing is called — distinct from _activeEditIds, which only gains
    // an id once its acquisition round trip actually resolves. See
    // beginEditing's docstring for why this exists: without it, an
    // endEditing that lands while the matching beginEditing is still
    // in-flight has nothing in _activeEditIds to find yet, so the release
    // would silently do nothing and the later-resolving acquire would then
    // hold a lease nobody wants released — until the 30s TTL expired.
    this._editIntent = new Set();
    this._leaseRenewTimer = null;
    this._leasePruneTimer = null;
  }

  get seq() {
    return this._seq;
  }
  // Read-only view of `_appliedSeq`, for App.jsx's resyncFromServer: a reload
  // whose payload seq is below this is older than state the stream already
  // applied, and applying it would wipe that state.
  get appliedSeq() {
    return this._appliedSeq;
  }
  get connected() {
    return this._source != null;
  }

  /**
   * Ops enqueued locally that have not yet been confirmed delivered to the
   * server (queued while offline, awaiting a retry, or simply not flushed
   * yet). A shallow copy, so callers cannot mutate the live queue.
   *
   * Exists for the reconnect path (task fbd32fc9): a resync after a dropped
   * connection reloads the canvas wholesale from server truth (see App.jsx's
   * resyncFromServer), which would otherwise silently discard whatever this
   * client edited while offline — that content never reached the server, so
   * the reload has no way to know about it. The caller reads this list
   * *before* the reload and replays it afterwards; nothing here removes the
   * ops from the queue, so the normal flush still delivers them to the
   * server exactly once ordinary delivery would.
   *
   * Includes ops _takeBatch() has already spliced out of the queue for a POST
   * still awaiting a response (_inFlightOps), not just what is still sitting
   * in _queue — a connection can drop while a batch is mid-flight, and that
   * batch will not rejoin _queue until its own request eventually settles.
   */
  getPendingOps() {
    return this._inFlightOps.concat(this._queue);
  }

  /** Queue captured, acknowledged appearance writes for replay after a reload. */
  replayAcknowledgedAppearanceOps(capturedOps) {
    if (this._closed || !this.handlers.onRemoteOps) return 0;
    let count = 0;
    for (const captured of capturedOps || []) {
      const receipt = captured && this._appearanceReceipts.get(captured);
      if (!receipt) continue;
      const op = { ...receipt, revisions: { ...receipt.revisions } };
      const applyBaseline = () => {
        const current = currentAppearanceOp(this._baseline, op, true);
        if (!current) return false;
        for (const key of Object.keys(op)) delete op[key];
        Object.assign(op, current);
        this._baseline = applyOpToMirror(this._baseline, op);
        return true;
      };
      this.handlers.onRemoteOps([op], {
        clientId: this.clientId,
        sessionId: this.sessionId,
        applyBaseline,
      });
      count += 1;
    }
    return count;
  }

  /**
   * The position the baseline currently holds for a node, or null. Lets the host
   * place a node that another client added-then-moved at its authoritative spot,
   * even though the two ops arrive as separate async-applied events.
   */
  baselinePosition(nodeId) {
    const p = this._baseline.positions[nodeId];
    return p ? { x: p.x, y: p.y } : null;
  }

  /** Membership and positions as held by the sync baseline at this instant. */
  captureBaseline() {
    return {
      node_refs: [...this._baseline.node_refs],
      positions: { ...this._baseline.positions },
    };
  }

  /**
   * Whether the baseline reflects server state rather than a placeholder. A
   * stream drop since then does not undo that.
   */
  hasCaptureBaseline() {
    return this._baselineWritten;
  }

  /** The node ids the baseline holds hidden. */
  baselineHiddenNodeIds() {
    return [...this._baseline.hidden_node_ids];
  }

  /** Whether the server's membership, as last broadcast, holds `nodeId`. */
  isMember(nodeId) {
    return this._baseline.node_refs.includes(nodeId);
  }

  /**
   * Take what this client sent with its own adds of `nodeIds`: the nodes by
   * id, the edges of their ops, and an `onDrawn` that runs those ops' own
   * follow-ups (once the host has drawn them). Taken once, by whichever
   * broadcast names a node first.
   */
  takeSentNodes(nodeIds) {
    const nodes = new Map();
    const ops = new Set();
    for (const id of nodeIds || []) {
      const entry = this._sentNodes.get(id);
      if (!entry) continue;
      this._sentNodes.delete(id);
      nodes.set(id, entry.node);
      ops.add(entry.sent);
    }
    const sent = [...ops];
    return {
      nodes,
      edges: sent.flatMap((s) => s.edges),
      onDrawn: () => sent.forEach((s) => s.onDrawn?.()),
    };
  }

  /**
   * After a full resync, which replaces the broadcasts of whatever it covers:
   * take what own adds and replaces no pending op still names were sent with,
   * for the nodes the reloaded membership holds. The rest are let go.
   */
  takeResyncedSentNodes(pendingOps) {
    const waiting = new Set(
      (pendingOps || []).filter((op) => MEMBERSHIP_OPS.has(op?.op)).flatMap((op) => op.node_ids)
    );
    const settled = [...this._sentNodes.keys()].filter((id) => !waiting.has(id));
    this.takeSentNodes(settled.filter((id) => !this.isMember(id)));
    return this.takeSentNodes(settled);
  }

  get membershipVersion() {
    return this._membershipVersion;
  }

  // ── Presence + selection claims (design 3.4 / 3.5) ─────────────────────────

  /** Current roster as an array of members ({client_id, display_name, color}). */
  getRoster() {
    return Array.from(this._roster.values());
  }

  /**
   * Live selection claims held by *other* clients, as
   * ``element_id -> { clientId, color, displayName }``. Own claims are excluded
   * (the local user already sees their own selection natively) and expired
   * claims are skipped, so this is safe to render directly as remote markers.
   */
  getRemoteSelections() {
    const now = this._now();
    const out = {};
    for (const [eid, claim] of this._claims) {
      if (claim.expiresAt <= now || claim.clientId === this.clientId) continue;
      const member = this._roster.get(claim.clientId);
      if (!member) continue;
      out[eid] = {
        clientId: claim.clientId,
        color: member.color,
        displayName: member.display_name,
      };
    }
    return out;
  }

  /**
   * Declare which elements the local user has selected. Diffs against the last
   * declared set: newly selected elements are claimed, deselected ones released,
   * and a renewal timer keeps the active claims alive server-side. No-ops when
   * the selection is unchanged, so it is safe to call on every selection event.
   */
  setLocalSelection(elementIds) {
    const next = Array.from(
      new Set((elementIds || []).filter((id) => typeof id === 'string' && id))
    );
    const nextSet = new Set(next);
    const prevSet = new Set(this._localSelection);
    const added = next.filter((id) => !prevSet.has(id));
    const removed = this._localSelection.filter((id) => !nextSet.has(id));
    this._localSelection = next;
    if (removed.length) this._enqueue([{ op: 'selection_released', element_ids: removed }]);
    if (added.length) this._enqueue([{ op: 'selection_claimed', element_ids: added }]);
    if (next.length) this._startRenewTimer();
    else this._stopRenewTimer();
  }

  _emitPresence() {
    if (this.handlers.onPresence) this.handlers.onPresence(this.getRoster());
  }

  _emitSelections() {
    if (this.handlers.onSelections) this.handlers.onSelections(this.getRemoteSelections());
  }

  _seedPresence(roster, claims) {
    this._roster = new Map(
      (roster || []).filter((m) => m && m.client_id).map((m) => [m.client_id, m])
    );
    const now = this._now();
    this._claims = new Map();
    for (const [eid, clientId] of Object.entries(claims || {})) {
      this._claims.set(eid, { clientId, expiresAt: now + CLAIM_TTL_MS });
    }
    this._emitPresence();
    this._emitSelections();
  }

  _applyClaimOp(clientId, op) {
    const ids = Array.isArray(op.element_ids) ? op.element_ids : [];
    if (!ids.length) return;
    if (op.op === 'selection_claimed') {
      const expiresAt = this._now() + CLAIM_TTL_MS;
      for (const eid of ids) this._claims.set(eid, { clientId, expiresAt });
    } else {
      for (const eid of ids) {
        const held = this._claims.get(eid);
        if (held && held.clientId === clientId) this._claims.delete(eid);
      }
    }
    this._emitSelections();
  }

  _pruneClaims() {
    const now = this._now();
    let changed = false;
    for (const [eid, claim] of this._claims) {
      if (claim.expiresAt <= now) {
        this._claims.delete(eid);
        changed = true;
      }
    }
    if (changed) this._emitSelections();
  }

  _startPruneTimer() {
    if (this._pruneTimer || this._closed) return;
    this._pruneTimer = setInterval(() => this._pruneClaims(), CLAIM_TTL_MS / 3);
  }

  _startRenewTimer() {
    if (this._renewTimer || this._closed) return;
    this._renewTimer = setInterval(() => {
      if (!this._localSelection.length) {
        this._stopRenewTimer();
        return;
      }
      // Skip renewals while the stream is down: the server released this
      // client's claims on disconnect and reseeds on reconnect, so queuing
      // renewal ops that cannot be sent would only grow the backlog. The
      // reconnect handler re-advertises the selection instead.
      if (!this._ready) return;
      this._enqueue([{ op: 'selection_claimed', element_ids: this._localSelection.slice() }]);
    }, CLAIM_RENEW_MS);
  }

  /**
   * Re-claim the current local selection after a reconnect. The server releases
   * a client's claims when its stream drops, so on reconnect other clients have
   * lost this user's selection markers — re-emit them to restore the markers.
   */
  _readvertiseSelection() {
    if (this._localSelection.length) {
      this._enqueue([{ op: 'selection_claimed', element_ids: this._localSelection.slice() }]);
    }
  }

  _stopRenewTimer() {
    if (this._renewTimer) {
      clearInterval(this._renewTimer);
      this._renewTimer = null;
    }
  }

  // ── Edit leases (task-annotation-exclusive-edit-leases) ────────────────────
  //
  // Deliberately a *separate* protocol from the selection claims above, not a
  // repurposing of them in place: collaborative UI still wants a "who has
  // this selected" marker even when nobody is editing, so getRemoteSelections
  // above stays untouched and purely cosmetic. Only these methods below ever
  // acquire, renew or release an edit lease — never a selection change.

  /**
   * Live edit leases held by *other* clients, as
   * ``element_id -> { clientId, color, displayName }`` — same shape as
   * ``getRemoteSelections()``, safe to render as a remote marker (or, more
   * usefully, to gate local editing: ``isRemoteLocked`` in
   * ``packages/ui-graph-canvas/src/utils/annotations.js`` reads exactly this).
   */
  getRemoteLeases() {
    const now = this._now();
    const out = {};
    for (const [eid, lease] of this._leases) {
      if (lease.expiresAt <= now || lease.clientId === this.clientId) continue;
      const member = this._roster.get(lease.clientId);
      if (!member) continue;
      out[eid] = {
        clientId: lease.clientId,
        color: member.color,
        displayName: member.display_name,
      };
    }
    return out;
  }

  /**
   * Acquire (or renew) an edit lease on `elementIds` — the one call every
   * real edit-start entry point makes before mutating: opening a text field,
   * beginning a geometry gesture, opening a property editor, or starting a
   * bulk mutation/undo. Bypasses the debounced op queue (unlike
   * `setLocalSelection`) and awaits the server's answer directly, because the
   * caller needs to know *before* proceeding whether it was refused — the
   * "explicit busy/conflict response" the design calls for, not a background
   * echo. Starts renewing every granted id every `LEASE_RENEW_MS` until
   * `endEditing` is called for it.
   *
   * Resolves `{granted, denied}`; `denied` maps a refused id to the display
   * name of whoever holds it (falling back to the raw client id if the
   * roster has not caught up yet), so the caller can show exactly who is in
   * the way. Fails *open* (grants locally without a round trip) when there is
   * no live connection yet or no `fetch` at all (e.g. under test) — nothing
   * server-side could hold a competing lease before the session even exists,
   * and the mutating op the caller sends next is still checked server-side
   * regardless (defense in depth — see `LeaseConflict` in
   * `backend/core/session_manager.py`).
   *
   * Records each id in `_editIntent` synchronously, before the round trip —
   * so a fast `endEditing` landing while this call is still in flight (a
   * quick Escape right after double-click, a fast drag, a menu opened and
   * closed within one round trip) is not silently lost: `_commitGranted`
   * checks `_editIntent` again once the round trip resolves, and releases
   * anything the caller no longer wants instead of committing a lease
   * nobody asked to keep — see `endEditing`.
   */
  async beginEditing(elementIds) {
    const ids = Array.from(
      new Set((elementIds || []).filter((id) => typeof id === 'string' && id))
    );
    if (!ids.length) return { granted: [], denied: {} };
    for (const id of ids) this._editIntent.add(id);
    if (!this._fetch || !this._ready) {
      this._commitGranted(ids);
      return { granted: ids, denied: {} };
    }
    let granted = ids;
    let denied = {};
    try {
      const resp = await this._postOps([{ op: 'edit_lease_acquired', element_ids: ids }]);
      if (resp && resp.ok) {
        const body = await resp.json().catch(() => null);
        const result = body?.applied?.[0];
        granted = Array.isArray(result?.element_ids) ? result.element_ids : [];
        const deniedByClientId = result?.denied || {};
        denied = {};
        for (const [eid, clientId] of Object.entries(deniedByClientId)) {
          const member = this._roster.get(clientId);
          denied[eid] = member?.display_name || clientId;
        }
      }
      // A non-ok response (network hiccup aside — see the catch below) falls
      // through with the optimistic `granted = ids` default: the same
      // fail-open reasoning as the no-connection branch above.
    } catch {
      /* fail open — see the docstring above */
    }
    this._commitGranted(granted);
    return { granted, denied };
  }

  /**
   * Commit a resolved acquisition: only for ids still in `_editIntent` (the
   * caller has not since called `endEditing` for them) does this add the
   * lease to local tracking and keep renewing it. An id the caller already
   * released while the acquisition was in flight is instead released again
   * right away — the earlier `endEditing` found nothing in `_activeEditIds`
   * yet and so had nothing to enqueue, and without this the server would be
   * left thinking this client holds a lease nobody wants, for the full 30s
   * TTL, wrongly refusing a genuine second editor in the meantime.
   */
  _commitGranted(granted) {
    const expiresAt = this._now() + LEASE_TTL_MS;
    const toReleaseAgain = [];
    for (const id of granted) {
      if (this._editIntent.has(id)) {
        this._leases.set(id, { clientId: this.clientId, expiresAt });
        this._activeEditIds.add(id);
      } else {
        toReleaseAgain.push(id);
      }
    }
    if (this._activeEditIds.size) this._startLeaseRenewTimer();
    if (toReleaseAgain.length) {
      this._enqueue([{ op: 'edit_lease_released', element_ids: toReleaseAgain }]);
    }
  }

  /**
   * Release an edit lease this client holds on `elementIds` — called when an
   * edit finishes or is cancelled (text blur/Escape/commit, geometry gesture
   * end, property editor close, bulk mutation/undo complete). Ids this client
   * is not actively editing are ignored, so it is safe to call with a
   * superset. Queued rather than awaited (unlike `beginEditing`): nothing
   * downstream needs to know the release landed, and the id is removed from
   * local tracking immediately either way.
   *
   * Always drops `elementIds` from `_editIntent` first, whether or not they
   * are in `_activeEditIds` yet — see `_commitGranted`: a matching
   * `beginEditing` still in flight for one of these ids reads that absence
   * when it resolves and releases the lease immediately instead of holding
   * it, rather than this call finding nothing yet to do and the release
   * being lost.
   */
  endEditing(elementIds) {
    const requested = elementIds || [];
    for (const id of requested) this._editIntent.delete(id);
    const ids = requested.filter((id) => this._activeEditIds.has(id));
    if (!ids.length) return;
    for (const id of ids) this._activeEditIds.delete(id);
    if (!this._activeEditIds.size) this._stopLeaseRenewTimer();
    this._enqueue([{ op: 'edit_lease_released', element_ids: ids }]);
  }

  _emitLeases() {
    if (this.handlers.onLeases) this.handlers.onLeases(this.getRemoteLeases());
  }

  _seedLeases(leases) {
    const now = this._now();
    this._leases = new Map();
    for (const [eid, clientId] of Object.entries(leases || {})) {
      this._leases.set(eid, { clientId, expiresAt: now + LEASE_TTL_MS });
    }
    this._emitLeases();
  }

  _applyLeaseOp(clientId, op) {
    const ids = Array.isArray(op.element_ids) ? op.element_ids : [];
    if (!ids.length) return;
    if (op.op === 'edit_lease_acquired') {
      const expiresAt = this._now() + LEASE_TTL_MS;
      for (const eid of ids) this._leases.set(eid, { clientId, expiresAt });
    } else {
      for (const eid of ids) {
        const held = this._leases.get(eid);
        if (held && held.clientId === clientId) this._leases.delete(eid);
      }
    }
    this._emitLeases();
  }

  _pruneLeases() {
    const now = this._now();
    let changed = false;
    for (const [eid, lease] of this._leases) {
      if (lease.expiresAt <= now) {
        this._leases.delete(eid);
        changed = true;
      }
    }
    if (changed) this._emitLeases();
  }

  _startLeasePruneTimer() {
    if (this._leasePruneTimer || this._closed) return;
    this._leasePruneTimer = setInterval(() => this._pruneLeases(), LEASE_TTL_MS / 3);
  }

  _startLeaseRenewTimer() {
    if (this._leaseRenewTimer || this._closed) return;
    this._leaseRenewTimer = setInterval(() => {
      if (!this._activeEditIds.size) {
        this._stopLeaseRenewTimer();
        return;
      }
      // Skip renewals while the stream is down — same reasoning as the
      // selection claim renew timer above: the server released this
      // client's leases on disconnect, and _readvertiseLeases re-acquires
      // them on reconnect instead.
      if (!this._ready) return;
      this.beginEditing(Array.from(this._activeEditIds));
    }, LEASE_RENEW_MS);
  }

  _stopLeaseRenewTimer() {
    if (this._leaseRenewTimer) {
      clearInterval(this._leaseRenewTimer);
      this._leaseRenewTimer = null;
    }
  }

  /**
   * Re-acquire this client's actively-held edit leases after a reconnect —
   * the server released them on disconnect (same reasoning as
   * `_readvertiseSelection`). A lease lost to someone else in the gap is a
   * real, correctly-reported conflict here, not a bug: the caller's next
   * renewal (or its own mutation) surfaces it the normal way.
   */
  _readvertiseLeases() {
    if (this._activeEditIds.size) {
      this.beginEditing(Array.from(this._activeEditIds));
    }
  }

  /** Open the SSE stream. Idempotent. */
  connect() {
    if (this._source || this._closed || !this._EventSource) return;
    this._startPruneTimer();
    this._startLeasePruneTimer();
    const params = new URLSearchParams({ client_id: this.clientId });
    if (this.displayName) params.set('name', this.displayName);
    if (this._appliedSeq > 0) params.set('since_seq', String(this._appliedSeq));
    const url = `${this.streamUrl}?${params.toString()}`;
    const source = new this._EventSource(url);
    source.onmessage = (e) => {
      if (!e || !e.data) return;
      let data;
      try {
        data = JSON.parse(e.data);
      } catch {
        return;
      }
      this._receive(data);
    };
    source.onerror = () => {
      this._ready = false;
      if (source.readyState === 2) {
        // The connection was never opened (e.g. a 429 handshake rejection): the
        // browser closes the EventSource permanently (readyState CLOSED) and will
        // not auto-reconnect. Tear it down and schedule a backoff reconnect.
        try {
          source.close();
        } catch {
          /* ignore */
        }
        this._source = null;
        if (!this._hadSnapshot) this._probeStreamRefusal(url);
        this._scheduleReconnect();
      }
      // readyState 0 (CONNECTING) means a drop of an already-open stream; the
      // browser is already retrying, so native reconnect will recover — no action.
    };
    this._source = source;
  }

  // An EventSource does not say why it never opened. The stream creates a
  // session it does not hold, so the server's own 404 there means the id is
  // retired (a deleted staged session's, §5.3) and nothing will ever save in
  // it: ask once, by status and body (a proxy's 404 is not that), and tell
  // the host. Anything else keeps reconnecting.
  async _probeStreamRefusal(url) {
    if (this._refusalProbed || !this._fetch || !this.handlers.onStreamRefused) return;
    this._refusalProbed = true;
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    this._probeController = controller;
    let refused = false;
    try {
      const resp = await this._fetch(url, {
        headers: { Accept: 'text/event-stream' },
        signal: controller?.signal,
      });
      if (resp?.status === 404) {
        const body = await resp.json().catch(() => null);
        refused = body?.detail === 'session not found';
      }
    } catch {
      return;
    } finally {
      controller?.abort();
      this._probeController = null;
    }
    if (refused && !this._closed && !this._hadSnapshot) {
      this.handlers.onStreamRefused(404);
    }
  }

  _resolveReadyWaiters() {
    if (!this._readyWaiters.length) return;
    const waiters = this._readyWaiters;
    this._readyWaiters = [];
    waiters.forEach((resolve) => resolve());
  }

  /**
   * Resolve once the stream has delivered its first event and the session is
   * confirmed to exist server-side — the same fact `_flush()` gates queued ops
   * on. A caller that posts directly instead of going through the op queue
   * (image ingest — see App.jsx's handleImageIngest) must wait on this too, or
   * it can race the session's own lazy materialisation (D13/D14: a session is
   * never created server-side until its first real write) and 404 on a brand
   * new session's very first action.
   * @returns {Promise<void>}
   */
  whenReady() {
    if (this._ready) return Promise.resolve();
    return new Promise((resolve) => this._readyWaiters.push(resolve));
  }

  /**
   * Set the synced baseline without emitting ops (after a load or remote apply).
   * Pass `seq` when `state` came from the initial session load, so the first
   * stream snapshot can tell whether the load was already stale.
   */
  setBaseline(state, { seq } = {}) {
    this._baseline = normalizeMirror(state);
    // Only a `{}` seeded at a seq is a placeholder awaiting its snapshot; an
    // empty state without one is a load that found no session server-side.
    this._baselineWritten = Object.keys(state || {}).length > 0 || typeof seq !== 'number';
    if (typeof seq === 'number') {
      this._loadedSeq = seq;
      this._membershipVersion = seq;
    }
    // A wholesale reset (initial load, or resyncFromServer after a
    // reconnect) makes any pending "skip the next echo-fold" markers moot —
    // the fresh baseline already reflects server truth for every annotation,
    // this one included.
    this._locallyFoldedAnnotationIds.clear();
  }

  /**
   * Hold autosave while a broadcast is drawn; returns the release. Until then
   * the canvas shows part of the server's layout, and a diff would send the
   * rest back as this user's change. A snapshot skipped meanwhile is asked
   * for again once the last hold is released.
   */
  holdLayoutSave() {
    this._renderHolds += 1;
    this._renderHoldGeneration += 1;
    let released = false;
    return () => {
      if (released) return;
      released = true;
      this._renderHolds -= 1;
      if (this._renderHolds > 0 || !this._savePendingRelease) return;
      this._savePendingRelease = false;
      if (!this._closed) this.handlers.onHeldSaveReleased?.();
    };
  }

  /** Hold snapshots and resync while an asynchronous local edit is being applied. */
  holdLocalEdit() {
    this._localEditHolds += 1;
    const releaseSave = this.holdLayoutSave();
    let released = false;
    return () => {
      if (released) return;
      released = true;
      this._localEditHolds -= 1;
      releaseSave();
      if (!this._localEditHolds) this._localEditWaiters.splice(0).forEach((resolve) => resolve());
    };
  }

  waitForLocalEdits() {
    if (!this._localEditHolds) return Promise.resolve();
    return new Promise((resolve) => this._localEditWaiters.push(resolve));
  }

  hasLocalEdits() {
    return this._localEditHolds > 0;
  }

  /** Nodes this browser's user moved: their positions are saved even unplaced. */
  noteUserMoved(nodeIds) {
    for (const id of nodeIds || []) this._userMoved.add(id);
  }

  /**
   * Fold one op into the baseline directly, the same way the SSE `onmessage`
   * handler folds a remote op before dispatching it (see `_handleEvent`'s
   * 'op' case) — for a caller that applied an op to the canvas *without* it
   * having come over that stream (image ingest: the REST response is applied
   * immediately, ahead of this browser's own confirming echo — see App.jsx's
   * handleImageIngest, which only calls this when its own delivery won the
   * render race against that echo). Skipping this would leave the baseline
   * stale until the echo arrives, so the next `syncState()` diff (e.g. the
   * user repositioning the just-created annotation before the echo lands)
   * would see it as absent from the baseline and re-emit a redundant
   * `annotation_created` for something the server already has.
   *
   * Marks the op's annotation id so `_handleEvent`'s own fold (below) skips
   * re-folding it when the echo arrives afterwards — the echo carries this
   * same creation-time content, and re-folding it over a baseline this call
   * already advanced would revert any edit made in the meantime.
   *
   * That marker is only ever consumed by an echo that reaches
   * `_handleEvent`'s fold-skip check — which an ordinary, this-client-
   * attributed op's echo never does, since the "echo of our own op" check
   * just above it returns first (image ingest's op is the one documented
   * exception: it is broadcast under a shared, non-personal client id
   * specifically so this client's own echo does *not* get filtered there —
   * see `_HUMAN_IMAGE_INGEST_CLIENT_ID` in rest_api.py). For any op that
   * *will* flush under this client's own id (queued ops enqueued the normal
   * way, including a reconnect resync's recovered-ops replay — task
   * fbd32fc9), calling this method would set a marker nothing will ever
   * consume: it would sit until the next `setBaseline()` clears the whole
   * set, and in the meantime could wrongly swallow a *different*
   * collaborator's genuine edit to the same annotation id (their echo's
   * `foldedId` would match the stale marker and skip folding their content).
   * Use `foldOpIntoBaseline` for that case instead.
   */
  foldLocalOp(op) {
    const id = op?.annotation?.id;
    if (id) this._locallyFoldedAnnotationIds.add(id);
    this.foldOpIntoBaseline(op);
  }

  /**
   * Fold one op into the baseline only — no annotation-echo marker. Use this
   * for an op that will flush (or already flushed) under this client's own
   * id, so its eventual echo is always filtered by the "echo of our own op"
   * check in `_handleEvent` before it could ever reach — let alone need —
   * `foldLocalOp`'s dedup marker (see that method's docstring for why
   * setting one in that case is actively harmful, not just unnecessary).
   * A membership op is not folded: membership follows its broadcast.
   */
  foldOpIntoBaseline(op) {
    if (MEMBERSHIP_OPS.has(op?.op)) return;
    this._baseline = applyOpToMirror(this._baseline, op);
  }

  /**
   * Diff a full host-state snapshot against the baseline and enqueue the
   * resulting ops. The baseline advances optimistically; transient POST
   * failures are retried so it never claims un-delivered state.
   *
   * Annotation `version`/`field_versions` are predicted for this send rather
   * than taken verbatim from `state` — see `predictAnnotationVersionsForSend`
   * for why: `state` is the live canvas snapshot, whose copy of those two
   * fields only catches up asynchronously after this op's ack round-trips
   * back (`onLocalAnnotationsApplied`), so a second rapid edit computed
   * before that would otherwise read the same stale, pre-send version.
   *
   * The snapshot's `node_refs` is not membership: the baseline keeps the
   * server's, and the positions of members the canvas has not drawn yet, so
   * a node still being read is placed where the server has it.
   */
  syncState(state) {
    // A broadcast still being drawn: the canvas is between two layouts, and
    // what the user changed meanwhile is diffed by the snapshot taken when
    // the hold is released.
    if (this._renderHolds > 0) {
      this._savePendingRelease = true;
      return;
    }
    const next = normalizeMirror(state);
    // A position the canvas computed for a member the server has none for is
    // this browser's rendering, not its user's change: it is kept, not sent.
    const computed = {};
    const members = new Set(this._baseline.node_refs);
    for (const id of next.node_refs) {
      const unplaced = members.has(id) && !this._baseline.positions[id];
      if (unplaced && next.positions[id] && !this._userMoved.has(id)) {
        computed[id] = next.positions[id];
      }
    }
    this._userMoved.clear();
    this._baseline = {
      ...this._baseline,
      positions: { ...this._baseline.positions, ...computed },
    };
    const ops = computeOps(this._baseline, next);
    const sent = predictAnnotationVersionsForSend(this._baseline, next, ops);
    sent.shape_overrides = this._baseline.shape_overrides;
    sent.type_shapes = this._baseline.type_shapes;
    sent.shape_revisions = this._baseline.shape_revisions;
    sent.node_refs = this._baseline.node_refs;
    sent.positions = { ...this._baseline.positions, ...sent.positions };
    this._baseline = sent;
    if (ops.length) this._enqueue(ops);
  }

  /**
   * Fold the attribution of a broadcast op the stream delivered in seq order
   * but whose content is not applied (own echo, version-stale op), and hand
   * it to the host's canvas via `onAnnotationAttribution`.
   */
  _applyStreamAttribution(op) {
    const attribution = attributionOf(op);
    if (!attribution) return;
    this._baseline = {
      ...this._baseline,
      annotations: this._baseline.annotations.map((a) =>
        a.id === attribution.id ? withAttribution(a, attribution) : a
      ),
    };
    this.handlers.onAnnotationAttribution?.(attribution);
  }

  /**
   * A replace the server found unchanged is not broadcast; its ack says the
   * session already holds those nodes, so the host is handed a replace naming
   * the membership now held, and a dropped op's sent nodes are let go.
   */
  _settleSentMembership(batch, applied) {
    const replaced = (applied || [])
      .filter((entry) => entry?.op === 'nodes_replaced')
      .map((entry) => [...new Set(entry.node_ids || [])].sort().join('\n'));
    for (const op of batch) {
      if (op.op !== 'nodes_replaced') continue;
      const at = replaced.indexOf([...op.node_ids].sort().join('\n'));
      if (at >= 0) {
        replaced.splice(at, 1);
      } else if (applied) {
        // The membership as now broadcast, not as sent: a remote add
        // sequenced after it may already have arrived.
        this.takeSentNodes(op.node_ids.filter((id) => !this.isMember(id)));
        const held = [...this._baseline.node_refs];
        this.handlers.onRemoteOps?.([{ op: 'nodes_replaced', node_ids: held }], {
          sessionId: this.sessionId,
        });
      }
    }
    if (!applied) {
      for (const op of batch) {
        if (MEMBERSHIP_OPS.has(op.op)) this.takeSentNodes(op.node_ids);
      }
    }
  }

  /**
   * Send this browser's own membership change — `nodes_added`,
   * `nodes_removed` or `nodes_replaced` (the whole view; `[]` clears it) —
   * as one explicit op. Neither the baseline nor the canvas changes until the
   * server broadcasts it back; `nodes` (with `edges`) is what that broadcast
   * then draws instead of reading, and `onDrawn` runs once it has. A replace
   * may carry the loaded `view` (`positions`, `hidden_node_ids`,
   * `annotations`), and an add the positions its nodes were drawn at: the
   * server applies them in the same op, placing every node left without one.
   */
  sendMembership(op, nodeIds, { nodes = [], edges = [], onDrawn = null, view = null } = {}) {
    if (!MEMBERSHIP_OPS.has(op)) return;
    const ids = [...new Set((nodeIds || []).filter((id) => typeof id === 'string' && id))];
    if (!ids.length && op !== 'nodes_replaced') return;
    const sent = { edges, onDrawn };
    const named = new Set(op === 'nodes_removed' ? [] : ids);
    const carried = nodes.filter((node) => named.has(node?.id));
    carried.forEach((node) => this._sentNodes.set(node.id, { node, sent }));
    let carriedView = {};
    if (op === 'nodes_replaced' && view) carriedView = view;
    if (op === 'nodes_added') {
      const positions = {};
      for (const node of carried) {
        const pos = node._savedPosition || node.position;
        if (pos && typeof pos.x === 'number' && typeof pos.y === 'number') positions[node.id] = pos;
      }
      carriedView = { positions }; // the server places the nodes it lacks
    }
    this._enqueue([{ op, node_ids: ids, ...carriedView }]);
    if (!carried.length) onDrawn?.(); // nothing for a broadcast to draw
  }

  /**
   * Broadcast a live edge creation to the other connected clients. Edges live
   * in the graph itself, not in the synced mirror, so `computeOps` never derives
   * an edge op from a state snapshot: a fresh client recovers edges by hydrating
   * its nodes (`getNodeDetails` returns incident edges), but a peer whose node
   * set did not change — the case of drawing an edge between two nodes both
   * already present — is never prompted to re-hydrate and so never renders it.
   * This explicit op closes that gap; the server fans it out and remote hosts
   * add the edge directly. No-op for an empty or id-less edge list.
   */
  sendEdgesAdded(edges) {
    const list = (edges || []).filter((e) => e && e.id);
    if (list.length) this._enqueue([{ op: 'edges_added', edges: list }]);
  }

  /**
   * Broadcast a live edge deletion to the other connected clients. Symmetric to
   * `sendEdgesAdded`: edges live in the graph, not the synced mirror, so a peer
   * whose node set did not change is never prompted to re-hydrate and keeps
   * rendering the stale edge. This explicit op closes that gap; the server fans
   * it out and remote hosts remove the edge directly. No-op for an empty list.
   */
  sendEdgesRemoved(edgeIds) {
    const list = (edgeIds || []).filter((id) => typeof id === 'string' && id);
    if (list.length) this._enqueue([{ op: 'edges_removed', edge_ids: list }]);
  }

  /**
   * Broadcast a live edge update (e.g. a changed relationship type) to the other
   * connected clients. Symmetric to `sendEdgesAdded`: the new attributes live in
   * the graph, so a peer whose node set did not change never re-hydrates and
   * keeps showing the stale edge. This explicit op closes that gap; the server
   * fans it out and remote hosts apply the change in place. No-op for an empty
   * or id-less edge list.
   */
  sendEdgesUpdated(edges) {
    const list = (edges || []).filter((e) => e && e.id);
    if (list.length) this._enqueue([{ op: 'edges_updated', edges: list }]);
  }

  /**
   * Queue already-formed session ops from a renderer that has no full canvas
   * snapshot to diff. Intended for small, generic protocol ops such as a single
   * `node_moved`; callers that own a complete mirror should keep using
   * `syncState`.
   */
  sendOps(ops) {
    const list = (ops || []).filter((op) => op && typeof op.op === 'string');
    if (list.length) this._enqueue(list);
  }

  _enqueue(ops) {
    for (const op of ops) this._queue.push(op);
    this._scheduleFlush();
  }

  /**
   * Force an immediate flush attempt, bypassing the debounce and the `_ready`
   * gate. Used before the client is torn down on session switch so last-moment
   * ops still leave even if the stream never delivered a snapshot (e.g. the
   * user switches away before the session confirms): the POST is initiated
   * synchronously (its `fetch` survives a following `close()`, which only
   * tears down the EventSource, not the in-flight request).
   *
   * In `_forceSingle` recovery mode the regular flush sends one op per call and
   * relies on later flushes for the rest — but teardown gives no later flush, and
   * a following `close()` would drop the remainder. Drain the whole queue here as
   * sequential single-op batches instead (the loop holds its own copy of the
   * queue, so `close()` cannot clear it): a poisoned op still fails alone while
   * the valid ops behind it get their best-effort send. `base_seq` is
   * informational server-side, so responses need no per-op handling. Draining is
   * safe even while a debounced single-op `_flush` is in flight — that op was
   * already spliced out of the queue, and on failure it re-concats into a queue
   * that is inert once `close()` has run (every timer is `_closed`-guarded).
   * @returns {Promise<void>}
   */
  flush() {
    if (this._forceSingle && this._queue.length > 0 && this._fetch) {
      const pending = this._queue.splice(0);
      return (async () => {
        for (const op of pending) {
          const batch = [op];
          try {
            // Bounded like every other ops POST (_postOps) so a hung request on
            // teardown cannot stall this drain loop indefinitely.
            this._inFlightOps = this._inFlightOps.concat(batch);
            await this._postOps(batch);
          } catch {
            /* best-effort teardown flush */
          } finally {
            this._removeInFlight(batch);
          }
        }
      })();
    }
    return this._flush({ bypassReady: true });
  }

  _scheduleFlush() {
    // While a retry is pending it owns the next send: a debounced flush ahead of
    // it would re-hit a server that just failed (429/5xx/timeout) every
    // flushIntervalMs and turn the backoff into a no-op. Ops enqueued meanwhile
    // ride the retry.
    if (this._flushTimer || this._retryTimer || this._closed) return;
    this._flushTimer = setTimeout(() => {
      this._flushTimer = null;
      this._flush();
    }, this.flushIntervalMs);
  }

  _flushSoon() {
    if (this._queue.length) this._scheduleFlush();
  }

  /**
   * Take the next batch to send from the front of the queue. In `_forceSingle`
   * recovery mode, one op at a time (unchanged). Otherwise, chunk proactively
   * against the server's per-batch op-count and byte caps (§3.9, R9): sending
   * everything in one request and only reacting to a `413`/one-at-a-time
   * fallback after the fact wastes a round-trip on an oversized queue (a bulk
   * layout_applied plus a burst of annotation edits, say) and needlessly
   * degrades to single-op sends for the whole backlog.
   */
  _takeBatch() {
    if (this._forceSingle) return this._queue.splice(0, 1);
    const limit = Math.min(this._queue.length, MAX_OPS_PER_BATCH);
    const batch = [];
    let bytes = 0;
    for (let i = 0; i < limit; i++) {
      const opBytes = JSON.stringify(this._queue[i]).length;
      if (batch.length > 0 && bytes + opBytes > MAX_BATCH_BYTES) break;
      batch.push(this._queue[i]);
      bytes += opBytes;
    }
    // A single op over the byte cap still gets attempted alone (the server
    // will 413 it, and the existing terminal-rejection path drops it via
    // onDropped) rather than silently stalling the queue forever.
    if (batch.length === 0 && this._queue.length > 0) batch.push(this._queue[0]);
    this._queue.splice(0, batch.length);
    return batch;
  }

  /**
   * POST one op batch, bounded by `_requestTimeoutMs`. Resolves with the fetch
   * `Response`; rejects on a network error, an abort, or the timeout. The
   * timeout is enforced with a `Promise.race`-style guard rather than relying on
   * the request honouring `AbortController` (so a hung request — or a fake fetch
   * that ignores the signal — can never leave the flush loop awaiting forever;
   * that is the wedge this method exists to prevent). The abort is best-effort
   * on top, to actually cancel a real in-flight request when the runtime
   * supports it.
   */
  _postOps(batch) {
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const options = {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
      body: JSON.stringify({
        client_id: this.clientId,
        base_seq: this._seq,
        appearance_version: 1,
        ops: batch.map((op) => {
          const clean = { ...op };
          delete clean.created_by;
          delete clean.updated_by;
          const strip = (ann) => {
            const copy = { ...ann };
            delete copy.created_by;
            delete copy.updated_by;
            return copy;
          };
          if (clean.annotation) clean.annotation = strip(clean.annotation);
          if (Array.isArray(clean.annotations)) clean.annotations = clean.annotations.map(strip);
          return clean;
        }),
      }),
    };
    if (controller) options.signal = controller.signal;
    const request = this._fetch(this.opsUrl, options);
    if (!(this._requestTimeoutMs > 0)) return request;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        if (controller) {
          try {
            controller.abort();
          } catch {
            /* ignore */
          }
        }
        reject(new Error('ops request timed out'));
      }, this._requestTimeoutMs);
      Promise.resolve(request).then(
        (resp) => {
          clearTimeout(timer);
          resolve(resp);
        },
        (err) => {
          clearTimeout(timer);
          reject(err);
        }
      );
    });
  }

  _flush(options = {}) {
    if (this._activeFlush) return this._activeFlush;
    if (!this._queue.length) return Promise.resolve(true);
    const pending = this._flushBatch(options);
    this._activeFlush = pending;
    pending.finally(() => {
      if (this._activeFlush === pending) this._activeFlush = null;
    });
    return pending;
  }

  // History must follow acknowledged writes and stream delivery, otherwise an
  // immediate undo can target an older action or a stale canvas can resend it.
  async waitForRevision(revision) {
    const deadline = Date.now() + 10000;
    while (!this._ready || this._appliedSeq < revision) {
      if (this._closed || Date.now() >= deadline) throw new Error('Session sync unavailable');
      await new Promise((resolve) => setTimeout(resolve, 25));
    }
  }

  async flushPending() {
    await this.waitForRevision(this._seq);
    if (this._activeFlush && !(await this._activeFlush)) {
      throw new Error('Session changes are not confirmed');
    }
    while (this._queue.length) {
      if (!(await this._flush())) throw new Error('Session changes are not confirmed');
    }
    await this.waitForRevision(this._seq);
  }

  async _flushBatch({ bypassReady = false } = {}) {
    if (this._flushing || this._closed) return;
    if ((!this._ready && !bypassReady) || !this._queue.length || !this._fetch) return;
    this._flushing = true;
    // `batch` is taken inside the try so that a throw here (e.g. JSON.stringify
    // choking on a malformed op) still runs the finally that clears `_flushing`
    // — otherwise the outbound channel would wedge exactly as a hung request
    // would. After a rejected multi-op batch, resend one op at a time so a
    // single bad op can't take valid ops down with it (the server applies a
    // batch all-or-nothing). Otherwise chunk the queue against the server's caps.
    let batch = null;
    try {
      batch = this._takeBatch();
      // Tracked from the moment it leaves _queue until this POST settles (see
      // getPendingOps' docstring) — a connection can drop while this exact
      // request is in flight.
      this._inFlightOps = this._inFlightOps.concat(batch);
      const resp = await this._postOps(batch);
      if (resp && resp.ok) {
        const body = await resp.json().catch(() => ({}));
        if (typeof body.seq === 'number') this._seq = body.seq;
        // A successful annotation_created/annotation_updated bumps `version`/
        // `field_versions` server-side (dec-annotation-field-patches-and-
        // conflicts) — the acked `body.applied` entry carries the full
        // merged annotation with the new value, not just the patch this
        // client sent. Fold it into the baseline the same way a remote op's
        // echo would (no dedup marker needed — this is this client's own op,
        // so its SSE echo is already filtered by the "echo of our own op"
        // check in _handleEvent and will never reach here a second time).
        // Without this, this client's OWN next edit to the same annotation
        // would still read the pre-write version out of the baseline and
        // send it back as `base_version`, which the server would then judge
        // stale against the bump this very write just made — a spurious
        // field_conflict against no one but itself.
        //
        // foldAckedAnnotationOp, not the plain foldOpIntoBaseline (round 2
        // follow-up, same decision): this ack is only authoritative as of
        // the op it is acking, and a *later*, still-unacked local edit to
        // this same annotation may already have predicted the baseline
        // further ahead (predictAnnotationVersionsForSend, called from
        // syncState for every local edit, including ones enqueued while this
        // request was in flight). A blind overwrite here would revert that
        // already-baked, already-sent prediction — reintroducing the very
        // self-conflict race this mechanism exists to close, the next time
        // that later op's own ack round-trips.
        for (const entry of body.applied || []) {
          if (entry?.op !== 'node_shape_set' && entry?.op !== 'type_shape_set') continue;
          const original = batch.find(
            (op) => op.op === entry.op && op.operation_id && op.operation_id === entry.operation_id
          );
          if (original && entry.revisions) this._appearanceReceipts.set(original, entry);
          const seq = typeof entry.seq === 'number' ? entry.seq : body.seq;
          // A reconnect can skip the echo while the POST is still in flight.
          // Settle the host's pending write without folding an old value over
          // the newer stream or reconnect state. An already-seen echo makes
          // this notification harmless: the host matches the operation id.
          if (typeof seq !== 'number') this._foldOwnAppearance(entry);
          else if (seq > this._appliedSeq) this._appearanceAcks.push({ seq, entry });
          else if (
            (!original || !this._appearanceEchoes.has(original)) &&
            this._deferRemoteOps &&
            this.handlers.onRemoteOps
          ) {
            this.handlers.onRemoteOps([entry], {
              ownAppearance: true,
              clientId: this.clientId,
              sessionId: this.sessionId,
              applyBaseline: () => false,
            });
          }
        }
        // A resend whose first response was lost is refused as a duplicate
        // receipt and comes back without an applied entry; if a reconnect also
        // skipped its echo, nothing else would settle the host's pending write.
        // The write already landed, and the resync carried its state.
        for (const op of batch) {
          if (
            (op.op === 'node_shape_set' || op.op === 'type_shape_set') &&
            op.operation_id &&
            !this._appearanceEchoes.has(op) &&
            !(body.applied || []).some((entry) => entry?.operation_id === op.operation_id) &&
            this._deferRemoteOps &&
            this.handlers.onRemoteOps
          ) {
            this.handlers.onRemoteOps([op], {
              ownAppearance: true,
              clientId: this.clientId,
              sessionId: this.sessionId,
              applyBaseline: () => false,
            });
          }
        }
        const appliedAnnotations = [];
        for (const entry of body.applied || []) {
          if (
            (entry?.op === 'annotation_created' || entry?.op === 'annotation_updated') &&
            entry.annotation?.id
          ) {
            // Attribution comes only from the broadcast stream, never an ack.
            const { created_by, updated_by } =
              this._baseline.annotations.find((a) => a.id === entry.annotation.id) || {};
            const result = {
              ...entry,
              annotation: withAttribution(entry.annotation, { created_by, updated_by }),
            };
            this._baseline = foldAckedAnnotationOp(this._baseline, result);
            appliedAnnotations.push(result);
          }
        }
        // Also hand these to the host so the *live canvas* node — not just
        // this internal baseline — picks up the fresh version: syncState()
        // rebuilds its next baseline wholesale from the canvas snapshot on
        // every call (see its own docstring), so a version corrected only
        // here would be overwritten by the canvas's still-stale value on
        // the very next snapshot. onRemoteOps already knows how to turn an
        // annotation_created/updated op into a canvas node update
        // (App.jsx's applyRemoteOp) — this reuses that exact path rather
        // than adding a second one, the same way handleImageIngest already
        // reuses it for its own direct-apply case.
        this._settleSentMembership(batch, body.applied || []);
        if (appliedAnnotations.length && this.handlers.onLocalAnnotationsApplied) {
          this.handlers.onLocalAnnotationsApplied(appliedAnnotations);
        }
        if (this._forceSingle && this._queue.length === 0) this._forceSingle = false;
        return true;
      } else if (
        resp &&
        (resp.status === 400 ||
          resp.status === 413 ||
          resp.status === 404 ||
          resp.status === 410 ||
          resp.status === 409)
      ) {
        // Terminal rejection (malformed / too large / session gone / lease
        // conflict). Retrying never succeeds — including 409/LeaseConflict
        // (task-annotation-exclusive-edit-leases): unlike a 5xx, the batch
        // isn't wrong because of a transient server hiccup, it lost the race
        // for an exclusive edit lease another client actually holds, and
        // resending the same frozen op content once that lease clears would
        // silently overwrite whatever real edit the lease-holder made in the
        // interim — the exact data-loss path this lease mechanism exists to
        // prevent. Drop it here the same as a permanently-invalid op; the
        // caller (onDropped, keyed by resp.status) is responsible for telling
        // the user their change didn't apply and, if it wants to retry at
        // all, doing so with fresh current-state content rather than this
        // stale queued op. If this was a multi-op batch, requeue and switch to
        // one-at-a-time so only the offending op is ultimately dropped; a lone
        // rejected op is dropped outright (its effect stays in the baseline, but
        // it is genuinely un-persistable — e.g. a hard annotation-limit hit, or
        // an annotation another client is actively editing).
        if (batch.length > 1) {
          this._queue = batch.concat(this._queue);
          this._forceSingle = true;
        } else {
          // Remove from _inFlightOps *before* the handler runs, not only in
          // this call's `finally` below (review round 9): App.jsx's onDropped
          // handler calls resyncFromServer synchronously, and that reads
          // getPendingOps() before this function ever yields back to it — a
          // read racing ahead of the `finally` would still see this
          // terminally-rejected op as "pending" and resurrect it onto the
          // canvas via the very resync meant to converge away from it. The
          // `finally`'s own filter is then a harmless no-op for a batch
          // already removed.
          this._removeInFlight(batch);
          this._settleSentMembership(batch, null);
          // Parsed only to let onDropped tell apart the two distinct 409
          // causes (task-smallfix-whole-annotation-clobber-on-concurrent-
          // different-field-edit): a live edit lease (LeaseConflict) vs. a
          // genuine field-version race (AnnotationFieldConflict) read very
          // differently to a user — "someone else is editing this" is wrong
          // when no one held a lease at all. Best-effort: a body that fails
          // to parse (or isn't JSON) still drops the op exactly as before,
          // just without the extra detail.
          const body = typeof resp.json === 'function' ? await resp.json().catch(() => null) : null;
          // A shape_revision_conflict's revision is not folded here: baseline
          // changes follow stream seq order, so the resync onDropped starts
          // incorporates it (docs/design/NODE_SHAPES.md § Remote appearance ordering).
          if (this.handlers.onDropped) this.handlers.onDropped(batch, resp.status, body);
          if (this._forceSingle && this._queue.length === 0) this._forceSingle = false;
        }
      } else {
        // 429 / 5xx / unknown: requeue and back off.
        this._queue = batch.concat(this._queue);
        this._scheduleRetry();
      }
    } catch {
      // Network error, abort, or the request timeout: requeue and back off so a
      // transient stall (or a hung connection the timeout just cancelled) is
      // retried instead of permanently wedging op delivery. This is the same
      // at-least-once retry the network-error path always did; resends converge
      // (set ops/moves are idempotent, annotation_created upserts by id — R3).
      if (batch && batch.length) this._queue = batch.concat(this._queue);
      this._scheduleRetry();
    } finally {
      // Whatever happened to this batch — delivered, terminally dropped
      // (already removed above, ahead of the onDropped handler — a no-op
      // here), or requeued into _queue — it is no longer in flight.
      this._removeInFlight(batch);
      this._flushing = false;
      this._flushSoon();
    }
  }

  /**
   * Remove exactly the ops in `batch` from `_inFlightOps` — by reference, not
   * content, so an unrelated op with identical fields already re-added to
   * `_queue` (a retry, or a later user edit with the same shape) is never
   * mistaken for this one. Safe to call more than once for the same batch.
   */
  _removeInFlight(batch) {
    if (!batch || !batch.length) return;
    const settled = new Set(batch);
    this._inFlightOps = this._inFlightOps.filter((op) => !settled.has(op));
  }

  /**
   * Fold this client's own acknowledged appearance write into the baseline,
   * through the same deferred canvas queue as remote operations so it keeps
   * its place among them. Baseline only: the edit is already on the canvas.
   */
  _foldOwnAppearance(entry) {
    const meta = { ownAppearance: true, clientId: this.clientId, sessionId: this.sessionId };
    const applyBaseline = () => {
      const current = currentAppearanceOp(this._baseline, entry);
      if (current) this._baseline = applyOpToMirror(this._baseline, current);
      meta.currentAppearance = current;
      return false;
    };
    if (this._deferRemoteOps && this.handlers.onRemoteOps) {
      meta.applyBaseline = applyBaseline;
      this.handlers.onRemoteOps([entry], meta);
    } else {
      applyBaseline();
    }
  }

  /**
   * Appearance baseline changes are folded in server seq order, at the stream
   * position of the event that made them (docs/design/NODE_SHAPES.md, "Remote
   * appearance ordering"). The stream is that order; a POST acknowledgment can
   * arrive before or after neighbouring stream events, so it is held until the
   * stream reaches its seq and released there, ahead of the event at `seq`.
   * Returns true when an acknowledgment for exactly `seq` was released, i.e.
   * the stream event at `seq` is its echo and needs no second fold.
   */
  _releaseAppearanceAcks(seq) {
    if (!this._appearanceAcks.length) return false;
    const due = this._appearanceAcks.filter((ack) => ack.seq <= seq);
    if (!due.length) return false;
    this._appearanceAcks = this._appearanceAcks.filter((ack) => ack.seq > seq);
    due.sort((a, b) => a.seq - b.seq);
    for (const ack of due) this._foldOwnAppearance(ack.entry);
    return due.some((ack) => ack.seq === seq);
  }

  _scheduleRetry() {
    if (this._closed) return;
    // A flush debounced while this request was in flight would otherwise fire
    // before the backoff.
    if (this._flushTimer) {
      clearTimeout(this._flushTimer);
      this._flushTimer = null;
    }
    if (this._retryTimer) return;
    this._retryTimer = setTimeout(
      () => {
        this._retryTimer = null;
        this._flush();
      },
      Math.max(500, this.flushIntervalMs * 4)
    );
  }

  _scheduleReconnect() {
    if (this._reconnectTimer || this._closed) return;
    this._reconnectTimer = setTimeout(
      () => {
        this._reconnectTimer = null;
        this.connect();
      },
      Math.max(2000, this.flushIntervalMs * 8)
    );
  }

  _receive(data) {
    if (data) this._eventBacklog.push(data);
    while (!this._libraryWait && !this._closed && this._eventBacklog.length) {
      const event = this._eventBacklog.shift();
      const revision = libraryRevisionOf(event);
      const pending =
        revision !== undefined ? this.handlers.onLibraryRevision?.(revision, this.sessionId) : null;
      if (typeof pending?.then === 'function') {
        // Stream order is kept: nothing after this event is handled before it.
        this._libraryWait = true;
        const resume = () => {
          this._libraryWait = false;
          if (this._closed) return;
          this._handleEvent(event);
          this._receive(null);
        };
        pending.then(resume, resume);
        return;
      }
      this._handleEvent(event);
    }
  }

  _handleEvent(data) {
    switch (data.type) {
      case 'snapshot':
        if (typeof data.seq === 'number') {
          this._seq = data.seq;
          this._appliedSeq = data.seq; // a snapshot brings the baseline fully up to date
          this._releaseAppearanceAcks(data.seq);
          // It may carry membership changes this client never saw as ops; a
          // read marked stale still keeps every current member.
          this._membershipVersion = data.seq;
          // Nothing landed since the load: even a `{}` placeholder is current.
          if (data.seq === this._loadedSeq) this._baselineWritten = true;
        }
        this._ready = true;
        this._resolveReadyWaiters();
        this._seedPresence(data.roster, data.claims);
        this._seedLeases(data.leases);
        if (!this._hadSnapshot) {
          this._hadSnapshot = true;
          if (this.handlers.onReady) this.handlers.onReady(data.seq);
          if (
            typeof data.seq === 'number' &&
            typeof this._loadedSeq === 'number' &&
            data.seq > this._loadedSeq &&
            this.handlers.onResync
          ) {
            // Name the session: during a session switch the host's handler can
            // still be bound to the previous one when this snapshot arrives.
            this.handlers.onResync(this.sessionId);
          }
        } else {
          this._readvertiseSelection();
          this._readvertiseLeases();
          if (this.handlers.onResync) this.handlers.onResync();
        }
        this._flushSoon();
        break;
      case 'catch_up':
        if (typeof data.seq === 'number') {
          this._seq = data.seq;
          this._appliedSeq = data.seq; // onResync below reloads state fully up to this seq
          this._releaseAppearanceAcks(data.seq);
          this._membershipVersion = data.seq; // as for a snapshot
        }
        this._ready = true;
        this._resolveReadyWaiters();
        this._hadSnapshot = true;
        this._seedPresence(data.roster, data.claims);
        this._seedLeases(data.leases);
        // catch_up only follows a reconnect (since_seq was sent), so always
        // re-advertise the local selection and active edit leases the server
        // dropped on disconnect.
        this._readvertiseSelection();
        this._readvertiseLeases();
        if (Array.isArray(data.ops) && data.ops.length && this.handlers.onResync) {
          this.handlers.onResync();
        }
        this._flushSoon();
        break;
      case 'op': {
        const op = data.op || {};
        if (typeof data.seq === 'number') {
          // Duplicate/stale delivery is tolerated but was previously
          // unguarded (R15): events published between the stream's connect
          // (subscribe) and the catch-up computation are delivered twice
          // (once inside the snapshot/catch-up, once as a queued event).
          // Guard against `_appliedSeq` (what this client has actually applied
          // from the stream) rather than `_seq`: `_flush()` also advances
          // `_seq` optimistically to the POST response's `body.seq` — the
          // server's global seq right after our own batch landed, which can
          // already be ahead of a concurrent op whose broadcast is still in
          // flight on the separate SSE connection. Guarding on `_seq` there
          // would silently and permanently drop that op instead of applying
          // it (a touch late) once it arrives.
          if (data.seq <= this._appliedSeq) return;
          this._appliedSeq = data.seq;
          if (data.seq > this._seq) this._seq = data.seq;
        }
        const ackedHere = typeof data.seq === 'number' && this._releaseAppearanceAcks(data.seq);
        // Claim ops are ephemeral (advisory soft-locks, never sequenced state).
        // Track other clients' claims for presence markers; our own echoes need
        // no tracking since the local user sees their own selection natively.
        if (op.op === 'selection_claimed' || op.op === 'selection_released') {
          if (data.client_id !== this.clientId) this._applyClaimOp(data.client_id, op);
          return;
        }
        // Edit-lease ops are ephemeral too, but exclusive rather than advisory
        // (task-annotation-exclusive-edit-leases) — see beginEditing/
        // endEditing above. Our own echoes are skipped for the same reason:
        // beginEditing already updated `_leases` optimistically from the
        // direct acquire response, before this broadcast could arrive.
        if (op.op === 'edit_lease_acquired' || op.op === 'edit_lease_released') {
          if (data.client_id !== this.clientId) this._applyLeaseOp(data.client_id, op);
          return;
        }
        // Echo of our own op — baseline already has it. Not so for an op
        // only the server emits: one carrying this client id (a write-mode
        // switch made from this browser) may come from another tab sharing
        // the id, which must still learn of it.
        // Nor for a membership op: the server is its only writer, so its
        // broadcast, not the local action, is what the baseline follows.
        // An appearance echo is the one exception: it is folded here, at its
        // stream position, unless its acknowledgment was just released for it.
        const ownEcho =
          data.client_id === this.clientId &&
          !SERVER_ONLY_OPS.has(op.op) &&
          !MEMBERSHIP_OPS.has(op.op);
        if (ownEcho) {
          if (!ackedHere && (op.op === 'node_shape_set' || op.op === 'type_shape_set')) {
            const original = this._inFlightOps.find(
              (pending) => pending.operation_id && pending.operation_id === op.operation_id
            );
            if (original) this._appearanceEchoes.add(original);
            this._foldOwnAppearance(op);
          }
          // Its attribution still applies, at its stream position (below).
          if (!attributionOf(op)) return;
        }
        // Fold the remote change into the baseline before the host applies it,
        // so the resulting local store change does not diff back out as an
        // echo — UNLESS foldLocalOp already folded this exact annotation
        // directly (image ingest's own delivery won the race against this
        // echo — see foldLocalOp): re-folding this now-possibly-stale
        // creation-time content would revert any edit made since.
        //
        // foldRemoteAnnotationOp, not the plain applyOpToMirror (round 3
        // review): this SSE delivery and this client's own POST-ack channel
        // have no cross-ordering guarantee (R15, above), so a genuinely
        // different client's broadcast for a chronologically earlier op can
        // arrive after this client's own already-acked later op on the same
        // annotation — an unconditional fold would silently regress the
        // baseline's version/field_versions and content back to that
        // earlier point, reintroducing the same spurious field_conflict the
        // round-2 self-conflict-race fix closed, this time via a genuine
        // two-client interleaving. See foldRemoteAnnotationOp's own
        // docstring for why the guard rejects a stale op atomically rather
        // than merging it in field-by-field.
        //
        // `staleRemoteAnnotation` is computed from the SAME pre-fold
        // baseline `foldRemoteAnnotationOp` is about to consult (round 5,
        // smallfix-applyremoteop-canvas-no-version-guard) and gates whether
        // `onRemoteOps` fires below at all. Before this, a stale op the fold
        // just rejected still reached `onRemoteOps` unconditionally — and
        // from there App.jsx's `applyRemoteOp`/`applyAnnotationUpsertToCanvas`
        // wrote it straight onto the live canvas with no version check of
        // its own, so the exact broadcast this guard was keeping out of the
        // *baseline* still flashed onto the *canvas*. A later, unrelated
        // autosave then diffed the canvas's now-reverted content against the
        // (correctly un-regressed) baseline, computed a valid-looking
        // `base_version`, and the server accepted it as a genuine new write —
        // silently overwriting a collaborator's confirmed edit. Suppressing
        // delivery here, at the single point that already knows the answer,
        // means every consumer of `onRemoteOps` (App.jsx's canvas; the XR
        // frontend's `sceneSession.js`, which imports this same class) is
        // protected by construction — there is no second, independently
        // maintained "is this stale" check anywhere else that could quietly
        // stop agreeing with this one. Left `false` (apply normally) in the
        // locally-folded-echo branch just below: that branch does not mean
        // "stale", it means "already handled via foldLocalOp" (image
        // ingest), and its own delivery must still reach the canvas the same
        // way it always has (see foldLocalOp's docstring).
        const applyBaseline = () => {
          if (ownEcho) {
            this._applyStreamAttribution(op);
            return false;
          }
          if (op.op === 'node_shape_set' || op.op === 'type_shape_set') {
            const current = currentAppearanceOp(this._baseline, op);
            if (!current) return false;
            // The queued canvas consumer holds this same object.
            for (const key of Object.keys(op)) delete op[key];
            Object.assign(op, current);
          }
          const foldedId = op?.annotation?.id;
          let stale = false;
          if (!(foldedId && this._locallyFoldedAnnotationIds.delete(foldedId))) {
            stale = isAnnotationOpStale(this._baseline, op);
            this._baseline = foldRemoteAnnotationOp(this._baseline, op);
          }
          // A version-stale broadcast is still the newest by seq for attribution.
          if (stale) this._applyStreamAttribution(op);
          return !stale;
        };
        const changesMembers = MEMBERSHIP_OPS.has(op.op) || op.dropped_node_ids?.length > 0;
        if (changesMembers && typeof data.seq === 'number') this._membershipVersion = data.seq;
        const meta = { clientId: data.client_id, sessionId: this.sessionId };
        if (this._deferRemoteOps && this.handlers.onRemoteOps) {
          this.handlers.onRemoteOps([op], { ...meta, applyBaseline });
        } else if (applyBaseline() && this.handlers.onRemoteOps) {
          this.handlers.onRemoteOps([op], meta);
        }
        break;
      }
      case 'presence_joined':
        if (data.member && data.member.client_id) {
          this._roster.set(data.member.client_id, data.member);
          this._emitPresence();
        }
        if (this.handlers.onPresenceJoined) this.handlers.onPresenceJoined(data.member);
        break;
      case 'presence_left': {
        this._roster.delete(data.client_id);
        let claimsChanged = false;
        for (const [eid, claim] of this._claims) {
          if (claim.clientId === data.client_id) {
            this._claims.delete(eid);
            claimsChanged = true;
          }
        }
        let leasesChanged = false;
        for (const [eid, lease] of this._leases) {
          if (lease.clientId === data.client_id) {
            this._leases.delete(eid);
            leasesChanged = true;
          }
        }
        this._emitPresence();
        if (claimsChanged) this._emitSelections();
        if (leasesChanged) this._emitLeases();
        if (this.handlers.onPresenceLeft) this.handlers.onPresenceLeft(data.client_id);
        break;
      }
      case 'session_renamed':
        if (this.handlers.onSessionRenamed) this.handlers.onSessionRenamed(data.name);
        break;
      case 'session_deleted':
        // The notice carries the deleted session's write mode, so a client
        // leaving a staged session replaces it with a staged one
        // (docs/SESSION_OVERLAY_CONTRACT.md §13).
        if (this.handlers.onSessionDeleted) {
          this.handlers.onSessionDeleted(data.deleted_by, data.write_mode || null);
        }
        break;
      case 'viewport_summoned':
        // "Bring everyone here" (ephemeral, never replayed): the summoner's own
        // echo is skipped — it is already looking at the region.
        if (data.client_id === this.clientId) break;
        if (this.handlers.onViewportSummoned) {
          this.handlers.onViewportSummoned({
            bounds: data.bounds,
            summonedBy: data.summoned_by || null,
            sessionId: this.sessionId,
          });
        }
        break;
      case 'library_invalidated':
        // Only the host's library fetch (onLibraryRevision, in _receive)
        // follows; nothing is sent back as a session operation.
        break;
      case 'command':
        // MCP visualization push, broadcast to every subscriber (design §3.8),
        // unlike the legacy single-consumer push stream it superseded (R5).
        if (this.handlers.onCommand) this.handlers.onCommand(data.command);
        break;
      default:
        // 'ping', unknown: ignore.
        break;
    }
  }

  close() {
    this._closed = true;
    this._probeController?.abort();
    if (this._source) {
      try {
        this._source.close();
      } catch {
        /* ignore */
      }
      this._source = null;
    }
    if (this._flushTimer) {
      clearTimeout(this._flushTimer);
      this._flushTimer = null;
    }
    if (this._retryTimer) {
      clearTimeout(this._retryTimer);
      this._retryTimer = null;
    }
    if (this._reconnectTimer) {
      clearTimeout(this._reconnectTimer);
      this._reconnectTimer = null;
    }
    this._stopRenewTimer();
    if (this._pruneTimer) {
      clearInterval(this._pruneTimer);
      this._pruneTimer = null;
    }
    this._stopLeaseRenewTimer();
    if (this._leasePruneTimer) {
      clearInterval(this._leasePruneTimer);
      this._leasePruneTimer = null;
    }
    this._queue = [];
    this._appearanceAcks = [];
    this._eventBacklog = [];
    // A close() before the client ever became ready (e.g. a session switch
    // while whenReady() is still pending) must still resolve any waiter, or
    // its awaiter hangs forever holding this whole client alive. Resolving
    // (never becoming ready) rather than rejecting lets a caller's own
    // "did the session change under me?" check after the await — see
    // App.jsx's handleImageIngest — decide what to do, without every caller
    // needing a try/catch just for this teardown path.
    this._resolveReadyWaiters();
  }
}
