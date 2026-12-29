import { readFile, mkdir, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';
import { JSDOM } from 'jsdom';

const root = resolve(import.meta.dirname, '../../..');
const vite = await createServer({
  configFile: resolve(root, 'frontend/web/vite.config.js'),
  // This server only loads the illustration through SSR; it has no browser
  // entry points to scan or dependencies to pre-bundle.
  optimizeDeps: { noDiscovery: true, include: [] },
  server: { middlewareMode: true },
  appType: 'custom',
});
try {
  const dom = new JSDOM('<!doctype html><html><body></body></html>');
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  // Node 20 (the Docker builder) has no global navigator, and react-dom/client
  // reads navigator.userAgent at import once window is defined. Node 21+ has one.
  if (typeof globalThis.navigator === 'undefined') {
    globalThis.navigator = dom.window.navigator;
  }
  const { renderGraph } = await vite.ssrLoadModule(resolve(import.meta.dirname, 'graph.jsx'));
  const graph = renderGraph();
  const css = await Promise.all(
    [
      'frontend/web/src/styles/tokens.css',
      'packages/ui-graph-canvas/src/components/CustomNode.css',
    ].map((file) => readFile(resolve(root, file), 'utf8'))
  );
  const output = resolve(root, 'frontend/web/dist/signin');
  await mkdir(output, { recursive: true });
  for (const theme of ['dark', 'light']) {
    const background = theme === 'dark' ? '#0b2422' : '#f3f8f5';
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="920" height="900" viewBox="0 0 920 900"><foreignObject width="920" height="900"><div xmlns="http://www.w3.org/1999/xhtml" class="graph-card-theme-${theme}" style="position:relative;width:920px;height:900px;background:${background};font-family:Arial,sans-serif"><style>${css.join('\n').replaceAll('&', '&amp;').replaceAll('<', '&lt;')}\n.react-flow__handle{display:none}.react-flow__edge-path{fill:none}</style>${graph}</div></foreignObject></svg>`;
    await writeFile(resolve(output, `${theme}.svg`), svg);
  }
} finally {
  await vite.close();
}
