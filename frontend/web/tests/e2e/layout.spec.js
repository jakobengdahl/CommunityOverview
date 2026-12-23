import { test, expect } from '@playwright/test';
import { headerSearch } from './helpers';

/**
 * Floating panels at the narrowest desktop width the design is checked
 * against: each sits at least 16 px from the window edges and none covers
 * another.
 */
const PANELS = [
  '.floating-header-bar',
  '#guide-target-search',
  '.empty-canvas',
  '.floating-toolbar',
  '.chat-panel-floating',
  '.chat-panel-minimized',
  '.react-flow__controls',
  '.react-flow__minimap',
];

test('panels keep a 16 px margin and do not overlap at 1280 px', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  // The minimap is off by default; a user can turn it on in Settings.
  await page.addInitScript(() => localStorage.setItem('show_minimap', 'true'));
  await page.goto('/');
  await expect(page.locator('.react-flow')).toBeVisible();
  // The search bar is placed by measurement once the header has rendered.
  await expect(headerSearch(page)).toHaveCSS('transform', 'matrix(1, 0, 0, 1, 0, 0)');

  // These two wait for what the server says about access and the assistant.
  await expect(page.locator('.empty-canvas')).toBeVisible();
  await expect(page.locator('.chat-panel-floating')).toBeVisible();

  const boxes = [];
  for (const selector of PANELS) {
    for (const panel of await page.locator(selector).all()) {
      if (!(await panel.isVisible())) continue;
      // Measure at rest: the chat panel slides in from 20 px to the right.
      await panel.evaluate((el) =>
        Promise.all(el.getAnimations().map((a) => a.finished.catch(() => null)))
      );
      boxes.push({ selector, ...(await panel.boundingBox()) });
    }
  }
  expect(boxes.map((b) => b.selector)).toEqual(
    expect.arrayContaining([
      '.floating-header-bar',
      '#guide-target-search',
      '.empty-canvas',
      '.floating-toolbar',
      '.chat-panel-floating',
      '.react-flow__minimap',
    ])
  );

  for (const b of boxes) {
    expect(b.x, `${b.selector} left`).toBeGreaterThanOrEqual(16);
    expect(b.y, `${b.selector} top`).toBeGreaterThanOrEqual(16);
    expect(1280 - (b.x + b.width), `${b.selector} right`).toBeGreaterThanOrEqual(16 - 0.5);
    expect(800 - (b.y + b.height), `${b.selector} bottom`).toBeGreaterThanOrEqual(16 - 0.5);
  }
  for (const [i, a] of boxes.entries()) {
    for (const b of boxes.slice(i + 1)) {
      const apart =
        a.x + a.width <= b.x ||
        b.x + b.width <= a.x ||
        a.y + a.height <= b.y ||
        b.y + b.height <= a.y;
      expect(apart, `${a.selector} and ${b.selector} overlap`).toBe(true);
    }
  }
});
