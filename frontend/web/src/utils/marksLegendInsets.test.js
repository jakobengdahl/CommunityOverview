// covers: frontend/web/src/utils/marksLegendInsets.js
import { describe, it, expect } from 'vitest';
import { marksLegendInsetsFor, readSafeAreaInsets } from './marksLegendInsets';

describe('marksLegendInsetsFor', () => {
  it('adds the safe area the chrome is offset by, on either layout', () => {
    const element = document.createElement('div');
    element.style.setProperty('--safe-area-top', '20px');
    element.style.setProperty('--safe-area-right', '44px');
    element.style.setProperty('--safe-area-left', '30px');
    document.body.appendChild(element);
    const safeArea = readSafeAreaInsets(element);
    element.remove();
    const layout = { fullscreen: false, chatPanelOpen: true, drawerOpen: false, safeArea };

    expect(safeArea).toEqual({ top: 20, right: 44, bottom: 0, left: 30 });
    expect(marksLegendInsetsFor({ ...layout, isMobile: false })).toEqual({
      top: 100,
      right: 448,
      bottom: 0,
      left: 158,
    });
    expect(marksLegendInsetsFor({ ...layout, isMobile: true })).toEqual({
      top: 72,
      right: 44,
      bottom: 72,
      left: 30,
    });
  });
});
