import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act, fireEvent } from '@testing-library/react';
import * as api from '../services/api';
import { usePresentationFrames } from './usePresentationFrames';

const area = (x) => ({ x, y: 0, width: 100, height: 50 });
const FRAMES = [
  { id: 'a', name: 'A', order: 0, area: area(0) },
  { id: 'b', name: 'B', order: 1, area: area(200) },
];

function setup({ active = true, frames = FRAMES } = {}) {
  const requestViewport = vi.fn();
  const showNotification = vi.fn();
  const props = {
    active,
    frames,
    sessionId: '1234-5678',
    requestViewport,
    showNotification,
    t: (key) => key,
  };
  const hook = renderHook((p) => usePresentationFrames(p), { initialProps: props });
  return { ...hook, props, requestViewport };
}

const key = (k, target = document) => act(() => fireEvent.keyDown(target, { key: k }));

describe('usePresentationFrames', () => {
  beforeEach(() => {
    vi.spyOn(api, 'summonSessionViewport').mockResolvedValue({ connected_clients: 2 });
    vi.spyOn(api, 'getClientId').mockReturnValue('me');
  });

  it('starts at the first frame and the arrow keys step through them, stopping at the ends', () => {
    const { result, requestViewport } = setup();
    expect(result.current.index).toBe(0);
    expect(requestViewport).toHaveBeenLastCalledWith({ bounds: area(0) });

    key('ArrowRight');
    expect(result.current.frame.id).toBe('b');
    expect(requestViewport).toHaveBeenLastCalledWith({ bounds: area(200) });
    key('ArrowRight');
    expect(result.current.index).toBe(1);

    key('ArrowLeft');
    key('ArrowUp');
    expect(result.current.index).toBe(0);
    expect(requestViewport).toHaveBeenCalledTimes(3);
  });

  it('does not step while typing, or outside presentation mode', () => {
    const input = document.body.appendChild(document.createElement('input'));
    const { result, rerender, props, requestViewport } = setup();
    key('ArrowRight', input);
    expect(result.current.index).toBe(0);
    input.remove();

    rerender({ ...props, active: false });
    requestViewport.mockClear();
    key('ArrowRight');
    expect(result.current.count).toBe(0);
    expect(requestViewport).not.toHaveBeenCalled();
  });

  it('brings everyone along to each frame only while switched on, and not after leaving', async () => {
    const { result, rerender, props } = setup();
    key('ArrowRight');
    expect(api.summonSessionViewport).not.toHaveBeenCalled();

    act(() => result.current.toggleBringAlong());
    expect(api.summonSessionViewport).toHaveBeenLastCalledWith('1234-5678', 'me', area(200));
    key('ArrowLeft');
    expect(api.summonSessionViewport).toHaveBeenLastCalledWith('1234-5678', 'me', area(0));

    rerender({ ...props, active: false });
    rerender(props);
    expect(result.current.bringAlong).toBe(false);
    key('ArrowRight');
    expect(api.summonSessionViewport).toHaveBeenCalledTimes(2);
  });
});
