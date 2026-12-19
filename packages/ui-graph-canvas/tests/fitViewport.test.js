// covers: packages/ui-graph-canvas/src/utils/fitViewport.js
import { describe, it, expect } from 'vitest';
import { boundsOfNodes, viewportForVisibleArea } from '../src/utils/fitViewport';

describe('viewportForVisibleArea', () => {
  it('frames a wide graph inside the visible width, below the zoom cap', () => {
    const bounds = boundsOfNodes([
      { id: 'a', position: { x: 0, y: 0 }, width: 200, height: 80 },
      { id: 'b', position: { x: 1800, y: 0 }, width: 200, height: 80 },
      { id: 'hidden', hidden: true, position: { x: 9000, y: 0 }, width: 200, height: 80 },
    ]);
    const insets = { left: 100, right: 400 };
    const { x, zoom } = viewportForVisibleArea(bounds, { width: 1500, height: 800, insets });

    expect(zoom).toBeLessThan(1);
    expect(x).toBeGreaterThanOrEqual(100);
    expect(x + bounds.width * zoom).toBeLessThanOrEqual(1500 - 400);
  });

  it('shrinks insets that would leave almost nothing visible, keeping the cards between them', () => {
    // 128 + 812 px of chrome on a 900px canvas: 120px stay visible.
    const bounds = { x: 0, y: 0, width: 200, height: 80 };
    const left = 128;
    const right = 812;
    const { x, zoom } = viewportForVisibleArea(bounds, {
      width: 900,
      height: 400,
      insets: { left, right },
    });
    const keptLeft = (left * (900 - 120)) / (left + right);
    expect(x).toBeGreaterThan(keptLeft);
    expect(x + bounds.width * zoom).toBeLessThan(keptLeft + 120);
    expect(x + (bounds.width * zoom) / 2).toBeCloseTo(keptLeft + 60);
  });
});
