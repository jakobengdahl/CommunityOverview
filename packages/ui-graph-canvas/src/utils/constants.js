/**
 * Graph canvas constants
 */

import { MarkerType } from 'reactflow';
export { DEFAULT_NODE_COLOR, NODE_COLORS, getNodeColor } from './nodeColors';

// Default edge styling. The line and its arrowheads take the edge layer's
// colour, which GraphCanvas.css sets per theme (--graph-edge-stroke); a
// literal colour here could not follow the theme.
export const DEFAULT_EDGE_STYLE = {
  stroke: 'currentColor',
  strokeWidth: 2,
};

// Clamp bounds for the per-edge `thickness` attribute so a stray value can't
// render an invisible or canvas-swallowing line.
export const EDGE_MIN_THICKNESS = 1;
export const EDGE_MAX_THICKNESS = 12;

// Directions in which an arrowhead is drawn. 'forward' points at the target,
// 'backward' at the source, 'both' at each end, 'none' draws a plain line.
const FORWARD_DIRECTIONS = new Set(['forward', 'both']);
const BACKWARD_DIRECTIONS = new Set(['backward', 'both']);

/**
 * Translate an edge's free-form `metadata` into React Flow visual props.
 *
 * All attributes are optional; when absent the returned props give the
 * default look (the theme's edge colour, width 2, no arrowheads, static).
 * This keeps existing graphs visually unchanged while letting edges that do
 * carry visual metadata opt into direction, colour, arrow style, thickness and
 * a pulse/static animation state.
 *
 * Recognised metadata keys:
 *   - color:     CSS colour string for the stroke (and arrowheads)
 *   - thickness: stroke width in px, clamped to [EDGE_MIN, EDGE_MAX]
 *   - direction: 'forward' | 'backward' | 'both' | 'none'
 *   - arrow:     'closed' (filled) | 'open' (line) arrowhead style
 *   - animated / pulse: truthy => animated ("pulse") edge, else static
 */
export function resolveEdgeVisuals(metadata) {
  const meta = metadata && typeof metadata === 'object' ? metadata : {};

  const stroke =
    typeof meta.color === 'string' && meta.color.trim()
      ? meta.color.trim()
      : DEFAULT_EDGE_STYLE.stroke;

  let strokeWidth = DEFAULT_EDGE_STYLE.strokeWidth;
  const thickness = Number(meta.thickness);
  if (Number.isFinite(thickness) && thickness > 0) {
    strokeWidth = Math.min(EDGE_MAX_THICKNESS, Math.max(EDGE_MIN_THICKNESS, thickness));
  }

  const direction =
    typeof meta.direction === 'string' ? meta.direction.trim().toLowerCase() : 'none';
  const marker = {
    type: meta.arrow === 'open' ? MarkerType.Arrow : MarkerType.ArrowClosed,
    color: stroke,
  };

  const animated = meta.animated === true || meta.pulse === true;

  return {
    style: { stroke, strokeWidth },
    markerStart: BACKWARD_DIRECTIONS.has(direction) ? marker : undefined,
    markerEnd: FORWARD_DIRECTIONS.has(direction) ? marker : undefined,
    animated,
    // Kept representable for the sibling external pulse-trigger task; the class
    // adds a subtle stroke pulse on top of React Flow's native dash animation.
    className: animated ? 'rf-edge-pulse' : undefined,
  };
}

// Session-local focus (task-session-focus-dimming-controls): composition
// rule for an edge's rendered stroke-opacity.
//
// `edgeIntensity` (0-1, session-global) is the baseline every non-dimmed
// edge renders at. A dimmed edge (a per-object override — the edge itself,
// or incident to a dimmed node) always renders *below* that baseline rather
// than at an independent fixed value, so raising the global baseline back
// up does not make a deliberately-dimmed edge outshine the rest.
// DIMMED_EDGE_OPACITY_CEILING caps how prominent a dimmed edge can ever get
// even at full intensity; ACCESSIBLE_MIN_EDGE_OPACITY floors it so it never
// disappears outright (selection/hover CSS overrides both floors again —
// see GraphCanvas.css's `.selected`/`:hover` rules, the "selection and
// hover always win" half of this composition).
export const DIMMED_EDGE_OPACITY_CEILING = 0.25;
export const ACCESSIBLE_MIN_EDGE_OPACITY = 0.12;

/**
 * Resolve one edge's rendered stroke-opacity from the session's global
 * `edgeIntensity` baseline and whether this particular edge is dimmed.
 * Pure — exported for unit testing (mirrors resolveEdgeVisuals's contract).
 */
export function resolveEdgeOpacity(edgeIntensity, isDimmed) {
  const intensity = Number.isFinite(edgeIntensity) ? Math.max(0, Math.min(1, edgeIntensity)) : 1;
  if (!isDimmed) return intensity;
  // The accessibility floor must never exceed the baseline itself: the UI
  // slider keeps edgeIntensity at 0.2+, but MCP/a foreign session document
  // can set it anywhere in [0,1] (see edge_intensity_set's backend clamp).
  // Without capping the floor at `intensity`, a baseline below the floor
  // (e.g. 0.05) would make a *dimmed* edge render more opaque than the
  // "normal" edges around it — the opposite of what dimming means.
  const floor = Math.min(ACCESSIBLE_MIN_EDGE_OPACITY, intensity);
  return Math.max(floor, Math.min(intensity, DIMMED_EDGE_OPACITY_CEILING));
}

// Edge labels sit along the edge, muted next to node text: below this zoom
// they are unreadable clutter and are not drawn, and at rest they render at
// EDGE_LABEL_OPACITY (hover/selection restore full opacity, GraphCanvas.css).
export const EDGE_LABEL_MIN_ZOOM = 0.6;
export const EDGE_LABEL_OPACITY = 0.6;

/**
 * Resting opacity of an edge's label: muted, and never brighter than the
 * edge's own stroke, so a dimmed edge does not keep a bright label.
 */
export function resolveEdgeLabelOpacity(strokeOpacity) {
  const stroke = Number.isFinite(strokeOpacity) ? strokeOpacity : 1;
  return Math.min(EDGE_LABEL_OPACITY, stroke);
}

// Lazy loading thresholds
export const LAZY_LOAD_THRESHOLD = 200;
export const INITIAL_LOAD_COUNT = 100;

// Node dimensions
export const NODE_WIDTH = 200;
export const NODE_HEIGHT = 100;
