// covers: frontend/web/src/utils/appearance.js
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useAppearance } from './appearance';

let media;
beforeEach(() => {
  localStorage.clear();
  media = { matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() };
  vi.stubGlobal(
    'matchMedia',
    vi.fn(() => media)
  );
});
afterEach(() => {
  vi.unstubAllGlobals();
  delete document.documentElement.dataset.appearance;
});

it('defaults to dark even on a light device and restores a saved choice', () => {
  const first = renderHook(() => useAppearance());
  expect(document.documentElement.dataset.appearance).toBe('dark');
  act(() => first.result.current[1]('light'));
  first.unmount();
  const second = renderHook(() => useAppearance());
  expect(second.result.current[0]).toBe('light');
  expect(document.documentElement.dataset.appearance).toBe('light');
});

it('follows device changes only when selected and removes its listener', () => {
  const hook = renderHook(() => useAppearance());
  act(() => hook.result.current[1]('device'));
  const listener = media.addEventListener.mock.lastCall[1];
  expect(document.documentElement.dataset.appearance).toBe('light');
  media.matches = false;
  act(() => listener());
  expect(document.documentElement.dataset.appearance).toBe('dark');
  hook.unmount();
  expect(media.removeEventListener).toHaveBeenCalledWith('change', listener);
});

it('a forced appearance is shown without replacing the stored choice', () => {
  localStorage.setItem('communityoverview.appearance', 'dark');
  const hook = renderHook(() => useAppearance('light'));
  expect(document.documentElement.dataset.appearance).toBe('light');
  expect(hook.result.current[0]).toBe('dark');
  expect(localStorage.getItem('communityoverview.appearance')).toBe('dark');
});
