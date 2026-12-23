// covers: tools/demo-recording/lib/scenario.mjs, tools/demo-recording/lib/captions.mjs, tools/demo-recording/lib/outputs.mjs, tools/demo-recording/lib/servers.mjs
import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, relative, resolve } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { buildCues, buildWebVtt, formatTimestamp } from './captions.mjs';
import { scenarioOutputs, writeTake } from './outputs.mjs';
import { LANGUAGES, loadScenario, validateScenario } from './scenario.mjs';
import { APP_URL, demoBackendEnv } from './servers.mjs';
import { guardRequests } from './runner.mjs';

const TOOL_DIR = fileURLToPath(new URL('..', import.meta.url));
const SCENARIO_DIR = join(TOOL_DIR, 'scenarios');
const scenarioFiles = readdirSync(SCENARIO_DIR).filter((file) => file.endsWith('.json'));

const caption = (text) => ({ en: text, sv: `${text} (sv)` });

function validScenario() {
  return {
    id: 'sample',
    title: caption('Sample'),
    steps: [
      { id: 'open', action: 'open', path: '/', durationMs: 4000, caption: caption('Open') },
      {
        id: 'type',
        action: 'type',
        target: { selector: '#name' },
        text: 'abcd',
        durationMs: 2000,
      },
      {
        id: 'drag',
        action: 'drag',
        from: { node: 'A', handle: 'source' },
        to: { node: 'B', handle: 'target' },
        durationMs: 2500,
        caption: caption('Connect'),
      },
      { id: 'park', action: 'move', target: { point: { x: 10, y: 10 } }, durationMs: 1500 },
    ],
  };
}

test('every shipped scenario is valid', () => {
  assert.ok(scenarioFiles.length >= 2);
  for (const file of scenarioFiles) {
    const scenario = loadScenario(join(SCENARIO_DIR, file));
    assert.equal(`${scenario.id}.json`, file);
  }
});

test('the validator rejects each way a scenario can break the recorder', () => {
  assert.deepEqual(validateScenario(validScenario()), []);
  const breakages = {
    'viewport other than the story stage': (s) => (s.viewport = { width: 1280, height: 720 }),
    'caption missing a language': (s) => delete s.steps[0].caption.sv,
    'caption with a cue separator': (s) => (s.steps[0].caption.en = 'a --> b'),
    'caption with a bare carriage return': (s) => (s.steps[0].caption.sv = 'a\rb'),
    'slot shorter than its planned typing': (s) => (s.steps[1].durationMs = 500),
    'unknown action': (s) => (s.steps[1].action = 'hover'),
    'first step not open': (s) => s.steps.shift(),
    'duplicate step id': (s) => (s.steps[2].id = 'type'),
    'poster naming no step': (s) => (s.poster = 'missing'),
    'handle on a selector target': (s) => (s.steps[1].target.handle = 'source'),
    'point outside the viewport': (s) => (s.steps[3].target.point.x = 1600),
    'waitFor on a point': (s) => (s.steps[3].waitFor = { point: { x: 1, y: 1 } }),
    'no captions at all': (s) => s.steps.forEach((step) => delete step.caption),
    'chat reply without content': (s) => (s.chatReplies = [{ toolUsed: 'search_graph' }]),
  };
  for (const [name, breakIt] of Object.entries(breakages)) {
    const scenario = validScenario();
    breakIt(scenario);
    assert.notDeepEqual(validateScenario(scenario), [], name);
  }
});

test('a caption runs from its step until the next captioned step or the end', () => {
  const scenario = validScenario();
  assert.deepEqual(buildCues(scenario, 'sv'), [
    { id: 'open', startMs: 0, endMs: 6000, text: 'Open (sv)' },
    { id: 'drag', startMs: 6000, endMs: 10000, text: 'Connect (sv)' },
  ]);
  assert.equal(formatTimestamp(3_723_045), '01:02:03.045');
});

test('each language track carries the same cue timings as the cue list', () => {
  for (const file of scenarioFiles) {
    const scenario = loadScenario(join(SCENARIO_DIR, file));
    for (const lang of LANGUAGES) {
      const [header, ...blocks] = buildWebVtt(scenario, lang).trimEnd().split('\n\n');
      assert.equal(header.split(' ')[0], 'WEBVTT');
      const parsed = blocks.map((block) => {
        const [id, timing, ...text] = block.split('\n');
        const [start, end] = timing.split(' --> ');
        return { id, start, end, text: text.join('\n') };
      });
      const expected = buildCues(scenario, lang).map((cue) => ({
        id: cue.id,
        start: formatTimestamp(cue.startMs),
        end: formatTimestamp(cue.endMs),
        text: cue.text,
      }));
      assert.deepEqual(parsed, expected, `${file} ${lang}`);
    }
  }
  const markup = validScenario();
  markup.steps[0].caption.en = 'A <b> & C';
  assert.equal(buildWebVtt(markup, 'en').split('\n')[4], 'A &lt;b&gt; &amp; C');
});

test('comment-like caption text remains literal and cannot introduce WebVTT markup', () => {
  const scenario = validScenario();
  scenario.steps[0].caption.en = '<!-- tricky --!><script>&amp; <b>text</b>';
  assert.deepEqual(validateScenario(scenario), []);
  assert.equal(
    buildWebVtt(scenario, 'en').split('\n')[4],
    '&lt;!-- tricky --!&gt;&lt;script&gt;&amp;amp; &lt;b&gt;text&lt;/b&gt;'
  );
  for (const text of ['<!-- ordinary -->', 'a --> b', 'a\nb', 'a\rb']) {
    scenario.steps[0].caption.en = text;
    assert.ok(validateScenario(scenario).some((error) => error.includes('steps[0].caption.en')));
  }
});

test('a take leaves outputs from that take only, or none when it fails', async () => {
  const outDir = mkdtempSync(join(tmpdir(), 'demo-outputs-test-'));
  try {
    const scenario = validScenario();
    const outputs = scenarioOutputs(outDir, scenario);
    const files = [outputs.webm, outputs.mp4, outputs.poster, ...LANGUAGES.map(outputs.captions)];
    files.forEach((file) => writeFileSync(file, 'earlier take'));
    const failure = new Error('step overran');
    await assert.rejects(
      writeTake(scenario, outputs, async () => {
        writeFileSync(outputs.webm, 'partial');
        throw failure;
      }),
      failure
    );
    assert.deepEqual(files.filter(existsSync), []);

    await writeTake(scenario, outputs, async () => writeFileSync(outputs.webm, 'new take'));
    assert.deepEqual(files.filter(existsSync), [outputs.webm, ...LANGUAGES.map(outputs.captions)]);
    assert.equal(readFileSync(outputs.captions('sv'), 'utf8'), buildWebVtt(scenario, 'sv'));

    // --captions-only: an empty take must not leave the earlier video beside new captions.
    await writeTake(scenario, outputs, async () => {});
    assert.deepEqual(files.filter(existsSync), LANGUAGES.map(outputs.captions));
  } finally {
    rmSync(outDir, { recursive: true, force: true });
  }
});

test('the demo backend sees no app setting from the shell and loads no .env', () => {
  const shell = {
    PATH: '/usr/bin',
    AGENTS_ENABLED: 'true',
    MCP_INTEGRATIONS: '[{"id":"real"}]',
    IMPORT_JOBS_DB: '/real/import_jobs.db',
    COMMUNITYOVERVIEW_TENANT_ID: 'real',
    COMMUNITYOVERVIEW_TENANT_CONFIG_DIR: '/real/config',
  };
  const env = demoBackendEnv('/work', shell);
  assert.equal(env.PATH, '/usr/bin');
  assert.equal(env.PYTHON_DOTENV_DISABLED, '1');
  assert.equal(env.AGENTS_ENABLED, 'false');
  assert.equal(env.MCP_INTEGRATIONS, '');
  assert.equal(env.FEDERATION_FILE, join('/work', 'config', 'federation.json'));
  assert.equal(demoBackendEnv('/work', {}, 'demo').CONFIG_PROFILE, 'demo');
  assert.equal(env.MCP_AUTH_ENABLED, 'false');
  assert.equal(env.COMMUNITYOVERVIEW_TENANT_ID, undefined);
  // Set (blank), so a .env cannot fill it in and redirect federation/schema config.
  assert.equal(env.COMMUNITYOVERVIEW_TENANT_CONFIG_DIR, '');
  for (const key of ['IMPORT_JOBS_DB', 'AGENTS_RUN_HISTORY_DB', 'AGENTS_GOVERNANCE_DB']) {
    assert.ok(env[key].startsWith(join('/work', '')), key);
  }
});

test('the demo seed is a self-consistent graph that stubbed chat replies draw from', () => {
  const seed = JSON.parse(readFileSync(join(TOOL_DIR, 'seed', 'demo-graph.json'), 'utf8'));
  const ids = new Set(seed.nodes.map((node) => node.id));
  assert.equal(ids.size, seed.nodes.length);
  for (const edge of seed.edges) {
    assert.ok(ids.has(edge.source) && ids.has(edge.target), edge.id);
  }
  for (const file of scenarioFiles) {
    const scenario = loadScenario(join(SCENARIO_DIR, file));
    for (const reply of scenario.chatReplies ?? []) {
      for (const node of reply.toolResult?.nodes ?? []) assert.ok(ids.has(node.id), node.id);
    }
  }
});

test('open paths cannot resolve to another host', () => {
  for (const path of [
    '//external.example/path',
    '//localhost/path',
    '/\\external.example/path',
    '///external.example',
    '//[',
  ]) {
    const scenario = validScenario();
    scenario.steps[0].path = path;
    assert.ok(
      validateScenario(scenario).some((error) => error.includes('.path')),
      path
    );
  }
  const scenario = validScenario();
  scenario.steps[0].path = '/graph?view=1#node';
  assert.deepEqual(validateScenario(scenario), []);
});

test('browser requests stay local and chat without replies is blocked', async () => {
  let handler;
  const context = {
    route: async (_pattern, callback) => {
      handler = callback;
    },
  };
  async function request(url) {
    let result;
    await handler({
      request: () => ({ url: () => url }),
      abort: () => {
        result = 'aborted';
      },
      continue: () => {
        result = 'continued';
      },
      fulfill: (response) => {
        result = response;
      },
    });
    return result;
  }
  await guardRequests(context);
  assert.equal(await request(`${APP_URL}/ui/chat/stream`), 'aborted');
  assert.equal(await request('https://external.example/'), 'aborted');
  assert.equal(await request(`${APP_URL}/graph`), 'continued');
  await guardRequests(context, [{ content: 'synthetic' }]);
  const response = await request(`${APP_URL}/ui/chat/stream`);
  assert.match(response.body, /synthetic/);
});

test('dotenv cannot select a private schema through either explicit setting', () => {
  const env = demoBackendEnv('/work', {
    SCHEMA_FILE: '/private/schema',
    GRAPH_SCHEMA_CONFIG: '/private/other',
  });
  assert.equal(env.SCHEMA_FILE, '');
  assert.equal(env.GRAPH_SCHEMA_CONFIG, '');
});

test('private state is isolated from the graph directory within the temporary work directory', () => {
  const workDir = resolve('/work');
  const env = demoBackendEnv(workDir, {});
  const graphDir = dirname(env.GRAPH_FILE);
  const privateDir = env.COMMUNITYOVERVIEW_PRIVATE_STATE_DIR;
  assert.ok(relative(workDir, privateDir) && !relative(workDir, privateDir).startsWith('..'));
  assert.ok(relative(graphDir, privateDir).startsWith('..'));
});
