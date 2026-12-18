// covers: packages/ui-graph-canvas/src/components/MarksLegend.jsx
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, it, expect, beforeEach } from 'vitest';
import { render, screen, fireEvent, act } from '@testing-library/react';
import MarksLegend from '../src/components/MarksLegend';

const ENTRIES = [
  { color: '#EF4444', label: 'High priority' },
  { color: '#10B981', label: 'Reviewed' },
];

// jsdom has no layout: give the legend a size and a canvas to be clamped in.
function layOut(legend, { left = 56, top = 484 } = {}) {
  const props = {
    offsetParent: { clientWidth: 800, clientHeight: 600 },
    offsetWidth: 200,
    offsetHeight: 100,
    offsetLeft: left,
    offsetTop: top,
  };
  for (const [name, value] of Object.entries(props)) {
    Object.defineProperty(legend, name, { configurable: true, value });
  }
}

// jsdom has no PointerEvent constructor: a MouseEvent with a pointerId stands
// in, as in AnnotationToolbox.test.jsx.
function pointer(target, type, { x, y }) {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: y });
  Object.defineProperty(event, 'pointerId', { value: 1 });
  act(() => {
    target.dispatchEvent(event);
  });
}

function drag(handle, from, to) {
  pointer(handle, 'pointerdown', from);
  pointer(handle, 'pointermove', to);
  pointer(handle, 'pointerup', to);
}

const legend = () => screen.getByRole('region', { name: 'Legend' });
const handle = () => screen.getByRole('button', { name: 'Move legend' });

beforeEach(() => window.localStorage.clear());

describe('MarksLegend', () => {
  it('starts bottom-left at host-overridable offsets, never at the top-left header corner', () => {
    const css = readFileSync(join(process.cwd(), 'src/components/GraphCanvas.css'), 'utf8');
    const base = css.match(/\n\.graph-marks-legend \{([^}]*)\}/)[1];
    expect(base).toMatch(/left:\s*var\(--graph-marks-legend-left,/);
    expect(base).toMatch(/bottom:\s*var\(--graph-marks-legend-bottom,/);
    expect(base).not.toMatch(/\btop:/);
    expect(base).toMatch(/max-height:/);
    expect(css).toMatch(/\.graph-marks-legend-entries \{[^}]*overflow-y:\s*auto/);
  });

  it('collapses to its title and remembers that per session', () => {
    const { unmount } = render(<MarksLegend entries={ENTRIES} storageKey="s-1" />);
    fireEvent.click(screen.getByRole('button', { name: 'Collapse legend' }));

    expect(screen.queryByText('High priority')).toBeNull();
    expect(screen.getByRole('button', { name: 'Expand legend' })).toHaveAttribute(
      'aria-expanded',
      'false'
    );

    unmount();
    const { unmount: unmountAgain } = render(<MarksLegend entries={ENTRIES} storageKey="s-1" />);
    expect(screen.queryByText('High priority')).toBeNull();
    unmountAgain();
    render(<MarksLegend entries={ENTRIES} storageKey="s-2" />);
    expect(screen.getByText('High priority')).toBeInTheDocument();
  });

  it('drags within the canvas clear of the host chrome and is restored there', () => {
    const chrome = { top: 80, right: 64, bottom: 0, left: 128 };
    const { unmount, rerender } = render(
      <MarksLegend entries={ENTRIES} storageKey="s-1" insets={chrome} />
    );
    layOut(legend(), { left: 128, top: 484 });

    drag(handle(), { x: 100, y: 500 }, { x: 150, y: 300 });
    expect(legend().style.left).toBe('178px');
    expect(legend().style.top).toBe('284px');

    // Dragged past an edge, it stops where the chrome begins.
    drag(handle(), { x: 0, y: 0 }, { x: -5000, y: -5000 });
    expect(legend().style.left).toBe('128px');
    expect(legend().style.top).toBe('80px');
    drag(handle(), { x: 0, y: 0 }, { x: 5000, y: 5000 });
    expect(legend().style.left).toBe('536px');
    expect(legend().style.top).toBe('500px');

    // Chrome that grows over a placed legend (a panel opening) pushes it out.
    rerender(<MarksLegend entries={ENTRIES} storageKey="s-1" insets={{ ...chrome, right: 404 }} />);
    expect(legend().style.left).toBe('196px');

    unmount();
    render(<MarksLegend entries={ENTRIES} storageKey="s-1" insets={chrome} />);
    expect(legend().style.left).toBe('536px');
    expect(legend().style.top).toBe('500px');
  });

  it('never starts under the host chrome when its CSS start overlaps it', () => {
    const chrome = { top: 80, right: 0, bottom: 0, left: 128 };
    const { rerender } = render(<MarksLegend entries={ENTRIES} insets={chrome} />);
    // Its CSS start right of an open session drawer.
    layOut(legend(), { left: 408, top: 484 });

    rerender(<MarksLegend entries={ENTRIES} insets={{ ...chrome, right: 64 }} />);
    expect(legend().style.left).toBe('');

    // The chat panel opens over it.
    rerender(<MarksLegend entries={ENTRIES} insets={{ ...chrome, right: 404 }} />);
    expect(legend().style.left).toBe('196px');
    expect(legend().style.top).toBe('484px');
    expect(window.localStorage.length).toBe(0);
  });

  it('stays inside the canvas when expanded after being placed collapsed', () => {
    render(<MarksLegend entries={ENTRIES} storageKey="s-1" />);
    layOut(legend());
    fireEvent.click(screen.getByRole('button', { name: 'Collapse legend' }));
    Object.defineProperty(legend(), 'offsetHeight', { configurable: true, value: 30 });
    drag(handle(), { x: 0, y: 0 }, { x: 0, y: 5000 });
    expect(legend().style.top).toBe('570px');

    Object.defineProperty(legend(), 'offsetHeight', { configurable: true, value: 100 });
    fireEvent.click(screen.getByRole('button', { name: 'Expand legend' }));

    expect(legend().style.top).toBe('500px');
  });

  it('is not pinned by a press on its title without a move', () => {
    render(<MarksLegend entries={ENTRIES} storageKey="s-1" />);
    layOut(legend());

    drag(handle(), { x: 10, y: 10 }, { x: 10, y: 10 });

    expect(legend().style.top).toBe('');
    expect(window.localStorage.length).toBe(0);
  });

  it('moves with the arrow keys for keyboard users', () => {
    render(<MarksLegend entries={ENTRIES} />);
    layOut(legend());

    fireEvent.keyDown(handle(), { key: 'ArrowUp' });
    fireEvent.keyDown(handle(), { key: 'ArrowLeft' });

    expect(legend().style.left).toBe('40px');
    expect(legend().style.top).toBe('468px');
  });
});
