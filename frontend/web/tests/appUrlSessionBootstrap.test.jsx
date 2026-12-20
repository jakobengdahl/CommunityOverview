// covers: frontend/web/src/App.jsx
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { echoingOpsFetch } from './fakeSessionServer';
import { render, screen, cleanup, act, within } from '@testing-library/react';
import { StrictMode } from 'react';

// App captures URL session parameters at module load, before the first render.
vi.hoisted(() => {
  window.history.replaceState({}, '', '/?session=1111-2222&node=focus-node');
});
const captured = vi.hoisted(() => ({ canvas: null, shell: null, actualApi: null }));

vi.mock('../src/components/DesktopShell', () => ({
  default: (props) => {
    captured.shell = props;
    return null;
  },
}));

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
  default: function AppDialogsStub() {
    return null;
  },
}));

// The session-mode bookkeeping is api.js's own, so a test can tell whether a
// graph write from the linked session would be held.
vi.mock('../src/services/api', async (importOriginal) => {
  const actual = await importOriginal();
  captured.actualApi = actual;
  let idCounter = 0;
  return {
    generateVisualizationSessionId: vi.fn(() => `4321-000${++idCounter}`),
    getVisualizationStreamUrl: vi.fn(() => 'http://localhost/stream'),
    getSessionStreamUrl: vi.fn((id) => `http://localhost/api/sessions/${id}/stream`),
    getSessionOpsUrl: vi.fn((id) => `http://localhost/api/sessions/${id}/ops`),
    getClientId: vi.fn(() => 'client-test'),
    setActiveSessionForRequests: vi.fn(actual.setActiveSessionForRequests),
    setSessionStaged: vi.fn(actual.setSessionStaged),
    setSessionModeUnknown: vi.fn(actual.setSessionModeUnknown),
    isActiveSessionPossiblyStaged: vi.fn(actual.isActiveSessionPossiblyStaged),
    setSessionModeDirect: vi.fn(actual.setSessionModeDirect),
    setSessionOnServer: vi.fn(actual.setSessionOnServer),
    setStagingAvailable: vi.fn(actual.setStagingAvailable),
    subscribeStagedMarks: vi.fn(actual.subscribeStagedMarks),
    setMessageTranslator: vi.fn(),
    getStagedSessionBinding: vi.fn(actual.getStagedSessionBinding),
    getStagedChanges: vi.fn(async () => ({ items: [], count: 0 })),
    getDisplayName: vi.fn(() => null),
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
    resolveTeleport: vi.fn(async () => ({ success: true, status: 'local' })),
  };
});

class FakeEventSource {
  constructor(url) {
    this.url = url;
    this.onmessage = null;
    this.onerror = null;
    FakeEventSource.instances.push(this);
  }
  close() {}
}
FakeEventSource.instances = [];
global.EventSource = FakeEventSource;
global.fetch = echoingOpsFetch(() => FakeEventSource.instances);

import App from '../src/App';
import * as api from '../src/services/api';
import useGraphStore from '../src/store/graphStore';
import * as sessionStore from '../src/services/sessionStore';
import { I18nProvider } from '../src/i18n';
import en from '../src/i18n/en.json';
import { DEFAULT_REQUEST_TIMEOUT_MS, SessionSyncClient } from '../src/services/sessionSyncClient';

const store = () => useGraphStore.getState();
const payload = (id) => ({
  state: {},
  resolved: { nodes: [{ id, type: 'Actor', name: id }], edges: [] },
});

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

// Open each session stream that has not delivered its snapshot yet, and let
// the server's membership broadcasts land: added nodes are drawn from them.
async function settleBroadcasts() {
  await act(async () => {
    FakeEventSource.instances
      .filter((s) => !s.opened)
      .forEach((s) => {
        s.opened = true;
        s.onmessage?.({ data: JSON.stringify({ type: 'snapshot', seq: 0, session: {} }) });
      });
    await vi.advanceTimersByTimeAsync(1000);
  });
}

async function renderApp({ strict = false } = {}) {
  const app = (
    <I18nProvider>
      <App />
    </I18nProvider>
  );
  await act(async () => {
    render(strict ? <StrictMode>{app}</StrictMode> : app);
  });
}

describe('App URL session bootstrap', () => {
  let bootstrap;

  beforeEach(() => {
    vi.useFakeTimers();
    vi.clearAllMocks();
    window.localStorage.clear();
    window.history.replaceState({}, '', '/?session=1111-2222&node=focus-node');
    FakeEventSource.instances = [];
    store().clearVisualization();
    store().clearFocusNode();
    bootstrap = deferred();
    api.getSession.mockImplementation((id) =>
      id === '1111-2222' ? bootstrap.promise : Promise.resolve(payload('new-session-node'))
    );
    api.getNodeDetails.mockResolvedValue({
      success: true,
      node: { id: 'focus-node', type: 'Actor' },
      edges: [],
    });
    vi.spyOn(console, 'error').mockImplementation(() => {});
  });

  afterEach(() => {
    cleanup();
    // api.js keeps session modes at module level: release every session this
    // test named, or a later test linking the same id inherits its mode.
    const named = [
      api.setActiveSessionForRequests,
      api.setSessionStaged,
      api.setSessionModeUnknown,
      api.setSessionOnServer,
    ].flatMap((fn) => fn.mock.calls.map(([id]) => id));
    new Set(named.filter(Boolean)).forEach((id) => captured.actualApi.setSessionStaged(id, false));
    captured.actualApi.setActiveSessionForRequests(null);
    captured.actualApi.setStagingAvailable(false);
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it.each(['success', '404', '500'])(
    'ignores a late bootstrap %s after another session has loaded',
    async (outcome) => {
      api.getNodeDetails.mockReturnValue(new Promise(() => {}));
      await renderApp();
      await act(async () => {
        captured.shell.onSelectSession('3333-4444');
      });
      await act(async () => {
        captured.canvas.onSaveView({ nodes: [], edges: [], groups: [] });
      });
      expect(captured.canvas.sessionKey).toBe('3333-4444');
      act(() => {
        store().addChatMessage({ id: 'new-chat', role: 'user', content: 'keep this' });
        store().setSelectedNodeId('new-session-node');
      });
      const epoch = store().sessionEpoch;
      await act(async () => {
        if (outcome === 'success') bootstrap.resolve(payload('old-session-node'));
        else
          bootstrap.reject(Object.assign(new Error('late failure'), { status: Number(outcome) }));
      });
      expect(store().nodes.map((n) => n.id)).toEqual(['new-session-node']);
      expect(store().sessionEpoch).toBe(epoch);
      expect(store().selectedNodeId).toBe('new-session-node');
      expect(store().chatMessages.some((m) => m.id === 'new-chat')).toBe(true);
      expect(api.getSavedView).not.toHaveBeenCalled();
      expect(screen.queryByText(en.sessions.link_not_found)).toBeNull();
      expect(console.error).not.toHaveBeenCalled();
    }
  );

  it('focuses the node after a successful session bootstrap', async () => {
    await renderApp();
    expect(api.getSavedView).not.toHaveBeenCalled();
    await act(async () => {
      bootstrap.resolve(payload('session-node'));
    });
    await settleBroadcasts();
    expect(store().nodes.map((n) => n.id)).toEqual(['session-node', 'focus-node']);
    expect(store().focusNodeId).toBe('focus-node');
  });

  it.each([
    ['lists the linked session once its load finds content', ['1111-2222'], payload('n')],
    ['does not list a linked session that never received content', [], null],
  ])('%s', async (_label, listed, reply) => {
    await renderApp();
    await act(async () => {
      if (reply) bootstrap.resolve(reply);
      else bootstrap.reject(Object.assign(new Error('gone'), { status: 404 }));
    });
    expect(sessionStore.listSessions().map((s) => s.id)).toEqual(listed);
  });

  it('releases the original bootstrap waiter during StrictMode cleanup', async () => {
    // Start the focus waiter before StrictMode replaces the bootstrap promise.
    store().setStats({ total_nodes: 0, total_edges: 0 });
    await renderApp({ strict: true });
    expect(api.getSession).toHaveBeenCalledTimes(2);
    await settleBroadcasts();
    expect(store().focusNodeId).toBe('focus-node');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DEFAULT_REQUEST_TIMEOUT_MS);
    });
    await settleBroadcasts();
    expect(store().nodes.map((n) => n.id)).toEqual(['focus-node']);
    expect(store().focusNodeId).toBe('focus-node');
    await act(async () => {
      bootstrap.resolve(payload('old-session-node'));
    });
    expect(store().nodes.map((n) => n.id)).toEqual(['focus-node']);
    expect(store().focusNodeId).toBe('focus-node');
  });

  it('names one starting session to the api layer when StrictMode runs the initializer twice', async () => {
    // The starting id is generated only without ?session=, which App reads at import.
    window.history.replaceState({}, '', '/');
    vi.resetModules();
    const freshApi = await import('../src/services/api');
    const { default: FreshApp } = await import('../src/App');
    const { I18nProvider: FreshI18n } = await import('../src/i18n');
    await act(async () => {
      render(
        <StrictMode>
          <FreshI18n>
            <FreshApp />
          </FreshI18n>
        </StrictMode>
      );
    });
    const started = captured.canvas.sessionKey;
    const named = (fn) => [...new Set(fn.mock.calls.map(([id]) => id))];
    expect(named(freshApi.setActiveSessionForRequests)).toEqual([started]);
    expect(named(freshApi.setSessionModeUnknown)).toEqual([started]);
  });

  it.each(['success', '404', '500'])(
    'bounds a hung bootstrap and ignores its late %s after node focus',
    async (outcome) => {
      await renderApp();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(DEFAULT_REQUEST_TIMEOUT_MS - 1);
      });
      expect(api.getSavedView).not.toHaveBeenCalled();
      expect(api.getNodeDetails).not.toHaveBeenCalled();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      await settleBroadcasts();
      expect(store().nodes.map((n) => n.id)).toEqual(['focus-node']);
      expect(store().focusNodeId).toBe('focus-node');
      const epoch = store().sessionEpoch;
      await act(async () => {
        if (outcome === 'success') bootstrap.resolve(payload('old-session-node'));
        else
          bootstrap.reject(Object.assign(new Error('late failure'), { status: Number(outcome) }));
      });
      expect(store().nodes.map((n) => n.id)).toEqual(['focus-node']);
      expect(store().focusNodeId).toBe('focus-node');
      expect(store().sessionEpoch).toBe(epoch);
      expect(screen.queryByText(en.sessions.link_not_found)).toBeNull();
      expect(console.error).not.toHaveBeenCalled();
    }
  );

  // A graph write made through api.js's own request path from the active
  // session: refused while its mode is not known, sent otherwise.
  async function tryWrite() {
    global.fetch.mockClear();
    const error = await captured.actualApi.updateNode('session-node', { name: 'x' }).then(
      () => null,
      (e) => e
    );
    return { held: error?.code === 'session_mode_unknown', sent: global.fetch.mock.calls.length };
  }

  it.each([
    ['a direct payload', () => bootstrap.resolve({ ...payload('old'), write_mode: 'direct' })],
    ['a 404', () => bootstrap.reject(Object.assign(new Error('gone'), { status: 404 }))],
  ])(
    'holds writes while the bootstrap waits and past its bound, until %s arrives late',
    async (_label, answer) => {
      await renderApp();
      expect(await tryWrite()).toEqual({ held: true, sent: 0 });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(DEFAULT_REQUEST_TIMEOUT_MS);
      });
      // Focus proceeds; the session's mode is still unread.
      expect(await tryWrite()).toEqual({ held: true, sent: 0 });
      await act(async () => answer());
      expect(await tryWrite()).toEqual({ held: false, sent: 1 });
    }
  );

  it('keeps writes held when the late reply says staged, and then names the session', async () => {
    await renderApp();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DEFAULT_REQUEST_TIMEOUT_MS);
    });
    await act(async () => bootstrap.resolve({ ...payload('old'), write_mode: 'staged' }));
    const { held, sent } = await tryWrite();
    expect({ held, sent }).toEqual({ held: false, sent: 1 });
    expect(global.fetch.mock.calls[0][1].headers['x-communityoverview-session-id']).toBe(
      '1111-2222'
    );
  });

  it('says staged changes wait in a linked session, and Review opens the review', async () => {
    const item = (id) => ({
      kind: 'node',
      entity_id: id,
      action: 'create',
      status: 'clean',
      fields: {},
      depends_on: [],
    });
    api.getStagedChanges.mockResolvedValue({ items: [item('n1'), item('n2')], count: 2 });
    await renderApp();
    expect(screen.queryByTestId('staged-pending-notice')).toBeNull();
    await act(async () => bootstrap.resolve({ ...payload('old'), write_mode: 'staged' }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(api.getStagedChanges).toHaveBeenCalledWith('1111-2222');
    const notice = screen.getByTestId('staged-pending-notice');
    await act(async () => {
      within(notice).getByRole('button', { name: en.staged.open_notice_review }).click();
    });
    expect(screen.queryByTestId('staged-pending-notice')).toBeNull();
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  it('connects the stream of a link settled direct by a late 404, so a later switch to staged is learnt', async () => {
    // No view or node to add: either is a membership write that connects first.
    window.history.replaceState({}, '', '/?session=1111-2222');
    api.getUiCapabilities.mockResolvedValue({ llm_available: false, staged_sessions: true });
    await renderApp();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DEFAULT_REQUEST_TIMEOUT_MS);
    });
    const streams = () =>
      FakeEventSource.instances.filter((es) => es.url.includes('/api/sessions/1111-2222/stream'));
    expect(streams()).toHaveLength(0);
    await act(async () => bootstrap.reject(Object.assign(new Error('gone'), { status: 404 })));
    expect(streams()).toHaveLength(1);
    // Someone else materialised it and switched it to staged meanwhile: the
    // ready handler reads the mode again, so the next write names it.
    api.getSession.mockClear();
    api.getSession.mockResolvedValue({ id: '1111-2222', write_mode: 'staged', state: {} });
    await act(async () => {
      streams()[0].onmessage({
        data: JSON.stringify({ type: 'snapshot', seq: 3, session: { state: {} } }),
      });
    });
    expect(api.getSession).toHaveBeenCalledWith('1111-2222');
    // Seeded at seq 0 like the in-time 404: content written meanwhile (seq 3)
    // is loaded rather than missed.
    expect(api.getSession).toHaveBeenCalledWith('1111-2222', { resolve: true });
    await tryWrite();
    expect(global.fetch.mock.calls[0][1].headers['x-communityoverview-session-id']).toBe(
      '1111-2222'
    );
  });

  it('keeps the baseline of a stream an edit already connected when the late 404 arrives', async () => {
    await renderApp();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DEFAULT_REQUEST_TIMEOUT_MS);
    });
    // An edit connects the session's stream.
    await act(async () => {
      captured.canvas.onSaveView({
        nodes: [{ id: 'view-node', position: { x: 1, y: 2 } }],
        edges: [],
        groups: [],
      });
    });
    const streams = () =>
      FakeEventSource.instances.filter((es) => es.url.includes('/api/sessions/1111-2222/stream'));
    expect(streams()).toHaveLength(1);
    const reset = vi.spyOn(SessionSyncClient.prototype, 'setBaseline');
    await act(async () => bootstrap.reject(Object.assign(new Error('gone'), { status: 404 })));
    expect(reset).not.toHaveBeenCalled();
    expect(streams()).toHaveLength(1);
  });

  it('reconnects, without a new baseline, the stream an edit connected that has since closed', async () => {
    await renderApp();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DEFAULT_REQUEST_TIMEOUT_MS);
    });
    await act(async () => {
      captured.canvas.onSaveView({
        nodes: [{ id: 'view-node', position: { x: 1, y: 2 } }],
        edges: [],
        groups: [],
      });
    });
    const streams = () =>
      FakeEventSource.instances.filter((es) => es.url.includes('/api/sessions/1111-2222/stream'));
    expect(streams()).toHaveLength(1);
    // Refused before it opened: closed, its reconnect still waiting out a backoff.
    await act(async () => {
      streams()[0].readyState = 2;
      streams()[0].onerror?.();
    });
    const reset = vi.spyOn(SessionSyncClient.prototype, 'setBaseline');
    await act(async () => bootstrap.reject(Object.assign(new Error('gone'), { status: 404 })));
    expect(streams()).toHaveLength(2);
    expect(reset).not.toHaveBeenCalled();
  });

  it('does not connect the stream of a link the user already left when its late 404 arrives', async () => {
    await renderApp();
    await act(async () => {
      captured.shell.onSelectSession('3333-4444');
    });
    await act(async () => {
      captured.canvas.onSaveView({ nodes: [], edges: [], groups: [] });
    });
    expect(captured.canvas.sessionKey).toBe('3333-4444');
    const streams = () =>
      FakeEventSource.instances.filter((es) => es.url.includes('/api/sessions/1111-2222/stream'));
    const before = streams().length;
    await act(async () => bootstrap.reject(Object.assign(new Error('gone'), { status: 404 })));
    expect(streams()).toHaveLength(before);
  });
});
