/**
 * Where a card's hover tooltip opens: on the side of the card with free space,
 * so it does not cover the cards around it (often ones just added).
 */

// A card's tooltip opens only after the pointer has rested on it this long.
export const TOOLTIP_DELAY_MS = 600;
// Set on <body> while added cards are being revealed or pulse; no tooltip
// shows meanwhile, as it would cover the cards the user is being shown.
export const REVEALING_BODY_CLASS = 'graph-cards-revealing';
// The tooltip's size before it is drawn: its CSS max-width and a typical
// height with a description.
export const TOOLTIP_ESTIMATE = { width: 350, height: 160 };
const GAP = 8;

const overlapArea = (a, b) =>
  Math.max(0, Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x)) *
  Math.max(0, Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y));

/**
 * The side (`below`, `above`, `right`, `left`) the tooltip of the card at
 * screen rect `card` opens on, and its anchor point `{top, left}` in screen px
 * (the middle of the tooltip edge facing the card). The first side, in that
 * order, whose tooltip box covers no other card in `obstacles` and stays in
 * the `screen` ({width, height}); else the one covering the least.
 */
export function tooltipPlacement(card, obstacles = [], screen = null, size = TOOLTIP_ESTIMATE) {
  const cx = card.left + card.width / 2;
  const cy = card.top + card.height / 2;
  const { width: w, height: h } = size;
  const sides = [
    ['below', { top: card.bottom + GAP, left: cx }, { x: cx - w / 2, y: card.bottom + GAP }],
    ['above', { top: card.top - GAP, left: cx }, { x: cx - w / 2, y: card.top - GAP - h }],
    ['right', { top: cy, left: card.right + GAP }, { x: card.right + GAP, y: cy - h / 2 }],
    ['left', { top: cy, left: card.left - GAP }, { x: card.left - GAP - w, y: cy - h / 2 }],
  ];
  let best = null;
  for (const [side, anchor, origin] of sides) {
    const box = { ...origin, width: w, height: h };
    let cost = obstacles.reduce(
      (sum, o) => sum + overlapArea(box, { x: o.left, y: o.top, width: o.width, height: o.height }),
      0
    );
    if (screen) {
      cost += w * h - overlapArea(box, { x: 0, y: 0, width: screen.width, height: screen.height });
    }
    if (cost === 0) return { side, ...anchor };
    if (!best || cost < best.cost) best = { side, ...anchor, cost };
  }
  return { side: best.side, top: best.top, left: best.left };
}
