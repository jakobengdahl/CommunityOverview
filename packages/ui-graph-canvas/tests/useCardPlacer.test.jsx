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

function setup(initialFlow, { focusActive = false } = {}) {
  let flow = initialFlow;
  const cardPlacerRef = { current: null };
  const setViewport = vi.fn();
  const props = {
    cardPlacerRef,
    getFlowNodes: () => flow,
    getViewport: () => ({ x: 0, y: 0, zoom: 1 }),
    setViewport,
    wrapperRef: { current: { getBoundingClientRect: () => ({ width: 1000, height: 800 }) } },
    chromeInsets: { top: 0, right: 400, bottom: 0, left: 0 },
    focusActive,
  };
  const hook = renderHook((p) => useCardPlacer(p), { initialProps: { ...props, nodes: flow } });
  const draw = (next) => {
    flow = next;
    hook.rerender({ ...props, nodes: next });
  };
  return { cardPlacerRef, setViewport, draw };
}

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

  it('keeps placed-but-undrawn cards clear and reveals every waiting add once drawn', () => {
    const anchor = cardNode('a', 0, 0);
    const { cardPlacerRef, setViewport, draw } = setup([anchor]);
    const placer = cardPlacerRef.current;
    // A second add before the first one's broadcast draws anything.
    const first = placer.place([{ id: 'p' }, { id: 'q' }], { anchorIds: ['a'] });
    const second = placer.place([{ id: 'q' }, { id: 'r' }], { anchorIds: ['a'] });
    expect(second.q).toEqual(first.q);
    const rects = [first.p, first.q, second.r].map((p) => ({ ...p, width: 250, height: 150 }));
    rects.forEach((r, i) =>
      rects
        .slice(i + 1)
        .forEach((o) =>
          expect(
            r.x < o.x + o.width &&
              o.x < r.x + r.width &&
              r.y < o.y + o.height &&
              o.y < r.y + r.height
          ).toBe(false)
        )
    );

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

  it('places nothing while the focus view is shown', () => {
    const { cardPlacerRef } = setup([cardNode('a', 0, 0)], { focusActive: true });
    expect(cardPlacerRef.current.place([{ id: 'n' }], { anchorIds: ['a'] })).toBeNull();
  });
});
