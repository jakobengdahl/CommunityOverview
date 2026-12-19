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

  it('ignores insets that would leave almost nothing visible', () => {
    const bounds = { x: 0, y: 0, width: 200, height: 80 };
    const { x } = viewportForVisibleArea(bounds, {
      width: 500,
      height: 400,
      insets: { left: 128, right: 404 },
    });
    expect(x).toBe(250 - 100);
  });
});
