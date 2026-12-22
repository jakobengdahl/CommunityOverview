// covers: frontend/web/src/components/GuideOverlay.jsx, frontend/web/src/components/GuideBox.jsx, frontend/web/src/utils/guideTargets.js
/**
 * @vitest-environment jsdom
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import GuideOverlay from './GuideOverlay';
import useGraphStore from '../store/graphStore';
import * as api from '../services/api';
import en from '../i18n/en.json';
import { expectAllKeysResolved, missingKeys } from '../test/strictI18n';

vi.mock('../i18n', async () => (await import('../test/strictI18n')).strictI18nModule);
vi.mock('../services/api', () => ({ searchGraph: vi.fn(), getNodeDetails: vi.fn() }));

const g = en.guide;
const initialState = useGraphStore.getState();

const start = (steps, options) =>
  act(() => useGraphStore.getState().startGuide({ name: 'Tour', steps }, options));
const counter = (current, total) =>
  g.step_counter.replace('{current}', current).replace('{total}', total);

beforeEach(() => {
  missingKeys.length = 0;
  // Shared module mock: without a reset its calls and queued results carry
  // over between tests.
  api.searchGraph.mockReset();
  api.getNodeDetails.mockReset();
});

afterEach(() => {
  vi.restoreAllMocks();
  useGraphStore.setState(initialState, true);
  expectAllKeysResolved();
});

describe('GuideOverlay', () => {
  it('renders nothing while no guide is active', () => {
    const { container } = render(<GuideOverlay />);
    expect(container).toBeEmptyDOMElement();
  });

  it('walks the steps with Next and ends the guide on the last step', () => {
    render(<GuideOverlay />);
    start([{ text: 'First' }, { text: 'Second' }]);

    expect(screen.getByRole('dialog', { name: 'Tour' })).toBeInTheDocument();
    expect(screen.getByText('First')).toBeInTheDocument();
    expect(screen.getByText(counter(1, 2))).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: g.next }));

    expect(screen.getByText('Second')).toBeInTheDocument();
    expect(screen.getByText(counter(2, 2))).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: g.close }));

    expect(screen.queryByRole('dialog')).toBeNull();
    expect(useGraphStore.getState().guide.isActive).toBe(false);
  });

  // The input sits inside the dialog, whose own Enter handler also advances:
  // one Enter must move one step, not skip the step after the input.
  it('stores an input step answer on Enter and moves exactly one step', () => {
    render(<GuideOverlay />);
    start([
      { type: 'input', text: 'Your name?', store_as: 'who' },
      { text: 'Thanks' },
      { text: 'Last' },
    ]);

    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: 'Ada' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    expect(screen.getByText('Thanks')).toBeInTheDocument();
    expect(useGraphStore.getState().guide.currentStepIndex).toBe(1);
    expect(useGraphStore.getState().guide.userInputs).toEqual({ who: 'Ada' });
  });

  it('stops the guide on Escape pressed inside an input step', () => {
    render(<GuideOverlay />);
    start([{ type: 'input', text: 'Your name?', store_as: 'who' }, { text: 'Thanks' }]);

    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Escape' });

    expect(useGraphStore.getState().guide.isActive).toBe(false);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('stops the guide on Escape and on Stop', () => {
    render(<GuideOverlay />);
    start([{ text: 'First' }, { text: 'Second' }]);
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    expect(useGraphStore.getState().guide.isActive).toBe(false);

    start([{ text: 'First' }, { text: 'Second' }]);
    fireEvent.click(screen.getByRole('button', { name: g.stop }));
    expect(useGraphStore.getState().guide.isActive).toBe(false);
  });

  it('adds search_nodes results to the canvas before showing the step', async () => {
    api.searchGraph.mockResolvedValueOnce({ nodes: [{ id: 'n1', name: 'Hit' }], edges: [] });
    render(<GuideOverlay />);
    start([{ type: 'search_nodes', query: 'ai', text: 'Found' }, { text: 'Next' }]);

    expect(await screen.findByText('Found')).toBeInTheDocument();
    expect(api.searchGraph).toHaveBeenCalledTimes(1);
    expect(api.searchGraph).toHaveBeenCalledWith('ai', { nodeTypes: undefined, limit: 30 });
    expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['n1']);
  });

  it('shows a failed action error and lets the visitor move on', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    api.searchGraph.mockRejectedValueOnce(new Error('search down'));
    render(<GuideOverlay />);
    start([{ type: 'search_nodes', query: 'x', text: 'Again' }, { text: 'Next' }]);

    expect(await screen.findByText('search down')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: g.next })).toBeEnabled();
  });

  it('disables Next until the step action settles', async () => {
    let finish;
    api.searchGraph.mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      })
    );
    render(<GuideOverlay />);
    start([{ type: 'search_nodes', query: 'ai', text: 'Found' }, { text: 'Next' }]);

    expect(screen.getByText(g.loading)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: g.next })).toBeDisabled();

    await act(async () => finish({ nodes: [], edges: [] }));
    expect(api.searchGraph).toHaveBeenCalledTimes(1);
    expect(screen.getByText('Found')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: g.next })).toBeEnabled();
  });

  it('clears the typed input and the action error when the step changes', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    api.searchGraph.mockRejectedValueOnce(new Error('search down'));
    render(<GuideOverlay />);
    start([
      { type: 'search_nodes', query: 'x', text: 'Again' },
      { type: 'input', text: 'First?', store_as: 'a' },
      { type: 'input', text: 'Second?', store_as: 'b' },
    ]);

    expect(await screen.findByText('search down')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: g.next }));
    expect(screen.getByText('First?')).toBeInTheDocument();
    expect(screen.queryByText('search down')).toBeNull();

    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'typed' } });
    fireEvent.click(screen.getByRole('button', { name: g.next }));
    expect(screen.getByText('Second?')).toBeInTheDocument();
    expect(screen.getByRole('textbox')).toHaveValue('');
  });
});

describe('GuideOverlay targets and long guides', () => {
  // jsdom lays nothing out: give a canvas node a box of its own.
  function canvasNode(id, rect) {
    const el = document.createElement('div');
    el.className = 'react-flow__node';
    el.dataset.id = id;
    el.getBoundingClientRect = () => ({
      ...rect,
      right: rect.left + rect.width,
      bottom: rect.top + rect.height,
    });
    document.body.appendChild(el);
    return el;
  }
  const box = () => screen.getByRole('dialog');

  afterEach(() => document.querySelectorAll('.react-flow__node').forEach((el) => el.remove()));

  it.each([
    ['node:a2', 'a2'],
    ['type:Actor', 'a1'],
  ])('points %s at that node on the canvas', (target, id) => {
    useGraphStore.setState({
      nodes: [
        { id: 'r1', type: 'Risk' },
        { id: 'a1', type: 'Actor' },
        { id: 'a2', type: 'Actor' },
      ],
    });
    canvasNode('a1', { left: 600, top: 100, width: 200, height: 60 });
    canvasNode('a2', { left: 600, top: 300, width: 200, height: 60 });
    render(<GuideOverlay />);
    start([{ target, text: 'Here' }]);

    // Room on the left of the node: the box sits there, level with its top.
    expect(box().style.left).toBe('204px');
    expect(box().style.top).toBe(id === 'a1' ? '100px' : '300px');
    expect(useGraphStore.getState().focusNodeId).toBeNull();
  });

  it.each(['node:gone', 'type:Goal', 'node:', 'nowhere'])(
    'falls back to the centre for %s',
    (target) => {
      useGraphStore.setState({ nodes: [{ id: 'a1', type: 'Actor' }] });
      canvasNode('a1', { left: 600, top: 100, width: 200, height: 60 });
      render(<GuideOverlay />);
      start([{ target, text: 'Here' }]);
      expect(box().style.left).toBe('50%');
      expect(box().style.top).toBe('50%');
    }
  );

  it('pans to an off-screen target node once, not again as nodes are added', () => {
    useGraphStore.setState({ nodes: [{ id: 'a1', type: 'Actor' }] });
    canvasNode('a1', { left: 5000, top: 100, width: 200, height: 60 });
    render(<GuideOverlay />);
    start([{ target: 'node:a1', text: 'Here' }]);
    expect(useGraphStore.getState().focusNodeId).toBe('a1');
    const visits = useGraphStore.getState().navHistory.length;

    act(() => useGraphStore.getState().clearFocusNode());
    act(() => useGraphStore.setState((s) => ({ nodes: [...s.nodes, { id: 'b1', type: 'Risk' }] })));
    expect(useGraphStore.getState().focusNodeId).toBeNull();
    expect(useGraphStore.getState().navHistory).toHaveLength(visits);
  });

  it('points at a target node the canvas draws only after the step shows', async () => {
    useGraphStore.setState({ nodes: [{ id: 'a1', type: 'Actor' }] });
    render(<GuideOverlay />);
    start([{ target: 'node:a1', text: 'Here' }]);
    expect(box().style.left).toBe('50%');

    await act(async () => {
      canvasNode('a1', { left: 600, top: 100, width: 200, height: 60 });
    });
    expect(box().style.left).toBe('204px');
  });

  it('skips steps that need the assistant when there is none', () => {
    render(<GuideOverlay />);
    const steps = [
      { text: 'One' },
      { target: 'chat', text: 'Chat' },
      { type: 'fill_chat_input', target: 'canvas', text: 'Fill' },
      { type: 'tooltip', action: 'toggle_chat', text: 'Toggle' },
      { text: 'Two' },
    ];
    start(steps, { assistantAvailable: false });
    expect(screen.getByText(counter(1, 2))).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: g.next }));
    expect(screen.getByText('Two')).toBeInTheDocument();
    act(() => useGraphStore.getState().stopGuide());

    start(steps, { assistantAvailable: true });
    expect(screen.getByText(counter(1, 5))).toBeInTheDocument();
  });

  it('does not start a guide when every step needs the missing assistant', () => {
    render(<GuideOverlay />);
    start([{ target: 'chat', text: 'Chat' }], { assistantAvailable: false });
    expect(useGraphStore.getState().guide.isActive).toBe(false);
  });

  it('walks a guide longer than five steps and offers Stop on every one', () => {
    render(<GuideOverlay />);
    const steps = Array.from({ length: 8 }, (_, i) => ({ title: `T${i}`, text: `S${i}` }));
    start(steps);
    for (let i = 0; i < 8; i += 1) {
      expect(screen.getByRole('heading', { name: `T${i}` })).toBeInTheDocument();
      expect(screen.getByText(counter(i + 1, 8))).toBeInTheDocument();
      expect(screen.getByRole('button', { name: g.stop })).toBeEnabled();
      fireEvent.click(screen.getByRole('button', { name: i === 7 ? g.close : g.next }));
    }
    expect(useGraphStore.getState().guide.isActive).toBe(false);
  });
});
