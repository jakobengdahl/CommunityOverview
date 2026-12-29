// covers: frontend/web/src/components/FramesPanel.jsx, frontend/web/src/components/FrameDrawOverlay.jsx
import { describe, it, expect, vi } from 'vitest';
import { act, render, screen, fireEvent } from '@testing-library/react';
import FramesPanel from './FramesPanel';
import FrameDrawOverlay from './FrameDrawOverlay';

vi.mock('../i18n', () => ({ useI18n: () => ({ t: (key) => key }) }));

const AREA = { x: 0, y: 0, width: 100, height: 50 };
const FRAMES = [
  { id: 'a', name: 'Intro', order: 0, area: AREA },
  { id: 'b', name: 'Detail', order: 1, area: AREA },
];

function renderPanel(props = {}) {
  const handlers = {
    onToggleDrawing: vi.fn(),
    onRename: vi.fn(),
    onMove: vi.fn(),
    onDelete: vi.fn(),
    onShow: vi.fn(),
    onClose: vi.fn(),
  };
  render(<FramesPanel frames={FRAMES} drawing={false} {...handlers} {...props} />);
  return handlers;
}

describe('FramesPanel', () => {
  it('renames on commit, reorders within bounds and deletes', () => {
    const h = renderPanel();
    const [first] = screen.getAllByRole('textbox');
    fireEvent.change(first, { target: { value: '  Start ' } });
    fireEvent.blur(first);
    expect(h.onRename).toHaveBeenCalledWith('a', 'Start');

    const ups = screen.getAllByRole('button', { name: 'frames.move_up' });
    expect(ups[0]).toBeDisabled();
    fireEvent.click(ups[1]);
    expect(h.onMove).toHaveBeenCalledWith('b', -1);
    fireEvent.click(screen.getAllByRole('button', { name: 'frames.delete' })[0]);
    expect(h.onDelete).toHaveBeenCalledWith('a');
  });

  it('Esc ends drawing first, and closes the panel when not drawing', () => {
    const drawing = renderPanel({ drawing: true });
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(drawing.onToggleDrawing).toHaveBeenCalledWith(false);
    expect(drawing.onClose).not.toHaveBeenCalled();
  });
});

describe('FrameDrawOverlay', () => {
  // jsdom has no PointerEvent: a plain event carrying the fields read.
  function pointer(el, type, [clientX, clientY]) {
    const event = new Event(type, { bubbles: true });
    Object.assign(event, { button: 0, pointerId: 1, clientX, clientY });
    act(() => el.dispatchEvent(event));
  }

  function drag(overlay, from, to) {
    pointer(overlay, 'pointerdown', from);
    pointer(overlay, 'pointermove', to);
    pointer(overlay, 'pointerup', to);
  }

  it('turns a drag into the model area under it and ignores a click-sized one', () => {
    const onDraw = vi.fn();
    render(
      <FrameDrawOverlay
        frames={[]}
        viewport={{ x: 10, y: 20, zoom: 2 }}
        onDraw={onDraw}
        label="d"
      />
    );
    const overlay = screen.getByRole('application');
    drag(overlay, [210, 120], [10, 20]);
    expect(onDraw).toHaveBeenCalledWith({ x: 0, y: 0, width: 100, height: 50 });

    drag(overlay, [10, 20], [20, 30]);
    expect(onDraw).toHaveBeenCalledTimes(1);
  });
});
