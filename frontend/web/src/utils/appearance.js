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

export function useAppearance() {
  const [appearance, setAppearance] = useState(readAppearance);
  useEffect(() => {
    const media = window.matchMedia?.('(prefers-color-scheme: light)');
    const apply = () => {
      document.documentElement.dataset.appearance =
        appearance === 'device' ? (media?.matches ? 'light' : 'dark') : appearance;
    };
    apply();
    media?.addEventListener?.('change', apply);
    return () => media?.removeEventListener?.('change', apply);
  }, [appearance]);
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
