/**
 * Placement of cards added to a canvas that already has a layout (expand,
 * assistant additions, search), and the camera move that reveals them.
 *
 * All geometry is in model space with rects as `{x, y, width, height}`
 * (top-left based, like ReactFlow positions). Pure and deterministic: the same
 * inputs always give the same positions, so every viewer of a shared session
 * agrees once the positions are sent along with the add.
 */

// A card's outer size before ReactFlow has measured it (CustomNode is
// 150–250px wide and roughly a hundred tall).
export const DEFAULT_CARD_SIZE = { width: 220, height: 100 };
// Clear space kept between a placed card and any other card.
export const PLACEMENT_GAP = 40;
// Hard stop for the ring search; far beyond what ~200 cards ever need.
const MAX_RINGS = 60;
const HASH_CELL = 256;

const centreOf = (r) => ({ x: r.x + r.width / 2, y: r.y + r.height / 2 });

function intersects(a, b) {
  return a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
}

function contains(outer, r) {
  return (
    r.x >= outer.x &&
    r.y >= outer.y &&
    r.x + r.width <= outer.x + outer.width &&
    r.y + r.height <= outer.y + outer.height
  );
}

/** Spatial hash of occupied rects, so each collision test looks at a few cells. */
function createOccupancy() {
  const cells = new Map();
  const keysFor = (r, fn) => {
    const x0 = Math.floor(r.x / HASH_CELL);
    const x1 = Math.floor((r.x + r.width) / HASH_CELL);
    const y0 = Math.floor(r.y / HASH_CELL);
    const y1 = Math.floor((r.y + r.height) / HASH_CELL);
    // Numeric keys: unique while a canvas spans fewer than ~1e5 cells a side.
    for (let cx = x0; cx <= x1; cx++) for (let cy = y0; cy <= y1; cy++) fn(cx * 100003 + cy);
  };
  return {
    add(r) {
      keysFor(r, (k) => {
        if (!cells.has(k)) cells.set(k, []);
        cells.get(k).push(r);
      });
    },
    hits(r) {
      let hit = false;
      keysFor(r, (k) => {
        if (!hit) hit = (cells.get(k) || []).some((o) => intersects(o, r));
      });
      return hit;
    },
  };
}

/**
 * The direction (radians) the anchor's open side faces: away from the cards
 * crowding it, nudged toward the middle of the visible area so a card near the
 * edge of the view grows inward. 0 (to the right) when nothing tips it.
 */
function openDirection(anchorCentre, existing, visibleRect, reach) {
  let vx = 0;
  let vy = 0;
  for (const r of existing) {
    const c = centreOf(r);
    const dx = c.x - anchorCentre.x;
    const dy = c.y - anchorCentre.y;
    const d = Math.hypot(dx, dy);
    if (d < 1 || d > reach) continue;
    // Nearer cards push harder; the weight is 1 at the anchor and 0 at `reach`.
    const w = (reach - d) / reach;
    vx -= (dx / d) * w;
    vy -= (dy / d) * w;
  }
  if (visibleRect) {
    const c = centreOf(visibleRect);
    const dx = c.x - anchorCentre.x;
    const dy = c.y - anchorCentre.y;
    const d = Math.hypot(dx, dy);
    if (d > 1) {
      vx += (dx / d) * 0.5;
      vy += (dy / d) * 0.5;
    }
  }
  return Math.hypot(vx, vy) < 1e-6 ? 0 : Math.atan2(vy, vx);
}

const angularDistance = (a, b) => {
  const d = Math.abs(a - b) % (2 * Math.PI);
  return d > Math.PI ? 2 * Math.PI - d : d;
};

/**
 * The point `distance` along the perimeter of a rectangle of half-sizes `a`,
 * `b` centred on the origin, starting at its right middle and going clockwise
 * on screen (y down).
 */
function alongRectangle(distance, a, b) {
  const sides = [
    [b, (d) => ({ x: a, y: d })],
    [2 * a, (d) => ({ x: a - d, y: b })],
    [2 * b, (d) => ({ x: -a, y: b - d })],
    [2 * a, (d) => ({ x: -a + d, y: -b })],
    [b, (d) => ({ x: a, y: -b + d })],
  ];
  let d = distance;
  for (const [length, at] of sides) {
    if (d <= length) return at(d);
    d -= length;
  }
  return { x: a, y: 0 };
}

/**
 * Positions for `newNodes` on rectangular rings around `anchor`, nearest ring
 * first and, within a ring, starting from the anchor's open side, so a few
 * cards form an arc facing free space and more cards fill further rings.
 * A slot is taken only if the card, grown by `gap`, overlaps no existing card
 * and no card placed before it. Existing cards are never moved.
 *
 * @param {Object} params
 * @param {Array<{id: string}>} params.newNodes  Cards to place, in order.
 * @param {Array<Object>} params.existing  Rects of the cards already drawn.
 * @param {Object} params.anchor  Rect (or a zero-size point) to place around.
 * @param {Object} [params.visibleRect]  The model rect the viewer sees; slots
 *   inside it win over slots on the same ring outside it.
 * @param {Object} [params.size]  Size of a new card.
 * @param {number} [params.gap]  Clear space around each new card.
 * @returns {Map<string, {x: number, y: number}>} id → top-left position.
 */
export function placeNearAnchor({
  newNodes,
  existing = [],
  anchor,
  visibleRect = null,
  size = DEFAULT_CARD_SIZE,
  gap = PLACEMENT_GAP,
}) {
  const result = new Map();
  if (!newNodes?.length || !anchor) return result;
  const occupancy = createOccupancy();
  // Half a pixel short of `gap`, so a slot exactly `gap` away is not refused
  // over floating-point noise.
  const margin = gap - 0.5;
  const grow = (r) => ({
    x: r.x - margin,
    y: r.y - margin,
    width: r.width + 2 * margin,
    height: r.height + 2 * margin,
  });
  existing.forEach((r) => occupancy.add(r));
  // The anchor is usually one of `existing`; adding it again keeps a point
  // anchor's spot clear as well.
  if (anchor.width > 0 && anchor.height > 0) occupancy.add(anchor);

  const centre = centreOf(anchor);
  const stepX = size.width + gap;
  const stepY = size.height + gap;
  const preferred = openDirection(centre, existing, visibleRect, 3 * stepX);

  const pending = [...new Map(newNodes.map((n) => [n.id, n])).values()];
  let next = 0;
  for (let ring = 0; ring < MAX_RINGS && next < pending.length; ring++) {
    // The ring is where a card's centre sits `gap` (plus whole card steps)
    // clear of the anchor's box on every side, corners included.
    const a = anchor.width / 2 + size.width / 2 + gap + ring * stepX;
    const b = anchor.height / 2 + size.height / 2 + gap + ring * stepY;
    const perimeter = 4 * (a + b);
    // Oversampled: neighbouring slots overlap and the collision test thins
    // them out, which packs a ring tighter than a fixed slot count would.
    const count = Math.ceil(perimeter / (stepY / 4));
    const slots = [];
    for (let i = 0; i < count; i++) {
      const p = alongRectangle((perimeter * i) / count, a, b);
      const rect = {
        x: centre.x + p.x - size.width / 2,
        y: centre.y + p.y - size.height / 2,
        width: size.width,
        height: size.height,
      };
      const hidden = visibleRect && !contains(visibleRect, rect) ? Math.PI : 0;
      const score = angularDistance(Math.atan2(p.y, p.x), preferred) + hidden;
      slots.push({ rect, score, i });
    }
    slots.sort((p, q) => p.score - q.score || p.i - q.i);
    for (const { rect } of slots) {
      if (next >= pending.length) break;
      if (occupancy.hits(grow(rect))) continue;
      occupancy.add(rect);
      result.set(pending[next].id, { x: rect.x, y: rect.y });
      next += 1;
    }
  }
  return result;
}

/** The smallest rect holding every rect in `rects`, or null for none. */
export function boundingRect(rects) {
  if (!rects.length) return null;
  const x0 = Math.min(...rects.map((r) => r.x));
  const y0 = Math.min(...rects.map((r) => r.y));
  const x1 = Math.max(...rects.map((r) => r.x + r.width));
  const y1 = Math.max(...rects.map((r) => r.y + r.height));
  return { x: x0, y: y0, width: x1 - x0, height: y1 - y0 };
}

/**
 * The screen rect of a `pane` not covered by floating chrome (`insets`, in
 * screen px per side). The whole pane when the insets would leave too little.
 */
function freeScreenRect(pane, insets) {
  const left = insets?.left || 0;
  const top = insets?.top || 0;
  const right = pane.width - (insets?.right || 0);
  const bottom = pane.height - (insets?.bottom || 0);
  if (right - left < 120 || bottom - top < 120) {
    return { x: 0, y: 0, width: pane.width, height: pane.height };
  }
  return { x: left, y: top, width: right - left, height: bottom - top };
}

/** The model rect a viewer sees of the pane outside the chrome, or null. */
export function freeModelRect(viewport, pane, insets) {
  if (!viewport || !(viewport.zoom > 0) || !(pane?.width > 0) || !(pane?.height > 0)) return null;
  const s = freeScreenRect(pane, insets);
  return {
    x: (s.x - viewport.x) / viewport.zoom,
    y: (s.y - viewport.y) / viewport.zoom,
    width: s.width / viewport.zoom,
    height: s.height / viewport.zoom,
  };
}

/**
 * The smallest camera change that shows `target` (a model rect) inside the
 * pane's free area with `padding` screen px around it: a pan when it fits at
 * the current zoom, otherwise a zoom out centred on it. Never zooms in.
 * Null when the target is already in view, or the inputs are unusable.
 */
export function revealViewport({ viewport, pane, insets, target, padding = 40, minZoom = 0.1 }) {
  if (!target || !viewport || !(viewport.zoom > 0) || !(pane?.width > 0) || !(pane?.height > 0)) {
    return null;
  }
  const free = freeScreenRect(pane, insets);
  const { zoom } = viewport;
  const left = target.x * zoom + viewport.x - padding;
  const top = target.y * zoom + viewport.y - padding;
  const width = target.width * zoom + 2 * padding;
  const height = target.height * zoom + 2 * padding;

  if (width <= free.width && height <= free.height) {
    let dx = 0;
    let dy = 0;
    if (left < free.x) dx = free.x - left;
    else if (left + width > free.x + free.width) dx = free.x + free.width - (left + width);
    if (top < free.y) dy = free.y - top;
    else if (top + height > free.y + free.height) dy = free.y + free.height - (top + height);
    if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) return null;
    return { x: viewport.x + dx, y: viewport.y + dy, zoom };
  }

  const fit = Math.min(
    (free.width - 2 * padding) / Math.max(target.width, 1),
    (free.height - 2 * padding) / Math.max(target.height, 1)
  );
  const nextZoom = Math.max(minZoom, Math.min(zoom, fit));
  const c = centreOf(target);
  return {
    x: free.x + free.width / 2 - c.x * nextZoom,
    y: free.y + free.height / 2 - c.y * nextZoom,
    zoom: nextZoom,
  };
}
