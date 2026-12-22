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
});
