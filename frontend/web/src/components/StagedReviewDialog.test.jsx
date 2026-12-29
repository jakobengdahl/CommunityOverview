import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';

vi.mock('../i18n', () => ({
  // The summary line is composed from parts; show them so a test can read it.
  useI18n: () => ({
    t: (key, params) =>
      key === 'staged.summary.line'
        ? `${params.changes}; ${params.decisions}`
        : key === 'staged.staged_by'
          ? `${key}: ${params.by} ${params.at}`
          : key === 'staged.merge_incomplete'
            ? `${key}: ${params.names}`
            : key,
    language: 'en',
  }),
}));
vi.mock('../services/api', () => ({
  mergeStagedChanges: vi.fn(),
  discardStagedChanges: vi.fn(),
}));

import * as api from '../services/api';
import StagedReviewDialog from './StagedReviewDialog';

const CREATE = {
  kind: 'node',
  entity_id: 'n1',
  action: 'create',
  status: 'clean',
  fields: { name: { base: null, staged: 'New node', main: null, conflict: false } },
  depends_on: [],
  session_seq: 2,
};
const EDGE = {
  kind: 'edge',
  entity_id: 'e1',
  action: 'create',
  status: 'clean',
  fields: {},
  depends_on: [{ kind: 'node', entity_id: 'n1' }],
  session_seq: 3,
};
const CONFLICT = {
  kind: 'node',
  entity_id: 'n2',
  action: 'update',
  status: 'conflict',
  fields: { description: { base: 'a', staged: 'mine', main: 'theirs', conflict: true } },
  depends_on: [],
  session_seq: 4,
};
const ITEMS = [CREATE, EDGE, CONFLICT];

function renderDialog(props = {}) {
  const onRefresh = props.onRefresh || vi.fn(async () => props.items || ITEMS);
  const onMerged = vi.fn();
  const onDiscarded = vi.fn();
  const onClose = vi.fn();
  const element = (items) => (
    <StagedReviewDialog
      sessionId="1111-2222"
      items={items}
      diffError={null}
      onRefresh={onRefresh}
      onMerged={onMerged}
      onDiscarded={onDiscarded}
      onClose={onClose}
      graphEntity={props.graphEntity || (() => null)}
      typeLabel={(type) => `type:${type}`}
    />
  );
  const { rerender } = render(element(props.items || ITEMS));
  return {
    onRefresh,
    onMerged,
    onDiscarded,
    onClose,
    rerender: (items) => rerender(element(items)),
  };
}

function checkbox(key) {
  return screen.getByTestId(`staged-item-${key}`).querySelector('input[type="checkbox"]');
}

beforeEach(() => {
  vi.clearAllMocks();
  let n = 0;
  vi.spyOn(crypto, 'randomUUID').mockImplementation(() => `uuid-${++n}`);
});

describe('StagedReviewDialog', () => {
  it('lists conflicts first without selecting them and keeps everything on close', () => {
    const { onClose } = renderDialog();
    const rows = [...document.querySelectorAll('.staged-review-item')];
    expect(rows[0]).toBe(screen.getByTestId('staged-item-node:n2'));
    expect(rows.every((row) => !row.querySelector('input[type="checkbox"]').checked)).toBe(true);
    fireEvent.click(screen.getByText('staged.keep_here'));
    expect(onClose).toHaveBeenCalledOnce();
    expect(api.discardStagedChanges).not.toHaveBeenCalled();
    expect(api.mergeStagedChanges).not.toHaveBeenCalled();
  });

  it('shows base, session and graph values and the status of each entry', () => {
    renderDialog();
    const row = screen.getByTestId('staged-item-node:n2');
    expect(row.textContent).toContain('mine');
    expect(row.textContent).toContain('theirs');
    expect(row.textContent).toContain('staged.status.conflict');
  });

  it('summarises the changes by group and lists them under those groups by name', () => {
    const items = [
      { ...CREATE, fields: { ...CREATE.fields, type: { base: null, staged: 'Actor' } } },
      {
        ...EDGE,
        fields: {
          source: { base: null, staged: 'n1' },
          target: { base: null, staged: 'g1' },
          type: { base: null, staged: 'FUNDS' },
        },
      },
      CONFLICT,
    ];
    const graph = { 'node:g1': { name: 'Graph node' }, 'node:n2': { name: 'Old', type: 'Goal' } };
    renderDialog({ items, graphEntity: (kind, id) => graph[`${kind}:${id}`] || null });
    expect(screen.getByTestId('staged-summary').textContent).toBe(
      'staged.summary.new_cards_one, staged.summary.new_connections_one, ' +
        'staged.summary.changed_cards_one; staged.summary.decisions_one'
    );
    const group = (key) => screen.getByTestId(`staged-item-${key}`).closest('section');
    expect(group('node:n1').querySelector('h4').textContent).toContain('staged.group.new_cards');
    expect(group('edge:e1').querySelector('h4').textContent).toContain(
      'staged.group.new_connections'
    );
    expect(group('node:n2').querySelector('h4').textContent).toContain('staged.conflicts');
    const title = (key) =>
      screen.getByTestId(`staged-item-${key}`).querySelector('.staged-review-item-name')
        .textContent;
    expect(title('node:n1')).toBe('New nodetype:Actor');
    expect(title('edge:e1')).toBe('New node — FUNDS → Graph node');
    expect(title('node:n2')).toBe('Oldtype:Goal');
    // Once the conflict has an allowed resolution, nothing needs a decision.
    fireEvent.change(screen.getByTestId('resolution-node:n2'), { target: { value: 'keep_main' } });
    expect(screen.getByTestId('staged-summary').textContent).toMatch(
      /; staged\.summary\.decisions_none$/
    );
  });

  it('shows a changed field before and after by name, a long value clipped until expanded', () => {
    const long = 'x'.repeat(400);
    const update = {
      ...CONFLICT,
      status: 'clean',
      // The recorded display name is shown, not the actor id.
      staged_by: 'actor-7',
      staged_by_name: 'Alice',
      staged_at: '2026-12-22T12:00:00Z',
      fields: {
        description: { base: 'short', staged: long, main: 'short', conflict: false },
        type: { base: 'Goal', staged: 'Actor', main: 'Goal', conflict: false },
      },
    };
    const repoint = {
      ...EDGE,
      action: 'update',
      status: 'conflict',
      depends_on: [],
      fields: {
        source: { base: 'g1', staged: 'n2', main: 'g2', conflict: true },
        target: { base: null, staged: 'missing', main: undefined, conflict: false },
      },
    };
    const graph = {
      'node:g1': { name: 'Graph one' },
      'node:g2': { name: 'Graph one' },
      'node:n2': { name: 'Old' },
    };
    renderDialog({
      items: [update, repoint],
      graphEntity: (kind, id) => graph[`${kind}:${id}`] || null,
    });
    const values = (key) =>
      [
        ...screen.getByTestId(`staged-item-${key}`).querySelectorAll('.staged-review-changes dd'),
      ].map((dd) => dd.lastChild.textContent);
    expect(values('edge:e1')).toEqual(['Graph one', 'Old', 'Graph one', '', '? (missing)']);
    expect(values('node:n2').slice(2)).toEqual(['type:Goal', 'type:Actor']);
    const row = screen.getByTestId('staged-item-node:n2');
    expect(row.textContent).toContain('short');
    expect(row.textContent).toContain('staged.staged_by: Alice 2026-12-22T12:00:00Z');
    expect(row.textContent).not.toContain(long);
    fireEvent.click(screen.getByText('staged.show_more'));
    expect(row.textContent).toContain(long);
    // The base / session / graph table is only behind the technical toggle.
    expect(row.querySelector('.staged-review-fields')).toBeNull();
    fireEvent.click(screen.getByText('staged.show_technical'));
    expect(row.querySelector('.staged-review-fields')).not.toBeNull();
    expect(row.textContent).toContain('staged.staged_by: Alice 2026-12-22T12:00:00Z');
    const endpointRows = screen.getByTestId('staged-item-edge:e1').querySelectorAll('tbody tr');
    expect([...endpointRows[0].querySelectorAll('td')].map((cell) => cell.textContent)).toEqual([
      'g1',
      'n2',
      'g2',
    ]);
    expect([...endpointRows[1].querySelectorAll('td')].map((cell) => cell.textContent)).toEqual([
      '',
      'missing',
      '',
    ]);
  });

  it('identifies loaded and unloaded connections in a deletion warning', () => {
    const removal = { ...CREATE, action: 'delete', unstaged_edges: ['loaded', 'unloaded'] };
    const graph = {
      'edge:loaded': { source: 'a', target: 'b' },
      'node:a': { name: 'A' },
      'node:b': { name: 'B' },
    };
    renderDialog({ items: [removal], graphEntity: (kind, id) => graph[`${kind}:${id}`] || null });
    fireEvent.click(screen.getByText('staged.show_technical'));
    expect(screen.getByTestId('staged-item-node:n1').textContent).toContain(
      'staged.unstaged_edges A → B, unloaded'
    );
  });

  it.each(['merge', 'discard'])('selects a run through the existing %s path', async (action) => {
    const origin = { function_id: 'fn', function_version: '4', run_id: 'run' };
    const items = [
      { ...CREATE, function_origin: origin },
      { ...EDGE, function_origin: origin },
      { ...CONFLICT, function_origin: { ...origin, run_id: 'other' } },
    ];
    api.mergeStagedChanges.mockResolvedValue({ merged: [] });
    api.discardStagedChanges.mockResolvedValue({ removed_entries: [] });
    renderDialog({ items });
    const run = screen.getByRole('checkbox', { name: /staged.select_run: fn · 4 · run/ });
    expect(
      screen.getByRole('checkbox', { name: /staged.select_run: fn · 4 · other/ })
    ).toBeTruthy();
    expect(screen.getByTestId('staged-item-node:n1').textContent).toContain('fn · 4 · run');
    expect(screen.getByTestId('staged-item-node:n2').textContent).toContain('fn · 4 · other');
    fireEvent.click(run);
    expect(checkbox('node:n1').checked).toBe(true);
    expect(checkbox('edge:e1').checked).toBe(true);
    expect(checkbox('node:n2').checked).toBe(false);
    fireEvent.click(run);
    expect(checkbox('node:n1').checked).toBe(false);
    expect(checkbox('edge:e1').checked).toBe(false);
    fireEvent.click(run);
    if (action === 'merge') fireEvent.click(screen.getByTestId('staged-merge'));
    else {
      fireEvent.click(screen.getByText('staged.more_actions'));
      fireEvent.click(screen.getByText('staged.discard_selected'));
      fireEvent.click(screen.getByText('staged.discard_confirm'));
    }
    const call = action === 'merge' ? api.mergeStagedChanges : api.discardStagedChanges;
    await waitFor(() => expect(call).toHaveBeenCalled());
    const payload = call.mock.calls[0][1];
    expect(action === 'merge' ? payload.entries : payload).toEqual([
      { kind: 'node', entity_id: 'n1' },
      { kind: 'edge', entity_id: 'e1' },
    ]);
  });

  it('ticking an edge ticks the node it needs', () => {
    renderDialog();
    fireEvent.click(checkbox('edge:e1'));
    expect(checkbox('node:n1').checked).toBe(true);
  });

  it('merges exactly the ticked entries under a fresh merge id', async () => {
    api.mergeStagedChanges.mockResolvedValue({ merged: [{}, {}], replayed: false });
    const { onMerged } = renderDialog();
    fireEvent.click(checkbox('edge:e1'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(onMerged).toHaveBeenCalled());
    expect(api.mergeStagedChanges).toHaveBeenCalledWith('1111-2222', {
      merge_id: 'uuid-1',
      entries: [
        { kind: 'node', entity_id: 'n1' },
        { kind: 'edge', entity_id: 'e1' },
      ],
    });
  });

  it('does not merge an entry that changed since it was shown', async () => {
    const restaged = [CREATE, EDGE, { ...CONFLICT, session_seq: 9 }];
    renderDialog({ onRefresh: vi.fn(async () => restaged) });
    fireEvent.click(checkbox('node:n2'));
    fireEvent.change(screen.getByTestId('resolution-node:n2'), {
      target: { value: 'take_session' },
    });
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(screen.getByText('staged.review_drift')).toBeTruthy());
    expect(api.mergeStagedChanges).not.toHaveBeenCalled();
  });

  it('does not merge when the fresh read fails', async () => {
    renderDialog({ onRefresh: vi.fn(async () => null) });
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(screen.getByText('staged.refresh_failed')).toBeTruthy());
    expect(api.mergeStagedChanges).not.toHaveBeenCalled();
  });

  it('does not discard an entry that changed since it was ticked', async () => {
    renderDialog({ onRefresh: vi.fn(async () => [{ ...CREATE, session_seq: 9 }, EDGE, CONFLICT]) });
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByText('staged.more_actions'));
    fireEvent.click(screen.getByText('staged.discard_selected'));
    fireEvent.click(screen.getByText('staged.discard_confirm'));
    await waitFor(() => expect(screen.getByText('staged.review_drift')).toBeTruthy());
    expect(api.discardStagedChanges).not.toHaveBeenCalled();
  });

  it('names each entry with the version it was reviewed at', async () => {
    api.mergeStagedChanges.mockResolvedValue({ merged: [{}] });
    const versioned = [{ ...CREATE, version: 'tok-1' }, EDGE, CONFLICT];
    renderDialog({ items: versioned });
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(api.mergeStagedChanges).toHaveBeenCalled());
    expect(api.mergeStagedChanges.mock.calls[0][1].entries).toEqual([
      { kind: 'node', entity_id: 'n1', version: 'tok-1' },
    ]);
  });

  it('asks for a decision on a conflict before merging', async () => {
    renderDialog();
    fireEvent.click(checkbox('node:n2'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(screen.getByText('staged.needs_decision')).toBeTruthy());
    expect(api.mergeStagedChanges).not.toHaveBeenCalled();
  });

  it('sends the values typed for a manual resolution', async () => {
    api.mergeStagedChanges.mockResolvedValue({ merged: [{}] });
    renderDialog();
    fireEvent.click(checkbox('node:n2'));
    fireEvent.change(screen.getByTestId('resolution-node:n2'), { target: { value: 'manual' } });
    fireEvent.change(screen.getByTestId('manual-node:n2-description'), {
      target: { value: 'both of us' },
    });
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(api.mergeStagedChanges).toHaveBeenCalled());
    expect(api.mergeStagedChanges.mock.calls[0][1].resolutions).toEqual([
      { kind: 'node', entity_id: 'n2', choice: 'manual', values: { description: 'both of us' } },
    ]);
  });

  it('never merges a manual value for a field that came to conflict after it was chosen', async () => {
    const twoConflicts = {
      ...CONFLICT,
      fields: {
        ...CONFLICT.fields,
        name: { base: 'n', staged: 'mine', main: 'theirs', conflict: true },
      },
      session_seq: 5,
    };
    const { rerender } = renderDialog({
      onRefresh: vi.fn(async () => [CREATE, EDGE, twoConflicts]),
    });
    fireEvent.click(checkbox('node:n2'));
    fireEvent.change(screen.getByTestId('resolution-node:n2'), { target: { value: 'manual' } });
    rerender([CREATE, EDGE, twoConflicts]);
    // The tick dropped when the entry changed; the user ticks it again.
    expect(checkbox('node:n2').checked).toBe(false);
    fireEvent.click(checkbox('node:n2'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(screen.getByText('staged.needs_decision')).toBeTruthy());
    expect(api.mergeStagedChanges).not.toHaveBeenCalled();
  });

  it('decides again an entry that changed after its resolution was chosen', async () => {
    const changed = {
      ...CONFLICT,
      fields: {
        ...CONFLICT.fields,
        name: { base: 'n', staged: 'mine', main: 'theirs', conflict: true },
      },
      version: 'tok-2',
    };
    const { rerender } = renderDialog({ onRefresh: vi.fn(async () => [CREATE, EDGE, changed]) });
    fireEvent.click(checkbox('node:n2'));
    fireEvent.change(screen.getByTestId('resolution-node:n2'), {
      target: { value: 'take_session' },
    });
    rerender([CREATE, EDGE, changed]);
    expect(screen.getByTestId('resolution-node:n2').value).toBe('');
    fireEvent.click(checkbox('node:n2'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(screen.getByText('staged.needs_decision')).toBeTruthy());
    expect(api.mergeStagedChanges).not.toHaveBeenCalled();
  });

  it('names a known refusal in the UI language', async () => {
    api.mergeStagedChanges.mockRejectedValue(
      Object.assign(new Error('invalid merge request (English)'), {
        status: 422,
        code: 'invalid_merge_request',
        data: {},
      })
    );
    renderDialog();
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() =>
      expect(screen.getByText('staged.refusal.invalid_merge_request')).toBeTruthy()
    );
  });

  it('retries a merge whose outcome is unknown under the same merge id', async () => {
    api.mergeStagedChanges
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce({ merged: [{}], replayed: true });
    const { onMerged } = renderDialog();
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(screen.getByText('staged.merge_unknown')).toBeTruthy());
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(onMerged).toHaveBeenCalled());
    const ids = api.mergeStagedChanges.mock.calls.map((call) => call[1].merge_id);
    expect(ids).toEqual(['uuid-1', 'uuid-1']);
  });

  it('a changed selection after an unknown outcome goes out under a new merge id', async () => {
    api.mergeStagedChanges
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce({ merged: [{}] });
    renderDialog();
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(screen.getByText('staged.merge_unknown')).toBeTruthy());
    fireEvent.click(checkbox('edge:e1'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(api.mergeStagedChanges).toHaveBeenCalledTimes(2));
    const ids = api.mergeStagedChanges.mock.calls.map((call) => call[1].merge_id);
    expect(ids[0]).not.toBe(ids[1]);
  });

  it('on merge_raced reads again and asks for a review rather than retrying', async () => {
    api.mergeStagedChanges.mockRejectedValueOnce(
      Object.assign(new Error('raced'), { status: 409, code: 'merge_raced', data: {} })
    );
    const versioned = [{ ...CREATE, version: 'tok-1' }, EDGE, CONFLICT];
    const { onMerged, onRefresh, rerender } = renderDialog({ items: versioned });
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(screen.getByText('staged.merge_raced')).toBeTruthy());
    expect(api.mergeStagedChanges).toHaveBeenCalledTimes(1);
    expect(onRefresh).toHaveBeenCalledTimes(2);
    expect(onMerged).not.toHaveBeenCalled();
    // Restaged by another instance: same session_seq, a new version. The
    // tick goes until the entry is looked at again.
    rerender([{ ...CREATE, version: 'tok-2' }, EDGE, CONFLICT]);
    expect(checkbox('node:n1').checked).toBe(false);
  });

  it('on a raced discard reads again and discards nothing more', async () => {
    api.discardStagedChanges.mockRejectedValueOnce(
      Object.assign(new Error('raced'), { status: 409, code: 'merge_raced', data: {} })
    );
    const versioned = [{ ...CREATE, version: 'tok-1' }, EDGE, CONFLICT];
    const { onRefresh, onDiscarded } = renderDialog({ items: versioned });
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByText('staged.more_actions'));
    fireEvent.click(screen.getByText('staged.discard_selected'));
    fireEvent.click(screen.getByText('staged.discard_confirm'));
    await waitFor(() => expect(screen.getByText('staged.discard_raced')).toBeTruthy());
    expect(api.discardStagedChanges.mock.calls[0][1]).toEqual([
      { kind: 'node', entity_id: 'n1', version: 'tok-1' },
    ]);
    expect(api.discardStagedChanges).toHaveBeenCalledTimes(1);
    expect(onRefresh).toHaveBeenCalledTimes(2);
    expect(onDiscarded).not.toHaveBeenCalled();
  });

  it('reports a discard whose answer was lost as no longer staged when the entries are gone', async () => {
    api.discardStagedChanges.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    const onRefresh = vi.fn().mockResolvedValueOnce(ITEMS).mockResolvedValueOnce([EDGE, CONFLICT]);
    const { onDiscarded } = renderDialog({ onRefresh });
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByText('staged.more_actions'));
    fireEvent.click(screen.getByText('staged.discard_selected'));
    fireEvent.click(screen.getByText('staged.discard_confirm'));
    await waitFor(() => expect(screen.getByText('staged.discard_gone')).toBeTruthy());
    expect(onDiscarded).toHaveBeenCalledWith({ removed_entries: [['node', 'n1']] });
    // Someone else's merge removes them as well: not claimed as discarded.
    expect(screen.queryByText('staged.discarded')).toBeNull();
    expect(screen.queryByText('staged.discard_failed')).toBeNull();
  });

  it('clears the selection when a discard whose answer was lost finds its entries gone', async () => {
    api.discardStagedChanges.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    const onRefresh = vi.fn().mockResolvedValueOnce(ITEMS).mockResolvedValueOnce([CREATE, EDGE]);
    renderDialog({ onRefresh });
    fireEvent.click(checkbox('node:n2'));
    expect(checkbox('node:n2').checked).toBe(true);
    // The re-read is not handed back as items here, so the row stays to look at.
    fireEvent.click(screen.getByText('staged.more_actions'));
    fireEvent.click(screen.getByText('staged.discard_selected'));
    fireEvent.click(screen.getByText('staged.discard_confirm'));
    await waitFor(() => expect(screen.getByText('staged.discard_gone')).toBeTruthy());
    expect(checkbox('node:n2').checked).toBe(false);
  });

  it('says the outcome is unknown when only some entries of a lost discard are gone', async () => {
    api.discardStagedChanges.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    // The edge and the node it needs go out together; only the edge is gone.
    const onRefresh = vi
      .fn()
      .mockResolvedValueOnce(ITEMS)
      .mockResolvedValueOnce([CREATE, CONFLICT]);
    const { onDiscarded } = renderDialog({ onRefresh });
    fireEvent.click(checkbox('edge:e1'));
    fireEvent.click(screen.getByText('staged.more_actions'));
    fireEvent.click(screen.getByText('staged.discard_selected'));
    fireEvent.click(screen.getByText('staged.discard_confirm'));
    await waitFor(() => expect(screen.getByText('staged.discard_unknown')).toBeTruthy());
    expect(api.discardStagedChanges.mock.calls[0][1]).toHaveLength(2);
    expect(onDiscarded).not.toHaveBeenCalled();
    expect(screen.queryByText('staged.discard_gone')).toBeNull();
    expect(screen.queryByText('staged.discard_failed')).toBeNull();
  });

  it('reports a discard whose answer was lost as failed when the entries are still there', async () => {
    api.discardStagedChanges.mockRejectedValueOnce(Object.assign(new Error('x'), { status: 502 }));
    const { onRefresh, onDiscarded } = renderDialog();
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByText('staged.more_actions'));
    fireEvent.click(screen.getByText('staged.discard_selected'));
    fireEvent.click(screen.getByText('staged.discard_confirm'));
    await waitFor(() => expect(screen.getByText('staged.discard_failed')).toBeTruthy());
    expect(onRefresh).toHaveBeenCalledTimes(2);
    expect(onDiscarded).not.toHaveBeenCalled();
  });

  it('reports a failure, not a discard, when the read before any discard fails', async () => {
    const onRefresh = vi.fn().mockRejectedValueOnce(new TypeError('Failed to fetch'));
    const { onDiscarded } = renderDialog({ onRefresh });
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByText('staged.more_actions'));
    fireEvent.click(screen.getByText('staged.discard_selected'));
    fireEvent.click(screen.getByText('staged.discard_confirm'));
    await waitFor(() => expect(screen.getByText('staged.discard_failed')).toBeTruthy());
    expect(api.discardStagedChanges).not.toHaveBeenCalled();
    expect(onDiscarded).not.toHaveBeenCalled();
  });

  it('says the outcome is unknown when the re-read after a lost answer fails', async () => {
    api.discardStagedChanges.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    const onRefresh = vi.fn().mockResolvedValueOnce(ITEMS).mockResolvedValueOnce(null);
    const { onDiscarded } = renderDialog({ onRefresh });
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByText('staged.more_actions'));
    fireEvent.click(screen.getByText('staged.discard_selected'));
    fireEvent.click(screen.getByText('staged.discard_confirm'));
    await waitFor(() => expect(screen.getByText('staged.discard_unknown')).toBeTruthy());
    expect(onDiscarded).not.toHaveBeenCalled();
  });

  it('marks the entries a merge_blocked answer names', async () => {
    api.mergeStagedChanges.mockRejectedValueOnce(
      Object.assign(new Error('blocked'), {
        status: 409,
        code: 'merge_blocked',
        data: { items: [{ kind: 'node', entity_id: 'n1' }] },
      })
    );
    renderDialog();
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() =>
      expect(screen.getByTestId('staged-item-node:n1').className).toContain('is-blocked')
    );
  });

  it('names the entries a merge_incomplete answer lists, without ticking them', async () => {
    api.mergeStagedChanges.mockRejectedValueOnce(
      Object.assign(new Error('incomplete'), {
        status: 422,
        code: 'merge_incomplete',
        data: {
          missing: [
            { kind: 'edge', entity_id: 'e1' },
            { kind: 'node', entity_id: 'absent-id' },
          ],
        },
      })
    );
    renderDialog();
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() =>
      expect(screen.getByTestId('staged-item-edge:e1').className).toContain('is-blocked')
    );
    expect(checkbox('edge:e1').checked).toBe(false);
    expect(screen.getByText(/staged\.merge_incomplete:.*absent-id/)).toBeTruthy();
    expect(api.mergeStagedChanges).toHaveBeenCalledTimes(1);
  });

  it('unticks what depends on an entry when it is unticked', () => {
    renderDialog();
    fireEvent.click(checkbox('edge:e1'));
    expect(checkbox('node:n1').checked).toBe(true);
    fireEvent.click(checkbox('node:n1'));
    expect(checkbox('edge:e1').checked).toBe(false);
  });

  it('unticks an entry restaged after it was ticked, so it never merges unseen', async () => {
    const { rerender } = renderDialog();
    fireEvent.click(checkbox('node:n1'));
    expect(checkbox('node:n1').checked).toBe(true);
    const restaged = [
      { ...CREATE, session_seq: 7, fields: { name: { ...CREATE.fields.name, staged: 'Other' } } },
      EDGE,
      CONFLICT,
    ];
    rerender(restaged);
    expect(checkbox('node:n1').checked).toBe(false);
    expect(screen.getByText('staged.ticks_dropped')).toBeTruthy();
    expect(screen.getByTestId('staged-merge').disabled).toBe(true);
  });

  it('does not re-tick a restaged dependency on the way to ticking its dependant', () => {
    const { rerender } = renderDialog();
    fireEvent.click(checkbox('node:n1'));
    rerender([{ ...CREATE, session_seq: 9 }, EDGE, CONFLICT]);
    expect(checkbox('node:n1').checked).toBe(false);
    fireEvent.click(checkbox('edge:e1'));
    expect(checkbox('edge:e1').checked).toBe(false);
    expect(screen.getByText('staged.recheck_first')).toBeTruthy();
  });

  it('keeps a stale tick through an unrelated tick, then refuses to re-tick it on the way', () => {
    const { rerender } = renderDialog();
    fireEvent.click(checkbox('node:n1'));
    rerender([{ ...CREATE, session_seq: 9 }, EDGE, CONFLICT]);
    fireEvent.click(checkbox('node:n2'));
    fireEvent.click(checkbox('edge:e1'));
    expect(checkbox('edge:e1').checked).toBe(false);
    expect(screen.getByText('staged.recheck_first')).toBeTruthy();
  });

  it('will not merge a selection a stale dependency left open', () => {
    const { rerender } = renderDialog();
    fireEvent.click(checkbox('edge:e1'));
    rerender([{ ...CREATE, session_seq: 9 }, EDGE, CONFLICT]);
    expect(checkbox('edge:e1').checked).toBe(true);
    expect(screen.getByTestId('staged-merge').disabled).toBe(true);
  });

  it('drops a merge_blocked status once another entry is resolved differently', async () => {
    api.mergeStagedChanges.mockRejectedValueOnce(
      Object.assign(new Error('blocked'), {
        status: 409,
        code: 'merge_blocked',
        data: { items: [{ ...EDGE, status: 'dangling' }] },
      })
    );
    renderDialog({ items: [{ ...CREATE, status: 'id_taken' }, EDGE] });
    fireEvent.click(checkbox('edge:e1'));
    fireEvent.change(screen.getByTestId('resolution-node:n1'), { target: { value: 'keep_main' } });
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(screen.getByTestId('resolution-edge:e1')).toBeTruthy());
    fireEvent.change(screen.getByTestId('resolution-node:n1'), {
      target: { value: 'take_session' },
    });
    expect(screen.queryByTestId('resolution-edge:e1')).toBeNull();
    expect(screen.getByTestId('staged-item-edge:e1').textContent).toContain('staged.status.clean');
  });

  it('a merge_blocked status that exists only within the merge can be resolved', async () => {
    api.mergeStagedChanges
      .mockRejectedValueOnce(
        Object.assign(new Error('blocked'), {
          status: 409,
          code: 'merge_blocked',
          data: { items: [{ ...EDGE, status: 'dangling' }] },
        })
      )
      .mockResolvedValueOnce({ merged: [{}] });
    const idTaken = { ...CREATE, status: 'id_taken' };
    renderDialog({ items: [idTaken, EDGE] });
    fireEvent.click(checkbox('edge:e1'));
    fireEvent.change(screen.getByTestId('resolution-node:n1'), { target: { value: 'keep_main' } });
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(screen.getByTestId('resolution-edge:e1')).toBeTruthy());
    fireEvent.change(screen.getByTestId('resolution-edge:e1'), {
      target: { value: 'take_session' },
    });
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(api.mergeStagedChanges).toHaveBeenCalledTimes(2));
    expect(api.mergeStagedChanges.mock.calls[1][1].resolutions).toEqual([
      { kind: 'node', entity_id: 'n1', choice: 'keep_main' },
      { kind: 'edge', entity_id: 'e1', choice: 'take_session' },
    ]);
  });

  it('does not replay an unknown-outcome merge id once its entries have changed', async () => {
    api.mergeStagedChanges.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    const onRefresh = vi
      .fn()
      .mockResolvedValueOnce(ITEMS)
      .mockResolvedValueOnce([{ ...CREATE, session_seq: 8 }, EDGE, CONFLICT])
      .mockResolvedValue([{ ...CREATE, session_seq: 8 }, EDGE, CONFLICT]);
    const { rerender } = renderDialog({ onRefresh });
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(screen.getByText('staged.merge_unknown')).toBeTruthy());
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(screen.getByText('staged.review_drift')).toBeTruthy());
    api.mergeStagedChanges.mockResolvedValueOnce({ merged: [{}] });
    const fresh = [{ ...CREATE, session_seq: 8 }, EDGE, CONFLICT];
    rerender(fresh);
    fireEvent.click(checkbox('node:n1'));
    fireEvent.click(screen.getByTestId('staged-merge'));
    await waitFor(() => expect(api.mergeStagedChanges).toHaveBeenCalledTimes(2));
    const ids = api.mergeStagedChanges.mock.calls.map((call) => call[1].merge_id);
    expect(ids[0]).not.toBe(ids[1]);
  });

  it('discards only the ticked entries, after a confirm', async () => {
    api.discardStagedChanges.mockResolvedValue({ removed_entries: [['node', 'n2']] });
    const { onDiscarded } = renderDialog();
    fireEvent.click(checkbox('node:n2'));
    fireEvent.click(screen.getByText('staged.more_actions'));
    fireEvent.click(screen.getByText('staged.discard_selected'));
    expect(api.discardStagedChanges).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('staged.discard_confirm'));
    await waitFor(() => expect(onDiscarded).toHaveBeenCalled());
    expect(api.discardStagedChanges).toHaveBeenCalledWith('1111-2222', [
      { kind: 'node', entity_id: 'n2' },
    ]);
  });
});
