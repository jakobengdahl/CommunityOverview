import { readFileSync } from 'node:fs';
import { expect } from '@playwright/test';

/**
 * Shared setup for the desktop specs.
 *
 * The backend Playwright starts writes to its own e2e graph file, which begins
 * empty, so a spec that needs something to find has to put it there itself.
 * Names carry a random token: the file persists between runs and specs run in
 * parallel, so a fixed name would match leftovers from another test.
 */

/** The English UI strings, so a spec finds a control by its key, not its wording. */
export const uiText = JSON.parse(
  readFileSync(new URL('../../src/i18n/en.json', import.meta.url), 'utf8')
);

export function uniqueToken() {
  return `e2e${Date.now().toString(36)}${Math.random().toString(36).slice(2, 7)}`;
}

/** Creates a node through the REST API and returns it as the backend stored it. */
export async function seedNode(request, { name, type = 'Actor', description = 'e2e seed node' }) {
  const response = await request.post('/api/nodes', {
    data: { nodes: [{ name, type, description }], edges: [] },
  });
  expect(response.ok(), `seeding ${name} failed: ${response.status()}`).toBe(true);
  const body = await response.json();
  expect(body.added_node_ids).toHaveLength(1);
  return { id: body.added_node_ids[0], name, type };
}

/** Canvas nodes whose visible text contains `name`. */
export function canvasNode(page, name) {
  return page.locator('.react-flow__node', { hasText: name });
}

/**
 * The search bar beside the header. An empty canvas shows a second search box
 * of its own, so the shared class alone matches two.
 */
export function headerSearch(page) {
  return page.locator('#guide-target-search');
}

/** Opens the session drawer, which hangs off the title in the header. */
export async function openSessionDrawer(page) {
  await page.locator('.floating-header-title').click();
  await expect(page.locator('.session-drawer')).toHaveClass(/\bopen\b/);
}

/**
 * Types into the floating search, waits for `name` to be offered and picks it
 * with Enter. The search bar has no submit button: typing (debounced, two or
 * more characters) opens the dropdown and Enter takes the highlighted result.
 */
export async function addNodeViaSearch(page, query, name) {
  const search = headerSearch(page);
  const input = search.locator('.floating-search-input');
  await input.fill(query);
  // Enter takes the highlighted result, so the node has to be the one highlighted.
  const highlighted = search.locator(
    '.floating-search-result.selected .floating-search-result-name'
  );
  await expect(highlighted).toHaveText(name, { timeout: 15000 });
  await input.press('Enter');
  await expect(canvasNode(page, name)).toBeVisible({ timeout: 15000 });
}

/**
 * Answers the user preference routes as a signed-in user's server would, from
 * state kept for this page. The e2e backend runs without sign-in, where every
 * preference stays at its default and cannot be saved.
 */
export async function mockSignedInPreferences(page, preferences = { hideClassicSurfaces: false }) {
  const state = { ...preferences };
  await page.route('**/api/user-preferences', async (route) => {
    if (route.request().method() === 'PUT') Object.assign(state, route.request().postDataJSON());
    await route.fulfill({ json: { signed_in: true, preferences: state } });
  });
}

/**
 * Flips "Command box only" in Settings and closes the dialog. `openMenu` opens
 * the session drawer, which stays open after the dialog closes.
 */
export async function toggleCommandBoxOnly(page, openMenu, pressed) {
  const drawer = page.locator('.session-drawer');
  if (!(await drawer.evaluate((el) => el.classList.contains('open')))) await openMenu();
  await expect(drawer).toHaveClass(/\bopen\b/);
  await page.locator('.session-drawer-item', { hasText: 'Settings' }).click();
  const toggle = page.getByRole('switch', { name: 'Command box only' });
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-checked', String(pressed));
  await page.locator('.settings-dialog-close').click();
}
