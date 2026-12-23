import { useCallback, useState } from 'react';
import { applyFrameOp, newFrame, reorderFrameOps, sortFrames } from '../utils/sessionFrames';

const NO_FRAMES = Object.freeze([]);

/**
 * The current session's frames. `adoptFrames` takes them from a loaded
 * session payload, `applyRemoteFrameOp` from another client's op; local
 * edits apply at once and leave through `send(ops)` (the sync client), whose
 * own echo is never re-applied. Frames held for another session read as none,
 * so a switch never shows the session left's frames.
 */
export function useSessionFrames({ sessionId, send }) {
  const [held, setHeld] = useState({ sessionId: null, frames: NO_FRAMES });
  const frames = held.sessionId === sessionId ? held.frames : NO_FRAMES;

  const adoptFrames = useCallback((id, list) => {
    setHeld({ sessionId: id, frames: sortFrames(list) });
  }, []);

  const applyOps = useCallback(
    (ops) =>
      setHeld((prev) => ({
        sessionId,
        frames: ops.reduce(applyFrameOp, prev.sessionId === sessionId ? prev.frames : NO_FRAMES),
      })),
    [sessionId]
  );

  const applyRemoteFrameOp = useCallback((op) => applyOps([op]), [applyOps]);

  const commit = useCallback(
    (ops) => {
      if (!ops.length) return;
      applyOps(ops);
      send(ops);
    },
    [applyOps, send]
  );

  const addFrame = useCallback(
    (area, name) => {
      const frame = newFrame(frames, area, name);
      commit([{ op: 'frame_upserted', frame }]);
      return frame;
    },
    [frames, commit]
  );

  const renameFrame = useCallback(
    (frameId, name) => {
      const frame = frames.find((f) => f.id === frameId);
      if (!frame || frame.name === name) return;
      commit([{ op: 'frame_upserted', frame: { ...frame, name } }]);
    },
    [frames, commit]
  );

  const moveFrame = useCallback(
    (frameId, delta) => commit(reorderFrameOps(frames, frameId, delta)),
    [frames, commit]
  );

  const deleteFrame = useCallback(
    (frameId) => commit([{ op: 'frame_deleted', frame_id: frameId }]),
    [commit]
  );

  return { frames, adoptFrames, applyRemoteFrameOp, addFrame, renameFrame, moveFrame, deleteFrame };
}
