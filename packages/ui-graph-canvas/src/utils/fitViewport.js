// Highest zoom a fit may choose: a single card is shown at its natural size
// instead of being blown up to fill the screen.
export const FIT_MAX_ZOOM = 1;

// The narrowest strip a fit frames into. When the host's chrome would leave
// less, its insets on that axis shrink in proportion until this much is left,
// so the cards stay as clear of the chrome as the canvas allows.
const MIN_VISIBLE_PX = 120;

// [offset, visible length] along one axis of `size` px with `start`/`end` insets.
function visibleSpan(size, start, end) {
  if (size - start - end >= MIN_VISIBLE_PX) return [start, size - start - end];
  const room = Math.max(size - MIN_VISIBLE_PX, 0);
  const scale = start + end > 0 ? room / (start + end) : 0;
  return [start * scale, size - room];
}

/**
 * The flow-space rectangle around the measured nodes, or null when none is
 * measured yet. Uses `positionAbsolute` so children of a group count where
 * they are drawn.
 */
export function boundsOfNodes(nodes) {
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const node of nodes || []) {
    if (node.hidden || !node.width || !node.height) continue;
    const { x, y } = node.positionAbsolute || node.position || {};
    if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
    minX = Math.min(minX, x);
    minY = Math.min(minY, y);
    maxX = Math.max(maxX, x + node.width);
    maxY = Math.max(maxY, y + node.height);
  }
  if (minX === Infinity) return null;
  return { x: minX, y: minY, width: maxX - minX, height: maxY - minY };
}

/**
 * Whether a measured fit has to wait: no node is shown yet, or a shown one has
 * no measured size, so a fit now would frame only part of the canvas.
 */
export function awaitingMeasure(nodes) {
  const shown = (nodes || []).filter((n) => !n.hidden);
  return shown.length === 0 || shown.some((n) => !n.width || !n.height);
}

/**
 * The viewport that frames `bounds` inside the part of a `width` x `height`
 * canvas that `insets` ({ top, right, bottom, left } px) leave uncovered.
 * `padding` is a fraction of the bounds, as in ReactFlow's fitView.
 */
export function viewportForVisibleArea(
  bounds,
  { width, height, insets, padding = 0.1, minZoom = 0.1, maxZoom = FIT_MAX_ZOOM }
) {
  const { top = 0, right = 0, bottom = 0, left = 0 } = insets || {};
  const [offsetX, visibleW] = visibleSpan(width, left, right);
  const [offsetY, visibleH] = visibleSpan(height, top, bottom);
  const xZoom = visibleW / Math.max(bounds.width * (1 + padding), 1);
  const yZoom = visibleH / Math.max(bounds.height * (1 + padding), 1);
  const zoom = Math.min(Math.max(Math.min(xZoom, yZoom), minZoom), maxZoom);
  const centerX = bounds.x + bounds.width / 2;
  const centerY = bounds.y + bounds.height / 2;
  return {
    x: offsetX + visibleW / 2 - centerX * zoom,
    y: offsetY + visibleH / 2 - centerY * zoom,
    zoom,
  };
}
