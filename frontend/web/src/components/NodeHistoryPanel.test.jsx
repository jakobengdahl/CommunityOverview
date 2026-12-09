// covers: frontend/web/src/components/NodeHistoryPanel.jsx
/**
 * @vitest-environment jsdom
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, cleanup } from '@testing-library/react';
import NodeHistoryPanel from './NodeHistoryPanel';
import useGraphStore from '../store/graphStore';

const nowIso = () => new Date().toISOString();

function readStylesheet() {
  return readFileSync(join(process.cwd(), 'src/components/NodeHistoryPanel.css'), 'utf8');
}

function seed(entries) {
  useGraphStore.setState({
    navHistory: entries,
    nodes: entries.map((e) => ({ id: e.id, name: e.name, type: e.type })),
    focusNodeId: null,
  });
}

describe('NodeHistoryPanel', () => {
  beforeEach(() => {
    useGraphStore.setState({ navHistory: [], nodes: [], focusNodeId: null });
  });
  afterEach(cleanup);

  it('renders nothing when the trail is empty', () => {
    const { container } = render(<NodeHistoryPanel />);
    expect(container.firstChild).toBeNull();
  });

  it('shows a toggle with the entry count once there is history', () => {
    seed([{ id: 'a', name: 'Alpha', type: 'Goal', action: 'added', at: nowIso() }]);
    render(<NodeHistoryPanel />);
    expect(screen.getByText('1')).toBeDefined();
    // Panel is collapsed by default: the row is not shown yet.
    expect(screen.queryByText('Alpha')).toBeNull();
  });

  it('anchors the dropdown under the header trigger above other chrome', () => {
    const css = readStylesheet();
    expect(css).toMatch(/\.node-history\s*\{[^}]*position:\s*relative/);
    expect(css).toMatch(/\.node-history-panel\s*\{[^}]*position:\s*absolute/);
    expect(css).toMatch(/\.node-history-panel\s*\{[^}]*z-index:\s*102/);
    expect(css).toMatch(/max-width:\s*calc\(100vw - 16px\)/);
  });

  it('opens the panel and lists entries with their action labels', () => {
    seed([
      { id: 'a', name: 'Alpha', type: 'Goal', action: 'added', at: nowIso() },
      { id: 'b', name: 'Beta', type: 'Actor', action: 'visited', at: nowIso() },
    ]);
    const rect = vi
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockReturnValue({ left: -40 });
    const header = document.body.appendChild(document.createElement('div'));
    header.className = 'floating-header';
    render(<NodeHistoryPanel />, { container: header });
    fireEvent.click(screen.getByRole('button', { name: 'Recent nodes' }));
    expect(screen.getByRole('dialog').style.transform).toBe('translateX(48px)');
    const app = document.createElement('div');
    app.className = 'app session-drawer-open';
    app.innerHTML = '<div class="session-drawer open"></div>';
    app.firstChild.getBoundingClientRect = () => ({ right: 280 });
    document.body.appendChild(app);
    fireEvent(window, new Event('resize'));
    expect(screen.getByRole('dialog').style.transform).toBe('translateX(328px)');
    expect(screen.getByRole('dialog').style.maxWidth).toBe(`${window.innerWidth - 296}px`);
    app.remove();
    fireEvent(header, new Event('transitionend'));
    expect(screen.getByRole('dialog').style.transform).toBe('translateX(48px)');
    rect.mockRestore();
    expect(screen.getByText('Alpha')).toBeDefined();
    expect(screen.getByText('Beta')).toBeDefined();
    expect(screen.getByText('Added')).toBeDefined();
    expect(screen.getByText('Visited')).toBeDefined();
  });

  it('navigates to a node when its row is clicked', () => {
    seed([{ id: 'a', name: 'Alpha', type: 'Goal', action: 'added', at: nowIso() }]);
    render(<NodeHistoryPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Recent nodes' }));
    fireEvent.click(screen.getByText('Alpha'));
    expect(useGraphStore.getState().focusNodeId).toBe('a');
  });

  it('clears the trail via the clear button', () => {
    seed([{ id: 'a', name: 'Alpha', type: 'Goal', action: 'added', at: nowIso() }]);
    render(<NodeHistoryPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Recent nodes' }));
    fireEvent.click(screen.getByRole('button', { name: 'Clear' }));
    expect(useGraphStore.getState().navHistory).toHaveLength(0);
  });

  it('closes the panel on Escape', () => {
    seed([{ id: 'a', name: 'Alpha', type: 'Goal', action: 'added', at: nowIso() }]);
    render(<NodeHistoryPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Recent nodes' }));
    expect(screen.getByText('Alpha')).toBeDefined();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByText('Alpha')).toBeNull();
  });
});
