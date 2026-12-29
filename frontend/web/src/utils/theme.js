// Deployment theme overrides (`presentation.theme` in the schema config) mapped
// onto the design tokens in styles/tokens.css: each key names the token
// (`surface_app` -> `--co-surface-app`). The backend keeps the same keys
// (backend/config/theme.py) with plain colour values only; unknown keys are
// ignored here too.
export const THEME_KEYS = [
  'surface_app',
  'surface_raised',
  'surface_menu',
  'surface_floating',
  'surface_floating_strong',
  'surface_drawer',
  'surface_drawer_strong',
  'surface_popover',
  'surface_popover_strong',
  'surface_dropdown',
  'surface_dropdown_soft',
  'surface_control',
  'surface_button',
  'surface_button_hover',
  'surface_hover',
  'scrim',
  'scrim_sheet',
  'text_strong',
  'text_bright',
  'text',
  'text_soft',
  'text_subtle',
  'text_muted',
  'text_dim',
  'text_faint',
  'text_disabled',
  'text_base',
  'text_on_color',
  'text_on_bright',
  'highlight',
  'border',
  'border_subtle',
  'border_strong',
  'handle',
  'scrollbar',
  'accent',
  'accent_hover',
  'accent_contrast',
  'danger',
  'danger_hover',
  'danger_soft',
  'warning',
  'success',
  'success_hover',
  'staged',
  'staged_surface',
  'staged_text',
  'light_surface_app',
  'light_text',
];

export const themeToken = (key) => `--co-${key.replace(/_/g, '-')}`;

/**
 * Set the deployment's token overrides on the root element, replacing any set
 * by an earlier call. An accent without its own hover colour gets a darker
 * shade of itself, so the default hover never sits under a different accent.
 * An accent without its own contrast colour keeps white text, the default
 * these keys were written against, rather than the dark ink that suits only
 * the built-in accent.
 * @param {Record<string, string> | null | undefined} theme
 * @param {HTMLElement} [root]
 */
export function applyTheme(theme, root = document.documentElement) {
  THEME_KEYS.forEach((key) => root.style.removeProperty(themeToken(key)));
  const entries = theme && typeof theme === 'object' ? theme : {};
  THEME_KEYS.forEach((key) => {
    if (typeof entries[key] === 'string') root.style.setProperty(themeToken(key), entries[key]);
  });
  if (typeof entries.accent === 'string' && typeof entries.accent_hover !== 'string') {
    root.style.setProperty(
      themeToken('accent_hover'),
      `color-mix(in srgb, ${entries.accent} 85%, var(--co-shade-100))`
    );
  }
  if (typeof entries.accent === 'string' && typeof entries.accent_contrast !== 'string') {
    root.style.setProperty(themeToken('accent_contrast'), 'var(--co-gray-100)');
  }
}

/**
 * Show the installation's product name and favicon (`branding` from
 * GET /api/presentation) in the browser tab; without them the page keeps what
 * index.html sets.
 * @param {{ name?: string, favicon_url?: string } | null | undefined} branding
 * @param {Document} [doc]
 */
export function applyBranding(branding, doc = document) {
  if (typeof branding?.name === 'string' && branding.name) doc.title = branding.name;
  if (typeof branding?.favicon_url === 'string') {
    doc.querySelectorAll('link[rel="icon"]').forEach((link) => {
      link.removeAttribute('type');
      link.setAttribute('href', branding.favicon_url);
    });
  }
}

/** The stem of an exported file name, after the configured product name when it has one. */
export function exportFileStem(branding) {
  // Fold accents first so "Örebro" slugs to "orebro", not "rebro".
  const slug = (typeof branding?.name === 'string' ? branding.name : '')
    .normalize('NFKD')
    .replace(/\p{M}/gu, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
  return slug ? `${slug}-graph-export` : 'graph-export';
}
