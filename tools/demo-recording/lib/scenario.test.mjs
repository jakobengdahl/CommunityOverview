// covers: tools/demo-recording/lib/scenario.mjs, tools/demo-recording/lib/captions.mjs
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { buildCues, buildWebVtt, formatTimestamp } from './captions.mjs';
import { LANGUAGES, loadScenario, validateScenario } from './scenario.mjs';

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
