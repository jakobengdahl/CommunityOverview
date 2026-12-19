// covers: packages/ui-graph-canvas/src/utils/placement.js
import { describe, it, expect } from 'vitest';
import {
  DEFAULT_CARD_SIZE,
  PLACEMENT_GAP,
  boundingRect,
  freeModelRect,
  placeNearAnchor,
  resolveGroupPlacement,
  revealViewport,
} from '../src/utils/placement';

const card = (x, y) => ({ x, y, ...DEFAULT_CARD_SIZE });
const ids = (n) => Array.from({ length: n }, (_, i) => ({ id: `n${i}` }));
const overlaps = (a, b, gap = 0) =>
  a.x - gap < b.x + b.width &&
  b.x - gap < a.x + a.width &&
  a.y - gap < b.y + b.height &&
  b.y - gap < a.y + a.height;
const centreDistance = (r, anchor) =>
  Math.hypot(
    r.x + r.width / 2 - (anchor.x + anchor.width / 2),
    r.y + r.height / 2 - (anchor.y + anchor.height / 2)
  );

// A dense 14×14 block of cards (196) with the anchor in the middle of it.
const crowd = [];
for (let i = 0; i < 14; i++) for (let j = 0; j < 14; j++) crowd.push(card(i * 300, j * 180));
const crowdAnchor = crowd[7 * 14 + 7];

describe('placeNearAnchor', () => {
  it("sizes a new card at a CustomNode card's largest outer size", () => {
    // CustomNode.css: max-width 250px; a three-line label, two-line summary and
    // the type band stay under 150px.
    expect(DEFAULT_CARD_SIZE.width).toBeGreaterThanOrEqual(250);
    expect(DEFAULT_CARD_SIZE.height).toBeGreaterThanOrEqual(145);
  });

  // A tall shaped card (sizeOf) among default cards.
  const tall = { width: 240, height: 420 };
  it.each([
    ['default-size cards', null],
    ['cards of their own size', (n) => (n.id.endsWith('3') ? tall : null)],
  ])('overlaps no existing card and no other new card, gap included, for %s', (_, sizeOf) => {
    const newNodes = ids(30);
    const placed = placeNearAnchor({ newNodes, existing: crowd, anchor: crowdAnchor, sizeOf });
    const rects = newNodes.map(({ id }) => ({
      ...placed.get(id),
      ...(sizeOf?.({ id }) || DEFAULT_CARD_SIZE),
    }));
    expect(rects).toHaveLength(30);
    rects.forEach((r, i) => {
      expect(crowd.some((c) => overlaps(r, c, PLACEMENT_GAP - 1))).toBe(false);
      rects.slice(i + 1).forEach((o) => expect(overlaps(r, o, PLACEMENT_GAP - 1)).toBe(false));
    });
  });

  it('keeps a few cards in the first ring and many within a few rings of the anchor', () => {
    const anchor = card(0, 0);
    const few = placeNearAnchor({ newNodes: ids(6), existing: [anchor], anchor });
    // The first ring's corner: one card plus the gap clear of the anchor.
    const firstRing = Math.hypot(
      DEFAULT_CARD_SIZE.width + PLACEMENT_GAP,
      DEFAULT_CARD_SIZE.height + PLACEMENT_GAP
    );
    [...few.values()].forEach((p) =>
      expect(centreDistance(card(p.x, p.y), anchor)).toBeLessThanOrEqual(firstRing + 1)
    );
    const many = placeNearAnchor({ newNodes: ids(40), existing: [anchor], anchor });
    [...many.values()].forEach((p) =>
      expect(centreDistance(card(p.x, p.y), anchor)).toBeLessThanOrEqual(4 * firstRing)
    );
  });

  it('grows toward the open side, away from the cards crowding the anchor', () => {
    const anchor = card(0, 0);
    // A wall of cards to the anchor's left.
    const wall = [-1, 0, 1].map((k) => card(-260, k * 140));
    const placed = placeNearAnchor({ newNodes: ids(3), existing: [anchor, ...wall], anchor });
    [...placed.values()].forEach((p) => expect(p.x).toBeGreaterThan(anchor.x));
  });

  it('is deterministic and leaves the existing rects untouched', () => {
    const existing = crowd.map((r) => ({ ...r }));
    const args = { newNodes: ids(12), existing, anchor: crowdAnchor };
    const first = placeNearAnchor(args);
    expect(placeNearAnchor(args)).toEqual(first);
    expect(existing).toEqual(crowd);
    expect([...first.keys()]).toEqual(ids(12).map((n) => n.id));
  });
});

describe('resolveGroupPlacement', () => {
  const resolved = (cards, existing) => {
    const placed = resolveGroupPlacement({ cards, existing });
    return cards.map((c) => ({ ...c, ...placed.get(c.id) }));
  };
  const clearOfAll = (rects, existing) =>
    rects.forEach((r, i) => {
      existing.forEach((e) => expect(overlaps(r, e, PLACEMENT_GAP - 1)).toBe(false));
      rects.slice(i + 1).forEach((o) => expect(overlaps(r, o, PLACEMENT_GAP - 1)).toBe(false));
    });

  it('separates new cards the assistant stacked on one spot, the first keeping it', () => {
    const anchor = card(0, 0);
    const stacked = ['a', 'b', 'c'].map((id) => ({ id, ...card(0, 400) }));
    const rects = resolved(stacked, [anchor]);
    expect(rects[0]).toMatchObject({ x: 0, y: 400 });
    clearOfAll(rects, [anchor]);
  });

  it('moves an arrangement that covers an existing card as one group, keeping its shape', () => {
    const existing = [card(0, 0), card(300, 0)];
    // A row of two assistant cards laid right over the existing pair.
    const row = [
      { id: 'a', ...card(10, 20) },
      { id: 'b', ...card(310, 20) },
    ];
    const rects = resolved(row, existing);
    clearOfAll(rects, existing);
    expect(rects[1].x - rects[0].x).toBe(300);
    expect(rects[1].y - rects[0].y).toBe(0);
    expect(existing).toEqual([card(0, 0), card(300, 0)]);
  });
});

describe('revealViewport', () => {
  const pane = { width: 1200, height: 800 };
  // Toolbar on the left, header on top, chat panel on the right.
  const insets = { top: 80, right: 404, bottom: 0, left: 128 };
  const freeScreen = { x: 128, y: 80, width: 1200 - 128 - 404, height: 720 };
  const toScreen = (r, vp) => ({
    x: r.x * vp.zoom + vp.x,
    y: r.y * vp.zoom + vp.y,
    width: r.width * vp.zoom,
    height: r.height * vp.zoom,
  });
  const inside = (r, outer) =>
    r.x >= outer.x - 0.01 &&
    r.y >= outer.y - 0.01 &&
    r.x + r.width <= outer.x + outer.width + 0.01 &&
    r.y + r.height <= outer.y + outer.height + 0.01;

  it('pans, at the same zoom, cards hidden behind the chat panel into the free area', () => {
    const viewport = { x: 0, y: 0, zoom: 1 };
    const target = boundingRect([card(700, 300), card(900, 300)]);
    const next = revealViewport({ viewport, pane, insets, target });
    expect(next.zoom).toBe(1);
    expect(inside(toScreen(target, next), freeScreen)).toBe(true);
  });

  it('keeps the cards in the free strip of a narrow window with the drawer and chat open', () => {
    const narrow = { width: 900, height: 800 };
    const wide = { top: 80, right: 404, bottom: 0, left: 408 };
    const strip = { x: 408, y: 80, width: 900 - 408 - 404, height: 720 };
    const target = boundingRect([card(0, 300), card(0, 500)]);
    const next = revealViewport({
      viewport: { x: 0, y: 0, zoom: 1 },
      pane: narrow,
      insets: wide,
      target,
    });
    expect(inside(toScreen(target, next), strip)).toBe(true);
  });

  it('zooms out, never in, when the cards do not fit at the current zoom', () => {
    const viewport = { x: 0, y: 0, zoom: 1 };
    const target = boundingRect([card(-2000, 0), card(2000, 900)]);
    const next = revealViewport({ viewport, pane, insets, target });
    expect(next.zoom).toBeLessThan(1);
    expect(inside(toScreen(target, next), freeScreen)).toBe(true);
    const small = revealViewport({ viewport: { x: 0, y: 0, zoom: 0.5 }, pane, insets, target });
    expect(small.zoom).toBeLessThanOrEqual(0.5);
  });

  it('leaves the camera alone when the cards are already in the free area', () => {
    const viewport = { x: 0, y: 0, zoom: 1 };
    expect(revealViewport({ viewport, pane, insets, target: card(300, 300) })).toBeNull();
  });

  it('a free model rect is the view minus the chrome', () => {
    expect(freeModelRect({ x: -100, y: 0, zoom: 2 }, pane, insets)).toEqual({
      x: 114,
      y: 40,
      width: freeScreen.width / 2,
      height: 360,
    });
  });
});
