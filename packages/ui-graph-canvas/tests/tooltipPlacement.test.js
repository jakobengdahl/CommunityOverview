// covers: packages/ui-graph-canvas/src/utils/tooltipPlacement.js
import { describe, it, expect } from 'vitest';
import { tooltipPlacement } from '../src/utils/tooltipPlacement';

const box = (left, top, width = 200, height = 100) => ({
  left,
  top,
  width,
  height,
  right: left + width,
  bottom: top + height,
});
const screen = { width: 1600, height: 1000 };

describe('tooltipPlacement', () => {
  it('opens below a card with free space around it', () => {
    expect(tooltipPlacement(box(700, 400), [], screen).side).toBe('below');
  });

  it('opens on a free side, away from the cards added below and above the hovered one', () => {
    const neighbours = [box(700, 540), box(700, 260)];
    const { side, left } = tooltipPlacement(box(700, 400), neighbours, screen);
    expect(side).toBe('right');
    expect(left).toBe(908);
  });

  it('takes the side covering the least when every side is taken', () => {
    const card = box(700, 400);
    // A narrow card on the left, wide ones on every other side.
    const crowd = [box(700, 520, 400), box(700, 160, 400, 230), box(910, 300, 400, 300)];
    crowd.push(box(600, 420, 90, 20));
    expect(tooltipPlacement(card, crowd, screen).side).toBe('left');
  });
});
