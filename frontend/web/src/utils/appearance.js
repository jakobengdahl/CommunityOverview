import { useEffect, useState } from 'react';

const KEY = 'communityoverview.appearance';
const choices = ['dark', 'light', 'device'];

function readAppearance() {
  try {
    const value = localStorage.getItem(KEY);
    return choices.includes(value) ? value : 'dark';
  } catch {
    return 'dark';
  }
}

/**
 * The stored appearance and a setter. `forced` (a page that has its own
 * look, such as the light collection start page) is applied instead of the
 * stored choice without replacing it.
 */
export function useAppearance(forced) {
  const [appearance, setAppearance] = useState(readAppearance);
  useEffect(() => {
    const media = window.matchMedia?.('(prefers-color-scheme: light)');
    const shown = choices.includes(forced) ? forced : appearance;
    const apply = () => {
      document.documentElement.dataset.appearance =
        shown === 'device' ? (media?.matches ? 'light' : 'dark') : shown;
    };
    apply();
    media?.addEventListener?.('change', apply);
    return () => media?.removeEventListener?.('change', apply);
  }, [appearance, forced]);
  const chooseAppearance = (value) => {
    if (!choices.includes(value)) return;
    try {
      localStorage.setItem(KEY, value);
    } catch {
      // The preference still applies for this visit if storage is unavailable.
    }
    setAppearance(value);
  };
  return [appearance, chooseAppearance];
}
