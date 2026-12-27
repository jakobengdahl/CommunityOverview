// covers: scripts/check_literal_colors.mjs
import { mkdtempSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, it } from 'vitest';
import {
  ROOTS,
  checkRoot,
  checkWebRoot,
  colourKey,
  findLiteralColors,
  readTokens,
  resolveTokens,
} from '../../../../scripts/check_literal_colors.mjs';

const webRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const repoRoot = join(webRoot, '..', '..');
const tokens = readFileSync(join(webRoot, 'src/styles/tokens.css'), 'utf8');
const declarations = (css) =>
  new Map([...css.matchAll(/(--co-[\w-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2]]));
const declared = declarations(tokens);
const lightTokens = new Map([
  ...declared,
  ...declarations(tokens.match(/:root\[data-appearance='light'\]\s*\{([^}]*)\}/)[1]),
]);

function sourceFiles(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const path = join(dir, e.name);
    if (e.isDirectory()) return e.name === 'node_modules' ? [] : sourceFiles(path);
    return /\.(css|jsx?)$/.test(e.name) && !/\.test\.jsx?$/.test(e.name) ? [path] : [];
  });
}

describe('design tokens', () => {
  it('every --co-* token used in frontend/web is declared in tokens.css', () => {
    // An undeclared var() resolves to nothing, so a mistyped token would drop the colour.
    const undeclared = sourceFiles(join(webRoot, 'src')).flatMap((file) =>
      [...readFileSync(file, 'utf8').matchAll(/var\((--co-[\w-]+)/g)]
        .map((m) => m[1])
        .filter((name) => !declared.has(name))
        .map((name) => `${file}: ${name}`)
    );
    expect(undeclared).toEqual([]);
  });
});

/** The value of `property` in the first `selector {` block of `file` after `after`. */
function declaration(file, selector, property, after) {
  const css = readFileSync(join(repoRoot, file), 'utf8');
  const start = css.indexOf(`${selector} {`, after ? css.indexOf(after) : 0);
  const block = css.slice(start, css.indexOf('}', start));
  return block.match(new RegExp(`[\\s{;]${property}:\\s*([^;]+);`))[1];
}

const LIGHT = '@media (prefers-color-scheme: light)';
// Declarations of the canvas package and the widget, with the colour each shows on its own.
const CANVAS = 'packages/ui-graph-canvas/src/components/';
const OUTSIDE_WEB = [
  [CANVAS + 'GraphCanvas.css', '.graph-canvas-container', 'background', null, '#0b2422'],
  [CANVAS + 'GraphCanvas.css', '.graph-context-menu', 'background', LIGHT, 'white'],
  [CANVAS + 'CustomNode.css', '.graph-card-theme-dark', '--graph-card-surface', null, '#0b2422'],
  [
    CANVAS + 'CustomNode.css',
    '.graph-card-theme-light',
    '--graph-card-text-primary',
    null,
    '#213547',
  ],
  [CANVAS + 'NoteNode.css', '.graph-annotation-context-menu', 'background', null, '#123230'],
  ['frontend/widget/src/widget.css', '.widget-container', 'background', null, '#1a1a2e'],
  ['frontend/widget/src/widget.css', '.widget-search button', 'color', null, 'white'],
  [
    'frontend/widget/src/widget.css',
    '.widget-error-banner',
    'background',
    null,
    'rgba(233, 69, 96, 0.2)',
  ],
];

describe('tokens in the canvas package and the widget', () => {
  it.each(OUTSIDE_WEB)('%s %s %s shows its fallback with no tokens defined', (...c) => {
    expect(resolveTokens(declaration(...c), new Map())).toBe(c[4]);
  });

  it('a defined token wins over the fallback', () => {
    const changed = new Map([...declared.keys()].map((name) => [name, 'rgb(1, 2, 3)']));
    for (const c of OUTSIDE_WEB)
      expect(resolveTokens(declaration(...c), changed)).toBe('rgb(1, 2, 3)');
  });

  // theme.js sets only the accent role tokens for a host theme, so accent buttons must read them.
  it.each([
    [CANVAS + 'CustomNode.css', '.graph-expand-button', 'color', '--co-accent-contrast', '#2c0611'],
    [
      CANVAS + 'CustomNode.css',
      '.graph-expand-button:hover',
      'background-color',
      '--co-accent-hover',
      '#ff8fa6',
    ],
    [CANVAS + 'GraphCanvas.css', '.graph-save-button', 'color', '--co-accent-contrast', '#2c0611'],
    [
      CANVAS + 'GraphCanvas.css',
      '.graph-save-button:hover',
      'background',
      '--co-accent-hover',
      '#ff8fa6',
    ],
  ])('%s %s %s follows the host theme token %s', (file, selector, property, token, literal) => {
    const value = declaration(file, selector, property);
    expect(resolveTokens(value, new Map())).toBe(literal);
    expect(resolveTokens(value, new Map([[token, 'rgb(1, 2, 3)']]))).toBe('rgb(1, 2, 3)');
  });

  it('the canvas package looks the same alone as under the web tokens', () => {
    for (const c of OUTSIDE_WEB.filter(([file]) => file.startsWith(CANVAS))) {
      expect(colourKey(resolveTokens(declaration(...c), declared))).toBe(colourKey(c[4]));
    }
  });
});

/** A resolved colour as [r, g, b, alpha]; a color-mix() with transparent keeps its share as alpha. */
function channels(value) {
  const mix = value.match(/^color-mix\(in srgb,\s*(.+?)\s+([\d.]+)%,\s*transparent\)$/);
  if (mix) {
    const inner = channels(mix[1]);
    return inner && [...inner.slice(0, 3), (inner[3] * mix[2]) / 100];
  }
  const parts = colourKey(value).split(',').map(Number);
  return parts.length === 4 && !parts.some(Number.isNaN) ? parts : null;
}

const over = (top, bottom) =>
  [0, 1, 2].map((i) => top[i] * top[3] + bottom[i] * (1 - top[3])).concat(1);

function luminance([r, g, b]) {
  const lin = (c) => (c / 255 <= 0.03928 ? c / 255 / 12.92 : ((c / 255 + 0.055) / 1.055) ** 2.4);
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

/** WCAG contrast of text over a background, both drawn over the panel surface when translucent. */
function contrast(text, background, palette = declared) {
  const panel = channels(palette.get('--co-surface-raised'));
  let bg = channels(resolveTokens(background, palette));
  if (bg[3] < 1) bg = over(bg, panel);
  let fg = channels(resolveTokens(text, palette));
  if (fg[3] < 1) fg = over(fg, bg);
  const [hi, lo] = [luminance(fg), luminance(bg)].sort((a, b) => b - a);
  return (hi + 0.05) / (lo + 0.05);
}

/**
 * The rules of a stylesheet that set a token text colour, each with its own
 * background or, without one, the panel surface it sits on. Only disabled
 * controls are left out, as WCAG exempts them; --co-text-disabled elsewhere is measured.
 */
function textRules(file) {
  let css = readFileSync(file, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
  // The light-scheme blocks sit on light surfaces, not on the dark panels measured here.
  for (let at = css.indexOf(LIGHT); at >= 0; at = css.indexOf(LIGHT)) {
    let end = css.indexOf('{', at) + 1;
    for (let depth = 1; depth > 0; end++) depth += { '{': 1, '}': -1 }[css[end]] ?? 0;
    css = css.slice(0, at) + css.slice(end);
  }
  return [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].flatMap(([, selector, body]) => {
    if (selector.includes("[data-appearance='light']")) return [];
    const text = body.match(/(?:^|[;\s])color:\s*([^;]+);/)?.[1];
    const background =
      [...body.matchAll(/(?:^|[;\s])background(?:-color)?:\s*([^;]+);/g)].pop()?.[1] ??
      'var(--co-surface-raised)';
    const measurable =
      text?.includes('var(--co-') &&
      !/disabled/.test(selector) &&
      channels(resolveTokens(text, declared)) &&
      channels(resolveTokens(background, declared));
    return measurable ? [{ selector: selector.trim(), text, background }] : [];
  });
}

/** The value of `property` in the last rule of `file` whose selector list holds `selector`. */
function lastValue(file, selector, property) {
  const css = readFileSync(file, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
  return [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(([, list]) => list.split(',').some((s) => s.trim() === selector))
    .map(([, , body]) => body.match(new RegExp(`(?:^|[;\\s])${property}:\\s*([^;]+);`))?.[1])
    .filter(Boolean)
    .pop();
}

const v = (name) => `var(--co-${name})`;
const PANELS = ['surface-app', 'surface-raised', 'surface-menu', 'surface-floating']
  .concat(['surface-floating-strong', 'surface-drawer', 'surface-drawer-strong'])
  .concat(['surface-popover', 'surface-popover-strong', 'surface-dropdown'])
  .concat(['surface-dropdown-soft', 'surface-control']);
const STRONG_TEXT = ['text-strong', 'text-bright', 'text', 'text-base', 'text-soft'].concat([
  'text-subtle',
  'text-muted',
  'highlight',
]);
const PANEL_TEXT = STRONG_TEXT.concat(['text-dim', 'text-faint', 'accent', 'danger']).concat([
  'danger-soft',
  'warning',
  'success',
  'staged',
]);
const FILLS = ['danger', 'danger-hover', 'success', 'success-hover', 'warning', 'highlight'].concat(
  ['text-faint', 'text-soft']
);
// Text-on-surface pairs the UI uses by role. Disabled text is left out: WCAG exempts inactive controls.
const PAIRS = [
  ...PANELS.flatMap((s) => PANEL_TEXT.map((t) => [t, s])),
  // The faint text tokens fall short on raised and hovered rows, so text there is soft or stronger.
  ...['surface-button', 'surface-button-hover', 'surface-hover'].flatMap((s) =>
    STRONG_TEXT.map((t) => [t, s])
  ),
  ['accent-contrast', 'accent'],
  ['accent-contrast', 'accent-hover'],
  ...FILLS.map((s) => ['text-on-color', s]),
  ['text-on-bright', 'warning'],
  ['staged-text', 'staged-surface'],
];

describe('light theme contrast', () => {
  it('uses a status foreground independent of deployment accent overrides', () => {
    const css = readFileSync(join(webRoot, 'src/index.css'), 'utf8');
    const rule = css.match(
      /:root\[data-appearance='light'\] \.confirm-dialog-button\.danger,[\s\S]*?\{([^}]*)\}/
    )[1];
    expect(rule).toContain('color: var(--co-status-contrast)');
    expect(rule).not.toContain('--co-accent-contrast');
  });

  it('pins dark preview surfaces and text to the dark palette', () => {
    const dark = declarations(tokens.match(/:root\s*\{([^}]*)\}/)[1]);
    const preview = declarations(tokens.match(/\.graph-card-theme-dark\s*\{([^}]*)\}/)[1]);
    for (const name of ['--co-surface-app', '--co-surface-raised', '--co-text', '--co-text-dim']) {
      expect(preview.get(name)).toBe(dark.get(name));
      expect(preview.get(name)).not.toBe(lightTokens.get(name));
    }
  });

  it.each([
    ...PANELS.flatMap((s) => PANEL_TEXT.map((t) => [t, s])),
    ...['surface-button', 'surface-button-hover', 'surface-hover'].flatMap((s) =>
      STRONG_TEXT.map((t) => [t, s])
    ),
    ['accent-contrast', 'accent'],
    ['accent-contrast', 'accent-hover'],
    ['staged-text', 'staged-surface'],
    ...FILLS.map((s) => ['status-contrast', s]),
  ])('%s on %s reaches 4.5:1', (text, surface) => {
    expect(contrast(v(text), v(surface), lightTokens)).toBeGreaterThanOrEqual(4.5);
  });
});

describe('waiting outline and graph pictures', () => {
  // The dashed "waiting for an answer" outline is not text: it needs 3:1
  // (WCAG 1.4.11) on every surface it is drawn on, in both appearances.
  const OUTLINE_SURFACES = ['surface-app', 'surface-raised', 'surface-control', 'surface-button'];
  it.each(OUTLINE_SURFACES)('pending outline on %s reaches 3:1 in both appearances', (surface) => {
    expect(contrast(v('pending'), v(surface))).toBeGreaterThanOrEqual(3);
    expect(contrast(v('pending'), v(surface), lightTokens)).toBeGreaterThanOrEqual(3);
  });

  it('text on the pending surface reaches 4.5:1 in both appearances', () => {
    expect(contrast(v('text'), v('pending-surface'))).toBeGreaterThanOrEqual(4.5);
    expect(contrast(v('text'), v('pending-surface'), lightTokens)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(v('pending'), v('pending-surface'), lightTokens)).toBeGreaterThanOrEqual(3);
    expect(contrast(v('pending'), v('pending-surface'))).toBeGreaterThanOrEqual(3);
  });

  it('keeps graph pictures dark and their categories at 3:1 in both appearances', () => {
    expect(lightTokens.get('--co-picture-surface')).toBe(declared.get('--co-picture-surface'));
    for (let i = 1; i <= 10; i += 1) {
      expect(lightTokens.get(`--co-category-${i}`)).toBe(declared.get(`--co-category-${i}`));
      expect(contrast(v(`category-${i}`), v('picture-surface'))).toBeGreaterThanOrEqual(3);
    }
    for (const text of ['picture-text', 'picture-text-soft']) {
      expect(lightTokens.get(`--co-${text}`)).toBe(declared.get(`--co-${text}`));
      expect(contrast(v(text), v('picture-surface'))).toBeGreaterThanOrEqual(4.5);
    }
  });
});

describe('text contrast', () => {
  it.each(PAIRS)('%s on %s reaches 4.5:1', (text, surface) => {
    expect(contrast(v(text), v(surface))).toBeGreaterThanOrEqual(4.5);
  });

  // Text drawn on a raised or tinted surface set by an enclosing element's own rule.
  it.each([
    [
      'CollectKioskView.css',
      '.kiosk-message-user .kiosk-message-meta',
      '.kiosk-message-user .kiosk-message-bubble',
    ],
    [
      'SessionDrawer.css',
      '.session-drawer-session:hover .session-drawer-session-id',
      '.session-drawer-session:hover',
    ],
    [
      'SessionDrawer.css',
      '.session-drawer-session.current .session-drawer-session-id',
      '.session-drawer-session.current',
    ],
  ])('%s %s reaches 4.5:1 on %s', (file, textSelector, surfaceSelector) => {
    const path = join(webRoot, 'src/components', file);
    expect(
      contrast(
        lastValue(path, textSelector, 'color'),
        lastValue(path, surfaceSelector, 'background')
      )
    ).toBeGreaterThanOrEqual(4.5);
  });

  it('every text colour a stylesheet sets on its own background reaches 4.5:1', () => {
    const low = [webRoot, join(repoRoot, CANVAS)]
      .flatMap((dir) => sourceFiles(dir === webRoot ? join(dir, 'src') : dir))
      .filter((file) => file.endsWith('.css'))
      .flatMap((file) => textRules(file).map((rule) => ({ file, ...rule })))
      // A note's background is the colour its author picked, set inline.
      .filter(({ selector }) => selector !== '.graph-note-node')
      .filter(({ text, background }) => contrast(text, background) < 4.5)
      .map(({ file, selector }) => `${file}: ${selector}`);
    expect(low).toEqual([]);
  });
});

describe('check_literal_colors', () => {
  let root;
  afterEach(() => root && rmSync(root, { recursive: true, force: true }));

  function tree(files) {
    root = mkdtempSync(join(tmpdir(), 'literal-colors-'));
    for (const [file, text] of Object.entries({ 'index.html': '<html></html>', ...files })) {
      mkdirSync(dirname(join(root, file)), { recursive: true });
      writeFileSync(join(root, file), text);
    }
    return root;
  }

  it('passes on frontend/web, the canvas package and the widget as committed', () => {
    for (const { dir, check } of ROOTS) {
      expect(check(join(repoRoot, dir), readTokens(tokens)), dir).toEqual({
        violations: [],
        staleExceptions: [],
      });
    }
  });

  it('fails on a literal colour added outside the token files', () => {
    const dir = tree({
      'src/styles/tokens.css': ':root { --co-x: #123456; }',
      'src/a.css': '.a {\n  color: var(--co-x);\n  border: 1px solid #ABC;\n}',
      'src/B.jsx': "const s = { boxShadow: '0 1px 2px rgba(0, 0, 0, 0.5)' };",
      'src/a.test.js': "expect(x).toBe('#fff');",
      'public/manifest.webmanifest': '{ "theme_color": "#1a1a1a" }',
    });
    expect(checkWebRoot(dir, { exceptions: [] }).violations).toEqual([
      { file: 'src/B.jsx', line: 1, literal: 'rgba(' },
      { file: 'src/a.css', line: 3, literal: '#ABC' },
      { file: 'public/manifest.webmanifest', line: 1, literal: '#1a1a1a' },
    ]);
  });

  it('finds colour names used as colours and nothing in comments or other words', () => {
    const css =
      '/* #fff */ .red:hover { white-space: nowrap; color: white; --x: navy; background: var(--a, red); ' +
      'outline-color: Canvas; fill: color(srgb 1 0 0); stroke: light-dark(#000, #fff); }';
    expect(findLiteralColors(css, 'css').map((h) => h.literal)).toEqual([
      'white',
      'navy',
      'red',
      'Canvas',
      'color(',
      'light-dark(',
      '#000',
      '#fff',
    ]);
    const js = [
      "// PR #423 in red\nconst a = { color: 'black', 'border-color': \"tan\" }; // #fff",
      "const c = props.color || 'red';",
      '<circle fill="lime" stroke={red} />;',
      'const m = `color-mix(in srgb, ${accent} 85%, black)`;',
      "const t = { type: 'field', area: 'canvas' }; d3.color(x);",
      '<input accept="image/*" style={{ color: \'#abc\' }} />{/* note */}',
    ].join('\n');
    expect(findLiteralColors(js, 'js')).toEqual([
      { line: 2, literal: 'black' },
      { line: 2, literal: 'tan' },
      { line: 3, literal: 'red' },
      { line: 4, literal: 'lime' },
      { line: 5, literal: 'black' },
      { line: 7, literal: '#abc' },
    ]);
    const html =
      '<!-- color: red --><style>\nbody { background: black; outline: 1px solid Canvas }\n</style>' +
      '<meta name="status-bar" content="black-translucent" /><p style="color: navy">';
    expect(findLiteralColors(html, 'html')).toEqual([
      { line: 2, literal: 'black' },
      { line: 2, literal: 'Canvas' },
      { line: 3, literal: 'navy' },
    ]);
  });

  it('outside frontend/web allows a literal only as the fallback of a declared token', () => {
    const dir = tree({
      'src/a.css':
        '.a {\n  color: var(--co-x, #123456);\n  background: var(--co-x, #654321);\n' +
        '  border: 1px solid var(--co-none, #fff);\n  outline-color: #abc;\n}',
      'src/b.js': "const s = { boxShadow: '0 1px var(--co-y, rgba(0, 0, 0, 0.5))' };",
    });
    const tokens = readTokens(':root { --co-x: #123456; --co-y: rgba(0,0,0,.5); }');
    const unequal = { file: 'src/a.css', line: 3, literal: '#654321', token: '--co-x' };
    const rest = [
      { file: 'src/a.css', line: 4, literal: '#fff', token: '--co-none' },
      { file: 'src/a.css', line: 5, literal: '#abc' },
    ];
    expect(checkRoot(dir, { tokens, fallbackEqual: true }).violations).toEqual([unequal, ...rest]);
    expect(checkRoot(dir, { tokens }).violations).toEqual(rest);
  });

  it('allows a listed exception only as often as listed and reports one used less', () => {
    const dir = tree({ 'src/a.js': "const c = '#9CA3AF';\nconst s = { color: '#9ca3af' };" });
    const exceptions = [
      { file: 'src/a.js', literals: { '#9ca3af': 1 } },
      { file: 'src/b.js', literals: { '#000': 1 } },
    ];
    expect(checkWebRoot(dir, { exceptions })).toEqual({
      violations: [{ file: 'src/a.js', line: 2, literal: '#9ca3af' }],
      staleExceptions: [{ file: 'src/b.js', literal: '#000' }],
    });
  });
});
