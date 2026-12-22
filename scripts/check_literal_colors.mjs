#!/usr/bin/env node
// Fails when a stylesheet, script or the HTML shell of frontend/web holds a
// literal colour (hex, rgb()/hsl() and friends, or a CSS colour name) outside
// the token files. Colours belong in frontend/web/src/styles/tokens.css, so a
// new palette or an installation's theme stays a change in one place; see
// docs/THEMING.md.
//
// Usage: node scripts/check_literal_colors.mjs [webRoot]   (npm run check:colors)

import { readdirSync, readFileSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

// Files that define colours rather than use them.
export const TOKEN_FILES = ['src/styles/tokens.css'];

// Literals that cannot be a token, per file. Every entry must still occur, so
// the list cannot go stale.
export const EXCEPTIONS = [
  {
    file: 'index.html',
    literals: ['#1a1a1a'],
    // <meta name="theme-color"> is read by the browser before any CSS loads
    // and does not resolve var(). Keep it equal to --co-surface-app.
  },
  {
    file: 'src/components/FloatingToolbar.jsx',
    literals: [
      '#3B82F6',
      '#10B981',
      '#F97316',
      '#FBBF24',
      '#EF4444',
      '#14B8A6',
      '#6366F1',
      '#D946EF',
      '#06B6D4',
      '#DC2626',
      '#8B5CF6',
      '#84CC16',
      '#F59E0B',
      '#EC4899',
      '#6B7280',
      '#646cff',
      '#9CA3AF',
    ],
    // Node type colours are data: fallbacks for types without a colour in
    // the schema config. They also feed SVG fill attributes, which do not
    // resolve var().
  },
  {
    file: 'src/store/graphStore.js',
    literals: ['#9CA3AF'],
    // The same node type fallback colour, handed to the graph canvas as data.
  },
  {
    file: 'src/components/EditEdgeDialog.jsx',
    literals: ['#666666'],
    // Default value of an <input type="color">, which takes only #rrggbb, and
    // is stored on the edge.
  },
];

const SCANNED = /\.(css|jsx?|html)$/;
const SKIPPED_DIRS = new Set(['node_modules', 'dist', 'test']);
const TEST_FILE = /\.test\.jsx?$/;

const HEX = /(?<![\w&#])#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})(?![\w-])/gi;
const COLOR_FUNCTION = /\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\(/gi;
// CSS named colours; transparent and currentColor carry no colour of their own.
const NAMED = (
  'aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue ' +
  'blueviolet brown burlywood cadetblue chartreuse chocolate coral cornflowerblue cornsilk ' +
  'crimson cyan darkblue darkcyan darkgoldenrod darkgray darkgreen darkgrey darkkhaki ' +
  'darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon darkseagreen ' +
  'darkslateblue darkslategray darkslategrey darkturquoise darkviolet deeppink deepskyblue ' +
  'dimgray dimgrey dodgerblue firebrick floralwhite forestgreen fuchsia gainsboro ghostwhite ' +
  'gold goldenrod gray green greenyellow grey honeydew hotpink indianred indigo ivory khaki ' +
  'lavender lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan ' +
  'lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon lightseagreen ' +
  'lightskyblue lightslategray lightslategrey lightsteelblue lightyellow lime limegreen linen ' +
  'magenta maroon mediumaquamarine mediumblue mediumorchid mediumpurple mediumseagreen ' +
  'mediumslateblue mediumspringgreen mediumturquoise mediumvioletred midnightblue mintcream ' +
  'mistyrose moccasin navajowhite navy oldlace olive olivedrab orange orangered orchid ' +
  'palegoldenrod palegreen paleturquoise palevioletred papayawhip peachpuff peru pink plum ' +
  'powderblue purple rebeccapurple red rosybrown royalblue saddlebrown salmon sandybrown ' +
  'seagreen seashell sienna silver skyblue slateblue slategray slategrey snow springgreen ' +
  'steelblue tan teal thistle tomato turquoise violet wheat white whitesmoke yellow yellowgreen'
).split(' ');
const NAME = `(?<![-\\w.#$])(?:${NAMED.join('|')})(?![-\\w(])`;
// A colour name as a CSS declaration value, or as a value of a style key in JS.
const CSS_NAMED = new RegExp(`([-\\w]+)\\s*:\\s*([^;{}]*?)\\b(${NAME})`, 'gi');
const JS_NAMED = new RegExp(
  `\\b(?:color|fill|stroke|background\\w*|border\\w*|outline\\w*|\\w*Shadow|\\w*Color)\\s*:\\s*` +
    `['"\`][^'"\`]*?(${NAME})[^'"\`]*['"\`]`,
  'gi'
);

/** Blank out comments, keeping offsets and line numbers. */
function stripComments(text, kind) {
  const blank = (m) => m.replace(/[^\n]/g, ' ');
  let out = text.replace(/\/\*[\s\S]*?\*\//g, blank);
  if (kind === 'html') out = out.replace(/<!--[\s\S]*?-->/g, blank);
  // A // not after a ':' or a quote, so URLs and strings like 'a//b' stay.
  if (kind === 'js') out = out.replace(/(^|[^:'"`\\/])\/\/.*$/gm, (m, pre) => pre + blank(m.slice(pre.length)));
  return out;
}

/** Literal colours in one file's text: [{ line, literal }]. */
export function findLiteralColors(text, kind) {
  const code = stripComments(text, kind);
  const hits = [];
  const add = (index, literal) => hits.push({ index, literal });
  for (const m of code.matchAll(HEX)) add(m.index, m[0]);
  for (const m of code.matchAll(COLOR_FUNCTION)) add(m.index, m[0]);
  if (kind === 'css') {
    for (const m of code.matchAll(CSS_NAMED)) {
      if (m[1].startsWith('--')) continue;
      add(m.index + m[0].length - m[3].length, m[3]);
    }
  } else {
    for (const m of code.matchAll(JS_NAMED)) add(m.index + m[0].lastIndexOf(m[1]), m[1]);
  }
  return hits
    .sort((a, b) => a.index - b.index)
    .map(({ index, literal }) => ({ line: code.slice(0, index).split('\n').length, literal }));
}

function kindOf(file) {
  if (file.endsWith('.css')) return 'css';
  if (file.endsWith('.html')) return 'html';
  return 'js';
}

function listFiles(webRoot) {
  const files = ['index.html'];
  const walk = (dir) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name);
      if (entry.isDirectory()) {
        if (!SKIPPED_DIRS.has(entry.name)) walk(path);
      } else if (SCANNED.test(entry.name) && !TEST_FILE.test(entry.name)) {
        files.push(relative(webRoot, path).split(sep).join('/'));
      }
    }
  };
  walk(join(webRoot, 'src'));
  return files;
}

/**
 * Check frontend/web. Returns { violations: [{ file, line, literal }],
 * staleExceptions: [{ file, literal }] }; both empty means the check passes.
 */
export function checkWebRoot(webRoot, { exceptions = EXCEPTIONS, tokenFiles = TOKEN_FILES } = {}) {
  const violations = [];
  const seen = new Set();
  const allowed = new Map(
    exceptions.map((e) => [e.file, new Set(e.literals.map((l) => l.toLowerCase()))])
  );
  for (const file of listFiles(webRoot)) {
    if (tokenFiles.includes(file)) continue;
    let text;
    try {
      text = readFileSync(join(webRoot, file), 'utf8');
    } catch {
      continue;
    }
    for (const hit of findLiteralColors(text, kindOf(file))) {
      const literal = hit.literal.toLowerCase();
      if (allowed.get(file)?.has(literal)) {
        seen.add(`${file}\n${literal}`);
        continue;
      }
      violations.push({ file, ...hit });
    }
  }
  const staleExceptions = exceptions.flatMap((e) =>
    e.literals
      .filter((l) => !seen.has(`${e.file}\n${l.toLowerCase()}`))
      .map((literal) => ({ file: e.file, literal }))
  );
  return { violations, staleExceptions };
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  const webRoot =
    process.argv[2] || join(fileURLToPath(new URL('..', import.meta.url)), 'frontend', 'web');
  const { violations, staleExceptions } = checkWebRoot(webRoot);
  for (const v of violations) {
    console.error(`frontend/web/${v.file}:${v.line}: literal colour ${v.literal}`);
  }
  for (const s of staleExceptions) {
    console.error(`scripts/check_literal_colors.mjs: exception ${s.literal} no longer occurs in ${s.file}`);
  }
  if (violations.length || staleExceptions.length) {
    console.error(
      'Use a --co-* token from frontend/web/src/styles/tokens.css (add one there if none ' +
        'has the value), or list a colour that cannot be a token in EXCEPTIONS.'
    );
    process.exit(1);
  }
  console.log('No literal colours in frontend/web outside the token files.');
}
