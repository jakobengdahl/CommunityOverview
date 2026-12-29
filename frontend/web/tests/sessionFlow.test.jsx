// covers: frontend/web/src/App.jsx
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { echoingOpsFetch } from './fakeSessionServer';
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react';
import en from '../src/i18n/en.json';

import * as sessionStore from '../src/services/sessionStore';

// Latest props of interest as the canvas actually received them, so a test can
// assert on App's wiring rather than on the store alone.
const canvasProps = vi.hoisted(() => ({ baselineEpoch: null }));

// GraphCanvas stub: replays the saveViewSignal round-trip that App's session
// snapshot mechanism is multiplexed over, without rendering ReactFlow.
vi.mock('@community-graph/ui-graph-canvas', async (importOriginal) => {
  const actual = await importOriginal();
  const { useEffect } = await import('react');
  function GraphCanvas({
    nodes = [],
    edges = [],
    saveViewSignal = 0,
    onSaveView,
    canvasBaselineEpoch,
    remoteAnnotationOps,
    shapeOverrides,
    typeShapes,
    nodeMarks,
    onAnnotationChange,
    onCanvasAnnotationsChange,
  }) {
    canvasProps.baselineEpoch = canvasBaselineEpoch;
    canvasProps.onAnnotationChange = onAnnotationChange;
    canvasProps.onCanvasAnnotationsChange = onCanvasAnnotationsChange;
    canvasProps.nodeMarks = nodeMarks;
    canvasProps.remoteAnnotationOps = remoteAnnotationOps;
    canvasProps.shapeOverrides = shapeOverrides;
    canvasProps.typeShapes = typeShapes;
    useEffect(() => {
      canvasProps.committedNodeIds = nodes.map((n) => n.id);
    });
    useEffect(() => {
      if (saveViewSignal > 0 && onSaveView) {
        onSaveView({
          nodes: nodes.map((n) => ({ id: n.id, position: { x: 11, y: 22 }, parentId: undefined })),
          edges: edges.map((e) => ({
            id: e.id,
            source: e.source,
            target: e.target,
            label: e.label,
          })),
          groups: [],
          annotations: canvasProps.viewAnnotations,
        });
      }
    }, [saveViewSignal, onSaveView]); // eslint-disable-line react-hooks/exhaustive-deps
    return <div data-testid="graph-canvas-stub" />;
  }
  return {
    ...actual,
    GraphCanvas,
    positionNewNodes: (newNodes) => newNodes,
  };
});
vi.mock('@community-graph/ui-graph-canvas/styles', () => ({}));

const NODE_A = { id: 'node-a', type: 'Actor', name: 'Actor A' };
const NODE_B = { id: 'node-b', type: 'Theme', name: 'Theme B' };

// The api mock the latest App import was given (a fresh App gets fresh mocks).
const apiMocks = vi.hoisted(() => ({ latest: null }));
vi.mock('../src/services/api', () => {
  let idCounter = 0;
  apiMocks.latest = {
    generateVisualizationSessionId: vi.fn(() => `1234-000${++idCounter}`),
    getVisualizationStreamUrl: vi.fn(() => 'http://localhost/stream'),
    getSessionStreamUrl: vi.fn((id) => `http://localhost/api/sessions/${id}/stream`),
    getSessionOpsUrl: vi.fn((id) => `http://localhost/api/sessions/${id}/ops`),
    getClientId: vi.fn(() => 'client-test'),
    setActiveSessionForRequests: vi.fn(),
    setSessionStaged: vi.fn(),
    setSessionModeUnknown: vi.fn(),
    isActiveSessionPossiblyStaged: vi.fn(() => false),
    setSessionModeDirect: vi.fn(),
    setSessionOnServer: vi.fn(),
    setStagingAvailable: vi.fn(),
    subscribeStagedMarks: vi.fn(() => () => {}),
    setMessageTranslator: vi.fn(),
    getStagedSessionBinding: vi.fn(() => null),
    getStagedChanges: vi.fn(async () => ({ items: [], count: 0 })),
    getStagedCounts: vi.fn(async () => ({ counts: {} })),
    getDisplayName: vi.fn(() => null),
    listServerSessions: vi.fn(async () => ({ sessions: [] })),
    renameServerSession: vi.fn(async () => ({})),
    saveSessionView: vi.fn(),
    deleteServerSession: vi.fn(async () => ({ deleted: true })),
    createSession: vi.fn(async () => ({ id: '9999-0001', write_mode: 'staged' })),
    setSessionWriteMode: vi.fn(async (id) => ({ id, write_mode: 'staged' })),
    getSession: vi.fn(async (id, opts) => {
      if (id === '5555-6666' && opts?.resolve) {
        return {
          id,
          state: {
            positions: { 'node-b': { x: 5, y: 6 } },
            hidden_node_ids: [],
            hidden_edge_ids: [],
            annotations: [],
          },
          resolved: { nodes: [NODE_B], edges: [] },
          roster: [],
        };
      }
      return { id, state: {}, resolved: { nodes: [], edges: [] }, roster: [] };
    }),
    getSchema: vi.fn(async () => ({ node_types: {} })),
    getSubtypes: vi.fn(async () => ({ subtypes: {} })),
    getTypeConventions: vi.fn(async () => ({ node_types: [] })),
    getPresentation: vi.fn(async () => ({ title: 'Test' })),
    getContentWarnings: vi.fn(async () => ({
      warning_count: 1,
      checks: [
        {
          code: 'missing_description',
          level: 'review',
          count: 1,
          items: [{ nodes: [{ id: 'bare', name: 'Bare', type: 'Actor' }] }],
        },
      ],
    })),
    sendChatMessage: vi.fn(async () => ({ content: 'ok', toolUsed: null, toolResult: null })),
    getGraphStats: vi.fn(async () => ({ total_nodes: 0, total_edges: 0 })),
    getUiCapabilities: vi.fn(async () => ({ llm_available: false })),
    getSavedView: vi.fn(async () => ({ success: false })),
    getNodeDetails: vi.fn(async () => ({ success: false })),
    getRelatedNodes: vi.fn(async () => ({ nodes: [] })),
    getCollectConfig: vi.fn(async () => ({})),
    addNodes: vi.fn(async () => ({ success: true, added_node_ids: [] })),
    updateNode: vi.fn(async () => ({ success: true })),
    deleteNodes: vi.fn(async () => ({ success: true })),
    addEdge: vi.fn(async () => ({ success: true })),
    updateEdge: vi.fn(async () => ({ success: true })),
    deleteEdge: vi.fn(async () => ({ success: true })),
    exportGraph: vi.fn(async () => ({ nodes: [], edges: [] })),
  };
  return apiMocks.latest;
});

// EventSource is not implemented in jsdom. This fake auto-delivers a snapshot so
// the sync client becomes "ready" and flushes queued ops during the test.
class FakeEventSource {
  constructor(url) {
    this.url = url;
    this.onmessage = null;
    this.onerror = null;
    FakeEventSource.instances.push(this);
    const scripted = FakeEventSource.microtaskMessagesByUrl[url.split('?')[0]];
    if (scripted) {
      queueMicrotask(() =>
        scripted.forEach((msg) => this.onmessage?.({ data: JSON.stringify(msg) }))
      );
      return;
    }
    const configuredSeq = FakeEventSource.snapshotSeqByUrl[url.split('?')[0]];
    const deliver = () =>
      this.onmessage?.({
        data: JSON.stringify({ type: 'snapshot', seq: configuredSeq ?? 0, session: { state: {} } }),
      });
    // A configured seq is delivered on a microtask: it lands after the load's
    // setBaseline but before App re-renders with the new session id, the
    // window where App's handlers are still bound to the previous session.
    if (configuredSeq === undefined) setTimeout(deliver, 0);
    else queueMicrotask(deliver);
  }
  close() {}
}
FakeEventSource.instances = [];
FakeEventSource.snapshotSeqByUrl = {};
// Messages delivered in order on one microtask, in place of the default
// snapshot: they land while App's handlers are still bound to the session
// being left (see the configured-seq note above).
FakeEventSource.microtaskMessagesByUrl = {};
global.EventSource = FakeEventSource;

// The sync client posts op batches with global fetch; capture them.
global.fetch = echoingOpsFetch(() => FakeEventSource.instances);

import App from '../src/App';
import * as api from '../src/services/api';
import useGraphStore from '../src/store/graphStore';
import { I18nProvider } from '../src/i18n';
import { SessionSyncClient, DEFAULT_REQUEST_TIMEOUT_MS } from '../src/services/sessionSyncClient';

// vi.clearAllMocks() keeps a mockImplementation() a test installed, so each
// module default is captured here and put back before every test; otherwise
// a test inherits whatever the test before it left behind (e.g. a
// getNodeDetails that resolves node-a lets a resync replay it).
const defaultMockImplementations = [
  ...Object.values(api).filter((fn) => vi.isMockFunction(fn)),
  global.fetch,
].map((fn) => [fn, fn.getMockImplementation()]);

// The server's view of every session but 5555-6666 for a resync reload:
// node-a and node-b, so a recovered op has something to act on.
function reloadWithNodesAB() {
  const original = api.getSession.getMockImplementation();
  api.getSession.mockImplementation(async (id, opts) =>
    id === '5555-6666'
      ? original(id, opts)
      : {
          id,
          state: { node_refs: ['node-a', 'node-b'] },
          resolved: { nodes: [NODE_A, NODE_B], edges: [] },
          roster: [],
        }
  );
}

// A recovered op whose replay waits on a node read until release(): an edge
// add in a staged session, read from the composed view. A recovered
// membership op is not replayed (its broadcast draws it), so this is the op
// that can pause the replay loop. Its ends come from reloadWithNodesAB.
function stallingRecoveredOp() {
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  api.isActiveSessionPossiblyStaged.mockReturnValue(true);
  api.getNodeDetails.mockImplementation(async (id) => {
    if (id !== 'node-a') return { success: false };
    await gate;
    return { node: NODE_A, edges: [] };
  });
  reloadWithNodesAB();
  const op = { op: 'edges_added', edges: [{ id: 'e-ab', source: 'node-a', target: 'node-b' }] };
  return { op, release };
}

function renderApp() {
  return render(
    <I18nProvider>
      <App />
    </I18nProvider>
  );
}

// The header title toggles the session drawer; "Menu" is the header's action menu.
function toggleDrawer() {
  fireEvent.click(document.querySelector('.floating-header-title'));
}

function opsFrom(fetchMock) {
  // Flatten every op sent across all captured op-batch POSTs.
  return fetchMock.mock.calls.flatMap(([, opts]) => {
    try {
      return JSON.parse(opts.body).ops || [];
    } catch {
      return [];
    }
  });
}

describe('Server-backed session lifecycle', () => {
  beforeEach(() => {
    window.localStorage.clear();
    useGraphStore.getState().clearVisualization();
    FakeEventSource.instances = [];
    FakeEventSource.snapshotSeqByUrl = {};
    FakeEventSource.microtaskMessagesByUrl = {};
    // Reset, or a leftover value from the previous test satisfies the "canvas
    // has rendered" barrier below and it stops being a barrier at all.
    canvasProps.baselineEpoch = null;
    canvasProps.viewAnnotations = undefined;
    vi.clearAllMocks();
    defaultMockImplementations.forEach(([fn, impl]) => {
      fn.mockReset();
      fn.mockImplementation(impl);
    });
    Object.defineProperty(window.navigator, 'onLine', {
      configurable: true,
      value: true,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('restores shape maps to the canvas and includes them in the next snapshot', async () => {
    const shapeOverrides = { 'node-b': { ref: 'config:example' } };
    const typeShapes = { Theme: { inline: { version: 1, base: 'triangle-up' } } };
    api.getSession.mockResolvedValue({
      id: '5555-6666',
      state: { shape_overrides: shapeOverrides, type_shapes: typeShapes },
      resolved: { nodes: [NODE_B], edges: [] },
      roster: [],
    });
    const syncState = vi.spyOn(SessionSyncClient.prototype, 'syncState');
    sessionStore.touchSession('5555-6666');
    renderApp();
    toggleDrawer();
    fireEvent.click(await screen.findByText('5555-6666'));
    await waitFor(() => expect(canvasProps.shapeOverrides).toEqual(shapeOverrides));
    expect(canvasProps.typeShapes).toEqual(typeShapes);

    await waitFor(
      () =>
        expect(syncState).toHaveBeenCalledWith(
          expect.objectContaining({ shape_overrides: shapeOverrides, type_shapes: typeShapes })
        ),
      { timeout: 3000 }
    );
  });

  it('the continue panel leaves once the canvas holds only an annotation', async () => {
    sessionStore.touchSession('5555-6666');
    const defaultGetSession = api.getSession.getMockImplementation();
    api.getSession.mockImplementation(async (id, opts) =>
      id === '5555-6666' && !opts
        ? { id, state: { node_refs: ['node-b'] }, roster: [] }
        : defaultGetSession(id, opts)
    );
    renderApp();
    const panel = () => screen.queryByRole('region', { name: 'Continue where you left off' });
    expect(
      await screen.findByRole('region', { name: 'Continue where you left off' })
    ).toBeInTheDocument();

    canvasProps.viewAnnotations = [{ id: 'note-1', kind: 'note', text: 'Why' }];
    act(() => {
      canvasProps.onAnnotationChange('create');
      canvasProps.onCanvasAnnotationsChange(true);
    });
    await waitFor(() => expect(panel()).not.toBeInTheDocument());
  });

  it('retrying the starting session mode keeps the continue panel', async () => {
    api.getUiCapabilities.mockImplementation(async () => ({
      llm_available: false,
      staged_sessions: true,
    }));
    // The switch's answer is lost and the re-read fails: the mode is unknown.
    api.setSessionWriteMode.mockRejectedValue(new TypeError('Failed to fetch'));
    const defaultGetSession = api.getSession.getMockImplementation();
    let startId;
    api.getSession.mockImplementation(async (id, opts) => {
      if (id === startId && !opts) throw new TypeError('Failed to fetch');
      if (id === '7777-8888' && !opts) return { id, state: { node_refs: ['node-b'] }, roster: [] };
      return defaultGetSession(id, opts);
    });
    sessionStore.touchSession('7777-8888');
    renderApp();
    [startId] = api.setActiveSessionForRequests.mock.calls[0];
    const panel = () => screen.queryByRole('region', { name: 'Continue where you left off' });
    await screen.findByRole('region', { name: 'Continue where you left off' });
    fireEvent.click(await screen.findByTestId('write-mode-direct'));
    fireEvent.click(screen.getByText('Use a session layer…'));
    fireEvent.click(await screen.findByRole('button', { name: 'Use session layer' }));
    expect(panel()).toBeInTheDocument();

    fireEvent.click(await screen.findByTestId('write-mode-unknown'));
    await waitFor(() =>
      expect(api.getSession).toHaveBeenCalledWith(
        startId,
        expect.objectContaining({ resolve: true })
      )
    );
    expect(panel()).toBeInTheDocument();
  });

  it('lists an entry saved before the empty flag only once the server shows content', async () => {
    window.localStorage.setItem(
      'graph_sessions_index',
      JSON.stringify([
        { id: '1111-2222', name: null, updatedAt: 2 },
        { id: '3333-4444', name: null, updatedAt: 1 },
      ])
    );
    const defaultGetSession = api.getSession.getMockImplementation();
    api.getSession.mockImplementation(async (id, opts) =>
      id === '1111-2222'
        ? { id, state: { node_refs: ['node-b'] }, roster: [] }
        : defaultGetSession(id, opts)
    );
    renderApp();
    await waitFor(() =>
      expect(sessionStore.listSessions().map((s) => s.id)).toEqual(['1111-2222'])
    );
    expect(sessionStore.getSession('3333-4444').empty).toBe(true);
  });

  it('shows a clear read-only offline state when the network is gone', async () => {
    renderApp();

    act(() => {
      Object.defineProperty(window.navigator, 'onLine', {
        configurable: true,
        value: false,
      });
      window.dispatchEvent(new Event('offline'));
    });

    expect(
      await screen.findByText('Offline — viewing only. Reconnect before editing the graph.')
    ).toBeInTheDocument();
  });

  it.each([['https://public.example/app/?session=9876-5432'], [null]])(
    'toolbar Save View captures the canvas and shows the session link (%s)',
    async (sessionUrl) => {
      vi.spyOn(SessionSyncClient.prototype, 'hasCaptureBaseline').mockReturnValue(true);
      api.saveSessionView.mockResolvedValue({
        success: true,
        session_id: '9876-5432',
        session_url: sessionUrl,
      });
      const getSession = api.getSession.getMockImplementation();
      api.getSession.mockImplementation(async (...args) => ({
        ...(await getSession(...args)),
        seq: 7,
      }));
      // This fake does not broadcast position ops; don't advance beyond its snapshot.
      const fetchOps = global.fetch.getMockImplementation();
      global.fetch.mockImplementation(async (...args) => {
        const response = await fetchOps(...args);
        return { ...response, json: async () => ({ applied: [], seq: 0 }) };
      });
      const { container } = renderApp();

      act(() => {
        useGraphStore.getState().updateVisualization([NODE_A], []);
      });

      // The SavedView button is the last toolbar item
      const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
      fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);

      await waitFor(() => {
        expect(screen.getByRole('dialog', { name: 'Save view' })).toBeInTheDocument();
      });
      // The shared round-trip persisted the canvas as incremental ops (step 6),
      // materialising the session on its op stream rather than a full-state PUT.
      await waitFor(() => {
        expect(global.fetch).toHaveBeenCalled();
      });
      // Layout only: membership is never part of a snapshot save.
      const ops = opsFrom(global.fetch);
      expect(ops).toEqual([{ op: 'node_moved', node_id: 'node-a', position: { x: 11, y: 22 } }]);
      const dialog = screen.getByRole('dialog');
      fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: 'Overview' } });
      fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
      await waitFor(() => expect(api.saveSessionView).toHaveBeenCalled());
      if (sessionUrl) {
        expect(await screen.findByRole('link', { name: 'Open session' })).toHaveAttribute(
          'href',
          sessionUrl
        );
      } else {
        await waitFor(() => expect(screen.getByText('View saved.')).toBeInTheDocument());
        expect(screen.queryByRole('link', { name: 'Open session' })).toBeNull();
      }
      expect(api.saveSessionView).toHaveBeenCalledWith(expect.any(String), 'Overview', 7);
      expect(sessionStore.listSessions()).toContainEqual(
        expect.objectContaining({ id: '9876-5432', name: 'Overview' })
      );
    }
  );

  it("a user's add sends the node's position with the add, not after it", async () => {
    renderApp();
    const placed = { ...NODE_A, position: { x: 11, y: 22 } };
    act(() => {
      useGraphStore.getState().publishMembership('nodes_added', ['node-a'], { nodes: [placed] });
    });
    // waitFor gives up after 1000ms, before the 1500ms debounce would save.
    await waitFor(() => {
      expect(opsFrom(global.fetch)).toEqual([
        { op: 'nodes_added', node_ids: ['node-a'], positions: { 'node-a': { x: 11, y: 22 } } },
      ]);
    });
  });

  it('the starting session is stored on the server once the start settles', async () => {
    renderApp();
    const sessionId = new URLSearchParams(window.location.search).get('session');
    // Its stream connect is what stores it (D15), before anything is added.
    await waitFor(() => {
      expect(
        FakeEventSource.instances.filter((es) =>
          es.url.includes(`/api/sessions/${sessionId}/stream`)
        )
      ).toHaveLength(1);
    });
  });

  // The canvas discards its position undo/redo history on this counter, so the
  // whole fix hangs on App passing it down. Asserted here — against the real App
  // and the real store — because the canvas-side and store-side tests both pass
  // even with the prop unwired.
  it('a wholesale canvas replacement reaches the canvas as a new baseline epoch; an in-place edit does not', async () => {
    renderApp();
    await waitFor(() => expect(typeof canvasProps.baselineEpoch).toBe('number'));
    const initial = canvasProps.baselineEpoch;

    // An in-place edit of the current contents (edge retype, node edit): the
    // canvas must not be told the baseline moved, or every edit would silently
    // destroy the user's undo history.
    await act(async () => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });
    expect(canvasProps.baselineEpoch).toBe(initial);

    // A saved view loaded over the running session: the canvas is emptied and
    // repopulated from the view's own coordinates, so the epoch must advance.
    await act(async () => {
      useGraphStore.getState().clearVisualization();
      useGraphStore.getState().addNodesToVisualization([NODE_A], []);
    });
    expect(canvasProps.baselineEpoch).toBe(initial + 1);
  });

  // Regression (SMALL_FIXES 2026-07-10): if a sync client's connect() throws
  // (e.g. new EventSource on a malformed stream URL), ensureSyncConnected must
  // not let the exception escape the un-guarded auto-save call site, nor leave a
  // half-connected client installed. Here the first save's connect() throws: the
  // failure is contained (persistSessionSnapshot still completes, so the Save
  // View dialog opens) and the next save builds a fresh client that flushes the
  // pending ops to the server.
  it('a sync connect failure is contained and recovers on the next save', async () => {
    const connectSpy = vi
      .spyOn(SessionSyncClient.prototype, 'connect')
      .mockImplementationOnce(() => {
        throw new Error('malformed stream URL');
      });

    const { container } = renderApp();

    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });

    const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
    const saveButton = toolbarButtons[toolbarButtons.length - 1];

    // First save: connect() throws but is swallowed, so the snapshot round-trip
    // completes and still opens the naming dialog (with the old bug the throw
    // escaped persistSessionSnapshot and this dialog never appeared).
    fireEvent.click(saveButton);
    await waitFor(() => {
      expect(connectSpy).toHaveBeenCalledTimes(1);
    });
    await waitFor(() => {
      expect(screen.getByRole('dialog', { name: 'Save view' })).toBeInTheDocument();
    });

    // Second save: a fresh client connects, so the pending ops finally reach the
    // server — proving the first failure was not left stuck in syncRef.
    fireEvent.click(saveButton);
    await waitFor(() => {
      expect(connectSpy.mock.calls.length).toBeGreaterThanOrEqual(2);
    });
    await waitFor(() => {
      expect(opsFrom(global.fetch).map((op) => op.op)).toContain('node_moved');
    });

    connectSpy.mockRestore();
  });

  it('clearing a materialised session syncs the empty state instead of being silently dropped (R4)', async () => {
    const { container } = renderApp();

    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });

    // Materialise the session via an explicit save (same path as the test above).
    const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
    fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
    await waitFor(() => {
      expect(global.fetch).toHaveBeenCalled();
    });
    // The user clears the materialised session: the empty membership reaches
    // the server as one explicit replace, not through the debounced autosave,
    // and the nodes leave the canvas on its broadcast.
    fireEvent.click(screen.getByRole('button', { name: en.header.menu }));
    fireEvent.click(screen.getByRole('menuitem', { name: en.header.clear_canvas_aria }));
    // Clearing asks first; confirm in the dialog.
    const confirmClear = screen.getByRole('dialog', { name: en.clear_confirm.title });
    fireEvent.click(within(confirmClear).getByRole('button', { name: en.clear_confirm.confirm }));
    expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a']);
    await waitFor(() => {
      expect(opsFrom(global.fetch)).toContainEqual({ op: 'nodes_replaced', node_ids: [] });
      expect(useGraphStore.getState().nodes).toEqual([]);
    });
  });

  it('an own replace applies on its broadcast, redrawing a shown node at the position it carries', async () => {
    renderApp();
    act(() => useGraphStore.getState().updateVisualization([NODE_A, NODE_B], []));
    act(() => useGraphStore.getState().publishMembership('nodes_added', ['node-a']));
    await waitFor(() => {
      expect(opsFrom(global.fetch)).toContainEqual(expect.objectContaining({ op: 'nodes_added' }));
    });
    const viewed = { ...NODE_A, _savedPosition: { x: 9, y: 9 } };
    act(() =>
      useGraphStore.getState().publishMembership('nodes_replaced', ['node-a'], {
        nodes: [viewed],
        view: { positions: { 'node-a': { x: 9, y: 9 } }, hidden_node_ids: ['node-a'] },
      })
    );
    expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a', 'node-b']);
    await waitFor(() => {
      expect(useGraphStore.getState().nodes).toEqual([viewed]);
    });
    // The rest of the view's layout is drawn from the same broadcast.
    expect(useGraphStore.getState().hiddenNodeIds).toEqual(['node-a']);
  });

  it('a broadcast view releases its autosave hold only once the canvas has drawn it', async () => {
    renderApp();
    act(() => useGraphStore.getState().updateVisualization([NODE_A], []));
    act(() => useGraphStore.getState().publishMembership('nodes_added', ['node-a']));
    await waitFor(() => {
      expect(opsFrom(global.fetch)).toContainEqual(expect.objectContaining({ op: 'nodes_added' }));
    });
    api.getNodeDetails.mockImplementation(async (id) =>
      id === 'node-b' ? { node: NODE_B, edges: [] } : { success: false }
    );
    const seenAtRelease = [];
    const hold = SessionSyncClient.prototype.holdLayoutSave;
    vi.spyOn(SessionSyncClient.prototype, 'holdLayoutSave').mockImplementation(function () {
      const release = hold.call(this);
      return () => {
        seenAtRelease.push(canvasProps.committedNodeIds);
        release();
      };
    });
    const source = FakeEventSource.instances
      .filter((es) => es.url.includes('/api/sessions/'))
      .at(-1);
    // React renders nothing inside act until it ends, so a release that does
    // not wait for the canvas's commit fires here against the old nodes.
    await act(async () => {
      source.onmessage({
        data: JSON.stringify({
          type: 'op',
          seq: 2000,
          client_id: 'someone-else',
          op: {
            op: 'nodes_replaced',
            node_ids: ['node-b'],
            positions: { 'node-b': { x: 1, y: 2 } },
            inserted_shape_overrides: { 'node-b': { builtin: true } },
            inserted_shape_revisions: { 'node:node-b': 1 },
          },
        }),
      });
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    await waitFor(() => expect(seenAtRelease).toEqual([['node-b']]));
    expect(canvasProps.shapeOverrides['node-b']).toEqual({ builtin: true });
    expect(useGraphStore.getState().shapeRevisions['node:node-b']).toBe(1);
  });

  it('an add carrying view-layout keys applies none of them', async () => {
    renderApp();
    act(() => useGraphStore.getState().updateVisualization([NODE_A], []));
    act(() => useGraphStore.getState().publishMembership('nodes_added', ['node-a']));
    await waitFor(() => {
      expect(opsFrom(global.fetch)).toContainEqual(expect.objectContaining({ op: 'nodes_added' }));
    });
    const source = FakeEventSource.instances
      .filter((es) => es.url.includes('/api/sessions/'))
      .at(-1);
    await act(async () => {
      source.onmessage({
        data: JSON.stringify({
          type: 'op',
          seq: 2000,
          client_id: 'someone-else',
          op: {
            op: 'nodes_added',
            node_ids: ['node-a'],
            hidden_node_ids: ['node-a'],
            annotations: [{ id: 'ann-x', type: 'note', text: 'x', version: 1 }],
            removed_annotation_ids: ['ann-y'],
          },
        }),
      });
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(useGraphStore.getState().hiddenNodeIds).toEqual([]);
    expect(canvasProps.remoteAnnotationOps || []).toEqual([]);
  });

  it('an older view load still reading its nodes never draws its annotations over a later one', async () => {
    renderApp();
    act(() => useGraphStore.getState().updateVisualization([NODE_A], []));
    act(() => useGraphStore.getState().publishMembership('nodes_added', ['node-a']));
    await waitFor(() => {
      expect(opsFrom(global.fetch)).toContainEqual(expect.objectContaining({ op: 'nodes_added' }));
    });
    let resolveRead;
    api.getNodeDetails.mockImplementation(
      (id) =>
        new Promise((resolve) => {
          resolveRead = () => resolve(id === 'node-b' ? { node: NODE_B, edges: [] } : {});
        })
    );
    const source = FakeEventSource.instances
      .filter((es) => es.url.includes('/api/sessions/'))
      .at(-1);
    const note = (text) => ({ id: 'ann-1', type: 'note', text, version: 1 });
    const deliver = (seq, op) =>
      source.onmessage({
        data: JSON.stringify({ type: 'op', seq, client_id: 'someone-else', op }),
      });
    await act(async () => {
      deliver(2000, {
        op: 'nodes_replaced',
        node_ids: ['node-a', 'node-b'],
        annotations: [note('older')],
      });
      deliver(2001, { op: 'nodes_replaced', node_ids: ['node-a'], annotations: [note('newer')] });
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    await act(async () => {
      resolveRead();
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    const upserts = (canvasProps.remoteAnnotationOps || []).filter(
      (o) => o.action === 'upsert-overlay' && o.overlay.id === 'ann-1'
    );
    expect(upserts.at(-1).overlay.text).toBe('newer');
  });

  it('a view load queued behind an op still reading holds autosave from when it arrives', async () => {
    renderApp();
    act(() => useGraphStore.getState().updateVisualization([NODE_A, NODE_B], []));
    act(() => useGraphStore.getState().publishMembership('nodes_added', ['node-a', 'node-b']));
    await waitFor(() => {
      expect(opsFrom(global.fetch)).toContainEqual(expect.objectContaining({ op: 'nodes_added' }));
    });
    let openGate;
    const gate = new Promise((resolve) => {
      openGate = resolve;
    });
    api.isActiveSessionPossiblyStaged.mockReturnValue(true);
    api.getNodeDetails.mockImplementation(async () => {
      await gate;
      return { node: NODE_A, edges: [] };
    });
    const holds = vi.spyOn(SessionSyncClient.prototype, 'holdLayoutSave');
    const source = FakeEventSource.instances
      .filter((es) => es.url.includes('/api/sessions/'))
      .at(-1);
    const deliver = (seq, op) =>
      source.onmessage({
        data: JSON.stringify({ type: 'op', seq, client_id: 'someone-else', op }),
      });
    await act(async () => {
      deliver(2000, {
        op: 'edges_added',
        edges: [{ id: 'e-ab', source: 'node-a', target: 'node-b' }],
      });
      deliver(2001, {
        op: 'nodes_replaced',
        node_ids: ['node-a'],
        positions: { 'node-a': { x: 3, y: 4 } },
      });
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    // Both operations hold autosave from receipt, including the queued replace.
    expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a', 'node-b']);
    expect(holds).toHaveBeenCalledTimes(2);
    await act(async () => {
      openGate();
    });
    await waitFor(() => {
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a']);
    });
    expect(holds).toHaveBeenCalledTimes(2);
  });

  it('a node read that never settles holds later ops only until its timeout, then is aborted', async () => {
    const timeouts = holdRequestTimeouts();
    try {
      renderApp();
      act(() => useGraphStore.getState().updateVisualization([NODE_A], []));
      act(() => useGraphStore.getState().publishMembership('nodes_added', ['node-a']));
      await waitFor(() => {
        expect(opsFrom(global.fetch)).toContainEqual(
          expect.objectContaining({ op: 'nodes_added' })
        );
      });
      const signals = [];
      api.getNodeDetails.mockImplementation((id, { signal } = {}) => {
        signals.push(signal);
        return new Promise(() => {});
      });
      const source = FakeEventSource.instances
        .filter((es) => es.url.includes('/api/sessions/'))
        .at(-1);
      const deliver = (seq, op) =>
        source.onmessage({
          data: JSON.stringify({ type: 'op', seq, client_id: 'someone-else', op }),
        });
      await act(async () => {
        deliver(2000, { op: 'nodes_added', node_ids: ['node-b'] });
        deliver(2001, { op: 'nodes_hidden', node_ids: ['node-a'] });
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(useGraphStore.getState().hiddenNodeIds).toEqual([]);
      act(() => timeouts.fireAll());
      await waitFor(() => expect(useGraphStore.getState().hiddenNodeIds).toEqual(['node-a']));
      expect(signals.map((signal) => signal?.aborted)).toEqual([true]);
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a']);
    } finally {
      timeouts.restore();
    }
  });

  it('an op left waiting in the session being left neither holds nor touches the new session', async () => {
    sessionStore.touchSession('5555-6666');
    renderApp();
    act(() => useGraphStore.getState().updateVisualization([NODE_A], []));
    act(() => useGraphStore.getState().publishMembership('nodes_added', ['node-a']));
    await waitFor(() => {
      expect(opsFrom(global.fetch)).toContainEqual(expect.objectContaining({ op: 'nodes_added' }));
    });
    let openGate;
    const gate = new Promise((resolve) => {
      openGate = resolve;
    });
    api.getNodeDetails.mockImplementation(async () => {
      await gate;
      return { node: { id: 'node-c', type: 'Actor', name: 'Actor C' }, edges: [] };
    });
    const streamFor = (id) =>
      FakeEventSource.instances.filter((es) => es.url.includes(`/api/sessions/${id}/`)).at(-1);
    const first = FakeEventSource.instances
      .filter((es) => es.url.includes('/api/sessions/'))
      .at(-1);
    await act(async () => {
      first.onmessage({
        data: JSON.stringify({
          type: 'op',
          seq: 2000,
          client_id: 'someone-else',
          op: { op: 'nodes_added', node_ids: ['node-c'] },
        }),
      });
      first.onmessage({
        data: JSON.stringify({
          type: 'op',
          seq: 2001,
          client_id: 'someone-else',
          op: { op: 'nodes_dimmed', node_ids: ['node-b'] },
        }),
      });
    });
    toggleDrawer();
    fireEvent.click(screen.getByText('5555-6666'));
    await waitFor(() => {
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b']);
    });
    await waitFor(() => expect(streamFor('5555-6666')).toBeTruthy());
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
      streamFor('5555-6666').onmessage({
        data: JSON.stringify({
          type: 'op',
          seq: 1,
          client_id: 'someone-else',
          op: { op: 'nodes_hidden', node_ids: ['node-b'] },
        }),
      });
    });
    await waitFor(() => expect(useGraphStore.getState().hiddenNodeIds).toEqual(['node-b']));
    // The old session's read settles: neither its op nor the one queued
    // behind it applies here.
    await act(async () => {
      openGate();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b']);
    expect(useGraphStore.getState().dimmedNodeIds).toEqual([]);
  });

  it('an own add draws its edges between nodes already shown', async () => {
    renderApp();
    act(() => useGraphStore.getState().updateVisualization([NODE_A, NODE_B], []));
    const edge = { id: 'e-ab', source: 'node-a', target: 'node-b' };
    act(() =>
      useGraphStore.getState().publishMembership('nodes_added', ['node-a', 'node-b'], {
        nodes: [NODE_A, NODE_B],
        edges: [edge],
      })
    );
    await waitFor(() => {
      expect(useGraphStore.getState().edges.map((e) => e.id)).toEqual(['e-ab']);
    });
  });

  it('MCP command dedup: same command_id is skipped, a different command_id re-applies (R5)', async () => {
    api.getNodeDetails.mockImplementation(async (id) =>
      id === 'node-a' ? { node: NODE_A, edges: [] } : { success: false }
    );
    renderApp();

    // The legacy push stream is the fixed, id-less URL (distinct from the
    // op-stream's `/api/sessions/{id}/stream`).
    const legacySource = await waitFor(() => {
      const found = FakeEventSource.instances.find((es) => es.url === 'http://localhost/stream');
      expect(found).toBeTruthy();
      return found;
    });

    const deliver = (commandId) =>
      act(() => {
        legacySource.onmessage({
          data: JSON.stringify({
            type: 'tool_result',
            result: { action: 'add_to_visualization', nodes: [NODE_A], edges: [] },
            command_id: commandId,
          }),
        });
      });

    // The starting session's op stream is open from the start (D15); the
    // server applied the push's membership, whose broadcast arrives there,
    // and the push draws the node the session now holds.
    const opSource = await waitFor(() => {
      const found = FakeEventSource.instances.find((es) => es.url.includes('/api/sessions/'));
      expect(found).toBeTruthy();
      return found;
    });
    await act(async () => new Promise((r) => setTimeout(r, 10))); // its snapshot
    act(() =>
      opSource.onmessage({
        data: JSON.stringify({
          type: 'op',
          client_id: 'mcp-agent',
          op: { op: 'nodes_added', node_ids: ['node-a'] },
          seq: 1,
        }),
      })
    );
    deliver('cmd-1');
    await waitFor(() => {
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a']);
    });

    act(() => {
      useGraphStore.getState().removeNode('node-a');
    });
    expect(useGraphStore.getState().nodes).toEqual([]);

    // A redelivery with the *same* command_id (the legacy stream and the hub
    // broadcasting the same push during their handover window) must be
    // skipped, not reapplied.
    deliver('cmd-1');
    await new Promise((r) => setTimeout(r, 50));
    expect(useGraphStore.getState().nodes).toEqual([]);

    // A *different* command_id — a later, legitimately repeated command, e.g.
    // an agent re-adding a node a user just removed — must still apply. This
    // is the exact bug found in review: dedup must be keyed by command_id,
    // not by payload content.
    deliver('cmd-2');
    await waitFor(() => {
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a']);
    });
  });

  it('defers the remote baseline until every held local edit releases the canvas queue', async () => {
    const connect = SessionSyncClient.prototype.connect;
    let client;
    vi.spyOn(SessionSyncClient.prototype, 'connect').mockImplementation(function (...args) {
      client = this;
      return connect.apply(this, args);
    });
    renderApp();
    act(() => useGraphStore.getState().updateVisualization([NODE_A], []));
    act(() => useGraphStore.getState().publishMembership('nodes_added', ['node-a']));
    await waitFor(() => expect(client).toBeTruthy());
    // Let the echo of this client's own nodes_added land first, so the remote op is newer.
    await waitFor(() => expect(client.appliedSeq).toBeGreaterThan(0));
    client.setBaseline({ node_refs: ['node-a'] });
    const release = client.holdLocalEdit();
    const source = FakeEventSource.instances
      .filter((es) => es.url.includes('/api/sessions/'))
      .at(-1);
    act(() =>
      source.onmessage({
        data: JSON.stringify({
          type: 'op',
          seq: client.appliedSeq + 1,
          client_id: 'other',
          op: { op: 'nodes_removed', node_ids: ['node-a'] },
        }),
      })
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(client.isMember('node-a')).toBe(true);
    expect(useGraphStore.getState().nodes.map((node) => node.id)).toContain('node-a');
    // A second edit starts after the wait resolves, before the queue resumes.
    let releaseNext;
    await act(async () => {
      release();
      releaseNext = client.holdLocalEdit();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(client.isMember('node-a')).toBe(true);
    await act(async () => {
      releaseNext();
    });
    await waitFor(() => expect(client.isMember('node-a')).toBe(false));
  });

  it('waits for an edit started during the resync fetch before applying its payload', async () => {
    const connect = SessionSyncClient.prototype.connect;
    let client;
    vi.spyOn(SessionSyncClient.prototype, 'connect').mockImplementation(function (...args) {
      client = this;
      return connect.apply(this, args);
    });
    renderApp();
    act(() => useGraphStore.getState().updateVisualization([NODE_A], []));
    act(() => useGraphStore.getState().publishMembership('nodes_added', ['node-a']));
    await waitFor(() => expect(client).toBeTruthy());
    let finishFetch;
    api.getSession.mockImplementationOnce(
      (id) =>
        new Promise((resolve) => {
          finishFetch = () =>
            resolve({ id, state: {}, resolved: { nodes: [NODE_B], edges: [] }, roster: [] });
        })
    );
    const source = FakeEventSource.instances
      .filter((es) => es.url.includes('/api/sessions/'))
      .at(-1);
    act(() =>
      source.onmessage({
        data: JSON.stringify({
          type: 'catch_up',
          seq: 2,
          ops: [{ op: 'nodes_hidden', node_ids: [] }],
        }),
      })
    );
    await waitFor(() => expect(finishFetch).toBeTruthy());
    const release = client.holdLocalEdit();
    await act(async () => {
      finishFetch();
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(useGraphStore.getState().nodes.map((node) => node.id)).toContain('node-a');
    await act(async () => {
      release();
    });
    await waitFor(() =>
      expect(useGraphStore.getState().nodes.map((node) => node.id)).toContain('node-b')
    );
  });

  it('waits for a local edit started while resync drains remote work', async () => {
    const connect = SessionSyncClient.prototype.connect;
    let client;
    vi.spyOn(SessionSyncClient.prototype, 'connect').mockImplementation(function (...args) {
      client = this;
      return connect.apply(this, args);
    });
    renderApp();
    act(() => useGraphStore.getState().updateVisualization([NODE_A], []));
    act(() => useGraphStore.getState().publishMembership('nodes_added', ['node-a']));
    await waitFor(() => expect(client).toBeTruthy());
    let releaseRead;
    api.getNodeDetails.mockImplementation(
      () =>
        new Promise((resolve) => {
          releaseRead = () => resolve({ node: NODE_B, edges: [] });
        })
    );
    const source = FakeEventSource.instances
      .filter((es) => es.url.includes('/api/sessions/'))
      .at(-1);
    act(() =>
      source.onmessage({
        data: JSON.stringify({
          type: 'op',
          seq: 1,
          client_id: 'other',
          op: { op: 'nodes_added', node_ids: ['node-b'] },
        }),
      })
    );
    await waitFor(() => expect(releaseRead).toBeTruthy());
    const readsBefore = api.getSession.mock.calls.length;
    act(() =>
      source.onmessage({
        data: JSON.stringify({
          type: 'catch_up',
          seq: 2,
          ops: [{ op: 'nodes_hidden', node_ids: [] }],
        }),
      })
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    const releaseEdit = client.holdLocalEdit();
    await act(async () => {
      releaseRead();
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(api.getSession.mock.calls.length).toBe(readsBefore);
    await act(async () => {
      releaseEdit();
    });
    await waitFor(() => expect(api.getSession.mock.calls.length).toBeGreaterThan(readsBefore));
  });

  // task fbd32fc9: a reconnect used to reload the canvas wholesale from
  // server truth with no way back for whatever this client edited while
  // disconnected. resyncFromServer now reads the sync client's still-queued
  // (never-delivered) ops before that reload and replays them afterwards, so
  // the local edit survives instead of silently vanishing.
  it('a reconnect resync restores a local edit that never reached the server, and reports the recovery', async () => {
    // The add is not replayed onto the canvas: the flush sends it and its
    // broadcast draws it.
    const pendingOps = [
      { op: 'nodes_hidden', node_ids: ['node-a'] },
      { op: 'nodes_added', node_ids: ['node-x'] },
    ];
    const getPendingOpsSpy = vi
      .spyOn(SessionSyncClient.prototype, 'getPendingOps')
      .mockReturnValue(pendingOps);
    reloadWithNodesAB();

    const { container } = renderApp();

    // Materialize a session (and its realtime stream) the same way the other
    // tests do — the actual queued content is irrelevant here since
    // getPendingOps is stubbed above to stand in for "an edit made offline".
    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });
    const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
    fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
    await waitFor(() => screen.getByRole('dialog', { name: 'Save view' }));

    const sessionSource = await waitFor(() => {
      const found = FakeEventSource.instances.find(
        (es) => es.url.includes('/api/sessions/') && es.url.includes('/stream')
      );
      expect(found).toBeTruthy();
      return found;
    });

    // The server has no record of node-a (it never got delivered) — the
    // default getSession mock resolves an empty session. A catch_up with a
    // missed op is what a genuine reconnect after a drop delivers.
    act(() => {
      sessionSource.onmessage({
        data: JSON.stringify({
          type: 'catch_up',
          seq: 5,
          ops: [{ op: 'nodes_hidden', node_ids: [] }],
          roster: [],
          claims: {},
        }),
      });
    });

    // The reload would otherwise have dropped the hide — it must come back,
    // and the recovery must be reported to the user.
    await waitFor(() => {
      expect(useGraphStore.getState().hiddenNodeIds).toContain('node-a');
    });
    expect(useGraphStore.getState().nodes.map((n) => n.id)).not.toContain('node-x');
    expect(api.getNodeDetails.mock.calls.map(([id]) => id)).not.toContain('node-x');
    await waitFor(() => {
      expect(
        screen.getByText('Reconnected — restored 1 change(s) made while offline')
      ).toBeInTheDocument();
    });

    getPendingOpsSpy.mockRestore();
  });

  // Review round 6 regression: an op enqueued *while* the reload request is
  // still in flight is neither reflected in the reload's payload nor in the
  // pre-request pending-ops snapshot (round 1's fix) — a second capture right
  // before the destructive apply must pick it up too.
  it('recovers an op enqueued while the reload request is still in flight', async () => {
    let callCount = 0;
    const lateOp = { op: 'nodes_hidden', node_ids: ['node-a'] };
    const getPendingOpsSpy = vi
      .spyOn(SessionSyncClient.prototype, 'getPendingOps')
      .mockImplementation(() => {
        callCount += 1;
        // First read (before the request starts): nothing queued yet.
        // Second read (right after it resolves): the op the user made
        // while it was in flight.
        return callCount === 1 ? [] : [lateOp];
      });
    reloadWithNodesAB();

    const { container } = renderApp();
    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });
    const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
    fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
    await waitFor(() => screen.getByRole('dialog', { name: 'Save view' }));

    const sessionSource = await waitFor(() => {
      const found = FakeEventSource.instances.find(
        (es) => es.url.includes('/api/sessions/') && es.url.includes('/stream')
      );
      expect(found).toBeTruthy();
      return found;
    });

    act(() => {
      sessionSource.onmessage({
        data: JSON.stringify({
          type: 'catch_up',
          seq: 5,
          ops: [{ op: 'nodes_hidden', node_ids: [] }],
          roster: [],
          claims: {},
        }),
      });
    });

    await waitFor(() => {
      expect(useGraphStore.getState().hiddenNodeIds).toContain('node-a');
    });
    expect(callCount).toBeGreaterThanOrEqual(2);

    getPendingOpsSpy.mockRestore();
  });

  // Review round 10 regression: an op the server terminally rejects (via
  // onDropped) *while* a resync's reload request is still in flight stays
  // visible in the pre-request pending-ops capture (round 1's fix) even
  // though it is gone from a second, post-request capture (round 6's fix) —
  // the union of the two (round 6) would otherwise keep it anyway and
  // resurrect content the server just explicitly refused.
  it('excludes an op the server terminally rejected while the reload was in flight', async () => {
    const originalConnect = SessionSyncClient.prototype.connect;
    let capturedClient = null;
    const connectSpy = vi
      .spyOn(SessionSyncClient.prototype, 'connect')
      .mockImplementation(function capture(...args) {
        capturedClient = this;
        return originalConnect.apply(this, args);
      });

    const droppedOp = { op: 'nodes_hidden', node_ids: ['node-a'] };
    const getPendingOpsSpy = vi
      .spyOn(SessionSyncClient.prototype, 'getPendingOps')
      .mockReturnValue([droppedOp]);

    let releaseGetSession;
    const getSessionGate = new Promise((resolve) => {
      releaseGetSession = resolve;
    });
    api.getSession.mockImplementationOnce(async (id) => {
      await getSessionGate;
      return { id, state: {}, resolved: { nodes: [], edges: [] }, roster: [] };
    });

    const { container } = renderApp();
    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });
    const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
    fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
    await waitFor(() => screen.getByRole('dialog', { name: 'Save view' }));
    expect(capturedClient).toBeTruthy();

    const sessionSource = await waitFor(() => {
      const found = FakeEventSource.instances.find(
        (es) => es.url.includes('/api/sessions/') && es.url.includes('/stream')
      );
      expect(found).toBeTruthy();
      return found;
    });

    act(() => {
      sessionSource.onmessage({
        data: JSON.stringify({
          type: 'catch_up',
          seq: 5,
          ops: [{ op: 'nodes_added', node_ids: [] }],
          roster: [],
          claims: {},
        }),
      });
    });

    // The reload's getSession() is now gated in flight. Simulate
    // SessionSyncClient reporting this exact op as terminally dropped in
    // that window — precisely what its own _flush() does synchronously on a
    // 400/413/404/410 for a single-op batch.
    act(() => {
      capturedClient.handlers.onDropped([droppedOp], 400);
    });

    await act(async () => {
      releaseGetSession();
      await Promise.resolve();
      await Promise.resolve();
    });

    // The drop must not have been resurrected onto the canvas.
    await waitFor(() => {
      expect(useGraphStore.getState().hiddenNodeIds || []).not.toContain('node-a');
    });

    connectSpy.mockRestore();
    getPendingOpsSpy.mockRestore();
  });

  // Review round 1 regression: reading the pending-ops queue *after* awaiting
  // the reload request would race SessionSyncClient's own reconnect flush
  // (armed right after onResync returns) — a flush that fires first can
  // splice those exact ops out of the queue before this read ever sees them,
  // silently reintroducing the data loss the test above guards against. The
  // fix is call *order*: getPendingOps must run before getSession, not after.
  it('captures pending ops before the reload request, not after (reconnect-flush race)', async () => {
    const callOrder = [];
    const getPendingOpsSpy = vi
      .spyOn(SessionSyncClient.prototype, 'getPendingOps')
      .mockImplementation(function pendingOpsSpy() {
        callOrder.push('getPendingOps');
        return [];
      });
    // Once, not permanently: a lasting override would leak past
    // vi.clearAllMocks() (which resets call history, not implementations)
    // into later tests.
    const getSessionMock = api.getSession.getMockImplementation();
    api.getSession.mockImplementationOnce(async (...args) => {
      callOrder.push('getSession');
      return getSessionMock(...args);
    });

    const { container } = renderApp();
    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });
    const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
    fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
    await waitFor(() => screen.getByRole('dialog', { name: 'Save view' }));

    const sessionSource = await waitFor(() => {
      const found = FakeEventSource.instances.find(
        (es) => es.url.includes('/api/sessions/') && es.url.includes('/stream')
      );
      expect(found).toBeTruthy();
      return found;
    });

    act(() => {
      sessionSource.onmessage({
        data: JSON.stringify({
          type: 'catch_up',
          seq: 5,
          ops: [{ op: 'nodes_hidden', node_ids: [] }],
          roster: [],
          claims: {},
        }),
      });
    });

    await waitFor(() => {
      expect(callOrder).toContain('getSession');
    });
    expect(callOrder.indexOf('getPendingOps')).toBeGreaterThanOrEqual(0);
    expect(callOrder.indexOf('getPendingOps')).toBeLessThan(callOrder.indexOf('getSession'));

    getPendingOpsSpy.mockRestore();
  });

  // Review round 2 regression: a flaky connection reconnecting twice before a
  // slow reload settles must not run two overlapping resyncs — that would
  // replay the same pending ops twice and show a duplicate recovery toast.
  it('a second reconnect while a resync is still in flight does not start a second reload', async () => {
    const pendingOp = { op: 'nodes_hidden', node_ids: ['node-a'] };
    const getPendingOpsSpy = vi
      .spyOn(SessionSyncClient.prototype, 'getPendingOps')
      .mockReturnValue([pendingOp]);

    let releaseGetSession;
    const getSessionGate = new Promise((resolve) => {
      releaseGetSession = resolve;
    });
    const getSessionCalls = [];
    // Once, not permanently: only one real call is expected (the guard must
    // block the second reconnect's), and a lasting override would leak past
    // vi.clearAllMocks() into later tests.
    api.getSession.mockImplementationOnce(async (id) => {
      getSessionCalls.push(id);
      await getSessionGate;
      return {
        id,
        state: { node_refs: ['node-a'] },
        resolved: { nodes: [NODE_A], edges: [] },
        roster: [],
      };
    });

    const { container } = renderApp();
    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });
    const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
    fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
    await waitFor(() => screen.getByRole('dialog', { name: 'Save view' }));

    const sessionSource = await waitFor(() => {
      const found = FakeEventSource.instances.find(
        (es) => es.url.includes('/api/sessions/') && es.url.includes('/stream')
      );
      expect(found).toBeTruthy();
      return found;
    });

    const deliverCatchUp = () =>
      act(() => {
        sessionSource.onmessage({
          data: JSON.stringify({
            type: 'catch_up',
            seq: 5,
            ops: [{ op: 'nodes_hidden', node_ids: [] }],
            roster: [],
            claims: {},
          }),
        });
      });

    deliverCatchUp(); // first reconnect: getSession call #1 starts, gated
    await waitFor(() => expect(getSessionCalls.length).toBe(1));
    deliverCatchUp(); // second reconnect while the first resync is still in flight
    await new Promise((r) => setTimeout(r, 20));
    expect(getSessionCalls.length).toBe(1);
    // getSessionCalls only sees the gated first call; a second resync would
    // reach the default mock instead, so count every call for this session.
    const resyncLoads = () =>
      api.getSession.mock.calls.filter(([id]) => id === getSessionCalls[0]).length;
    expect(resyncLoads()).toBe(1); // the second resync never called getSession

    await act(async () => {
      releaseGetSession();
      await Promise.resolve();
    });

    // The (single) in-flight resync still completed and recovered the op.
    await waitFor(() => {
      expect(useGraphStore.getState().hiddenNodeIds).toContain('node-a');
    });
    expect(resyncLoads()).toBe(1);

    getPendingOpsSpy.mockRestore();
  });

  // Review round 3 regression: replaying a recovered op onto the canvas
  // (applyRemoteOp) without also folding it into the sync client's own
  // baseline leaves the baseline stale — since this client's own echo for
  // that op never arrives (echoes of one's own ops are always skipped),
  // nothing else would ever fold it in, so every later autosave's diff would
  // treat the recovered content as still-unsent and resend it indefinitely.
  //
  // (The other review-round-3 finding — a hung reload permanently wedging
  // the reentrancy guard — is fixed by a token-guarded setTimeout self-heal
  // matching SessionSyncClient's own already-unit-tested request-timeout
  // precedent; simulating a real ~20s hang end-to-end through the full save
  // dialog flow was judged impractical to do reliably here.)
  //
  // foldOpIntoBaseline, not foldLocalOp (review round 7): folding a recovered
  // op with foldLocalOp — which additionally marks the annotation id to skip
  // one *confirming echo* — left a marker nothing would ever consume (an
  // ordinary op's echo is filtered by the "own client id" check before it
  // could reach that marker), which could then wrongly swallow a *different*
  // collaborator's later genuine edit to the same annotation. See
  // foldOpIntoBaseline's docstring in sessionSyncClient.js.
  it('folds each recovered op into the sync baseline, not just the canvas', async () => {
    const pendingOp = { op: 'nodes_hidden', node_ids: ['node-a'] };
    const getPendingOpsSpy = vi
      .spyOn(SessionSyncClient.prototype, 'getPendingOps')
      .mockReturnValue([pendingOp]);
    const foldOpIntoBaselineSpy = vi.spyOn(SessionSyncClient.prototype, 'foldOpIntoBaseline');
    const foldLocalOpSpy = vi.spyOn(SessionSyncClient.prototype, 'foldLocalOp');
    api.getNodeDetails.mockImplementation(async (id) =>
      id === 'node-a' ? { node: NODE_A, edges: [] } : { success: false }
    );

    const { container } = renderApp();
    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });
    const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
    fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
    await waitFor(() => screen.getByRole('dialog', { name: 'Save view' }));

    const sessionSource = await waitFor(() => {
      const found = FakeEventSource.instances.find(
        (es) => es.url.includes('/api/sessions/') && es.url.includes('/stream')
      );
      expect(found).toBeTruthy();
      return found;
    });

    act(() => {
      sessionSource.onmessage({
        data: JSON.stringify({
          type: 'catch_up',
          seq: 5,
          ops: [{ op: 'nodes_hidden', node_ids: [] }],
          roster: [],
          claims: {},
        }),
      });
    });

    await waitFor(() => {
      expect(foldOpIntoBaselineSpy).toHaveBeenCalledWith(pendingOp);
    });
    // Not the annotation-echo-marking variant — see the comment above.
    expect(foldLocalOpSpy).not.toHaveBeenCalled();

    getPendingOpsSpy.mockRestore();
    foldOpIntoBaselineSpy.mockRestore();
    foldLocalOpSpy.mockRestore();
  });

  it.each([
    [3, 3],
    [3, 1],
    [1, 3],
    [1, 1],
  ])('defers captured appearance replay on resync (node %s, type %s)', async (nodeRev, typeRev) => {
    const pendingOp = {
      op: 'type_shape_set',
      type: 'Actor',
      selection: { builtin: 'old' },
      base_revision: 1,
      clear_node_id: 'node-a',
      clear_base_revision: 1,
    };
    const pending = vi
      .spyOn(SessionSyncClient.prototype, 'getPendingOps')
      .mockReturnValue([pendingOp]);
    const fold = vi.spyOn(SessionSyncClient.prototype, 'foldOpIntoBaseline');
    const { container } = renderApp();
    act(() => useGraphStore.getState().updateVisualization([NODE_A], []));
    const buttons = container.querySelectorAll('.floating-toolbar-item');
    fireEvent.click(buttons[buttons.length - 1]);
    await waitFor(() => screen.getByRole('dialog', { name: 'Save view' }));
    const source = await waitFor(() => {
      const found = FakeEventSource.instances.find(
        (es) => es.url.includes('/api/sessions/') && es.url.includes('/stream')
      );
      expect(found).toBeTruthy();
      return found;
    });
    api.getSession.mockImplementationOnce(async (id) => ({
      id,
      state: {
        node_refs: ['node-a'],
        shape_overrides: { 'node-a': { builtin: 'later' } },
        type_shapes: { Actor: { builtin: 'later' } },
        shape_revisions: { 'node:node-a': nodeRev, 'type:Actor': typeRev },
      },
      resolved: { nodes: [NODE_A], edges: [] },
      roster: [],
    }));
    act(() =>
      source.onmessage({
        data: JSON.stringify({
          type: 'catch_up',
          seq: 5,
          ops: [{ op: 'nodes_hidden', node_ids: [] }],
          roster: [],
          claims: {},
        }),
      })
    );
    await waitFor(() =>
      expect(useGraphStore.getState().typeShapes.Actor).toEqual({ builtin: 'later' })
    );
    expect(useGraphStore.getState().shapeOverrides['node-a']).toEqual({ builtin: 'later' });
    expect(fold).not.toHaveBeenCalledWith(pendingOp);
    pending.mockRestore();
    fold.mockRestore();
  });

  // Review round 1 regression: a bare local selection (no offline edits at
  // all) re-queues a selection_claimed op on every reconnect
  // (_readvertiseSelection). applyRemoteOp has no case for it — replaying it
  // is a no-op — so it must not inflate the reported recovery count or claim
  // a recovery happened when nothing the user did was actually restored.
  it('does not report a recovery for a bare reconnect selection re-advertisement', async () => {
    const getPendingOpsSpy = vi
      .spyOn(SessionSyncClient.prototype, 'getPendingOps')
      .mockReturnValue([{ op: 'selection_claimed', element_ids: ['node-a'] }]);

    const { container } = renderApp();
    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });
    const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
    fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
    await waitFor(() => screen.getByRole('dialog', { name: 'Save view' }));

    const sessionSource = await waitFor(() => {
      const found = FakeEventSource.instances.find(
        (es) => es.url.includes('/api/sessions/') && es.url.includes('/stream')
      );
      expect(found).toBeTruthy();
      return found;
    });

    act(() => {
      sessionSource.onmessage({
        data: JSON.stringify({
          type: 'catch_up',
          seq: 5,
          ops: [{ op: 'nodes_hidden', node_ids: [] }],
          roster: [],
          claims: {},
        }),
      });
    });

    // Give the (fire-and-forget) resync a tick to complete.
    await waitFor(() => {
      expect(getPendingOpsSpy).toHaveBeenCalled();
    });
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByText(/Reconnected — restored/)).not.toBeInTheDocument();

    getPendingOpsSpy.mockRestore();
  });

  it('does not report a recovered count for a stale pending add already in the server snapshot', async () => {
    const pendingOp = { op: 'nodes_added', node_ids: ['node-a'] };
    const getPendingOpsSpy = vi
      .spyOn(SessionSyncClient.prototype, 'getPendingOps')
      .mockReturnValue([pendingOp]);

    const { container } = renderApp();
    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });
    const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
    fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
    await waitFor(() => screen.getByRole('dialog', { name: 'Save view' }));

    const sessionSource = await waitFor(() => {
      const found = FakeEventSource.instances.find(
        (es) => es.url.includes('/api/sessions/') && es.url.includes('/stream')
      );
      expect(found).toBeTruthy();
      return found;
    });

    api.getSession.mockImplementationOnce(async (id) => ({
      id,
      state: { node_refs: ['node-a'], positions: {}, annotations: [] },
      resolved: { nodes: [NODE_A], edges: [] },
      roster: [],
    }));

    act(() => {
      sessionSource.onmessage({
        data: JSON.stringify({
          type: 'catch_up',
          seq: 5,
          ops: [{ op: 'nodes_hidden', node_ids: [] }],
          roster: [],
          claims: {},
        }),
      });
    });

    await waitFor(() => {
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toContain('node-a');
    });
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByText(/Reconnected — restored/)).not.toBeInTheDocument();
    expect(api.getNodeDetails.mock.calls.map(([id]) => id)).not.toContain('node-a');

    getPendingOpsSpy.mockRestore();
  });

  it('marks set in the assistant turn that writes the session survive the reload joining it', async () => {
    // The turn arranged node-a and drew a note: the server holds both, at a
    // seq this not-yet-saved browser has never seen, so joining reloads.
    api.getSessionStreamUrl.mockImplementation(() => 'http://localhost/chat-turn/stream');
    FakeEventSource.snapshotSeqByUrl['http://localhost/chat-turn/stream'] = 4;
    api.getSession.mockImplementation(async (id) => ({
      id,
      seq: 4,
      state: {
        node_refs: ['node-a'],
        positions: { 'node-a': { x: 40, y: 80 } },
        annotations: [{ id: 'note-1', kind: 'note', type: 'note', x: 0, y: 0, text: 'Why' }],
      },
      resolved: { nodes: [NODE_A], edges: [] },
      roster: [],
    }));
    renderApp();
    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });

    // ChatPanel's order for such a turn: join the session, then apply mark_nodes.
    act(() => {
      window.dispatchEvent(new CustomEvent('chat-session-view-changed'));
      useGraphStore.getState().setNodeMarks([{ node_id: 'node-a', color: '#f00', label: 'Risk' }]);
    });

    await waitFor(() => {
      expect(useGraphStore.getState().nodes[0]?._savedPosition).toEqual({ x: 40, y: 80 });
    });
    const marks = { 'node-a': { color: '#f00', label: 'Risk' } };
    expect(useGraphStore.getState().nodeMarks).toEqual(marks);
    await waitFor(() => expect(canvasProps.nodeMarks).toEqual(marks));
  });

  it('switching session loads the target from the server, carrying its saved position', async () => {
    // Seed a previous session in the recents list so it shows in the drawer
    sessionStore.touchSession('5555-6666');

    renderApp();

    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });

    // Open the drawer and select the seeded session
    toggleDrawer();
    fireEvent.click(screen.getByText('5555-6666'));

    await waitFor(() => {
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b']);
    });

    // The target was loaded resolved from the server, carrying its saved position
    expect(api.getSession).toHaveBeenCalledWith('5555-6666', { resolve: true });
    expect(useGraphStore.getState().nodes[0]._savedPosition).toEqual({ x: 5, y: 6 });
  });

  // Review round 5 regression: resyncFromServer's replay loop awaits a
  // network call per recovered nodes_added op; the canvas store it writes to
  // is not scoped by session. If the user switches sessions while that await
  // is still pending, a later op in the *old* session's recovered batch must
  // not go on to land on the *new* session's now-loaded canvas.
  it('stops replaying recovered ops once the user switches sessions mid-replay', async () => {
    sessionStore.touchSession('5555-6666');

    // Two ops in the "offline" batch: the first stalls on its node fetch (so
    // the test can switch sessions while the loop is paused there), the
    // second must never apply once that switch has happened.
    const { op: stalling, release: releaseNodeA } = stallingRecoveredOp();
    const pendingOps = [stalling, { op: 'nodes_hidden', node_ids: ['ghost-node'] }];
    const getPendingOpsSpy = vi
      .spyOn(SessionSyncClient.prototype, 'getPendingOps')
      .mockReturnValue(pendingOps);

    const { container } = renderApp();
    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });
    const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
    fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
    await waitFor(() => screen.getByRole('dialog', { name: 'Save view' }));

    const sessionSource = await waitFor(() => {
      const found = FakeEventSource.instances.find(
        (es) => es.url.includes('/api/sessions/') && es.url.includes('/stream')
      );
      expect(found).toBeTruthy();
      return found;
    });

    act(() => {
      sessionSource.onmessage({
        data: JSON.stringify({
          type: 'catch_up',
          seq: 5,
          ops: [{ op: 'nodes_hidden', node_ids: [] }],
          roster: [],
          claims: {},
        }),
      });
    });

    // The replay loop is now paused inside applyRemoteOp's fetch for node-a.
    await waitFor(() =>
      expect(api.getNodeDetails.mock.calls.map(([id]) => id)).toContain('node-a')
    );

    // Switch to a different, already-known session while that fetch is
    // still pending.
    toggleDrawer();
    fireEvent.click(screen.getByText('5555-6666'));
    await waitFor(() => {
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b']);
    });

    // Now let the stalled fetch resolve — the loop must re-check the active
    // session before its next iteration and stop, so neither node-a (from
    // the old session's own recovered op) nor the hidden-node effect of the
    // batch's second op ever reaches session B's canvas.
    await act(async () => {
      releaseNodeA();
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b']);
    expect(useGraphStore.getState().hiddenNodeIds || []).not.toContain('ghost-node');

    getPendingOpsSpy.mockRestore();
  });

  // A resync for the session being left, still waiting on its reload, must
  // not swallow the first-snapshot resync of the session just switched to:
  // the old call bails at its switched-away check, so nothing else would
  // reload the new session and its canvas would stay on the stale load.
  it('a slow resync for the session being left does not block the new session first-snapshot resync', async () => {
    sessionStore.touchSession('5555-6666');
    FakeEventSource.snapshotSeqByUrl['http://localhost/api/sessions/5555-6666/stream'] = 7;
    const NODE_C = { id: 'node-c', type: 'Theme', name: 'Theme C' };

    let releaseOldReload;
    const oldReloadGate = new Promise((resolve) => {
      releaseOldReload = resolve;
    });
    let gateOtherSessions = false;
    let targetLoads = 0;
    const originalGetSession = api.getSession.getMockImplementation();
    api.getSession.mockImplementation(async (id, opts) => {
      if (id === '5555-6666') {
        targetLoads += 1;
        // The load is older (seq 3) than the stream's first snapshot (seq 7);
        // only the resync that snapshot triggers returns node-c.
        const nodes = targetLoads === 1 ? [NODE_B] : [NODE_B, NODE_C];
        return {
          id,
          seq: targetLoads === 1 ? 3 : 7,
          state: { positions: {}, hidden_node_ids: [], hidden_edge_ids: [], annotations: [] },
          resolved: { nodes, edges: [] },
          roster: [],
        };
      }
      if (gateOtherSessions) {
        await oldReloadGate;
        return { id, state: {}, resolved: { nodes: [NODE_A], edges: [] }, roster: [] };
      }
      return originalGetSession(id, opts);
    });

    try {
      const { container } = renderApp();
      act(() => {
        useGraphStore.getState().updateVisualization([NODE_A], []);
      });
      const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
      fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
      await waitFor(() => screen.getByRole('dialog', { name: 'Save view' }));

      const oldSource = await waitFor(() => {
        const found = FakeEventSource.instances.find(
          (es) => es.url.includes('/api/sessions/') && es.url.includes('/stream')
        );
        expect(found).toBeTruthy();
        return found;
      });
      const oldSessionId = oldSource.url.split('/api/sessions/')[1].split('/')[0];

      gateOtherSessions = true;
      act(() => {
        oldSource.onmessage({
          data: JSON.stringify({
            type: 'catch_up',
            seq: 5,
            ops: [{ op: 'nodes_hidden', node_ids: [] }],
            roster: [],
            claims: {},
          }),
        });
      });
      await waitFor(() =>
        expect(api.getSession).toHaveBeenCalledWith(oldSessionId, { resolve: true })
      );

      toggleDrawer();
      fireEvent.click(screen.getByText('5555-6666'));

      await waitFor(() => expect(targetLoads).toBe(2));
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b', 'node-c']);
      });

      // The old reload settling late must not clobber the new session's canvas.
      await act(async () => {
        releaseOldReload();
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b', 'node-c']);
    } finally {
      releaseOldReload();
      api.getSession.mockImplementation(originalGetSession);
    }
  });

  // Switching away and back builds a new sync client for the same session
  // id. Its first-snapshot resync must not be swallowed by the resync the
  // previous client for that id left in flight, and that older resync, when
  // it finally settles, must not overwrite the newer reload.
  it('a slow resync from an earlier visit does not block the resync on returning to the session', async () => {
    sessionStore.touchSession('5555-6666');
    sessionStore.touchSession('7777-8888');
    FakeEventSource.snapshotSeqByUrl['http://localhost/api/sessions/7777-8888/stream'] = 9;
    const NODE_C = { id: 'node-c', type: 'Theme', name: 'Theme C' };
    const emptyState = { positions: {}, hidden_node_ids: [], hidden_edge_ids: [], annotations: [] };

    let releaseFirstResync;
    const firstResyncGate = new Promise((resolve) => {
      releaseFirstResync = resolve;
    });
    let returningLoads = 0;
    const originalGetSession = api.getSession.getMockImplementation();
    api.getSession.mockImplementation(async (id, opts) => {
      // Only loads count; the continue panel's content check is none.
      if (id !== '7777-8888' || !opts?.resolve) return originalGetSession(id, opts);
      returningLoads += 1;
      const call = returningLoads;
      // 1: first load (seq 3, older than the stream's seq 9) — 2: the resync
      // that first snapshot triggers, held open — 3: the reload on returning
      // — 4: the returning client's own first-snapshot resync.
      if (call === 2) {
        await firstResyncGate;
        return { id, seq: 9, state: emptyState, resolved: { nodes: [NODE_A], edges: [] } };
      }
      const nodes = call === 4 ? [NODE_A, NODE_C] : [NODE_A];
      return { id, seq: call === 4 ? 9 : 3, state: emptyState, resolved: { nodes, edges: [] } };
    });

    try {
      renderApp();
      toggleDrawer();
      fireEvent.click(screen.getByText('7777-8888'));
      await waitFor(() => expect(returningLoads).toBe(2));

      toggleDrawer();
      fireEvent.click(screen.getByText('5555-6666'));
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b']);
      });

      toggleDrawer();
      fireEvent.click(screen.getByText('7777-8888'));
      await waitFor(() => expect(returningLoads).toBe(4));
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a', 'node-c']);
      });

      await act(async () => {
        releaseFirstResync();
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a', 'node-c']);
    } finally {
      releaseFirstResync();
      api.getSession.mockImplementation(originalGetSession);
    }
  });

  // Same away-and-back shape, but the reload on returning is already current
  // (seq 9), so the returning client's first snapshot starts no resync of its
  // own and nothing supersedes the first visit's call. Its session id matches
  // the returning client's, so only a client-identity check stops it from
  // applying its older payload over the return load.
  it('a slow resync from an earlier visit does not overwrite a current return load', async () => {
    sessionStore.touchSession('5555-6666');
    sessionStore.touchSession('7777-8888');
    FakeEventSource.snapshotSeqByUrl['http://localhost/api/sessions/7777-8888/stream'] = 9;
    const NODE_C = { id: 'node-c', type: 'Theme', name: 'Theme C' };
    const emptyState = { positions: {}, hidden_node_ids: [], hidden_edge_ids: [], annotations: [] };

    let releaseFirstResync;
    const firstResyncGate = new Promise((resolve) => {
      releaseFirstResync = resolve;
    });
    let returningLoads = 0;
    const originalGetSession = api.getSession.getMockImplementation();
    api.getSession.mockImplementation(async (id, opts) => {
      // Only loads count; the continue panel's content check is none.
      if (id !== '7777-8888' || !opts?.resolve) return originalGetSession(id, opts);
      returningLoads += 1;
      const call = returningLoads;
      // 1: first load (seq 3, older than the stream's seq 9) — 2: the resync
      // that first snapshot triggers, held open — 3: the reload on returning,
      // already at the stream's seq.
      if (call === 1) return { id, seq: 3, state: emptyState, resolved: { nodes: [], edges: [] } };
      if (call === 2) {
        await firstResyncGate;
        return { id, seq: 9, state: emptyState, resolved: { nodes: [NODE_A], edges: [] } };
      }
      return { id, seq: 9, state: emptyState, resolved: { nodes: [NODE_A, NODE_C], edges: [] } };
    });

    try {
      renderApp();
      toggleDrawer();
      fireEvent.click(screen.getByText('7777-8888'));
      await waitFor(() => expect(returningLoads).toBe(2));

      toggleDrawer();
      fireEvent.click(screen.getByText('5555-6666'));
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b']);
      });

      toggleDrawer();
      fireEvent.click(screen.getByText('7777-8888'));
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a', 'node-c']);
      });
      // Let the returning client's first snapshot land: it must not start a
      // resync (seq 9 is not above the load's), or this test proves nothing.
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(returningLoads).toBe(3);

      await act(async () => {
        releaseFirstResync();
        await Promise.resolve();
        await Promise.resolve();
      });
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a', 'node-c']);
    } finally {
      releaseFirstResync();
      api.getSession.mockImplementation(originalGetSession);
    }
  });

  // Materialise a session with a live stream and return the stream. Unlike
  // startResyncHeldOnGate it sends no catch_up, so no resync (and no resync
  // guard timer) runs; the fake's default snapshot still makes the client
  // ready.
  async function startSyncedSession() {
    const { container } = renderApp();
    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });
    const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
    fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
    await waitFor(() => screen.getByRole('dialog', { name: 'Save view' }));
    return waitFor(() => {
      const found = FakeEventSource.instances.find(
        (es) => es.url.includes('/api/sessions/') && es.url.includes('/stream')
      );
      expect(found).toBeTruthy();
      return found;
    });
  }

  // Materialise a session with a live stream, start a resync whose reload is
  // held on `gate`, and return the stream so a test can deliver ops while the
  // reload is in flight.
  async function startResyncHeldOnGate(gate, loadsById) {
    const source = await startSyncedSession();
    const sessionId = source.url.split('/api/sessions/')[1].split('/')[0];
    gate.active = true;
    act(() => {
      source.onmessage({
        data: JSON.stringify({
          type: 'catch_up',
          seq: 5,
          ops: [{ op: 'nodes_hidden', node_ids: [] }],
          roster: [],
          claims: {},
        }),
      });
    });
    await waitFor(() => expect(loadsById(sessionId)).toBe(1));
    return source;
  }

  // An op that streams in while the resync's reload is in flight is applied
  // to the canvas and advances the client's applied seq; a reload payload
  // older than that op must not be applied over it, or the op is lost for
  // good (the stream never resends it).
  it('an op streamed in during the resync reload survives: a payload behind the stream is refetched', async () => {
    let releaseReload;
    const reloadGate = new Promise((resolve) => {
      releaseReload = resolve;
    });
    const gate = { active: false };
    const loads = {};
    const originalGetSession = api.getSession.getMockImplementation();
    api.getSession.mockImplementation(async (id, opts) => {
      if (!gate.active) return originalGetSession(id, opts);
      loads[id] = (loads[id] || 0) + 1;
      if (loads[id] === 1) {
        await reloadGate;
        return { id, seq: 5, state: {}, resolved: { nodes: [NODE_A], edges: [] } };
      }
      return { id, seq: 6, state: {}, resolved: { nodes: [NODE_A, NODE_B], edges: [] } };
    });
    api.getNodeDetails.mockImplementation(async (id) =>
      id === 'node-b' ? { node: NODE_B, edges: [] } : { success: false }
    );

    try {
      const source = await startResyncHeldOnGate(gate, (id) => loads[id] || 0);
      act(() => {
        source.onmessage({
          data: JSON.stringify({
            type: 'op',
            seq: 6,
            client_id: 'someone-else',
            op: { op: 'nodes_added', node_ids: ['node-b'] },
          }),
        });
      });
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toContain('node-b');
      });

      await act(async () => {
        releaseReload();
      });
      await waitFor(() => expect(Object.values(loads)).toEqual([2]));
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a', 'node-b']);
    } finally {
      releaseReload();
      api.getSession.mockImplementation(originalGetSession);
    }
  });

  // The refetch is bounded: a stream that stays ahead of every payload must
  // not keep the resync fetching forever; it applies the last payload.
  it('a resync refetches a payload behind the stream at most three times in all', async () => {
    let releaseReload;
    const reloadGate = new Promise((resolve) => {
      releaseReload = resolve;
    });
    const gate = { active: false };
    const loads = {};
    const originalGetSession = api.getSession.getMockImplementation();
    api.getSession.mockImplementation(async (id, opts) => {
      if (!gate.active) return originalGetSession(id, opts);
      loads[id] = (loads[id] || 0) + 1;
      if (loads[id] === 1) await reloadGate;
      const nodes = loads[id] >= 3 ? [NODE_B] : [NODE_A];
      return { id, seq: 5, state: {}, resolved: { nodes, edges: [] } };
    });

    try {
      const source = await startResyncHeldOnGate(gate, (id) => loads[id] || 0);
      act(() => {
        source.onmessage({
          data: JSON.stringify({
            type: 'op',
            seq: 6,
            client_id: 'someone-else',
            op: { op: 'nodes_hidden', node_ids: [] },
          }),
        });
      });

      await act(async () => {
        releaseReload();
      });
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b']);
      });
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(Object.values(loads)).toEqual([3]);
    } finally {
      releaseReload();
      api.getSession.mockImplementation(originalGetSession);
    }
  });

  // During a switch the new client's stream can deliver before App re-renders,
  // while its handlers still name the session being left: a second snapshot
  // on the new client then asks to resync the old id. That call must neither
  // load the old session onto the new canvas nor hold the in-flight marker
  // that the new session's own later resync needs.
  it('a resync naming the session being left neither loads it nor blocks the new session', async () => {
    sessionStore.touchSession('5555-6666');
    FakeEventSource.microtaskMessagesByUrl['http://localhost/api/sessions/5555-6666/stream'] = [
      { type: 'snapshot', seq: 0, session: { state: {} } },
      { type: 'snapshot', seq: 0, session: { state: {} } },
    ];
    const originalGetSession = api.getSession.getMockImplementation();
    let holdOthers = false;
    api.getSession.mockImplementation(async (id, opts) => {
      if (holdOthers && id !== '5555-6666') await new Promise(() => {});
      return originalGetSession(id, opts);
    });

    try {
      renderApp();
      const callsBeforeSwitch = api.getSession.mock.calls.length;
      holdOthers = true;
      toggleDrawer();
      fireEvent.click(screen.getByText('5555-6666'));
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b']);
      });
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      const idsSinceSwitch = () =>
        api.getSession.mock.calls.slice(callsBeforeSwitch).map(([id]) => id);
      expect(idsSinceSwitch()).toEqual(['5555-6666']);
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b']);

      const source = FakeEventSource.instances.find((es) =>
        es.url.includes('/api/sessions/5555-6666/stream')
      );
      act(() => {
        source.onmessage({
          data: JSON.stringify({
            type: 'catch_up',
            seq: 5,
            ops: [{ op: 'nodes_hidden', node_ids: [] }],
            roster: [],
            claims: {},
          }),
        });
      });
      await waitFor(() => expect(idsSinceSwitch()).toEqual(['5555-6666', '5555-6666']));
    } finally {
      api.getSession.mockImplementation(originalGetSession);
    }
  });

  // Switching away and back to the same id while a recovered op's node fetch
  // is pending must stop the replay: the returning client is a new one, and
  // the paused call's remaining ops belong to the client it started for.
  it('stops replaying recovered ops after switching away and back to the same session', async () => {
    sessionStore.touchSession('5555-6666');
    sessionStore.touchSession('7777-8888');
    const { op: stalling, release: releaseNodeA } = stallingRecoveredOp();
    const pendingOps = [stalling, { op: 'nodes_hidden', node_ids: ['ghost-node'] }];
    const getPendingOpsSpy = vi
      .spyOn(SessionSyncClient.prototype, 'getPendingOps')
      .mockReturnValue(pendingOps);

    try {
      renderApp();
      toggleDrawer();
      fireEvent.click(screen.getByText('7777-8888'));
      const source = await waitFor(() => {
        const found = FakeEventSource.instances.find((es) =>
          es.url.includes('/api/sessions/7777-8888/stream')
        );
        expect(found).toBeTruthy();
        return found;
      });
      act(() => {
        source.onmessage({
          data: JSON.stringify({
            type: 'catch_up',
            seq: 5,
            ops: [{ op: 'nodes_hidden', node_ids: [] }],
            roster: [],
            claims: {},
          }),
        });
      });
      await waitFor(() =>
        expect(api.getNodeDetails.mock.calls.map(([id]) => id)).toContain('node-a')
      );

      toggleDrawer();
      fireEvent.click(screen.getByText('5555-6666'));
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b']);
      });
      toggleDrawer();
      fireEvent.click(screen.getByText('7777-8888'));
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a', 'node-b']);
      });
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });

      await act(async () => {
        releaseNodeA();
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(useGraphStore.getState().hiddenNodeIds || []).not.toContain('ghost-node');
    } finally {
      releaseNodeA();
      getPendingOpsSpy.mockRestore();
    }
  });

  // The switched-away check runs after every fetch, not only the first: a
  // switch while the refetch of a payload behind the stream is pending must
  // keep that payload off the new session's canvas.
  it('a refetch that settles after a session switch does not load onto the new session', async () => {
    sessionStore.touchSession('5555-6666');
    let releaseReload;
    const reloadGate = new Promise((resolve) => {
      releaseReload = resolve;
    });
    let releaseRefetch;
    const refetchGate = new Promise((resolve) => {
      releaseRefetch = resolve;
    });
    const gate = { active: false };
    const loads = {};
    const originalGetSession = api.getSession.getMockImplementation();
    api.getSession.mockImplementation(async (id, opts) => {
      if (!gate.active || id === '5555-6666') return originalGetSession(id, opts);
      loads[id] = (loads[id] || 0) + 1;
      if (loads[id] === 1) {
        await reloadGate;
        return { id, seq: 5, state: {}, resolved: { nodes: [NODE_A], edges: [] } };
      }
      await refetchGate;
      return { id, seq: 6, state: {}, resolved: { nodes: [NODE_A], edges: [] } };
    });

    try {
      const source = await startResyncHeldOnGate(gate, (id) => loads[id] || 0);
      act(() => {
        source.onmessage({
          data: JSON.stringify({
            type: 'op',
            seq: 6,
            client_id: 'someone-else',
            op: { op: 'nodes_hidden', node_ids: [] },
          }),
        });
      });
      await act(async () => {
        releaseReload();
      });
      await waitFor(() => expect(Object.values(loads)).toEqual([2]));

      toggleDrawer();
      fireEvent.click(screen.getByText('5555-6666'));
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b']);
      });

      await act(async () => {
        releaseRefetch();
        await Promise.resolve();
        await Promise.resolve();
      });
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b']);
    } finally {
      releaseReload();
      releaseRefetch();
      api.getSession.mockImplementation(originalGetSession);
    }
  });

  // The client's seq also advances on this client's own POST responses (the
  // server's global seq after the batch landed), which says nothing about
  // what the canvas has applied from the stream. A payload that is current
  // with appliedSeq must be applied, not refetched, however far seq ran ahead.
  it('a resync payload current with the applied stream is not refetched after an own POST', async () => {
    let releaseReload;
    const reloadGate = new Promise((resolve) => {
      releaseReload = resolve;
    });
    const gate = { active: false };
    const loads = {};
    const originalGetSession = api.getSession.getMockImplementation();
    api.getSession.mockImplementation(async (id, opts) => {
      if (!gate.active) return originalGetSession(id, opts);
      loads[id] = (loads[id] || 0) + 1;
      if (loads[id] === 1) await reloadGate;
      const nodes = loads[id] === 1 ? [NODE_B] : [NODE_A];
      return { id, seq: 5, state: {}, resolved: { nodes, edges: [] } };
    });
    const originalFetch = global.fetch.getMockImplementation();
    global.fetch.mockImplementation(async () => ({
      ok: true,
      status: 200,
      json: async () => ({ applied: [], seq: 50 }),
    }));
    const clients = [];
    const originalConnect = SessionSyncClient.prototype.connect;
    const connectSpy = vi
      .spyOn(SessionSyncClient.prototype, 'connect')
      .mockImplementation(function connect(...args) {
        clients.push(this);
        return originalConnect.apply(this, args);
      });

    try {
      const source = await startResyncHeldOnGate(gate, (id) => loads[id] || 0);
      const client = clients.find((c) => source.url.includes(`/api/sessions/${c.sessionId}/`));
      await act(async () => {
        client.sendOps([{ op: 'nodes_hidden', node_ids: [] }]);
        await client.flush();
      });
      expect(client.seq).toBe(50);
      expect(client.appliedSeq).toBe(5);

      await act(async () => {
        releaseReload();
      });
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toContain('node-b');
      });
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(Object.values(loads)).toEqual([1]);
    } finally {
      releaseReload();
      connectSpy.mockRestore();
      global.fetch.mockImplementation(originalFetch);
      api.getSession.mockImplementation(originalGetSession);
    }
  });

  // Holds back App's resync guard timers so a test can fire them by hand
  // instead of waiting out the real delay. The sync client's ops POST timers
  // share the guard's length, so length alone cannot tell them apart; a guard
  // timer is the one of that length whose setTimeout call is made by App.jsx
  // itself, and anything else runs on the real clock. A cleared timer is
  // dropped here too, so only the guard timers still scheduled are ever fired.
  function holdRequestTimeouts() {
    const held = new Map();
    let nextId = 0;
    const realSetTimeout = globalThis.setTimeout;
    const realClearTimeout = globalThis.clearTimeout;
    // Only the direct caller counts: App.jsx also reaches the ops POST timer
    // through synchronous calls into the sync client, with App.jsx further
    // down the same stack.
    const scheduledFromApp = () => {
      const limit = Error.stackTraceLimit;
      Error.stackTraceLimit = 50;
      const stack = new Error().stack || '';
      Error.stackTraceLimit = limit;
      const caller = stack
        .split('\n')
        .slice(1)
        .find((frame) => !/node_modules|sessionFlow\.test\.jsx/.test(frame));
      return /[\\/]src[\\/]App\.jsx/.test(caller || '');
    };
    const setSpy = vi.spyOn(globalThis, 'setTimeout').mockImplementation((cb, ms, ...args) => {
      if (ms === DEFAULT_REQUEST_TIMEOUT_MS && scheduledFromApp()) {
        nextId -= 1;
        held.set(nextId, cb);
        return nextId;
      }
      return realSetTimeout(cb, ms, ...args);
    });
    const clearSpy = vi.spyOn(globalThis, 'clearTimeout').mockImplementation((id) => {
      if (held.has(id)) held.delete(id);
      else realClearTimeout(id);
    });
    const fire = (ids) =>
      ids.forEach((id) => {
        const cb = held.get(id);
        held.delete(id);
        cb?.();
      });
    return {
      pending: () => [...held.keys()],
      fire,
      fireAll: () => fire([...held.keys()]),
      restore: () => {
        setSpy.mockRestore();
        clearSpy.mockRestore();
      },
    };
  }

  // A session switch flushes the old client's queue through a call chain
  // that starts in App.jsx, so its ops POST timer has App.jsx on the stack
  // below the sync client. The harness must still leave that timer on the
  // real clock: firing it by hand would abort the POST, not the guard.
  it('holdRequestTimeouts leaves an ops POST timer scheduled under App.jsx unheld', async () => {
    sessionStore.touchSession('5555-6666');
    const clients = [];
    const originalConnect = SessionSyncClient.prototype.connect;
    const connectSpy = vi
      .spyOn(SessionSyncClient.prototype, 'connect')
      .mockImplementation(function connect(...args) {
        clients.push(this);
        return originalConnect.apply(this, args);
      });
    const op = { op: 'nodes_hidden', node_ids: ['held-probe'] };
    let timeouts = null;
    let probeStack = null;
    // Kept in flight: a settled POST clears its own timer, which would empty
    // pending() whether or not the harness had wrongly held it.
    const originalFetch = global.fetch.getMockImplementation();
    global.fetch.mockImplementation((url, opts) => {
      if (!opts?.body?.includes('held-probe')) return originalFetch(url, opts);
      const limit = Error.stackTraceLimit;
      Error.stackTraceLimit = 50;
      probeStack = new Error().stack || '';
      Error.stackTraceLimit = limit;
      return new Promise(() => {});
    });

    try {
      const source = await startSyncedSession();
      const client = clients.find((c) => source.url.includes(`/api/sessions/${c.sessionId}/`));
      timeouts = holdRequestTimeouts();
      act(() => client.sendOps([op]));
      toggleDrawer();
      fireEvent.click(screen.getByText('5555-6666'));

      await waitFor(() => expect(opsFrom(global.fetch)).toContainEqual(op));
      // The POST, and the timer _postOps arms in the same synchronous call,
      // must come from the switch: from the debounced flush instead, App.jsx
      // would be off the stack and this test would prove nothing.
      expect(probeStack).toMatch(/[\\/]src[\\/]App\.jsx/);
      expect(timeouts.pending()).toEqual([]);
    } finally {
      timeouts?.restore();
      connectSpy.mockRestore();
      global.fetch.mockImplementation(originalFetch);
    }
  });

  const catchUpMessage = () => ({
    data: JSON.stringify({
      type: 'catch_up',
      seq: 5,
      ops: [{ op: 'nodes_hidden', node_ids: [] }],
      roster: [],
      claims: {},
    }),
  });

  // A reload that never settles must not disable reconnect recovery: once
  // the guard timer fires, the next resync runs. The hung call, settling
  // later, must neither apply its outdated payload nor release the marker
  // the newer call now holds.
  it('a hung resync self-heals on its guard timer and cannot disturb the resync after it', async () => {
    const NODE_C = { id: 'node-c', type: 'Theme', name: 'Theme C' };
    const timeouts = holdRequestTimeouts();
    let releaseHung;
    const hungGate = new Promise((resolve) => {
      releaseHung = resolve;
    });
    let releaseNext;
    const nextGate = new Promise((resolve) => {
      releaseNext = resolve;
    });
    const gate = { active: false };
    const loads = {};
    const originalGetSession = api.getSession.getMockImplementation();
    api.getSession.mockImplementation(async (id, opts) => {
      if (!gate.active) return originalGetSession(id, opts);
      loads[id] = (loads[id] || 0) + 1;
      if (loads[id] === 1) {
        await hungGate;
        return { id, seq: 5, state: {}, resolved: { nodes: [NODE_C], edges: [] } };
      }
      await nextGate;
      return { id, seq: 5, state: {}, resolved: { nodes: [NODE_A, NODE_B], edges: [] } };
    });
    const settle = () =>
      act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });

    try {
      const source = await startResyncHeldOnGate(gate, (id) => loads[id] || 0);
      const totalLoads = () => Object.values(loads).reduce((a, b) => a + b, 0);

      act(() => source.onmessage(catchUpMessage()));
      await settle();
      expect(totalLoads()).toBe(1); // still guarded while the first call hangs

      act(() => timeouts.fireAll());
      act(() => source.onmessage(catchUpMessage()));
      await waitFor(() => expect(totalLoads()).toBe(2));

      await act(async () => {
        releaseHung();
      });
      await settle();
      expect(useGraphStore.getState().nodes.map((n) => n.id)).not.toContain('node-c');

      act(() => source.onmessage(catchUpMessage()));
      await settle();
      expect(totalLoads()).toBe(2); // the newer call still owns the marker

      await act(async () => {
        releaseNext();
      });
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a', 'node-b']);
      });
    } finally {
      releaseHung();
      releaseNext();
      timeouts.restore();
      api.getSession.mockImplementation(originalGetSession);
    }
  });

  // The token check runs after every fetch, not only the first: a call
  // refetching a payload behind the stream can outlive its guard timer, and
  // a newer resync on the same client then owns the reload. The older call's
  // refetch settling afterwards must not apply over it.
  it('a refetch settling after its guard timer fired does not overwrite the newer resync', async () => {
    const NODE_C = { id: 'node-c', type: 'Theme', name: 'Theme C' };
    const timeouts = holdRequestTimeouts();
    let releaseReload;
    const reloadGate = new Promise((resolve) => {
      releaseReload = resolve;
    });
    let releaseRefetch;
    const refetchGate = new Promise((resolve) => {
      releaseRefetch = resolve;
    });
    const gate = { active: false };
    const loads = {};
    const originalGetSession = api.getSession.getMockImplementation();
    api.getSession.mockImplementation(async (id, opts) => {
      if (!gate.active) return originalGetSession(id, opts);
      loads[id] = (loads[id] || 0) + 1;
      if (loads[id] === 1) {
        await reloadGate;
        return { id, seq: 5, state: {}, resolved: { nodes: [NODE_A], edges: [] } };
      }
      if (loads[id] === 2) {
        await refetchGate;
        return { id, seq: 6, state: {}, resolved: { nodes: [NODE_C], edges: [] } };
      }
      return { id, seq: 6, state: {}, resolved: { nodes: [NODE_A, NODE_B], edges: [] } };
    });

    try {
      const source = await startResyncHeldOnGate(gate, (id) => loads[id] || 0);
      const totalLoads = () => Object.values(loads).reduce((a, b) => a + b, 0);
      act(() => {
        source.onmessage({
          data: JSON.stringify({
            type: 'op',
            seq: 6,
            client_id: 'someone-else',
            op: { op: 'nodes_hidden', node_ids: [] },
          }),
        });
      });
      await act(async () => {
        releaseReload();
      });
      await waitFor(() => expect(totalLoads()).toBe(2));

      expect(timeouts.pending()).toHaveLength(1); // the refetching call's guard timer
      act(() => timeouts.fireAll());
      act(() => source.onmessage(catchUpMessage()));
      await waitFor(() => expect(totalLoads()).toBe(3));
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a', 'node-b']);
      });

      await act(async () => {
        releaseRefetch();
        await Promise.resolve();
        await Promise.resolve();
      });
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a', 'node-b']);
    } finally {
      releaseReload();
      releaseRefetch();
      timeouts.restore();
      api.getSession.mockImplementation(originalGetSession);
    }
  });

  // A resync superseded by the returning client's own resync no longer owns
  // the in-flight marker: neither its guard timer firing nor its reload
  // settling may release the marker the newer call holds.
  it('a superseded resync leaves the newer resync its in-flight marker', async () => {
    sessionStore.touchSession('5555-6666');
    sessionStore.touchSession('7777-8888');
    FakeEventSource.snapshotSeqByUrl['http://localhost/api/sessions/7777-8888/stream'] = 9;
    const NODE_C = { id: 'node-c', type: 'Theme', name: 'Theme C' };
    const emptyState = { positions: {}, hidden_node_ids: [], hidden_edge_ids: [], annotations: [] };
    const timeouts = holdRequestTimeouts();

    let releaseFirstResync;
    const firstResyncGate = new Promise((resolve) => {
      releaseFirstResync = resolve;
    });
    let releaseReturnResync;
    const returnResyncGate = new Promise((resolve) => {
      releaseReturnResync = resolve;
    });
    let returningLoads = 0;
    const originalGetSession = api.getSession.getMockImplementation();
    api.getSession.mockImplementation(async (id, opts) => {
      // Only loads count; the continue panel's content check is none.
      if (id !== '7777-8888' || !opts?.resolve) return originalGetSession(id, opts);
      returningLoads += 1;
      const call = returningLoads;
      // 1: first load (seq 3) — 2: its first-snapshot resync, held — 3: the
      // reload on returning (seq 3) — 4: the returning client's resync, held.
      if (call === 2) {
        await firstResyncGate;
        return { id, seq: 9, state: emptyState, resolved: { nodes: [NODE_A], edges: [] } };
      }
      if (call === 4) {
        await returnResyncGate;
        return { id, seq: 9, state: emptyState, resolved: { nodes: [NODE_A, NODE_C], edges: [] } };
      }
      return { id, seq: call > 4 ? 9 : 3, state: emptyState, resolved: { nodes: [], edges: [] } };
    });

    try {
      renderApp();
      toggleDrawer();
      fireEvent.click(screen.getByText('7777-8888'));
      await waitFor(() => expect(returningLoads).toBe(2));
      const firstVisitTimeouts = timeouts.pending();
      expect(firstVisitTimeouts).toHaveLength(1); // the held resync's guard timer

      toggleDrawer();
      fireEvent.click(screen.getByText('5555-6666'));
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b']);
      });
      toggleDrawer();
      fireEvent.click(screen.getByText('7777-8888'));
      await waitFor(() => expect(returningLoads).toBe(4));

      act(() => timeouts.fire(firstVisitTimeouts));
      await act(async () => {
        releaseFirstResync();
        await Promise.resolve();
        await Promise.resolve();
      });

      const returningSource = FakeEventSource.instances
        .filter((es) => es.url.includes('/api/sessions/7777-8888/stream'))
        .at(-1);
      act(() => returningSource.onmessage(catchUpMessage()));
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(returningLoads).toBe(4);

      await act(async () => {
        releaseReturnResync();
      });
      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a', 'node-c']);
      });
    } finally {
      releaseFirstResync();
      releaseReturnResync();
      timeouts.restore();
      api.getSession.mockImplementation(originalGetSession);
    }
  });

  // Same client, superseded mid-replay: the guard timer fired while a slow
  // recovered op's node fetch was pending, and a newer resync has run since.
  // The paused call must stop at its next op instead of applying the rest of
  // its now-stale batch over what the newer resync established.
  it('a resync superseded mid-replay on the same client stops replaying', async () => {
    const timeouts = holdRequestTimeouts();
    let recovering = true;
    const { op: stalling, release: releaseNodeA } = stallingRecoveredOp();
    const pendingOps = [stalling, { op: 'nodes_hidden', node_ids: ['ghost-node'] }];
    const getPendingOpsSpy = vi
      .spyOn(SessionSyncClient.prototype, 'getPendingOps')
      .mockImplementation(() => (recovering ? pendingOps : []));

    try {
      const { container } = renderApp();
      act(() => {
        useGraphStore.getState().updateVisualization([NODE_A], []);
      });
      const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
      fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
      await waitFor(() => screen.getByRole('dialog', { name: 'Save view' }));
      const source = await waitFor(() => {
        const found = FakeEventSource.instances.find(
          (es) => es.url.includes('/api/sessions/') && es.url.includes('/stream')
        );
        expect(found).toBeTruthy();
        return found;
      });
      const sessionId = source.url.split('/api/sessions/')[1].split('/')[0];
      const loads = () => api.getSession.mock.calls.filter(([id]) => id === sessionId).length;
      const loadsBefore = loads();

      act(() => source.onmessage(catchUpMessage()));
      await waitFor(() =>
        expect(api.getNodeDetails.mock.calls.map(([id]) => id)).toContain('node-a')
      );

      recovering = false;
      act(() => timeouts.fireAll());
      act(() => source.onmessage(catchUpMessage()));
      await waitFor(() => expect(loads()).toBe(loadsBefore + 2));
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });

      await act(async () => {
        releaseNodeA();
        await Promise.resolve();
        await Promise.resolve();
      });
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(useGraphStore.getState().hiddenNodeIds || []).not.toContain('ghost-node');
    } finally {
      releaseNodeA();
      timeouts.restore();
      getPendingOpsSpy.mockRestore();
    }
  });

  it('drawer name-refresh does not overwrite a locally kept name with a null server name (R7)', async () => {
    // A session renamed locally before the server ever materialised it (or
    // simply one the server hasn't got a name for) must keep its local name
    // when the drawer's periodic refresh sees `name: null` from the server.
    sessionStore.touchSession('5555-6666');
    sessionStore.renameSession('5555-6666', 'My local name');
    api.listServerSessions.mockResolvedValueOnce({
      sessions: [{ id: '5555-6666', name: null }],
    });

    renderApp();
    toggleDrawer();

    await waitFor(() => {
      expect(api.listServerSessions).toHaveBeenCalled();
    });

    expect(screen.getByText('My local name')).toBeInTheDocument();
    expect(sessionStore.listSessions().find((s) => s.id === '5555-6666').name).toBe(
      'My local name'
    );
  });

  it('learns that a session it never read from the server is staged once the stream connects', async () => {
    // Someone else switched this browser-only session to staged; the switch
    // op is not replayed to a first connect, so the mode is read then.
    api.getUiCapabilities.mockImplementation(async () => ({
      llm_available: false,
      staged_sessions: true,
    }));
    api.getSession.mockImplementation(async (id) => ({
      id,
      write_mode: 'staged',
      state: {},
      resolved: { nodes: [], edges: [] },
      roster: [],
    }));
    const { container } = renderApp();
    await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });
    const toolbarButtons = container.querySelectorAll('.floating-toolbar-item');
    fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
    await waitFor(() => expect(api.setSessionOnServer).toHaveBeenCalled());
    const [sessionId] = api.setSessionOnServer.mock.calls.at(-1);
    await waitFor(() => expect(api.setSessionStaged).toHaveBeenCalledWith(sessionId, true));
  });

  it.each([
    ['in a staged session of its own', { staged_sessions: true }, true],
    ['in the current session where nothing can stage', { staged_sessions: false }, true],
    ['nowhere when the staged session cannot be created', { staged_sessions: true }, false],
  ])('hands content warnings to the assistant %s', async (_, capabilities, created) => {
    api.getUiCapabilities.mockImplementation(async () => ({
      llm_available: true,
      ...capabilities,
    }));
    if (!created) api.createSession.mockRejectedValue(new Error('refused'));
    renderApp();
    await waitFor(() =>
      expect(api.setStagingAvailable).toHaveBeenCalledWith(capabilities.staged_sessions)
    );
    const askForFixes = async () => {
      toggleDrawer();
      fireEvent.click(await screen.findByText('Settings'));
      fireEvent.click(await screen.findByText(en.settings.metamodel_explorer));
      fireEvent.click(await screen.findByRole('tab', { name: en.metamodel.view_warnings }));
      fireEvent.click(await screen.findByRole('checkbox', { name: /Bare/ }));
      fireEvent.click(screen.getByRole('button', { name: /Get suggested fixes/ }));
      await waitFor(() =>
        expect(screen.queryByRole('dialog', { name: en.metamodel.title })).toBeNull()
      );
    };
    await askForFixes();
    expect(api.createSession.mock.calls).toEqual(
      capabilities.staged_sessions ? [[null, { writeMode: 'staged' }]] : []
    );
    if (!created) {
      await screen.findByText(/refused|Could not/);
      expect(api.sendChatMessage).not.toHaveBeenCalled();
      return;
    }

    await waitFor(() => expect(api.sendChatMessage).toHaveBeenCalledTimes(1));
    if (capabilities.staged_sessions) {
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('9999-0001');
      expect(api.setActiveSessionForRequests.mock.invocationCallOrder.at(-1)).toBeLessThan(
        api.sendChatMessage.mock.invocationCallOrder[0]
      );
    }
    const [messages, , options] = api.sendChatMessage.mock.calls[0];
    expect(options.suggestFixes).toBe(true);
    expect(messages.at(-1).content).toContain('"node_ids":["bare"]');
    expect(messages.at(-1).content).not.toContain('Bare');

    // Now in the staged session: the next request stays in it.
    const before = api.createSession.mock.calls.length;
    await askForFixes();
    await waitFor(() => expect(api.sendChatMessage).toHaveBeenCalledTimes(2));
    expect(api.createSession).toHaveBeenCalledTimes(before);
  });

  it('replaces a session the delete answer says was staged with a staged one', async () => {
    // Switched to staged after the delete dialog opened; the switch notice
    // has not reached this tab, only the delete answer says so.
    api.getUiCapabilities.mockImplementation(async () => ({
      llm_available: false,
      staged_sessions: true,
    }));
    api.deleteServerSession.mockImplementation(async (id) => ({
      deleted: true,
      id,
      write_mode: 'staged',
    }));
    sessionStore.touchSession('7777-8888');
    renderApp();
    await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
    toggleDrawer();
    fireEvent.click(screen.getByText('7777-8888'));
    await waitFor(() =>
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('7777-8888')
    );
    // The drawer stays open after picking a session.
    const rows = await screen.findAllByText('7777-8888');
    let row = rows.find((el) => el.closest('.session-drawer'));
    while (!row.querySelector('[aria-label="Session actions"]')) row = row.parentElement;
    fireEvent.click(row.querySelector('[aria-label="Session actions"]'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Delete session' }));
    fireEvent.click(await screen.findByRole('button', { name: en.sessions.delete_confirm }));
    await waitFor(() =>
      expect(api.createSession).toHaveBeenCalledWith(null, { writeMode: 'staged' })
    );
  });

  it('leaves a staged session once when the user opens it while deleting it', async () => {
    // The delete's own notice reaches the tab after it switched to the
    // session: it is still this tab's delete, not someone else's.
    api.getUiCapabilities.mockImplementation(async () => ({
      llm_available: false,
      staged_sessions: true,
    }));
    api.getSession.mockImplementation(async (id) => ({
      id,
      write_mode: 'staged',
      state: {},
      resolved: { nodes: [], edges: [] },
      roster: [],
    }));
    let answerDelete;
    api.deleteServerSession.mockImplementation(
      (id) => new Promise((resolve) => (answerDelete = () => resolve({ deleted: true, id })))
    );
    sessionStore.touchSession('7777-8888');
    renderApp();
    await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
    toggleDrawer();
    const rows = await screen.findAllByText('7777-8888');
    let row = rows.find((el) => el.closest('.session-drawer'));
    while (!row.querySelector('[aria-label="Session actions"]')) row = row.parentElement;
    fireEvent.click(row.querySelector('[aria-label="Session actions"]'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Delete session' }));
    fireEvent.click(await screen.findByRole('button', { name: en.sessions.delete_confirm }));
    await waitFor(() => expect(api.deleteServerSession).toHaveBeenCalled());
    fireEvent.click(screen.getAllByText('7777-8888').find((el) => el.closest('.session-drawer')));
    await waitFor(() =>
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('7777-8888')
    );
    await waitFor(() =>
      expect(
        FakeEventSource.instances.some((es) => es.url.includes('/sessions/7777-8888/stream'))
      ).toBe(true)
    );
    const stream = FakeEventSource.instances.find((es) =>
      es.url.includes('/sessions/7777-8888/stream')
    );
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    // The replacement is still being created when the delete answers.
    const created = [];
    api.createSession.mockImplementation(
      () =>
        new Promise((resolve) =>
          created.push(() => resolve({ id: `9999-000${created.length}`, write_mode: 'staged' }))
        )
    );
    await act(async () => {
      stream.onmessage?.({
        data: JSON.stringify({
          type: 'session_deleted',
          deleted_by: 'client-test',
          write_mode: 'staged',
        }),
      });
    });
    await act(async () => answerDelete());
    await waitFor(() => expect(api.createSession).toHaveBeenCalled());
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(api.createSession).toHaveBeenCalledTimes(1);
    await act(async () => created.forEach((resolve) => resolve()));
  });

  describe('the starting session', () => {
    const stagesByDefault = () =>
      api.getUiCapabilities.mockImplementation(async () => ({
        llm_available: false,
        staged_sessions: true,
        session_write_mode_default: 'staged',
      }));

    // App reads the link's parameters once, at import: each URL gets a fresh
    // App, and the fresh mocks that come with it.
    async function renderFreshAppAt(search) {
      window.history.replaceState(null, '', `/${search}`);
      vi.resetModules();
      const [{ default: FreshApp }, { I18nProvider: FreshI18nProvider }] = await Promise.all([
        import('../src/App'),
        import('../src/i18n'),
      ]);
      const freshApi = apiMocks.latest;
      freshApi.getUiCapabilities.mockImplementation(async () => ({
        llm_available: false,
        staged_sessions: true,
        session_write_mode_default: 'staged',
      }));
      render(
        <FreshI18nProvider>
          <FreshApp />
        </FreshI18nProvider>
      );
      return freshApi;
    }

    describe('a link that fills the canvas or a kiosk', () => {
      afterEach(() => window.history.replaceState(null, '', '/'));

      it.each(['?view=Overview', '?node=n1', '?akc=kiosk'])(
        'starts %s in the session it opened with, even where staging is the default',
        async (search) => {
          const freshApi = await renderFreshAppAt(search);
          const [startId] = freshApi.setActiveSessionForRequests.mock.calls[0];
          await waitFor(() => expect(freshApi.setSessionModeDirect).toHaveBeenCalledWith(startId));
          expect(freshApi.createSession).not.toHaveBeenCalled();
        }
      );

      it('opens ?collect= as the kiosk alone, with no session to create', async () => {
        const freshApi = await renderFreshAppAt('?collect=survey');
        await act(async () => {
          await new Promise((resolve) => setTimeout(resolve, 10));
        });
        expect(freshApi.setActiveSessionForRequests).not.toHaveBeenCalled();
        expect(freshApi.createSession).not.toHaveBeenCalled();
      });

      it('without one, the same harness starts in a created staged session', async () => {
        const freshApi = await renderFreshAppAt('?other=1');
        await waitFor(() => expect(freshApi.createSession).toHaveBeenCalledWith(null));
      });
    });

    it('holds writes from the starting id until the capabilities are known', async () => {
      renderApp();
      const [startId] = api.setActiveSessionForRequests.mock.calls[0];
      expect(api.setSessionModeUnknown).toHaveBeenCalledWith(startId);
      // A direct default settles it as direct, without a server session.
      await waitFor(() => expect(api.setSessionModeDirect).toHaveBeenCalledWith(startId));
      expect(api.createSession).not.toHaveBeenCalled();
    });

    it('shows no mode bar, so no Retry, until the start is settled', async () => {
      let answerCapabilities;
      api.getUiCapabilities.mockImplementation(
        () =>
          new Promise(
            (resolve) =>
              (answerCapabilities = () =>
                resolve({
                  llm_available: false,
                  staged_sessions: true,
                  session_write_mode_default: 'staged',
                }))
          )
      );
      api.createSession.mockRejectedValue(Object.assign(new Error('no'), { status: 403 }));
      renderApp();
      const [startId] = api.setActiveSessionForRequests.mock.calls[0];
      await waitFor(() => expect(answerCapabilities).toBeTruthy());
      expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
      expect(screen.queryByTestId('write-mode-unknown')).toBeNull();
      expect(screen.queryByTestId('write-mode-direct')).toBeNull();
      expect(screen.queryByTestId('write-mode-staged')).toBeNull();
      expect(
        screen.queryByText(
          'Loading how this session writes — edits are paused until it has loaded.'
        )
      ).toBeNull();
      await act(async () => answerCapabilities());
      await waitFor(() => expect(api.setSessionModeDirect).toHaveBeenCalledWith(startId));
      expect(await screen.findByTestId('write-mode-direct')).toBeTruthy();
    });

    it('starts in a server-created session where the installation stages by default', async () => {
      stagesByDefault();
      api.createSession.mockImplementation(async () => ({
        id: '9999-0001',
        write_mode: 'staged',
      }));
      renderApp();
      await waitFor(() =>
        expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('9999-0001')
      );
      // No write mode in the request: the installation's default, past the hook.
      expect(api.createSession).toHaveBeenCalledWith(null);
      expect(api.setSessionStaged).toHaveBeenCalledWith('9999-0001', true);
      // Its stream connects at once, and the diff is read when it is ready,
      // so staged changes made before then show too.
      expect(FakeEventSource.instances.some((es) => es.url.includes('/9999-0001/stream'))).toBe(
        true
      );
      await waitFor(() => expect(api.getStagedChanges).toHaveBeenCalledWith('9999-0001'));
      // Entered without a load a user's own switch could overtake: it is new
      // and empty.
      expect(api.getSession).not.toHaveBeenCalledWith('9999-0001', { resolve: true });
      expect(new URLSearchParams(window.location.search).get('session')).toBe('9999-0001');
    });

    it('keeps the browser session, direct, when the server refuses to create one', async () => {
      stagesByDefault();
      api.createSession.mockRejectedValue(
        Object.assign(new Error('forbidden'), { status: 403, code: 'forbidden' })
      );
      renderApp();
      const [startId] = api.setActiveSessionForRequests.mock.calls[0];
      await waitFor(() => expect(api.setSessionModeDirect).toHaveBeenCalledWith(startId));
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith(startId);
      expect(api.setSessionStaged).not.toHaveBeenCalled();
    });

    it('keeps a start the user already works in', async () => {
      stagesByDefault();
      let answer;
      api.createSession.mockImplementation(() => new Promise((resolve) => (answer = resolve)));
      renderApp();
      const [startId] = api.setActiveSessionForRequests.mock.calls[0];
      await waitFor(() => expect(api.createSession).toHaveBeenCalled());
      act(() => {
        useGraphStore.getState().updateVisualization([NODE_A], []);
      });
      await act(async () => answer({ id: '9999-0001', write_mode: 'staged' }));
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith(startId);
      expect(api.setSessionModeDirect).toHaveBeenCalledWith(startId);
      expect(api.deleteServerSession).toHaveBeenCalledWith('9999-0001', 'client-test');
    });

    it('creates the session after a delete as the installation default says', async () => {
      stagesByDefault();
      api.createSession
        .mockImplementationOnce(async () => ({ id: '9999-0001', write_mode: 'staged' }))
        .mockImplementationOnce(async () => ({ id: '9999-0002', write_mode: 'staged' }));
      api.getSession.mockImplementation(async (id) => ({
        id,
        write_mode: id === '7777-8888' ? 'direct' : 'staged',
        state: {},
        resolved: { nodes: [], edges: [] },
        roster: [],
      }));
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() =>
        expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('9999-0001')
      );
      toggleDrawer();
      fireEvent.click(screen.getAllByText('7777-8888').find((el) => el.closest('.session-drawer')));
      await waitFor(() =>
        expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('7777-8888')
      );
      let row = screen.getAllByText('7777-8888').find((el) => el.closest('.session-drawer'));
      while (!row.querySelector('[aria-label="Session actions"]')) row = row.parentElement;
      fireEvent.click(row.querySelector('[aria-label="Session actions"]'));
      fireEvent.click(screen.getByRole('menuitem', { name: 'Delete session' }));
      fireEvent.click(await screen.findByRole('button', { name: en.sessions.delete_confirm }));
      await waitFor(() =>
        expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('9999-0002')
      );
      expect(api.createSession).toHaveBeenLastCalledWith(null);
      // The deleted id held its writes before the new one was asked for.
      const deletedAt = api.deleteServerSession.mock.invocationCallOrder[0];
      const createdAt = api.createSession.mock.invocationCallOrder[1];
      const heldBetween = api.setSessionModeUnknown.mock.calls.some(
        ([id], i) =>
          id === '7777-8888' &&
          api.setSessionModeUnknown.mock.invocationCallOrder[i] > deletedAt &&
          api.setSessionModeUnknown.mock.invocationCallOrder[i] < createdAt
      );
      expect(heldBetween).toBe(true);
    });
  });

  it('never binds the stream to a session the user left while switching it to staged', async () => {
    api.getUiCapabilities.mockImplementation(async () => ({
      llm_available: false,
      staged_sessions: true,
    }));
    let answerSwitch;
    api.setSessionWriteMode.mockImplementation(
      (id) => new Promise((resolve) => (answerSwitch = () => resolve({ id, write_mode: 'staged' })))
    );
    sessionStore.touchSession('7777-8888');
    renderApp();
    const [startId] = api.setActiveSessionForRequests.mock.calls[0];
    fireEvent.click(await screen.findByTestId('write-mode-direct'));
    fireEvent.click(screen.getByText('Use a session layer…'));
    fireEvent.click(await screen.findByRole('button', { name: 'Use session layer' }));
    await waitFor(() =>
      expect(api.setSessionWriteMode).toHaveBeenCalledWith(startId, 'staged', 'client-test')
    );
    toggleDrawer();
    fireEvent.click(screen.getAllByText('7777-8888').find((el) => el.closest('.session-drawer')));
    await waitFor(() =>
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('7777-8888')
    );
    const streamsFor = (id) =>
      FakeEventSource.instances.filter((es) => es.url.includes(`/${id}/stream`)).length;
    const before = streamsFor(startId);
    await act(async () => answerSwitch());
    expect(streamsFor(startId)).toBe(before);
  });

  it('a mode retry answering after the user moved on leaves one consistent session', async () => {
    api.getUiCapabilities.mockImplementation(async () => ({
      llm_available: false,
      staged_sessions: true,
    }));
    // The switch's answer is lost and the re-read fails: the mode is unknown.
    api.setSessionWriteMode.mockRejectedValue(new TypeError('Failed to fetch'));
    const defaultGetSession = api.getSession.getMockImplementation();
    let startId;
    let answerRetry = null;
    api.getSession.mockImplementation(async (id, opts) => {
      if (id === startId && !opts) throw new TypeError('Failed to fetch');
      if (id === startId && opts?.resolve) {
        return new Promise((resolve) => (answerRetry = () => resolve(defaultGetSession(id, opts))));
      }
      return defaultGetSession(id, opts);
    });
    sessionStore.touchSession('7777-8888');
    renderApp();
    [startId] = api.setActiveSessionForRequests.mock.calls[0];
    fireEvent.click(await screen.findByTestId('write-mode-direct'));
    fireEvent.click(screen.getByText('Use a session layer…'));
    fireEvent.click(await screen.findByRole('button', { name: 'Use session layer' }));
    fireEvent.click(await screen.findByTestId('write-mode-unknown'));
    await waitFor(() => expect(answerRetry).not.toBeNull());
    toggleDrawer();
    fireEvent.click(screen.getAllByText('7777-8888').find((el) => el.closest('.session-drawer')));
    await waitFor(() =>
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('7777-8888')
    );
    await act(async () => answerRetry());
    // The late retry is a switch back: requests, stream and URL agree.
    await waitFor(() => expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith(startId));
    const lastStream = FakeEventSource.instances
      .filter((es) => es.url.includes('/api/sessions/'))
      .at(-1);
    expect(lastStream.url).toContain(`/${startId}/stream`);
    expect(new URLSearchParams(window.location.search).get('session')).toBe(startId);
  });

  it('a real load failure (non-404) shows an error notice and stays on the current session', async () => {
    // Distinguishes an actual backend/network error from a 404 ("session
    // doesn't exist yet", handled elsewhere as a normal empty session): only
    // the latter should ever clear the canvas.
    sessionStore.touchSession('7777-8888');
    renderApp();

    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });

    const serverError = new Error('Internal Server Error');
    serverError.status = 500;
    api.getSession.mockImplementationOnce(async () => {
      throw serverError;
    });

    toggleDrawer();
    fireEvent.click(screen.getByText('7777-8888'));

    await waitFor(() => {
      expect(screen.getByText('Could not load session')).toBeInTheDocument();
    });

    // The failed switch must not have cleared the current canvas or changed session.
    expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a']);
  });

  it('a baseline-seeding failure after a successful load still commits the switch', async () => {
    // The canvas load (applyServerSession) already succeeded by the time the
    // sync baseline is seeded — a failure only in that best-effort step must
    // not make the switch look like it never happened (App.jsx would
    // otherwise report success visually while claiming to still be on the
    // old session).
    sessionStore.touchSession('9999-0000');
    renderApp();

    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });

    const setBaselineSpy = vi
      .spyOn(SessionSyncClient.prototype, 'setBaseline')
      .mockImplementationOnce(() => {
        throw new Error('malformed baseline');
      });

    toggleDrawer();
    fireEvent.click(screen.getByText('9999-0000'));

    await waitFor(() => {
      expect(window.location.search).toContain('session=9999-0000');
    });
    // The target session's (empty) canvas was applied — no error notice shown.
    expect(useGraphStore.getState().nodes).toEqual([]);
    expect(screen.queryByText('Could not load session')).not.toBeInTheDocument();

    setBaselineSpy.mockRestore();
  });

  it('malformed session data fails before the canvas is touched (atomic switch)', async () => {
    // annotations must be an array; a non-iterable value breaks the shared
    // annotationsToGroups/annotationsToOverlays transform used both by
    // applyServerSession and by the sync-baseline computation this now runs
    // *before* applyServerSession, precisely so a throw here can't leave the
    // canvas half-mutated with the switch reported as failed.
    sessionStore.touchSession('aaaa-bbbb');
    renderApp();

    act(() => {
      useGraphStore.getState().updateVisualization([NODE_A], []);
    });

    api.getSession.mockImplementationOnce(async (id) => ({
      id,
      state: { annotations: {} },
      resolved: { nodes: [NODE_B], edges: [] },
      roster: [],
    }));

    toggleDrawer();
    fireEvent.click(screen.getByText('aaaa-bbbb'));

    await waitFor(() => {
      expect(screen.getByText('Could not load session')).toBeInTheDocument();
    });

    // Failed before mutating anything: still the original canvas and session.
    expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-a']);
    expect(window.location.search).not.toContain('session=aaaa-bbbb');
  });

  // Regression: App.jsx's focusCreatedNode (guarded on isCoarsePointer, and
  // handed to createDialogNode as onDrawn by handleNodeCreated) must
  // schedule setFocusNodeId(createdNode.id) on a later tick than
  // addNodesToVisualization, not call it in the same synchronous update —
  // mirroring the identical two-step ordering FloatingSearch.jsx already uses
  // for a newly-added node. GraphCanvas itself is stubbed out in this file
  // (see the vi.mock above), so this cannot observe the real ReactFlow
  // instance's own render lag; it only proves the two store writes land in
  // separate ticks, which is what the fix's setTimeout(...,100) is for.
  it('schedules centering a touch-created node on a later tick than the node-store update', async () => {
    const originalMatchMedia = window.matchMedia;
    try {
      window.matchMedia = vi.fn((query) => ({
        matches: query === '(pointer: coarse)',
        media: query,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      }));
      api.getSchema.mockResolvedValueOnce({
        node_types: { Actor: { category: 'domain', icon: 'PersonFill', color: '#3B82F6' } },
      });
      api.addNodes.mockResolvedValueOnce({ success: true, added_node_ids: ['new-actor-1'] });

      renderApp();

      // Query by the toolbar's own aria-label (not position): the store's
      // `schema` is a shared module singleton that a prior test may have left
      // populated, so the toolbar can render with stale content for a moment
      // before this test's mocked getSchema() resolves and replaces it.
      const toolbar = await screen.findByRole('group', { name: 'Add to graph' });
      fireEvent.click(within(toolbar).getByRole('button', { name: 'Create Actor' }));

      const nameInput = await screen.findByLabelText('Name *');
      fireEvent.change(nameInput, { target: { value: 'Touch Actor' } });
      fireEvent.click(
        within(nameInput.closest('form')).getByRole('button', { name: 'Create Actor' })
      );

      await waitFor(() => {
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toContain('new-actor-1');
      });
      // The node is in the store already (assertion above), but the camera
      // must not have been pointed at it in that same update.
      expect(useGraphStore.getState().focusNodeId).not.toBe('new-actor-1');

      await waitFor(() => {
        expect(useGraphStore.getState().focusNodeId).toBe('new-actor-1');
      });
    } finally {
      window.matchMedia = originalMatchMedia;
    }
  });

  describe('staged-session residue', () => {
    const stagingOn = (extra = {}) =>
      api.getUiCapabilities.mockImplementation(async () => ({
        llm_available: false,
        staged_sessions: true,
        ...extra,
      }));
    const drawerRow = (id) => {
      let row = screen.getAllByText(id).find((el) => el.closest('.session-drawer'));
      while (!row.querySelector('[aria-label="Session actions"]')) row = row.parentElement;
      return row;
    };
    async function switchViaDrawer(id) {
      fireEvent.click(screen.getAllByText(id).find((el) => el.closest('.session-drawer')));
      await waitFor(() => expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith(id));
    }
    function openSessionAction(id, name) {
      fireEvent.click(drawerRow(id).querySelector('[aria-label="Session actions"]'));
      fireEvent.click(screen.getByRole('menuitem', { name }));
    }
    async function deleteViaDrawer(id) {
      openSessionAction(id, 'Delete session');
      fireEvent.click(await screen.findByRole('button', { name: en.sessions.delete_confirm }));
    }
    const STREAM_7777 = 'http://localhost/api/sessions/7777-8888/stream';
    const notFound = () => Object.assign(new Error('session not found'), { status: 404 });
    // As api.js's responseError builds the server's own 404 for a rename.
    const renameNotFound = () =>
      Object.assign(new Error('session not found'), {
        status: 404,
        data: { detail: 'session not found' },
      });
    const UNREACHABLE_NOTICE =
      "This session can't be saved: the server no longer accepts it. Changes made here are not kept — start a new session to keep working.";
    const streamsFor = (id) =>
      FakeEventSource.instances.filter((es) => es.url.includes(`/api/sessions/${id}/stream`));
    const getSessionAnswering = (answers) => {
      const fallback = api.getSession.getMockImplementation();
      api.getSession.mockImplementation(async (id, opts) => {
        if (id in answers) {
          const answer = answers[id];
          if (answer instanceof Error) throw answer;
          return typeof answer === 'function' ? answer(opts) : answer;
        }
        return fallback(id, opts);
      });
    };
    const directPayload = (id) => ({
      id,
      write_mode: 'direct',
      state: {},
      resolved: { nodes: [], edges: [] },
      roster: [],
    });

    // Item: a retired id (a deleted staged session) answers its load like an
    // unknown one, so it opens browser-only and direct and can never save.
    it('leaves a retired session for a staged one when its stream is refused', async () => {
      stagingOn();
      getSessionAnswering({ '7777-8888': notFound() });
      global.fetch.mockImplementation(async (url) =>
        String(url).includes('/7777-8888/stream')
          ? { ok: false, status: 404, json: async () => ({ detail: 'session not found' }) }
          : { ok: true, status: 200, json: async () => ({ applied: [], seq: 1 }) }
      );
      // A stream that never delivers its first snapshot.
      FakeEventSource.microtaskMessagesByUrl[STREAM_7777] = [];
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
      toggleDrawer();
      await switchViaDrawer('7777-8888');
      // The first edit connects the stream, which the server refuses.
      act(() => {
        useGraphStore.getState().updateVisualization([NODE_A], []);
      });
      const toolbarButtons = document.querySelectorAll('.floating-toolbar-item');
      fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
      await waitFor(() => expect(streamsFor('7777-8888')).toHaveLength(1));
      await act(async () => {
        const es = streamsFor('7777-8888')[0];
        es.readyState = 2;
        es.onerror?.();
      });
      await waitFor(() =>
        expect(api.createSession).toHaveBeenCalledWith(null, { writeMode: 'staged' })
      );
      await waitFor(() =>
        expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('9999-0001')
      );
      expect(screen.queryByText(UNREACHABLE_NOTICE)).toBeNull();
      // Writes naming the retired id were refused until the replacement existed.
      expect(api.setSessionStaged).toHaveBeenCalledWith('7777-8888', true);
      expect(
        await screen.findByText(
          'This session was deleted and can no longer be saved to — continuing in a new session.'
        )
      ).toBeTruthy();
      expect(sessionStore.hasSession('7777-8888')).toBe(false);
    });

    it('leaves only once while every stream is refused, until one opens', async () => {
      stagingOn();
      getSessionAnswering({
        '7777-8888': notFound(),
        '6666-0000': notFound(),
        '4444-0000': notFound(),
      });
      // Every stream is refused as retired.
      global.fetch.mockImplementation(async (url) =>
        String(url).includes('/stream')
          ? { ok: false, status: 404, json: async () => ({ detail: 'session not found' }) }
          : { ok: true, status: 200, json: async () => ({ applied: [], seq: 1 }) }
      );
      FakeEventSource.microtaskMessagesByUrl[STREAM_7777] = [];
      FakeEventSource.microtaskMessagesByUrl['http://localhost/api/sessions/9999-0001/stream'] = [];
      FakeEventSource.microtaskMessagesByUrl['http://localhost/api/sessions/6666-0000/stream'] = [];
      const errors = vi.spyOn(console, 'error').mockImplementation(() => {});
      FakeEventSource.microtaskMessagesByUrl['http://localhost/api/sessions/4444-0000/stream'] = [];
      sessionStore.touchSession('4444-0000');
      sessionStore.touchSession('6666-0000');
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
      toggleDrawer();
      await switchViaDrawer('7777-8888');
      act(() => {
        useGraphStore.getState().updateVisualization([NODE_A], []);
      });
      const toolbarButtons = document.querySelectorAll('.floating-toolbar-item');
      fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
      await waitFor(() => expect(streamsFor('7777-8888')).toHaveLength(1));
      const refuse = async (id) => {
        await act(async () => {
          const es = streamsFor(id).at(-1);
          es.readyState = 2;
          es.onerror?.();
          await new Promise((resolve) => setTimeout(resolve, 10));
        });
      };
      await refuse('7777-8888');
      await waitFor(() =>
        expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('9999-0001')
      );
      await waitFor(() => expect(streamsFor('9999-0001').length).toBeGreaterThan(0));
      await refuse('9999-0001');
      expect(api.createSession).toHaveBeenCalledTimes(1);
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('9999-0001');
      expect(errors).toHaveBeenCalledWith(
        'Session stream refused again; not leaving a second time:',
        '9999-0001'
      );
      // Its writes are refused: the user is told rather than left editing.
      expect(await screen.findByText(UNREACHABLE_NOTICE)).toBeTruthy();
      // A retired session opened while leaving is disarmed is not left, but
      // its writes are refused rather than sent unbound.
      await switchViaDrawer('4444-0000');
      act(() => {
        useGraphStore.getState().updateVisualization([NODE_A], []);
      });
      fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
      await waitFor(() => expect(streamsFor('4444-0000')).toHaveLength(1));
      expect(api.setSessionStaged).not.toHaveBeenCalledWith('4444-0000', true);
      await refuse('4444-0000');
      expect(api.setSessionStaged).toHaveBeenCalledWith('4444-0000', true);
      expect(api.createSession).toHaveBeenCalledTimes(1);
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('4444-0000');
      // Once a stream opens, the next retired session is left again.
      await act(async () => {
        streamsFor('4444-0000')
          .at(-1)
          .onmessage({
            data: JSON.stringify({ type: 'snapshot', seq: 0, session: { state: {} } }),
          });
      });
      api.createSession.mockImplementation(async () => ({ id: '9999-0002', write_mode: 'staged' }));
      await switchViaDrawer('6666-0000');
      act(() => {
        useGraphStore.getState().updateVisualization([NODE_B], []);
      });
      fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
      await waitFor(() => expect(streamsFor('6666-0000')).toHaveLength(1));
      await refuse('6666-0000');
      await waitFor(() =>
        expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('9999-0002')
      );
    });

    it('leaves the next retired session too when no replacement could be created', async () => {
      stagingOn();
      getSessionAnswering({ '7777-8888': notFound(), '6666-0000': notFound() });
      api.createSession.mockRejectedValue(Object.assign(new Error('no'), { status: 403 }));
      global.fetch.mockImplementation(async (url) =>
        String(url).includes('/stream')
          ? { ok: false, status: 404, json: async () => ({ detail: 'session not found' }) }
          : { ok: true, status: 200, json: async () => ({ applied: [], seq: 1 }) }
      );
      FakeEventSource.microtaskMessagesByUrl[STREAM_7777] = [];
      FakeEventSource.microtaskMessagesByUrl['http://localhost/api/sessions/6666-0000/stream'] = [];
      vi.spyOn(console, 'error').mockImplementation(() => {});
      sessionStore.touchSession('6666-0000');
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
      toggleDrawer();
      const toolbarButtons = document.querySelectorAll('.floating-toolbar-item');
      const editAndRefuse = async (id, node) => {
        await switchViaDrawer(id);
        act(() => {
          useGraphStore.getState().updateVisualization([node], []);
        });
        fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
        await waitFor(() => expect(streamsFor(id)).toHaveLength(1));
        await act(async () => {
          const es = streamsFor(id)[0];
          es.readyState = 2;
          es.onerror?.();
          await new Promise((resolve) => setTimeout(resolve, 10));
        });
      };
      await editAndRefuse('7777-8888', NODE_A);
      await waitFor(() => expect(api.createSession).toHaveBeenCalledTimes(1));
      await waitFor(() =>
        expect(api.setActiveSessionForRequests).not.toHaveBeenLastCalledWith('7777-8888')
      );
      await editAndRefuse('6666-0000', NODE_B);
      await waitFor(() => expect(api.createSession).toHaveBeenCalledTimes(2));
    });

    it('keeps a session whose stream fails for another reason', async () => {
      stagingOn();
      getSessionAnswering({ '7777-8888': notFound() });
      global.fetch.mockImplementation(async (url) =>
        String(url).includes('/7777-8888/stream')
          ? { ok: false, status: 503, json: async () => ({}) }
          : { ok: true, status: 200, json: async () => ({ applied: [], seq: 1 }) }
      );
      FakeEventSource.microtaskMessagesByUrl[STREAM_7777] = [];
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
      toggleDrawer();
      await switchViaDrawer('7777-8888');
      act(() => {
        useGraphStore.getState().updateVisualization([NODE_A], []);
      });
      const toolbarButtons = document.querySelectorAll('.floating-toolbar-item');
      fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
      await waitFor(() => expect(streamsFor('7777-8888')).toHaveLength(1));
      await act(async () => {
        const es = streamsFor('7777-8888')[0];
        es.readyState = 2;
        es.onerror?.();
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
      expect(api.createSession).not.toHaveBeenCalled();
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('7777-8888');
    });

    it('leaves a retired session when renaming it is refused', async () => {
      stagingOn();
      getSessionAnswering({ '7777-8888': notFound() });
      api.renameServerSession.mockRejectedValue(renameNotFound());
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
      toggleDrawer();
      await switchViaDrawer('7777-8888');
      openSessionAction('7777-8888', 'Name session');
      await screen.findByText('Session name');
      fireEvent.change(document.querySelector('.input-dialog input'), {
        target: { value: 'Mine' },
      });
      fireEvent.click(screen.getByRole('button', { name: 'Save' }));
      await waitFor(() =>
        expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('9999-0001')
      );
      expect(api.createSession).toHaveBeenCalledTimes(1);
      expect(api.createSession).toHaveBeenCalledWith(null, { writeMode: 'staged' });
    });

    it('stays in the active session when renaming another, retired one is refused', async () => {
      stagingOn();
      api.renameServerSession.mockRejectedValue(renameNotFound());
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
      const [startId] = api.setActiveSessionForRequests.mock.calls[0];
      toggleDrawer();
      openSessionAction('7777-8888', 'Name session');
      await screen.findByText('Session name');
      fireEvent.change(document.querySelector('.input-dialog input'), {
        target: { value: 'Mine' },
      });
      fireEvent.click(screen.getByRole('button', { name: 'Save' }));
      await waitFor(() => expect(api.renameServerSession).toHaveBeenCalled());
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
      expect(api.createSession).not.toHaveBeenCalled();
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith(startId);
    });

    // Left only on the server's own answer, status and body both: a proxy that
    // does not route the call answers 404 with its own body, and the body
    // alone under another status is not a refusal of the id.
    it.each([
      ["a 404 that is not the server's own", { status: 404, data: {} }],
      [
        "the server's body under another status",
        { status: 500, data: { detail: 'session not found' } },
      ],
    ])('stays in a session when a rename fails with %s', async (_label, answer) => {
      stagingOn();
      getSessionAnswering({ '7777-8888': notFound() });
      api.renameServerSession.mockRejectedValue(
        Object.assign(new Error(`HTTP error: ${answer.status}`), answer)
      );
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
      toggleDrawer();
      await switchViaDrawer('7777-8888');
      openSessionAction('7777-8888', 'Name session');
      await screen.findByText('Session name');
      fireEvent.change(document.querySelector('.input-dialog input'), {
        target: { value: 'Mine' },
      });
      fireEvent.click(screen.getByRole('button', { name: 'Save' }));
      await waitFor(() => expect(api.renameServerSession).toHaveBeenCalled());
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
      expect(api.createSession).not.toHaveBeenCalled();
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('7777-8888');
    });

    it('names a rename, not the stream, when a rename is refused while leaving is disarmed', async () => {
      stagingOn();
      getSessionAnswering({ '7777-8888': notFound() });
      api.renameServerSession.mockRejectedValue(renameNotFound());
      global.fetch.mockImplementation(async (url) =>
        String(url).includes('/7777-8888/stream')
          ? { ok: false, status: 404, json: async () => ({ detail: 'session not found' }) }
          : { ok: true, status: 200, json: async () => ({ applied: [], seq: 1 }) }
      );
      FakeEventSource.microtaskMessagesByUrl[STREAM_7777] = [];
      FakeEventSource.microtaskMessagesByUrl['http://localhost/api/sessions/9999-0001/stream'] = [];
      const errors = vi.spyOn(console, 'error').mockImplementation(() => {});
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
      toggleDrawer();
      await switchViaDrawer('7777-8888');
      act(() => {
        useGraphStore.getState().updateVisualization([NODE_A], []);
      });
      const toolbarButtons = document.querySelectorAll('.floating-toolbar-item');
      fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
      await waitFor(() => expect(streamsFor('7777-8888')).toHaveLength(1));
      await act(async () => {
        const es = streamsFor('7777-8888')[0];
        es.readyState = 2;
        es.onerror?.();
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
      await waitFor(() =>
        expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('9999-0001')
      );
      // No stream has opened since, so a refused rename of the replacement is
      // not left again, and is logged as the rename it was. Still empty, it
      // is not among the recent sessions: renamed from the header menu.
      fireEvent.click(screen.getByRole('button', { name: en.header.menu }));
      fireEvent.click(screen.getByRole('menuitem', { name: en.sessions.rename_session }));
      await screen.findByText('Session name');
      // The edit's save left its own dialog open.
      const renameDialog = [...document.querySelectorAll('.input-dialog')].find(
        (d) => d.querySelector('h3')?.textContent === 'Name session'
      );
      fireEvent.change(renameDialog.querySelector('input'), { target: { value: 'Mine' } });
      fireEvent.click(within(renameDialog).getByRole('button', { name: 'Save' }));
      await waitFor(() =>
        expect(errors).toHaveBeenCalledWith(
          'Session rename refused again; not leaving a second time:',
          '9999-0001'
        )
      );
      expect(errors).not.toHaveBeenCalledWith(
        'Session stream refused again; not leaving a second time:',
        '9999-0001'
      );
      expect(await screen.findByText(UNREACHABLE_NOTICE)).toBeTruthy();
      expect(api.createSession).toHaveBeenCalledTimes(1);
    });

    // Shared by the two guard tests below: 7777-8888 is retired, its stream
    // never opens and the server refuses it.
    async function openRefusedSession() {
      stagingOn();
      getSessionAnswering({ '7777-8888': notFound() });
      global.fetch.mockImplementation(async (url) =>
        String(url).includes('/7777-8888/stream')
          ? { ok: false, status: 404, json: async () => ({ detail: 'session not found' }) }
          : { ok: true, status: 200, json: async () => ({ applied: [], seq: 1 }) }
      );
      FakeEventSource.microtaskMessagesByUrl[STREAM_7777] = [];
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
      toggleDrawer();
      await switchViaDrawer('7777-8888');
      act(() => {
        useGraphStore.getState().updateVisualization([NODE_A], []);
      });
      const toolbarButtons = document.querySelectorAll('.floating-toolbar-item');
      fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
      await waitFor(() => expect(streamsFor('7777-8888')).toHaveLength(1));
    }
    const refuseStream = async (id) => {
      await act(async () => {
        const es = streamsFor(id).at(-1);
        es.readyState = 2;
        es.onerror?.();
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
    };

    it('a second refusal of a session already being left is not taken for a disarmed one', async () => {
      let refuseRename;
      api.renameServerSession.mockImplementation(
        () => new Promise((resolve, reject) => (refuseRename = reject))
      );
      let created;
      api.createSession.mockImplementation(() => new Promise((resolve) => (created = resolve)));
      const errors = vi.spyOn(console, 'error').mockImplementation(() => {});
      await openRefusedSession();
      openSessionAction('7777-8888', 'Name session');
      await screen.findByText('Session name');
      const renameDialog = [...document.querySelectorAll('.input-dialog')].find(
        (d) => d.querySelector('h3')?.textContent === 'Name session'
      );
      fireEvent.change(renameDialog.querySelector('input'), { target: { value: 'Mine' } });
      fireEvent.click(within(renameDialog).getByRole('button', { name: 'Save' }));
      await waitFor(() => expect(api.renameServerSession).toHaveBeenCalled());
      // The stream's refusal starts the leave; the rename's arrives before the
      // replacement exists, while the id is still the active one.
      await refuseStream('7777-8888');
      await waitFor(() => expect(api.createSession).toHaveBeenCalledTimes(1));
      await act(async () => {
        refuseRename(renameNotFound());
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
      expect(errors).not.toHaveBeenCalledWith(
        'Session rename refused again; not leaving a second time:',
        '7777-8888'
      );
      expect(screen.queryByText(UNREACHABLE_NOTICE)).toBeNull();
      await act(async () => created({ id: '9999-0001', write_mode: 'staged' }));
      await waitFor(() =>
        expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('9999-0001')
      );
      expect(api.createSession).toHaveBeenCalledTimes(1);
    });

    it('a stream refused while this tab deletes the session is left by the delete, not the refusal', async () => {
      let deleted;
      api.deleteServerSession.mockImplementation(
        () => new Promise((resolve) => (deleted = resolve))
      );
      await openRefusedSession();
      await deleteViaDrawer('7777-8888');
      await waitFor(() => expect(api.deleteServerSession).toHaveBeenCalled());
      await refuseStream('7777-8888');
      expect(api.createSession).not.toHaveBeenCalled();
      expect(
        screen.queryByText(
          'This session was deleted and can no longer be saved to — continuing in a new session.'
        )
      ).toBeNull();
      await act(async () => deleted({}));
      await waitFor(() =>
        expect(api.setActiveSessionForRequests).not.toHaveBeenLastCalledWith('7777-8888')
      );
    });

    it('stays in the session when a rename fails for another reason', async () => {
      api.renameServerSession.mockRejectedValue(new TypeError('Failed to fetch'));
      sessionStore.touchSession('7777-8888');
      renderApp();
      toggleDrawer();
      await switchViaDrawer('7777-8888');
      openSessionAction('7777-8888', 'Name session');
      await screen.findByText('Session name');
      fireEvent.change(document.querySelector('.input-dialog input'), {
        target: { value: 'Mine' },
      });
      fireEvent.click(screen.getByRole('button', { name: 'Save' }));
      await waitFor(() => expect(api.renameServerSession).toHaveBeenCalled());
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
      expect(api.createSession).not.toHaveBeenCalled();
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('7777-8888');
    });

    it('logs, rather than swallows, a failed delete of the unused starting session', async () => {
      stagingOn({ session_write_mode_default: 'staged' });
      let answer;
      api.createSession.mockImplementation(() => new Promise((resolve) => (answer = resolve)));
      const failure = new TypeError('Failed to fetch');
      api.deleteServerSession.mockRejectedValue(failure);
      const errors = vi.spyOn(console, 'error').mockImplementation(() => {});
      renderApp();
      await waitFor(() => expect(api.createSession).toHaveBeenCalled());
      act(() => {
        useGraphStore.getState().updateVisualization([NODE_A], []);
      });
      await act(async () => answer({ id: '9999-0001', write_mode: 'staged' }));
      await waitFor(() =>
        expect(errors).toHaveBeenCalledWith('Error deleting the unused starting session:', failure)
      );
    });

    it('deletes the created start when the user switched away before it answered', async () => {
      stagingOn({ session_write_mode_default: 'staged' });
      let answer;
      api.createSession.mockImplementation(() => new Promise((resolve) => (answer = resolve)));
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() => expect(api.createSession).toHaveBeenCalled());
      toggleDrawer();
      await switchViaDrawer('7777-8888');
      await act(async () => answer({ id: '9999-0001', write_mode: 'staged' }));
      expect(api.deleteServerSession).toHaveBeenCalledWith('9999-0001', 'client-test');
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('7777-8888');
      expect(api.setSessionStaged).not.toHaveBeenCalledWith('9999-0001', true);
    });

    // Regression for clearing deletedStagedRef per delete: what one delete of
    // an id learnt must not decide the next delete of the same id.
    it('a second delete of an id is decided by its own answer, not the first one', async () => {
      stagingOn();
      getSessionAnswering({ '7777-8888': directPayload('7777-8888') });
      api.deleteServerSession.mockImplementationOnce(async (id) => ({
        deleted: true,
        id,
        write_mode: 'staged',
      }));
      sessionStore.touchSession('5555-6666');
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
      toggleDrawer();
      // First delete, while elsewhere: its answer says staged.
      await deleteViaDrawer('7777-8888');
      await waitFor(() => expect(api.deleteServerSession).toHaveBeenCalledTimes(1));
      await waitFor(() => expect(sessionStore.hasSession('7777-8888')).toBe(false));
      // Opened again (direct now), and deleted again while in it.
      api.deleteServerSession.mockImplementation(async (id) => ({
        deleted: true,
        id,
        write_mode: 'direct',
      }));
      sessionStore.touchSession('7777-8888');
      // A switch refreshes the drawer's list.
      await switchViaDrawer('5555-6666');
      await switchViaDrawer('7777-8888');
      await deleteViaDrawer('7777-8888');
      await waitFor(() => expect(api.deleteServerSession).toHaveBeenCalledTimes(2));
      await waitFor(() =>
        expect(api.setActiveSessionForRequests).not.toHaveBeenLastCalledWith('7777-8888')
      );
      expect(api.createSession).not.toHaveBeenCalled();
      expect(await screen.findByText('Session deleted — started a new one')).toBeTruthy();
    });

    it('reads an edge an op names from the composed view while the session may be staged', async () => {
      api.isActiveSessionPossiblyStaged.mockReturnValue(true);
      sessionStore.touchSession('5555-6666');
      renderApp();
      toggleDrawer();
      await switchViaDrawer('5555-6666');
      await waitFor(() =>
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b'])
      );
      act(() => {
        useGraphStore.getState().updateVisualization([NODE_A, NODE_B], []);
      });
      api.getNodeDetails.mockImplementation(async (id) =>
        id === 'node-a'
          ? {
              node: NODE_A,
              edges: [
                { id: 'e1', source: 'node-a', target: 'node-b', type: 'RELATES_TO', label: 'read' },
              ],
            }
          : { node: NODE_B, edges: [] }
      );
      await waitFor(() => expect(streamsFor('5555-6666')).toHaveLength(1));
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
      await act(async () => {
        streamsFor('5555-6666')[0].onmessage({
          data: JSON.stringify({
            type: 'op',
            seq: 5,
            client_id: 'client-other',
            op: {
              op: 'edges_added',
              edges: [
                { id: 'e1', source: 'node-a', target: 'node-b', label: 'from the stream' },
                { id: 'e2', source: 'node-a', target: 'node-b', label: 'not readable here' },
              ],
            },
          }),
        });
      });
      await waitFor(() =>
        expect(useGraphStore.getState().edges.map((e) => [e.id, e.label])).toEqual([['e1', 'read']])
      );
      expect(api.getNodeDetails.mock.calls.map(([id]) => id)).toContain('node-a');
    });

    it("a collaborator's discard drops the discarded create from this canvas only", async () => {
      sessionStore.touchSession('5555-6666');
      renderApp();
      toggleDrawer();
      await switchViaDrawer('5555-6666');
      await waitFor(() =>
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b'])
      );
      act(() => {
        useGraphStore.getState().updateVisualization([NODE_A, NODE_B], []);
      });
      api.getNodeDetails.mockImplementation(async (id) => {
        if (id === 'node-a') throw Object.assign(new Error('gone'), { status: 404 });
        return { node: NODE_B, edges: [] };
      });
      await waitFor(() => expect(streamsFor('5555-6666')).toHaveLength(1));
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
      global.fetch.mockClear();
      await act(async () => {
        streamsFor('5555-6666')[0].onmessage({
          data: JSON.stringify({
            type: 'op',
            seq: 5,
            client_id: 'graph-staging',
            op: {
              op: 'graph_changes_discarded',
              removals: [['node', 'node-a']],
              dropped_node_ids: ['node-a'],
            },
          }),
        });
      });
      await waitFor(() =>
        expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['node-b'])
      );
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 20));
      });
      // The server's discard op already took it out of the session.
      expect(opsFrom(global.fetch).map((o) => o.op)).not.toContain('nodes_removed');
    });

    it('deleting a staged session discards its changes and lands in a staged one', async () => {
      stagingOn();
      getSessionAnswering({ '7777-8888': { ...directPayload('7777-8888'), write_mode: 'staged' } });
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
      toggleDrawer();
      await switchViaDrawer('7777-8888');
      await deleteViaDrawer('7777-8888');
      await waitFor(() =>
        expect(api.deleteServerSession).toHaveBeenCalledWith('7777-8888', 'client-test', {
          discardStaged: true,
        })
      );
      await waitFor(() =>
        expect(api.createSession).toHaveBeenCalledWith(null, { writeMode: 'staged' })
      );
    });

    it('deleting a direct session discards nothing and lands in a direct one', async () => {
      stagingOn();
      getSessionAnswering({ '7777-8888': directPayload('7777-8888') });
      api.deleteServerSession.mockImplementation(async (id) => ({
        deleted: true,
        id,
        write_mode: 'direct',
      }));
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
      toggleDrawer();
      await switchViaDrawer('7777-8888');
      await deleteViaDrawer('7777-8888');
      await waitFor(() =>
        expect(api.deleteServerSession).toHaveBeenCalledWith('7777-8888', 'client-test', {
          discardStaged: false,
        })
      );
      expect(await screen.findByText('Session deleted — started a new one')).toBeTruthy();
      expect(api.createSession).not.toHaveBeenCalled();
    });

    it.each([
      ['still there', () => directPayload('7777-8888'), false],
      ['gone', notFound(), true],
    ])(
      'a delete whose answer is lost asks whether the session is %s',
      async (_label, afterwards, gone) => {
        stagingOn();
        let deleting = false;
        getSessionAnswering({
          '7777-8888': (opts) => {
            if (deleting && !opts) {
              if (afterwards instanceof Error) throw afterwards;
              return afterwards();
            }
            return directPayload('7777-8888');
          },
        });
        api.deleteServerSession.mockImplementation(async () => {
          deleting = true;
          throw new TypeError('Failed to fetch');
        });
        sessionStore.touchSession('7777-8888');
        renderApp();
        await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
        toggleDrawer();
        await switchViaDrawer('7777-8888');
        await deleteViaDrawer('7777-8888');
        await waitFor(() => expect(api.deleteServerSession).toHaveBeenCalled());
        if (gone) {
          expect(await screen.findByText('Session deleted — started a new one')).toBeTruthy();
          expect(sessionStore.hasSession('7777-8888')).toBe(false);
        } else {
          expect(await screen.findByText('The session was not deleted')).toBeTruthy();
          expect(sessionStore.hasSession('7777-8888')).toBe(true);
          expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith('7777-8888');
        }
      }
    );

    // The starting session's mode is unknown until the capabilities answer.
    async function startUnknownAndSave() {
      let answerCapabilities;
      api.getUiCapabilities.mockImplementation(
        () =>
          new Promise(
            (resolve) =>
              (answerCapabilities = () => resolve({ llm_available: false, staged_sessions: true }))
          )
      );
      const view = renderApp();
      const [startId] = api.setActiveSessionForRequests.mock.calls[0];
      act(() => {
        useGraphStore.getState().updateVisualization([NODE_A], []);
      });
      const toolbarButtons = view.container.querySelectorAll('.floating-toolbar-item');
      fireEvent.click(toolbarButtons[toolbarButtons.length - 1]);
      await waitFor(() => expect(streamsFor(startId)).toHaveLength(1));
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
      return { startId, answerCapabilities };
    }

    it('a remote delete notice without a mode, while the mode is unknown, counts as staged', async () => {
      const { startId } = await startUnknownAndSave();
      await act(async () => {
        streamsFor(startId)[0].onmessage({
          data: JSON.stringify({ type: 'session_deleted', deleted_by: 'client-other' }),
        });
      });
      await waitFor(() =>
        expect(api.createSession).toHaveBeenCalledWith(null, { writeMode: 'staged' })
      );
      expect(api.setSessionStaged).toHaveBeenCalledWith(startId, true);
    });

    it('deleting a session the server never held leaves for a direct one even while its mode is unknown', async () => {
      const { startId } = await startUnknownAndSave();
      getSessionAnswering({ [startId]: notFound() });
      api.deleteServerSession.mockRejectedValue(notFound());
      toggleDrawer();
      await waitFor(() =>
        expect(screen.getAllByText(startId).some((el) => el.closest('.session-drawer'))).toBe(true)
      );
      await deleteViaDrawer(startId);
      expect(await screen.findByText('Session deleted — started a new one')).toBeTruthy();
      expect(api.createSession).not.toHaveBeenCalledWith(null, { writeMode: 'staged' });
    });

    it('does not adopt a mode the ready re-read answers after the user left the session', async () => {
      stagingOn();
      let answerReread;
      getSessionAnswering({
        '5555-6666': (opts) =>
          opts?.resolve
            ? { ...directPayload('5555-6666'), resolved: { nodes: [NODE_B], edges: [] } }
            : new Promise(
                (resolve) =>
                  (answerReread = () =>
                    resolve({ ...directPayload('5555-6666'), write_mode: 'staged' }))
              ),
      });
      sessionStore.touchSession('5555-6666');
      sessionStore.touchSession('7777-8888');
      renderApp();
      await waitFor(() => expect(api.setStagingAvailable).toHaveBeenCalledWith(true));
      toggleDrawer();
      await switchViaDrawer('5555-6666');
      await waitFor(() => expect(answerReread).toBeTruthy());
      await switchViaDrawer('7777-8888');
      await act(async () => answerReread());
      expect(api.setSessionStaged).not.toHaveBeenCalledWith('5555-6666', true);
    });

    it('keeps the browser start, direct, when the create answers without an id', async () => {
      stagingOn({ session_write_mode_default: 'staged' });
      api.createSession.mockImplementation(async () => ({}));
      renderApp();
      const [startId] = api.setActiveSessionForRequests.mock.calls[0];
      await waitFor(() => expect(api.setSessionModeDirect).toHaveBeenCalledWith(startId));
      expect(api.setActiveSessionForRequests).toHaveBeenLastCalledWith(startId);
      expect(api.deleteServerSession).not.toHaveBeenCalled();
    });
  });
});
