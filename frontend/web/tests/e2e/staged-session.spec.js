// covers: frontend/web/src/components/WriteModeBar.jsx
import { test, expect } from '@playwright/test';
import {
  addNodeViaSearch,
  canvasNode,
  headerSearch,
  openSessionDrawer,
  seedNode,
  uiText,
  uniqueToken,
} from './helpers';

// Each test walks a whole staged-session flow across several round trips.
test.describe.configure({ timeout: 90000 });

/**
 * Staged sessions through the real UI (docs/SESSION_OVERLAY_CONTRACT.md §17):
 * create a staged session, edit a node in it, see the edit held out of the
 * graph, review it against a conflicting edit made directly in the graph,
 * resolve and merge it, then stage another edit and discard it. The workshop
 * acceptance (§21, S7) adds two sessions kept apart, search composed per
 * session, and a selective merge; its API-level half is
 * backend/api_host/tests/test_staged_session_acceptance.py.
 *
 * Needs the backend with GRAPH_STAGED_SESSIONS=true (playwright.config.js
 * starts it that way). Runs in the non-required "Desktop e2e" CI job; locally
 * with `npm run test:e2e`.
 */

async function readMainNode(request, id) {
  const response = await request.get(`/api/nodes/${encodeURIComponent(id)}`);
  expect(response.ok()).toBe(true);
  return (await response.json()).node;
}

async function editDescription(page, name, description) {
  const node = canvasNode(page, name);
  // The edit button shows only while hovered, and a re-render of the node can
  // take it away between the hover and the click: hover and click together.
  await expect(async () => {
    await node.hover();
    await node.locator('.graph-edit-button').click({ timeout: 2000 });
  }).toPass({ timeout: 20000 });
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByTestId('staged-edit-notice')).toBeVisible();
  await dialog.locator('.node-optional-fields > summary').click();
  await dialog.locator('#description').fill(description);
  await dialog.locator('button[type="submit"]').click();
  await expect(dialog).toBeHidden();
}

test('session controls stay on one row across desktop and mobile', async ({ page, request }) => {
  const token = uniqueToken();
  const node = await seedNode(request, { name: `Layout ${token}` });
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.goto('/');
  await addNodeViaSearch(page, token, node.name);
  const header = page.locator('.floating-header-bar');
  const search = headerSearch(page);
  const history = page.locator('.node-history-toggle');
  await expect(history).toBeVisible();
  const assertRow = async () => {
    const h = await header.boundingBox();
    const s = await search.boundingBox();
    expect(Math.abs(h.y - s.y)).toBeLessThan(4);
    expect(s.x).toBeGreaterThanOrEqual(h.x + h.width);
  };
  await assertRow();
  await page.setViewportSize({ width: 1280, height: 800 });
  await openSessionDrawer(page);
  await expect(page.locator('.floating-header-title')).toHaveClass(/is-expanded/);
  // The drawer grows out of the header: under the bar and clear of the search.
  const drawer = page.locator('.session-drawer');
  await drawer.evaluate((element) =>
    Promise.all(element.getAnimations().map((animation) => animation.finished))
  );
  const barBox = await header.boundingBox();
  const drawerBox = await drawer.boundingBox();
  expect(drawerBox.y).toBeGreaterThanOrEqual(barBox.y + barBox.height - 1);
  expect(drawerBox.x + drawerBox.width).toBeLessThanOrEqual((await search.boundingBox()).x);
  await assertRow();
  await history.click();
  await expect(page.getByRole('dialog', { name: 'Recent nodes' })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog', { name: 'Recent nodes' })).toBeHidden();
  await page.setViewportSize({ width: 390, height: 844 });
  const topbar = page.locator('.mobile-shell-topbar');
  await expect(topbar.locator('.node-history-toggle')).toBeVisible();
  await expect(topbar.getByTestId('write-mode-direct')).toBeVisible();
  const bar = await topbar.boundingBox();
  for (const selector of [
    '.mobile-shell-topbar-title',
    '.node-history-toggle',
    '.mobile-shell-topbar-clear',
  ]) {
    const box = await topbar.locator(selector).boundingBox();
    expect(box.y).toBeGreaterThanOrEqual(bar.y - 1);
    expect(box.y + box.height).toBeLessThanOrEqual(bar.y + bar.height + 1);
  }
});

test('open desktop drawer keeps search and staged status visible beside a long graph name', async ({
  page,
}) => {
  const graphName = 'A very long graph name that cannot fit in the remaining header space '.repeat(
    3
  );
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.route('**/api/stats**', async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.federation = { ...body.federation, local_graph_name: graphName };
    await route.fulfill({ response, json: body });
  });
  await page.goto('/');
  await openSessionDrawer(page);
  await page.locator('.session-drawer-item', { hasText: 'Start new session' }).click();
  await page.getByTestId('new-session-staged').click();
  const title = page.locator('.floating-header-title');
  const label = title.locator('span');
  const search = headerSearch(page);
  const staged = page.getByTestId('write-mode-staged');
  await expect(title).toHaveAttribute('title', graphName.trim());
  await expect(title).toHaveText(graphName.trim());
  await expect(staged).toBeVisible();
  await expect(search.locator('.floating-search-input')).toBeVisible();
  await expect(search).not.toHaveClass(/is-collapsed/);
  await expect.poll(() => label.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true);
  expect(await label.evaluate((el) => getComputedStyle(el).textOverflow)).toBe('ellipsis');
  const indicatorBox = await staged.boundingBox();
  const searchBox = await search.boundingBox();
  const headerBox = await page.locator('.floating-header-bar').boundingBox();
  expect(indicatorBox.x + indicatorBox.width).toBeLessThanOrEqual(headerBox.x + headerBox.width);
  expect(headerBox.x + headerBox.width).toBeLessThanOrEqual(searchBox.x);
  expect(indicatorBox.x + indicatorBox.width).toBeLessThanOrEqual(searchBox.x);
  expect(searchBox.x + searchBox.width).toBeLessThanOrEqual(1024);
});

test('staged session: edit, review a conflict, merge, discard', async ({ page, request }) => {
  const token = uniqueToken();
  const seeded = await seedNode(request, {
    name: `Staged ${token}`,
    description: 'as the graph had it',
  });

  await page.goto('/');
  await expect(page.locator('.react-flow')).toBeVisible();
  // Direct editing says so where staging exists.
  await expect(page.getByTestId('write-mode-direct')).toBeVisible();

  // Start a staged session.
  await openSessionDrawer(page);
  await page.locator('.session-drawer-item', { hasText: 'Start new session' }).click();
  await page.getByTestId('new-session-staged').click();
  await expect(page.getByTestId('write-mode-staged')).toBeVisible();
  await expect(page.getByTestId('staged-pending-count')).toHaveText('0');

  // Edit a node in it: the canvas marks it, the count goes up, the graph keeps
  // what it had.
  await addNodeViaSearch(page, token, seeded.name);
  await editDescription(page, seeded.name, 'as the session wants it');
  await expect(page.getByTestId('staged-pending-count')).toHaveText('1');
  await expect(canvasNode(page, seeded.name).locator('.graph-custom-node')).toHaveClass(
    /staged-updated/
  );
  expect((await readMainNode(request, seeded.id)).description).toBe('as the graph had it');

  // Someone edits the same field directly in the graph meanwhile.
  const direct = await request.patch(`/api/nodes/${encodeURIComponent(seeded.id)}`, {
    data: { updates: { description: 'as someone else changed it' } },
  });
  expect(direct.ok()).toBe(true);

  // Review: the conflict shows all three values and needs a decision.
  await page.getByTestId('write-mode-staged').click();
  const review = page.getByTestId('staged-review-dialog');
  await review.getByText('Refresh').click();
  const item = review.getByTestId(`staged-item-node:${seeded.id}`);
  await expect(item).toContainText('Conflict');
  await expect(item).toContainText('as the graph had it');
  await expect(item).toContainText('as the session wants it');
  await expect(item).toContainText('as someone else changed it');
  await item.locator('input[type="checkbox"]').check();
  await review.getByTestId('staged-merge').click();
  await expect(review).toContainText('Choose how to resolve 1 change(s) first');

  await review.getByTestId(`resolution-node:${seeded.id}`).selectOption('take_session');
  await review.getByTestId('staged-merge').click();
  await expect(review).toContainText('Merged 1 change(s) into the graph');
  await expect(review.locator('.staged-review-empty')).toBeVisible();
  expect((await readMainNode(request, seeded.id)).description).toBe('as the session wants it');
  await review.getByRole('button', { name: uiText.staged.keep_here, exact: true }).click();
  await expect(page.getByTestId('staged-pending-count')).toHaveText('0');

  // Stage another edit, then discard it: the graph does not change.
  await editDescription(page, seeded.name, 'a thought better dropped');
  await expect(page.getByTestId('staged-pending-count')).toHaveText('1');
  await page.getByTestId('write-mode-staged').click();
  await review
    .getByTestId(`staged-item-node:${seeded.id}`)
    .locator('input[type="checkbox"]')
    .check();
  await review.getByRole('button', { name: uiText.staged.more_actions, exact: true }).click();
  await review.getByText('Discard 1').click();
  await page.getByRole('button', { name: 'Discard changes', exact: true }).click();
  await expect(review).toContainText('Discarded 1 change(s)');
  await review.getByRole('button', { name: uiText.staged.keep_here, exact: true }).click();
  await expect(page.getByTestId('staged-pending-count')).toHaveText('0');
  expect((await readMainNode(request, seeded.id)).description).toBe('as the session wants it');
  await expect(canvasNode(page, seeded.name)).toContainText(seeded.name);
});

async function startStagedSession(page) {
  await page.goto('/');
  await expect(page.locator('.react-flow')).toBeVisible();
  await openSessionDrawer(page);
  await page.locator('.session-drawer-item', { hasText: 'Start new session' }).click();
  await page.getByTestId('new-session-staged').click();
  await expect(page.getByTestId('write-mode-staged')).toBeVisible();
  await expect.poll(() => new URL(page.url()).searchParams.get('session')).not.toBeNull();
  return new URL(page.url()).searchParams.get('session');
}

test('staged session: live for every participant, replaced staged when deleted', async ({
  browser,
  request,
}) => {
  const token = uniqueToken();
  const seeded = await seedNode(request, { name: `Live ${token}`, description: 'before' });
  const ctxA = await browser.newContext();
  const ctxB = await browser.newContext();
  const a = await ctxA.newPage();
  const b = await ctxB.newPage();

  const sessionId = await startStagedSession(a);
  await addNodeViaSearch(a, token, seeded.name);
  // B joins by link and learns the session is staged from the server.
  await b.goto(`/?session=${sessionId}`);
  await expect(b.getByTestId('write-mode-staged')).toBeVisible();
  await expect(canvasNode(b, seeded.name)).toBeVisible({ timeout: 15000 });

  // A's staged edit reaches B: the count, the marker and the composed content.
  await editDescription(a, seeded.name, 'staged by A');
  await expect(b.getByTestId('staged-pending-count')).toHaveText('1', {
    timeout: 15000,
  });
  await expect(canvasNode(b, seeded.name).locator('.graph-custom-node')).toHaveClass(
    /staged-updated/
  );

  // B deletes the session: the dialog warns its staged change goes with it.
  await openSessionDrawer(b);
  await b.locator('.session-drawer-session.current .session-context-menu-trigger').click();
  await b.locator('.session-context-menu-item.danger').click();
  await expect(b.getByText(uiText.staged.delete_staged_warning)).toBeVisible();
  await b.getByRole('button', { name: 'Delete' }).click();

  // Both land in new staged sessions, never in a direct one (§13).
  for (const page of [a, b]) {
    await expect
      .poll(() => new URL(page.url()).searchParams.get('session'), { timeout: 15000 })
      .not.toBe(sessionId);
    await expect(page.getByTestId('write-mode-staged')).toBeVisible();
    const replacement = new URL(page.url()).searchParams.get('session');
    const payload = await (await request.get(`/api/sessions/${replacement}`)).json();
    expect(payload.write_mode).toBe('staged');
  }
  expect((await readMainNode(request, seeded.id)).description).toBe('before');

  await ctxA.close();
  await ctxB.close();
});

test('switching a direct session to staged asks first, then stages', async ({ page, request }) => {
  const token = uniqueToken();
  const seeded = await seedNode(request, { name: `Switch ${token}`, description: 'before' });
  await page.goto('/');
  await expect(page.getByTestId('write-mode-direct')).toBeVisible();
  await addNodeViaSearch(page, token, seeded.name);

  await page.getByTestId('write-mode-direct').click();
  await page.getByText(uiText.staged.switch_to_staged, { exact: true }).click();
  await expect(page.getByText(uiText.staged.switch_message)).toBeVisible();
  await page.getByRole('button', { name: uiText.staged.switch_confirm, exact: true }).click();
  await expect(page.getByTestId('write-mode-staged')).toBeVisible();

  await editDescription(page, seeded.name, 'held back');
  await expect(page.getByTestId('staged-pending-count')).toHaveText('1');
  expect((await readMainNode(request, seeded.id)).description).toBe('before');
});

/** Offered search results for `query`, once the dropdown shows `expected`. */
async function searchResultNames(page, query, expected) {
  const input = headerSearch(page).locator('.floating-search-input');
  await input.fill(query);
  const names = headerSearch(page).locator('.floating-search-result-name');
  await expect(names.filter({ hasText: expected })).toHaveCount(1, { timeout: 15000 });
  const offered = await names.allInnerTexts();
  await input.fill('');
  return offered;
}

test('two staged sessions stay apart; a selective merge takes an edge with its node', async ({
  browser,
  request,
}) => {
  const token = uniqueToken();
  const hub = await seedNode(request, { name: `Hub ${token}` });
  const kelp = { id: `kelp-${token}`, type: 'Actor', name: `Kelp ${token}` };
  const later = { id: `later-${token}`, type: 'Actor', name: `Later ${token}` };
  const linkId = `link-${token}`;
  const ctxA = await browser.newContext();
  const ctxB = await browser.newContext();
  const a = await ctxA.newPage();
  const b = await ctxB.newPage();
  const sessionA = await startStagedSession(a);
  const sessionB = await startStagedSession(b);

  // B re-reads its diff only on a cue from its own session, so "nothing
  // pending in B" proves nothing until B has been cued after A's work landed.
  // Each probe stages one node into B (named without the token, so B's
  // searches below never offer it) and waits for B to show exactly its own
  // count: anything of A's leaking into B's diff would show on top of it.
  const probeToken = uniqueToken();
  let probes = 0;
  async function expectBHoldsOnlyItsOwnWork() {
    probes += 1;
    const probe = await request.post('/api/nodes', {
      headers: { 'x-communityoverview-session-id': sessionB },
      data: {
        nodes: [{ id: `probe-${probes}-${probeToken}`, type: 'Actor', name: `Probe ${probes}` }],
      },
    });
    expect(probe.ok()).toBe(true);
    await expect(b.getByTestId('staged-pending-count')).toHaveText(`${probes}`, {
      timeout: 15000,
    });
  }

  // A workshop agent stages into A's session over the API, as an MCP client
  // or an import would: two nodes and an edge from one of them into the graph.
  const staged = await request.post('/api/nodes', {
    headers: { 'x-communityoverview-session-id': sessionA },
    data: {
      nodes: [kelp, later],
      edges: [{ id: linkId, source: kelp.id, target: hub.id, type: 'RELATES_TO' }],
    },
  });
  expect(staged.ok()).toBe(true);
  expect((await staged.json()).staged).toBe(true);
  await expect(a.getByTestId('staged-pending-count')).toHaveText('3', {
    timeout: 15000,
  });
  await expectBHoldsOnlyItsOwnWork();

  // Search composes per session: A finds its staged node, B and the graph
  // only what the graph holds.
  expect(await searchResultNames(a, token, kelp.name)).toContain(hub.name);
  const offeredToB = await searchResultNames(b, token, hub.name);
  expect(offeredToB).not.toContain(kelp.name);
  expect(offeredToB).not.toContain(later.name);
  const mainSearch = await request.post('/api/search', { data: { query: token } });
  expect((await mainSearch.json()).nodes.map((n) => n.id)).toEqual([hub.id]);

  // Ticking the edge alone ticks the node it needs, and only that.
  await a.getByTestId('write-mode-staged').click();
  const review = a.getByTestId('staged-review-dialog');
  const box = (key) => review.getByTestId(`staged-item-${key}`).locator('input[type="checkbox"]');
  await box(`edge:${linkId}`).check();
  await expect(box(`node:${kelp.id}`)).toBeChecked();
  await expect(box(`node:${later.id}`)).not.toBeChecked();
  await review.getByTestId('staged-merge').click();
  await expect(review).toContainText('Merged 2 change(s) into the graph');
  await review.getByRole('button', { name: uiText.staged.keep_here, exact: true }).click();
  await expect(a.getByTestId('staged-pending-count')).toHaveText('1');

  // The merged pair is in the graph with its edge; the rest is still staged.
  expect((await request.get(`/api/nodes/${kelp.id}`)).ok()).toBe(true);
  expect((await request.get(`/api/nodes/${later.id}`)).status()).toBe(404);
  const related = await request.post(`/api/nodes/${encodeURIComponent(hub.id)}/related`, {
    data: {},
  });
  expect((await related.json()).edges.map((e) => e.id)).toContain(linkId);

  // B now finds what was merged, and still nothing A only staged.
  const afterMerge = await searchResultNames(b, token, kelp.name);
  expect(afterMerge).not.toContain(later.name);
  await expectBHoldsOnlyItsOwnWork();

  await ctxA.close();
  await ctxB.close();
});
