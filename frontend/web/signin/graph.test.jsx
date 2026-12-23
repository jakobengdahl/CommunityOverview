// covers: frontend/web/signin/graph.jsx, frontend/web/signin/build.mjs
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { renderGraph } from './graph';

describe('sign-in illustration build', () => {
  it('renders the current node and connection components and styles in both themes', () => {
    const root = resolve(import.meta.dirname, '../../..');
    execFileSync(process.execPath, [resolve(root, 'frontend/web/signin/build.mjs')]);
    const expected = new DOMParser().parseFromString(`<div>${renderGraph()}</div>`, 'text/html');
    const nodeStyle = readFileSync(
      resolve(root, 'packages/ui-graph-canvas/src/components/CustomNode.css'),
      'utf8'
    );
    for (const theme of ['dark', 'light']) {
      const svg = readFileSync(resolve(root, `frontend/web/dist/signin/${theme}.svg`), 'utf8');
      const doc = new DOMParser().parseFromString(svg, 'image/svg+xml');
      expect(doc.querySelector('parsererror')).toBeNull();
      expect(doc.querySelector(`.graph-card-theme-${theme}`)).not.toBeNull();
      expect(doc.querySelector('style').textContent).toContain(nodeStyle);
      expect(doc.querySelectorAll('.graph-custom-node')).toHaveLength(
        expected.querySelectorAll('.graph-custom-node').length
      );
      expect(doc.querySelectorAll('.graph-custom-node').length).toBeGreaterThan(0);
      expect(doc.querySelectorAll('.react-flow__edge-path')).toHaveLength(
        expected.querySelectorAll('.react-flow__edge-path').length
      );
      expect(doc.querySelectorAll('.react-flow__edge-path').length).toBeGreaterThan(0);
      expect(doc.querySelectorAll('script, image, iframe, link')).toHaveLength(0);
    }
  });
});
