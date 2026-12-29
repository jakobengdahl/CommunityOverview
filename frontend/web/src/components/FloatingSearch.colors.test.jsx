/**
 * @vitest-environment jsdom
 */
// covers: frontend/web/src/components/FloatingSearch.jsx
import { describe, it, expect, vi, afterEach } from 'vitest';
import { act, fireEvent, render, waitFor } from '@testing-library/react';
import FloatingSearch from './FloatingSearch';
import { COLOR_MAP } from './FloatingToolbar';

const mockUseGraphStore = vi.fn();

vi.mock('../store/graphStore', () => ({
  default: () => mockUseGraphStore(),
}));

vi.mock('../i18n', () => ({
  useI18n: () => ({
    t: (key) =>
      ({
        'floating_search.placeholder': 'Search graph...',
        'floating_search.aria_label': 'Search',
        'floating_search.local_graph': 'Local',
        'floating_search.in_view_badge': 'in view',
        'mobile_nav.search_panel_title': 'Search',
        'federation.depth_indicator_tooltip': 'Search depth',
        'federation.depth_indicator': 'Depth',
      })[key] || key,
    language: 'en',
  }),
}));

vi.mock('../services/api', () => ({
  searchGraph: vi.fn(),
  getNodeDetails: vi.fn(),
  getRelatedNodes: vi.fn(),
}));

import * as api from '../services/api';

const SCHEMA = {
  node_types: {
    Questionnaire: { color: '#7C3AED' },
    Capability: { color: '#F59E0B' },
    Actor: { labels: { en: 'Organisation' } },
  },
};

let storeState;

function makeStore(overrides = {}) {
  storeState = {
    nodes: [],
    hiddenNodeIds: [],
    addNodesToVisualization: vi.fn(),
    publishMembership: vi.fn(),
    clearVisualization: vi.fn(),
    setFocusNodeId: vi.fn(),
    setPendingGroups: vi.fn(),
    setPendingAnnotations: vi.fn(),
    federationDepth: 1,
    stats: null,
    schema: SCHEMA,
    guideSearchInput: null,
    clearGuideSearchInput: vi.fn(),
    requestCloseMenus: vi.fn(),
    ...overrides,
  };
  mockUseGraphStore.mockImplementation(() => storeState);
  return storeState;
}

async function renderWithResults(nodes) {
  makeStore();
  api.searchGraph.mockResolvedValue({ nodes });

  const view = render(<FloatingSearch />);
  fireEvent.change(view.container.querySelector('input'), { target: { value: 'qu' } });
  await waitFor(() => expect(api.searchGraph).toHaveBeenCalledWith('qu', expect.any(Object)));
  return view;
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function renderWithTimedResults(nodes) {
  api.searchGraph.mockResolvedValue({ nodes });

  const view = render(<FloatingSearch />);
  fireEvent.change(view.container.querySelector('input'), { target: { value: 'qu' } });
  await act(async () => {
    vi.advanceTimersByTime(300);
  });
  return view;
}

afterEach(() => {
  vi.useRealTimers();
  vi.clearAllMocks();
});

describe('FloatingSearch result colors', () => {
  it('colors a custom node type from the schema instead of the neutral default', async () => {
    const { container } = await renderWithResults([
      { id: 'n1', name: 'Survey', type: 'Questionnaire' },
    ]);

    await waitFor(() => expect(container.querySelector('.floating-search-result')).toBeTruthy());

    const dot = container.querySelector('.floating-search-result-dot');
    expect(dot.style.backgroundColor).toBe('rgb(124, 58, 237)'); // #7C3AED
    // The type label keeps the shared readable text color; a dark type color
    // stays on the dot and icon only.
    expect(container.querySelector('.floating-search-result-type').style.color).toBe('');
  });

  it('uses the schema color for a legacy type the profile recolors, matching the toolbar', async () => {
    const { container } = await renderWithResults([
      { id: 'n2', name: 'Reporting', type: 'Capability' },
    ]);

    await waitFor(() => expect(container.querySelector('.floating-search-result')).toBeTruthy());

    const dot = container.querySelector('.floating-search-result-dot');
    expect(dot.style.backgroundColor).toBe('rgb(245, 158, 11)'); // schema #F59E0B
    expect(COLOR_MAP.Capability).toBe('#F97316');
  });
});

describe('FloatingSearch async behavior', () => {
  it('keeps the spinner visible when an older cancelled search resolves during a newer search', async () => {
    vi.useFakeTimers();
    makeStore();
    const first = deferred();
    const second = deferred();
    api.searchGraph.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);

    const { container } = render(<FloatingSearch />);
    const input = container.querySelector('input');

    fireEvent.change(input, { target: { value: 'al' } });
    await act(async () => {
      vi.advanceTimersByTime(300);
    });
    expect(container.querySelector('.floating-search-spinner')).toBeTruthy();

    fireEvent.change(input, { target: { value: 'alp' } });
    await act(async () => {
      vi.advanceTimersByTime(300);
    });
    expect(api.searchGraph).toHaveBeenCalledTimes(2);

    await act(async () => {
      first.resolve({ nodes: [{ id: 'old', name: 'Old', type: 'Capability' }] });
      await first.promise;
    });

    expect(container.querySelector('.floating-search-spinner')).toBeTruthy();

    await act(async () => {
      second.resolve({ nodes: [{ id: 'new', name: 'New', type: 'Capability' }] });
      await second.promise;
    });

    expect(container.querySelector('.floating-search-spinner')).toBeFalsy();
  });
});

describe('FloatingSearch Enter and weak-match hint', () => {
  async function typeAndEnter(response, value = 'census') {
    vi.useFakeTimers();
    const store = makeStore();
    if (response instanceof Error) api.searchGraph.mockRejectedValue(response);
    else api.searchGraph.mockResolvedValue(response);
    api.getRelatedNodes.mockResolvedValue({ edges: [] });
    const view = render(<FloatingSearch />);
    const input = view.container.querySelector('input');
    fireEvent.change(input, { target: { value } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await act(async () => {
      vi.advanceTimersByTime(0);
    });
    return { ...view, input, store };
  }

  it('Enter before the debounce searches once at once and adds the first result', async () => {
    const { container, store } = await typeAndEnter({
      nodes: [
        { id: 'n1', name: 'Census 2030', type: 'Capability' },
        { id: 'n2', name: 'Census frame', type: 'Capability' },
      ],
    });
    await act(async () => {
      vi.advanceTimersByTime(300);
    });

    expect(api.searchGraph).toHaveBeenCalledTimes(1);
    expect(store.publishMembership).toHaveBeenCalledWith('nodes_added', ['n1'], expect.anything());
    expect(container.querySelector('.floating-search-hint')).toBeFalsy();
  });

  it.each([
    [
      'a name match ranked below a description-only hit',
      {
        nodes: [
          { id: 'd1', name: 'Population register' },
          { id: 'n1', name: 'Census frame' },
        ],
      },
    ],
    [
      'a federated name match after a local semantic fallback',
      {
        semantic: true,
        nodes: [
          { id: 'd1', name: 'Population register' },
          { id: 'f1', name: 'Census frame', metadata: { origin_graph_id: 'peer' } },
        ],
      },
    ],
    ['a hit of the queried type', { nodes: [{ id: 'd1', name: 'Steward', type: 'Role' }] }, 'role'],
    [
      "a hit of the type's shown label",
      { nodes: [{ id: 'd1', name: 'Statistics Office', type: 'Actor' }] },
      'organisation',
    ],
    [
      'a name with every query word',
      { nodes: [{ id: 'd1', name: 'Census frame' }] },
      'frame census',
    ],
    [
      'a name that differs only in accents',
      { nodes: [{ id: 'd1', name: 'Region Skåne' }] },
      'skane',
    ],
  ])(
    '%s is a close match: no hint, Enter adds the first result',
    async (_label, response, query) => {
      const { container, store } = await typeAndEnter(response, query);

      expect(store.publishMembership).toHaveBeenCalledWith(
        'nodes_added',
        ['d1'],
        expect.anything()
      );
      expect(container.querySelector('.floating-search-hint')).toBeFalsy();
    }
  );

  it('weak hits show the hint and Enter adds none until the user highlights one', async () => {
    const { container, input, store } = await typeAndEnter({
      nodes: [{ id: 'r1', name: 'R package census', type: 'Capability' }],
      semantic: true,
    });

    expect(container.querySelector('.floating-search-hint')).toBeTruthy();
    expect(container.querySelectorAll('.floating-search-result')).toHaveLength(1);
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(store.publishMembership).not.toHaveBeenCalled();

    fireEvent.keyDown(input, { key: 'ArrowDown' });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(store.publishMembership).toHaveBeenCalledWith('nodes_added', ['r1'], expect.anything());
  });

  it.each([
    ['no results', { nodes: [] }, 'floating_search.no_close_matches_without_assistant'],
    ['a failed search', new Error('offline'), 'floating_search.search_failed'],
  ])('%s show the matching hint', async (_label, response, key) => {
    const { container } = await typeAndEnter(response);

    expect(container.querySelector('.floating-search-hint').textContent).toBe(key);
    expect(container.querySelector('.floating-search-result')).toBeFalsy();
  });

  it('a whitespace-only query never searches', async () => {
    const { store } = await typeAndEnter({ nodes: [{ id: 'x', name: 'Any' }] }, '   ');
    await act(async () => {
      vi.advanceTimersByTime(300);
    });

    expect(api.searchGraph).not.toHaveBeenCalled();
    expect(store.publishMembership).not.toHaveBeenCalled();
  });
});

describe('FloatingSearch actions', () => {
  it('groups results and lets keyboard users create a node or ask when available', async () => {
    vi.useFakeTimers();
    const create = vi.fn();
    const store = makeStore({
      nodes: [{ id: 'visible' }],
      llmAvailable: true,
      setChatPanelOpen: vi.fn(),
      setGuideChatInput: vi.fn(),
    });
    api.searchGraph.mockResolvedValue({
      nodes: [
        { id: 'other', name: 'Query other', type: 'Capability' },
        { id: 'visible', name: 'Query visible', type: 'Actor' },
      ],
    });
    const { container, getByText } = render(<FloatingSearch onCreateNode={create} />);
    const input = container.querySelector('input');
    fireEvent.change(input, { target: { value: 'query' } });
    await act(async () => vi.advanceTimersByTimeAsync(300));
    expect(
      [...container.querySelectorAll('.floating-search-group')].map((e) => e.textContent)
    ).toEqual(['floating_search.on_canvas', 'floating_search.in_graph']);
    expect(container.querySelector('.floating-search-result-name').textContent).toBe(
      'Query visible'
    );
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    fireEvent.keyDown(input, { key: 'Enter' });
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(create).toHaveBeenCalledWith('Capability', 'query');
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: 'query again' } });
    await act(async () => vi.advanceTimersByTimeAsync(300));
    fireEvent.click(getByText('floating_search.ask'));
    expect(store.setGuideChatInput).toHaveBeenCalledWith({
      text: 'query again',
      animated: false,
      auto_send: false,
    });
    expect(store.setChatPanelOpen).toHaveBeenCalledWith(true);
    api.searchGraph.mockResolvedValue({ nodes: [] });
    fireEvent.change(input, { target: { value: 'new name' } });
    await act(async () => vi.advanceTimersByTimeAsync(300));
    fireEvent.click(getByText('floating_search.create'));
    fireEvent.click(getByText('Organisation'));
    expect(create).toHaveBeenLastCalledWith('Actor', 'new name');
    fireEvent.focus(input);
    expect(container.querySelector('.floating-search-types')).toBeNull();
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(create).toHaveBeenCalledTimes(2);
  });

  it('does not offer asking without an assistant', async () => {
    vi.useFakeTimers();
    makeStore({ llmAvailable: false });
    api.searchGraph.mockResolvedValue({ nodes: [] });
    const { container, queryByText } = render(<FloatingSearch onCreateNode={vi.fn()} />);
    fireEvent.change(container.querySelector('input'), { target: { value: 'missing' } });
    await act(async () => vi.advanceTimersByTimeAsync(300));
    expect(queryByText('floating_search.ask')).toBeNull();
    expect(queryByText('floating_search.create')).not.toBeNull();
  });
});
