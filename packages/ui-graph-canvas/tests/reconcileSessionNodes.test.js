// covers: packages/ui-graph-canvas/src/utils/graphLayout.js
import { describe, it, expect } from 'vitest';
import { reconcileSessionNodes } from '../src/utils/graphLayout';

// A React Flow node as GraphCanvas builds it: `position` is the position it will
// render at, and `data._savedPosition` marks a position loaded from the server
// (authoritative). Helper to keep the fixtures terse.
const rfNode = (id, position, savedPosition = null) => ({
  id,
  type: 'custom',
  position,
  data: savedPosition ? { _savedPosition: savedPosition } : {},
});

describe('reconcileSessionNodes — in-session updates', () => {
  it('keeps a node at its live (dragged) position across an incremental update', () => {
    // Node was dragged to (500, 300); an unrelated update (e.g. highlight) then
    // re-sends it with its stored position. The live position must win.
    const prev = [rfNode('a', { x: 500, y: 300 }, { x: 10, y: 10 })];
    const incoming = [rfNode('a', { x: 10, y: 10 }, { x: 10, y: 10 })];

    const [result] = reconcileSessionNodes({
      prevNodes: prev,
      incomingNodes: incoming,
      sessionChanged: false,
    });

    expect(result.position).toEqual({ x: 500, y: 300 });
  });

  it('keeps a group member in its group at its relative position, also at x 0', () => {
    // A member on its group's left edge: an update (e.g. new node marks) must
    // neither detach it nor move it to its stored position.
    const prev = [{ ...rfNode('a', { x: 0, y: 60 }, { x: 0, y: 60 }), parentId: 'g' }];
    const incoming = [rfNode('a', { x: 0, y: 60 }, { x: 0, y: 60 })];

    const [result] = reconcileSessionNodes({
      prevNodes: prev,
      incomingNodes: incoming,
      sessionChanged: false,
    });

    expect(result.parentId).toBe('g');
    expect(result.position).toEqual({ x: 0, y: 60 });
  });
});

describe('reconcileSessionNodes — expand', () => {
  it('leaves every existing card where it is across expands, also those at x 0', () => {
    // A laid-out canvas whose left column sits at x 0. The first expand brings
    // in placed cards, so the canvas switches to saved positions and the
    // existing cards arrive as (0, 0) placeholders.
    let canvas = [
      rfNode('a', { x: 0, y: 300 }),
      rfNode('b', { x: 0, y: 0 }),
      rfNode('c', { x: 280, y: 0 }),
    ];
    const before = new Map(canvas.map((n) => [n.id, n.position]));
    for (const added of [
      ['n1', { x: 600, y: 300 }],
      ['n2', { x: 600, y: 520 }],
    ]) {
      const incoming = [
        ...canvas.map((n) => rfNode(n.id, before.has(n.id) ? { x: 0, y: 0 } : n.position)),
        rfNode(added[0], added[1], added[1]),
      ];
      canvas = reconcileSessionNodes({ prevNodes: canvas, incomingNodes: incoming });
    }
    for (const [id, position] of before) {
      expect(canvas.find((n) => n.id === id).position).toEqual(position);
    }
  });
});

describe('reconcileSessionNodes — session switch', () => {
  it("uses the new session's saved position for a node shared between sessions", () => {
    // Node "a" sits at (500, 300) in the session being left, and at (20, 40) in
    // the session being opened. After the switch it must land at the new
    // session's coordinates, not the old ones (the reported bug).
    const prev = [rfNode('a', { x: 500, y: 300 }, { x: 500, y: 300 })];
    const incoming = [rfNode('a', { x: 20, y: 40 }, { x: 20, y: 40 })];

    const [result] = reconcileSessionNodes({
      prevNodes: prev,
      incomingNodes: incoming,
      sessionChanged: true,
    });

    expect(result.position).toEqual({ x: 20, y: 40 });
  });

  it('would leak the old position without the session-switch flag (guards the fix)', () => {
    const prev = [rfNode('a', { x: 500, y: 300 }, { x: 500, y: 300 })];
    const incoming = [rfNode('a', { x: 20, y: 40 }, { x: 20, y: 40 })];

    const [leaked] = reconcileSessionNodes({
      prevNodes: prev,
      incomingNodes: incoming,
      sessionChanged: false,
    });

    // Without the flag the stale coordinates survive — this is exactly what the
    // switch path must avoid, and asserting it here pins the flag's purpose.
    expect(leaked.position).toEqual({ x: 500, y: 300 });
  });

  it("does not anchor a switched-in node to the previous session's layout", () => {
    // Disjoint sessions: none of the incoming nodes were present before. On a
    // switch they must keep their own saved positions, never be re-placed
    // relative to the session just left.
    const prev = [rfNode('old', { x: 900, y: 900 }, { x: 900, y: 900 })];
    const incoming = [
      rfNode('x', { x: 0, y: 0 }, { x: 0, y: 0 }),
      rfNode('y', { x: 100, y: 100 }, { x: 100, y: 100 }),
    ];

    const result = reconcileSessionNodes({
      prevNodes: prev,
      incomingNodes: incoming,
      sessionChanged: true,
    });

    expect(result.map((n) => n.position)).toEqual([
      { x: 0, y: 0 },
      { x: 100, y: 100 },
    ]);
  });
});
