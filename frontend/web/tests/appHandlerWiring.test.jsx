// covers: frontend/web/src/App.jsx
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { echoingOpsFetch } from './fakeSessionServer';
import { render, waitFor, act, screen, fireEvent, cleanup, within } from '@testing-library/react';
import { useContext } from 'react';
import { CommandRegistryContext } from '../src/commands/commandRegistry';

// The session-scoped helpers App delegates to are tested on their own in
// appAwaitingHandlerEpochGuards.test.js. What those tests cannot see is App's
// side of each call: which API function, store action and callback it hands
// over. So this file renders App with the canvas and the dialog stack stubbed
// to record the handlers App gives them, invokes those handlers the way the
// real components would, and checks what reached the API and the store.
const captured = vi.hoisted(() => ({
  canvas: null,
  dialogs: null,
  desktop: null,
  syncHandlersRef: null,
  template: null,
  captureBarrier: null,
  captureCalls: 0,
  registry: null,
  emptyCanvas: null,
}));

vi.mock('../src/components/EmptyCanvas', () => ({
  default: (props) => {
    captured.emptyCanvas = props;
    return null;
  },
}));

vi.mock('../src/components/SaveTemplateDialog', () => ({
  default: function SaveTemplateDialogStub(props) {
    captured.template = props;
    return <div role="dialog" />;
  },
}));

vi.mock('../src/utils/captureFlush', async (importOriginal) => {
  const actual = await importOriginal();
  return {
    ...actual,
    createCaptureFlushQueue: () => {
      const queue = actual.createCaptureFlushQueue();
      return (options) => {
        captured.captureCalls += 1;
        return captured.captureBarrier || queue(options);
      };
    },
  };
});

vi.mock('../src/hooks/useSyncConnection', async (importOriginal) => {
  const actual = await importOriginal();
  return {
    ...actual,
    useSyncConnection(sessionId) {
      const connection = actual.useSyncConnection(sessionId);
      captured.syncHandlersRef = connection.syncHandlersRef;
      return connection;
    },
  };
});

vi.mock('../src/components/DesktopShell', async (importOriginal) => {
  const { default: DesktopShell } = await importOriginal();
  return {
    default: function DesktopShellStub(props) {
      captured.desktop = props;
      captured.registry = useContext(CommandRegistryContext);
      return <DesktopShell {...props} />;
    },
  };
});

vi.mock('@community-graph/ui-graph-canvas', async (importOriginal) => {
  const actual = await importOriginal();
  function GraphCanvas(props) {
    captured.canvas = props;
    return <div data-testid="graph-canvas-stub" />;
  }
  return { ...actual, GraphCanvas, positionNewNodes: (newNodes) => newNodes };
});
vi.mock('@community-graph/ui-graph-canvas/styles', () => ({}));

vi.mock('../src/components/AppDialogs', () => ({
  default: function AppDialogsStub(props) {
    captured.dialogs = props;
    return null;
  },
}));

vi.mock('../src/services/api', () => {
  let idCounter = 0;
  return {
    generateVisualizationSessionId: vi.fn(() => `4321-000${++idCounter}`),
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
    getDisplayName: vi.fn(() => null),
    summonSessionViewport: vi.fn(async () => ({ connected_clients: 2 })),
    listServerSessions: vi.fn(async () => ({ sessions: [] })),
    renameServerSession: vi.fn(async () => ({})),
    deleteServerSession: vi.fn(async () => ({ deleted: true })),
    getSession: vi.fn(async (id) => ({
      id,
      state: {},
      resolved: { nodes: [], edges: [] },
      roster: [],
    })),
    getSchema: vi.fn(async () => ({ node_types: {} })),
    getSubtypes: vi.fn(async () => ({ subtypes: {} })),
    getPresentation: vi.fn(async () => ({ title: 'Test' })),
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
    insertTemplate: vi.fn(async () => ({})),
  };
});

class FakeEventSource {
  constructor(url) {
    this.url = url;
    this.onmessage = null;
    this.onerror = null;
    FakeEventSource.instances.push(this);
    setTimeout(
      () =>
        this.onmessage?.({
          data: JSON.stringify({ type: 'snapshot', seq: 0, session: { state: {} } }),
        }),
      0
    );
  }
  close() {}
}
FakeEventSource.instances = [];
global.EventSource = FakeEventSource;
global.fetch = echoingOpsFetch(() => FakeEventSource.instances);

import App from '../src/App';
import { SessionSyncClient } from '../src/services/sessionSyncClient';
import * as api from '../src/services/api';
import useGraphStore from '../src/store/graphStore';
import { I18nProvider } from '../src/i18n';
import en from '../src/i18n/en.json';

const NODE_A = { id: 'a', type: 'Actor', name: 'A' };
const NODE_B = { id: 'b', type: 'Actor', name: 'B' };
const EDGE_1 = { id: 'e1', source: 'a', target: 'b', type: 'RELATES_TO', label: 'old' };

const store = () => useGraphStore.getState();
const nodeIds = () => store().nodes.map((n) => n.id);
const findNode = (id) => store().nodes.find((n) => n.id === id);
const findEdge = (id) => store().edges.find((e) => e.id === id);

// Handlers are recreated when their dependencies change, so always call the
// ones from App's latest render, as the real canvas and dialogs would.
const canvas = () => captured.canvas;
const dialogs = () => captured.dialogs;

let startupStats = null;

async function renderApp() {
  render(
    <I18nProvider>
      <App />
    </I18nProvider>
  );
  // Let the startup work settle before seeding the canvas, so nothing it
  // does afterwards replaces the seed. The config load applies schema, stats
  // and capabilities in one synchronous block, and the mock returns a fresh
  // object per call, so seeing this render's stats object in the store proves
  // that block ran rather than that App mounted.
  await waitFor(() => expect(api.getGraphStats).toHaveBeenCalled());
  startupStats = await api.getGraphStats.mock.results[0].value;
  await waitFor(() => expect(store().stats).toBe(startupStats));
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  // The barrier above keys on the first run's stats. A second startup run
  // (a dependency change, or the error path refetching stats) could land after
  // the seed and replace it, so require that startup settled on exactly one.
  expect(api.getGraphStats).toHaveBeenCalledTimes(1);
  expect(store().stats).toBe(startupStats);
  await act(async () => {
    store().updateVisualization([NODE_A, NODE_B], [EDGE_1]);
  });
  expect(nodeIds()).toEqual(['a', 'b']);
}

import referenceUrlGate from '../../../docs/fixtures/reference_url_gate.json';
import { trimReferenceTarget } from '@community-graph/ui-graph-canvas';

describe('App handler wiring', () => {
  beforeEach(() => {
    window.localStorage.clear();
    store().clearVisualization();
    store().setEditingNode(null);
    store().setEditingEdge(null);
    captured.canvas = null;
    captured.dialogs = null;
    captured.desktop = null;
    captured.syncHandlersRef = null;
    captured.template = null;
    captured.captureBarrier = null;
    captured.captureCalls = 0;
    startupStats = null;
    vi.clearAllMocks();
    vi.spyOn(console, 'error').mockImplementation(() => {});
  });

  afterEach(async () => {
    // renderApp's check runs once, right after startup settles; a second
    // startup run that begins later would land mid-test and replace the seed.
    // Only App's config load fetches stats, so give any such late run time to
    // start, then require that the test ended on the one startup run.
    try {
      if (startupStats) {
        await act(async () => {
          await new Promise((resolve) => setTimeout(resolve, 50));
        });
        expect(api.getGraphStats).toHaveBeenCalledTimes(1);
        expect(store().stats).toBe(startupStats);
      }
    } finally {
      vi.restoreAllMocks();
    }
  });

  it('refreshes write access on session switches and ignores stale responses', async () => {
    api.getUiCapabilities.mockResolvedValue({ can_write: true });
    await renderApp();
    expect(store().canWrite).toBe(true);
    let resolveOld;
    api.getUiCapabilities.mockImplementation((id) => {
      if (id === '8244-1742-3391-0057')
        return new Promise((resolve) => {
          resolveOld = resolve;
        });
      return Promise.resolve({ can_write: false });
    });
    act(() => captured.desktop.onSelectSession('8244-1742-3391-0057'));
    await act(async () => canvas().onSaveView({ nodes: [], edges: [] }));
    await waitFor(() => expect(resolveOld).toBeDefined());
    expect(store().canWrite).toBe(null);
    act(() => captured.desktop.onSelectSession('8244-1742-3391-0058'));
    await act(async () => canvas().onSaveView({ nodes: [], edges: [] }));
    await waitFor(() => expect(store().canWrite).toBe(false));
    await act(async () => resolveOld({ can_write: true }));
    expect(store().canWrite).toBe(false);
    api.getUiCapabilities.mockReset().mockResolvedValue({ llm_available: false });
  });

  it('updates empty-canvas visibility when canvas-only content changes', async () => {
    api.getPresentation.mockResolvedValueOnce({ title: 'Test', first_run_guide: false });
    await renderApp();
    act(() => store().clearVisualization());
    await waitFor(() => expect(captured.emptyCanvas?.canvasEmpty).toBe(true));
    act(() => canvas().onCanvasAnnotationsChange(true));
    expect(captured.emptyCanvas.canvasEmpty).toBe(false);
    act(() => canvas().onCanvasAnnotationsChange(false));
    expect(captured.emptyCanvas.canvasEmpty).toBe(true);
  });

  it('previews and resets the selected node, and discards drafts on selection and session switches', async () => {
    const send = vi.spyOn(SessionSyncClient.prototype, 'sendOps').mockImplementation(() => {});
    await renderApp();
    act(() => canvas().onSaveView({ nodes: [] }));
    act(() => canvas().onAppearance('a'));
    fireEvent.change(screen.getByLabelText(en.node_appearance.scale), { target: { value: '2' } });
    expect(canvas().shapeOverrides.a.inline.scale).toBe(2);
    expect(store().shapeOverrides.a).toBeUndefined();
    fireEvent.click(screen.getByRole('button', { name: en.node_appearance.reset }));
    expect(canvas().shapeOverrides.a).toEqual({ builtin: true });
    fireEvent.click(screen.getByRole('button', { name: en.node_appearance.apply }));
    expect(send.mock.calls[0][0][0]).toEqual(
      expect.objectContaining({ node_id: 'a', selection: { builtin: true } })
    );
    act(() => canvas().onSelectionChange([{ id: 'b', type: 'custom', data: NODE_B }]));
    expect(screen.queryByRole('complementary', { name: en.node_appearance.title })).toBeNull();
    expect(canvas().shapeOverrides.b).toBeUndefined();
    act(() => canvas().onAppearance('b'));
    fireEvent.change(screen.getByLabelText(en.node_appearance.scale), { target: { value: '3' } });
    expect(canvas().shapeOverrides.b.inline.scale).toBe(3);
    act(() => captured.desktop.onSelectSession('8244-1742-3391-0058'));
    await act(async () => canvas().onSaveView({ nodes: [], edges: [] }));
    expect(screen.queryByRole('complementary', { name: en.node_appearance.title })).toBeNull();
    expect(canvas().shapeOverrides.b).toBeUndefined();
    expect(send).toHaveBeenCalledTimes(1);
  });

  it.each(
    ['node', 'type'].flatMap((scope) => [
      [scope, 'none'],
      [scope, 'edited'],
      [scope, 'reconnect'],
    ])
  )(
    'sends one appearance operation for %s at the dialog revision (after apply: %s)',
    async (scope, after) => {
      const edited = after !== 'none';
      const send = vi.spyOn(SessionSyncClient.prototype, 'sendOps').mockImplementation(() => {});
      await renderApp();
      act(() => canvas().onSaveView({ nodes: [] }));
      act(() => canvas().onAppearance('a'));
      expect(screen.getByTestId('graph-canvas-stub').parentElement.hasAttribute('inert')).toBe(
        false
      );
      if (scope === 'type') {
        fireEvent.click(screen.getByRole('tab', { name: en.node_appearance.apply }));
        fireEvent.click(screen.getByLabelText(en.node_appearance.scope_type));
      }
      fireEvent.click(screen.getByRole('button', { name: en.node_appearance.apply }));
      expect(send).toHaveBeenCalledTimes(1);
      expect(send.mock.calls[0][0]).toEqual([
        expect.objectContaining({
          op: scope === 'node' ? 'node_shape_set' : 'type_shape_set',
          selection: { builtin: true },
          base_revision: 0,
          ...(scope === 'node'
            ? { node_id: 'a' }
            : { type: 'Actor', clear_node_id: 'a', clear_base_revision: 0 }),
        }),
      ]);
      fireEvent.click(screen.getByRole('button', { name: en.node_appearance.apply }));
      expect(
        screen
          .getByRole('complementary', { name: en.node_appearance.title })
          .querySelector('[role="alert"]')
      ).toBeTruthy();
      expect(send).toHaveBeenCalledTimes(1);
      if (edited) {
        fireEvent.click(screen.getByRole('tab', { name: en.node_appearance.shape }));
        fireEvent.change(screen.getByLabelText(en.node_appearance.scale), {
          target: { value: '2' },
        });
      }
      const op = send.mock.calls[0][0][0];
      const acknowledged = {
        ...op,
        revisions: scope === 'node' ? { 'node:a': 1 } : { 'type:Actor': 1, 'node:a': 1 },
      };
      // A reconnect settles the write before its reload reaches the store.
      const meta = { ownAppearance: true, sessionId: canvas().sessionKey };
      meta.applyBaseline = () => {
        if (after !== 'reconnect') meta.currentAppearance = acknowledged;
        return false;
      };
      await act(async () => captured.syncHandlersRef.current.onRemoteOps([acknowledged], meta));
      const revision = after === 'reconnect' ? 0 : 1;
      await waitFor(() =>
        expect(
          screen
            .queryByRole('complementary', { name: en.node_appearance.title })
            ?.querySelector('[role="alert"]') ?? null
        ).toBeNull()
      );
      expect(store().shapeRevisions[scope === 'node' ? 'node:a' : 'type:Actor'] || 0).toBe(
        revision
      );
      if (edited) {
        expect(screen.getByLabelText(en.node_appearance.scale)).toHaveValue(2);
        if (after === 'reconnect') {
          // The dialog builds on its own write, so it waits for the reload.
          fireEvent.click(screen.getByRole('button', { name: en.node_appearance.apply }));
          expect(
            screen
              .getByRole('complementary', { name: en.node_appearance.title })
              .querySelector('[role="alert"]')
          ).toBeTruthy();
          act(() => useGraphStore.setState({ shapeRevisions: acknowledged.revisions }));
        }
        fireEvent.click(screen.getByRole('button', { name: en.node_appearance.apply }));
        expect(
          screen
            .getByRole('complementary', { name: en.node_appearance.title })
            .querySelector('[role="alert"]')
        ).toBeNull();
        expect(send).toHaveBeenCalledTimes(2);
        expect(send.mock.calls[1][0][0]).toEqual(
          expect.objectContaining({
            base_revision: 1,
            selection: { inline: expect.objectContaining({ scale: 2 }) },
          })
        );
      } else {
        expect(screen.queryByRole('complementary', { name: en.node_appearance.title })).toBeNull();
      }
    }
  );

  it.each([false, true])(
    'scopes a refused appearance write to its dialog (reopened: %s)',
    async (reopened) => {
      const send = vi.spyOn(SessionSyncClient.prototype, 'sendOps').mockImplementation(() => {});
      await renderApp();
      act(() => canvas().onSaveView({ nodes: [] }));
      act(() => canvas().onAppearance('a'));
      fireEvent.click(screen.getByRole('button', { name: en.node_appearance.apply }));
      const op = send.mock.calls[0][0][0];
      api.getSession.mockResolvedValueOnce({
        state: {},
        resolved: { nodes: [NODE_A, NODE_B], edges: [EDGE_1] },
        roster: [],
      });
      if (reopened) {
        fireEvent.keyDown(screen.getByRole('complementary', { name: en.node_appearance.title }), {
          key: 'Escape',
        });
        act(() => canvas().onAppearance('b'));
      }
      await act(async () =>
        captured.syncHandlersRef.current.onDropped([op], 409, {
          detail: { error: 'shape_revision_conflict' },
        })
      );
      if (reopened) {
        expect(
          screen
            .getByRole('complementary', { name: en.node_appearance.title })
            .querySelector('[role="alert"]')
        ).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: en.node_appearance.apply }));
        expect(send).toHaveBeenCalledTimes(2);
        expect(send.mock.calls[1][0][0].node_id).toBe('b');
      } else {
        expect(
          screen
            .getByRole('complementary', { name: en.node_appearance.title })
            .querySelector('[role="alert"]')
        ).toBeTruthy();
        // A reload (or a collaborator's write) moving the revision past the
        // open dialog keeps Apply refused; reopening builds on the new state.
        act(() => useGraphStore.setState({ shapeRevisions: { 'node:a': 1 } }));
        fireEvent.click(screen.getByRole('button', { name: en.node_appearance.apply }));
        expect(
          screen
            .getByRole('complementary', { name: en.node_appearance.title })
            .querySelector('[role="alert"]')
        ).toBeTruthy();
        expect(send).toHaveBeenCalledTimes(1);
        fireEvent.keyDown(screen.getByRole('complementary', { name: en.node_appearance.title }), {
          key: 'Escape',
        });
        act(() => canvas().onAppearance('a'));
        fireEvent.click(screen.getByRole('button', { name: en.node_appearance.apply }));
        expect(send).toHaveBeenCalledTimes(2);
        expect(send.mock.calls[1][0][0].base_revision).toBe(1);
      }
    }
  );

  it('holds autosave until an attribution-only broadcast is drawn on the canvas', async () => {
    await renderApp();
    act(() => canvas().onSaveView({ nodes: [] }));
    const drawnAtRelease = [];
    vi.spyOn(SessionSyncClient.prototype, 'holdLayoutSave').mockImplementationOnce(
      () => () =>
        drawnAtRelease.push(
          (canvas().remoteAnnotationOps || []).some((op) => op.action === 'attribution')
        )
    );
    const attribution = { id: 'g1', updated_by: 'Ada' };
    const meta = {
      sessionId: canvas().sessionKey,
      applyBaseline: () => {
        captured.syncHandlersRef.current.onAnnotationAttribution(attribution);
        return false;
      },
    };
    await act(async () =>
      captured.syncHandlersRef.current.onRemoteOps(
        [{ op: 'annotation_updated', annotation: attribution }],
        meta
      )
    );
    await waitFor(() => expect(drawnAtRelease).toEqual([true]));
  });

  it('refuses a node gone from the store inside the dialog and guards double Escape', async () => {
    const send = vi.spyOn(SessionSyncClient.prototype, 'sendOps');
    await renderApp();
    fireEvent.keyDown(document, { key: 'Escape' });
    act(() => canvas().onAppearance('a'));
    const nodes = store().nodes;
    act(() => useGraphStore.setState({ nodes: nodes.filter((node) => node.id !== 'a') }));
    fireEvent.click(screen.getByRole('button', { name: en.node_appearance.apply }));
    expect(
      screen
        .getByRole('complementary', { name: en.node_appearance.title })
        .querySelector('[role="alert"]')
    ).toBeTruthy();
    expect(send).not.toHaveBeenCalled();
    act(() => useGraphStore.setState({ nodes }));
    fireEvent.keyDown(screen.getByRole('complementary', { name: en.node_appearance.title }), {
      key: 'Escape',
    });
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(nodeIds()).toEqual(['a', 'b']);
    expect(screen.getByTestId('graph-canvas-stub').parentElement.hasAttribute('inert')).toBe(false);
  });

  it.each([
    ['share', en.header.share],
    ['menu', en.header.menu],
  ])('dismisses the header %s without counting Escape toward clearing', async (_, label) => {
    await renderApp();
    fireEvent.keyDown(document, { key: 'Escape' });
    fireEvent.click(screen.getByRole('button', { name: label }));
    expect(document.querySelector('[data-header-surface-open]')).toBeTruthy();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(document.querySelector('[data-header-surface-open]')).toBeNull();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(nodeIds()).toEqual(['a', 'b']);
    expect(screen.queryByText(en.clear_confirm.confirm)).toBeNull();
  });

  it('guards double Escape while the template dialog is open and releases it on close', async () => {
    await renderApp();
    // The session is stored, so the clear goes to it as an op (D15).
    const send = vi.spyOn(SessionSyncClient.prototype, 'sendMembership');
    act(() => canvas().onSaveSelectionAsTemplate([]));
    fireEvent.keyDown(document, { key: 'Escape' });
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(send).not.toHaveBeenCalled();
    act(() => captured.template.onClose());
    fireEvent.keyDown(document, { key: 'Escape' });
    fireEvent.keyDown(document, { key: 'Escape' });
    // Clearing always asks first; nothing leaves until the user confirms.
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(
      within(screen.getByRole('dialog')).getByRole('button', { name: en.clear_confirm.confirm })
    );
    expect(send).toHaveBeenCalledWith('nodes_replaced', [], expect.anything());
  });

  it('presents a read-only canvas under its title and leaves on Escape without clearing', async () => {
    api.getGraphStats.mockResolvedValueOnce({
      total_nodes: 0,
      total_edges: 0,
      federation: { local_graph_name: 'Policy map' },
    });
    await renderApp();
    fireEvent.click(screen.getByRole('button', { name: en.header.menu }));
    fireEvent.click(screen.getByRole('menuitem', { name: en.presentation.enter }));
    await waitFor(() => expect(canvas().readOnly).toBe(true));
    expect(canvas().onNodeDoubleClick).toBeUndefined();
    expect(screen.getByRole('heading', { name: 'Policy map' })).toBeTruthy();

    fireEvent.keyDown(document, { key: 'Escape' });
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(canvas().readOnly).toBe(false);
    expect(screen.queryByRole('heading', { name: 'Policy map' })).toBeNull();
    expect(nodeIds()).toEqual(['a', 'b']);
  });

  it('aborts a template insertion before capture when the session changes during readiness', async () => {
    await renderApp();
    act(() => canvas().onSaveView({ nodes: [] }));
    let releaseReady;
    vi.spyOn(SessionSyncClient.prototype, 'whenReady').mockImplementationOnce(
      () => new Promise((resolve) => (releaseReady = resolve))
    );
    const insert = captured.registry.get('template:insert').execute({}, { template_id: 't1' });
    const rejected = expect(insert).rejects.toThrow('Session is no longer available');
    const target = '8244-1742-3391-0057';
    act(() => captured.desktop.onSelectSession(target));
    await act(async () => canvas().onSaveView({ nodes: [], edges: [] }));
    await waitFor(() => expect(canvas().sessionKey).toBe(target));
    const signal = canvas().saveViewSignal;
    const captureCalls = captured.captureCalls;
    captured.captureBarrier = Promise.resolve();
    await act(async () => {
      releaseReady();
      await rejected;
    });
    expect(canvas().saveViewSignal).toBe(signal);
    expect(captured.captureCalls).toBe(captureCalls);
    expect(api.insertTemplate).not.toHaveBeenCalled();
  });

  it('does not reconnect the old session when template preparation finishes after a switch', async () => {
    await renderApp();
    act(() => canvas().onSaveView({ nodes: [] }));
    await waitFor(() =>
      expect(
        FakeEventSource.instances.some((stream) => stream.url.includes('/api/sessions/'))
      ).toBe(true)
    );
    let releaseCapture;
    captured.captureBarrier = new Promise((resolve) => {
      releaseCapture = resolve;
    });
    const oldSession = canvas().sessionKey;
    act(() => canvas().onSaveSelectionAsTemplate([]));
    const preparation = captured.template.prepare();
    const target = '8244-1742-3391-0057';
    act(() => captured.desktop.onSelectSession(target));
    await act(async () => {
      await canvas().onSaveView({ nodes: [], edges: [] });
    });
    await waitFor(() => expect(canvas().sessionKey).toBe(target));
    const targetStream = FakeEventSource.instances
      .filter((stream) => stream.url.includes(target))
      .at(-1);
    const close = vi.spyOn(targetStream, 'close');
    await act(async () => {
      releaseCapture();
      await Promise.resolve();
    });
    const rejected = expect(preparation).rejects.toThrow();
    await act(async () => {
      await canvas().onSaveView({ nodes: [], edges: [] });
      await rejected;
    });
    expect(close).not.toHaveBeenCalled();
    expect(
      FakeEventSource.instances.filter((stream) => stream.url.includes('/api/sessions/')).at(-1)
    ).toBe(targetStream);
    expect(api.getSession).not.toHaveBeenCalledWith(oldSession, { resolve: true });
  });

  it.each([false, true])(
    'prepares the stored session for templates (edited: %s)',
    async (edited) => {
      await renderApp();
      if (!edited) act(() => store().clearVisualization());
      act(() => canvas().onSaveSelectionAsTemplate([]));
      const preparation = captured.template.prepare();
      await act(async () => {
        await Promise.resolve();
        await canvas().onSaveView({ nodes: [], edges: [] });
      });
      const source = await preparation;
      // Stored on create (D15), an unedited session is read like an edited one.
      expect(source).toMatchObject({ id: canvas().sessionKey });
      expect(api.getSession).toHaveBeenCalledWith(canvas().sessionKey, { resolve: true });
      act(() => captured.template.onClose());
      expect(screen.queryByRole('dialog')).toBeNull();
    }
  );

  it('closes the template dialog when the active session changes', async () => {
    await renderApp();
    act(() => canvas().onSaveSelectionAsTemplate([NODE_A]));
    expect(captured.template.selected).toEqual([{ id: 'a', annotation: false }]);
    expect(screen.getByRole('dialog')).toBeTruthy();
    act(() => captured.desktop.onSelectSession('8244-1742-3391-0057'));
    await act(async () => {
      await canvas().onSaveView({ nodes: [], edges: [] });
    });
    await waitFor(() => expect(canvas().sessionKey).toBe('8244-1742-3391-0057'));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('keeps a newly opened template dialog when an earlier save completes', async () => {
    await renderApp();
    act(() => canvas().onSaveSelectionAsTemplate([]));
    const firstSave = captured.template.onSaved;
    act(() => captured.template.onClose());
    act(() => canvas().onSaveSelectionAsTemplate([NODE_A]));
    act(() => firstSave({ nodes: 1, edges: 0, annotations: 0 }));
    expect(screen.getByRole('dialog')).toBeTruthy();
    expect(captured.template.selected).toEqual([{ id: 'a', annotation: false }]);

    const secondSave = captured.template.onSaved;
    const target = '8244-1742-3391-0057';
    act(() => captured.desktop.onSelectSession(target));
    await act(async () => {
      await canvas().onSaveView({ nodes: [], edges: [] });
    });
    await waitFor(() => expect(canvas().sessionKey).toBe(target));
    act(() => canvas().onSaveSelectionAsTemplate([]));
    act(() => secondSave({ nodes: 1, edges: 0, annotations: 0 }));
    expect(screen.getByRole('dialog')).toBeTruthy();
    expect(captured.template.sessionId).toBe(target);
    act(() => captured.template.onSaved({ nodes: 0, edges: 0, annotations: 0 }));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('routes a viewport summon through the sync handlers to the canvas and Return notice', async () => {
    await renderApp();
    const previousViewport = { x: 100, y: 200, zoom: 2 };
    const bounds = { x: 400, y: 500, width: 600, height: 300 };
    const message = en.summon.notice.replace('{name}', 'Planner');
    expect(screen.queryByText(message)).toBeNull();

    await act(async () => {
      canvas().onViewportChange(previousViewport);
      // The sync client delivers the normalized viewport_summoned event.
      captured.syncHandlersRef.current.onViewportSummoned({
        sessionId: canvas().sessionKey,
        summonedBy: 'Planner',
        bounds,
      });
    });

    expect(canvas().viewportRequest.bounds).toEqual(bounds);
    expect(screen.getByRole('status')).toHaveTextContent(message);
    fireEvent.click(screen.getByRole('button', { name: en.summon.return }));
    expect(canvas().viewportRequest.viewport).toEqual(previousViewport);
    expect(screen.queryByText(message)).toBeNull();
  });

  it('gives DesktopShell a summon action that sends the current visible bounds', async () => {
    await renderApp();
    const container = screen.getByTestId('graph-canvas-stub').parentElement;
    vi.spyOn(container, 'getBoundingClientRect').mockReturnValue({ width: 800, height: 600 });

    await act(async () => {
      canvas().onViewportChange({ x: -200, y: -100, zoom: 2 });
      await captured.desktop.onSummonEveryone();
    });

    expect(api.summonSessionViewport).toHaveBeenCalledTimes(1);
    expect(api.summonSessionViewport).toHaveBeenCalledWith(canvas().sessionKey, 'client-test', {
      x: 100,
      y: 50,
      width: 400,
      height: 300,
    });
  });

  it('draws a frame against the camera a summon moved it to after drawing began', async () => {
    const send = vi.spyOn(SessionSyncClient.prototype, 'sendOps').mockImplementation(() => {});
    await renderApp();
    act(() => canvas().onViewportChange({ x: 0, y: 0, zoom: 1 }));
    act(() => captured.desktop.onOpenFrames());
    fireEvent.click(screen.getByRole('button', { name: en.frames.draw }));
    act(() => canvas().onViewportChange({ x: 10, y: 20, zoom: 2 }));

    // jsdom has no PointerEvent: a plain event carrying the fields read.
    const overlay = screen.getByRole('application');
    for (const [type, clientX, clientY] of [
      ['pointerdown', 210, 120],
      ['pointerup', 10, 20],
    ]) {
      const event = new Event(type, { bubbles: true });
      Object.assign(event, { button: 0, pointerId: 1, clientX, clientY });
      act(() => overlay.dispatchEvent(event));
    }
    expect(send).toHaveBeenCalledWith([
      {
        op: 'frame_upserted',
        frame: expect.objectContaining({ area: { x: 0, y: 0, width: 100, height: 50 } }),
      },
    ]);
  });

  it('lets Escape end drawing and close the frames panel without asking to clear', async () => {
    await renderApp();
    act(() => captured.desktop.onOpenFrames());
    fireEvent.click(screen.getByRole('button', { name: en.frames.draw }));
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('application')).toBeNull();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('heading', { name: en.frames.title })).toBeNull();
    expect(screen.queryByRole('dialog')).toBeNull();
    // Closed, the panel no longer holds off the double-Escape clear.
    fireEvent.keyDown(document, { key: 'Escape' });
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(
      within(screen.getByRole('dialog')).getByRole('button', { name: en.clear_confirm.confirm })
    ).toBeTruthy();
  });

  it('drops the draw overlay and the Escape hold once the window turns mobile', async () => {
    const listeners = [];
    vi.stubGlobal('matchMedia', (query) => ({
      matches: false,
      addEventListener: (_type, listener) => listeners.push({ query, listener }),
      removeEventListener: () => {},
    }));
    try {
      await renderApp();
      act(() => captured.desktop.onOpenFrames());
      fireEvent.click(screen.getByRole('button', { name: en.frames.draw }));
      act(() =>
        listeners.forEach(({ query, listener }) =>
          listener({ matches: query === '(max-width: 768px)' })
        )
      );
      expect(screen.queryByRole('application')).toBeNull();
      fireEvent.keyDown(document, { key: 'Escape' });
      fireEvent.keyDown(document, { key: 'Escape' });
      expect(
        within(screen.getByRole('dialog')).getByRole('button', { name: en.clear_confirm.confirm })
      ).toBeTruthy();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('lets the Escape that ends in-window presentation leave frame drawing on', async () => {
    await renderApp();
    act(() => captured.desktop.onOpenFrames());
    fireEvent.click(screen.getByRole('button', { name: en.frames.draw }));
    await act(async () => captured.desktop.onEnterFullscreen());
    expect(screen.queryByRole('application')).toBeNull();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.getByRole('application')).toBeTruthy();
    expect(screen.getByRole('button', { name: en.frames.cancel_draw })).toBeTruthy();
  });

  it('handleEdit opens the agent editor with the subscription fetched from the API', async () => {
    const subscription = { id: 'sub', type: 'EventSubscription', name: 'Sub' };
    await renderApp();
    api.getNodeDetails.mockResolvedValueOnce({ success: true, node: subscription });
    const agent = { id: 'ag', type: 'Agent', name: 'Ag', metadata: { subscription_id: 'sub' } };

    await act(async () => {
      await canvas().onEdit('ag', agent);
    });

    expect(api.getNodeDetails).toHaveBeenCalledWith('sub');
    expect(dialogs().dialogs.showAgentDialog).toBe(true);
    expect(dialogs().dialogs.editingAgentData).toEqual({ agent, subscription });
  });

  it('handleNodeUpdate persists the edit, patches the canvas and closes the node editor', async () => {
    await renderApp();
    await act(async () => {
      await canvas().onEdit('a', NODE_A);
    });
    expect(store().editingNode).toEqual({ id: 'a', data: NODE_A });

    await act(async () => {
      await dialogs().onNodeUpdate('a', { name: 'A2' });
    });

    expect(api.updateNode).toHaveBeenCalledWith('a', { name: 'A2' });
    expect(findNode('a').name).toBe('A2');
    expect(store().editingNode).toBeNull();
  });

  it('handleSaveSubscription closes the subscription editor once the update lands', async () => {
    await renderApp();
    const subscription = { id: 'sub', type: 'EventSubscription', name: 'Sub' };
    await act(async () => {
      await canvas().onEdit('sub', subscription);
    });
    expect(dialogs().dialogs.editingSubscriptionData).toEqual(subscription);

    await act(async () => {
      await dialogs().onSaveSubscription({ id: 'sub', updates: { name: 'Sub2' } });
    });

    expect(api.updateNode).toHaveBeenCalledWith('sub', { name: 'Sub2' });
    expect(dialogs().dialogs.editingSubscriptionData).toBeNull();
  });

  it('handleSaveAgent persists both the agent and its subscription on an update', async () => {
    await renderApp();

    await act(async () => {
      await dialogs().onSaveAgent({
        agentId: 'ag',
        agentUpdates: { name: 'Ag2' },
        subscriptionId: 'sub',
        subscriptionUpdates: { name: 'Sub2' },
      });
    });

    expect(api.updateNode.mock.calls).toEqual([
      ['ag', { name: 'Ag2' }],
      ['sub', { name: 'Sub2' }],
    ]);
  });

  it.each([
    ['onSaveSkill', { type: 'Skill', name: 'New skill' }],
    ['onSaveSubscription', { type: 'EventSubscription', name: 'New sub' }],
    ['onSaveAKC', { type: 'ActiveKnowledgeCollection', name: 'New collection' }],
  ])('%s draws the created node under the id the server assigned', async (handler, data) => {
    await renderApp();
    api.addNodes.mockResolvedValueOnce({ success: true, added_node_ids: ['created-1'] });

    await act(async () => {
      await dialogs()[handler](data);
    });

    expect(api.addNodes).toHaveBeenCalledWith([data], []);
    // Drawn from the session's broadcast of the add.
    await waitFor(() =>
      expect(findNode('created-1')).toMatchObject({ type: data.type, name: data.name })
    );
  });

  it.each([
    ['Actor', 'onNodeCreated'],
    ['EventSubscription', 'onSaveSubscription'],
    ['ActiveKnowledgeCollection', 'onSaveAKC'],
  ])(
    'a %s dropped from the toolbar is drawn at the drop point, also on a retry',
    async (type, handler) => {
      await renderApp();
      const data = { type, name: 'Dropped' };
      api.addNodes
        .mockRejectedValueOnce(new Error('offline'))
        .mockResolvedValue({ success: true, added_node_ids: ['dropped-1'] });

      act(() => canvas().onDropCreateNode(type, { x: 120, y: -40 }));
      // The first save fails and the dialog stays open; the retry succeeds.
      await act(async () => {
        await dialogs()
          [handler](data)
          .catch(() => {});
      });
      await act(async () => {
        await dialogs()[handler](data);
      });

      // The position is the canvas's alone; the server is sent the node as entered.
      expect(api.addNodes).toHaveBeenCalledWith([data], []);
      await waitFor(() =>
        expect(findNode('dropped-1')?._savedPosition).toEqual({ x: 120, y: -40 })
      );
    }
  );

  it('does not place a toolbar-created node at an earlier abandoned drop point', async () => {
    await renderApp();
    api.addNodes.mockResolvedValue({ success: true, added_node_ids: ['clicked-1'] });

    act(() => canvas().onDropCreateNode('Actor', { x: 120, y: -40 }));
    act(() => captured.desktop.onCreateNodeForType('Actor'));
    expect(dialogs().dialogs.createNodeType).toBe('Actor');
    await act(async () => {
      await dialogs().onNodeCreated({ type: 'Actor', name: 'Clicked' });
    });

    await waitFor(() => expect(findNode('clicked-1')).toBeTruthy());
    expect(findNode('clicked-1')._savedPosition).toBeUndefined();
  });

  it('handleEdgeUpdate persists the edge edit and applies it to the canvas edge', async () => {
    await renderApp();
    await act(async () => {
      canvas().onEditEdge('e1', {});
    });
    expect(store().editingEdge).toMatchObject({ id: 'e1' });

    await act(async () => {
      await dialogs().onEdgeUpdate({ label: 'new' });
    });

    expect(api.updateEdge).toHaveBeenCalledWith('e1', { label: 'new' });
    expect(findEdge('e1').label).toBe('new');
    expect(store().editingEdge).toBeNull();
  });

  it('handleExpand fetches the neighbours of the given node and draws them', async () => {
    await renderApp();
    const neighbour = { id: 'n1', type: 'Actor', name: 'N1' };
    api.getRelatedNodes.mockResolvedValueOnce({
      nodes: [neighbour],
      edges: [{ id: 'en', source: 'b', target: 'n1', type: 'RELATES_TO' }],
    });

    await act(async () => {
      await canvas().onExpand('b');
    });

    expect(api.getRelatedNodes).toHaveBeenCalledWith('b', { depth: 1 });
    await waitFor(() => expect(nodeIds()).toContain('n1'));
    expect(findEdge('en')).toBeTruthy();
  });

  it('handleConnect creates the edge between the dragged endpoints and draws it', async () => {
    await renderApp();
    api.addEdge.mockResolvedValueOnce({
      success: true,
      edge: { id: 'e2', source: 'b', target: 'a', type: 'RELATES_TO' },
    });

    await act(async () => {
      await canvas().onConnect({ source: 'b', target: 'a' });
    });

    expect(api.addEdge).toHaveBeenCalledWith('b', 'a');
    expect(findEdge('e2')).toMatchObject({ source: 'b', target: 'a' });
  });

  it('handleDeleteEdge deletes the given edge in the API and on the canvas', async () => {
    await renderApp();

    await act(async () => {
      await canvas().onDeleteEdge('e1');
    });

    expect(api.deleteEdge).toHaveBeenCalledWith('e1');
    expect(findEdge('e1')).toBeUndefined();
  });

  it('handleSetEdgeType retypes the given edge in the API and on the canvas', async () => {
    await renderApp();

    await act(async () => {
      await canvas().onSetEdgeType('e1', 'OWNS');
    });

    expect(api.updateEdge).toHaveBeenCalledWith('e1', { type: 'OWNS' });
    expect(findEdge('e1').type).toBe('OWNS');
  });

  it.each(['drawer', 'connect dialog', 'new session'])(
    '%s still opens an empty session on 404 without a missing-link notice',
    async (path) => {
      await renderApp();
      const previousSession = canvas().sessionKey;
      const target = '8244-1742-3391-0057';
      api.getSession.mockRejectedValueOnce(Object.assign(new Error('not found'), { status: 404 }));

      await act(async () => {
        if (path === 'drawer') captured.desktop.onSelectSession(target);
        else if (path === 'connect dialog') dialogs().onConnectSession(target);
        else captured.desktop.onNewSession();
      });
      expect(api.getSession).not.toHaveBeenCalled();
      expect(canvas().sessionKey).toBe(previousSession);
      expect(nodeIds()).toEqual(['a', 'b']);

      // Complete the outgoing board's snapshot before the queued switch.
      await act(async () => {
        await canvas().onSaveView({ nodes: [], edges: [] });
      });

      const nextSession =
        path === 'new session'
          ? api.generateVisualizationSessionId.mock.results.at(-1).value
          : target;
      expect(api.getSession).toHaveBeenCalledWith(nextSession, { resolve: true });
      expect(canvas().sessionKey).toBe(nextSession);
      expect(canvas().sessionKey).not.toBe(previousSession);
      expect(new URL(window.location.href).searchParams.get('session')).toBe(nextSession);
      expect(nodeIds()).toEqual([]);
      expect(store().edges).toEqual([]);
      expect(screen.queryByText(en.sessions.link_not_found)).toBeNull();
      expect(screen.queryByRole('alert')).toBeNull();
      if (path === 'new session') {
        expect(screen.getByRole('status')).toHaveTextContent(en.sessions.new_session_started);
      }
    }
  );

  // ── Reference tiles ────────────────────────────────────────────────────
  // The host is the THIRD place the reference URL gate is applied — the
  // backend decides what may be stored, the canvas what it may draw as
  // clickable, and this is the call that actually hands a string to the
  // browser. It was the only one of the three with no test.
  describe('onReferenceOpen', () => {
    let openSpy;

    beforeEach(() => {
      openSpy = vi.spyOn(window, 'open').mockReturnValue(null);
    });

    afterEach(() => {
      openSpy.mockRestore();
    });

    it('opens a safe url target in a new tab with noopener,noreferrer', async () => {
      await renderApp();
      await act(async () => {
        await canvas().onReferenceOpen({
          targetKind: 'url',
          target: 'https://example.org/handbook',
        });
      });
      expect(openSpy).toHaveBeenCalledWith(
        'https://example.org/handbook',
        '_blank',
        'noopener,noreferrer'
      );
    });

    // Round 4 of the review loop: `isSafeReferenceUrl` trims internally with
    // the gate's own whitespace set, so handing it a raw value made it approve
    // one string while `window.open` received another. U+0085 is the one
    // character in that set `String.prototype.trim()` does not strip, and the
    // shared fixture lists a U+0085-padded address under `accept` — so this is
    // declared-valid stored input, not an edge case. Untrimmed, the browser
    // cannot parse it as absolute and resolves it against the app's own
    // origin, sending the user to a 404 on their own host from a tile that
    // reads, announces and behaves as live.
    //
    // Driven off the fixture's `accept` list rather than a literal, and
    // asserting the exact argument, because the previous tests here padded
    // with an ASCII space, which `.trim()` handles — so they were green either
    // way.
    it.each(referenceUrlGate.accept.filter((v) => v !== v.trim() || /[\u0085\ufeff]/.test(v)))(
      'opens the trimmed form of the fixture-accepted target %j',
      async (target) => {
        await renderApp();
        await act(async () => {
          await canvas().onReferenceOpen({ targetKind: 'url', target });
        });
        expect(openSpy).toHaveBeenCalledTimes(1);
        const [opened] = openSpy.mock.calls[0];
        expect(opened).toBe(trimReferenceTarget(target));
        // The real assertion: what was opened must be an absolute http(s) URL,
        // not something a browser resolves against this app's origin.
        expect(new URL(opened, 'https://app.invalid/graph').origin).not.toBe('https://app.invalid');
      }
    );

    it.each([
      'javascript:alert(1)',
      'JavaScript:alert(1)',
      'data:text/html,<script>alert(1)</script>',
      'file:///etc/passwd',
      'vbscript:msgbox(1)',
      '//evil.example/x',
      '/admin',
      'http:///path',
      'https://trusted.example@evil.example/',
      'https://user:pw@example.org/x',
      'https://user%40trusted.example@evil.example/',
      '\thttps://example.org/x',
      'https://example.org/x\n',
      // C0 controls also stay refused at an end.
      '\u0001https://example.org/x',
      'https://example.org/x\u0008',
      'https://example.org/x\u000e',
      '\u001fhttps://example.org/x',
    ])('never opens the unsafe target %j', async (target) => {
      await renderApp();
      await act(async () => {
        await canvas().onReferenceOpen({ targetKind: 'url', target });
      });
      expect(openSpy).not.toHaveBeenCalled();
    });

    it('fetches, adds and focuses a resource target', async () => {
      await renderApp();
      api.getNodeDetails.mockImplementationOnce(async (id) => ({
        success: true,
        node: { id, type: 'Resource', name: 'Method guide' },
        edges: [],
      }));
      await act(async () => {
        await canvas().onReferenceOpen({ targetKind: 'resource', target: 'res-1' });
      });
      expect(api.getNodeDetails).toHaveBeenCalledWith('res-1');
      await waitFor(() => expect(store().focusNodeId).toBe('res-1'));
      expect(nodeIds()).toContain('res-1');
    });

    it('does not add anything when a resource target cannot be fetched', async () => {
      await renderApp();
      const before = nodeIds();
      api.getNodeDetails.mockImplementationOnce(async () => {
        throw new Error('gone');
      });
      await act(async () => {
        await canvas().onReferenceOpen({ targetKind: 'resource', target: 'res-missing' });
      });
      expect(nodeIds()).toEqual(before);
      expect(screen.getByRole('alert')).toHaveTextContent(en.context_menu.reference_broken_target);
      expect(openSpy).not.toHaveBeenCalled();
    });

    it('loads a session target in-app, saying staged changes wait there, without a window or missing-link notice', async () => {
      await renderApp();
      api.getSession.mockResolvedValueOnce({
        id: '8244-1742-3391-0057',
        state: {},
        resolved: { nodes: [NODE_B], edges: [] },
        roster: [],
        write_mode: 'staged',
      });
      const staged = {
        kind: 'node',
        action: 'create',
        status: 'clean',
        fields: {},
        depends_on: [],
      };
      api.getStagedChanges.mockResolvedValueOnce({
        items: [{ ...staged, entity_id: 'n1' }],
        count: 1,
      });
      await act(async () => {
        await canvas().onReferenceOpen({ targetKind: 'session', target: '8244-1742-3391-0057' });
      });
      await act(async () => {
        await canvas().onSaveView({ nodes: [], edges: [] });
      });
      expect(api.getSession).toHaveBeenCalledWith('8244-1742-3391-0057', { resolve: true });
      expect(canvas().sessionKey).toBe('8244-1742-3391-0057');
      expect(nodeIds()).toEqual(['b']);
      expect(api.getStagedChanges).toHaveBeenCalledWith('8244-1742-3391-0057');
      expect(await screen.findByTestId('staged-pending-notice')).toBeInTheDocument();
      expect(screen.queryByText(en.sessions.link_not_found)).toBeNull();
      expect(openSpy).not.toHaveBeenCalled();
    });

    // Round 4 of the review loop: USER_GUIDE.md says that following a tile to a
    // target that has since been deleted gets you "an error message rather than
    // a dead tile". That was true for `resource` and false for `session`: a 404
    // from `getSession` does NOT throw — the hook clears the canvas, resets
    // session state and seeds a new session under that id — so the user was
    // moved off their board onto a blank canvas, with the dead id reflected
    // into the URL and added to their recents, and told nothing.
    //
    // `onMissing` is the mechanism the ?session= deep-link path already uses
    // for exactly this (contract §5.3); following a reference tile is the same
    // kind of deep link.
    it('surfaces a notice when the session target no longer exists', async () => {
      await renderApp();
      const missing = Object.assign(new Error('not found'), { status: 404 });
      api.getSession.mockRejectedValueOnce(missing);

      await act(async () => {
        await canvas().onReferenceOpen({
          targetKind: 'session',
          target: '8244-1742-3391-0057',
        });
      });
      // A session switch is queued behind a snapshot round trip: App bumps
      // `saveViewSignal` and waits for the canvas to answer with `onSaveView`
      // before running the switch. The real canvas does that; this file's stub
      // does not, so drive it here or the switch never happens.
      await act(async () => {
        await canvas().onSaveView({ nodes: [], edges: [] });
      });

      expect(api.getSession).toHaveBeenCalledWith('8244-1742-3391-0057', {
        resolve: true,
      });
      expect(canvas().sessionKey).toBe('8244-1742-3391-0057');
      expect(new URL(window.location.href).searchParams.get('session')).toBe('8244-1742-3391-0057');
      expect(nodeIds()).toEqual([]);
      expect(store().edges).toEqual([]);
      expect(
        await screen.findByText(
          'That session link could not be found — it may have been deleted or expired.'
        )
      ).toBeInTheDocument();
      expect(openSpy).not.toHaveBeenCalled();
    });

    it('refuses a malformed session id', async () => {
      await renderApp();
      await act(async () => {
        await canvas().onReferenceOpen({ targetKind: 'session', target: 'not-a-session' });
      });
      expect(openSpy).not.toHaveBeenCalled();
    });
  });

  describe('isReferenceTargetAvailable', () => {
    it('reports only a malformed session id as unavailable', async () => {
      // A well-formed id this browser has never visited is NOT reported gone:
      // the local list is what this browser opened, not what exists on the
      // server, so a colleague's shared session must not render broken.
      await renderApp();
      expect(canvas().isReferenceTargetAvailable('session', 'not-a-session')).toBe(false);
      expect(canvas().isReferenceTargetAvailable('session', '8244-1742-3391-0057')).toBeUndefined();
    });

    it('offers no opinion on url or resource targets', async () => {
      await renderApp();
      expect(canvas().isReferenceTargetAvailable('url', 'https://example.org')).toBeUndefined();
      expect(canvas().isReferenceTargetAvailable('resource', 'res-1')).toBeUndefined();
    });
  });

  // A toast is the only channel for several outcomes that change nothing on
  // the canvas, so a sighted user's "nothing happened" is a screen-reader
  // user's silence unless the toast is a live region. The urgency has to
  // follow the kind: a failure interrupts, a notice waits.
  describe('notification toast', () => {
    it('gives a replacement toast its full lifetime and cancels the timeout on unmount', async () => {
      await renderApp();
      vi.useFakeTimers();
      const notify = () =>
        act(async () => {
          await canvas().onReferenceOpen({ targetKind: 'url', target: 'javascript:alert(1)' });
        });
      try {
        await notify();
        act(() => vi.advanceTimersByTime(2000));
        await notify();
        act(() => vi.advanceTimersByTime(1000));
        expect(screen.getByRole('alert')).toBeInTheDocument();
        act(() => vi.advanceTimersByTime(2000));
        expect(screen.queryByRole('alert')).toBeNull();

        await notify();
        expect(vi.getTimerCount()).toBe(1);
        cleanup();
        expect(vi.getTimerCount()).toBe(0);
      } finally {
        vi.useRealTimers();
      }
    });

    it('announces a notice politely and names its dismiss button', async () => {
      await renderApp();
      api.getSession.mockRejectedValueOnce(Object.assign(new Error('not found'), { status: 404 }));
      await act(async () => {
        await canvas().onReferenceOpen({
          targetKind: 'session',
          target: '8244-1742-3391-0057',
        });
      });
      // The session switch is queued behind a snapshot round trip the real
      // canvas answers; this file's stub does not, so drive it here.
      await act(async () => {
        await canvas().onSaveView({ nodes: [], edges: [] });
      });

      const toast = await screen.findByRole('status');
      expect(toast).toHaveTextContent(
        'That session link could not be found — it may have been deleted or expired.'
      );
      expect(toast).toHaveAttribute('aria-live', 'polite');
      // Without an accessible name the control reads as its glyph, "×".
      expect(screen.getByRole('button', { name: 'Close' })).toBeInTheDocument();
    });

    it('announces a failure assertively', async () => {
      const openSpy = vi.spyOn(window, 'open').mockReturnValue(null);
      try {
        await renderApp();
        await act(async () => {
          await canvas().onReferenceOpen({
            targetKind: 'url',

            target: 'javascript:alert(1)',
          });
        });
        expect(openSpy).not.toHaveBeenCalled();

        const toast = await screen.findByRole('alert');
        expect(toast).toHaveAttribute('aria-live', 'assertive');
        expect(screen.queryByRole('status')).toBeNull();
      } finally {
        openSpy.mockRestore();
      }
    });
  });
});
