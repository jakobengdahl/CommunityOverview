import { memo, useMemo } from 'react';
import {
  createNodeShapeGeometry,
  NODE_HEIGHT,
  NODE_WIDTH,
  normalizeAnnotationDocument,
} from '@community-graph/ui-graph-canvas';
import useGraphStore from '../store/graphStore';
import './TemplateThumbnail.css';

// Smallest canvas area shown, so a one-node template reads as one node.
const MIN_WIDTH = 480;
const MIN_HEIGHT = 300;
const PADDING = 24;

// Unit-square outlines matching the canvas's annotation shapes. Null prototype:
// a stored shape name is free text and may be "constructor".
const SHAPE_POINTS = {
  __proto__: null,
  triangle: [0.5, 0, 1, 1, 0, 1],
  rhombus: [0.5, 0, 1, 0.5, 0.5, 1, 0, 0.5],
  hexagon: [0.25, 0, 0.75, 0, 1, 0.5, 0.75, 1, 0.25, 1, 0, 0.5],
  process_arrow: [0, 0, 0.7, 0, 1, 0.5, 0.7, 1, 0, 1],
};

const SAFE_COLOR = /^(#[0-9a-f]{3,8}|[a-z]+|(rgb|hsl)a?\([\d\s.,%/]+\))$/i;

// Stored colours are free text; anything else, such as url(), is not painted.
function paint(value, fallback = 'currentColor') {
  return typeof value === 'string' && SAFE_COLOR.test(value) ? value : fallback;
}

function nodeMark(node) {
  const { x, y } = node.position;
  const definition = node.shape?.inline;
  if (!definition) return { key: node.key, x, y, w: NODE_WIDTH, h: NODE_HEIGHT };
  const { width: w, height: h, path } = createNodeShapeGeometry(definition.base, definition.scale);
  return { key: node.key, x, y, w, h, path };
}

function annotationMark(a) {
  const { x, y, w, h, rotation } = a.geometry;
  const style = a.style || {};
  // Free-form payload: an object here would throw when set as an attribute.
  const opacity = Number.isFinite(style.opacity) ? style.opacity : undefined;
  const mark = { key: a.id, z: a.z, x, y, w, h, rotation, opacity };
  const stroked = { fill: 'none', stroke: paint(style.color) };
  switch (a.type) {
    case 'line':
      return { ...mark, ...stroked, rotation: 0, points: [a.from, a.to] };
    case 'freehand':
      return { ...mark, ...stroked, rotation: 0, points: a.points };
    case 'group': {
      const color = paint(a.color);
      return { ...mark, rotation: 0, z: -Infinity, fill: color, fillOpacity: 0.15, stroke: color };
    }
    case 'heatmap':
      return {
        ...mark,
        rotation: 0,
        round: true,
        fill: 'var(--co-danger)',
        opacity: a.intensity / 20,
      };
    case 'icon':
    case 'vote_dot': {
      // Drawn at a fixed size on the canvas, whatever box is stored.
      return { ...mark, w: 28, h: 28, round: true, fill: paint(style.color) };
    }
    case 'text':
    case 'label': {
      // Drawn as a bar about as long as the text; stored sizes can be 0.
      const length = Math.min(
        240,
        Math.max(40, (typeof a.text === 'string' ? a.text : '').length * 8)
      );
      return { ...mark, w: length, h: 14, fill: paint(style.color), fillOpacity: 0.6 };
    }
    case 'shape':
      return {
        ...mark,
        fill: paint(style.fill),
        stroke: paint(style.border, 'none'),
        round: a.shape === 'circle',
        outline: SHAPE_POINTS[a.shape],
      };
    case 'note':
      return { ...mark, fill: paint(a.color, 'var(--co-staged)') };
    case 'reference':
      return { ...mark, rotation: 0, fill: 'currentColor', fillOpacity: 0.3 };
    default:
      return { ...mark, fill: 'currentColor', fillOpacity: 0.3 };
  }
}

// The drawn corners of a mark; a rotated one turns about its centre.
function corners({ x, y, w, h, rotation = 0, points }) {
  if (points) return points;
  const angle = (rotation * Math.PI) / 180;
  const [cos, sin] = [Math.abs(Math.cos(angle)), Math.abs(Math.sin(angle))];
  const [cx, cy] = [x + w / 2, y + h / 2];
  const [dx, dy] = [(w * cos + h * sin) / 2, (w * sin + h * cos) / 2];
  return [
    { x: cx - dx, y: cy - dy },
    { x: cx + dx, y: cy + dy },
  ];
}

function extent(marks) {
  const xs = [];
  const ys = [];
  for (const mark of marks) {
    for (const p of corners(mark)) {
      xs.push(p.x);
      ys.push(p.y);
    }
  }
  // Freehand strokes can hold more points than a spread call accepts.
  const low = (values) => values.reduce((a, b) => Math.min(a, b));
  const high = (values) => values.reduce((a, b) => Math.max(a, b));
  const box = { x: low(xs), y: low(ys), right: high(xs), bottom: high(ys) };
  const width = Math.max(MIN_WIDTH, box.right - box.x + 2 * PADDING);
  const height = Math.max(MIN_HEIGHT, box.bottom - box.y + 2 * PADDING);
  return [(box.x + box.right - width) / 2, (box.y + box.bottom - height) / 2, width, height].join(
    ' '
  );
}

function layoutTemplate(template) {
  const nodes = (template.nodes || [])
    .filter((node) => !node.hidden)
    .map((node) => ({ ...nodeMark(node), type: node.snapshot.type }));
  const byKey = new Map(nodes.map((node) => [node.key, node]));
  const edges = (template.edges || [])
    .map(({ source, target }) => [byKey.get(source), byKey.get(target)])
    .filter(([a, b]) => a && b)
    .map(([a, b]) => `M${a.x + a.w / 2} ${a.y + a.h / 2}L${b.x + b.w / 2} ${b.y + b.h / 2}`)
    .join('');
  const annotations = normalizeAnnotationDocument(template.annotation_document)
    .annotations.map(annotationMark)
    .sort((a, b) => (a.z === b.z ? 0 : a.z - b.z));
  const all = [...nodes, ...annotations];
  if (!all.length) return null;
  return { nodes, edges, annotations, viewBox: extent(all) };
}

function AnnotationMark({ mark }) {
  const { x, y, w, h, rotation, points, round, outline } = mark;
  const { fill, fillOpacity, stroke, opacity } = mark;
  const props = { fill, fillOpacity, stroke, opacity };
  if (rotation) props.transform = `rotate(${rotation} ${x + w / 2} ${y + h / 2})`;
  if (points) return <polyline {...props} points={points.map((p) => `${p.x},${p.y}`).join(' ')} />;
  if (round) {
    return <ellipse {...props} cx={x + w / 2} cy={y + h / 2} rx={w / 2} ry={h / 2} />;
  }
  if (outline) {
    const scaled = outline.map((value, i) => (i % 2 ? y + value * h : x + value * w));
    return <polygon {...props} points={scaled.join(' ')} />;
  }
  return <rect {...props} x={x} y={y} width={w} height={h} rx={6} />;
}

/**
 * A small drawing of what a template holds, made from its own document, so
 * every template has one and it never goes stale. Decorative: the caller
 * names the template in text.
 */
function TemplateThumbnail({ template }) {
  const getNodeColor = useGraphStore((state) => state.getNodeColor);
  const layout = useMemo(() => layoutTemplate(template), [template]);
  return (
    <svg className="template-thumbnail" viewBox={layout?.viewBox} aria-hidden="true">
      {layout && (
        <>
          {layout.annotations.map(
            (mark) => mark.z < 0 && <AnnotationMark key={mark.key} mark={mark} />
          )}
          {layout.edges && <path className="template-thumbnail-edges" d={layout.edges} />}
          {layout.nodes.map(({ key, type, x, y, w, h, path }) =>
            path ? (
              <path
                key={key}
                d={path}
                transform={`translate(${x} ${y})`}
                fill={getNodeColor(type)}
              />
            ) : (
              <rect key={key} x={x} y={y} width={w} height={h} rx={8} fill={getNodeColor(type)} />
            )
          )}
          {layout.annotations.map(
            (mark) => mark.z >= 0 && <AnnotationMark key={mark.key} mark={mark} />
          )}
        </>
      )}
    </svg>
  );
}

export default memo(TemplateThumbnail);
