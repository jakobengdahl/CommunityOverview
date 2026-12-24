import { spawn } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, openSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { createConnection } from 'node:net';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

// Not the dev defaults (8000/5173), so a recording can run beside a dev server.
export const BACKEND_PORT = Number(process.env.DEMO_BACKEND_PORT || 8790);
export const WEB_PORT = Number(process.env.DEMO_WEB_PORT || 5190);
export const APP_URL = `http://127.0.0.1:${WEB_PORT}`;
const VITE_CONFIG = fileURLToPath(new URL('../vite.demo.config.mjs', import.meta.url));
const DEFAULT_SEED_FILE = fileURLToPath(new URL('../seed/demo-graph.json', import.meta.url));

/**
 * The graph seed, schema and config profile a take runs on. A run's own
 * files (`--seed`, `--schema`) win over the scenario's repo-relative ones,
 * which win over the profile's defaults. Throws when a file is missing, so a
 * run fails before anything is recorded.
 */
export function takeData(repoRoot, scenario = {}, { seed, schema } = {}) {
  const fromRepo = (path) => path && resolve(repoRoot, path);
  const demoSeed = scenario.demoProfile && join(repoRoot, 'config', 'demo', 'graph.json');
  const data = {
    seedFile: seed || fromRepo(scenario.seed) || demoSeed || DEFAULT_SEED_FILE,
    schemaFile: schema || fromRepo(scenario.schema) || '',
    profile: scenario.demoProfile ? 'demo' : 'default',
  };
  for (const file of [data.seedFile, data.schemaFile]) {
    if (file && !existsSync(file)) throw new Error(`${file} does not exist`);
  }
  return data;
}

/** Resolves a package as the web workspace sees it, wherever npm placed it. */
export function requireFromWeb(repoRoot) {
  return createRequire(join(repoRoot, 'frontend', 'web', 'package.json'));
}

function viteBin(repoRoot) {
  return join(dirname(requireFromWeb(repoRoot).resolve('vite/package.json')), 'bin', 'vite.js');
}

function portInUse(port) {
  return new Promise((resolve) => {
    const socket = createConnection({ port, host: '127.0.0.1' });
    socket.once('connect', () => {
      socket.destroy();
      resolve(true);
    });
    socket.once('error', () => resolve(false));
  });
}

async function waitForUrl(url, timeoutMs, child) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) {
      throw new Error(`${url}: server exited with ${child.exitCode}; see ${child.logFile}`);
    }
    try {
      const response = await fetch(url);
      if (response.ok) return;
    } catch {
      // Not listening yet.
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error(`${url} did not come up within ${timeoutMs / 1000}s; see ${child.logFile}`);
}

// What the backend process needs from the shell to find Python and its
// packages; nothing that configures the app itself.
const INHERITED_ENV = [
  'PATH',
  'HOME',
  'USER',
  'LOGNAME',
  'LANG',
  'LC_ALL',
  'LC_CTYPE',
  'TMPDIR',
  'TEMP',
  'TMP',
  'SYSTEMROOT',
  'VIRTUAL_ENV',
  'PYTHONPATH',
];

/**
 * Environment for a backend that can only see the demo graph. Only the
 * process basics are inherited from the shell, .env loading is switched off,
 * and every setting that reaches storage, integrations or auth is set
 * explicitly: python-dotenv never overrides a variable that is already set,
 * so on versions without PYTHON_DOTENV_DISABLED a repo-root .env still cannot
 * point a recording at real state, a real key or a configured integration.
 */
export function demoBackendEnv(
  workDir,
  baseEnv = process.env,
  profile = 'default',
  schemaFile = ''
) {
  const inherited = Object.fromEntries(
    INHERITED_ENV.filter((key) => baseEnv[key] !== undefined).map((key) => [key, baseEnv[key]])
  );
  return {
    ...inherited,
    PYTHON_DOTENV_DISABLED: '1',
    CONFIG_PROFILE: profile,
    GRAPH_BACKEND: 'file',
    SESSION_BACKEND: 'file',
    ATTACHMENT_BACKEND: 'file',
    GRAPH_FILE: join(workDir, 'graph', 'graph.json'),
    SESSIONS_DIR: join(workDir, 'sessions'),
    ATTACHMENT_DIR: join(workDir, 'attachments'),
    EMBEDDINGS_FILE: join(workDir, 'embeddings.pkl'),
    GRAPH_POSTGRES_DSN: '',
    FEDERATION_FILE: join(workDir, 'config', 'federation.json'),
    GRAPH_FEDERATION_CONFIG: '',
    // Blank explicit config paths fall back to the tenant config dir, so it
    // must be blank too or a .env could still pick federation and schema.
    COMMUNITYOVERVIEW_TENANT_CONFIG_DIR: '',
    // A take's own schema comes in as an argument, never from the shell.
    SCHEMA_FILE: schemaFile,
    GRAPH_SCHEMA_CONFIG: '',
    IMPORT_JOBS_DB: join(workDir, 'import_jobs.db'),
    COMMUNITYOVERVIEW_PRIVATE_STATE_DIR: join(workDir, 'private-state'),
    AGENTS_ENABLED: 'false',
    AGENTS_RUN_HISTORY_DB: join(workDir, 'agent_runs.db'),
    AGENTS_GOVERNANCE_DB: join(workDir, 'agent_governance.db'),
    MCP_INTEGRATIONS: '',
    COMMUNITYOVERVIEW_FUNCTIONS_ROOT: join(workDir, 'functions'),
    COMMUNITYOVERVIEW_FUNCTIONS_ENABLED: '{}',
    COMMUNITYOVERVIEW_FUNCTIONS_WEBHOOK_GRAPHS: '{}',
    COMMUNITYOVERVIEW_FUNCTIONS_SCHEDULE_GRAPHS: '{}',
    FUNCTION_WEBHOOKS_ENABLED: 'false',
    AUTH_ENABLED: 'false',
    MCP_AUTH_ENABLED: 'false',
    // The chat panel mounts only when an LLM reports as available. The key is
    // a placeholder: the recorder answers every chat request in the browser,
    // so nothing is ever sent to a provider.
    LLM_PROVIDER: 'claude',
    ANTHROPIC_API_KEY: 'demo-recording-stub-key',
    OPENAI_API_KEY: '',
    OPENAI_BASE_URL: '',
    BRAVE_API_KEY: '',
  };
}

/**
 * Starts the backend on fresh copies of `seedFile` and `schemaFile` (when
 * given; else the profile's schema) and the Vite dev server.
 * Refuses to run when either port is taken: attaching to a server someone
 * already started would record whatever graph that server holds.
 */
export async function startServers({
  repoRoot,
  workDir,
  seedFile,
  schemaFile = '',
  profile = 'default',
  log = console.log,
}) {
  for (const port of [BACKEND_PORT, WEB_PORT]) {
    if (await portInUse(port)) {
      throw new Error(
        `port ${port} is in use; stop that server or set DEMO_BACKEND_PORT / DEMO_WEB_PORT`
      );
    }
  }
  mkdirSync(join(workDir, 'graph'), { recursive: true });
  mkdirSync(join(workDir, 'config'), { recursive: true });
  copyFileSync(seedFile, join(workDir, 'graph', 'graph.json'));
  // A copy, so schema edits made during a take never reach the source file.
  const schemaCopy = schemaFile && join(workDir, 'config', 'schema_config.json');
  if (schemaCopy) copyFileSync(schemaFile, schemaCopy);
  writeFileSync(
    join(workDir, 'config', 'federation.json'),
    JSON.stringify({ federation: { enabled: false, graphs: [] } })
  );

  // Each server logs to a file in the work directory, named in any error.
  const children = [];
  const start = (name, command, args, options) => {
    const logFile = join(workDir, `${name}.log`);
    const out = openSync(logFile, 'w');
    const child = spawn(command, args, { stdio: ['ignore', out, out], ...options });
    child.logFile = logFile;
    children.push(child);
    return child;
  };
  // Waits for the exits, so the next scenario finds both ports free again.
  const stop = () =>
    Promise.all(
      children
        .filter((child) => child.exitCode === null && child.signalCode === null)
        .map(
          (child) =>
            new Promise((resolve) => {
              child.once('exit', resolve);
              child.kill('SIGTERM');
            })
        )
    );

  try {
    log(`starting backend on :${BACKEND_PORT} with the demo graph`);
    const backend = start(
      'backend',
      process.env.PYTHON || 'python3',
      [
        '-m',
        'uvicorn',
        'backend.api_host.server:get_app',
        '--factory',
        '--host',
        '127.0.0.1',
        '--port',
        String(BACKEND_PORT),
      ],
      { cwd: repoRoot, env: demoBackendEnv(workDir, process.env, profile, schemaCopy) }
    );
    await waitForUrl(`http://127.0.0.1:${BACKEND_PORT}/health`, 120_000, backend);

    log(`starting web dev server on :${WEB_PORT}`);
    // Vite itself rather than `npm run dev`, so stopping the child stops the server.
    const frontend = start(
      'web',
      process.execPath,
      [
        viteBin(repoRoot),
        '--config',
        VITE_CONFIG,
        '--configLoader',
        'native',
        '--host',
        '127.0.0.1',
      ],
      {
        cwd: join(repoRoot, 'frontend', 'web'),
        env: {
          ...process.env,
          DEMO_BACKEND_PORT: String(BACKEND_PORT),
          DEMO_WEB_PORT: String(WEB_PORT),
        },
      }
    );
    await waitForUrl(`${APP_URL}/`, 120_000, frontend);
  } catch (error) {
    await stop();
    throw error;
  }
  return { stop };
}
