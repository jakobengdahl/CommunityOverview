import { useCallback, useEffect, useRef, useState } from 'react';
import * as api from '../services/api';

const NEXT_KEYS = new Set(['ArrowRight', 'ArrowDown', 'PageDown']);
const PREVIOUS_KEYS = new Set(['ArrowLeft', 'ArrowUp', 'PageUp']);

function isTypingTarget(target) {
  return (
    target instanceof Element &&
    (target.matches('input, textarea, select') || target.isContentEditable)
  );
}

/**
 * Stepping through the session's frames in presentation mode. Entering it
 * with frames moves to the first; the arrow keys (and Page Up/Down, as a
 * presentation clicker sends) step, stopping at either end. Each step is a
 * camera request, so it glides, or jumps for a viewer who asked for reduced
 * motion (useViewportRequest). Esc still ends presentation mode itself.
 *
 * With "bring everyone along" on, every step also summons the session's other
 * viewers to the frame, through the same summon-to-viewport they already know.
 */
export function usePresentationFrames({
  active,
  frames,
  sessionId,
  requestViewport,
  showNotification,
  t,
}) {
  const [index, setIndex] = useState(-1);
  const [bringAlong, setBringAlong] = useState(false);
  // For a step taken before React re-renders with a just-toggled value.
  const bringAlongRef = useRef(false);
  const count = active ? frames.length : 0;
  const hasFrames = count > 0;
  // Entering presentation with frames (or gaining the first while in it)
  // starts at the first; leaving it also ends bringing everyone along.
  const [scope, setScope] = useState({ active: false, hasFrames: false });
  if (scope.active !== active || scope.hasFrames !== hasFrames) {
    setScope({ active, hasFrames });
    setIndex(hasFrames ? 0 : -1);
    if (!active) setBringAlong(false);
  }
  // A frame deleted while presenting leaves the index pointing past the end.
  const current = hasFrames ? Math.min(index, count - 1) : -1;

  const summon = useCallback(
    (frame) =>
      api
        .summonSessionViewport(sessionId, api.getClientId(), frame.area)
        .catch(() => showNotification('error', t('summon.failed'))),
    [sessionId, showNotification, t]
  );

  const goTo = useCallback(
    (next) => {
      const frame = frames[next];
      if (!frame) return;
      setIndex(next);
      requestViewport({ bounds: frame.area });
      if (bringAlongRef.current) summon(frame);
    },
    [frames, requestViewport, summon]
  );

  const next = useCallback(() => goTo(current + 1), [goTo, current]);
  const previous = useCallback(() => current > 0 && goTo(current - 1), [goTo, current]);

  const toggleBringAlong = useCallback(() => {
    const on = !bringAlongRef.current;
    bringAlongRef.current = on;
    setBringAlong(on);
    if (on && frames[current]) summon(frames[current]);
  }, [frames, current, summon]);

  useEffect(() => {
    if (!active) bringAlongRef.current = false;
    if (hasFrames) requestViewport({ bounds: frames[0].area });
    // Only starting over (above) moves the camera to the first frame.
  }, [active, hasFrames]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!hasFrames) return undefined;
    const onKeyDown = (event) => {
      if (event.altKey || event.ctrlKey || event.metaKey || isTypingTarget(event.target)) return;
      if (NEXT_KEYS.has(event.key)) {
        event.preventDefault();
        next();
      } else if (PREVIOUS_KEYS.has(event.key)) {
        event.preventDefault();
        previous();
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [hasFrames, next, previous]);

  return {
    count,
    index: current,
    frame: current >= 0 ? frames[current] : null,
    next,
    previous,
    bringAlong,
    toggleBringAlong,
  };
}
