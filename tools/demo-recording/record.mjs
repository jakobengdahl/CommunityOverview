#!/usr/bin/env node
/**
 * Records demo videos from scenario files. See README.md in this directory.
 *
 *   node tools/demo-recording/record.mjs                 # every scenario
 *   node tools/demo-recording/record.mjs ask-assistant   # one, by id or path
 *   node tools/demo-recording/record.mjs --captions-only # captions, no browser
 *   node tools/demo-recording/record.mjs --serve         # demo stack for manual takes
 */
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildWebVtt } from './lib/captions.mjs';
import { LANGUAGES, loadScenario } from './lib/scenario.mjs';

const TOOL_DIR = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(TOOL_DIR, '..', '..');
const SCENARIO_DIR = join(TOOL_DIR, 'scenarios');
const SEED_FILE = join(TOOL_DIR, 'seed', 'demo-graph.json');

function parseArgs(argv) {
  const args = { names: [], captionsOnly: false, out: join(TOOL_DIR, 'out') };
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === '--captions-only') args.captionsOnly = true;
    else if (argv[i] === '--serve') args.serve = true;
    else if (argv[i] === '--out') args.out = resolve(argv[(i += 1)]);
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

function toMp4(ffmpeg, webm, mp4) {
  const result = spawnSync(
    ffmpeg,
    [
      '-y',
      '-loglevel',
      'error',
      '-i',
      webm,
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
      mp4,
    ],
    { stdio: 'inherit' }
  );
  if (result.status !== 0) throw new Error(`ffmpeg failed converting ${webm}`);
}

/**
 * The demo stack on its own, for takes no script can drive (an MCP client
 * such as Claude). Runs until Ctrl-C; the seed copy is discarded on exit.
 */
async function serve() {
  const { startServers, APP_URL, BACKEND_PORT } = await import('./lib/servers.mjs');
  const workDir = mkdtempSync(join(tmpdir(), 'demo-serve-'));
  const servers = await startServers({ repoRoot: REPO_ROOT, workDir, seedFile: SEED_FILE });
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
      'usage: record.mjs [scenario-id | path.json ...] [--captions-only] [--out DIR] | --serve'
    );
    return;
  }
  if (args.serve) {
    await serve();
    return;
  }
  const scenarios = scenarioPaths(args.names).map(loadScenario);

  const outputsFor = (scenario) => {
    const dir = join(args.out, scenario.id);
    mkdirSync(dir, { recursive: true });
    return {
      dir,
      webm: join(dir, `${scenario.id}.webm`),
      mp4: join(dir, `${scenario.id}.mp4`),
      poster: join(dir, `${scenario.id}.poster.png`),
      captions: (lang) => join(dir, `${scenario.id}.${lang}.vtt`),
    };
  };

  for (const scenario of scenarios) {
    const outputs = outputsFor(scenario);
    for (const lang of LANGUAGES) {
      writeFileSync(outputs.captions(lang), buildWebVtt(scenario, lang));
    }
    console.log(`${scenario.id}: captions written to ${outputs.dir}`);
  }
  if (args.captionsOnly) return;

  // Imported here so --captions-only needs no browser or installed workspace.
  const { startServers } = await import('./lib/servers.mjs');
  const { recordScenario } = await import('./lib/runner.mjs');
  const ffmpeg = findFfmpeg();
  if (!ffmpeg) {
    console.log('no ffmpeg with libx264 found (set FFMPEG=/path/to/ffmpeg); skipping mp4');
  }

  for (const scenario of scenarios) {
    const outputs = outputsFor(scenario);
    // A fresh copy of the seed per scenario, so every recording starts from
    // the same graph and no run sees what an earlier one created.
    const workDir = mkdtempSync(join(tmpdir(), `demo-${scenario.id}-`));
    const servers = await startServers({ repoRoot: REPO_ROOT, workDir, seedFile: SEED_FILE });
    try {
      console.log(`${scenario.id}: recording`);
      await recordScenario({ scenario, repoRoot: REPO_ROOT, outputs });
    } finally {
      await servers.stop();
    }
    if (ffmpeg) toMp4(ffmpeg, outputs.webm, outputs.mp4);
    else rmSync(outputs.mp4, { force: true });
    rmSync(workDir, { recursive: true, force: true });
    const written = [outputs.webm, outputs.mp4, outputs.poster].filter((path) => existsSync(path));
    console.log(`${scenario.id}: wrote\n  ${written.join('\n  ')}`);
  }
}

main().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
