// covers: frontend/web/src/components/ContinueSessionPanel.jsx
/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { useState } from 'react';
import { render, screen, fireEvent, within, waitFor } from '@testing-library/react';
import * as api from '../services/api';
import ContinueSessionPanel, { useContinueSessionPanel } from './ContinueSessionPanel';
import { resetStagedCountsCache } from '../hooks/useStagedCounts';
import FirstRunGuide, { useFirstRunGuide } from './FirstRunGuide';

vi.mock('../services/api', () => ({ getSession: vi.fn(), getStagedCounts: vi.fn() }));

const RECENT = [
  { id: '1111-1111-1111-1111', name: 'Roadmap', updatedAt: Date.UTC(2026, 11, 18, 9, 30) },
  { id: '2222-2222-2222-2222', name: null, updatedAt: Date.UTC(2026, 11, 17, 8, 0) },
];

function Harness({ sessions = RECENT, enabled = true, currentSessionId = '9999-9999-9999-9999' }) {
  const [canvasEmpty, setCanvasEmpty] = useState(true);
  const [opened, setOpened] = useState(null);
  const panel = useContinueSessionPanel({ enabled, sessions, currentSessionId, canvasEmpty });
  const guide = useFirstRunGuide({ enabled: true, canvasEmpty, returning: panel.returning });
  return (
    <>
      <button type="button" onClick={() => setCanvasEmpty(false)}>
        fill
      </button>
      <output data-testid="opened">{opened}</output>
      {panel.visible && !guide.visible && (
        <ContinueSessionPanel
          sessions={panel.sessions}
          onOpenSession={(id) => {
            panel.dismiss();
            setOpened(id);
          }}
          onStartNew={panel.dismiss}
        />
      )}
      {guide.visible && <FirstRunGuide onDismiss={guide.dismiss} />}
    </>
  );
}

const panelRegion = () => screen.queryByRole('region', { name: 'Continue where you left off' });
const guideRegion = () => screen.queryByRole('region', { name: 'Getting started' });

const EMPTY_IDS = new Set(['3333-3333-3333-3333', '6666-6666-6666-6666']);
const panelShown = () => screen.findByRole('region', { name: 'Continue where you left off' });

describe('ContinueSessionPanel', () => {
  beforeEach(() => {
    window.localStorage.clear();
    api.getSession.mockReset().mockImplementation(async (id) => {
      if (id === '4444-4444-4444-4444') throw Object.assign(new Error('gone'), { status: 404 });
      return { id, state: { node_refs: EMPTY_IDS.has(id) ? [] : ['n1'] } };
    });
    api.getStagedCounts.mockReset().mockResolvedValue({ counts: {} });
    resetStagedCountsCache();
  });

  it('lists recent sessions, newest first by name or id with time, and opens the one picked', async () => {
    render(<Harness />);
    await panelShown();
    expect(guideRegion()).not.toBeInTheDocument();
    const items = within(panelRegion()).getAllByRole('listitem');
    expect(items).toHaveLength(2);
    expect(within(items[0]).getByText('Roadmap')).toBeInTheDocument();
    expect(within(items[1]).getByText('2222-2222-2222-2222')).toBeInTheDocument();
    expect(items[0].querySelector('time').getAttribute('datetime')).toBe(
      new Date(RECENT[0].updatedAt).toISOString()
    );

    expect(screen.queryByTestId('staged-count-badge')).not.toBeInTheDocument();

    fireEvent.click(within(items[1]).getByRole('button'));
    expect(screen.getByTestId('opened')).toHaveTextContent('2222-2222-2222-2222');
    expect(panelRegion()).not.toBeInTheDocument();
  });

  it('marks the listed sessions holding staged changes, asking about those only', async () => {
    api.getStagedCounts.mockResolvedValue({ counts: { [RECENT[1].id]: 3 } });
    render(<Harness />);
    await panelShown();
    const items = within(panelRegion()).getAllByRole('listitem');
    expect(await within(items[1]).findByTestId('staged-count-badge')).toHaveTextContent('3');
    expect(within(items[0]).queryByTestId('staged-count-badge')).not.toBeInTheDocument();
    expect(api.getStagedCounts).toHaveBeenCalledWith(RECENT.map((s) => s.id));
  });

  it('opens nothing on Start new and stays gone once dismissed or the canvas fills', async () => {
    const first = render(<Harness />);
    await panelShown();
    fireEvent.click(screen.getByRole('button', { name: 'Start new' }));
    expect(panelRegion()).not.toBeInTheDocument();
    expect(screen.getByTestId('opened')).toBeEmptyDOMElement();
    first.unmount();

    render(<Harness />);
    await panelShown();
    fireEvent.click(screen.getByRole('button', { name: 'fill' }));
    expect(panelRegion()).not.toBeInTheDocument();
  });

  it('lists each session once and only those the server shows with content', async () => {
    // A newer empty session leaves its name to an older one with content.
    const sessions = [
      { id: '6666-6666-6666-6666', name: 'Plan', updatedAt: 3 },
      ...RECENT,
      { ...RECENT[0] },
      { id: '5555-5555-5555-5555', name: 'roadmap', updatedAt: 1 },
      { id: '3333-3333-3333-3333', name: 'Emptied', updatedAt: 1 },
      { id: '4444-4444-4444-4444', name: 'Gone', updatedAt: 1 },
      { id: '7777-7777-7777-7777', name: 'plan', updatedAt: 1 },
    ];
    render(<Harness sessions={sessions} />);
    const items = within(await panelShown()).getAllByRole('listitem');
    expect(items.map((item) => item.querySelector('button').title)).toEqual([
      `Roadmap (${RECENT[0].id})`,
      RECENT[1].id,
      'plan (7777-7777-7777-7777)',
    ]);
  });

  it('takes focus, moves with arrow keys, and closes on Escape', async () => {
    render(<Harness />);
    const region = await panelShown();
    const buttons = within(region).getAllByRole('button');
    // Focus is set in an effect, which can run after the panel is found.
    await waitFor(() => expect(buttons[0]).toHaveFocus());
    fireEvent.keyDown(buttons[0], { key: 'ArrowDown' });
    fireEvent.keyDown(buttons[1], { key: 'ArrowDown' });
    expect(within(region).getByRole('button', { name: 'Start new' })).toHaveFocus();
    fireEvent.keyDown(document.activeElement, { key: 'ArrowUp' });
    expect(buttons[1]).toHaveFocus();
    fireEvent.keyDown(document.activeElement, { key: 'Escape' });
    expect(panelRegion()).not.toBeInTheDocument();
    expect(screen.getByTestId('opened')).toBeEmptyDOMElement();
  });

  it('a first-time visitor (no recent sessions) gets the first-run guide instead', () => {
    render(<Harness sessions={[]} />);
    expect(panelRegion()).not.toBeInTheDocument();
    expect(guideRegion()).toBeInTheDocument();
  });

  it('is not shown when disabled (opened from a link) or when only the current session is recent', () => {
    const first = render(<Harness enabled={false} />);
    expect(panelRegion()).not.toBeInTheDocument();
    first.unmount();

    render(<Harness sessions={[RECENT[0]]} currentSessionId={RECENT[0].id} />);
    expect(panelRegion()).not.toBeInTheDocument();
  });
});
