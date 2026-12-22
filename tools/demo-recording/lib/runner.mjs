import { pathToFileURL } from 'node:url';
import { installCursorOverlay } from './cursor.mjs';
import { buildTimeline, DEFAULT_MOVE_MS, DEFAULT_TYPE_DELAY_MS, VIEWPORT } from './scenario.mjs';
import { APP_URL, requireFromWeb } from './servers.mjs';

// How far a step may run past its slot before the recording is refused: past
// this the captions, generated from the planned slots, visibly lag the video.
export const OVERRUN_TOLERANCE_MS = 250;
const FRAME_MS = 16;
const FIXED_CLOCK = '2026-03-02T09:30:00Z';
const PRESS_MS = 90;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, Math.max(0, ms)));
const easeInOut = (t) => (t < 0.5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2);

async function loadChromium(repoRoot) {
  // The web workspace's Playwright, so recordings use the browser build its
  // e2e specs already installed; the app runtime gains no dependency.
  const entry = requireFromWeb(repoRoot).resolve('@playwright/test');
  const playwright = await import(pathToFileURL(entry).href);
  return playwright.chromium ?? playwright.default.chromium;
}

function titleCard(title) {
  const escaped = title.replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
  return (
    '<body style="margin:0;height:100vh;display:grid;place-items:center;' +
    'background:#10302b;color:#f4f1ea;font:600 44px system-ui,sans-serif">' +
    `<div>${escaped}</div></body>`
  );
}

/** Keep browser requests local and answer chat with synthetic replies only. */
export async function guardRequests(context, replies = []) {
  let index = 0;
  await context.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== APP_URL) return route.abort();
    if (url.pathname !== '/ui/chat/stream') return route.continue();
    if (replies.length === 0) return route.abort();
    const {
      content,
      toolUsed = null,
      toolResult = null,
    } = replies[Math.min(index, replies.length - 1)];
    index += 1;
    const events = [
      { kind: 'llm_started', round: 1 },
      { kind: 'chat_finished', response: { content, toolUsed, toolResult } },
    ];
    await route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      body: events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''),
    });
  });
}

function locate(page, target) {
  if (target.selector) return page.locator(target.selector).first();
  const node = page.locator('.react-flow__node', { hasText: target.node }).first();
  return target.handle ? node.locator(`.react-flow__handle.${target.handle}`).first() : node;
}

/** Drives the mouse and keyboard on a fixed schedule, mirroring it in the overlay. */
class Pointer {
  constructor(page, { moveMs, typeDelayMs }) {
    this.page = page;
    this.moveMs = moveMs;
    this.typeDelayMs = typeDelayMs;
    this.x = VIEWPORT.width / 2;
    this.y = VIEWPORT.height / 2;
  }

  async centerOf(target, timeout) {
    if (target.point) return target.point;
    const locator = locate(this.page, target);
    await locator.waitFor({ state: 'visible', timeout });
    const box = await locator.boundingBox();
    if (!box) throw new Error(`${JSON.stringify(target)} has no layout box`);
    return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  }

  // Positions come from elapsed time, not a frame count: a mouse event over
  // the canvas can take 100 ms or more to dispatch, so a fixed number of
  // frames would make the move's length depend on the machine.
  async moveTo({ x, y }) {
    const from = { x: this.x, y: this.y };
    const started = Date.now();
    for (;;) {
      const t = Math.min(1, (Date.now() - started) / this.moveMs);
      const eased = easeInOut(t);
      await this.page.mouse.move(from.x + (x - from.x) * eased, from.y + (y - from.y) * eased);
      if (t === 1) break;
      await sleep(FRAME_MS);
    }
    this.x = x;
    this.y = y;
  }

  // Each key on its own scheduled time, so a slow keystroke delays only
  // itself rather than every key after it.
  async type(text) {
    const started = Date.now();
    for (const [i, char] of [...text].entries()) {
      await sleep(started + i * this.typeDelayMs - Date.now());
      await this.page.keyboard.type(char);
    }
  }

  async click(point) {
    await this.moveTo(point);
    await this.page.mouse.down();
    await sleep(PRESS_MS);
    await this.page.mouse.up();
  }
}

async function runStep(page, pointer, step, timeout) {
  switch (step.action) {
    case 'open':
      // Settled, not just parsed: later steps' cursor moves stutter while the
      // app is still busy starting up, and their slots do not allow for that.
      await page.goto(new URL(step.path, APP_URL).href, { waitUntil: 'networkidle', timeout });
      // A first event, so the overlay cursor is drawn before anything moves.
      await page.mouse.move(pointer.x, pointer.y);
      break;
    case 'click':
      await pointer.click(await pointer.centerOf(step.target, timeout));
      break;
    case 'type':
      await pointer.click(await pointer.centerOf(step.target, timeout));
      await pointer.type(step.text);
      break;
    case 'move':
      await pointer.moveTo(await pointer.centerOf(step.target, timeout));
      break;
    case 'press':
      await page.keyboard.press(step.key);
      break;
    case 'drag': {
      const from = await pointer.centerOf(step.from, timeout);
      await pointer.moveTo(from);
      await page.mouse.down();
      // Resolved after pressing: the target may only show its handle on hover.
      await pointer.moveTo(await pointer.centerOf(step.to, timeout));
      await page.mouse.up();
      break;
    }
    case 'pause':
      break;
    default:
      throw new Error(`unknown action ${step.action}`);
  }
  if (step.waitFor) await locate(page, step.waitFor).waitFor({ state: 'visible', timeout });
}

/**
 * Records `scenario` to `outputs.webm` and `outputs.poster`. Each step starts on its
 * planned time and must finish inside its slot, so the video follows the
 * timeline the captions are generated from.
 */
export async function recordScenario({ scenario, repoRoot, outputs, log = console.log }) {
  const chromium = await loadChromium(repoRoot);
  const browser = await chromium.launch();
  try {
    // An unrecorded first load: Vite compiles modules on first request, which
    // would otherwise make the recorded load slow and of varying length.
    const warmupContext = await browser.newContext({ viewport: VIEWPORT });
    await guardRequests(warmupContext);
    const warmup = await warmupContext.newPage();
    await warmup.goto(APP_URL, { waitUntil: 'networkidle' });
    await warmup.locator('.react-flow').waitFor({ state: 'visible', timeout: 120_000 });
    await warmupContext.close();

    const context = await browser.newContext({
      viewport: VIEWPORT,
      deviceScaleFactor: 1,
      locale: 'en-US',
      timezoneId: 'UTC',
      colorScheme: 'light',
      storageState: {
        cookies: [],
        origins: [
          {
            origin: APP_URL,
            localStorage: [
              { name: 'first_run_guide_dismissed', value: 'true' },
              { name: 'app_language', value: 'en' },
            ],
          },
        ],
      },
    });
    await context.addInitScript(installCursorOverlay);
    // Timestamps the app shows (chat messages, history) read the same in
    // every take; timers still run, so the app behaves as it does live.
    await context.clock.setFixedTime(new Date(FIXED_CLOCK));
    await guardRequests(context, scenario.chatReplies);

    const page = await context.newPage();
    // The timeline starts on the first frame the screencast delivers, which is
    // also the video's first frame; the title card makes sure one is painted.
    let firstFrame;
    const started = new Promise((resolve) => {
      firstFrame = resolve;
    });
    await page.screencast.start({
      path: outputs.webm,
      size: VIEWPORT,
      onFrame: () => firstFrame(Date.now()),
    });
    await page.setContent(titleCard(scenario.title.en));
    const t0 = await started;
    const pointer = new Pointer(page, {
      moveMs: scenario.moveMs ?? DEFAULT_MOVE_MS,
      typeDelayMs: scenario.typeDelayMs ?? DEFAULT_TYPE_DELAY_MS,
    });

    for (const { step, endMs } of buildTimeline(scenario)) {
      log(`  ${step.id} (${step.action})`);
      const timeout = Math.max(1000, t0 + endMs - Date.now());
      try {
        await runStep(page, pointer, step, timeout);
      } catch (error) {
        throw new Error(`step "${step.id}" failed: ${error.message.split('\n')[0]}`);
      }
      if (step.id === scenario.poster) await page.screenshot({ path: outputs.poster });
      const overrun = Date.now() - (t0 + endMs);
      if (process.env.DEMO_VERBOSE) log(`    slack ${-overrun} ms`);
      if (overrun > OVERRUN_TOLERANCE_MS) {
        throw new Error(
          `step "${step.id}" overran its ${step.durationMs} ms slot by ${overrun} ms; ` +
            'raise its durationMs so the captions stay in sync'
        );
      }
      await sleep(-overrun);
    }
    if (!scenario.poster) await page.screenshot({ path: outputs.poster });

    await page.screencast.stop();
    await context.close();
  } finally {
    await browser.close();
  }
}
