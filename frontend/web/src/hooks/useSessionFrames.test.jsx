// covers: frontend/web/src/hooks/useSessionFrames.js, frontend/web/src/utils/sessionFrames.js
import { describe, it, expect, vi } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { useSessionFrames } from './useSessionFrames';
import {
  applyFrameOp,
  modelAreaToScreen,
  reorderFrameOps,
  screenRectToModel,
} from '../utils/sessionFrames';

const AREA = { x: 0, y: 0, width: 100, height: 50 };
const frame = (id, order, name = id) => ({ id, name, order, area: AREA });

function setup(sessionId = 's1') {
  const send = vi.fn();
  const hook = renderHook((props) => useSessionFrames(props), {
    initialProps: { sessionId, send },
  });
  return { ...hook, send };
}

describe('sessionFrames', () => {
  it('applies frame ops last-write-wins per id, in order, and skips malformed frames', () => {
    let frames = [frame('b', 1), frame('a', 0)].reduce(
      (list, f) => applyFrameOp(list, { op: 'frame_upserted', frame: f }),
      []
    );
    expect(frames.map((f) => f.id)).toEqual(['a', 'b']);
    frames = applyFrameOp(frames, { op: 'frame_upserted', frame: frame('a', 2, 'renamed') });
    expect(frames.map((f) => [f.id, f.name])).toEqual([
      ['b', 'b'],
      ['a', 'renamed'],
    ]);
    const malformed = { ...frame('c', 0), area: { ...AREA, width: 0 } };
    expect(applyFrameOp(frames, { op: 'frame_upserted', frame: malformed })).toBe(frames);
    expect(applyFrameOp(frames, { op: 'frame_deleted', frame_id: 'b' }).map((f) => f.id)).toEqual([
      'a',
    ]);
  });

  it('reorders by swapping with the neighbour, also when two frames share an order', () => {
    const swapped = reorderFrameOps([frame('a', 0), frame('b', 1)], 'a', 1);
    expect(swapped.map((op) => [op.frame.id, op.frame.order])).toEqual([
      ['a', 1],
      ['b', 0],
    ]);
    const tied = [frame('a', 3), frame('b', 3)];
    const moved = reorderFrameOps(tied, 'a', 1).reduce(applyFrameOp, tied);
    expect(moved.map((f) => f.id)).toEqual(['b', 'a']);
    expect(reorderFrameOps(tied, 'b', 1)).toEqual([]);
  });

  it('maps a screen rectangle to the model area the camera shows there, and back', () => {
    const viewport = { x: -40, y: 20, zoom: 2 };
    const rect = { x: 60, y: 120, width: 200, height: 100 };
    const area = screenRectToModel(rect, viewport);
    expect(area).toEqual({ x: 50, y: 50, width: 100, height: 50 });
    expect(modelAreaToScreen(area, viewport)).toEqual(rect);
    expect(screenRectToModel(rect, { x: 0, y: 0, zoom: 0 })).toBeNull();
  });
});

describe('useSessionFrames', () => {
  it('holds a loaded session’s frames in order, and none for another session', () => {
    const { result, rerender, send } = setup('s1');
    act(() => result.current.adoptFrames('s1', [frame('b', 1), frame('a', 0)]));
    expect(result.current.frames.map((f) => f.id)).toEqual(['a', 'b']);

    rerender({ sessionId: 's2', send });
    expect(result.current.frames).toEqual([]);
    // A session stored without frames loads with none.
    act(() => result.current.adoptFrames('s2', undefined));
    expect(result.current.frames).toEqual([]);
  });

  it('applies a local edit at once and sends it as a frame op', () => {
    const { result, send } = setup();
    act(() => result.current.adoptFrames('s1', []));
    let added;
    act(() => {
      added = result.current.addFrame(AREA, 'Intro');
    });
    expect(send).toHaveBeenLastCalledWith([{ op: 'frame_upserted', frame: added }]);
    expect(added).toMatchObject({ name: 'Intro', order: 0, area: AREA });

    act(() => result.current.renameFrame(added.id, 'Start'));
    expect(result.current.frames[0].name).toBe('Start');
    act(() => result.current.deleteFrame(added.id));
    expect(send).toHaveBeenLastCalledWith([{ op: 'frame_deleted', frame_id: added.id }]);
    expect(result.current.frames).toEqual([]);
  });

  it('applies another participant’s frame op without sending anything', () => {
    const { result, send } = setup();
    act(() => result.current.adoptFrames('s1', [frame('a', 0)]));
    act(() => result.current.applyRemoteFrameOp({ op: 'frame_upserted', frame: frame('b', 1) }));
    expect(result.current.frames.map((f) => f.id)).toEqual(['a', 'b']);
    expect(send).not.toHaveBeenCalled();
  });
});
