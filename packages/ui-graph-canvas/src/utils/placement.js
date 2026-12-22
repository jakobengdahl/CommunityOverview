/**
 * Placement of cards added to a canvas that already has a layout (expand,
 * assistant additions, search), and the camera move that reveals them.
 *
 * All geometry is in model space with rects as `{x, y, width, height}`
 * (top-left based, like ReactFlow positions). Pure and deterministic: the same
 * inputs always give the same positions, so every viewer of a shared session
 * agrees once the positions are sent along with the add.
 */

// The largest outer size of a CustomNode card, used before ReactFlow has
// measured one: CustomNode.css caps it at 250px wide and clamps the label to
// three lines and the summary to two, which with the type band comes to under
// 150px tall. Placing at the cap keeps a card clear however long its text.
export const DEFAULT_CARD_SIZE = { width: 250, height: 150 };
// Clear space kept between a placed card and any other card.
export const PLACEMENT_GAP = 40;
// Hard stop for the ring search; far beyond what ~200 cards ever need.
const MAX_RINGS = 60;
const HASH_CELL = 256;

const centreOf = (r) => ({ x: r.x + r.width / 2, y: r.y + r.height / 2 });

export function intersects(a, b) {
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
 * Candidate card centres on the rectangle of half-sizes `a`, `b` centred on
 * the origin, each with its distance along the perimeter from the right
 * middle, clockwise on screen (y down). Each side is sampled every quarter
 * card step from both of its corners, so whole cards fit edge to edge from
 * either corner; neighbouring candidates overlap and the collision test thins
 * them out, which packs a ring tighter than a fixed slot count would.
 */
function ringPoints(a, b, stepX, stepY) {
  const perimeter = 4 * (a + b);
  const sides = [
    // [start offset from the right middle, length, sample step, point at d]
    [-b, 2 * b, stepY, (d) => ({ x: a, y: -b + d })],
    [b, 2 * a, stepX, (d) => ({ x: a - d, y: b })],
    [b + 2 * a, 2 * b, stepY, (d) => ({ x: -a, y: b - d })],
    [3 * b + 2 * a, 2 * a, stepX, (d) => ({ x: -a + d, y: -b })],
  ];
  const points = new Map();
  for (const [start, length, step, at] of sides) {
    const ds = [length / 2];
    for (let d = 0; d <= length + 1e-9; d += step / 4) ds.push(d, length - d);
    for (const d of ds) {
      const p = at(d);
      const key = `${Math.round(p.x * 100)},${Math.round(p.y * 100)}`;
      if (!points.has(key)) {
        points.set(key, { ...p, along: (((start + d) % perimeter) + perimeter) % perimeter });
      }
    }
  }
  return [...points.values()];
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
 * @param {Function} [params.sizeOf]  `(node) => size | null`, a card's own size
 *   when it is known before it is drawn (a node shape); null for `size`.
 * @param {number} [params.gap]  Clear space around each new card.
 * @returns {Map<string, {x: number, y: number}>} id → top-left position.
 */
export function placeNearAnchor({
  newNodes,
  existing = [],
  anchor,
  visibleRect = null,
  size = DEFAULT_CARD_SIZE,
  sizeOf = null,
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

  const pending = [...new Map(newNodes.map((n) => [n.id, n])).values()];
  const sizes = pending.map((n) => sizeOf?.(n) || size);
  // Rings are spaced for the largest card, so no ring is too tight for any.
  const ringSize = {
    width: Math.max(...sizes.map((s) => s.width)),
    height: Math.max(...sizes.map((s) => s.height)),
  };
  const centre = centreOf(anchor);
  const stepX = ringSize.width + gap;
  const stepY = ringSize.height + gap;
  const preferred = openDirection(centre, existing, visibleRect, 3 * stepX);

  let next = 0;
  for (let ring = 0; ring < MAX_RINGS && next < pending.length; ring++) {
    // The ring is where a card's centre sits `gap` (plus whole card steps)
    // clear of the anchor's box on every side, corners included.
    const a = anchor.width / 2 + ringSize.width / 2 + gap + ring * stepX;
    const b = anchor.height / 2 + ringSize.height / 2 + gap + ring * stepY;
    const slots = [];
    for (const p of ringPoints(a, b, stepX, stepY)) {
      const point = { x: centre.x + p.x, y: centre.y + p.y };
      const ringRect = {
        x: point.x - ringSize.width / 2,
        y: point.y - ringSize.height / 2,
        ...ringSize,
      };
      const hidden = visibleRect && !contains(visibleRect, ringRect) ? Math.PI : 0;
      const score = angularDistance(Math.atan2(p.y, p.x), preferred) + hidden;
      slots.push({ point, score, along: p.along });
    }
    slots.sort((p, q) => p.score - q.score || p.along - q.along);
    for (const { point } of slots) {
      if (next >= pending.length) break;
      const own = sizes[next];
      const rect = {
        x: point.x - own.width / 2,
        y: point.y - own.height / 2,
        width: own.width,
        height: own.height,
      };
      if (occupancy.hits(grow(rect))) continue;
      occupancy.add(rect);
      result.set(pending[next].id, { x: rect.x, y: rect.y });
      next += 1;
    }
  }
  return result;
}

/**
 * Positions for new cards that arrive with a layout of their own (an
 * assistant's arrangement), clear of `existing`: the group first shifts as a
 * whole, by the smallest step that frees it of every existing card (a shift
 * that keeps it inside `visibleRect` winning on the same ring), so it keeps
 * its arrangement; then each card that still overlaps a card, existing or
 * new, moves alone to the nearest free spot around where it was meant to be.
 * Existing cards are never moved.
 *
 * @param {Object} params
 * @param {Array<Object>} params.cards  `{id, x, y, width, height}` per new card,
 *   in order: a card keeps its spot over a later one stacked on it.
 * @param {Array<Object>} params.existing  Rects of the cards already drawn.
 * @param {Object} [params.visibleRect]  The model rect the viewer sees.
 * @param {number} [params.gap]  Clear space around each card.
 * @returns {Map<string, {x: number, y: number}>} id → top-left, every card.
 */
export function resolveGroupPlacement({
  cards,
  existing = [],
  visibleRect = null,
  gap = PLACEMENT_GAP,
}) {
  const result = new Map();
  if (!cards?.length) return result;
  const margin = gap - 0.5;
  const grow = (r) => ({
    x: r.x - margin,
    y: r.y - margin,
    width: r.width + 2 * margin,
    height: r.height + 2 * margin,
  });
  const occupancy = createOccupancy();
  existing.forEach((r) => occupancy.add(r));

  // Offsets on square rings of half a card step, nearest ring first.
  const halfX = (Math.max(...cards.map((c) => c.width)) + gap) / 2;
  const halfY = (Math.max(...cards.map((c) => c.height)) + gap) / 2;
  const box = boundingRect(cards);
  const clear = (dx, dy) =>
    cards.every((c) => !occupancy.hits(grow({ ...c, x: c.x + dx, y: c.y + dy })));
  let offset = { dx: 0, dy: 0 };
  search: for (let ring = 0; ring < MAX_RINGS; ring++) {
    const candidates = [];
    for (let i = -ring; i <= ring; i++) {
      for (let j = -ring; j <= ring; j++) {
        if (Math.max(Math.abs(i), Math.abs(j)) !== ring) continue;
        const dx = i * halfX;
        const dy = j * halfY;
        const shown =
          !visibleRect || contains(visibleRect, { ...box, x: box.x + dx, y: box.y + dy });
        candidates.push({ dx, dy, score: (shown ? 0 : 1e9) + Math.hypot(dx, dy) });
      }
    }
    candidates.sort((p, q) => p.score - q.score);
    for (const c of candidates) {
      if (clear(c.dx, c.dy)) {
        offset = c;
        break search;
      }
    }
  }

  const occupied = [...existing];
  for (const card of cards) {
    const rect = {
      x: card.x + offset.dx,
      y: card.y + offset.dy,
      width: card.width,
      height: card.height,
    };
    let pos = { x: rect.x, y: rect.y };
    if (occupancy.hits(grow(rect))) {
      pos =
        placeNearAnchor({
          newNodes: [{ id: card.id }],
          existing: occupied,
          anchor: rect,
          visibleRect,
          size: { width: card.width, height: card.height },
          gap,
        }).get(card.id) || pos;
    }
    const placed = { ...pos, width: card.width, height: card.height };
    occupancy.add(placed);
    occupied.push(placed);
    result.set(card.id, pos);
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
 * screen px per side), however narrow: in a small window with the drawer and
 * chat open it is a thin strip, and cards shown anywhere else sit under the
 * chrome. The whole pane only when the chrome covers an axis entirely.
 */
function freeScreenRect(pane, insets) {
  const left = insets?.left || 0;
  const top = insets?.top || 0;
  const right = pane.width - (insets?.right || 0);
  const bottom = pane.height - (insets?.bottom || 0);
  if (right - left < 1 || bottom - top < 1) {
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

// The lowest zoom a reveal zooms out to: below it card text is too small to
// read. A camera already further out is left there, never zoomed in.
export const READABLE_MIN_ZOOM = 0.6;

const fitsIn = (r, width, height) => r.width <= width + 1e-6 && r.height <= height + 1e-6;

/**
 * The smallest camera change that shows the `anchor` rect and the `cards` that
 * were added near it inside the pane's free area, with `padding` screen px
 * around them. At the current zoom when they fit: only a pan, or nothing when
 * they are already in view. Otherwise it zooms out only as far as needed and
 * never below `minZoom`, keeping the anchor where it is on screen as far as
 * possible. When not all of them fit even then, it shows the anchor and as
 * many of the cards nearest to it as fit. Never zooms in.
 *
 * @returns {{ viewport: Object|null, offscreen: number }} the new viewport
 *   (null to leave the camera alone) and how many `cards` stay out of view.
 */
export function revealViewport({
  viewport,
  pane,
  insets,
  anchor = null,
  cards = [],
  padding = 40,
  minZoom = READABLE_MIN_ZOOM,
}) {
  const all = anchor ? [anchor, ...cards] : cards;
  if (
    !all.length ||
    !viewport ||
    !(viewport.zoom > 0) ||
    !(pane?.width > 0) ||
    !(pane?.height > 0)
  ) {
    return { viewport: null, offscreen: 0 };
  }
  const free = freeScreenRect(pane, insets);
  // A thin free strip keeps at most a quarter of itself as padding, so the
  // cards still get most of it.
  padding = Math.min(padding, free.width / 4, free.height / 4);
  const room = { width: free.width - 2 * padding, height: free.height - 2 * padding };
  const whole = boundingRect(all);
  const fit = Math.min(
    room.width / Math.max(whole.width, 1),
    room.height / Math.max(whole.height, 1)
  );
  let zoom = Math.min(viewport.zoom, Math.max(fit, minZoom));
  const roomModel = { width: room.width / zoom, height: room.height / zoom };

  // What is kept in view: everything when it fits, else the anchor and the
  // cards nearest to it, as many as fit together.
  let kept = all;
  if (!fitsIn(whole, roomModel.width, roomModel.height)) {
    const c = centreOf(anchor || cards[0]);
    const byDistance = cards
      .map((r) => ({ r, d: Math.hypot(centreOf(r).x - c.x, centreOf(r).y - c.y) }))
      .sort((p, q) => p.d - q.d)
      .map(({ r }) => r);
    kept = anchor ? [anchor] : [byDistance.shift()];
    for (const r of byDistance) {
      if (fitsIn(boundingRect([...kept, r]), roomModel.width, roomModel.height)) kept.push(r);
    }
  }
  const target = boundingRect(kept);
  if (kept !== all) {
    // The kept cards were chosen at the floor; zoom out only as far as they need.
    const keptFit = Math.min(
      room.width / Math.max(target.width, 1),
      room.height / Math.max(target.height, 1)
    );
    zoom = Math.min(viewport.zoom, Math.max(keptFit, minZoom));
  }

  // Zoom about the anchor so it stays put on screen, then pan as little as
  // needed; a target larger than the room (one huge anchor) is centred.
  const focal = centreOf(anchor || target);
  const sx = focal.x * viewport.zoom + viewport.x;
  const sy = focal.y * viewport.zoom + viewport.y;
  let x = sx - focal.x * zoom;
  let y = sy - focal.y * zoom;
  const panAxis = (start, length, freeStart, freeLength) => {
    const lo = start - padding;
    const size = length + 2 * padding;
    if (size > freeLength) return freeStart + (freeLength - size) / 2 - lo;
    if (lo < freeStart) return freeStart - lo;
    if (lo + size > freeStart + freeLength) return freeStart + freeLength - (lo + size);
    return 0;
  };
  x += panAxis(target.x * zoom + x, target.width * zoom, free.x, free.width);
  y += panAxis(target.y * zoom + y, target.height * zoom, free.y, free.height);

  const seen = freeModelRect({ x, y, zoom }, pane, insets);
  const offscreen = cards.filter((r) => !contains(seen, r)).length;
  const moved =
    zoom !== viewport.zoom || Math.abs(x - viewport.x) >= 0.5 || Math.abs(y - viewport.y) >= 0.5;
  return { viewport: moved ? { x, y, zoom } : null, offscreen };
}
