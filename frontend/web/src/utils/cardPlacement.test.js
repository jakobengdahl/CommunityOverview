import { describe, it, expect, vi, afterEach } from 'vitest';
import { assistantAnchorIds, placeNewCards, setCardPlacerRef } from './cardPlacement';

afterEach(() => setCardPlacerRef(null));

const placerRef = () => {
  const placer = {
    place: vi.fn((nodes) => Object.fromEntries(nodes.map((n, i) => [n.id, { x: i, y: 9 }]))),
    reveal: vi.fn(),
  };
  setCardPlacerRef({ current: placer });
  return placer;
};

describe('assistantAnchorIds', () => {
  const inViewIds = new Set(['a', 'b', 'c']);
  const edges = [{ source: 'new', target: 'b' }];

  it('prefers the selected cards, then the cards the new ones connect to, then none', () => {
    expect(
      assistantAnchorIds({ selectedIds: ['a', 'gone'], inViewIds, newIds: ['new'], edges })
    ).toEqual(['a']);
    expect(
      assistantAnchorIds({ selectedIds: ['gone'], inViewIds, newIds: ['new'], edges })
    ).toEqual(['b']);
    expect(assistantAnchorIds({ inViewIds, newIds: ['new'], edges: [] })).toEqual([]);
  });
});

describe('placeNewCards', () => {
  it('places, reveals and pulses only the cards new to the view', () => {
    const placer = placerRef();
    const pulse = vi.fn();
    const { nodes, reveal } = placeNewCards({
      nodes: [
        { id: 'kept', position: { x: 50, y: 50 } },
        { id: 'new' },
        { id: 'saved', _savedPosition: { x: 7, y: 7 } },
      ],
      viewNodes: [{ id: 'kept' }, { id: 'anchor' }],
      anchor: { ids: ['anchor'] },
    });
    expect(placer.place).toHaveBeenCalledWith([{ id: 'new' }], { anchorIds: ['anchor'] });
    expect(nodes).toEqual([
      { id: 'kept', position: { x: 50, y: 50 } },
      { id: 'new', _savedPosition: { x: 0, y: 9 } },
      { id: 'saved', _savedPosition: { x: 7, y: 7 } },
    ]);
    reveal(pulse);
    expect(placer.reveal).toHaveBeenCalledWith(['new', 'saved'], ['anchor']);
    expect(pulse.mock.calls.map(([id]) => id)).toEqual(['new', 'saved']);
    // A caller that drew only some of them reveals and pulses just those.
    reveal(pulse, ['saved', 'kept']);
    expect(placer.reveal).toHaveBeenLastCalledWith(['saved'], ['anchor']);
    expect(pulse.mock.calls.map(([id]) => id)).toEqual(['new', 'saved', 'saved']);
  });

  it('changes nothing when every card is already in the view', () => {
    const placer = placerRef();
    const nodes = [{ id: 'a' }];
    expect(placeNewCards({ nodes, viewNodes: [{ id: 'a' }] })).toEqual({ nodes, reveal: null });
    expect(placer.place).not.toHaveBeenCalled();
  });
});
