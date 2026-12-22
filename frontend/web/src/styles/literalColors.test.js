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
const declared = new Map(
  [...tokens.matchAll(/(--co-[\w-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2]])
);

// The literals each token replaced when frontend/web moved onto tokens, as written then.
const REPLACED = {
  '--co-amber-56': ['#fbbf24'],
  '--co-amber-56-a10': ['rgba(251,191,36,0.1)'],
  '--co-amber-56-a20': ['rgba(251,191,36,0.2)'],
  '--co-amber-56-a30': ['rgba(251,191,36,0.3)'],
  '--co-amber-56-a55': ['rgba(251,191,36,0.55)'],
  '--co-amber-70': ['#ffd166'],
  '--co-amber-77': ['#ffd98a'],
  '--co-blue-11-a72': ['rgba(17,24,39,0.72)'],
  '--co-blue-53': ['#2563eb'],
  '--co-blue-60': ['#3b82f6'],
  '--co-blue-74': ['#7aa2ff'],
  '--co-blue-74b': ['#818cf8'],
  '--co-blue-74b-a35': ['rgba(129,140,248,0.35)'],
  '--co-blue-76': ['#8ab4f8'],
  '--co-blue-8': ['#0b1020'],
  '--co-blue-83': ['#aab4ff'],
  '--co-blue-83-a26': ['rgba(170,180,255,0.26)'],
  '--co-blue-93': ['#d9e1ff'],
  '--co-border': ['#444'],
  '--co-border-strong': ['#666'],
  '--co-border-subtle': ['#333'],
  '--co-cyan-74': ['#7dd3fc'],
  '--co-danger': ['#EF4444', '#ef4444'],
  '--co-danger-a10': ['rgba(239,68,68,0.1)'],
  '--co-danger-a15': ['rgba(239,68,68,0.15)'],
  '--co-danger-hover': ['#dc2626'],
  '--co-danger-soft': ['#e06c6c'],
  '--co-danger-soft-a14': ['rgba(224,108,108,0.14)'],
  '--co-danger-soft-a16': ['rgba(224,108,108,0.16)'],
  '--co-gray-10': ['#1a1a1a'],
  '--co-gray-100': ['#fff'],
  '--co-gray-12': ['#1e1e1e'],
  '--co-gray-12b': ['#1f1f1f'],
  '--co-gray-13': ['#222'],
  '--co-gray-15': ['#262626'],
  '--co-gray-16': ['#2a2a2a'],
  '--co-gray-18': ['#2e2e2e'],
  '--co-gray-21': ['#363636'],
  '--co-gray-23': ['#3a3a3a'],
  '--co-gray-27': ['#444'],
  '--co-gray-33': ['#555'],
  '--co-gray-40': ['#666'],
  '--co-gray-47': ['#777'],
  '--co-gray-50-a40': ['rgba(128,128,128,0.4)'],
  '--co-gray-53': ['#888'],
  '--co-gray-6': ['#0f0f0f'],
  '--co-gray-63': ['#a0a0a0'],
  '--co-gray-7': ['#111'],
  '--co-gray-88': ['#e0e0e0'],
  '--co-gray-89': ['#e2e2e2'],
  '--co-gray-9': ['#161616'],
  '--co-gray-95': ['#f3f3f3'],
  '--co-green-21': ['#1f4d2b'],
  '--co-green-36': ['#16a34a'],
  '--co-green-45': ['#4a9a6a'],
  '--co-green-49-a14': ['rgba(76,175,80,0.14)'],
  '--co-green-58': ['#4ade80'],
  '--co-green-63': ['#7ec27e'],
  '--co-green-70': ['#8fd694'],
  '--co-green-74': ['#9fd99f'],
  '--co-green-84': ['#b9f2c4'],
  '--co-indigo-67': ['#7a7fdb'],
  '--co-indigo-77': ['#8b93ff'],
  '--co-indigo-80': ['#9aa0ff'],
  '--co-indigo-85': ['#b3b8ff'],
  '--co-indigo-86': ['#b7bcff'],
  '--co-indigo-88': ['#c3c7ff'],
  '--co-light-surface-app': ['#ffffff'],
  '--co-light-text': ['#213547'],
  '--co-orange-16': ['#3a2a1a'],
  '--co-orange-18': ['#5c3b00'],
  '--co-orange-22-a96': ['rgba(92,52,18,0.96)'],
  '--co-orange-39': ['#c77d00'],
  '--co-orange-44': ['#d97706'],
  '--co-orange-53': ['#f97316'],
  '--co-orange-96': ['#fff7ed'],
  '--co-red-13': ['#2a1a1a'],
  '--co-red-67': ['#e57373'],
  '--co-red-67-a12': ['rgba(229,115,115,0.12)'],
  '--co-red-67-a15': ['rgba(229,115,115,0.15)'],
  '--co-red-71': ['#f87171'],
  '--co-red-71b': ['#ff6b6b'],
  '--co-red-71b-a12': ['rgba(255,107,107,0.12)'],
  '--co-red-71b-a8': ['rgba(255,107,107,0.08)'],
  '--co-red-72': ['#f08080'],
  '--co-red-75': ['#ff8a80'],
  '--co-red-76': ['#e79b9b'],
  '--co-red-82': ['#fca5a5'],
  '--co-scrim': ['rgba(0,0,0,0.7)'],
  '--co-scrim-sheet': ['rgba(0,0,0,0.55)'],
  '--co-scrollbar': ['#555'],
  '--co-shade-15': ['rgba(0,0,0,0.15)'],
  '--co-shade-18': ['rgba(0,0,0,0.18)'],
  '--co-shade-22': ['rgba(0,0,0,0.22)'],
  '--co-shade-28': ['rgba(0,0,0,0.28)'],
  '--co-shade-30': ['rgba(0,0,0,0.3)'],
  '--co-shade-32': ['rgba(0,0,0,0.32)'],
  '--co-shade-35': ['rgba(0,0,0,0.35)'],
  '--co-shade-4': ['rgba(0,0,0,0.04)'],
  '--co-shade-40': ['rgba(0,0,0,0.4)'],
  '--co-shade-45': ['rgba(0,0,0,0.45)'],
  '--co-shade-50': ['rgba(0,0,0,0.5)'],
  '--co-shade-55': ['rgba(0,0,0,0.55)'],
  '--co-shade-60': ['rgba(0,0,0,0.6)'],
  '--co-shade-82': ['rgba(0,0,0,0.82)'],
  '--co-shade-100': ['black'],
  '--co-sky-25': ['#1e3a5f'],
  '--co-slate-15': ['#1e1e2e'],
  '--co-slate-16': ['#1e2533'],
  '--co-slate-17-a92': ['rgba(31,41,55,0.92)'],
  '--co-slate-20': ['#2a2a3e'],
  '--co-slate-23': ['#2d3748'],
  '--co-slate-24': ['#2e2e4a'],
  '--co-slate-25': ['#34344e'],
  '--co-slate-27-a96': ['rgba(55,65,81,0.96)'],
  '--co-slate-29': ['#3a3a5a'],
  '--co-slate-30': ['#3e3e5a'],
  '--co-slate-35': ['#4a4a6a'],
  '--co-slate-39': ['#555570'],
  '--co-slate-46': ['#6b7280'],
  '--co-slate-48': ['#6b7688'],
  '--co-slate-54': ['#7a8699'],
  '--co-slate-65': ['#94a3b8'],
  '--co-slate-65b': ['#9CA3AF', '#9ca3af'],
  '--co-slate-67': ['#a0a0b8'],
  '--co-slate-69': ['#a0aec0'],
  '--co-slate-71': ['#a0a0c8'],
  '--co-slate-84': ['#cbd5e1'],
  '--co-slate-87': ['#d4d4e8'],
  '--co-slate-9': ['#12121e'],
  '--co-slate-91': ['#e0e0f0'],
  '--co-slate-91b': ['#e2e8f0'],
  '--co-slate-96': ['#f3f4f6'],
  '--co-slate-98': ['#f9fafb'],
  '--co-slate-9b-a85': ['rgba(20,20,28,0.85)'],
  '--co-staged': ['#f0b429'],
  '--co-staged-surface': ['#4a3500'],
  '--co-staged-text': ['#ffe8b0'],
  '--co-success': ['#10B981', '#10b981'],
  '--co-surface-app': ['#1a1a1a'],
  '--co-surface-button': ['#444'],
  '--co-surface-button-hover': ['#555'],
  '--co-surface-control': ['#333'],
  '--co-surface-drawer': ['rgba(26,26,26,0.97)'],
  '--co-surface-drawer-strong': ['rgba(26,26,26,0.98)'],
  '--co-surface-dropdown': ['rgba(30,30,30,0.98)'],
  '--co-surface-dropdown-soft': ['rgba(30,30,30,0.9)'],
  '--co-surface-floating': ['rgba(26,26,26,0.92)'],
  '--co-surface-floating-strong': ['rgba(26,26,26,0.95)'],
  '--co-surface-hover': ['rgba(255,255,255,0.1)'],
  '--co-surface-popover': ['rgba(40,40,40,0.95)'],
  '--co-surface-popover-strong': ['rgba(40,40,40,0.97)'],
  '--co-surface-raised': ['#2a2a2a'],
  '--co-teal-30': ['#059669'],
  '--co-text': ['#ddd'],
  '--co-text-base': ['rgba(255,255,255,0.87)'],
  '--co-text-bright': ['#eee'],
  '--co-text-dim': ['#999'],
  '--co-text-disabled': ['#666'],
  '--co-text-faint': ['#888'],
  '--co-text-muted': ['#aaa'],
  '--co-text-on-bright': ['#000'],
  '--co-text-on-color': ['#fff', 'white'],
  '--co-text-soft': ['#ccc'],
  '--co-text-strong': ['#fff'],
  '--co-text-subtle': ['#bbb'],
  '--co-tint-12': ['rgba(255,255,255,0.12)'],
  '--co-tint-15': ['rgba(255,255,255,0.15)'],
  '--co-tint-3': ['rgba(255,255,255,0.03)'],
  '--co-tint-32': ['rgba(255,255,255,0.32)'],
  '--co-tint-38': ['rgba(255,255,255,0.38)'],
  '--co-tint-4': ['rgba(255,255,255,0.04)'],
  '--co-tint-5': ['rgba(255,255,255,0.05)'],
  '--co-tint-6': ['rgba(255,255,255,0.06)'],
  '--co-tint-8': ['rgba(255,255,255,0.08)'],
  '--co-warning': ['#F59E0B', '#f59e0b'],
  '--co-warning-a12': ['rgba(245,158,11,0.12)'],
  '--co-warning-a15': ['rgba(245,158,11,0.15)'],
  '--co-warning-a30': ['rgba(245,158,11,0.3)'],
  '--co-warning-a35': ['rgba(245,158,11,0.35)'],
  '--co-warning-a6': ['rgba(245,158,11,0.06)'],
};

/** A colour as [r, g, b, alpha], so '#fff', 'white' and 'rgba(255,255,255,1)' compare equal. */
function rgba(colour) {
  const c = colour.replace(/\s/g, '').toLowerCase();
  const named = { white: '#fff', black: '#000' }[c];
  if (named) return rgba(named);
  const fn = c.match(/^rgba?\((\d+),(\d+),(\d+)(?:,([\d.]+))?\)$/);
  if (fn) return [+fn[1], +fn[2], +fn[3], fn[4] === undefined ? 1 : +fn[4]];
  let hex = c.slice(1);
  if (hex.length <= 4) hex = [...hex].map((d) => d + d).join('');
  const [r, g, b, a = 255] = hex.match(/../g).map((pair) => parseInt(pair, 16));
  return [r, g, b, a / 255];
}

function sourceFiles(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const path = join(dir, e.name);
    if (e.isDirectory()) return e.name === 'node_modules' ? [] : sourceFiles(path);
    return /\.(css|jsx?)$/.test(e.name) && !/\.test\.jsx?$/.test(e.name) ? [path] : [];
  });
}

describe('design tokens', () => {
  it('each token holds the exact value of every literal it replaced', () => {
    const changed = Object.entries(REPLACED).flatMap(([name, literals]) =>
      literals
        .filter(
          (literal) =>
            !declared.has(name) || rgba(declared.get(name)).join() !== rgba(literal).join()
        )
        .map((literal) => `${name}: ${declared.get(name)} != ${literal}`)
    );
    expect(changed).toEqual([]);
  });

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
// Declarations of the canvas package and the widget, with the literal each held before tokens.
const CANVAS = 'packages/ui-graph-canvas/src/components/';
const OUTSIDE_WEB = [
  [CANVAS + 'GraphCanvas.css', '.graph-canvas-container', 'background', null, '#1a1a1a'],
  [CANVAS + 'GraphCanvas.css', '.graph-context-menu', 'background', LIGHT, 'white'],
  [CANVAS + 'CustomNode.css', '.graph-card-theme-dark', '--graph-card-surface', null, '#1a1a1a'],
  [
    CANVAS + 'CustomNode.css',
    '.graph-card-theme-light',
    '--graph-card-text-primary',
    null,
    '#213547',
  ],
  [CANVAS + 'NoteNode.css', '.graph-annotation-context-menu', 'background', null, '#2a2a2a'],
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
  it.each(OUTSIDE_WEB)('%s %s %s keeps its old literal with no tokens defined', (...c) => {
    expect(resolveTokens(declaration(...c), new Map())).toBe(c[4]);
  });

  it('a defined token wins over the fallback', () => {
    const changed = new Map([...declared.keys()].map((name) => [name, 'rgb(1, 2, 3)']));
    for (const c of OUTSIDE_WEB)
      expect(resolveTokens(declaration(...c), changed)).toBe('rgb(1, 2, 3)');
  });

  // theme.js sets only the accent role tokens for a host theme, so accent buttons must read them.
  it.each([
    [CANVAS + 'CustomNode.css', '.graph-expand-button', 'color', '--co-accent-contrast', 'white'],
    [
      CANVAS + 'CustomNode.css',
      '.graph-expand-button:hover',
      'background-color',
      '--co-accent-hover',
      '#535bf2',
    ],
    [CANVAS + 'GraphCanvas.css', '.graph-save-button', 'color', '--co-accent-contrast', 'white'],
    [
      CANVAS + 'GraphCanvas.css',
      '.graph-save-button:hover',
      'background',
      '--co-accent-hover',
      '#535bf2',
    ],
  ])('%s %s %s follows the host theme token %s', (file, selector, property, token, literal) => {
    const value = declaration(file, selector, property);
    expect(resolveTokens(value, new Map())).toBe(literal);
    expect(resolveTokens(value, new Map([[token, 'rgb(1, 2, 3)']]))).toBe('rgb(1, 2, 3)');
  });

  it('the canvas package resolves to its old literal under the web tokens', () => {
    for (const c of OUTSIDE_WEB.filter(([file]) => file.startsWith(CANVAS))) {
      expect(colourKey(resolveTokens(declaration(...c), declared))).toBe(colourKey(c[4]));
    }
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
