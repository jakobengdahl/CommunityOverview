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
    });
    expect(state.setFocusNodeId).not.toHaveBeenCalled();
  });
});
