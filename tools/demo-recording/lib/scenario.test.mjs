// covers: tools/demo-recording/lib/scenario.mjs, tools/demo-recording/lib/captions.mjs, tools/demo-recording/lib/outputs.mjs, tools/demo-recording/lib/servers.mjs
import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, relative, resolve } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { buildCues, buildWebVtt, formatTimestamp } from './captions.mjs';
import { scenarioOutputs, writeTake } from './outputs.mjs';
import { captureSize, LANGUAGES, loadScenario, validateScenario } from './scenario.mjs';
import { APP_URL, demoBackendEnv, takeData } from './servers.mjs';
import { guardRequests } from './runner.mjs';

const TOOL_DIR = fileURLToPath(new URL('..', import.meta.url));
const REPO_ROOT = resolve(TOOL_DIR, '..', '..');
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
    for (const { slide } of scenario.steps) assert.ok(!slide || existsSync(join(REPO_ROOT, slide)));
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
    'slide that is not an svg': (s) => (s.steps[1].slide = 'tools/demo-recording/a.png'),
    'slide on a later open step': (s) =>
      Object.assign(s.steps[3], { action: 'open', path: '/', slide: 'a.svg' }),
    'slide outside the repo': (s) => (s.steps[1].slide = '../a.svg'),
    'end card missing a line': (s) =>
      (s.endCard = { name: caption('Name'), invitation: caption('See more') }),
    'no captions at all': (s) => s.steps.forEach((step) => delete step.caption),
    'chat reply without content': (s) => (s.chatReplies = [{ toolUsed: 'search_graph' }]),
  };
  for (const [name, breakIt] of Object.entries(breakages)) {
    const scenario = validScenario();
    breakIt(scenario);
    assert.notDeepEqual(validateScenario(scenario), [], name);
  }
});

function compoundScenario() {
  const scenario = validScenario();
  scenario.steps[0].prepare = [
    { action: 'click', target: { selector: '.notice button' }, optional: true },
    { action: 'dblclick', target: { node: 'A' }, waitFor: { selector: '.node-card' } },
    { action: 'press', key: 'Escape' },
    { action: 'wait', ms: 500 },
  ];
  scenario.steps.splice(2, 0, {
    id: 'sentence',
    action: 'sequence',
    steps: [
      { action: 'dblclick', target: { node: 'A' } },
      { action: 'wait', ms: 400 },
      { action: 'type', target: { selector: '#name' }, text: 'ab' },
    ],
    durationMs: 2700,
  });
  return scenario;
}

test('sequences and preparation validate as their parts, and their slots cover all of it', () => {
  assert.deepEqual(validateScenario(compoundScenario()), []);
  const breakages = {
    // dblclick 700 + wait 400 + type (700 + 90 press + 2 * 70), plus 300 headroom per non-wait entry.
    'sequence slot shorter than its entries': (s) => (s.steps[2].durationMs = 2600),
    // Seven clicks need 7 * (700 + 90 + 300), not 7 * 700 + 300.
    'sequence slot without each click press and headroom': (s) =>
      Object.assign(s.steps[2], {
        steps: Array.from({ length: 7 }, () => ({ action: 'click', target: { node: 'A' } })),
        durationMs: 7600,
      }),
    // optional 1500 + wait 500 + headroom over a 2000 ms open slot.
    'open slot shorter than its preparation waits': (s) => (s.steps[0].durationMs = 2000),
    'sequence nested in a sequence': (s) =>
      s.steps[2].steps.push({ action: 'sequence', steps: [{ action: 'wait', ms: 1 }] }),
    'open inside a sequence': (s) => s.steps[2].steps.push({ action: 'open', path: '/' }),
    'slide on a sequence entry': (s) => (s.steps[2].steps[0].slide = 'a.svg'),
    'caption on a sequence entry': (s) => (s.steps[2].steps[0].caption = caption('x')),
    'empty sequence': (s) => (s.steps[2].steps = []),
    'wait of no time': (s) => (s.steps[2].steps[1].ms = 0),
    'drag in preparation': (s) =>
      s.steps[0].prepare.push({ action: 'drag', from: { node: 'A' }, to: { node: 'B' } }),
    'preparation on a click': (s) => (s.steps[1].prepare = [{ action: 'wait', ms: 1 }]),
    'optional outside preparation': (s) => (s.steps[2].steps[0].optional = true),
    'optional on a point': (s) => (s.steps[0].prepare[0].target = { point: { x: 1, y: 1 } }),
    'seed outside the repo': (s) => (s.seed = '../private/graph.json'),
    'absolute schema path': (s) => (s.schema = '/etc/schema.json'),
    'seed beside demoProfile': (s) => Object.assign(s, { demoProfile: true, seed: 'a.json' }),
  };
  for (const [name, breakIt] of Object.entries(breakages)) {
    const scenario = compoundScenario();
    breakIt(scenario);
    assert.notDeepEqual(validateScenario(scenario), [], name);
  }
});

test('a capture scale renders the stage at whole even pixel sizes only', () => {
  assert.deepEqual(captureSize(1), { width: 1600, height: 900 });
  assert.deepEqual(captureSize(1.2), { width: 1920, height: 1080 });
  for (const scale of [0.5, 1.25, 5, Number.NaN])
    assert.throws(() => captureSize(scale), String(scale));
});

test("a take runs on the run's files, else the scenario's, else the profile default", () => {
  const seed = join(TOOL_DIR, 'seed', 'demo-graph.json');
  const schema = join(REPO_ROOT, 'config', 'demo', 'schema_config.json');
  assert.deepEqual(takeData(REPO_ROOT, {}), { seedFile: seed, schemaFile: '', profile: 'default' });
  assert.deepEqual(takeData(REPO_ROOT, { demoProfile: true }), {
    seedFile: join(REPO_ROOT, 'config', 'demo', 'graph.json'),
    schemaFile: '',
    profile: 'demo',
  });
  const own = { seed: 'config/demo/graph.json', schema: 'config/demo/schema_config.json' };
  assert.equal(takeData(REPO_ROOT, own).schemaFile, schema);
  assert.equal(takeData(REPO_ROOT, own, { seed }).seedFile, seed);
  assert.throws(() => takeData(REPO_ROOT, { schema: 'config/missing.json' }));
  // Passed in by the recorder, while the shell's own setting is still ignored.
  const env = demoBackendEnv('/work', { SCHEMA_FILE: '/private/schema' }, 'default', schema);
  assert.equal(env.SCHEMA_FILE, schema);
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

test('the demo seeds are self-consistent graphs that stubbed chat replies draw from', () => {
  const seedIds = (path) => {
    const seed = JSON.parse(readFileSync(path, 'utf8'));
    const ids = new Set(seed.nodes.map((node) => node.id));
    assert.equal(ids.size, seed.nodes.length, path);
    for (const edge of seed.edges) {
      assert.ok(ids.has(edge.source) && ids.has(edge.target), edge.id);
    }
    return ids;
  };
  seedIds(join(TOOL_DIR, 'seed', 'demo-graph.json'));
  for (const file of scenarioFiles) {
    const scenario = loadScenario(join(SCENARIO_DIR, file));
    const ids = seedIds(
      scenario.seed
        ? join(TOOL_DIR, '..', '..', scenario.seed)
        : scenario.demoProfile
          ? join(TOOL_DIR, '..', '..', 'config', 'demo', 'graph.json')
          : join(TOOL_DIR, 'seed', 'demo-graph.json')
    );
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
