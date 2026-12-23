/** @vitest-environment jsdom */
import { beforeEach, describe, expect, it } from 'vitest';
import { render } from '@testing-library/react';
import useGraphStore from '../store/graphStore';
import TemplateThumbnail from './TemplateThumbnail';

const node = (key, type, x, y, extra) => ({
  key,
  snapshot: { type, name: key },
  position: { x, y },
  hidden: false,
  shape: null,
  ...extra,
});

function draw({ nodes = [], edges = [], annotations = [] }) {
  const template = {
    nodes,
    edges,
    annotation_document: { schema_version: 1, annotations },
  };
  return render(<TemplateThumbnail template={template} />).container.querySelector('svg');
}

describe('template thumbnail', () => {
  beforeEach(() => {
    useGraphStore.setState({ presentation: { colors: { Goal: 'teal', Risk: 'maroon' } } });
  });

  it('draws visible nodes in place, in type colour and stored shape, with inner edges', () => {
    const triangle = { inline: { base: 'triangle-up', scale: 1 } };
    const svg = draw({
      nodes: [
        node('a', 'Goal', 0, 0),
        node('b', 'Risk', 400, 200, { shape: triangle }),
        node('c', 'Risk', 9000, 9000, { hidden: true }),
      ],
      edges: [
        { source: 'a', target: 'b' },
        { source: 'a', target: 'c' },
      ],
    });
    expect(svg.querySelectorAll('rect')).toHaveLength(1);
    expect(svg.querySelector('rect[fill="teal"]')).toHaveAttribute('x', '0');
    expect(svg.querySelector('path[fill="maroon"]')).toHaveAttribute(
      'transform',
      'translate(400 200)'
    );
    expect(svg.querySelector('.template-thumbnail-edges')).toHaveAttribute('d', 'M100 50L520 290');
    const [x, y, width, height] = svg.getAttribute('viewBox').split(' ').map(Number);
    expect(x).toBeLessThanOrEqual(0);
    expect(y).toBeLessThanOrEqual(0);
    expect(x + width).toBeGreaterThanOrEqual(640);
    expect(y + height).toBeGreaterThanOrEqual(380);
    expect(width).toBeLessThan(1000);
  });

  it('draws groups and lower layers behind nodes and notes in front, and skips unreadable annotations', () => {
    const svg = draw({
      nodes: [node('a', 'Goal', 0, 0)],
      annotations: [
        { id: 'n', type: 'note', position: { x: 0, y: 200 }, color: 'pink' },
        { id: 'x', type: 'retired-kind' },
        { id: 's', type: 'shape', style: { fill: 'gold' } },
        { id: 'g', type: 'group', position: { x: -20, y: -20 }, color: 'navy' },
      ],
    });
    const fills = [...svg.querySelectorAll('rect')].map((rect) => rect.getAttribute('fill'));
    expect(fills).toEqual(['navy', 'gold', 'teal', 'pink']);
  });

  it('includes every point of a stroke longer than a call can spread', () => {
    const points = Array.from({ length: 200000 }, (_, i) => ({ x: i, y: 0 }));
    const svg = draw({ annotations: [{ id: 'f', type: 'freehand', points }] });
    const [x, , width] = svg.getAttribute('viewBox').split(' ').map(Number);
    expect(x + width).toBeGreaterThan(199999);
  });

  it('fits a rotated annotation', () => {
    const geometry = { x: 0, y: 0, w: 2000, h: 40, rotation: 90 };
    const svg = draw({ annotations: [{ id: 'r', type: 'shape', geometry }] });
    const [, y, , height] = svg.getAttribute('viewBox').split(' ').map(Number);
    expect(y).toBeLessThanOrEqual(-980);
    expect(y + height).toBeGreaterThanOrEqual(1020);
    expect(svg.firstChild).toHaveAttribute('transform');
  });

  it.each(['group', 'heatmap', 'reference'])(
    'leaves a %s unrotated, as the canvas does',
    (type) => {
      const geometry = { x: 0, y: 0, w: 200, h: 40, rotation: 90 };
      const svg = draw({ annotations: [{ id: 'r', type, geometry }] });
      expect(svg.firstChild).not.toHaveAttribute('transform');
    }
  );

  it('draws free-form payload values it cannot use as defaults', () => {
    const odd = { toString: null, valueOf: null };
    const svg = draw({
      annotations: [
        { id: 'c', type: 'shape', shape: 'constructor' },
        { id: 'p', type: 'shape', shape: '__proto__', style: { opacity: odd } },
        { id: 't', type: 'text', text: odd },
      ],
    });
    expect(svg.querySelectorAll('rect')).toHaveLength(3);
  });

  it('never paints a stored colour that refers to a resource', () => {
    const color = 'url(https://example.org/x)';
    const svg = draw({
      annotations: [
        { id: 's', type: 'shape', style: { fill: color, border: color } },
        { id: 'n', type: 'note', color },
        { id: 'g', type: 'group', color },
        { id: 'l', type: 'line', style: { color } },
      ],
    });
    const paints = [...svg.children].flatMap((el) => [
      el.getAttribute('fill'),
      el.getAttribute('stroke'),
    ]);
    expect(svg.children).toHaveLength(4);
    expect(paints).not.toContain(color);
  });

  it('is blank for a template with nothing to show', () => {
    expect(draw({}).children).toHaveLength(0);
  });
});
