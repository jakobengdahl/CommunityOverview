#!/usr/bin/env node
// Fails when a stylesheet, script, the HTML shell or the web app manifest of
// frontend/web holds a literal colour (hex, rgb()/hsl() and friends, or a CSS
// colour name) outside the token files. Colours belong in
// frontend/web/src/styles/tokens.css, so a new palette or an installation's
// theme stays a change in one place; see docs/THEMING.md.
//
// Usage: node scripts/check_literal_colors.mjs [webRoot]   (npm run check:colors)

import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

// Files that define colours rather than use them.
export const TOKEN_FILES = ['src/styles/tokens.css'];

// Literals that cannot be a token, per file, each with the number of times it
// occurs there. One use more is a violation and one fewer a stale entry, so a
// listed literal cannot spread to a new styling use and the list cannot go stale.
export const EXCEPTIONS = [
  {
    file: 'index.html',
    literals: { '#1a1a1a': 1 },
    // <meta name="theme-color"> is read by the browser before any CSS loads
    // and does not resolve var(). Keep it equal to --co-surface-app.
  },
  {
    file: 'public/manifest.webmanifest',
    literals: { '#1a1a1a': 2 },
    // background_color and theme_color of the installed app, read by the
    // browser outside any stylesheet. Keep them equal to --co-surface-app.
  },
  {
    file: 'src/components/FloatingToolbar.jsx',
    literals: {
      '#3B82F6': 1,
      '#10B981': 1,
      '#F97316': 2,
      '#FBBF24': 2,
      '#EF4444': 2,
      '#14B8A6': 2,
      '#6366F1': 1,
      '#D946EF': 1,
      '#06B6D4': 2,
      '#DC2626': 1,
      '#8B5CF6': 2,
      '#84CC16': 1,
      '#F59E0B': 1,
      '#EC4899': 1,
      '#6B7280': 1,
      '#646cff': 1,
      '#9CA3AF': 1,
    },
    // Node type colours are data: fallbacks for types without a colour in
    // the schema config. They also feed SVG fill attributes, which do not
    // resolve var().
  },
  {
    file: 'src/store/graphStore.js',
    literals: { '#9CA3AF': 1 },
    // The same node type fallback colour, handed to the graph canvas as data.
  },
  {
    file: 'src/components/EditEdgeDialog.jsx',
    literals: { '#666666': 2 },
    // Default value of an <input type="color">, which takes only #rrggbb, and
    // is stored on the edge.
  },
];

const SCANNED = /\.(css|jsx?|html|webmanifest)$/;
const SKIPPED_DIRS = new Set(['node_modules', 'dist', 'test']);
const TEST_FILE = /\.test\.jsx?$/;

const HEX = /(?<![\w&#])#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})(?![\w-])/gi;
const COLOR_FUNCTION = /(?<![-\w.$])(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color|light-dark)\(/gi;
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
// CSS system colours. Words like canvas, field and mark are common strings in
// code, so these count only in a CSS declaration value.
const SYSTEM = (
  'accentcolor accentcolortext activetext buttonborder buttonface buttontext canvas ' +
  'canvastext field fieldtext graytext highlight highlighttext linktext mark marktext ' +
  'selecteditem selecteditemtext visitedtext'
).split(' ');
const nameRegex = (names) => new RegExp(`(?<![-\\w.#$])(?:${names.join('|')})(?![-\\w(])`, 'gi');
// A colour name in a CSS declaration value, custom properties included.
const CSS_VALUE = /[-\w]+\s*:([^;{}]*)/g;
const NAME_ONLY = nameRegex(NAMED);
const CSS_NAME = nameRegex([...NAMED, ...SYSTEM]);
// A string, template or attribute value in JS or HTML. Words in code are
// identifiers, never colours, so a colour name counts only inside one.
const STRING = /'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*"|`(?:[^`\\]|\\.)*`/g;

/** Blank out comments, keeping offsets and line numbers; strings are kept whole. */
function stripComments(text, kind) {
  const blank = (m) => m.replace(/[^\n]/g, ' ');
  // One left-to-right pass, so a '/*' inside a string (accept="image/*") opens no comment.
  const comment = ['\\/\\*[\\s\\S]*?\\*\\/'];
  if (kind === 'html') comment.push('<!--[\\s\\S]*?-->');
  // A // not after a ':', so a URL outside a string stays.
  if (kind === 'js') comment.push('(?<![:\\\\/])\\/\\/.*');
  const token = new RegExp(`(${STRING.source})|${comment.join('|')}`, 'g');
  return text.replace(token, (m, string) => (string ? m : blank(m)));
}

/** Colour names in the CSS declaration values of `css`, which starts at `offset`. */
function cssValues(css, offset) {
  return [...css.matchAll(CSS_VALUE)].map((m) => ({
    index: offset + m.index + m[0].length - m[1].length,
    text: m[1],
    names: CSS_NAME,
  }));
}

/** Literal colours in one file's text: [{ line, literal }]. */
export function findLiteralColors(text, kind) {
  const code = stripComments(text, kind);
  const hits = new Map();
  const add = (index, literal) => hits.set(index, literal);
  for (const m of code.matchAll(HEX)) add(m.index, m[0]);
  for (const m of code.matchAll(COLOR_FUNCTION)) add(m.index, m[0]);
  const values =
    kind === 'css'
      ? cssValues(code, 0)
      : [...code.matchAll(STRING)].map((m) => ({ index: m.index, text: m[0], names: NAME_ONLY }));
  // An HTML <style> block is a stylesheet: names count in its declaration values.
  if (kind === 'html') {
    for (const m of code.matchAll(/(<style\b[^>]*>)([\s\S]*?)<\/style>/gi)) {
      values.push(...cssValues(m[2], m.index + m[1].length));
    }
  }
  for (const v of values) {
    for (const m of v.text.matchAll(v.names)) add(v.index + m.index, m[0]);
  }
  return [...hits]
    .sort((a, b) => a[0] - b[0])
    .map(([index, literal]) => ({ line: code.slice(0, index).split('\n').length, literal }));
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
  for (const dir of ['src', 'public']) {
    if (existsSync(join(webRoot, dir))) walk(join(webRoot, dir));
  }
  return files;
}

/**
 * Check frontend/web. Returns { violations: [{ file, line, literal }],
 * staleExceptions: [{ file, literal }] }; both empty means the check passes.
 */
export function checkWebRoot(webRoot, { exceptions = EXCEPTIONS, tokenFiles = TOKEN_FILES } = {}) {
  const violations = [];
  const key = (file, literal) => `${file}\n${literal.toLowerCase()}`;
  // Uses of each listed literal still allowed; what is left at the end is stale.
  const remaining = new Map(
    exceptions.flatMap((e) => Object.entries(e.literals).map(([l, n]) => [key(e.file, l), n]))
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
      const k = key(file, hit.literal);
      if (remaining.get(k) > 0) {
        remaining.set(k, remaining.get(k) - 1);
        continue;
      }
      violations.push({ file, ...hit });
    }
  }
  const staleExceptions = exceptions.flatMap((e) =>
    Object.keys(e.literals)
      .filter((l) => remaining.get(key(e.file, l)) > 0)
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
    console.error(
      `scripts/check_literal_colors.mjs: exception ${s.literal} occurs fewer times in ${s.file} than listed`
    );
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
