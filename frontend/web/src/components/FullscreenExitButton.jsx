import { useCallback, useEffect, useRef, useState } from 'react';
import { XLg } from 'react-bootstrap-icons';

export const CONTROLS_IDLE_MS = 3000;

const WAKE_EVENTS = ['pointermove', 'pointerdown', 'keydown'];

function FullscreenExitButton({ onExit, label }) {
  const buttonRef = useRef(null);
  const timerRef = useRef(null);
  const [idle, setIdle] = useState(false);

  // Any movement, key or focus shows the control row again and restarts the
  // countdown, so nothing but the graph stays on a projector.
  const wake = useCallback(() => {
    setIdle(false);
    clearTimeout(timerRef.current);
    timerRef.current = setTimeout(() => setIdle(true), CONTROLS_IDLE_MS);
  }, []);

  useEffect(() => {
    timerRef.current = setTimeout(() => setIdle(true), CONTROLS_IDLE_MS);
    buttonRef.current?.focus();
    WAKE_EVENTS.forEach((type) => document.addEventListener(type, wake));
    return () => {
      clearTimeout(timerRef.current);
      WAKE_EVENTS.forEach((type) => document.removeEventListener(type, wake));
    };
  }, [wake]);

  return (
    <button
      ref={buttonRef}
      type="button"
      className="fullscreen-canvas-exit"
      data-idle={idle ? 'true' : 'false'}
      onClick={onExit}
      onFocus={wake}
      aria-label={label}
      title={label}
    >
      <XLg size={18} aria-hidden="true" />
    </button>
  );
}

export default FullscreenExitButton;
