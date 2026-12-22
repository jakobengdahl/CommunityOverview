import { describe, it, expect } from 'vitest';
import { decideClearAction } from './clearBoard';

describe('decideClearAction', () => {
  it('never clears an unlocked board without asking, named or not, from either source', () => {
    for (const named of [false, true]) {
      for (const source of ['keyboard', 'button']) {
        expect(decideClearAction({ locked: false, named, source })).toBe('confirm');
      }
    }
  });

  // Locked board: esc-esc does nothing at all; the button shows the strong warning.
  it('does nothing when esc-esc is pressed on a locked board', () => {
    expect(decideClearAction({ locked: true, named: false, source: 'keyboard' })).toBe('noop');
  });

  it('shows the strong locked confirmation when the clear button is used on a locked board', () => {
    expect(decideClearAction({ locked: true, named: true, source: 'button' })).toBe(
      'confirm-locked'
    );
  });
});
