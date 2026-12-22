import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { renderHook, act } from '@testing-library/react';

import * as api from '../services/api';
import { placeNewCards } from '../utils/cardPlacement';
import useGraphStore from '../store/graphStore';
import { useToolResultCommands } from './useToolResultCommands';

vi.mock('../services/api', () => ({
  getVisualizationStreamUrl: vi.fn((id) => `/viz/${id}`),
  isActiveSessionPossiblyStaged: vi.fn(() => false),
  getNodeDetails: vi.fn(),
}));

const reveal = vi.fn();
vi.mock('../utils/cardPlacement', () => ({
  // Tag the nodes left to place, so a test can assert placement ran on them.
  placeNewCards: vi.fn(({ nodes }) => ({
    nodes: nodes.map((n) => (n._savedPosition ? n : { ...n, positioned: true })),
    reveal,
  })),
}));

vi.mock('../store/graphStore', () => {
  const state = {
    nodes: [{ id: 'existing' }],
    edges: [{ id: 'e-existing', source: 'existing', target: 'existing' }],
    addNodesToVisualization: vi.fn(),
    updateVisualization: vi.fn(),
    clearVisualization: vi.fn(),
    publishMembership: vi.fn(),
    setHiddenNodeIds: vi.fn(),
    pulseNode: vi.fn(),
    selectedGraphNodes: [],
  };
  return { default: { getState: vi.fn(() => state) } };
});

// Observable EventSource stub so the legacy-stream effect is testable.
class FakeEventSource {
  constructor(url) {
    this.url = url;
    this.onmessage = null;
    this.onerror = null;
    this.closed = false;
    FakeEventSource.instances.push(this);
  }
  close() {
    this.closed = true;
  }
}
FakeEventSource.instances = [];

const store = () => useGraphStore.getState();

beforeEach(() => {
  vi.clearAllMocks();
  FakeEventSource.instances = [];
  global.EventSource = FakeEventSource;
  const s = store();
  s.nodes = [{ id: 'existing' }];
  s.edges = [{ id: 'e-existing', source: 'existing', target: 'existing' }];
});

const render = (opts = {}) =>
  renderHook(() =>
    useToolResultCommands({
      sessionId: '1111-2222',
      opStreamReady: false,
      ...opts,
    })
  );

describe('useToolResultCommands.applyToolResultCommand', () => {
  it('ignores a null tool result', () => {
    const { result } = render();
    act(() => result.current.applyToolResultCommand(null, 'cmd-1'));
    expect(store().updateVisualization).not.toHaveBeenCalled();
    expect(store().addNodesToVisualization).not.toHaveBeenCalled();
    expect(store().clearVisualization).not.toHaveBeenCalled();
  });

  it('dedupes by command_id — the same id is applied only once', () => {
    const { result } = render();
    const toolResult = { action: 'load_visualization', nodes: [{ id: 'n1', type: 'Goal' }] };
    act(() => result.current.applyToolResultCommand(toolResult, 'cmd-1'));
    act(() => result.current.applyToolResultCommand(toolResult, 'cmd-1'));
    expect(store().clearVisualization).toHaveBeenCalledTimes(1);
  });

  it('applies a distinct command_id even with identical payload', () => {
    const { result } = render();
    const toolResult = { action: 'load_visualization', nodes: [{ id: 'n1', type: 'Goal' }] };
    act(() => result.current.applyToolResultCommand(toolResult, 'cmd-1'));
    act(() => result.current.applyToolResultCommand(toolResult, 'cmd-2'));
    expect(store().clearVisualization).toHaveBeenCalledTimes(2);
  });

  it('add_to_visualization places only nodes the server has not, dropping Community nodes', () => {
    const sync = {
      isMember: () => true,
      baselinePosition: (id) => (id === 'n0' ? { x: 5, y: 6 } : null),
    };
    const { result } = render({ syncRef: { current: sync } });
    act(() =>
      result.current.applyToolResultCommand(
        {
          action: 'add_to_visualization',
          nodes: [
            { id: 'n0', type: 'Goal' },
            { id: 'n1', type: 'Goal' },
            { id: 'c1', type: 'Community' },
          ],
          edges: [{ id: 'e1' }],
        },
        'cmd-1'
      )
    );
    expect(placeNewCards).toHaveBeenCalledTimes(1);
    expect(store().addNodesToVisualization).toHaveBeenCalledWith(
      [
        { id: 'n0', type: 'Goal', _savedPosition: { x: 5, y: 6 } },
        { id: 'n1', type: 'Goal', positioned: true },
      ],
      [{ id: 'e1' }]
    );
  });

  it('add_to_visualization places at the assistant anchor and reveals only the drawn cards after drawing', () => {
    store().selectedGraphNodes = [{ id: 'existing' }];
    // The session does not hold n2, so it is not drawn and must not be waited for.
    const sync = { isMember: (id) => id === 'n1', baselinePosition: () => null };
    const { result } = render({ syncRef: { current: sync } });
    act(() =>
      result.current.applyToolResultCommand(
        {
          action: 'add_to_visualization',
          nodes: [
            { id: 'n1', type: 'Goal' },
            { id: 'n2', type: 'Goal' },
          ],
        },
        'cmd-1'
      )
    );
    store().selectedGraphNodes = [];
    expect(placeNewCards).toHaveBeenCalledWith(
      expect.objectContaining({ anchor: 'assistant', selectedIds: ['existing'] })
    );
    expect(reveal).toHaveBeenCalledWith(store().pulseNode, ['n1']);
    expect(store().addNodesToVisualization.mock.invocationCallOrder[0]).toBeLessThan(
      reveal.mock.invocationCallOrder[0]
    );
  });

  it('load_visualization in a session swaps only the nodes, at the layout it stored', () => {
    // The server stored the view's positions and hidden ids before the command.
    const sync = {
      isMember: (id) => id === 'n1' || id === 'n2',
      baselinePosition: (id) => (id === 'n1' ? { x: 1, y: 2 } : null),
      baselineHiddenNodeIds: () => ['n2', 'gone'],
    };
    const { result } = render({ syncRef: { current: sync } });
    act(() =>
      result.current.applyToolResultCommand(
        {
          action: 'load_visualization',
          nodes: [
            { id: 'n1', type: 'Goal' },
            { id: 'n2', type: 'Goal' },
          ],
          edges: [],
        },
        'cmd-1'
      )
    );
    // Clearing would drop the overlays the session keeps (and save that back).
    expect(store().clearVisualization).not.toHaveBeenCalled();
    expect(store().updateVisualization).toHaveBeenCalledWith(
      [
        { id: 'n1', type: 'Goal', _savedPosition: { x: 1, y: 2 } },
        { id: 'n2', type: 'Goal' },
      ],
      []
    );
    expect(store().setHiddenNodeIds).toHaveBeenCalledWith(['n2']);
  });

  it('clear_visualization with no nodes clears without a replace', () => {
    const { result } = render();
    act(() =>
      result.current.applyToolResultCommand({ action: 'clear_visualization', nodes: [] }, 'cmd-1')
    );
    expect(store().clearVisualization).toHaveBeenCalledTimes(1);
    expect(store().updateVisualization).not.toHaveBeenCalled();
  });

  it('replace_visualization clears then replaces the canvas', () => {
    const { result } = render();
    act(() =>
      result.current.applyToolResultCommand(
        { action: 'replace_visualization', nodes: [{ id: 'n1', type: 'Goal' }], edges: [] },
        'cmd-1'
      )
    );
    expect(store().clearVisualization).toHaveBeenCalledTimes(1);
    expect(store().updateVisualization).toHaveBeenCalledWith([{ id: 'n1', type: 'Goal' }], []);
    expect(store().addNodesToVisualization).not.toHaveBeenCalled();
  });

  it('an empty replace_visualization clears all but a node added after it', () => {
    // Added after the push, and applied by the time the deferred render runs.
    const sync = {
      isMember: (id) => id === 'existing',
      baselinePosition: () => ({ x: 1, y: 2 }),
      baselineHiddenNodeIds: () => [],
    };
    const syncRef = { current: null };
    const { result } = render({ syncRef });
    const clear = { action: 'replace_visualization', nodes: [], edges: [] };
    act(() => result.current.applyToolResultCommand(clear, 'cmd-1'));
    expect(store().clearVisualization).toHaveBeenCalledTimes(1);
    expect(store().updateVisualization).not.toHaveBeenCalled();
    syncRef.current = sync;
    act(() => result.current.applyToolResultCommand(clear, 'cmd-2'));
    expect(store().updateVisualization).toHaveBeenCalledWith(
      [{ id: 'existing', _savedPosition: { x: 1, y: 2 } }],
      [{ id: 'e-existing', source: 'existing', target: 'existing' }]
    );
  });

  it('no explicit action with nodes defaults to additive, not a full replace', () => {
    const { result } = render();
    act(() =>
      result.current.applyToolResultCommand({ nodes: [{ id: 'n1', type: 'Goal' }] }, 'cmd-1')
    );
    // Additive default: nodes are merged in, the existing view is never cleared
    // or replaced. This is the guard against a plain "add X" wiping the canvas.
    expect(placeNewCards).toHaveBeenCalledTimes(1);
    expect(store().addNodesToVisualization).toHaveBeenCalledWith(
      [{ id: 'n1', type: 'Goal', positioned: true }],
      []
    );
    expect(store().updateVisualization).not.toHaveBeenCalled();
    expect(store().clearVisualization).not.toHaveBeenCalled();
  });

  it('update_in_visualization merges updated nodes in place and appends new ones', () => {
    const { result } = render();
    act(() =>
      result.current.applyToolResultCommand(
        {
          action: 'update_in_visualization',
          nodes: [
            { id: 'existing', type: 'Goal', name: 'Renamed' },
            { id: 'n2', type: 'Goal' },
          ],
          edges: [],
        },
        'cmd-1'
      )
    );
    expect(store().updateVisualization).toHaveBeenCalledTimes(1);
    const [nodesArg] = store().updateVisualization.mock.calls[0];
    expect(nodesArg.map((n) => n.id)).toEqual(['existing', 'n2']);
    expect(nodesArg.find((n) => n.id === 'existing').name).toBe('Renamed');
    expect(store().addNodesToVisualization).not.toHaveBeenCalled();
    expect(store().clearVisualization).not.toHaveBeenCalled();
  });

  it('an unrecognised action with nodes defaults to additive (never clears)', () => {
    const { result } = render();
    act(() =>
      result.current.applyToolResultCommand(
        { action: 'something_else', nodes: [{ id: 'n1', type: 'Goal' }] },
        'cmd-1'
      )
    );
    expect(store().addNodesToVisualization).toHaveBeenCalledWith(
      [{ id: 'n1', type: 'Goal', positioned: true }],
      []
    );
    expect(store().updateVisualization).not.toHaveBeenCalled();
    expect(store().clearVisualization).not.toHaveBeenCalled();
  });
});

describe('useToolResultCommands.applyPulseCommand', () => {
  it('pulses the targeted node with mapped options', () => {
    const { result } = render();
    act(() =>
      result.current.applyPulseCommand(
        { node_id: 'n1', pulse: { style: 'grow', color: '#ff0000', duration_ms: 2000 } },
        'cmd-1'
      )
    );
    expect(store().pulseNode).toHaveBeenCalledWith('n1', {
      style: 'grow',
      color: '#ff0000',
      durationMs: 2000,
    });
  });

  it('ignores a pulse without a node_id', () => {
    const { result } = render();
    act(() => result.current.applyPulseCommand({ pulse: { style: 'glow' } }, 'cmd-1'));
    expect(store().pulseNode).not.toHaveBeenCalled();
  });

  it('dedupes a pulse by command_id', () => {
    const { result } = render();
    const cmd = { node_id: 'n1', pulse: {} };
    act(() => result.current.applyPulseCommand(cmd, 'cmd-1'));
    act(() => result.current.applyPulseCommand(cmd, 'cmd-1'));
    expect(store().pulseNode).toHaveBeenCalledTimes(1);
  });
});

describe('useToolResultCommands legacy SSE stream', () => {
  it('opens the push stream for the session when the op stream is not ready', () => {
    render({ opStreamReady: false });
    expect(api.getVisualizationStreamUrl).toHaveBeenCalledWith('1111-2222');
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(FakeEventSource.instances[0].url).toBe('/viz/1111-2222');
  });

  it('does not open the push stream once the op stream is ready', () => {
    render({ opStreamReady: true });
    expect(FakeEventSource.instances).toHaveLength(0);
  });

  it('closes the stream on unmount', () => {
    const { unmount } = render();
    const es = FakeEventSource.instances[0];
    expect(es.closed).toBe(false);
    unmount();
    expect(es.closed).toBe(true);
  });

  it('never sends a legacy push on as membership, and joins the session the server applied it to', () => {
    const onServerMembership = vi.fn();
    render({ onServerMembership });
    const es = FakeEventSource.instances[0];
    const push = (id, result) =>
      act(() =>
        es.onmessage({
          data: JSON.stringify({ type: 'tool_result', command_id: id, result }),
        })
      );
    push('cmd-0', { action: 'add_to_visualization', nodes: [] }); // changes no membership
    expect(onServerMembership).not.toHaveBeenCalled();
    push('cmd-1', { action: 'load_visualization', nodes: [{ id: 'n1', type: 'Goal' }] });
    push('cmd-2', { action: 'clear_visualization', nodes: [] }); // materialises nothing
    expect(store().clearVisualization).toHaveBeenCalledTimes(2);
    expect(store().publishMembership).not.toHaveBeenCalled();
    expect(onServerMembership).toHaveBeenCalledTimes(1);
  });

  it('routes a node_pulse message through applyPulseCommand', () => {
    render();
    const es = FakeEventSource.instances[0];
    act(() =>
      es.onmessage({
        data: JSON.stringify({
          type: 'node_pulse',
          command_id: 'cmd-1',
          node_id: 'n1',
          pulse: { style: 'marker', color: null, duration_ms: 1500 },
        }),
      })
    );
    expect(store().pulseNode).toHaveBeenCalledWith('n1', {
      style: 'marker',
      color: null,
      durationMs: 1500,
    });
  });

  it('ignores ping, connected and non-tool_result messages', () => {
    render();
    const es = FakeEventSource.instances[0];
    act(() => {
      es.onmessage({ data: JSON.stringify({ type: 'ping' }) });
      es.onmessage({ data: JSON.stringify({ type: 'connected' }) });
      es.onmessage({ data: JSON.stringify({ type: 'other', result: { action: 'x' } }) });
    });
    expect(store().clearVisualization).not.toHaveBeenCalled();
    expect(store().updateVisualization).not.toHaveBeenCalled();
  });
});

describe('useToolResultCommands in a session that may be staged', () => {
  afterEach(() => {
    api.isActiveSessionPossiblyStaged.mockReturnValue(false);
    api.getNodeDetails.mockReset();
  });

  it('applies only what the viewer’s own composed reads return, in arrival order', async () => {
    api.isActiveSessionPossiblyStaged.mockReturnValue(true);
    let releaseFirst;
    api.getNodeDetails.mockImplementation((id) =>
      id === 'slow'
        ? new Promise(
            (resolve) => (releaseFirst = () => resolve({ node: { id, type: 'Goal' }, edges: [] }))
          )
        : id === 'hidden'
          ? Promise.reject(Object.assign(new Error('nf'), { status: 404 }))
          : Promise.resolve({ node: { id, type: 'Goal', name: 'composed' }, edges: [] })
    );
    const { result } = render();
    act(() =>
      result.current.applyToolResultCommand(
        { action: 'add_to_visualization', nodes: [{ id: 'slow', name: 'pushed' }] },
        'c1'
      )
    );
    act(() =>
      result.current.applyToolResultCommand(
        { action: 'load_visualization', nodes: [{ id: 'n2', name: 'pushed' }, { id: 'hidden' }] },
        'c2'
      )
    );
    await act(async () => {});
    expect(store().clearVisualization).not.toHaveBeenCalled();
    await act(async () => releaseFirst());
    await act(async () => {});
    expect(store().addNodesToVisualization).toHaveBeenCalledTimes(1);
    expect(store().clearVisualization).toHaveBeenCalledTimes(1);
    const replaced = store().updateVisualization.mock.calls.at(-1)[0];
    expect(replaced.map((n) => [n.id, n.name])).toEqual([['n2', 'composed']]);
  });

  it('keeps the canvas when nothing of a replacing push can be read', async () => {
    api.isActiveSessionPossiblyStaged.mockReturnValue(true);
    api.getNodeDetails.mockRejectedValue(new TypeError('Failed to fetch'));
    const { result } = render();
    act(() =>
      result.current.applyToolResultCommand(
        { action: 'load_visualization', nodes: [{ id: 'n1' }] },
        'c3'
      )
    );
    await act(async () => {});
    await act(async () => {});
    expect(store().clearVisualization).not.toHaveBeenCalled();
  });
});
