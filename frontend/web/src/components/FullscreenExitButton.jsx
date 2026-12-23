import { useCallback, useEffect, useRef, useState } from 'react';
import { XLg } from 'react-bootstrap-icons';

export const CONTROLS_IDLE_MS = 3000;

const WAKE_EVENTS = ['pointermove', 'pointerdown', 'keydown'];
const ACTIVATION_KEYS = ['Enter', ' '];

// `children` (the frame stepping controls) join the control row and fade
// with it; without frames only the close button is shown.
function FullscreenExitButton({ onExit, label, children = null }) {
  const buttonRef = useRef(null);
  const timerRef = useRef(null);
  const swallowedKeyRef = useRef(null);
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

  // The button keeps focus while faded, so a key pressed on an apparently
  // empty screen only wakes it and must not exit. Space activates on keyup,
  // after its keydown has already woken the control, hence the remembered key.
  const onKeyDown = useCallback(
    (event) => {
      if (idle && ACTIVATION_KEYS.includes(event.key)) {
        event.preventDefault();
        swallowedKeyRef.current = event.key;
      }
    },
    [idle]
  );

  const onKeyUp = useCallback((event) => {
    if (swallowedKeyRef.current === event.key) {
      event.preventDefault();
      swallowedKeyRef.current = null;
    }
  }, []);

  return (
    <>
      {children && (
        <div
          className="presentation-frame-controls"
          data-idle={idle ? 'true' : 'false'}
          onFocus={wake}
        >
          {children}
        </div>
      )}
      <button
        ref={buttonRef}
        type="button"
        className="fullscreen-canvas-exit"
        data-idle={idle ? 'true' : 'false'}
        onClick={onExit}
        onFocus={wake}
        onKeyDown={onKeyDown}
        onKeyUp={onKeyUp}
        aria-label={label}
        title={label}
      >
        <XLg size={18} aria-hidden="true" />
      </button>
    </>
  );
}

export default FullscreenExitButton;
