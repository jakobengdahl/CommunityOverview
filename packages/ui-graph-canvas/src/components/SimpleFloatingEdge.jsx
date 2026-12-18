import { useCallback } from 'react';
import { useStore, getBezierPath, BaseEdge } from 'reactflow';
import { getEdgeParams } from '../utils/graphLayout';
import { EDGE_LABEL_MIN_ZOOM, resolveEdgeLabelOpacity } from '../utils/constants';

const zoomedInEnough = (store) => store.transform[2] >= EDGE_LABEL_MIN_ZOOM;

/**
 * A floating edge that connects to the intersection point of the node border.
 * Based on React Flow example: https://reactflow.dev/examples/edges/floating-edges
 */
function SimpleFloatingEdge({
  id,
  source,
  target,
  markerStart,
  markerEnd,
  style,
  label,
  labelStyle,
  labelBgStyle,
}) {
  const sourceNode = useStore(useCallback((store) => store.nodeInternals.get(source), [source]));
  const targetNode = useStore(useCallback((store) => store.nodeInternals.get(target), [target]));
  const nodeInternals = useStore(useCallback((store) => store.nodeInternals, []));
  // A boolean selector re-renders the edge only when the threshold is crossed,
  // not on every zoom step.
  const showLabel = useStore(zoomedInEnough) && !!label;

  if (!sourceNode || !targetNode) {
    return null;
  }

  const { sx, sy, tx, ty, sourcePos, targetPos } = getEdgeParams(
    sourceNode,
    targetNode,
    nodeInternals
  );

  const [edgePath, labelX, labelY] = getBezierPath({
    sourceX: sx,
    sourceY: sy,
    sourcePosition: sourcePos,
    targetPosition: targetPos,
    targetX: tx,
    targetY: ty,
  });

  const labelOpacity = resolveEdgeLabelOpacity(style?.strokeOpacity);

  // interactionWidth renders an invisible wider hit-path so edges are easy to
  // click/right-click without thickening the visible stroke.
  return (
    <BaseEdge
      id={id}
      path={edgePath}
      markerStart={markerStart}
      markerEnd={markerEnd}
      style={style}
      interactionWidth={24}
      label={showLabel ? label : undefined}
      labelX={labelX}
      labelY={labelY}
      labelStyle={{ ...labelStyle, opacity: labelOpacity }}
      labelShowBg
      labelBgStyle={{ ...labelBgStyle, opacity: labelOpacity }}
      labelBgPadding={[4, 2]}
      labelBgBorderRadius={3}
    />
  );
}

export default SimpleFloatingEdge;
