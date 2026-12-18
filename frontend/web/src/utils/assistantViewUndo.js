import { buildCaptureContents } from './captureContents';

// Results that swap the whole view change it even when they carry no nodes.
const WHOLE_VIEW_ACTIONS = new Set([
  'replace_visualization',
  'clear_visualization',
  'load_visualization',
]);

/**
 * Whether applying a chat tool result changes the view's nodes or layout. An
 * annotation or sticky note written in the session is not part of the snapshot.
 */
export function changesView(toolResult) {
  if (!toolResult) return false;
  if (toolResult.session_layout_changed || WHOLE_VIEW_ACTIONS.has(toolResult.action)) return true;
  if (toolResult.action !== 'mark_nodes' && toolResult.nodes?.length > 0) return true;
  return (toolResult.extra_actions || []).some(changesView);
}

/**
 * Whether an op the assistant's session tools sent ends the offer to undo. Its
 * own reply's ops, sequenced at or before the seq the reply named, can arrive
 * after the reply and do not.
 */
export function agentOpEndsUndo(undo, seq) {
  return !(undo && typeof undo.seq === 'number' && typeof seq === 'number' && seq <= undo.seq);
}

/**
 * The view as it is now: its nodes and edges, and each node's position. The
 * session's stored positions win over the canvas's, as for a saved view; a
 * session whose state is not loaded yet falls back to the canvas.
 */
export function snapshotView({ nodes, edges }, getCaptureState) {
  let capture = {};
  try {
    capture = getCaptureState?.() || {};
  } catch {
    // readyBaseline throws until the session state has loaded.
  }
  const members = nodes.map((n) => n.id);
  const { positions } = buildCaptureContents({
    members,
    nodes: [...nodes, ...(capture.nodes || [])],
    baseline: capture.baseline && { ...capture.baseline, node_refs: members },
  });
  return { nodes, edges, positions };
}

/** Put a snapshot back as one whole-view replace, which a shared session relays. */
export function restoreView({ nodes, edges, positions }, publishMembership) {
  const placed = nodes.map((n) =>
    positions[n.id] ? { ...n, position: positions[n.id], _savedPosition: positions[n.id] } : n
  );
  publishMembership(
    'nodes_replaced',
    nodes.map((n) => n.id),
    { nodes: placed, edges, view: { positions } }
  );
}
