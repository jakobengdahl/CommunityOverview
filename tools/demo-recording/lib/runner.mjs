import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { installCursorOverlay } from './cursor.mjs';
import {
  buildTimeline,
  captureSize,
  DEFAULT_MOVE_MS,
  DEFAULT_TYPE_DELAY_MS,
  OPTIONAL_WAIT_MS,
  PRESS_MS,
  VIEWPORT,
} from './scenario.mjs';
import { APP_URL, requireFromWeb } from './servers.mjs';

// How far a step may run past its slot before the recording is refused: past
// this the captions, generated from the planned slots, visibly lag the video.
// The default; a run can loosen it (--tolerance-ms) for a slower machine.
export const OVERRUN_TOLERANCE_MS = 250;
// Present while an open step's preparation runs, so the cover is drawn into
// the page it loads and into no later one.
const COVER_COOKIE = 'demo_recording_cover';
const COVER_ID = 'demo-cover';
const SLIDE_FADE_MS = 500;
const FRAME_MS = 16;
const FIXED_CLOCK = '2026-03-02T09:30:00Z';

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, Math.max(0, ms)));
const easeInOut = (t) => (t < 0.5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2);

async function loadChromium(repoRoot) {
  // The web workspace's Playwright, so recordings use the browser build its
  // e2e specs already installed; the app runtime gains no dependency.
  const entry = requireFromWeb(repoRoot).resolve('@playwright/test');
  const playwright = await import(pathToFileURL(entry).href);
  return playwright.chromium ?? playwright.default.chromium;
}

const TITLE_STYLE =
  'display:grid;place-items:center;background:#10302b;color:#f4f1ea;' +
  'font:600 44px system-ui,sans-serif';

function titleCard(title, slide) {
  const escaped = title.replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
  const style = slide ? slideStyle(slide) : TITLE_STYLE;
  return `<body style="margin:0;height:100vh;${style}"><div>${slide ? '' : escaped}</div></body>`;
}

/** An illustration as the full-screen background of a cover. */
function slideStyle(url) {
  return `background:#f4f1ea url(${url}) center/cover no-repeat;`;
}

function slideUrl(repoRoot, path) {
  const svg = readFileSync(join(repoRoot, path));
  return `data:image/svg+xml;base64,${svg.toString('base64')}`;
}

/**
 * Shows an illustration over the app, or with no `url` fades out the one
 * showing. A new one fades in over the last, which goes once it is covered.
 */
async function setSlide(page, url) {
  await page.evaluate(
    ({ id, style, fade }) => {
      const old = document.querySelectorAll(`#${id}`);
      const drop = () => old.forEach((el) => el.remove());
      if (!style) {
        old.forEach((el) =>
          el.animate([{ opacity: 1 }, { opacity: 0 }], { duration: fade, fill: 'forwards' })
        );
        setTimeout(drop, fade);
        return;
      }
      const slide = document.createElement('div');
      slide.id = id;
      slide.style.cssText = `position:fixed;inset:0;z-index:2147483647;pointer-events:none;${style}`;
      const hideCursor = document.createElement('style');
      hideCursor.textContent = '#demo-cursor { visibility: hidden; }';
      slide.append(hideCursor);
      document.documentElement.append(slide);
      slide.animate([{ opacity: 0 }, { opacity: 1 }], { duration: fade });
      setTimeout(drop, fade);
    },
    { id: COVER_ID, style: url && slideStyle(url), fade: SLIDE_FADE_MS }
  );
}

/**
 * The title card again, drawn over the app from its first paint while an
 * open step prepares the view, so the recording shows the prepared view and
 * not the clicks that led to it. The cursor overlay is hidden with it, or it
 * would float over the card, following those clicks.
 */
function installCover({ title, cookie, id, style }) {
  const covering = () => {
    try {
      return document.cookie.split('; ').includes(`${cookie}=1`);
    } catch {
      return false; // an opaque origin, such as the title card's page
    }
  };
  if (!covering()) return;
  const observer = new MutationObserver(() => add());
  const add = () => {
    // The cookie goes before the cover does, so removing it stays final.
    if (!covering()) return observer.disconnect();
    if (document.getElementById(id) || !document.documentElement) return;
    const cover = document.createElement('div');
    cover.id = id;
    cover.textContent = title;
    cover.style.cssText = `position:fixed;inset:0;z-index:2147483647;pointer-events:none;${style}`;
    const hideCursor = document.createElement('style');
    hideCursor.textContent = '#demo-cursor { visibility: hidden; }';
    cover.append(hideCursor);
    document.documentElement.append(cover);
  };
  add();
  // The app may replace the document's children while it boots.
  observer.observe(document, { childList: true, subtree: true });
}

/**
 * Watches for the next frame Chromium paints and gives its time as
 * `painted`, from a small screencast of its own. Playwright's `onFrame` cannot tell: at a fractional
 * scale such as 1.2 Chromium reports a fractional viewport width, which
 * Playwright's protocol rejects, so the callback never runs while the
 * recording itself is unaffected. Within a frame of Playwright's own at scale 1.
 */
async function watchFirstFrame(context, page) {
  const cdp = await context.newCDPSession(page);
  const painted = new Promise((resolve) => {
    cdp.once('Page.screencastFrame', () => {
      resolve(Date.now());
      cdp.detach().catch(() => {});
    });
  });
  await cdp.send('Page.startScreencast', { format: 'jpeg', quality: 10, maxWidth: 160 });
  return { painted };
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

/** One preparation entry, run directly: no cursor animation, under the cover. */
async function prepare(page, entry, timeout) {
  if (entry.action === 'wait') await sleep(entry.ms);
  else if (entry.action === 'press') await page.keyboard.press(entry.key);
  else if (entry.target.point)
    await page.mouse[entry.action](entry.target.point.x, entry.target.point.y);
  else {
    const locator = locate(page, entry.target);
    // An optional target, such as a notice that only sometimes shows, is
    // skipped when it does not appear.
    if (entry.optional) {
      const shown = await locator.waitFor({ state: 'visible', timeout: OPTIONAL_WAIT_MS }).then(
        () => true,
        () => false
      );
      if (!shown) return;
    }
    await locator[entry.action]({ timeout });
  }
  if (entry.waitFor) await locate(page, entry.waitFor).waitFor({ state: 'visible', timeout });
}

async function runStep(page, pointer, step, timeout) {
  switch (step.action) {
    case 'open':
      if (step.prepare || step.slide) {
        await page.context().addCookies([{ name: COVER_COOKIE, value: '1', url: APP_URL }]);
      }
      // Settled, not just parsed: later steps' cursor moves stutter while the
      // app is still busy starting up, and their slots do not allow for that.
      await page.goto(new URL(step.path, APP_URL).href, { waitUntil: 'networkidle', timeout });
      if (step.prepare || step.slide) {
        for (const entry of step.prepare ?? []) await prepare(page, entry, timeout);
        await page.context().clearCookies({ name: COVER_COOKIE });
        // A slide stays up until a later step replaces or drops it.
        if (!step.slide)
          await page.evaluate((id) => document.getElementById(id)?.remove(), COVER_ID);
      }
      // A first event, so the overlay cursor is drawn before anything moves;
      // it also puts it back where the pointer was before any preparation.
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
    case 'dblclick': {
      const point = await pointer.centerOf(step.target, timeout);
      await pointer.moveTo(point);
      await page.mouse.dblclick(point.x, point.y);
      break;
    }
    case 'wait':
      await sleep(step.ms);
      break;
    case 'sequence':
      // Several actions in one slot, e.g. everything one narration sentence shows.
      for (const entry of step.steps) await runStep(page, pointer, entry, timeout);
      break;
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
export async function recordScenario({
  scenario,
  repoRoot,
  outputs,
  scale = 1,
  toleranceMs = OVERRUN_TOLERANCE_MS,
  log = console.log,
}) {
  const size = captureSize(scale);
  const chromium = await loadChromium(repoRoot);
  // The context's deviceScaleFactor alone scales screenshots, but headless
  // Chromium still delivers screencast frames at CSS size, padded to `size`.
  // The flag renders the window itself at the scale.
  const browser = await chromium.launch({
    args: scale === 1 ? [] : [`--force-device-scale-factor=${scale}`],
  });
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
      deviceScaleFactor: scale,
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
    const slides = scenario.steps.map((step) => step.slide && slideUrl(repoRoot, step.slide));
    if (scenario.steps.some((step) => step.prepare || step.slide)) {
      await context.addInitScript(installCover, {
        title: slides[0] ? '' : scenario.title.en,
        cookie: COVER_COOKIE,
        id: COVER_ID,
        style: slides[0] ? slideStyle(slides[0]) : TITLE_STYLE,
      });
    }
    // Timestamps the app shows (chat messages, history) read the same in
    // every take; timers still run, so the app behaves as it does live.
    await context.clock.setFixedTime(new Date(FIXED_CLOCK));
    await guardRequests(context, scenario.chatReplies);

    const page = await context.newPage();
    // The timeline starts on the first frame painted once recording runs,
    // which is also the video's first frame; the title card makes sure one is.
    await page.screencast.start({ path: outputs.webm, size });
    const { painted } = await watchFirstFrame(context, page);
    await page.setContent(titleCard(scenario.title.en, slides[0]));
    const t0 = await painted;
    const pointer = new Pointer(page, {
      moveMs: scenario.moveMs ?? DEFAULT_MOVE_MS,
      typeDelayMs: scenario.typeDelayMs ?? DEFAULT_TYPE_DELAY_MS,
    });

    for (const [i, { step, endMs }] of buildTimeline(scenario).entries()) {
      log(`  ${step.id} (${step.action})`);
      const timeout = Math.max(1000, t0 + endMs - Date.now());
      try {
        if (i > 0 && slides[i] !== slides[i - 1]) await setSlide(page, slides[i]);
        await runStep(page, pointer, step, timeout);
      } catch (error) {
        throw new Error(`step "${step.id}" failed: ${error.message.split('\n')[0]}`);
      }
      if (step.id === scenario.poster) await page.screenshot({ path: outputs.poster });
      const overrun = Date.now() - (t0 + endMs);
      if (process.env.DEMO_VERBOSE) log(`    slack ${-overrun} ms`);
      if (overrun > toleranceMs) {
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
