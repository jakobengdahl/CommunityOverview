#!/usr/bin/env node
/**
 * Records demo videos from scenario files. See README.md in this directory.
 *
 *   node tools/demo-recording/record.mjs                 # every scenario
 *   node tools/demo-recording/record.mjs ask-assistant   # one, by id or path
 *   node tools/demo-recording/record.mjs --captions-only # captions, no browser
 *   node tools/demo-recording/record.mjs --serve         # demo stack for manual takes
 *   node tools/demo-recording/record.mjs --scale 1.2     # 1920x1080 frames
 */
import { spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { scenarioOutputs, writeTake } from './lib/outputs.mjs';
import { captureSize, LANGUAGES, loadScenario } from './lib/scenario.mjs';
import { takeData } from './lib/servers.mjs';
import { alignScenario, buildFfmpegArgs, narrationDuration } from './lib/voiceover.mjs';

const TOOL_DIR = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(TOOL_DIR, '..', '..');
const SCENARIO_DIR = join(TOOL_DIR, 'scenarios');

const NUMBER_FLAGS = {
  '--scale': 'scale',
  '--crf': 'crf',
  '--tolerance-ms': 'toleranceMs',
};

function parseArgs(argv) {
  const args = { names: [], captionsOnly: false, out: join(TOOL_DIR, 'out'), scale: 1 };
  const value = (i) => {
    if (!argv[i + 1] || argv[i + 1].startsWith('--'))
      throw new Error(`Missing value for ${argv[i]}`);
    return argv[i + 1];
  };
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === '--captions-only') args.captionsOnly = true;
    else if (argv[i] === '--serve') args.serve = true;
    else if (['--audio', '--text', '--timings', '--seed', '--schema'].includes(argv[i])) {
      args[argv[i].slice(2)] = resolve(value(i));
      i += 1;
    } else if (NUMBER_FLAGS[argv[i]]) {
      args[NUMBER_FLAGS[argv[i]]] = Number(value(i));
      i += 1;
    } else if (argv[i] === '--out') args.out = resolve(argv[(i += 1)]);
    else if (argv[i] === '--help' || argv[i] === '-h') args.help = true;
    else args.names.push(argv[i]);
  }
  return args;
}

function scenarioPaths(names) {
  if (names.length === 0) {
    return readdirSync(SCENARIO_DIR)
      .filter((file) => file.endsWith('.json'))
      .sort()
      .map((file) => join(SCENARIO_DIR, file));
  }
  return names.map((name) =>
    name.endsWith('.json') ? resolve(name) : join(SCENARIO_DIR, `${name}.json`)
  );
}

/** An ffmpeg that can encode H.264, or null. Playwright's bundled one cannot. */
function findFfmpeg() {
  const candidate = process.env.FFMPEG || 'ffmpeg';
  const probe = spawnSync(candidate, ['-hide_banner', '-encoders'], { encoding: 'utf8' });
  return probe.status === 0 && probe.stdout.includes('libx264') ? candidate : null;
}

function toMp4(ffmpeg, webm, mp4, audio, duration, crf) {
  const result = spawnSync(ffmpeg, buildFfmpegArgs(webm, mp4, audio, duration, { crf }), {
    stdio: 'inherit',
  });
  if (result.status !== 0) throw new Error(`ffmpeg failed converting ${webm}`);
}

/**
 * The demo stack on its own, for takes no script can drive (an MCP client
 * such as Claude). Runs until Ctrl-C; the seed copy is discarded on exit.
 */
async function serve(data) {
  const { startServers, APP_URL, BACKEND_PORT } = await import('./lib/servers.mjs');
  const workDir = mkdtempSync(join(tmpdir(), 'demo-serve-'));
  const servers = await startServers({ repoRoot: REPO_ROOT, workDir, ...data });
  console.log(`web app:      ${APP_URL}/`);
  console.log(`MCP endpoint: http://127.0.0.1:${BACKEND_PORT}/mcp`);
  console.log('Ctrl-C stops both servers and discards the demo graph.');
  await new Promise((resolve) => process.once('SIGINT', resolve));
  await servers.stop();
  rmSync(workDir, { recursive: true, force: true });
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    console.log(
      'usage: record.mjs [scenario-id | path.json ...] [--captions-only] [--out DIR] [--audio MP3 --text FILE [--timings JSON]]\n' +
        '                  [--seed GRAPH.json] [--schema SCHEMA.json] [--scale N] [--crf N] [--tolerance-ms MS]\n' +
        '       record.mjs --serve [--seed GRAPH.json] [--schema SCHEMA.json]'
    );
    return;
  }
  if (
    Boolean(args.audio) !== Boolean(args.text) ||
    (args.timings && !args.audio) ||
    (args.audio && (args.names.length !== 1 || args.captionsOnly || args.serve))
  ) {
    throw new Error(
      'Use --audio and --text together for exactly one scenario, optionally with --timings'
    );
  }
  // Checked before anything starts, so a bad value cannot cost a take.
  captureSize(args.scale);
  if (args.crf !== undefined && !(Number.isInteger(args.crf) && args.crf >= 0 && args.crf <= 51))
    throw new Error('--crf must be a whole number from 0 to 51');
  if (
    args.toleranceMs !== undefined &&
    !(Number.isInteger(args.toleranceMs) && args.toleranceMs >= 0)
  )
    throw new Error('--tolerance-ms must be a whole number of ms, 0 or more');
  const overrides = { seed: args.seed, schema: args.schema };
  if (args.serve) {
    await serve(takeData(REPO_ROOT, {}, overrides));
    return;
  }
  let scenarios = scenarioPaths(args.names).map(loadScenario);

  if (args.captionsOnly) {
    for (const scenario of scenarios) {
      const outputs = scenarioOutputs(args.out, scenario);
      // An empty take: an earlier take's video was timed by the steps as they
      // were then, so it goes rather than sit beside captions it may not match.
      await writeTake(scenario, outputs, async () => {});
      console.log(`${scenario.id}: captions written to ${outputs.dir}; earlier video removed`);
    }
    return;
  }

  const data = new Map(scenarios.map((s) => [s.id, takeData(REPO_ROOT, s, overrides)]));
  const ffmpeg = findFfmpeg();
  if (!ffmpeg && args.audio) {
    // A silent take with unaligned steps is not what was asked for.
    throw new Error(
      'Narration needs an ffmpeg with libx264 (set FFMPEG=/path/to/ffmpeg); nothing recorded'
    );
  }
  if (!ffmpeg) {
    console.log('no ffmpeg with libx264 found (set FFMPEG=/path/to/ffmpeg); skipping mp4');
  }
  // Imported here so --captions-only needs no browser or installed workspace.
  const { startServers } = await import('./lib/servers.mjs');
  const { recordScenario } = await import('./lib/runner.mjs');

  let duration;
  if (args.audio) {
    duration = narrationDuration(process.env.FFPROBE || 'ffprobe', args.audio);
    const text = readFileSync(args.text, 'utf8');
    const timings = args.timings ? JSON.parse(readFileSync(args.timings, 'utf8')) : undefined;
    scenarios = scenarios.map((scenario) => alignScenario(scenario, text, duration, timings));
  }
  for (const scenario of scenarios) {
    const outputs = scenarioOutputs(args.out, scenario);
    await writeTake(scenario, outputs, async () => {
      // A fresh copy of the seed per scenario, so every recording starts from
      // the same graph and no run sees what an earlier one created.
      const workDir = mkdtempSync(join(tmpdir(), `demo-${scenario.id}-`));
      const servers = await startServers({
        repoRoot: REPO_ROOT,
        workDir,
        ...data.get(scenario.id),
      });
      try {
        console.log(`${scenario.id}: recording`);
        await recordScenario({
          scenario,
          repoRoot: REPO_ROOT,
          outputs,
          scale: args.scale,
          toleranceMs: args.toleranceMs,
        });
      } finally {
        await servers.stop();
        rmSync(workDir, { recursive: true, force: true });
      }
      if (ffmpeg) toMp4(ffmpeg, outputs.webm, outputs.mp4, args.audio, duration, args.crf);
    });
    const written = [
      outputs.webm,
      outputs.mp4,
      outputs.poster,
      ...LANGUAGES.map(outputs.captions),
    ].filter((path) => existsSync(path));
    console.log(`${scenario.id}: wrote\n  ${written.join('\n  ')}`);
  }
}

main().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
