// covers: frontend/web/src/components/FloatingSearch.jsx
import { readFileSync } from 'node:fs';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import FloatingSearch from '../src/components/FloatingSearch';
import useGraphStore from '../src/store/graphStore';

vi.mock('../src/services/api', () => ({
  searchGraph: vi.fn(),
  getNodeDetails: vi.fn(),
}));

import * as api from '../src/services/api';

describe('FloatingSearch federation labels', () => {
  it('keeps expanded search within its measured row space', () => {
    const css = readFileSync('src/components/FloatingSearch.css', 'utf8');
    expect(css).not.toMatch(/\.floating-search\.is-collapsed\.is-expanded\s*\{[^}]*width:/);
    expect(css).toMatch(/\.floating-search-input\s*\{[^}]*min-width:\s*0/);
    expect(css).not.toMatch(/data-below-header/);
  });

  beforeEach(() => {
    vi.clearAllMocks();
    useGraphStore.setState({
      nodes: [],
      hiddenNodeIds: [],
      federationDepth: 1,
      stats: {
        federation: {
          search_has_multiple_graphs: true,
          graph_display_names: {
            local: 'Local Graph',
            'esam-main': 'eSam',
          },
          max_selectable_depth: 4,
        },
      },
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('shows graph prefix in search results when multiple graphs exist', async () => {
    api.searchGraph.mockResolvedValueOnce({
      nodes: [
        {
          id: 'federated::esam-main::1',
          type: 'Actor',
          name: 'Shared capability',
          metadata: { origin_graph_id: 'esam-main' },
        },
        {
          id: 'local-1',
          type: 'Actor',
          name: 'Local initiative',
          metadata: {},
        },
      ],
      edges: [],
    });

    render(<FloatingSearch />);
    const user = userEvent.setup();

    await user.type(screen.getByPlaceholderText('Search graph...'), 'sh');

    await waitFor(() => {
      expect(screen.getByText('eSam: Shared capability')).toBeInTheDocument();
      expect(screen.getByText('Local Graph: Local initiative')).toBeInTheDocument();
      expect(screen.getByText('Depth 1/4')).toBeInTheDocument();
    });
  });

  it('shows only node names when only local graph is available', async () => {
    useGraphStore.setState({
      stats: {
        federation: {
          search_has_multiple_graphs: false,
          graph_display_names: { local: 'Local Graph' },
          max_selectable_depth: 2,
        },
      },
    });

    api.searchGraph.mockResolvedValueOnce({
      nodes: [{ id: 'local-1', type: 'Actor', name: 'Only local node', metadata: {} }],
      edges: [],
    });

    render(<FloatingSearch />);
    const user = userEvent.setup();

    await user.type(screen.getByPlaceholderText('Search graph...'), 'lo');

    await waitFor(() => {
      expect(screen.getByText('Only local node')).toBeInTheDocument();
      expect(screen.queryByText('Local Graph: Only local node')).not.toBeInTheDocument();
      expect(screen.getByText('Depth 1/2')).toBeInTheDocument();
    });
  });

  it('hides depth indicator when graph is not federated (max depth 1)', async () => {
    useGraphStore.setState({
      stats: {
        federation: {
          search_has_multiple_graphs: false,
          graph_display_names: { local: 'Local Graph' },
          max_selectable_depth: 1,
        },
      },
    });

    api.searchGraph.mockResolvedValueOnce({
      nodes: [{ id: 'local-1', type: 'Actor', name: 'Only local node', metadata: {} }],
      edges: [],
    });

    render(<FloatingSearch />);
    const user = userEvent.setup();

    await user.type(screen.getByPlaceholderText('Search graph...'), 'lo');

    await waitFor(() => {
      expect(screen.getByText('Only local node')).toBeInTheDocument();
      expect(screen.queryByText(/Depth/)).not.toBeInTheDocument();
    });
  });

  it('uses the measured header edge instead of overlapping top chrome', async () => {
    const header = document.createElement('div');
    header.className = 'floating-header';
    header.getBoundingClientRect = () => ({ right: 350, bottom: 58 });
    document.body.appendChild(header);

    render(<FloatingSearch />);

    await waitFor(() => {
      const search = document.querySelector('.floating-search');
      expect(search.style.getPropertyValue('--floating-search-left')).toBe('362px');
      expect(search.style.getPropertyValue('--floating-header-bottom')).toBe('58px');
    });
    header.remove();
  });

  it('keeps tracking a moving header when a resize occurs during its transition', () => {
    let nextFrame = 0;
    const frames = new Map();
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => {
      frames.set(++nextFrame, callback);
      return nextFrame;
    });
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation((id) => frames.delete(id));
    const header = document.createElement('div');
    header.className = 'floating-header';
    let right = 350;
    header.getBoundingClientRect = () => ({ right, bottom: 58 });
    document.body.appendChild(header);

    try {
      render(<FloatingSearch />);
      const transition = new Event('transitionrun');
      Object.defineProperty(transition, 'propertyName', { value: 'left' });
      header.dispatchEvent(transition);
      window.dispatchEvent(new Event('resize'));
      right = 500;
      const pending = [...frames.values()];
      frames.clear();
      pending.forEach((callback) => callback());
      expect(
        document.querySelector('.floating-search').style.getPropertyValue('--floating-search-left')
      ).toBe('512px');
      right = 600;
      const following = [...frames.values()];
      frames.clear();
      following.forEach((callback) => callback());
      expect(
        document.querySelector('.floating-search').style.getPropertyValue('--floating-search-left')
      ).toBe('612px');
    } finally {
      header.remove();
    }
  });

  it.each([
    ['without a staged indicator', 0],
    ['after the staged indicator', 700],
  ])(
    'collapses to an expandable icon in constrained desktop space, expanding %s',
    async (_, stagedRight) => {
      const header = document.createElement('div');
      header.className = 'floating-header';
      header.getBoundingClientRect = () => ({ right: 800, bottom: 58 });
      if (stagedRight) {
        const staged = document.createElement('button');
        staged.dataset.testid = 'write-mode-staged';
        staged.getBoundingClientRect = () => ({ right: stagedRight });
        header.appendChild(staged);
      }
      document.body.appendChild(header);

      render(<FloatingSearch />);

      await waitFor(() => {
        const search = document.querySelector('.floating-search');
        expect(search.dataset.stacked).toBe('false');
        expect(search.style.getPropertyValue('--floating-search-width')).toBe('44px');
        fireEvent.click(search.querySelector('.floating-search-expand'));
        expect(search).toHaveClass('is-expanded');
        expect(search.style.zIndex).toBe('301');
        // Stays on the header row, right-aligned to the viewport edge, never dropped below it.
        expect(search.dataset.belowHeader).toBeUndefined();
        const width = parseInt(search.style.getPropertyValue('--floating-search-width'), 10);
        const left = parseInt(search.style.getPropertyValue('--floating-search-left'), 10);
        expect(width).toBeGreaterThanOrEqual(260);
        expect(left + width).toBe(window.innerWidth - 16);
        // Never covers the staged indicator (G1).
        expect(left).toBe(Math.max(stagedRight + 12, window.innerWidth - 16 - 400));
      });
      header.remove();
    }
  );

  it('keeps search expanded with the desktop drawer open even in constrained space', () => {
    const app = document.createElement('div');
    app.className = 'app session-drawer-open';
    app.innerHTML =
      '<div class="session-drawer open"></div><div class="floating-header"><button data-testid="write-mode-staged">Staged</button></div>';
    app.querySelector('.session-drawer').getBoundingClientRect = () => ({ right: 280 });
    app.querySelector('.floating-header').getBoundingClientRect = () => ({
      right: 800,
      bottom: 58,
    });
    document.body.appendChild(app);
    render(<FloatingSearch />);
    const search = document.querySelector('.floating-search');
    expect(search).not.toHaveClass('is-collapsed');
    expect(search.querySelector('.floating-search-input')).toBeVisible();
    expect(search.dataset.stacked).toBe('true');
    expect(app.querySelector('[data-testid="write-mode-staged"]')).toBeVisible();
    expect(search.style.getPropertyValue('--floating-search-left')).toBe('296px');
    expect(search.style.getPropertyValue('--floating-search-width')).toBe(
      `${window.innerWidth - 312}px`
    );
    expect(search.style.getPropertyValue('--floating-header-bottom')).toBe('58px');
    app.remove();
  });

  it('shrinks on the header row when the full search control does not fit', async () => {
    const originalInnerWidth = window.innerWidth;
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 760 });
    Object.defineProperty(document.documentElement, 'clientWidth', {
      configurable: true,
      value: 760,
    });

    const header = document.createElement('div');
    header.className = 'floating-header';
    header.getBoundingClientRect = () => ({ right: 350, bottom: 58 });
    document.body.appendChild(header);

    try {
      render(<FloatingSearch />);

      await waitFor(() => {
        const search = document.querySelector('.floating-search');
        expect(search.dataset.stacked).toBe('false');
        expect(search.style.getPropertyValue('--floating-search-left')).toBe('362px');
        expect(search.style.getPropertyValue('--floating-search-width')).toBe('382px');
        expect(search.style.getPropertyValue('--floating-header-bottom')).toBe('58px');
      });
    } finally {
      header.remove();
      Object.defineProperty(window, 'innerWidth', {
        configurable: true,
        value: originalInnerWidth,
      });
      delete document.documentElement.clientWidth;
    }
  });
});
