// covers: frontend/web/src/components/SessionDrawer.jsx
/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, vi } from 'vitest';
import { screen, fireEvent, waitFor, within } from '@testing-library/react';
import * as api from '../services/api';
import {
  STAGED_COUNTS_MAX_SESSIONS,
  STAGED_COUNTS_MIN_INTERVAL_MS,
  resetStagedCountsCache,
} from '../hooks/useStagedCounts';
import { renderDrawer, renderSessionRow } from './SessionDrawer.menuTestUtils';
import SessionDrawer from './SessionDrawer';

vi.mock('../services/api', () => ({ getStagedCounts: vi.fn(async () => ({ counts: {} })) }));

describe('SessionDrawer — right-click opens the context menu', () => {
  it('opens the menu with the same items as the kebab button', () => {
    const { sessionName } = renderSessionRow();

    fireEvent.contextMenu(sessionName, { clientX: 100, clientY: 100, button: 2 });

    const items = screen.getAllByRole('menuitem');
    const labels = items.map((el) => el.textContent);
    expect(labels).toContain('Name session');
    expect(labels).toContain('Copy link');
    expect(labels).toContain('Delete session');
  });

  it('closes on Escape', async () => {
    const { sessionName } = renderSessionRow();

    fireEvent.contextMenu(sessionName, { clientX: 100, clientY: 100, button: 2 });
    await waitFor(() => screen.getByRole('menu', { hidden: true }));

    fireEvent.keyDown(document, { key: 'Escape', bubbles: true });
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('closes when clicking outside the menu', async () => {
    const { sessionName } = renderSessionRow();

    fireEvent.contextMenu(sessionName, { clientX: 100, clientY: 100, button: 2 });
    await waitFor(() => screen.getByRole('menu', { hidden: true }));

    fireEvent.pointerDown(screen.getByRole('button', { name: 'Start new session' }));
    expect(screen.queryByRole('menu')).toBeNull();
  });
});

describe('SessionDrawer — right-click opens the context menu (prevent browser)', () => {
  it('prevents the browser menu and opens the session menu at the pointer position', async () => {
    const { sessionName } = renderSessionRow();

    expect(
      fireEvent.contextMenu(sessionName, {
        clientX: 100,
        clientY: 200,
        button: 2,
      })
    ).toBe(false);

    const dropdown = await waitFor(() => screen.getByRole('menu', { hidden: true }));
    expect(dropdown).toHaveClass('pointer-triggered');
    expect(dropdown.parentElement).toBe(document.body);
    fireEvent.pointerDown(dropdown);
    expect(screen.getByRole('menu')).toBe(dropdown);
    expect(dropdown.style.left).toBe('100px');
    expect(dropdown.style.top).toBe('200px');
  });
});

describe('SessionDrawer — context menu outside rows', () => {
  it('does not suppress the browser menu when right-clicking non-session elements', () => {
    renderDrawer();

    const outside = document.createElement('div');
    outside.id = 'outside-target';
    document.body.appendChild(outside);

    const caught = [];
    const handler = (e) => {
      caught.push(e.defaultPrevented);
    };
    document.addEventListener('contextmenu', handler, true);

    fireEvent.contextMenu(outside, {
      clientX: 10,
      clientY: 10,
      button: 2,
    });

    expect(caught).toEqual([false]);

    document.removeEventListener('contextmenu', handler, true);
    outside.remove();
  });
});

describe('SessionDrawer — switching menu triggers', () => {
  it('anchors the kebab menu after closing a pointer menu and opening session abc-123', () => {
    renderDrawer({
      sessions: [
        { id: 'abc-123', name: 'Test session' },
        { id: 'def-456', name: 'Other session' },
      ],
    });
    const sessionName = screen.getByRole('button', { name: 'Test session abc-123' });
    const triggers = screen.getAllByRole('button', { name: 'Session actions' });

    fireEvent.contextMenu(sessionName, { clientX: 100, clientY: 200, button: 2 });
    expect(screen.getByRole('menu')).toHaveClass('pointer-triggered');

    fireEvent.click(triggers[0]);
    expect(screen.queryByRole('menu')).toBeNull();
    expect(triggers[0]).toHaveAttribute('aria-expanded', 'false');

    const trigger = triggers[0];
    vi.spyOn(trigger, 'getBoundingClientRect').mockReturnValue({
      x: 40,
      y: 60,
      width: 20,
      height: 35,
    });
    fireEvent.click(trigger);
    const menu = screen.getByRole('menu');
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(menu).not.toHaveClass('pointer-triggered');
    expect(menu.style.left).toBe('40px');
    expect(menu.style.top).toBe('95px');
  });
});

describe('SessionDrawer — right-click opens the context menu (def-456)', () => {
  it('anchors the kebab menu after closing a pointer menu and opening session def-456', async () => {
    renderDrawer({
      sessions: [
        { id: 'abc-123', name: 'Test session' },
        { id: 'def-456', name: 'Other session' },
      ],
    });
    const sessionName = screen.getByRole('button', { name: 'Test session abc-123' });
    const triggers = screen.getAllByRole('button', { name: 'Session actions' });

    fireEvent.contextMenu(sessionName, { clientX: 100, clientY: 200, button: 2 });
    expect(screen.getByRole('menu')).toHaveClass('pointer-triggered');

    fireEvent.click(triggers[0]);
    expect(screen.queryByRole('menu')).toBeNull();
    expect(triggers[0]).toHaveAttribute('aria-expanded', 'false');

    const trigger = triggers[1];
    fireEvent.click(trigger);
    await waitFor(() => {
      const menu = screen.getByRole('menu');
      expect(trigger).toHaveAttribute('aria-expanded', 'true');
      expect(menu).not.toHaveClass('pointer-triggered');
      expect(menu.style.left).toBeTruthy();
      expect(menu.style.top).toBeTruthy();
    });
  });
});

describe('SessionDrawer — staged changes waiting in recent sessions', () => {
  it('badges the recents holding staged changes, asking about the first recents only', async () => {
    const sessions = Array.from({ length: STAGED_COUNTS_MAX_SESSIONS + 1 }, (_, n) => ({
      id: `1111-1111-1111-${String(n).padStart(4, '0')}`,
      name: `Session ${n}`,
    }));
    const pending = { [sessions[1].id]: 2, [sessions[6].id]: 4 };
    resetStagedCountsCache();
    const counts = api.getStagedCounts.mockImplementation(async (ids) => ({
      counts: Object.fromEntries(ids.filter((id) => pending[id]).map((id) => [id, pending[id]])),
    }));
    // An earlier, smaller ask (the continue card's) answers only its own ids.
    const few = sessions.slice(0, 5);
    const { rerender } = renderDrawer({ sessions: few, open: false });
    expect(counts).not.toHaveBeenCalled();
    rerender(<SessionDrawer sessions={few} open onClose={vi.fn()} onOpenSettings={vi.fn()} />);
    const row = (n) => screen.getByText(`Session ${n}`).closest('.session-drawer-session');
    expect(await within(row(1)).findByTestId('staged-count-badge')).toHaveTextContent('2');
    expect(counts).toHaveBeenLastCalledWith(few.map((s) => s.id));

    rerender(<SessionDrawer sessions={sessions} open onClose={vi.fn()} onOpenSettings={vi.fn()} />);
    expect(await within(row(6)).findByTestId('staged-count-badge')).toHaveTextContent('4');
    expect(within(row(1)).getByTestId('staged-count-badge')).toHaveTextContent('2');
    expect(within(row(0)).queryByTestId('staged-count-badge')).toBeNull();
    expect(counts).toHaveBeenCalledTimes(2);
    expect(counts).toHaveBeenLastCalledWith(
      sessions.slice(5, STAGED_COUNTS_MAX_SESSIONS).map((s) => s.id)
    );

    // Reopening soon reuses the answer: each read spends the lookup budget
    // opening a session needs.
    const reopen = () => {
      rerender(
        <SessionDrawer
          sessions={sessions}
          open={false}
          onClose={vi.fn()}
          onOpenSettings={vi.fn()}
        />
      );
      rerender(
        <SessionDrawer sessions={sessions} open onClose={vi.fn()} onOpenSettings={vi.fn()} />
      );
    };
    reopen();
    reopen();
    expect(await within(row(1)).findByTestId('staged-count-badge')).toHaveTextContent('2');
    expect(counts).toHaveBeenCalledTimes(2);
    const now = Date.now();
    const clock = vi.spyOn(Date, 'now').mockReturnValue(now + STAGED_COUNTS_MIN_INTERVAL_MS);
    reopen();
    expect(counts).toHaveBeenCalledTimes(3);
    expect(counts).toHaveBeenLastCalledWith(
      sessions.slice(0, STAGED_COUNTS_MAX_SESSIONS).map((s) => s.id)
    );
    clock.mockRestore();
  });
});
