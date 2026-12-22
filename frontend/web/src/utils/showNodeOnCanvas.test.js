import { describe, it, expect, vi } from 'vitest';
import { showNodeOnCanvas } from './showNodeOnCanvas';
import * as api from '../services/api';

vi.mock('../services/api', () => ({ getRelatedNodes: vi.fn() }));

describe('showNodeOnCanvas', () => {
  it('adds an unshown node through the anchored placement in the view, with no focus move', async () => {
    api.getRelatedNodes.mockResolvedValue({ edges: [] });
    const state = {
      nodes: [],
      hiddenNodeIds: [],
      addNodesToVisualization: vi.fn(),
      publishMembership: vi.fn(),
      setFocusNodeId: vi.fn(),
    };
    vi.useFakeTimers();
    await showNodeOnCanvas({ id: 'n1' }, state);
    vi.runAllTimers();
    vi.useRealTimers();

    expect(state.publishMembership).toHaveBeenCalledWith('nodes_added', ['n1'], {
      nodes: [{ id: 'n1' }],
      placeNear: 'view',
      onDrawn: null,
    });
    expect(state.setFocusNodeId).not.toHaveBeenCalled();
  });

  it('with focus, centres a card new to the view once drawn, unless superseded', async () => {
    api.getRelatedNodes.mockResolvedValue({ edges: [] });
    const state = {
      nodes: [],
      hiddenNodeIds: [],
      addNodesToVisualization: vi.fn(),
      publishMembership: vi.fn(),
      setFocusNodeId: vi.fn(),
    };
    let current = true;
    await showNodeOnCanvas({ id: 'n1' }, state, () => current, { focus: true });
    const { onDrawn } = state.publishMembership.mock.calls[0][2];
    onDrawn();
    expect(state.setFocusNodeId).toHaveBeenCalledWith('n1');

    current = false;
    onDrawn();
    expect(state.setFocusNodeId).toHaveBeenCalledTimes(1);
  });
});
