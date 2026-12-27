#!/usr/bin/env node
// Product explainer films: timing sheets, narration and finished renders.
//
// Each film is a scenario in ../scenarios/film-<film>.json whose steps are the
// script's numbered sentences, one step per sentence, with the narration as
// the step's caption (en and sv). This tool turns a scenario into a finished
// film per language:
//
//   node tools/demo-recording/films/films.mjs sheet  <film|all> [<lang>]    timing sheets from estimated narration
//   node tools/demo-recording/films/films.mjs text   <film> <lang>          the exact text to send to ElevenLabs
//   node tools/demo-recording/films/films.mjs voice  <film> <lang>          generate narration (ELEVENLABS_API_KEY), then render
//   node tools/demo-recording/films/films.mjs render <film> <lang> [--audio narration.mp3 [--timings starts.json]]
//
// Options: --dest DIR (default tools/demo-recording/out/films, git-ignored), --scale N (default 1.2,
// 1920x1080). `render` without --audio makes a silent film timed to the
// estimated narration; with --audio, sentence boundaries come from --timings
// (a JSON array of sentence starts in seconds) or else from the narration's
// pauses, and wherever a sentence is shorter than what the screen
// needs to show, silence is added after it, so the picture never has to be
// rushed. The padded narration is muxed into the mp4.
import { spawnSync } from 'node:child_process';
import {
  copyFileSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadScenario, plannedActionMs } from '../lib/scenario.mjs';

const TOOL_DIR = join(dirname(fileURLToPath(import.meta.url)), '..');
const REPO = join(TOOL_DIR, '..', '..');
export const VOICES = { en: 'JBFqnCBsd6RMkjVDRZzb', sv: 'zyfJspwEDo0sxPeFmtsn' }; // George, Malin
export const MODEL = 'eleven_multilingual_v2';
const CPS = { en: 16, sv: 13.4 }; // characters per second from the voice test
const GAP_S = 0.7; // pause after each sentence in the estimate
const BREAK = '<break time="0.8s" />'; // between sentences in the ElevenLabs text
const MIN_BREAK_S = 0.5; // a sentence-break pause is at least this long
const BREAK_MARGIN = 1.2; // and this much longer than any pause inside a sentence
const OPEN_MARGIN_MS = 4000; // page load behind the title card
const STEP_MARGIN_MS = 600;
const TAIL_S = 1.2; // hold after the last sentence
const END_CARD_S = 4.5; // how long the film's end card shows
const END_FADE_S = 0.5;

const FFMPEG = process.env.FFMPEG || 'ffmpeg';
const FFPROBE = process.env.FFPROBE || 'ffprobe';

export function films() {
  return [
    'intro',
    '01-find-learning',
    '02-investments-risks',
    '03-ask-assistant',
    '04-share-picture',
  ];
}

export function scenarioFor(film) {
  return loadScenario(join(TOOL_DIR, 'scenarios', `film-${film}.json`));
}

export function sentencesOf(scenario, lang) {
  return scenario.steps.map((step, i) => {
    if (step.sentenceIndex !== i)
      throw new Error(`${scenario.id}: step ${i} must have sentenceIndex ${i}`);
    return step.caption[lang];
  });
}

/** Seconds of screen time each sentence's step needs at the least. */
export function neededSeconds(scenario) {
  return scenario.steps.map((step) => {
    const acting =
      step.action === 'sequence' ? step.steps.filter((e) => e.action !== 'wait').length : 1;
    const margin = step.action === 'open' ? OPEN_MARGIN_MS : STEP_MARGIN_MS;
    return (plannedActionMs(step, scenario) + Math.max(1, acting) * 300 + margin) / 1000;
  });
}

export function estimatedSeconds(sentences, lang) {
  return sentences.map((s) => [...s].length / CPS[lang] + GAP_S);
}

/** Slot per sentence: the spoken length, stretched where the screen needs longer. */
export function plan(spoken, needed) {
  const slots = spoken.map((s, i) => Math.max(s, needed[i]));
  const starts = slots.map((_, i) => slots.slice(0, i).reduce((a, b) => a + b, 0));
  return { slots, starts, total: starts.at(-1) + slots.at(-1) + TAIL_S };
}

export function narrationText(sentences) {
  return sentences.join(` ${BREAK} `);
}

/** Cut points between sentences: the middle of the longest pauses, or null. */
export function cutsFromSilences(silences, count, duration) {
  const length = (s) => s.end - s.start;
  const inner = silences
    .filter((s) => s.start > 0.05 && s.end < duration - 0.05)
    .sort((a, b) => length(b) - length(a));
  if (inner.length < count - 1) return null;
  // Only a clear gap between the break tags' pauses and every other pause
  // tells them apart; anything closer needs measured starts (--timings).
  const shortest = count > 1 ? length(inner[count - 2]) : Infinity;
  const nextLongest = inner[count - 1] ? length(inner[count - 1]) : 0;
  if (shortest < MIN_BREAK_S || shortest < BREAK_MARGIN * nextLongest) return null;
  const picked = inner.slice(0, count - 1).sort((a, b) => a.start - b.start);
  return [0, ...picked.map((s) => (s.start + s.end) / 2), duration];
}

/**
 * Cut points from measured sentence starts (seconds into the narration), cut
 * just before each sentence's first sound.
 */
export function cutsFromStarts(starts, count, duration) {
  if (
    !Array.isArray(starts) ||
    starts.length !== count ||
    starts.some(
      (s, i) => !Number.isFinite(s) || s < 0 || s >= duration || (i && s <= starts[i - 1])
    )
  )
    throw new Error(`need ${count} increasing sentence starts within the narration`);
  return [0, ...starts.slice(1).map((s, i) => Math.max(s - 0.15, (starts[i] + s) / 2)), duration];
}

/** Sentence starts from ElevenLabs character alignment of `narrationText(sentences)`. */
export function startsFromAlignment(sentences, alignment) {
  const text = narrationText(sentences);
  let from = 0;
  return sentences.map((sentence) => {
    const at = text.indexOf(sentence, from);
    from = at + sentence.length;
    return alignment.character_start_times_seconds[at];
  });
}

/**
 * Whether cut-out sentences are spoken at a plausible pace: a pause inside a
 * sentence that displaced a sentence break shows as one segment far too long
 * or short for its text.
 */
export function plausibleCuts(cuts, sentences, tolerance = 2) {
  const lengths = sentences.map((s) => [...s].length);
  const rate = (cuts.at(-1) - cuts[0]) / lengths.reduce((a, b) => a + b, 0);
  return lengths.every((l, i) => {
    const ratio = (cuts[i + 1] - cuts[i]) / (l * rate);
    return ratio < tolerance && ratio > 1 / tolerance;
  });
}

function run(cmd, args, opts = {}) {
  const r = spawnSync(cmd, args, { encoding: 'utf8', maxBuffer: 64 << 20, ...opts });
  if (r.status !== 0) throw new Error(`${cmd} failed: ${(r.stderr || '').slice(-2000)}`);
  return r;
}

function probeDuration(file) {
  return Number(
    run(FFPROBE, [
      '-v',
      'error',
      '-show_entries',
      'format=duration',
      '-of',
      'csv=p=0',
      file,
    ]).stdout.trim()
  );
}

function silences(file) {
  const r = run(FFMPEG, [
    '-hide_banner',
    '-i',
    file,
    '-af',
    'silencedetect=noise=-35dB:d=0.35',
    '-f',
    'null',
    '-',
  ]);
  const out = [];
  let start = null;
  for (const line of r.stderr.split('\n')) {
    const s = line.match(/silence_start: ([\d.]+)/);
    const e = line.match(/silence_end: ([\d.]+)/);
    if (s) start = Number(s[1]);
    if (e && start !== null) (out.push({ start, end: Number(e[1]) }), (start = null));
  }
  return out;
}

const fmt = (s) => {
  const m = Math.floor(s / 60);
  return `${m}:${(s - m * 60).toFixed(2).padStart(5, '0')}`;
};

function describe(entry) {
  const t = entry.target;
  const what = t ? (t.node ? `"${t.node}"` : t.selector ? `\`${t.selector}\`` : 'a point') : '';
  switch (entry.action) {
    case 'open':
      return 'title card, then the prepared overview';
    case 'pause':
      return 'hold';
    case 'type':
      return `type "${entry.text}" in ${what}`;
    case 'press':
      return `press ${entry.key}`;
    case 'wait':
      return null;
    case 'sequence':
      return entry.steps.map(describe).filter(Boolean).join('; ');
    default:
      return `${entry.action} ${what}`;
  }
}

/** A Markdown table cell: backslashes first, then pipes, so neither breaks the row. */
const cell = (text) => text.replace(/\\/g, '\\\\').replace(/\|/g, '\\|');

function writeSheet(dir, scenario, film, lang, sentences, timing, source) {
  const rows = sentences.map((text, i) => ({
    sentence: i + 1,
    start: +timing.starts[i].toFixed(2),
    end: +(timing.starts[i] + timing.slots[i]).toFixed(2),
    narration: text,
    screen: describe(scenario.steps[i]),
  }));
  const sheet = {
    film,
    lang,
    scenario: scenario.id,
    voice: VOICES[lang],
    model: MODEL,
    source,
    duration: +timing.total.toFixed(2),
    rows,
  };
  writeFileSync(join(dir, `${film}.${lang}.timing.json`), JSON.stringify(sheet, null, 2) + '\n');
  const md = [
    `# ${scenario.title[lang]} (${lang})`,
    '',
    `Scenario \`${scenario.id}\`, ${source}. Length ${fmt(timing.total)}. Voice ${lang === 'en' ? 'George' : 'Malin'} (\`${VOICES[lang]}\`), \`${MODEL}\`.`,
    '',
    '| # | Start | End | Narration | On screen |',
    '|---|---|---|---|---|',
    ...rows.map(
      (r) =>
        `| ${r.sentence} | ${fmt(r.start)} | ${fmt(r.end)} | ${cell(r.narration)} | ${cell(r.screen)} |`
    ),
    '',
  ].join('\n');
  writeFileSync(join(dir, `${film}.${lang}.timing.md`), md);
}

/** Splits the narration at its pauses and pads each sentence to its slot. */
function padNarration(audio, sentences, needed, work, starts) {
  const duration = probeDuration(audio);
  const cuts = starts
    ? cutsFromStarts(starts, sentences.length, duration)
    : cutsFromSilences(silences(audio), sentences.length, duration);
  // Guessing would put padding inside speech and shift every later sentence.
  if (!cuts || (!starts && !plausibleCuts(cuts, sentences)))
    throw new Error(
      `cannot find ${sentences.length - 1} sentence breaks in ${audio}; ` +
        'generate it from `films.mjs text`, whose break tags leave a clear pause after each sentence'
    );
  const spoken = cuts.slice(1).map((c, i) => c - cuts[i]);
  const bounds = spoken.map((_, i) => spoken.slice(0, i).reduce((a, b) => a + b, 0));
  const timing = plan(spoken, needed);
  const parts = spoken.map((len, i) => {
    const pad = timing.slots[i] - len + (i === spoken.length - 1 ? TAIL_S : 0);
    return `[0:a]atrim=start=${bounds[i].toFixed(3)}:end=${(bounds[i] + len).toFixed(3)},asetpts=PTS-STARTPTS,apad=pad_dur=${pad.toFixed(3)}[s${i}]`;
  });
  const out = join(work, 'narration.padded.mp3');
  run(FFMPEG, [
    '-y',
    '-loglevel',
    'error',
    '-i',
    audio,
    '-filter_complex',
    `${parts.join(';')};${spoken.map((_, i) => `[s${i}]`).join('')}concat=n=${spoken.length}:v=0:a=1[a]`,
    '-map',
    '[a]',
    '-ar',
    '44100',
    '-c:a',
    'libmp3lame',
    '-b:a',
    '160k',
    out,
  ]);
  return { audio: out, timing: { ...timing, total: probeDuration(out) } };
}

function silentNarration(timing, work) {
  const out = join(work, 'silence.mp3');
  run(FFMPEG, [
    '-y',
    '-loglevel',
    'error',
    '-f',
    'lavfi',
    '-i',
    'anullsrc=r=44100:cl=mono',
    '-t',
    timing.total.toFixed(3),
    '-c:a',
    'libmp3lame',
    '-b:a',
    '64k',
    out,
  ]);
  return out;
}

function stills(mp4, dir, film, lang, timing) {
  const n = timing.starts.length;
  const picks = [
    ...new Set(
      [1, Math.round(n / 3), Math.round((2 * n) / 3), n - 1].map((i) =>
        Math.min(n - 1, Math.max(0, i))
      )
    ),
  ];
  return picks.map((i, k) => {
    const at =
      timing.starts[i] + Math.min(timing.slots[i] - 0.3, Math.max(1.5, timing.slots[i] * 0.75));
    const file = join(dir, `${film}.${lang}.still-${k + 1}.png`);
    run(FFMPEG, [
      '-y',
      '-loglevel',
      'error',
      '-ss',
      at.toFixed(2),
      '-i',
      mp4,
      '-frames:v',
      '1',
      file,
    ]);
    return file;
  });
}

/** Fades the film into its end card, silent and in the film's own language. */
function addEndCard(source, out, card, lang, work) {
  const [width, height] = run(FFPROBE, [
    '-v',
    'error',
    '-select_streams',
    'v:0',
    '-show_entries',
    'stream=width,height',
    '-of',
    'csv=p=0',
    source,
  ])
    .stdout.trim()
    .split(',')
    .map(Number);
  const lines = [
    ['name', 0.38, 0.085],
    ['invitation', 0.52, 0.05],
    ['note', 0.88, 0.026],
  ].map(([key, y, size]) => {
    // From a file, so no character of the text can be read as filter syntax.
    writeFileSync(join(work, `end-${key}.txt`), card[key][lang]);
    return (
      `drawtext=font='DejaVu Sans':textfile=end-${key}.txt:expansion=none:fontcolor=0xf4f1ea:` +
      `fontsize=${Math.round(height * size)}:x=(w-text_w)/2:y=${Math.round(height * y)}`
    );
  });
  const start = probeDuration(source) - END_FADE_S;
  run(
    FFMPEG,
    [
      '-y',
      '-loglevel',
      'error',
      '-i',
      resolve(source),
      '-f',
      'lavfi',
      '-i',
      `color=c=0x10302b:s=${width}x${height}:r=25:d=${END_CARD_S}`,
      '-filter_complex',
      `[0:v]fps=25,format=yuv420p,settb=AVTB[film];[1:v]${lines.join(',')},format=yuv420p,settb=AVTB[card];` +
        `[film][card]xfade=transition=fade:duration=${END_FADE_S}:offset=${start.toFixed(3)}[v];` +
        `[0:a]apad=pad_dur=${END_CARD_S - END_FADE_S}[a]`,
      '-map',
      '[v]',
      '-map',
      '[a]',
      '-c:v',
      'libx264',
      '-preset',
      'slow',
      '-crf',
      '20',
      '-c:a',
      'aac',
      '-b:a',
      '160k',
      '-movflags',
      '+faststart',
      resolve(out),
    ],
    { cwd: work }
  );
}

function render(film, lang, opts) {
  const scenario = scenarioFor(film);
  const sentences = sentencesOf(scenario, lang);
  const needed = neededSeconds(scenario);
  const dir = join(opts.dest, film, lang);
  mkdirSync(dir, { recursive: true });
  const work = mkdtempSync(join(tmpdir(), `film-${film}-${lang}-`));
  let audio, timing, source;
  if (opts.audio) {
    const starts = opts.starts ?? (opts.timings && JSON.parse(readFileSync(opts.timings, 'utf8')));
    ({ audio, timing } = padNarration(opts.audio, sentences, needed, work, starts));
    source = `narration ${opts.audio.split('/').pop()}`;
  } else {
    timing = plan(estimatedSeconds(sentences, lang), needed);
    audio = silentNarration(timing, work);
    source = `silent, timed to estimated narration at ${CPS[lang]} characters/second`;
  }
  const text = join(work, 'narration.txt');
  writeFileSync(text, sentences.join('\n') + '\n');
  const timings = join(work, 'timings.json');
  writeFileSync(
    timings,
    JSON.stringify(Object.fromEntries(timing.starts.map((s, i) => [i, +s.toFixed(3)])))
  );
  const takes = join(work, 'take');
  const rec = spawnSync(
    process.execPath,
    [
      join(TOOL_DIR, 'record.mjs'),
      scenario.id,
      '--audio',
      audio,
      '--text',
      text,
      '--timings',
      timings,
      '--scale',
      String(opts.scale),
      '--out',
      takes,
    ],
    { cwd: REPO, stdio: 'inherit' }
  );
  if (rec.status !== 0) throw new Error(`recording ${scenario.id} failed`);
  const take = join(takes, scenario.id);
  const mp4 = join(dir, `${film}.${lang}.mp4`);
  const vtt = join(dir, `${film}.${lang}.vtt`);
  const recorded = join(take, `${scenario.id}.mp4`);
  if (scenario.endCard) addEndCard(recorded, mp4, scenario.endCard, lang, work);
  else copyFileSync(recorded, mp4);
  copyFileSync(join(take, `${scenario.id}.${lang}.vtt`), vtt);
  if (opts.audio) copyFileSync(audio, join(dir, `${film}.${lang}.narration.mp3`)); // as padded and muxed
  const style =
    'FontName=DejaVu Sans,FontSize=15,PrimaryColour=&H00FFFFFF,BorderStyle=3,Outline=6,BackColour=&H99000000,OutlineColour=&H99000000,Shadow=0,MarginV=22';
  run(
    FFMPEG,
    [
      '-y',
      '-loglevel',
      'error',
      '-i',
      mp4,
      '-vf',
      // Relative to cwd: a filter argument would misparse a path with : or '.
      `subtitles=${film}.${lang}.vtt:force_style='${style}'`,
      '-c:v',
      'libx264',
      '-preset',
      'slow',
      '-crf',
      '20',
      '-pix_fmt',
      'yuv420p',
      '-c:a',
      'copy',
      '-movflags',
      '+faststart',
      join(dir, `${film}.${lang}.captioned.mp4`),
    ],
    { cwd: dir }
  );
  writeSheet(dir, scenario, film, lang, sentences, timing, source);
  stills(mp4, dir, film, lang, timing);
  console.log(`${film} ${lang}: ${fmt(probeDuration(mp4))} -> ${dir}`);
}

async function voice(film, lang, opts) {
  const key = opts.key;
  if (!key) throw new Error('Set ELEVENLABS_API_KEY (never commit or print it)');
  const sentences = sentencesOf(scenarioFor(film), lang);
  const res = await fetch(
    `https://api.elevenlabs.io/v1/text-to-speech/${VOICES[lang]}/with-timestamps?output_format=mp3_44100_128`,
    {
      method: 'POST',
      headers: { 'xi-api-key': key, 'content-type': 'application/json' },
      body: JSON.stringify({ text: narrationText(sentences), model_id: MODEL }),
    }
  );
  if (!res.ok)
    throw new Error(`ElevenLabs answered ${res.status}: ${(await res.text()).slice(0, 300)}`);
  const { audio_base64: audio, alignment } = await res.json();
  const dir = join(opts.dest, film, lang);
  mkdirSync(dir, { recursive: true });
  const raw = join(dir, `${film}.${lang}.narration.raw.mp3`);
  writeFileSync(raw, Buffer.from(audio, 'base64'));
  const starts = startsFromAlignment(sentences, alignment);
  writeFileSync(join(dir, `${film}.${lang}.sentence-starts.json`), JSON.stringify(starts) + '\n');
  render(film, lang, { ...opts, audio: raw, starts });
}

function sheet(film, lang, opts) {
  const scenario = scenarioFor(film);
  const sentences = sentencesOf(scenario, lang);
  const dir = join(opts.dest, film, lang);
  mkdirSync(dir, { recursive: true });
  writeSheet(
    dir,
    scenario,
    film,
    lang,
    sentences,
    plan(estimatedSeconds(sentences, lang), neededSeconds(scenario)),
    `estimated narration at ${CPS[lang]} characters/second; re-timed to the real narration at render`
  );
  console.log(`${film} ${lang}: sheet in ${dir}`);
}

async function main(argv) {
  // Read once; no child process (recorder, ffmpeg) needs the key.
  const key = process.env.ELEVENLABS_API_KEY;
  delete process.env.ELEVENLABS_API_KEY;
  const opts = { dest: join(TOOL_DIR, 'out', 'films'), scale: 1.2, key };
  const rest = [];
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--dest') opts.dest = argv[++i];
    else if (argv[i] === '--scale') opts.scale = Number(argv[++i]);
    else if (argv[i] === '--audio') opts.audio = argv[++i];
    else if (argv[i] === '--timings') opts.timings = argv[++i];
    else rest.push(argv[i]);
  }
  const [cmd, film, lang] = rest;
  const langs = lang ? [lang] : ['en', 'sv'];
  const list = film === 'all' ? films() : [film];
  if (
    !['sheet', 'text', 'voice', 'render'].includes(cmd) ||
    !film ||
    list.some((f) => !films().includes(f)) ||
    langs.some((l) => !VOICES[l])
  ) {
    console.error(
      `usage: films.mjs <sheet|text|voice|render> <${films().join('|')}|all> [en|sv] [--audio MP3 [--timings JSON]] [--dest DIR] [--scale N]`
    );
    process.exit(2);
  }
  opts.dest = resolve(opts.dest); // ffmpeg runs inside the destination for the captions
  if (opts.audio && !existsSync(opts.audio)) throw new Error(`${opts.audio} not found`);
  if (opts.timings && !opts.audio) throw new Error('--timings needs --audio');
  for (const f of list)
    for (const l of langs) {
      if (cmd === 'sheet') sheet(f, l, opts);
      else if (cmd === 'text') console.log(narrationText(sentencesOf(scenarioFor(f), l)));
      else if (cmd === 'voice') await voice(f, l, opts);
      else render(f, l, opts);
    }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  main(process.argv.slice(2)).catch((error) => {
    console.error(error.message);
    process.exit(1);
  });
}
