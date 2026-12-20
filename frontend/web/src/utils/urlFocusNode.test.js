import { describe, it, expect, vi } from 'vitest';
import { openUrlFocusNode } from './urlFocusNode';

const run = (overrides) => {
  const params = {
    nodeId: 'n1',
    sessionBootstrap: null,
    isCurrent: () => true,
    getNodeDetails: vi.fn().mockResolvedValue({ success: true, node: { id: 'n1' } }),
    showNode: vi.fn(),
    onNotFound: vi.fn(),
    ...overrides,
  };
  return openUrlFocusNode(params).then((node) => ({ node, ...params }));
};

describe('openUrlFocusNode', () => {
  it('shows the card only after the session load settles, even a failed one', async () => {
    let fail;
    const sessionBootstrap = new Promise((_, reject) => (fail = reject));
    const getNodeDetails = vi.fn().mockResolvedValue({ success: true, node: { id: 'n1' } });
    const pending = run({ sessionBootstrap, getNodeDetails });
    await Promise.resolve();
    expect(getNodeDetails).not.toHaveBeenCalled();
    fail(new Error('load failed'));
    const { node, showNode, onNotFound } = await pending;
    expect(showNode).toHaveBeenCalledWith({ id: 'n1' });
    expect(node).toEqual({ id: 'n1' });
    expect(onNotFound).not.toHaveBeenCalled();
  });

  it.each([
    ['unknown (404)', () => Promise.reject(Object.assign(new Error('x'), { status: 404 }))],
    [
      'access-controlled (403)',
      () => Promise.reject(Object.assign(new Error('x'), { status: 403 })),
    ],
    ['an unsuccessful reply', () => Promise.resolve({ success: false })],
  ])('reports an %s card as not found, showing nothing', async (_, reply) => {
    const { node, showNode, onNotFound } = await run({ getNodeDetails: vi.fn(reply) });
    expect(onNotFound).toHaveBeenCalledTimes(1);
    expect(showNode).not.toHaveBeenCalled();
    expect(node).toBeNull();
  });

  it('does nothing once the user has left the session during the lookup', async () => {
    let current = true;
    const getNodeDetails = vi.fn(async () => {
      current = false;
      return { success: false };
    });
    const { showNode, onNotFound } = await run({ getNodeDetails, isCurrent: () => current });
    expect(showNode).not.toHaveBeenCalled();
    expect(onNotFound).not.toHaveBeenCalled();
  });
});
