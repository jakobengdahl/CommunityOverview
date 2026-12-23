import { useCallback } from 'react';
import { useStore, getBezierPath, BaseEdge, Position } from 'reactflow';
import { getEdgeParams } from '../utils/graphLayout';
import { EDGE_LABEL_MIN_ZOOM, resolveEdgeLabelOpacity } from '../utils/constants';
import { useEndHovered } from '../utils/hoveredNode';

const zoomedInEnough = (store) => store.transform[2] >= EDGE_LABEL_MIN_ZOOM;

// Average glyph width and line height as shares of the font size, and the
// label's padding (labelBgPadding below), for estimating its drawn box without
// measuring the DOM.
const LABEL_CHAR_WIDTH = 0.62;
const LABEL_LINE_HEIGHT = 1.2;
const LABEL_PADDING_X = 4;
const LABEL_PADDING_Y = 2;

/**
 * Whether `label` fits on the stretch of edge between the two card borders,
 * `dx` by `dy` apart, leaving them at faces `sourcePos` and `targetPos`. Edges
 * draw beneath cards, so a label reaching past a border shows only a fragment
 * of its middle. Labels are drawn unrotated and centred between the borders, so
 * a card exited through its left or right face stays clear when the label's
 * width fits in `dx`, and one exited through its top or bottom face when its
 * height fits in `dy`.
 */
export function edgeLabelFits(label, fontSize, dx, dy, sourcePos, targetPos) {
  const width = String(label).length * fontSize * LABEL_CHAR_WIDTH + 2 * LABEL_PADDING_X;
  const height = fontSize * LABEL_LINE_HEIGHT + 2 * LABEL_PADDING_Y;
  const clears = (side) =>
    side === Position.Left || side === Position.Right
      ? width <= Math.abs(dx)
      : height <= Math.abs(dy);
  return clears(sourcePos) && clears(targetPos);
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
  hoveredNodes,
  data,
}) {
  const sourceNode = useStore(useCallback((store) => store.nodeInternals.get(source), [source]));
  const targetNode = useStore(useCallback((store) => store.nodeInternals.get(target), [target]));
  const nodeInternals = useStore(useCallback((store) => store.nodeInternals, []));
  // A boolean selector re-renders the edge only when the threshold is crossed,
  // not on every zoom step.
  const showLabel = useStore(zoomedInEnough) && !!label;
  const endHovered = useEndHovered(hoveredNodes, source, target);

  if (!sourceNode || !targetNode) {
    return null;
  }

  // The connections of a selected or hovered node are drawn at full
  // strength, whatever the session's edge intensity or a dim.
  const endActive = endHovered || sourceNode.selected || targetNode.selected;
  const edgeStyle = endActive ? { ...style, strokeOpacity: 1, '--edge-opacity': 1 } : style;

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

  const length = Math.hypot(tx - sx, ty - sy);
  const sheetX = length ? (-4 * (ty - sy)) / length : 4;
  const sheetY = length ? (4 * (tx - sx)) / length : 0;

  const labelOpacity = resolveEdgeLabelOpacity(edgeStyle?.strokeOpacity);
  // A label that does not fit rests hidden and comes back on hover or
  // selection (GraphCanvas.css), rather than showing a clipped fragment.
  const labelFits =
    !showLabel ||
    edgeLabelFits(label, labelStyle?.fontSize ?? 10, tx - sx, ty - sy, sourcePos, targetPos);

  // interactionWidth renders an invisible wider hit-path so edges are easy to
  // click/right-click without thickening the visible stroke.
  return (
    <g className={labelFits ? undefined : 'edge-label-unfit'}>
      {data?.stagedState && (
        <path
          className="session-layer-edge-sheet"
          d={edgePath}
          transform={`translate(${sheetX} ${sheetY})`}
          fill="none"
          style={{ strokeOpacity: edgeStyle?.strokeOpacity }}
        />
      )}
      <BaseEdge
        id={id}
        path={edgePath}
        markerStart={markerStart}
        markerEnd={markerEnd}
        style={edgeStyle}
        interactionWidth={24}
        label={showLabel ? label : undefined}
        labelX={labelX}
        labelY={labelY}
        labelStyle={{ ...labelStyle, opacity: labelOpacity }}
        labelShowBg
        labelBgStyle={{ ...labelBgStyle, opacity: labelOpacity }}
        labelBgPadding={[LABEL_PADDING_X, LABEL_PADDING_Y]}
        labelBgBorderRadius={3}
      />
    </g>
  );
}

export default SimpleFloatingEdge;
