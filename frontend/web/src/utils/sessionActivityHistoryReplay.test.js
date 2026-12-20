// covers: frontend/web/src/utils/sessionActivity.js
import { describe, it, expect, vi } from 'vitest';
import { flushCanvasForCapture } from './captureFlush';
import { buildCaptureContents } from './captureContents';
import {
  captureCanvasSession,
  replayCanvasHistory,
  createHistoryReplayQueue,
} from './sessionActivity';

describe('replayCanvasHistory', () => {
  it('publishes and confirms pending canvas edits before replay, then waits for the stream', async () => {
    const calls = [];
    const sync = {
      sessionId: '1234-5678',
      flushPending: vi.fn(async () => calls.push('flush')),
      waitForRevision: vi.fn(async () => calls.push('stream')),
    };
    const replay = vi.fn(async () => {
      calls.push('replay');
      return { revision: 3 };
    });
    const result = await replayCanvasHistory({
      sessionId: sync.sessionId,
      clientId: 'me',
      activityId: 'entry-1',
      getSync: () => sync,
      replay,
      snapshot: async () => calls.push('snapshot'),
    });
    expect(calls).toEqual(['snapshot', 'flush', 'replay', 'stream']);
    expect(replay).toHaveBeenCalledWith(sync.sessionId, 'me', 'entry-1');
    expect(result).toEqual({ revision: 3 });
    expect(sync.waitForRevision).toHaveBeenCalledWith(3);
  });

  it('does not replay when pending writes fail or the session switches', async () => {
    const replay = vi.fn();
    const sync = { sessionId: '1234-5678', flushPending: vi.fn().mockRejectedValue(new Error()) };
    const args = {
      sessionId: sync.sessionId,
      clientId: 'me',
      getSync: () => sync,
      replay,
      snapshot: async () => {},
    };
    await expect(replayCanvasHistory(args)).rejects.toBeInstanceOf(Error);
    await replayCanvasHistory({ ...args, getSync: () => ({ sessionId: '8765-4321' }) });
    expect(replay).not.toHaveBeenCalled();
  });
});

describe('createHistoryReplayQueue', () => {
  it('queues keyboard undo, redo and drawer undo until each replay stream completes', async () => {
    const enqueue = createHistoryReplayQueue();
    const releases = [];
    const calls = [];
    const sync = {
      sessionId: '1234-5678',
      flushPending: async () => {},
      waitForRevision: (revision) =>
        new Promise((resolve) => {
          calls.push(`stream:${revision}`);
          releases.push(resolve);
        }),
    };
    const run = (action, revision) =>
      enqueue(() =>
        replayCanvasHistory({
          sessionId: sync.sessionId,
          clientId: 'me',
          getSync: () => sync,
          snapshot: async () => calls.push(`snapshot:${action}`),
          replay: async () => {
            calls.push(action);
            return { revision };
          },
        })
      );
    const undo = run('undo', 1);
    const redo = run('redo', 2);
    let drawerSettled = false;
    const drawer = run('drawer', 3).then(() => {
      drawerSettled = true;
    });
    await vi.waitFor(() => expect(releases).toHaveLength(1));
    expect(calls).toEqual(['snapshot:undo', 'undo', 'stream:1']);
    expect(drawerSettled).toBe(false);
    releases[0]();
    await undo;
    await vi.waitFor(() => expect(releases).toHaveLength(2));
    expect(calls).toEqual([
      'snapshot:undo',
      'undo',
      'stream:1',
      'snapshot:redo',
      'redo',
      'stream:2',
    ]);
    expect(drawerSettled).toBe(false);
    releases[1]();
    await redo;
    await vi.waitFor(() => expect(releases).toHaveLength(3));
    expect(calls.slice(-3)).toEqual(['snapshot:drawer', 'drawer', 'stream:3']);
    expect(drawerSettled).toBe(false);
    releases[2]();
    await drawer;
    expect(drawerSettled).toBe(true);
  });

  it('rejects the failing caller and continues processing queued requests', async () => {
    const enqueue = createHistoryReplayQueue();
    const error = new Error('replay failed');
    const failed = enqueue(async () => {
      throw error;
    });
    const next = vi.fn(async () => 'undone');
    const queued = enqueue(next);
    await expect(failed).rejects.toBe(error);
    await expect(queued).resolves.toBe('undone');
    expect(next).toHaveBeenCalledOnce();
  });
});

describe('captureCanvasSession', () => {
  it('flushes a layout hold before the snapshot and pending edits, then saves the read revision', async () => {
    const calls = [];
    const sync = {
      sessionId: 'source',
      flushPending: async () => calls.push('flush'),
      _renderHolds: 1,
    };
    const save = vi.fn(async (...args) => {
      calls.push('save');
      return { session_url: '/link', args };
    });
    const pending = captureCanvasSession({
      sessionId: 'source',
      name: 'View',
      snapshot: async () => calls.push('snapshot'),
      getSync: () => sync,
      capture: () =>
        flushCanvasForCapture({
          getSync: () => sync,
          sessionId: 'source',
          isCurrent: () => true,
          requestSnapshot: (done) => {
            calls.push('held snapshot');
            done();
            return () => {};
          },
          onReady: () => calls.push('capture'),
        }),
      isCurrent: () => true,
      read: async () => {
        calls.push('read');
        return { seq: 12 };
      },
      save,
    });
    await new Promise((resolve) => setTimeout(resolve, 60));
    expect(calls).toEqual([]);
    sync._renderHolds = 0;
    const result = await pending;
    expect(calls).toEqual([
      'held snapshot',
      'flush',
      'capture',
      'snapshot',
      'flush',
      'read',
      'save',
    ]);
    expect(save).toHaveBeenCalledWith('source', 'View', 12);
    expect(result.session_url).toBe('/link');
  });

  it('never sends browser-computed positions to the source session', async () => {
    const sync = { sessionId: 'source', flushPending: async () => {}, sendOps: vi.fn() };
    const read = vi.fn(async () => ({ seq: 4, state: { positions: {} } }));
    const save = vi.fn(async () => ({ success: true }));
    await captureCanvasSession({
      sessionId: 'source',
      name: 'View',
      snapshot: async () => {},
      getSync: () => sync,
      capture: async () =>
        buildCaptureContents({
          baseline: { node_refs: ['computed'], positions: {} },
          nodes: [{ id: 'computed', position: { x: 3, y: 4 } }],
        }),
      isCurrent: () => true,
      read,
      save,
    });
    expect(sync.sendOps).not.toHaveBeenCalled();
    expect(read).toHaveBeenCalledOnce();
    expect(save).toHaveBeenCalledWith('source', 'View', 4);
  });

  it('does not capture after a session switch or a failed flush', async () => {
    for (const failure of ['switch', 'flush', 'capture']) {
      const save = vi.fn();
      const sync = {
        sessionId: 'source',
        flushPending: async () => {
          if (failure === 'flush') throw new Error();
        },
      };
      let checks = 0;
      await expect(
        captureCanvasSession({
          sessionId: 'source',
          name: 'View',
          snapshot: async () => {},
          getSync: () => sync,
          capture: async () => {
            throw new Error('capture failed');
          },
          isCurrent: () => failure !== 'switch' || ++checks === 1,
          read: async () => ({ seq: 1 }),
          save,
        })
      ).rejects.toThrow();
      expect(save).not.toHaveBeenCalled();
    }
  });
});
