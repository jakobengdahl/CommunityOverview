import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import FullscreenExitButton, { CONTROLS_IDLE_MS } from './FullscreenExitButton';

describe('FullscreenExitButton', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('fades after the idle delay and returns on movement or focus', () => {
    render(<FullscreenExitButton onExit={() => {}} label="exit" />);
    const button = screen.getByRole('button');
    expect(button.dataset.idle).toBe('false');

    act(() => vi.advanceTimersByTime(CONTROLS_IDLE_MS - 1));
    expect(button.dataset.idle).toBe('false');
    act(() => vi.advanceTimersByTime(1));
    expect(button.dataset.idle).toBe('true');

    fireEvent.pointerMove(document);
    expect(button.dataset.idle).toBe('false');

    act(() => vi.advanceTimersByTime(CONTROLS_IDLE_MS));
    expect(button.dataset.idle).toBe('true');
    act(() => button.blur());
    act(() => button.focus());
    expect(button.dataset.idle).toBe('false');
  });

  it('shows no forward or back control without frames', () => {
    const onExit = vi.fn();
    const { container } = render(<FullscreenExitButton onExit={onExit} label="exit" />);
    expect(container.querySelectorAll('button')).toHaveLength(1);
    fireEvent.click(screen.getByRole('button'));
    expect(onExit).toHaveBeenCalledOnce();
  });

  it('fades the frame controls with the close button', () => {
    render(
      <FullscreenExitButton onExit={() => {}} label="exit">
        <button type="button">next</button>
      </FullscreenExitButton>
    );
    const row = screen.getByRole('button', { name: 'next' }).parentElement;
    act(() => vi.advanceTimersByTime(CONTROLS_IDLE_MS));
    expect(row.dataset.idle).toBe('true');
    expect(screen.getByRole('button', { name: 'exit' }).dataset.idle).toBe('true');
    fireEvent.pointerMove(document);
    expect(row.dataset.idle).toBe('false');
  });

  it('a key on the faded, focused control only wakes it and cannot activate it', () => {
    render(<FullscreenExitButton onExit={() => {}} label="exit" />);
    const button = screen.getByRole('button');
    expect(button).toHaveFocus();

    // fireEvent returns false when the handler cancelled the browser's default
    // activation (Enter on keydown, Space on keyup).
    act(() => vi.advanceTimersByTime(CONTROLS_IDLE_MS));
    expect(fireEvent.keyDown(button, { key: 'Enter' })).toBe(false);
    expect(button.dataset.idle).toBe('false');
    expect(fireEvent.keyUp(button, { key: 'Enter' })).toBe(false);

    act(() => vi.advanceTimersByTime(CONTROLS_IDLE_MS));
    expect(fireEvent.keyDown(button, { key: ' ' })).toBe(false);
    expect(fireEvent.keyUp(button, { key: ' ' })).toBe(false);

    // Once visible, the keys activate it as usual.
    expect(fireEvent.keyDown(button, { key: ' ' })).toBe(true);
    expect(fireEvent.keyUp(button, { key: ' ' })).toBe(true);
    expect(fireEvent.keyDown(button, { key: 'Enter' })).toBe(true);
  });
});
