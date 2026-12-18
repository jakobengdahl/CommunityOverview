import { describe, it, expect } from 'vitest';
import { agentOpEndsUndo, snapshotView } from './assistantViewUndo';

describe('snapshotView', () => {
  it("takes the session's stored position over the canvas's, and the canvas's over none", () => {
    const nodes = [
      { id: 'stored', position: { x: 0, y: 0 } },
      { id: 'drawn', position: { x: 0, y: 0 } },
    ];
    const snapshot = snapshotView({ nodes, edges: [] }, () => ({
      baseline: { node_refs: [], positions: { stored: { x: 1, y: 1 } } },
      nodes: [
        { id: 'stored', position: { x: 9, y: 9 } },
        { id: 'drawn', position: { x: 2, y: 2 } },
      ],
    }));
    expect(snapshot.positions).toEqual({ stored: { x: 1, y: 1 }, drawn: { x: 2, y: 2 } });
  });

  it('falls back to the canvas while the session state is not loaded', () => {
    const nodes = [{ id: 'a', position: { x: 3, y: 4 } }];
    const snapshot = snapshotView({ nodes, edges: [] }, () => {
      throw new Error('Session state is not loaded yet');
    });
    expect(snapshot.positions).toEqual({ a: { x: 3, y: 4 } });
  });
});

describe('agentOpEndsUndo', () => {
  it.each([
    ['an op at or before the offer', { seq: 7 }, 7, false],
    ['a later op', { seq: 7 }, 8, true],
    ['an op of unknown seq', { seq: 7 }, undefined, true],
    ['any op, when the offer named no seq', {}, 3, true],
  ])('decides whether %s ends the offer', (_what, undo, seq, ends) => {
    expect(agentOpEndsUndo(undo, seq)).toBe(ends);
  });
});
