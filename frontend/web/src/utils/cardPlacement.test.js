import { describe, it, expect, vi, afterEach } from 'vitest';
import {
  assistantAnchorIds,
  placeNewCards,
  setCardPlacerRef,
  settleAssistantCards,
} from './cardPlacement';

afterEach(() => setCardPlacerRef(null));

const placerRef = () => {
  const placer = {
    place: vi.fn((nodes) => Object.fromEntries(nodes.map((n, i) => [n.id, { x: i, y: 9 }]))),
    resolve: vi.fn((cards) => Object.fromEntries(cards.map((c) => [c.id, { x: c.x + 500, y: 0 }]))),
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
  it('places clear of the new cards that keep a position, and pulses only the new cards once revealed', () => {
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
    expect(placer.place).toHaveBeenCalledWith([{ id: 'new' }], {
      anchorIds: ['anchor'],
      fixed: [{ id: 'saved', _savedPosition: { x: 7, y: 7 } }],
    });
    expect(nodes).toEqual([
      { id: 'kept', position: { x: 50, y: 50 } },
      { id: 'new', _savedPosition: { x: 0, y: 9 } },
      { id: 'saved', _savedPosition: { x: 7, y: 7 } },
    ]);
    reveal(pulse);
    expect(placer.reveal).toHaveBeenCalledWith(['new', 'saved'], ['anchor'], expect.any(Function));
    // The pulse waits for the camera: it plays on the cards the reveal showed.
    expect(pulse).not.toHaveBeenCalled();
    placer.reveal.mock.calls[0][2](['new']);
    expect(pulse.mock.calls.map(([id]) => id)).toEqual(['new']);
    // A caller that drew only some of them reveals just those.
    reveal(pulse, ['saved', 'kept']);
    expect(placer.reveal).toHaveBeenLastCalledWith(['saved'], ['anchor'], expect.any(Function));
  });

  it('changes nothing when every card is already in the view', () => {
    const placer = placerRef();
    const nodes = [{ id: 'a' }];
    expect(placeNewCards({ nodes, viewNodes: [{ id: 'a' }] })).toEqual({ nodes, reveal: null });
    expect(placer.place).not.toHaveBeenCalled();
  });
});

describe('settleAssistantCards', () => {
  it("keeps the assistant's arrangement through resolve, places the rest, moves no existing card and reveals the new ones at their targets", () => {
    const placer = placerRef();
    const pulse = vi.fn();
    const at = { old: { x: 0, y: 0 }, laid: { x: 10, y: 10 }, grid: { x: 900, y: 0 } };
    const { positions, reveal } = settleAssistantCards({
      addedIds: ['laid', 'grid', 'not-drawn'],
      positionedIds: ['laid'],
      viewNodes: [{ id: 'old' }, { id: 'laid' }, { id: 'grid' }],
      edges: [{ source: 'grid', target: 'old' }],
      at,
    });
    expect(placer.resolve).toHaveBeenCalledWith([{ id: 'laid', x: 10, y: 10 }], {
      ignoreIds: ['laid', 'grid'],
      at,
    });
    expect(placer.place).toHaveBeenCalledWith([{ id: 'grid' }], {
      anchorIds: ['old'],
      fixed: [{ id: 'laid', _savedPosition: { x: 510, y: 0 } }],
      ignoreIds: ['laid', 'grid'],
      at,
    });
    expect(positions).toEqual({ laid: { x: 510, y: 0 }, grid: { x: 0, y: 9 } });

    reveal(pulse);
    expect(placer.reveal).toHaveBeenCalledWith(['laid', 'grid'], ['old'], expect.any(Function), {
      at: { ...at, ...positions },
    });
    placer.reveal.mock.calls[0][2](['laid', 'grid']);
    expect(pulse.mock.calls.map(([id]) => id)).toEqual(['laid', 'grid']);

    // A turn that rearranged the view still resolves the new cards; one
    // resolve leaves alone (in a group box) is revealed at its session target.
    placer.resolve.mockReturnValueOnce({});
    placer.reveal.mockClear();
    settleAssistantCards({
      addedIds: ['laid'],
      positionedIds: ['laid'],
      viewNodes: [{ id: 'old' }, { id: 'laid' }],
      at,
    }).reveal(pulse);
    expect(placer.resolve).toHaveBeenCalledTimes(2);
    expect(placer.reveal.mock.calls[0][3].at.laid).toEqual({ x: 10, y: 10 });
  });
});
