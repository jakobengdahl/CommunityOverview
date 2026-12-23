// covers: tools/demo-recording/lib/voiceover.mjs
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { alignScenario, buildFfmpegArgs, sentenceStarts } from './voiceover.mjs';
import { loadScenario } from './scenario.mjs';

const scenario = loadScenario(new URL('../scenarios/nature-register.json', import.meta.url));
const text = 'One. Two two. Three. Four four. Five.';

test('sentence starts use character weights or supplied timings and reject invalid maps', () => {
  assert.deepEqual(sentenceStarts('A. BBB.', 6), [0, 2]);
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
});
