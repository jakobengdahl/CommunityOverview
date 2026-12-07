// covers: frontend/widget/src/Widget.jsx, frontend/widget/src/mcpClient.js, backend/service/mcp_widget.py
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFile, mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { chromium } from '@playwright/test';
import { build, preview } from 'vite';

const root = resolve(import.meta.dirname, '../../..');
const dir = await mkdtemp(join(tmpdir(), 'widget-host-'));
let browser;
let webServer;
try {
  await build({
    configFile: false,
    logLevel: 'error',
    build: {
      outDir: dir,
      lib: {
        entry: resolve(import.meta.dirname, 'bridge-entry.js'),
        name: 'Host',
        formats: ['iife'],
        fileName: () => 'bridge.js',
      },
    },
  });
  const bridge = await readFile(join(dir, 'bridge.js'), 'utf8');
  const html = execFileSync(
    'python3',
    [
      '-c',
      "import runpy; print(runpy.run_path('backend/service/mcp_widget.py')['build_widget_html']())",
    ],
    { cwd: root, encoding: 'utf8', maxBuffer: 10 * 1024 * 1024 }
  );
  const initial = {
    nodes: [
      { id: 'a', type: 'Actor', name: 'Alpha Agency' },
      { id: 'b', type: 'Actor', name: 'Alpha Partner' },
    ],
    edges: [{ id: 'e', source: 'a', target: 'b', type: 'RELATES_TO' }],
  };
  const replacement = { nodes: [{ id: 'c', type: 'Actor', name: 'Beta Agency' }], edges: [] };
  browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 900, height: 700 } });
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.setContent('<html><body></body></html>');
  await page.addScriptTag({ content: bridge });
  await page.evaluate(
    async ({ html, initial, replacement }) => {
      const frame = document.createElement('iframe');
      frame.setAttribute('sandbox', 'allow-scripts');
      frame.style.cssText = 'width:860px;height:560px';
      document.body.appendChild(frame);
      window.events = [];
      window.calls = [];
      const host = new window.AppBridge(
        null,
        { name: 'test-host', version: '1' },
        { serverTools: {}, openLinks: {}, logging: {} }
      );
      host.oninitialized = () => {
        window.events.push('initialized');
        host.sendToolInput({ arguments: { query: 'Alpha' } });
        host.sendToolResult({ content: [], structuredContent: { result: initial } });
      };
      host.onsizechange = (size) => window.events.push(size.height);
      host.oncalltool = async (params) => {
        window.calls.push(params);
        return { content: [], structuredContent: { result: replacement } };
      };
      await host.connect(new window.PostMessageTransport(frame.contentWindow, frame.contentWindow));
      frame.srcdoc = html;
    },
    { html, initial, replacement }
  );
  await page.waitForFunction(
    () => window.events.includes('initialized') && window.events.includes(520)
  );
  const frame = page.frameLocator('iframe');
  await frame.locator('.react-flow__node').first().waitFor({ state: 'visible' });
  await page.waitForFunction(() => window.events.includes(520));
  assert.equal(await frame.locator('.react-flow__node').count(), 2);
  const names = await frame.locator('.react-flow__node').allTextContents();
  assert.ok(names.some((name) => name.includes('Alpha Agency')));
  assert.ok(names.some((name) => name.includes('Alpha Partner')));
  assert.equal(await frame.locator('.react-flow__node:visible').count(), 2);
  assert.equal(await frame.locator('.react-flow__edge').count(), 1);
  await frame.locator('input[type=text]').fill('Beta');
  await frame.locator('input[type=text]').press('Enter');
  await frame.getByText('Beta Agency').waitFor({ state: 'visible' });
  assert.equal(await frame.locator('.react-flow__node').count(), 1);
  assert.deepEqual(
    await page.evaluate(() => window.calls.map(({ name, arguments: args }) => ({ name, args }))),
    [{ name: 'search_graph', args: { query: 'Beta', node_types: undefined, limit: 50 } }]
  );
  assert.deepEqual(errors, []);

  webServer = await preview({
    root: resolve(root, 'frontend/web'),
    preview: { host: '127.0.0.1', port: 0 },
  });
  const webPage = await browser.newPage();
  await webPage.addInitScript(() => {
    window.legacyLayoutGlobals = [];
    for (const key of ['graphlib', '_']) {
      Object.defineProperty(window, key, {
        configurable: true,
        get() {
          window.legacyLayoutGlobals.push(key);
          return undefined;
        },
      });
    }
  });
  await webPage.goto(`http://127.0.0.1:${webServer.httpServer.address().port}/`);
  await webPage.locator('.react-flow').waitFor({ state: 'visible' });
  assert.deepEqual(await webPage.evaluate(() => window.legacyLayoutGlobals), []);
} finally {
  await browser?.close();
  await new Promise((resolveClose) =>
    webServer ? webServer.httpServer.close(resolveClose) : resolveClose()
  );
  await rm(dir, { recursive: true, force: true });
}
