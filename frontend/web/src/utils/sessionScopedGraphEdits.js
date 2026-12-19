import useGraphStore, { isStaleSessionEpoch } from '../store/graphStore';
import { savedViewLayout, savedViewMetadataToCanvasMetadata } from './sessionAnnotations';

// The user's own membership change, sent to the session as an explicit op.
// Added nodes are drawn by the server's broadcast of it, from `nodes`/`edges`;
// `draw` draws them at once only when there is no session to send to.
const publishMembership = (op, nodeIds, payload) =>
  useGraphStore.getState().publishMembership?.(op, nodeIds, payload);

/**
 * App's awaiting graph handlers, guarded against stale post-await canvas writes.
 *
 * Each awaits a network call and then edits the canvas store, fans out through
 * syncRef or opens a dialog — all of which point at whichever session is active
 * when the reply lands. Closing dialogs on a session switch or canvas clear does not
 * save them: any dialog check has already passed by the time the invalidating
 * event lands mid-await. Each therefore captures the session before awaiting
 * and drops effects that no longer have a target.
 *
 * They follow the same rule about what survives a stale request: the persisted
 * mutation is global and permanent, so the user is told it happened either way,
 * but nothing session-scoped is touched — no canvas edit, no sync fan-out, and
 * no dialog state, since by then those belong to the session the user moved to.
 *
 * A switch bumps sessionEpoch. A clear does not, so a handler whose effect only
 * makes sense on content a clear removes checks that content instead: the nodes
 * it edits, expands or connects must still be on the canvas when the reply
 * lands. canvasBaselineEpoch is not used for that, because a reconnect resync
 * bumps it too while putting the same content straight back. confirmNodeDelete
 * predates this and keeps its own check.
 *
 * Not every awaiting path comes through here. Image ingest and remote op
 * hydration carry their own sync-client guards. The `?view=` URL load is left
 * as it is because it races the `?session=` bootstrap load, and which of the two
 * should win when both are in the URL is an open product decision.
 *
 * They live here rather than inline in App so the mid-await switch is covered by
 * a test — App itself is not rendered by the suite — following the same reasoning
 * as sessionLifecycle.js. The pure mappers at the end (the `toCanvas` and entry
 * builders App hands these helpers) await nothing; they live here for the same
 * reason, so what App passes in is tested too.
 */

/**
 * Persist an edge edit, then patch the edge on this canvas and tell collaborators.
 *
 * The PUT is authoritative and stands regardless, so the user is told the edit
 * landed whatever happened to the session. Everything after it is scoped to the
 * session the edit was made in: syncRef points at whichever session is active
 * when the reply lands — so fanning out after a switch would broadcast the edit
 * into a session it does not belong to — and the edge dialog, if one is open by
 * then, is the new session's.
 *
 * The edge is patched in place on the canvas as it is when the reply lands, not
 * written back from a copy taken before the await, which would revert whatever
 * else changed in between. A reconnect resync that put the edge straight back
 * does not drop the edit; a clear that removed it leaves nothing to patch, and
 * nothing is fanned out for an edge this canvas no longer shows.
 *
 * @param {Object} params
 * @param {Object} params.editingEdge  The edge being edited, as opened in the dialog.
 * @param {Object} params.updates  Field updates to persist.
 * @param {Function} params.updateEdge  API call: persist the edit.
 * @param {Function} params.updateEdgeData  Store action: patch one edge in place.
 * @param {Object} params.syncRef  Ref holding the active session's sync client.
 * @param {Function} params.setEditingEdge  Store action: set/close the edge dialog.
 * @param {Function} params.showNotification  Surface success/failure to the user.
 * @returns {Promise<boolean>} Whether the session-scoped effects were applied.
 */
export async function applyEdgeUpdate({
  editingEdge,
  updates,
  updateEdge,
  updateEdgeData,
  syncRef,
  setEditingEdge,
  showNotification,
}) {
  const scope = captureCanvasScope();
  try {
    await updateEdge(editingEdge.id, updates);
    // Reported after the session-scoped work rather than straight after the
    // PUT: that work is still inside this try, so announcing success before it
    // runs would let a throw there follow "Edge updated" with "Could not update
    // edge" for a PUT that did land.
    const onCanvas = useGraphStore.getState().edges.some((e) => e.id === editingEdge.id);
    const applied = !scope.sessionChanged() && onCanvas;
    if (applied) {
      updateEdgeData(editingEdge.id, updates);
      // Fan the update out to collaborators: both endpoints already exist on
      // their canvases, so nothing else prompts them to re-render the changed
      // edge; without this they show the stale attributes until reload.
      syncRef.current?.sendEdgesUpdated([{ id: editingEdge.id, ...updates }]);
    }
    // A switch or replace closed this dialog already, so anything open now is
    // newer. An edge removed in place (a collaborator's delete) leaves the
    // dialog open, and nothing but this closes it.
    if (!scope.canvasReplaced()) setEditingEdge(null);
    showNotification('success', 'Edge updated');
    return applied;
  } catch (error) {
    console.error('Error updating edge:', error);
    showNotification('error', 'Could not update edge');
    return false;
  }
}

/**
 * Delete the node(s) a confirmation dialog addresses, then drop them from the canvas.
 *
 * The delete is global and stands either way, so the notification reports it
 * whatever happened to the session. removeNode only maintains the canvas of the
 * session the delete was issued from, though: running it after a switch would
 * edit the new session's canvas instead, so it is skipped and that session
 * reconciles through its own load path.
 *
 * Closing the confirmation is session-scoped for the same reason. The switch has
 * already closed this session's copy, so a late close can only reach a *new*
 * confirmation the user opened in the session they moved to — dismissing a
 * delete they never got to confirm.
 *
 * @param {Object} params
 * @param {Object} params.deleteDialog  The pending confirmation ({ nodeId | nodeIds, isMultiple }).
 * @param {Function} params.deleteNodes  API call: delete nodes from the graph.
 * @param {Function} params.setDeleteDialog  Store action: set/close the confirmation.
 * @param {Function} params.showNotification  Surface success/failure to the user.
 * @returns {Promise<boolean>} Whether the canvas was updated.
 */
export async function confirmNodeDelete({
  deleteDialog,
  deleteNodes,
  setDeleteDialog,
  showNotification,
}) {
  const requestEpoch = useGraphStore.getState().sessionEpoch;
  try {
    const ids = deleteDialog.isMultiple ? deleteDialog.nodeIds : [deleteDialog.nodeId];
    await deleteNodes(ids, true);
    const current = !isStaleSessionEpoch(requestEpoch);
    if (current) publishMembership('nodes_removed', ids);
    showNotification(
      'success',
      deleteDialog.isMultiple ? `${ids.length} nodes deleted` : 'Node deleted'
    );
    return current;
  } catch (error) {
    console.error('Error deleting node(s):', error);
    showNotification('error', 'Could not delete node(s)');
    return false;
  } finally {
    if (!isStaleSessionEpoch(requestEpoch)) setDeleteDialog(null);
  }
}

/**
 * Capture the session and canvas the caller is about to await on.
 *
 * `sessionChanged` is true once the user has switched session. `canvasReplaced`
 * is also true once this session's canvas was replaced wholesale — cleared,
 * loaded from a saved view or reloaded by a resync — the case sessionEpoch alone
 * misses, since none of those bumps it.
 *
 * @returns {{ sessionChanged: () => boolean, canvasReplaced: () => boolean }}
 */
export function captureCanvasScope() {
  const { sessionEpoch, canvasBaselineEpoch } = useGraphStore.getState();
  const sessionChanged = () => isStaleSessionEpoch(sessionEpoch);
  return {
    sessionChanged,
    canvasReplaced: () =>
      sessionChanged() || useGraphStore.getState().canvasBaselineEpoch !== canvasBaselineEpoch,
  };
}

/**
 * Persist field updates to one or more nodes, then patch them on this canvas.
 *
 * The patch is applied to the canvas as it is when the reply lands, not to a
 * copy taken before the await. Writing back such a copy would put the previous
 * session's contents onto the new one after a switch, restore everything the
 * user cleared after a clear, and revert whatever else changed in between. A
 * switch drops the patch; after a clear there is simply nothing left to patch.
 *
 * `onApplied` runs only while the canvas the edit started on is still there.
 * Once the user has switched or the canvas was replaced, the dialog the edit
 * came from has already closed — the store resets the node dialogs, and the
 * create/save dialogs close themselves on save — so anything open by then was
 * opened after moving on, and closing or resetting it would discard the user's
 * newer work.
 *
 * Errors from the API propagate so each caller keeps its own message.
 *
 * @param {Object} params
 * @param {Array<{id: string, updates: Object}>} params.entries  Updates, persisted in order.
 * @param {Function} params.updateNode  API call: persist one node's updates.
 * @param {Function} params.updateVisualization  Store action: replace the canvas.
 * @param {Function} [params.onApplied]  Session-scoped follow-up, e.g. closing the dialog.
 * @returns {Promise<boolean>} Whether the session was still current when the reply landed.
 */
export async function persistNodeUpdates({ entries, updateNode, updateVisualization, onApplied }) {
  const scope = captureCanvasScope();
  for (const { id, updates } of entries) {
    await updateNode(id, updates);
  }
  if (scope.sessionChanged()) return false;
  const { nodes, edges } = useGraphStore.getState();
  const byId = new Map(entries.map(({ id, updates }) => [id, updates]));
  if (nodes.some((n) => byId.has(n.id))) {
    updateVisualization(
      nodes.map((n) => (byId.has(n.id) ? { ...n, ...byId.get(n.id) } : n)),
      edges
    );
  }
  if (!scope.canvasReplaced()) onApplied?.();
  return true;
}

/**
 * Create nodes (and edges) from a dialog, then show them on this session's canvas.
 *
 * The nodes exist in the graph either way. Drawing them is additive, so a clear
 * in the meantime does not make it wrong — the user still asked to see what they
 * created — but a switch does: the new session never asked for them.
 *
 * Errors from the API propagate so each caller keeps its own message.
 *
 * @param {Object} params
 * @param {Array} params.nodes  Nodes to create.
 * @param {Array} [params.edges]  Edges to create with them.
 * @param {Function} params.addNodes  API call: create nodes and edges.
 * @param {Function} params.addNodesToVisualization  Store action: add to the canvas.
 * @param {Function} params.toCanvas  Map the API result to `{ nodes, edges }` to draw,
 *   or null when there is nothing to draw.
 * @returns {Promise<boolean>} Whether the canvas was updated.
 */
export async function persistNewNodes({
  nodes,
  edges = [],
  addNodes,
  addNodesToVisualization,
  toCanvas,
}) {
  const scope = captureCanvasScope();
  const result = await addNodes(nodes, edges);
  if (scope.sessionChanged()) return false;
  const drawn = toCanvas(result);
  if (!drawn) return false;
  publishMembership(
    'nodes_added',
    drawn.nodes.map((n) => n.id),
    { nodes: drawn.nodes, edges: drawn.edges || [], draw: addNodesToVisualization }
  );
  return true;
}

// How many new neighbours an expand adds without asking, unless the
// presentation config sets `expand_neighbour_threshold`.
export const DEFAULT_EXPAND_THRESHOLD = 15;

/**
 * The relationship types that link `anchorId` to each of `neighbourIds`, with
 * how many of those neighbours each type reaches, most first. A neighbour
 * linked by two types counts under both.
 */
export function neighbourCountsByType(anchorId, neighbourIds, edges) {
  const wanted = new Set(neighbourIds);
  const byType = new Map();
  for (const e of edges || []) {
    const other = e.source === anchorId ? e.target : e.target === anchorId ? e.source : null;
    if (other === null || !wanted.has(other) || !e.type) continue;
    if (!byType.has(e.type)) byType.set(e.type, new Set());
    byType.get(e.type).add(other);
  }
  return [...byType]
    .map(([type, ids]) => ({ type, count: ids.size }))
    .sort((a, b) => b.count - a.count || a.type.localeCompare(b.type));
}

/**
 * The ids of the new neighbours a chooser answer keeps: `{ mode: 'all' }`,
 * `{ mode: 'first', limit }` in the order the API returned them, or
 * `{ mode: 'types', types }` for those linked to the anchor by any of `types`.
 */
export function pickNeighbours(choice, { anchorId, neighbourIds, edges }) {
  if (choice.mode === 'first') return new Set(neighbourIds.slice(0, choice.limit));
  if (choice.mode === 'types') {
    const types = new Set(choice.types);
    const wanted = new Set(neighbourIds);
    const picked = new Set();
    for (const e of edges || []) {
      if (!types.has(e.type)) continue;
      const other = e.source === anchorId ? e.target : e.target === anchorId ? e.source : null;
      if (other !== null && wanted.has(other)) picked.add(other);
    }
    return picked;
  }
  return new Set(neighbourIds);
}

/**
 * A `chooseNeighbours` that asks one expand at a time: `show` gets the options
 * plus a numbered `id` and `resolve`, and the next expand's question waits
 * until that one is answered, so two expands in flight are both offered
 * instead of one replacing the other. Answering calls `show(null)` before the
 * next question is shown; a second answer to the same question is ignored.
 * When its turn comes a queued question is rebuilt with `options.refresh()`,
 * since an earlier answer may have changed the canvas; null there means it no
 * longer needs asking and resolves to `{ mode: 'all' }`.
 */
export function serialChooser(show) {
  let tail = Promise.resolve();
  let seq = 0;
  return ({ refresh, ...asked }) => {
    const answer = tail.then(() => {
      const options = refresh ? refresh() : asked;
      if (!options) return { mode: 'all' };
      return new Promise((resolve) => {
        let open = true;
        show({
          ...options,
          id: ++seq,
          resolve: (choice) => {
            if (!open) return;
            open = false;
            show(null);
            resolve(choice);
          },
        });
      });
    });
    tail = answer.catch(() => {});
    return answer;
  };
}

/**
 * Add a node's neighbours to this canvas.
 *
 * Nothing is persisted, so a stale result is simply dropped. The expansion hangs
 * off a node on the canvas it was asked from: after a switch that canvas is
 * gone, and after a clear the anchor is, so the neighbours would land unattached.
 *
 * More than `threshold` new neighbours asks `chooseNeighbours` which to add
 * first; the same staleness rules apply once it answers.
 *
 * @param {Object} params
 * @param {string} params.nodeId  The node to expand.
 * @param {Function} params.getRelatedNodes  API call: fetch the neighbourhood.
 * @param {Function} params.addNodesToVisualization  Store action: add to the canvas.
 * @param {Function} params.showNotification  Surface the outcome to the user.
 * @param {number} [params.threshold]  New neighbours added without asking.
 * @param {Function} [params.chooseNeighbours]  Called with
 *   `{ anchorId, total, limit, byType, refresh }`, where `refresh()` rebuilds
 *   that question from the current canvas (null once it needs no asking);
 *   resolves to a `pickNeighbours` choice, or null to add nothing. Without it
 *   everything is added.
 * @returns {Promise<boolean>} Whether the result was applied (or reported as empty).
 */
export async function expandNode({
  nodeId,
  getRelatedNodes,
  addNodesToVisualization,
  showNotification,
  threshold = DEFAULT_EXPAND_THRESHOLD,
  chooseNeighbours,
}) {
  const scope = captureCanvasScope();
  const anchorGone = () =>
    scope.sessionChanged() || !useGraphStore.getState().nodes.some((n) => n.id === nodeId);
  try {
    const result = await getRelatedNodes(nodeId, { depth: 1 });
    if (anchorGone()) return false;
    if (result.nodes && result.nodes.length > 0) {
      const onCanvas = () => new Set(useGraphStore.getState().nodes.map((n) => n.id));
      const newIds = (present) => result.nodes.map((n) => n.id).filter((id) => !present.has(id));
      let existingIds = onCanvas();
      let nodes = result.nodes;
      let edges = result.edges || [];
      // Rebuilt against the canvas when asked, as an earlier expand may have
      // added some of these neighbours meanwhile.
      const question = () => {
        if (anchorGone()) return null;
        const ids = newIds(onCanvas());
        if (ids.length <= threshold) return null;
        const byType = neighbourCountsByType(nodeId, ids, edges);
        return { anchorId: nodeId, total: ids.length, limit: threshold, byType };
      };
      const asked = chooseNeighbours && question();
      if (asked) {
        const choice = await chooseNeighbours({ ...asked, refresh: question });
        if (!choice || anchorGone()) return false;
        existingIds = onCanvas();
        const neighbourIds = newIds(existingIds);
        const picked = pickNeighbours(choice, { anchorId: nodeId, neighbourIds, edges });
        const kept = (id) => existingIds.has(id) || picked.has(id);
        nodes = nodes.filter((n) => kept(n.id));
        edges = edges.filter((e) => kept(e.source) && kept(e.target));
      }
      const newCount = nodes.filter((n) => !existingIds.has(n.id)).length;
      publishMembership(
        'nodes_added',
        nodes.map((n) => n.id),
        { nodes, edges, draw: addNodesToVisualization, placeNear: { ids: [nodeId] } }
      );
      if (newCount > 0) {
        showNotification('success', `Added ${newCount} new node${newCount !== 1 ? 's' : ''}`);
      } else {
        showNotification('info', 'All related nodes already in view');
      }
    } else {
      showNotification('info', 'No related nodes found');
    }
    return true;
  } catch (error) {
    console.error('Error expanding node:', error);
    showNotification('error', 'Could not expand node');
    return false;
  }
}

/**
 * Persist a drag-connect, then draw the edge and tell collaborators.
 *
 * Drawing needs both endpoints on this session's canvas when the reply lands.
 * After a switch the canvas is another session's, and after a clear the
 * endpoints are gone; either way nothing is drawn or fanned out. The edge exists
 * in the graph regardless, and nothing on screen would show it, so the user is
 * told it was created.
 *
 * @param {Object} params
 * @param {string} params.source  Source node id.
 * @param {string} params.target  Target node id.
 * @param {Function} params.addEdge  API call: create the edge.
 * @param {Function} params.addNodesToVisualization  Store action: add to the canvas.
 * @param {Object} params.syncRef  Ref holding the active session's sync client.
 * @param {Function} params.showNotification  Surface the outcome to the user.
 * @returns {Promise<boolean>} Whether the edge was drawn.
 */
export async function connectNodes({
  source,
  target,
  addEdge,
  addNodesToVisualization,
  syncRef,
  showNotification,
}) {
  const scope = captureCanvasScope();
  try {
    const result = await addEdge(source, target);
    if (!result.success || !result.edge) {
      // The edge is only drawn once persisted, so a non-success response must
      // surface an error rather than silently leaving nothing on the canvas.
      showNotification('error', 'Could not create connection');
      return false;
    }
    const onCanvas = new Set(useGraphStore.getState().nodes.map((n) => n.id));
    if (scope.sessionChanged() || !onCanvas.has(source) || !onCanvas.has(target)) {
      showNotification('success', 'Connection created');
      return false;
    }
    addNodesToVisualization([], [result.edge]);
    // Fan the new edge out to collaborators. Both endpoints already exist
    // on their canvases, so nothing else prompts them to re-hydrate it
    // (no node was added); without this the edge renders only locally.
    syncRef.current?.sendEdgesAdded([result.edge]);
    return true;
  } catch (error) {
    console.error('Error creating edge:', error);
    showNotification('error', 'Could not create connection');
    return false;
  }
}

/**
 * Delete an edge from the graph, then from this canvas and collaborators' canvases.
 *
 * The delete is global and stands, so the user is told either way. removeEdge
 * acts on the store in place and is a no-op for an edge a clear already removed,
 * so only a switch drops it — together with the fan-out, which would otherwise
 * go to the new session.
 *
 * @param {Object} params
 * @param {string} params.edgeId  The edge to delete.
 * @param {Function} params.deleteEdge  API call: delete the edge.
 * @param {Function} params.removeEdge  Store action: drop the edge from the canvas.
 * @param {Object} params.syncRef  Ref holding the active session's sync client.
 * @param {Function} params.showNotification  Surface success/failure to the user.
 * @returns {Promise<boolean>} Whether the session-scoped effects were applied.
 */
export async function deleteEdgeEverywhere({
  edgeId,
  deleteEdge,
  removeEdge,
  syncRef,
  showNotification,
}) {
  const scope = captureCanvasScope();
  try {
    const result = await deleteEdge(edgeId);
    if (!result?.success) {
      throw new Error('Could not delete edge');
    }
    const current = !scope.sessionChanged();
    if (current) {
      removeEdge(edgeId);
      // Fan the deletion out to collaborators. Both endpoints already exist on
      // their canvases, so nothing else prompts them to drop the edge (no node
      // was removed); without this the edge lingers on their canvas until reload.
      syncRef.current?.sendEdgesRemoved([edgeId]);
    }
    showNotification('success', 'Edge deleted');
    return current;
  } catch (error) {
    console.error('Error deleting edge:', error);
    showNotification('error', 'Could not delete edge');
    return false;
  }
}

/**
 * Persist an edge's new relationship type, then retype it here and for collaborators.
 *
 * Same shape as deleteEdgeEverywhere: the write is global and reported either
 * way, updateEdgeData edits the store in place, and only a switch drops the
 * local edit and the fan-out.
 *
 * @param {Object} params
 * @param {string} params.edgeId  The edge to retype.
 * @param {string|null} params.type  New type; empty resets to RELATES_TO.
 * @param {Function} params.updateEdge  API call: persist the edit.
 * @param {Function} params.updateEdgeData  Store action: patch one edge in place.
 * @param {Object} params.syncRef  Ref holding the active session's sync client.
 * @param {Function} params.showNotification  Surface success/failure to the user.
 * @returns {Promise<boolean>} Whether the session-scoped effects were applied.
 */
export async function setEdgeType({
  edgeId,
  type,
  updateEdge,
  updateEdgeData,
  syncRef,
  showNotification,
}) {
  const scope = captureCanvasScope();
  try {
    await updateEdge(edgeId, { type: type || null });
    const current = !scope.sessionChanged();
    if (current) {
      const nextType = type || 'RELATES_TO';
      updateEdgeData(edgeId, { type: nextType });
      // Fan the type change out to collaborators: both endpoints already exist
      // on their canvases, so nothing else prompts them to re-render the edge;
      // without this they keep showing the old type until reload.
      syncRef.current?.sendEdgesUpdated([{ id: edgeId, type: nextType }]);
    }
    showNotification('success', 'Connection type updated');
    return current;
  } catch (error) {
    console.error('Error updating edge type:', error);
    showNotification('error', 'Could not update connection');
    return false;
  }
}

/**
 * Load a SavedView node's contents onto the canvas, replacing what is there.
 *
 * In a session the view's layout goes with the replace; otherwise the canvas is
 * cleared and its overlays queued once the nodes are drawn. A switch or a later wholesale replace — another saved view, a
 * session load or resync, the clear action — supersedes this load, and its nodes
 * must not be added on top of whatever replaced them.
 *
 * @param {Object} params
 * @param {Object} params.nodeData  The SavedView node.
 * @param {Function} params.getNodeDetails  API call: fetch one node with its edges.
 * @param {Function} params.clearVisualization  Store action: empty the canvas.
 * @param {Function} params.addNodesToVisualization  Store action: add to the canvas.
 * @param {Function} params.setPendingGroups  Store action: queue groups to restore.
 * @param {Function} params.setPendingAnnotations  Store action: queue annotations to restore.
 * @param {Function} params.showNotification  Surface success/failure to the user.
 * @returns {Promise<boolean>} Whether the load completed on the canvas it started on.
 */
export async function loadSavedViewNode({
  nodeData,
  getNodeDetails,
  clearVisualization,
  addNodesToVisualization,
  setPendingGroups,
  setPendingAnnotations,
  showNotification,
}) {
  try {
    const nodeIds = nodeData.metadata?.node_ids || [];
    const positions = nodeData.metadata?.positions || {};
    const savedEdges = nodeData.metadata?.edges || [];
    const savedViewAnnotations = savedViewMetadataToCanvasMetadata(nodeData.metadata || {});
    if (nodeIds.length > 0) {
      const scope = captureCanvasScope();
      const details = await Promise.all(nodeIds.map((id) => getNodeDetails(id).catch(() => null)));
      if (scope.canvasReplaced()) return false;
      const loadedNodes = details
        .filter((d) => d?.success)
        .map((d) => {
          const n = d.node;
          if (positions[n.id]) {
            return { ...n, _savedPosition: positions[n.id] };
          }
          return n;
        });
      let edgesToLoad = savedEdges.length > 0 ? savedEdges : [];
      if (edgesToLoad.length === 0) {
        const loadedIds = new Set(loadedNodes.map((n) => n.id));
        const savedEdgeIds = new Set(nodeData.metadata?.edge_ids || []);
        for (const d of details) {
          if (d?.edges) {
            const relevant = d.edges.filter(
              (e) =>
                loadedIds.has(e.source) &&
                loadedIds.has(e.target) &&
                (savedEdgeIds.size === 0 || savedEdgeIds.has(e.id))
            );
            edgesToLoad.push(...relevant);
          }
        }
      }
      const edgeMap = new Map(edgesToLoad.map((e) => [e.id, e]));
      // A session stores the view's layout with the replace's one record and
      // every browser renders it from there, so none is saved back.
      const sent = publishMembership(
        'nodes_replaced',
        loadedNodes.map((n) => n.id),
        {
          nodes: loadedNodes,
          edges: Array.from(edgeMap.values()),
          draw: addNodesToVisualization,
          view: savedViewLayout(nodeData.metadata),
        }
      );
      if (!sent) {
        clearVisualization({ keepNodes: true });
        if (loadedNodes.length > 0 && savedViewAnnotations.groups.length > 0) {
          setPendingGroups({
            groups: savedViewAnnotations.groups,
            parentIds: savedViewAnnotations.parentIds,
          });
        }
        if (loadedNodes.length > 0 && savedViewAnnotations.annotations.length > 0) {
          setPendingAnnotations(savedViewAnnotations.annotations);
        }
      }
    }
    showNotification('info', `Loaded saved view: ${nodeData.name || nodeData.label}`);
    return true;
  } catch (err) {
    console.error('Error loading saved view:', err);
    showNotification('error', 'Could not load saved view');
    return false;
  }
}

/**
 * Fetch an Agent's subscription, then open the agent editor for both.
 *
 * Nothing is persisted, so a stale result is simply dropped: after a switch the
 * editor would open over the new session for a node picked in the previous one.
 * A failed fetch is reported only while the session is still the one it was
 * asked from.
 *
 * @param {Object} params
 * @param {Object} params.agent  The Agent node being edited.
 * @param {Function} params.getNodeDetails  API call: fetch one node.
 * @param {Function} params.openEditor  Open the editor with `{ agent, subscription }`.
 * @param {Function} params.showNotification  Surface a failure to the user.
 * @returns {Promise<boolean>} Whether the editor was opened.
 */
export async function openAgentEditor({ agent, getNodeDetails, openEditor, showNotification }) {
  const scope = captureCanvasScope();
  try {
    let subscription = null;
    const subId = agent.metadata?.subscription_id;
    if (subId) {
      const result = await getNodeDetails(subId);
      if (result.success) subscription = result.node;
    }
    if (scope.sessionChanged()) return false;
    openEditor({ agent, subscription });
    return true;
  } catch (error) {
    console.error('Error preparing agent editor:', error);
    if (!scope.sessionChanged()) showNotification('error', 'Could not load agent details');
    return false;
  }
}

/**
 * Create a node from CreateNodeDialog, then show it on this session's canvas.
 *
 * Follows persistNewNodes: the node exists in the graph either way, so its
 * creation is reported, but after a switch it is not drawn into — or focused
 * on — a session that never asked for it.
 *
 * Errors from the API propagate so the dialog can show them.
 *
 * @param {Object} params
 * @param {Object} params.node  The node to create.
 * @param {Function} params.addNodes  API call: create nodes and edges.
 * @param {Function} params.addNodesToVisualization  Store action: add to the canvas.
 * @param {Function} params.showNotification  Surface the outcome to the user.
 * @param {Function} [params.onDrawn]  Called with the created node once it is drawn.
 * @param {{x: number, y: number}} [params.position]  Flow position to draw the node at.
 * @returns {Promise<boolean>} Whether the node was drawn.
 */
export async function createDialogNode({
  node,
  addNodes,
  addNodesToVisualization,
  showNotification,
  onDrawn,
  position,
}) {
  const scope = captureCanvasScope();
  const result = await addNodes([node], []);
  const created = createdNodesToCanvas([node], result, position);
  if (!created) return false;
  const [createdNode] = created.nodes;
  showNotification('success', `${createdNode.type} "${createdNode.name}" created`);
  if (scope.sessionChanged()) return false;
  publishMembership(
    'nodes_added',
    created.nodes.map((n) => n.id),
    {
      nodes: created.nodes,
      draw: addNodesToVisualization,
      onDrawn: () => onDrawn?.(createdNode),
    }
  );
  return true;
}

/**
 * Map an addNodes result onto the nodes that were sent, giving each its new id.
 *
 * The `toCanvas` of the single-node create branches (subscription, skill,
 * knowledge collection, CreateNodeDialog).
 *
 * A `position` (a toolbar drop point) pins the first node there as its saved
 * position, so the canvas draws it where it was dropped instead of auto-placing
 * it; it is set on the drawn copy only, never sent to the server.
 *
 * @param {Array} nodes  The nodes as sent.
 * @param {Object} result  The addNodes reply.
 * @param {{x: number, y: number}} [position]  Flow position for the first node.
 * @returns {{nodes: Array}|null} What to draw, or null when nothing was created.
 */
export function createdNodesToCanvas(nodes, result, position) {
  const ids = result?.added_node_ids;
  if (!(ids && ids.length > 0)) return null;
  return {
    nodes: nodes.map((node, index) => ({
      ...node,
      id: ids[index] || node.id,
      ...(position && index === 0 ? { _savedPosition: position } : {}),
    })),
  };
}

// How far below a dropped Agent its EventSubscription is drawn; the canvas
// layout's parent-to-child offset.
const AGENT_SUBSCRIPTION_OFFSET_Y = 240;

/**
 * Map an agent create's addNodes result onto the Agent, its subscription and the
 * edge between them, so the canvas edge points at the ids the server assigned.
 *
 * @param {Array} agentNodes  The Agent and EventSubscription nodes as sent.
 * @param {Array} agentEdges  The edges as sent.
 * @param {Object} result  The addNodes reply.
 * @param {{x: number, y: number}} [position]  Flow position for the Agent node; its
 *   subscription is drawn below it.
 * @returns {{nodes: Array, edges: Array}|null} What to draw, or null when nothing was created.
 */
export function agentCreateToCanvas(agentNodes, agentEdges, result, position) {
  const created = createdNodesToCanvas(agentNodes, result);
  if (!created) return null;
  if (position) {
    // Pin the subscription too: one saved position makes the canvas skip its
    // layout, so an unpinned companion would land at the origin.
    const below = { x: position.x, y: position.y + AGENT_SUBSCRIPTION_OFFSET_Y };
    created.nodes = created.nodes.map((n) => ({
      ...n,
      _savedPosition: n.type === 'Agent' ? position : below,
    }));
  }
  const ids = result.added_node_ids;
  const agentId = ids[agentNodes.findIndex((n) => n.type === 'Agent')];
  const subscriptionId = ids[agentNodes.findIndex((n) => n.type === 'EventSubscription')];
  const edges = agentEdges.map((edge, index) => ({
    ...edge,
    id: result.added_edge_ids?.[index] || edge.id,
    source: agentId || edge.source,
    target: subscriptionId || edge.target,
  }));
  return { nodes: created.nodes, edges };
}

/**
 * The node updates an agent edit persists: the Agent, then its subscription when
 * the edit changed it.
 *
 * @param {Object} data  AgentDialog's update payload.
 * @returns {Array<{id: string, updates: Object}>} Entries for persistNodeUpdates.
 */
export function agentUpdateEntries({ agentId, agentUpdates, subscriptionId, subscriptionUpdates }) {
  const entries = [{ id: agentId, updates: agentUpdates }];
  if (subscriptionId && subscriptionUpdates) {
    entries.push({ id: subscriptionId, updates: subscriptionUpdates });
  }
  return entries;
}
