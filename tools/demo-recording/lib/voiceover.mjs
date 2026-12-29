import { spawnSync } from 'node:child_process';
import { validateScenario } from './scenario.mjs';

// Sentences end at punctuation followed by whitespace, or at the end of the text.
export function sentenceStarts(text, duration, timings) {
  const sentences = text
    .trim()
    .match(/[\s\S]+?(?:[.!?]+(?=\s|$)|$)/gu)
    ?.map((s) => s.trim());
  if (!sentences?.length || !(Number.isFinite(duration) && duration > 0)) {
    throw new Error('Narration needs text and a positive audio duration');
  }
  let starts;
  if (timings !== undefined) {
    if (
      !timings ||
      Array.isArray(timings) ||
      typeof timings !== 'object' ||
      Object.keys(timings).length !== sentences.length
    )
      throw new Error('Timing file must contain every sentence index');
    starts = sentences.map((_, i) => timings[i]);
    if (
      starts.some(
        (value, i) =>
          !Number.isFinite(value) || value < 0 || value >= duration || (i && value <= starts[i - 1])
      )
    ) {
      throw new Error('Sentence start times must increase within the narration');
    }
  } else {
    const lengths = sentences.map((s) => [...s].length);
    const total = lengths.reduce((a, b) => a + b, 0);
    let elapsed = 0;
    starts = lengths.map((length) => {
      const start = (duration * elapsed) / total;
      elapsed += length;
      return start;
    });
  }
  return starts;
}

export function alignScenario(scenario, text, duration, timings) {
  const starts = sentenceStarts(text, duration, timings);
  const indices = scenario.steps.map((step) => step.sentenceIndex);
  if (
    indices[0] !== 0 ||
    starts[0] !== 0 ||
    indices.some(
      (index, i) =>
        !Number.isInteger(index) ||
        index < 0 ||
        index >= starts.length ||
        (i && index <= indices[i - 1])
    )
  ) {
    throw new Error('Steps need increasing sentenceIndex values, starting at sentence 0 at time 0');
  }
  const points = indices.map((index) => Math.round(starts[index] * 1000));
  points.push(Math.round(duration * 1000));
  const aligned = {
    ...scenario,
    steps: scenario.steps.map((step, i) => ({ ...step, durationMs: points[i + 1] - points[i] })),
  };
  const errors = validateScenario(aligned);
  if (errors.length)
    throw new Error(`Narration timing does not fit the plan:\n  - ${errors.join('\n  - ')}`);
  return aligned;
}

export const DEFAULT_CRF = 20;

/** A lower `crf` gives higher quality and a larger file (libx264 takes 0-51). */
export function buildFfmpegArgs(webm, mp4, audio, duration, { crf = DEFAULT_CRF } = {}) {
  const args = ['-y', '-loglevel', 'error', '-i', webm];
  if (audio)
    args.push(
      '-i',
      audio,
      '-filter_complex',
      `[0:v]tpad=stop_mode=clone:stop_duration=${duration},trim=duration=${duration},setpts=PTS-STARTPTS[v]`,
      '-map',
      '[v]',
      '-map',
      '1:a:0',
      '-t',
      String(duration),
      '-c:a',
      'aac'
    );
  args.push(
    '-c:v',
    'libx264',
    '-preset',
    'slow',
    '-crf',
    String(crf),
    '-pix_fmt',
    'yuv420p',
    '-r',
    '25',
    '-movflags',
    '+faststart',
    mp4
  );
  return args;
}

export function narrationDuration(ffprobe, audio) {
  const result = spawnSync(
    ffprobe,
    [
      '-v',
      'error',
      '-show_entries',
      'format=duration',
      '-of',
      'default=noprint_wrappers=1:nokey=1',
      audio,
    ],
    { encoding: 'utf8' }
  );
  const duration = Number(result.stdout?.trim());
  if (result.status !== 0 || !(Number.isFinite(duration) && duration > 0))
    throw new Error(
      'Cannot read narration duration; install ffprobe or set FFPROBE and check the audio file'
    );
  return duration;
}
