// covers: packages/ui-graph-canvas/src/components/SimpleFloatingEdge.jsx
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { URL as NodeURL } from 'node:url';
import SimpleFloatingEdge from '../src/components/SimpleFloatingEdge';
import { EDGE_LABEL_MIN_ZOOM, EDGE_LABEL_OPACITY } from '../src/utils/constants';
import { createHoveredNodeStore } from '../src/utils/hoveredNode';

const HORIZONTAL = { sx: 0, sy: 0, tx: 100, ty: 0, sourcePos: 'right', targetPos: 'left' };
const hoisted = vi.hoisted(() => ({ zoom: 1, baseEdge: null, edgeParams: null, selected: '' }));

vi.mock('reactflow', async (importOriginal) => {
  const actual = await importOriginal();
  const store = () => ({
    transform: [0, 0, hoisted.zoom],
    nodeInternals: new Map(['a', 'b'].map((id) => [id, { id, selected: hoisted.selected === id }])),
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
  getEdgeParams: () => hoisted.edgeParams,
}));

beforeEach(() => {
  hoisted.edgeParams = HORIZONTAL;
  hoisted.selected = '';
});

function renderEdge(props) {
  render(<SimpleFloatingEdge id="e" source="a" target="b" label="funds" {...props} />);
  return hoisted.baseEdge;
}

describe('SimpleFloatingEdge', () => {
  it.each([
    [HORIZONTAL, 'translate(0 4)'],
    [{ sx: 0, sy: 0, tx: 0, ty: 100, sourcePos: 'bottom', targetPos: 'top' }, 'translate(-4 0)'],
  ])('draws a separate second path only for a session layer edge (%j)', (params, transform) => {
    hoisted.edgeParams = params;
    hoisted.zoom = EDGE_LABEL_MIN_ZOOM - 0.1;
    const { container, rerender } = render(
      <SimpleFloatingEdge id="e" source="a" target="b" data={{ stagedState: 'created' }} />
    );
    expect(container.querySelector('.session-layer-edge-sheet').getAttribute('transform')).toBe(
      transform
    );
    expect(hoisted.baseEdge.style?.strokeDasharray).toBeUndefined();
    rerender(<SimpleFloatingEdge id="e" source="a" target="b" />);
    expect(container.querySelector('.session-layer-edge-sheet')).toBeNull();
  });

  it.each([0, 0.25, 1])('applies edge opacity %s to the layer path', (opacity) => {
    const { container, rerender } = render(
      <SimpleFloatingEdge id="e" source="a" target="b" data={{ stagedState: 'created' }}
        style={{ strokeOpacity: opacity }} />
    );
    const sheet = container.querySelector('.session-layer-edge-sheet');
    expect(sheet.style.strokeOpacity).toBe(String(opacity));
    hoisted.selected = 'a';
    rerender(
      <SimpleFloatingEdge id="e" source="a" target="b" data={{ stagedState: 'created' }}
        style={{ strokeOpacity: opacity }} />
    );
    expect(sheet.style.strokeOpacity).toBe('1');
  });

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
    expect([edge.labelStyle.opacity, edge.labelBgStyle.opacity]).toEqual([0.25, 0.25]);
    const css = readFileSync(
      new NodeURL('../src/components/GraphCanvas.css', import.meta.url),
      'utf8'
    );
    const style = document.createElement('style');
    style.textContent = css;
    document.head.appendChild(style);
    try {
      const container = document.createElement('div');
      container.className = 'graph-canvas-container';
      container.innerHTML =
        '<div class="react-flow__edge"><span class="react-flow__edge-text"></span><span class="react-flow__edge-textbg"></span></div>';
      const rules = [...style.sheet.cssRules].filter((rule) => rule.selectorText);
      for (const label of container.querySelectorAll('span')) {
        expect(
          rules.filter(
            (rule) => label.matches(rule.selectorText) && rule.style.getPropertyValue('opacity')
          )
        ).toEqual([]);
      }
    } finally {
      style.remove();
    }
  });
  it.each([
    ['its source is selected', 'a', null, 1],
    ['its target is hovered', '', 'b', 1],
    ['another node is hovered', '', 'c', 0.4],
  ])('draws at full strength only when %s', (_case, selected, hovered, opacity) => {
    hoisted.selected = selected;
    const hoveredNodes = createHoveredNodeStore();
    hoveredNodes.set(hovered);
    const edge = renderEdge({ style: { strokeOpacity: 0.4 }, hoveredNodes });
    expect(edge.style.strokeOpacity).toBe(opacity);
  });

  it('drops the label when zoomed out past the threshold', () => {
    hoisted.zoom = EDGE_LABEL_MIN_ZOOM - 0.1;
    expect(renderEdge({}).label).toBeUndefined();
  });

  it.each([
    ['funds', HORIZONTAL, false],
    ['BELONGS_TO_PROGRAMME', HORIZONTAL, true],
    // Stacked cards: the unrotated label sits between them, clear of both.
    [
      'BELONGS_TO_PROGRAMME',
      { sx: 0, sy: 0, tx: 0, ty: 80, sourcePos: 'bottom', targetPos: 'top' },
      false,
    ],
    // Side-by-side cards offset vertically: the label's height fits in dy, but
    // its width reaches back over the cards' left and right faces.
    [
      'BELONGS_TO_PROGRAMME',
      { sx: 150, sy: 37, tx: 250, ty: 53, sourcePos: 'right', targetPos: 'left' },
      true,
    ],
  ])('hides %s at rest only when the cards would cover it (%j)', (label, params, unfit) => {
    hoisted.zoom = 1;
    hoisted.edgeParams = params;
    const { container } = render(<SimpleFloatingEdge id="e" source="a" target="b" label={label} />);
    expect(Boolean(container.querySelector('.edge-label-unfit'))).toBe(unfit);
  });

  it.each([
    ['react-flow__edge', '0'],
    ['react-flow__edge selected', '1'],
  ])('an unfit label in a "%s" has opacity %s', (edgeClass, opacity) => {
    const style = document.createElement('style');
    style.textContent = readFileSync(
      new NodeURL('../src/components/GraphCanvas.css', import.meta.url),
      'utf8'
    );
    document.head.appendChild(style);
    const edge = document.body.appendChild(document.createElement('div'));
    edge.className = edgeClass;
    edge.innerHTML =
      '<div class="edge-label-unfit"><div class="react-flow__edge-text"></div></div>';
    try {
      expect(getComputedStyle(edge.querySelector('.react-flow__edge-text')).opacity).toBe(opacity);
    } finally {
      style.remove();
      edge.remove();
    }
  });

  it.each(['react-flow__edge-text', 'react-flow__edge-textbg'])(
    'a more-contrast preference lifts the muted %s to full opacity',
    (labelClass) => {
      const style = document.createElement('style');
      style.textContent = readFileSync(
        new NodeURL('../src/components/GraphCanvas.css', import.meta.url),
        'utf8'
      );
      document.head.appendChild(style);
      const edge = document.createElement('div');
      edge.className = 'react-flow__edge';
      const labelEl = edge.appendChild(document.createElement('div'));
      labelEl.className = labelClass;
      try {
        const contrastRules = [...style.sheet.cssRules]
          .filter((rule) => rule.conditionText === '(prefers-contrast: more)')
          .flatMap((rule) => [...rule.cssRules]);
        const lifting = contrastRules.filter(
          (rule) =>
            labelEl.matches(rule.selectorText) &&
            rule.style.getPropertyValue('opacity') === '1' &&
            rule.style.getPropertyPriority('opacity') === 'important'
        );
        expect(lifting).toHaveLength(1);
      } finally {
        style.remove();
      }
    }
  );
});
