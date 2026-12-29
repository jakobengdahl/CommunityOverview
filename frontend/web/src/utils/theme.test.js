// covers: frontend/web/src/utils/theme.js
import { describe, it, expect } from 'vitest';
import { applyBranding, applyTheme, exportFileStem, THEME_KEYS, themeToken } from './theme';

describe('applyTheme', () => {
  it('derives hover and contrast only for an accent without its own, and ignores unknown keys', () => {
    const root = document.createElement('div');
    applyTheme({ accent: '#0a7f5c', surface: '#000' }, root);

    expect(root.style.getPropertyValue('--co-accent')).toBe('#0a7f5c');
    expect(root.style.getPropertyValue('--co-accent-hover')).toBe(
      'color-mix(in srgb, #0a7f5c 85%, var(--co-shade-100))'
    );
    expect(root.style.getPropertyValue('--co-accent-contrast')).toBe('var(--co-gray-100)');
    expect(root.style.getPropertyValue('--co-surface')).toBe('');

    applyTheme({ accent: '#0a7f5c', accent_hover: '#086446', accent_contrast: '#000' }, root);
    expect(root.style.getPropertyValue('--co-accent-hover')).toBe('#086446');
    expect(root.style.getPropertyValue('--co-accent-contrast')).toBe('#000');
  });

  it('clears an earlier override when the next theme no longer sets it', () => {
    const root = document.createElement('div');
    applyTheme({ accent: '#0a7f5c', accent_hover: '#086446', accent_contrast: '#000' }, root);
    applyTheme({}, root);

    expect(root.style.getPropertyValue('--co-accent')).toBe('');
    expect(root.style.getPropertyValue('--co-accent-hover')).toBe('');
    expect(root.style.getPropertyValue('--co-accent-contrast')).toBe('');
  });
});

describe('a full theme and branding', () => {
  it('sets every token the configuration names, each under its own key', () => {
    const root = document.createElement('div');
    applyTheme(Object.fromEntries(THEME_KEYS.map((key, i) => [key, `rgb(${i}, 0, 0)`])), root);

    THEME_KEYS.forEach((key, i) => {
      expect(root.style.getPropertyValue(themeToken(key))).toBe(`rgb(${i}, 0, 0)`);
    });
    applyTheme(undefined, root);
    expect(root.getAttribute('style') || '').toBe('');
  });

  it('puts the product name and favicon in the tab only when configured', () => {
    const doc = document.implementation.createHTMLDocument('Default');
    doc.head.insertAdjacentHTML(
      'beforeend',
      '<link rel="icon" type="image/svg+xml" href="graph-icon.svg" />'
    );
    const icon = doc.querySelector('link[rel="icon"]');

    applyBranding({}, doc);
    expect([doc.title, icon.getAttribute('href')]).toEqual(['Default', 'graph-icon.svg']);

    applyBranding({ name: 'Coastal Atlas', favicon_url: '/branding/favicon' }, doc);
    expect([doc.title, icon.getAttribute('href')]).toEqual(['Coastal Atlas', '/branding/favicon']);
    expect(icon.hasAttribute('type')).toBe(false);
  });

  it('names exported files after the product, keeping the default without a name', () => {
    expect(exportFileStem(undefined)).toBe('graph-export');
    expect(exportFileStem({ name: 'Coastal Atlas!' })).toBe('coastal-atlas-graph-export');
    expect(exportFileStem({ name: 'Örebro Kustatlas' })).toBe('orebro-kustatlas-graph-export');
  });
});
