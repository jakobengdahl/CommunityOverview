import { useRef, useState } from 'react';
import { MIN_FRAME_SCREEN_PX, modelAreaToScreen, screenRectToModel } from '../utils/sessionFrames';

function rectOf(drag) {
  return {
    x: Math.min(drag.x0, drag.x1),
    y: Math.min(drag.y0, drag.y1),
    width: Math.abs(drag.x1 - drag.x0),
    height: Math.abs(drag.y1 - drag.y0),
  };
}

function boxStyle(rect) {
  return { left: rect.x, top: rect.y, width: rect.width, height: rect.height };
}

/**
 * Drag a rectangle over the canvas to make a frame. Laid over the canvas
 * while drawing, so the user cannot pan it; `viewport` is the canvas's
 * current `{x, y, zoom}` (the host keeps it current when Show or a summon
 * moves the camera), and the outlines and `onDraw`'s model-space area follow it.
 */
function FrameDrawOverlay({ frames, viewport, onDraw, label }) {
  const rootRef = useRef(null);
  const [drag, setDrag] = useState(null);

  const point = (event) => {
    const box = rootRef.current.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  };

  const onPointerDown = (event) => {
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture?.(event.pointerId);
    const p = point(event);
    setDrag({ x0: p.x, y0: p.y, x1: p.x, y1: p.y });
  };

  const onPointerMove = (event) => {
    if (!drag) return;
    const p = point(event);
    setDrag({ ...drag, x1: p.x, y1: p.y });
  };

  const onPointerUp = (event) => {
    if (!drag) return;
    const p = point(event);
    const rect = rectOf({ ...drag, x1: p.x, y1: p.y });
    setDrag(null);
    if (rect.width < MIN_FRAME_SCREEN_PX || rect.height < MIN_FRAME_SCREEN_PX) return;
    const area = screenRectToModel(rect, viewport);
    if (area) onDraw(area);
  };

  return (
    <div
      ref={rootRef}
      className="frame-draw-overlay"
      role="application"
      aria-label={label}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={() => setDrag(null)}
    >
      {viewport &&
        frames.map((frame, i) => (
          <div
            key={frame.id}
            className="frame-draw-outline"
            style={boxStyle(modelAreaToScreen(frame.area, viewport))}
          >
            <span>
              {i + 1}. {frame.name}
            </span>
          </div>
        ))}
      {drag && <div className="frame-draw-rect" style={boxStyle(rectOf(drag))} />}
    </div>
  );
}

export default FrameDrawOverlay;
