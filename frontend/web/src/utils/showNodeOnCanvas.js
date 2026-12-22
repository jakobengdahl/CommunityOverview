import * as api from '../services/api';
import useGraphStore from '../store/graphStore';

/**
 * Puts a picked search result on the canvas, as the search bar and the command
 * box both do: focus it when shown, reveal it when hidden, otherwise add it to
 * the session with its edges to nodes already shown. `state` holds the graph
 * store's `nodes`, `hiddenNodeIds`, `addNodesToVisualization`,
 * `publishMembership` and `setFocusNodeId` at the pick. `isCurrent()` turns
 * false once a newer pick supersedes this one, whose late edges and focus are
 * then dropped. `focus` also centres a card new to the view once drawn.
 * Resolves when the pick is settled.
 */
export async function showNodeOnCanvas(
  node,
  state,
  isCurrent = () => true,
  { focus = false } = {}
) {
  const { nodes, hiddenNodeIds, addNodesToVisualization, publishMembership, setFocusNodeId } =
    state;
  const existsInViz = nodes.some((n) => n.id === node.id);
  const isHidden = hiddenNodeIds.includes(node.id);

  if (existsInViz && !isHidden) {
    setFocusNodeId(node.id);
    return;
  }
  if (existsInViz) {
    useGraphStore.getState().toggleNodeVisibility(node.id);
    setTimeout(() => setFocusNodeId(node.id), 100);
    return;
  }
  // Add node and fetch edges connecting it to existing visualization nodes.
  // Placed in the middle of the view and revealed there, so no focus move
  // follows unless asked for.
  publishMembership('nodes_added', [node.id], {
    nodes: [node],
    placeNear: 'view',
    onDrawn: focus ? () => isCurrent() && setFocusNodeId(node.id) : null,
  });
  try {
    const related = await api.getRelatedNodes(node.id, { depth: 1 });
    if (!isCurrent()) return;
    if (related.edges && related.edges.length > 0) {
      const vizNodeIds = new Set(nodes.map((n) => n.id));
      vizNodeIds.add(node.id);
      const relevantEdges = related.edges.filter(
        (e) => vizNodeIds.has(e.source) && vizNodeIds.has(e.target)
      );
      if (relevantEdges.length > 0) {
        addNodesToVisualization([], relevantEdges);
      }
    }
  } catch (err) {
    if (!isCurrent()) return;
    console.error('Error loading edges for node:', err);
  }
}
