import { useEffect, useLayoutEffect, useRef, useState } from 'react';

const STORAGE_PREFIX = 'graph-marks-legend:';
const KEY_STEP = 16;
const ARROW_STEPS = {
  ArrowLeft: [-KEY_STEP, 0],
  ArrowRight: [KEY_STEP, 0],
  ArrowUp: [0, -KEY_STEP],
  ArrowDown: [0, KEY_STEP],
};

function readStored(storageKey) {
  if (!storageKey) return {};
  try {
    const value = JSON.parse(window.localStorage.getItem(STORAGE_PREFIX + storageKey));
    return value && typeof value === 'object' ? value : {};
  } catch {
    return {};
  }
}

function writeStored(storageKey, value) {
  if (!storageKey) return;
  try {
    window.localStorage.setItem(STORAGE_PREFIX + storageKey, JSON.stringify(value));
  } catch {
    // Storage full or disabled: the legend still works, it just isn't remembered.
  }
}

// Keep the whole legend inside the canvas it is positioned in.
function clampToCanvas(position, element) {
  const canvas = element?.offsetParent;
  if (!canvas) return position;
  return {
    x: Math.min(Math.max(0, position.x), Math.max(0, canvas.clientWidth - element.offsetWidth)),
    y: Math.min(Math.max(0, position.y), Math.max(0, canvas.clientHeight - element.offsetHeight)),
  };
}

/**
 * The legend of node marks. It starts at the canvas corner the host reserves
 * for it (CSS variables --graph-marks-legend-left/-bottom), can be dragged or
 * moved with the arrow keys anywhere inside the canvas, and collapsed. With a
 * storageKey (the session id) its position and collapsed state are remembered.
 */
function MarksLegend({
  entries,
  storageKey = null,
  title = 'Legend',
  moveLabel = 'Move legend',
  collapseLabel = 'Collapse legend',
  expandLabel = 'Expand legend',
}) {
  const ref = useRef(null);
  const dragRef = useRef(null);
  const [stored] = useState(() => readStored(storageKey));
  const [position, setPosition] = useState(stored.position || null);
  const [collapsed, setCollapsed] = useState(!!stored.collapsed);

  const [windowSize, setWindowSize] = useState(0);

  useEffect(() => {
    const onResize = () => setWindowSize((n) => n + 1);
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  // A placed legend stays inside the canvas when it grows (expanded, more
  // entries) or the canvas shrinks (resize, a remembered position).
  useLayoutEffect(() => {
    if (!position) return;
    const clamped = clampToCanvas(position, ref.current);
    if (clamped.x !== position.x || clamped.y !== position.y) setPosition(clamped);
  }, [position, collapsed, entries.length, windowSize]);

  const moveTo = (next, remember) => {
    const clamped = clampToCanvas(next, ref.current);
    setPosition(clamped);
    if (remember) writeStored(storageKey, { position: clamped, collapsed });
  };

  const currentPosition = () => position || { x: ref.current.offsetLeft, y: ref.current.offsetTop };

  const handlePointerDown = (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture?.(event.pointerId);
    dragRef.current = { pointerX: event.clientX, pointerY: event.clientY, ...currentPosition() };
  };

  const handlePointerMove = (event) => {
    const drag = dragRef.current;
    if (!drag) return;
    const dx = event.clientX - drag.pointerX;
    const dy = event.clientY - drag.pointerY;
    // A press without a move leaves the legend where it is, unpinned.
    if (!drag.moved && dx === 0 && dy === 0) return;
    drag.moved = true;
    moveTo({ x: drag.x + dx, y: drag.y + dy });
  };

  const handlePointerUp = (event) => {
    const drag = dragRef.current;
    if (!drag) return;
    dragRef.current = null;
    const dx = event.clientX - drag.pointerX;
    const dy = event.clientY - drag.pointerY;
    if (!drag.moved && dx === 0 && dy === 0) return;
    moveTo({ x: drag.x + dx, y: drag.y + dy }, true);
  };

  const handleKeyDown = (event) => {
    const step = ARROW_STEPS[event.key];
    if (!step) return;
    event.preventDefault();
    const from = currentPosition();
    moveTo({ x: from.x + step[0], y: from.y + step[1] }, true);
  };

  const toggleCollapsed = () => {
    const next = !collapsed;
    setCollapsed(next);
    writeStored(storageKey, { position, collapsed: next });
  };

  const style = position
    ? { left: position.x, top: position.y, right: 'auto', bottom: 'auto' }
    : undefined;

  return (
    <div
      ref={ref}
      className={`graph-marks-legend${collapsed ? ' is-collapsed' : ''}`}
      style={style}
      role="region"
      aria-label={title}
    >
      <div className="graph-marks-legend-header">
        <button
          type="button"
          className="graph-marks-legend-handle"
          aria-label={moveLabel}
          title={moveLabel}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerUp}
          onPointerCancel={() => {
            dragRef.current = null;
          }}
          onKeyDown={handleKeyDown}
        >
          <span aria-hidden="true" className="graph-marks-legend-grip">
            ⠿
          </span>
          {title}
          {collapsed && <span className="graph-marks-legend-count"> ({entries.length})</span>}
        </button>
        <button
          type="button"
          className="graph-marks-legend-toggle"
          aria-expanded={!collapsed}
          aria-label={collapsed ? expandLabel : collapseLabel}
          title={collapsed ? expandLabel : collapseLabel}
          onClick={toggleCollapsed}
        >
          <span aria-hidden="true">{collapsed ? '▸' : '▾'}</span>
        </button>
      </div>
      {!collapsed && (
        <ul className="graph-marks-legend-entries">
          {entries.map((entry) => (
            <li key={`${entry.color}::${entry.label}`} className="graph-marks-legend-entry">
              <span className="graph-marks-legend-dot" style={{ backgroundColor: entry.color }} />
              {entry.label && (
                <span className="graph-marks-legend-label" title={entry.label}>
                  {entry.label}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default MarksLegend;
