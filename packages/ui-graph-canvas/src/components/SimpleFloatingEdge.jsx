import { useCallback } from 'react';
import { useStore, getBezierPath, BaseEdge } from 'reactflow';
import { getEdgeParams } from '../utils/graphLayout';
import { EDGE_LABEL_MIN_ZOOM, resolveEdgeLabelOpacity } from '../utils/constants';

const zoomedInEnough = (store) => store.transform[2] >= EDGE_LABEL_MIN_ZOOM;

// Average glyph width as a share of the font size, and the label's padding,
// for estimating its drawn width without measuring the DOM.
const LABEL_CHAR_WIDTH = 0.62;
const LABEL_PADDING_X = 4;

/**
 * Whether `label` fits on the stretch of edge between the two card borders.
 * Edges draw beneath cards, so a longer label is covered at both ends and
 * shows only a fragment of its middle.
 */
export function edgeLabelFits(label, fontSize, gap) {
  return String(label).length * fontSize * LABEL_CHAR_WIDTH + 2 * LABEL_PADDING_X <= gap;
}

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
  // A label that does not fit rests hidden and comes back on hover or
  // selection (GraphCanvas.css), rather than showing a clipped fragment.
  const labelFits =
    !showLabel || edgeLabelFits(label, labelStyle?.fontSize ?? 10, Math.hypot(tx - sx, ty - sy));

  // interactionWidth renders an invisible wider hit-path so edges are easy to
  // click/right-click without thickening the visible stroke.
  return (
    <g className={labelFits ? undefined : 'edge-label-unfit'}>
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
    </g>
  );
}

export default SimpleFloatingEdge;
