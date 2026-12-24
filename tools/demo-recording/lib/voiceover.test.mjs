// covers: tools/demo-recording/lib/voiceover.mjs, tools/demo-recording/record.mjs
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { alignScenario, buildFfmpegArgs, sentenceStarts } from './voiceover.mjs';
import { loadScenario } from './scenario.mjs';

const scenario = loadScenario(new URL('../scenarios/nature-register.json', import.meta.url));
const text = 'One. Two two. Three. Four four. Five.';

test('sentence starts use character weights or supplied timings and reject invalid maps', () => {
  assert.deepEqual(sentenceStarts('A. BBB.', 6), [0, 2]);
  assert.deepEqual(sentenceStarts('It costs 3.5 kr. Go.', 19), [0, 16]);
  assert.deepEqual(sentenceStarts('A. BBB.', 6, { 0: 0, 1: 4.5 }), [0, 4.5]);
  for (const timings of [{ 0: 0 }, { 0: 0, 1: 6 }, { 0: 1, 1: 0 }, { 0: 0, 1: '2' }]) {
    assert.throws(() => sentenceStarts('A. BBB.', 6, timings));
  }
});

test('aligned action slots follow sentence starts and reject insufficient or unordered slots', () => {
  const aligned = alignScenario(scenario, text, 30, { 0: 0, 1: 7, 2: 12, 3: 16, 4: 24 });
  assert.deepEqual(
    aligned.steps.map((s) => s.durationMs),
    [7000, 5000, 4000, 8000, 6000]
  );
  assert.throws(() => alignScenario(scenario, text, 30, { 0: 0, 1: 7, 2: 7.1, 3: 16, 4: 24 }));
  assert.throws(() =>
    alignScenario(
      { ...scenario, steps: scenario.steps.map((s) => ({ ...s, sentenceIndex: 0 })) },
      text,
      30
    )
  );
  // Everything one sentence shows is a single sequence step with one slot.
  const [open, search, ...rest] = scenario.steps;
  const sentence = {
    ...search,
    action: 'sequence',
    steps: [
      { action: 'click', target: search.target },
      { action: 'type', target: search.target, text: search.text },
    ],
  };
  const combined = { ...scenario, steps: [open, sentence, ...rest] };
  const sentenceMs = 2 * (700 + 90 + 300) + search.text.length * 70;
  const starts = (seconds) => ({ 0: 0, 1: 7, 2: 7 + seconds, 3: 16, 4: 24 });
  assert.equal(
    alignScenario(combined, text, 30, starts(sentenceMs / 1000)).steps[1].durationMs,
    sentenceMs
  );
  assert.throws(() => alignScenario(combined, text, 30, starts(sentenceMs / 1000 - 0.1)));
});

test('ffmpeg maps narration and pads or trims video to the audio duration', () => {
  assert.deepEqual(buildFfmpegArgs('video.webm', 'out.mp4', 'voice.mp3', 12.5), [
    '-y',
    '-loglevel',
    'error',
    '-i',
    'video.webm',
    '-i',
    'voice.mp3',
    '-filter_complex',
    '[0:v]tpad=stop_mode=clone:stop_duration=12.5,trim=duration=12.5,setpts=PTS-STARTPTS[v]',
    '-map',
    '[v]',
    '-map',
    '1:a:0',
    '-t',
    '12.5',
    '-c:a',
    'aac',
    '-c:v',
    'libx264',
    '-preset',
    'slow',
    '-crf',
    '20',
    '-pix_fmt',
    'yuv420p',
    '-r',
    '25',
    '-movflags',
    '+faststart',
    'out.mp4',
  ]);
  assert.ok(!buildFfmpegArgs('v', 'o').includes('-filter_complex'));
  const tuned = buildFfmpegArgs('v', 'o', undefined, undefined, { crf: 16 });
  assert.equal(tuned[tuned.indexOf('-crf') + 1], '16');
});

function record(args, env = {}) {
  return spawnSync(
    process.execPath,
    [fileURLToPath(new URL('../record.mjs', import.meta.url)), ...args],
    { env: { ...process.env, ...env }, encoding: 'utf8' }
  );
}

test('an invalid scale, CRF or tolerance stops the run before anything is recorded', () => {
  const out = join(tmpdir(), `demo-options-test-${process.pid}`);
  for (const option of [
    ['--scale', '1.25'],
    ['--crf', '52'],
    ['--tolerance-ms', '-1'],
    ['--seed', join(out, 'missing.json')],
  ]) {
    const result = record(['create-and-connect', ...option, '--out', out]);
    assert.equal(result.status, 1, option.join(' '));
    assert.ok(!existsSync(out), option.join(' '));
  }
});

test('narration without a usable ffmpeg fails before anything is recorded', () => {
  const dir = mkdtempSync(join(tmpdir(), 'voiceover-test-'));
  try {
    writeFileSync(join(dir, 'voice.mp3'), '');
    writeFileSync(join(dir, 'text.txt'), text);
    const out = join(dir, 'out');
    const result = record(
      [
        'nature-register',
        '--audio',
        join(dir, 'voice.mp3'),
        '--text',
        join(dir, 'text.txt'),
        '--out',
        out,
      ],
      { FFMPEG: join(dir, 'no-ffmpeg') }
    );
    assert.equal(result.status, 1);
    assert.ok(!existsSync(out));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
