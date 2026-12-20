import { describe, it, expect } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { useStagedOpenNotice } from './useStagedOpenNotice';

const LINKED = '1111-1111-1111-1111';
const OTHER = '2222-2222-2222-2222';
const props = (over) => ({
  sessionId: LINKED,
  linkedSessionId: LINKED,
  writeMode: 'staged',
  pendingCount: 0,
  diffRead: false,
  ...over,
});
const render = (initial) =>
  renderHook((p) => useStagedOpenNotice(p), { initialProps: props(initial) });

describe('useStagedOpenNotice', () => {
  it('shows for an opened session whose first diff read finds staged changes', () => {
    const { result, rerender } = render({ writeMode: 'unknown' });
    rerender(props({ pendingCount: 0 }));
    expect(result.current.visible).toBe(false);
    rerender(props({ pendingCount: 2, diffRead: true }));
    expect(result.current.visible).toBe(true);
    act(() => result.current.dismiss());
    expect(result.current.visible).toBe(false);

    act(() => result.current.noteOpened(OTHER));
    rerender(props({ sessionId: OTHER, pendingCount: 1, diffRead: true }));
    expect(result.current.visible).toBe(true);
  });

  it('stays hidden for changes staged after the first read, or in a session not opened', () => {
    const { result, rerender } = render({ diffRead: true });
    rerender(props({ pendingCount: 3, diffRead: true }));
    expect(result.current.visible).toBe(false);
    rerender(props({ sessionId: OTHER, pendingCount: 3, diffRead: true }));
    expect(result.current.visible).toBe(false);
  });

  it('never shows for a session opened direct and staged later', () => {
    // The linked session reads direct until the bootstrap marks it unknown.
    const { result, rerender } = render({ writeMode: 'direct' });
    rerender(props({ writeMode: 'unknown' }));
    rerender(props({ writeMode: 'direct' }));
    rerender(props({ pendingCount: 2, diffRead: true }));
    expect(result.current.visible).toBe(false);

    act(() => result.current.noteOpened(OTHER));
    rerender(props({ sessionId: OTHER, writeMode: 'direct' }));
    rerender(props({ sessionId: OTHER, pendingCount: 2, diffRead: true }));
    expect(result.current.visible).toBe(false);
  });

  it('does not return for changes staged after the pending ones were merged', () => {
    const { result, rerender } = render({ pendingCount: 2, diffRead: true });
    expect(result.current.visible).toBe(true);
    rerender(props({ pendingCount: 0, diffRead: true }));
    rerender(props({ pendingCount: 1, diffRead: true }));
    expect(result.current.visible).toBe(false);
  });
});
