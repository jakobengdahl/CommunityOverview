// covers: packages/ui-graph-canvas/src/components/SimpleFloatingEdge.jsx
import { describe, it, expect, vi } from 'vitest';
import { render } from '@testing-library/react';
import SimpleFloatingEdge from '../src/components/SimpleFloatingEdge';
import { EDGE_LABEL_MIN_ZOOM, EDGE_LABEL_OPACITY } from '../src/utils/constants';

const hoisted = vi.hoisted(() => ({ zoom: 1, baseEdge: null }));

vi.mock('reactflow', async (importOriginal) => {
  const actual = await importOriginal();
  const node = { id: 'n' };
  const store = () => ({
    transform: [0, 0, hoisted.zoom],
    nodeInternals: new Map([
      ['a', node],
      ['b', node],
    ]),
  });
  return {
    ...actual,
    useStore: (selector) => selector(store()),
    BaseEdge: (props) => {
      hoisted.baseEdge = props;
      return null;
    },
  };
});

vi.mock('../src/utils/graphLayout', () => ({
  getEdgeParams: () => ({ sx: 0, sy: 0, tx: 100, ty: 0, sourcePos: 'right', targetPos: 'left' }),
}));

function renderEdge(props) {
  render(<SimpleFloatingEdge id="e" source="a" target="b" label="funds" {...props} />);
  return hoisted.baseEdge;
}

describe('SimpleFloatingEdge', () => {
  it('draws its label muted at the middle of the edge', () => {
    hoisted.zoom = 1;
    const edge = renderEdge({ style: { strokeOpacity: 1 } });
    expect(edge.label).toBe('funds');
    expect(edge.labelX).toBe(50);
    expect(edge.labelStyle.opacity).toBe(EDGE_LABEL_OPACITY);
    expect(edge.labelBgStyle.opacity).toBe(EDGE_LABEL_OPACITY);
  });

  it('never draws the label brighter than a dimmed edge', () => {
    hoisted.zoom = 1;
    const edge = renderEdge({ style: { strokeOpacity: 0.25 } });
    expect(edge.labelStyle.opacity).toBe(0.25);
  });

  it('drops the label when zoomed out past the threshold', () => {
    hoisted.zoom = EDGE_LABEL_MIN_ZOOM - 0.1;
    expect(renderEdge({}).label).toBeUndefined();
  });
});
