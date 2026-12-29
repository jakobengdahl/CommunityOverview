import React from 'react';
import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import { ReactFlowProvider, useStoreApi } from 'reactflow';
import CustomNode from '../../../packages/ui-graph-canvas/src/components/CustomNode';
import SimpleFloatingEdge from '../../../packages/ui-graph-canvas/src/components/SimpleFloatingEdge';

// Invented data only: this renderer never connects to an installation's graph.
const nodes = [
  ['a', 25, 50, 'Coastal network', 'Neighbours working together', 'Actor', '#84b9f5'],
  ['b', 350, 130, 'Tide readings', 'Updated every ten minutes', 'Data', '#8dd8ed'],
  ['c', 35, 310, 'Harbour town', 'Preparing for high water', 'Actor', '#84b9f5'],
  ['d', 370, 390, 'Early warning', 'Sensors, forecasts, alerts', 'Initiative', '#64d4a0'],
  ['e', 70, 650, 'Response teams', 'Ready to help neighbours', 'Initiative', '#64d4a0'],
  ['f', 390, 700, 'Evacuation guide', 'Shared in four languages', 'Document', '#f4d45c'],
  ['g', 680, 270, 'Safer shores', 'A shared goal', 'Goal', '#aea0ff'],
].map(([id, x, y, label, summary, nodeType, color]) => ({
  id,
  position: { x, y },
  width: 216,
  height: 70,
  data: { label, summary, nodeType, color },
}));
const edges = [
  ['a', 'b'],
  ['a', 'c'],
  ['b', 'd'],
  ['c', 'd'],
  ['d', 'e'],
  ['d', 'f'],
  ['d', 'g'],
];

function Graph() {
  const store = useStoreApi();
  store.setState({ nodeInternals: new Map(nodes.map((node) => [node.id, node])) });
  return (
    <>
      <svg width="920" height="900" style={{ position: 'absolute', inset: 0 }} aria-hidden="true">
        {edges.map(([source, target]) => (
          <SimpleFloatingEdge
            key={`${source}-${target}`}
            id={`${source}-${target}`}
            source={source}
            target={target}
            style={{ stroke: 'var(--co-border-strong)', strokeWidth: 2, strokeOpacity: 0.6 }}
          />
        ))}
      </svg>
      {nodes.map((node) => (
        <div
          key={node.id}
          style={{ position: 'absolute', left: node.position.x, top: node.position.y }}
        >
          <CustomNode id={node.id} data={node.data} />
        </div>
      ))}
    </>
  );
}

export function renderGraph() {
  const container = document.createElement('div');
  const root = createRoot(container);
  flushSync(() =>
    root.render(
      <ReactFlowProvider>
        <Graph />
      </ReactFlowProvider>
    )
  );
  const serializer = new window.XMLSerializer();
  const markup = Array.from(container.childNodes, (node) =>
    serializer.serializeToString(node)
  ).join('');
  root.unmount();
  return markup;
}
