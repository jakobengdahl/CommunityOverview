// covers: packages/ui-graph-canvas/src/hooks/useCardPlacer.js
import { describe, it, expect, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import { useCardPlacer } from '../src/hooks/useCardPlacer';

const cardNode = (id, x, y) => ({
  id,
  type: 'custom',
  position: { x, y },
  width: 220,
  height: 100,
});

function setup(initialFlow, { focusActive = false, layout = null, pane = 1000 } = {}) {
  let flow = initialFlow;
  const cardPlacerRef = { current: null };
  const setViewport = vi.fn();
  const ensureDrawn = vi.fn();
  const props = {
    cardPlacerRef,
    getFlowNodes: () => flow,
    getLayoutNodes: layout && (() => layout),
    ensureDrawn,
    getViewport: () => ({ x: 0, y: 0, zoom: 1 }),
    setViewport,
    wrapperRef: { current: { getBoundingClientRect: () => ({ width: pane, height: 800 }) } },
    chromeInsets: { top: 0, right: 400, bottom: 0, left: 0 },
    focusActive,
  };
  const hook = renderHook((p) => useCardPlacer(p), { initialProps: { ...props, nodes: flow } });
  const draw = (next) => {
    flow = next;
    hook.rerender({ ...props, nodes: next });
  };
  return { cardPlacerRef, setViewport, ensureDrawn, draw };
}

const overlaps = (r, o) =>
  r.x < o.x + o.width && o.x < r.x + r.width && r.y < o.y + o.height && o.y < r.y + r.height;

describe('useCardPlacer', () => {
  it('places beside the anchor card and reveals the card once it is drawn', () => {
    const anchor = cardNode('a', 400, 300);
    const { cardPlacerRef, setViewport, draw } = setup([anchor]);
    const positions = cardPlacerRef.current.place([{ id: 'n' }], { anchorIds: ['a'] });
    expect(Math.abs(positions.n.x - 400) + Math.abs(positions.n.y - 300)).toBeLessThan(400);

    cardPlacerRef.current.reveal(['n'], ['a']);
    expect(setViewport).not.toHaveBeenCalled();
    draw([anchor, cardNode('n', 900, 300)]);
    expect(setViewport).toHaveBeenCalledTimes(1);
    const [vp] = setViewport.mock.calls[0];
    // The drawn card (900..1120) ends left of the chat panel's 600px edge.
    expect(1120 * vp.zoom + vp.x).toBeLessThanOrEqual(600);
  });

  it('resolves drawn assistant cards against the other cards only, and frames where they are headed', () => {
    const anchor = cardNode('a', 100, 100);
    // Both new cards are drawn stacked on the anchor, where the assistant put them.
    const { cardPlacerRef, setViewport, draw } = setup([
      anchor,
      cardNode('n1', 100, 100),
      cardNode('n2', 100, 100),
    ]);
    const positions = cardPlacerRef.current.resolve(
      [
        { id: 'n1', x: 100, y: 100 },
        { id: 'n2', x: 100, y: 100 },
      ],
      { ignoreIds: ['n1', 'n2'] }
    );
    const rects = [anchor.position, positions.n1, positions.n2].map((p) => ({
      ...p,
      width: 220,
      height: 100,
    }));
    rects.forEach((r, i) => rects.slice(i + 1).forEach((o) => expect(overlaps(r, o)).toBe(false)));

    // Drawn far right, but on its way into view: the camera stays.
    draw([anchor, cardNode('n1', 3000, 100)]);
    cardPlacerRef.current.reveal(['n1'], [], null, { at: { n1: { x: 300, y: 300 } } });
    expect(setViewport).not.toHaveBeenCalled();
  });

  it('keeps placed-but-undrawn cards clear and reveals every waiting add once drawn', () => {
    const anchor = cardNode('a', 0, 0);
    const { cardPlacerRef, setViewport, draw } = setup([anchor]);
    const placer = cardPlacerRef.current;
    // A second add before the first one's broadcast draws anything.
    const first = placer.place([{ id: 'p' }, { id: 'q' }], { anchorIds: ['a'] });
    const second = placer.place([{ id: 'q' }, { id: 'r' }], { anchorIds: ['a'] });
    expect(second.q).toEqual(first.q);
    const rects = [first.p, first.q, second.r].map((p) => ({ ...p, width: 250, height: 150 }));
    rects.forEach((r, i) => rects.slice(i + 1).forEach((o) => expect(overlaps(r, o)).toBe(false)));

    placer.reveal(['p', 'q'], ['a']);
    placer.reveal(['r'], ['a']);
    const at = (id, { x, y }) => cardNode(id, x, y);
    // The first add is drawn (far right, under the chat panel) before the second.
    draw([anchor, at('p', { x: 2000, y: 0 }), at('q', first.q)]);
    expect(setViewport).toHaveBeenCalledTimes(1);
    const [vp] = setViewport.mock.calls[0];
    expect(2220 * vp.zoom + vp.x).toBeLessThanOrEqual(600);
    draw([anchor, at('p', { x: 2000, y: 0 }), at('q', first.q), at('r', second.r)]);
    expect(setViewport).toHaveBeenCalledTimes(2);
  });

  it('reveals the drawn cards of an add once its wait is over and asks for all to be drawn', () => {
    vi.useFakeTimers();
    try {
      const anchor = cardNode('a', 0, 0);
      const { cardPlacerRef, setViewport, ensureDrawn, draw } = setup([anchor]);
      const onShown = vi.fn();
      cardPlacerRef.current.reveal(['n', 'gone'], ['a'], onShown);
      expect(ensureDrawn).toHaveBeenCalledWith(['n', 'gone']);
      draw([anchor, cardNode('n', 2000, 0)]);
      expect(setViewport).not.toHaveBeenCalled();
      expect(onShown).not.toHaveBeenCalled();
      vi.advanceTimersByTime(6000);
      expect(setViewport).toHaveBeenCalledTimes(1);
      // The highlight runs with the camera move, on the cards it shows.
      expect(onShown).toHaveBeenCalledWith(['n']);
      const [vp] = setViewport.mock.calls[0];
      expect(2220 * vp.zoom + vp.x).toBeLessThanOrEqual(600);
    } finally {
      vi.useRealTimers();
    }
  });

  it('places clear of new cards that keep their own position or sit in a group box', () => {
    const anchor = cardNode('a', 0, 0);
    const { cardPlacerRef: probe } = setup([anchor]);
    const nearest = probe.current.place([{ id: 'n' }], { anchorIds: ['a'] }).n;
    const { cardPlacerRef } = setup([anchor]);
    const fixed = [{ id: 's', _savedPosition: nearest }];
    const { n } = cardPlacerRef.current.place([{ id: 'n' }], { anchorIds: ['a'], fixed });
    const r = { ...n, width: 250, height: 150 };
    expect(overlaps(r, { ...nearest, width: 250, height: 150 })).toBe(false);

    // A new card drawn in a group box: its position is box-relative, so it
    // gets none, and the card placed with it keeps clear of where it is drawn.
    const boxed = { ...cardNode('g', 10, 10), parentId: 'box', positionAbsolute: nearest };
    const { cardPlacerRef: grouped } = setup([anchor, boxed]);
    const placed = grouped.current.place([{ id: 'g' }, { id: 'n' }], {
      anchorIds: ['a'],
      ignoreIds: ['g', 'n'],
    });
    expect(Object.keys(placed)).toEqual(['n']);
    expect(overlaps({ ...placed.n, width: 250, height: 150 }, { ...nearest, ...boxed })).toBe(
      false
    );
  });

  it('gives a re-added card a new spot when another card was moved onto its reserved one', () => {
    const anchor = cardNode('a', 0, 0);
    const { cardPlacerRef, draw } = setup([anchor]);
    const first = cardPlacerRef.current.place([{ id: 'x' }], { anchorIds: ['a'] }).x;
    // x is removed before any later place(), and another card is dragged there.
    const other = cardNode('o', first.x, first.y);
    draw([anchor, other]);
    const again = cardPlacerRef.current.place([{ id: 'x' }], { anchorIds: ['a'] }).x;
    expect(overlaps({ ...again, width: 250, height: 150 }, other)).toBe(false);
  });

  // Undrawn cards (past a large canvas's slice, hidden, or the layout under the
  // focus view) are still in the way; no view size and no anchor still places.
  it.each([
    ['under the focus view', { focusActive: true }, ['a']],
    ['with no view size or anchor', { pane: 0 }, []],
  ])('places clear of every laid-out card %s', (_, opts, anchorIds) => {
    const layout = [cardNode('a', 0, 0), cardNode('u1', 260, 0), cardNode('u2', -260, 0)];
    for (let i = 0; i < 6; i++) layout.push(cardNode(`v${i}`, -520 + i * 260, 140));
    const { cardPlacerRef } = setup([cardNode('a', 500, 500)], { ...opts, layout });
    const positions = cardPlacerRef.current.place([{ id: 'n' }, { id: 'm' }], { anchorIds });
    expect(Object.keys(positions)).toEqual(['n', 'm']);
    for (const pos of Object.values(positions)) {
      const r = { ...pos, width: 250, height: 150 };
      layout.forEach((o) => expect(overlaps(r, o)).toBe(false));
    }
  });
});
