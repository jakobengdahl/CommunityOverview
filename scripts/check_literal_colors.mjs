#!/usr/bin/env node
// Fails when a stylesheet, script, the HTML shell or the web app manifest of
// frontend/web holds a literal colour (hex, rgb()/hsl() and friends, or a CSS
// colour name) outside the token files. Colours belong in
// frontend/web/src/styles/tokens.css, so a new palette or an installation's
// theme stays a change in one place; see docs/THEMING.md.
//
// packages/ui-graph-canvas and frontend/widget also run without the web app's
// tokens, so there a literal may stand only as the fallback of a token that
// tokens.css declares: var(--co-name, <literal>). In the canvas package the
// fallback must equal the token's value, so the canvas looks the same inside
// the web app and on its own.
//
// Usage: node scripts/check_literal_colors.mjs [repoRoot]   (npm run check:colors)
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

// The same, for packages/ui-graph-canvas (paths relative to the package).
export const CANVAS_EXCEPTIONS = [
  {
    file: 'src/utils/nodeColors.js',
    literals: {
      '#3B82F6': 1,
      '#10B981': 1,
      '#F97316': 1,
      '#FBBF24': 1,
      '#EF4444': 1,
      '#14B8A6': 1,
      '#6366F1': 1,
      '#D946EF': 1,
      '#06B6D4': 2,
      '#DC2626': 1,
      '#F59E0B': 1,
      '#EC4899': 1,
      '#8B5CF6': 1,
      '#646cff': 1,
      '#9CA3AF': 1,
    },
    // Node type colours are data, as in frontend/web.
  },
  {
    file: 'src/utils/nodeShapes.js',
    literals: { '#ffffff': 1, '#000000': 1 },
    // Band text colours, chosen by computed contrast against the node's colour.
  },
  {
    file: 'src/components/CustomNode.jsx',
    literals: { '#646cff': 1 },
    // The pulse falls back to the default node colour, which is data.
  },
  {
    file: 'src/utils/annotations.js',
    literals: {
      '#94a3b8': 1,
      '#ef4444': 1,
      '#f97316': 1,
      '#eab308': 1,
      '#22c55e': 1,
      '#3b82f6': 1,
      '#a855f7': 1,
      '#0f172a': 1,
      'rgba(': 3,
    },
    // Colours a user picks for an annotation and the heat-map fill built
    // from them; they are stored with the annotation.
  },
  {
    file: 'src/utils/freehandOptions.js',
    literals: {
      '#111827': 1,
      '#e6edf3': 1,
      '#FDE047': 1,
      '#4ADE80': 1,
      '#60A5FA': 1,
      '#F472B6': 1,
      '#FB923C': 1,
    },
    // Freehand stroke colours a user picks; stored with the annotation.
  },
  {
    file: 'src/components/ArrowNode.jsx',
    literals: {
      '#111827': 1,
      '#e6edf3': 1,
      '#FDE047': 1,
      '#4ADE80': 3,
      '#60A5FA': 1,
      '#F472B6': 1,
      '#FB923C': 1,
      '#fff': 2,
    },
    // Arrow colours a user picks, and the endpoint handles, drawn as SVG
    // fill attributes, which do not resolve var().
  },
  {
    file: 'src/components/LabelNode.jsx',
    literals: {
      '#e6edf3': 1,
      '#FDE047': 1,
      '#4ADE80': 1,
      '#60A5FA': 1,
      '#F472B6': 1,
      '#FB923C': 1,
      '#111827': 1,
    },
    // Label colours a user picks; stored with the annotation.
  },
  {
    file: 'src/components/NoteNode.jsx',
    literals: {
      '#FEF08A': 1,
      '#FDBA74': 1,
      '#86EFAC': 1,
      '#93C5FD': 1,
      '#F9A8D4': 1,
      '#E9D5FF': 1,
    },
    // Note colours a user picks; stored with the annotation.
  },
  {
    file: 'src/components/GenericAnnotationNode.jsx',
    literals: { '#111827': 1, 'rgb(': 1 },
    // The default annotation colour and the heat-map red; stored data.
  },
  {
    file: 'src/components/GenericAnnotationNode.css',
    literals: { '#e6edf3': 1, CanvasText: 3 },
    // The default of a colour the node paints inline from its data, and
    // system colours under forced colours, which must stay system colours.
  },
  {
    file: 'src/components/GroupNode.jsx',
    literals: {
      '#646cff': 1,
      '#111827': 1,
      '#ffffff': 1,
      '#FDE047': 1,
      '#1E3A8A': 1,
      '#10B981': 1,
      '#F97316': 1,
      '#EF4444': 1,
      '#A855F7': 1,
      '#3B82F6': 1,
      'rgba(': 1,
    },
    // Group fill and text colours a user picks, stored on the group, and a
    // pixel read back as rgba() to compute text contrast.
  },
  {
    file: 'src/components/GraphCanvas.jsx',
    literals: { '#646cff': 4, '#f0b429': 1, '#333': 1, '#9CA3AF': 1, 'rgba(': 1 },
    // The default group colour stored on a new group; the staged edge
    // stroke, kept with the edge look until the edge redesign; the
    // background dots and minimap colours, which reactflow draws as SVG
    // attributes that do not resolve var().
  },
  {
    file: 'src/utils/constants.js',
    literals: { '#666': 1 },
    // The default edge stroke, kept with the edge look until the edge redesign.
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
  return scan(stripComments(text, kind), kind).map(({ line, literal }) => ({ line, literal }));
}

/** Literal colours in comment-free `code`: [{ index, line, literal }]. */
function scan(code, kind) {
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
    .map(([index, literal]) => ({
      index,
      line: code.slice(0, index).split('\n').length,
      literal,
    }));
}

/** A colour as 'r,g,b,alpha', so '#fff', 'white' and 'rgba(255, 255, 255, 1)' compare equal. */
export function colourKey(colour) {
  let c = colour.replace(/\s/g, '').toLowerCase();
  c = { white: '#fff', black: '#000' }[c] ?? c;
  const fn = c.match(/^rgba?\((\d+),(\d+),(\d+)(?:,([\d.]+))?\)$/);
  if (fn) return [+fn[1], +fn[2], +fn[3], fn[4] === undefined ? 1 : +fn[4]].join();
  if (!/^#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})$/.test(c)) return c;
  let hex = c.slice(1);
  if (hex.length <= 4) hex = [...hex].map((d) => d + d).join('');
  const [r, g, b, a = 255] = hex.match(/../g).map((pair) => parseInt(pair, 16));
  return [r, g, b, +(a / 255).toFixed(3)].join();
}

/** The --co-* tokens a stylesheet declares: Map of name to value. */
export function readTokens(css) {
  return new Map([...css.matchAll(/(--co-[\w-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]));
}

/**
 * `value` with each var(--co-…) resolved as a browser does: to the token's
 * value in `tokens` when declared there, else to its fallback.
 */
export function resolveTokens(value, tokens) {
  const ref = /var\(\s*(--co-[\w-]+)\s*(?:,\s*((?:[^()]|\([^()]*\))*))?\)/g;
  for (let prev; prev !== value; ) {
    prev = value;
    value = value.replace(ref, (m, name, fallback) => tokens.get(name) ?? fallback?.trim() ?? m);
  }
  return value;
}

/** { token, value } when the literal at `index` is the whole fallback of var(--co-…, …). */
function fallbackAt(code, index) {
  const open = code.slice(Math.max(0, index - 80), index).match(/var\(\s*(--co-[\w-]+)\s*,\s*$/);
  if (!open) return null;
  let depth = 1;
  let end = index;
  for (; end < code.length && depth; end++) {
    if (code[end] === '(') depth++;
    else if (code[end] === ')') depth--;
  }
  return depth ? null : { token: open[1], value: code.slice(index, end - 1).trim() };
}

function kindOf(file) {
  if (file.endsWith('.css')) return 'css';
  if (file.endsWith('.html')) return 'html';
  return 'js';
}

function listFiles(root, files, dirs) {
  files = [...files];
  const walk = (dir) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name);
      if (entry.isDirectory()) {
        if (!SKIPPED_DIRS.has(entry.name)) walk(path);
      } else if (SCANNED.test(entry.name) && !TEST_FILE.test(entry.name)) {
        files.push(relative(root, path).split(sep).join('/'));
      }
    }
  };
  for (const dir of dirs) {
    if (existsSync(join(root, dir))) walk(join(root, dir));
  }
  return files;
}

/** Check frontend/web; see checkRoot. */
export function checkWebRoot(webRoot, { exceptions = EXCEPTIONS, tokenFiles = TOKEN_FILES } = {}) {
  return checkRoot(webRoot, { files: ['index.html'], dirs: ['src', 'public'], exceptions, tokenFiles });
}

/**
 * Check the files and directories under `root`. With `tokens` (readTokens),
 * a literal is allowed as the fallback of a declared token, and with
 * `fallbackEqual` only when it equals the token's value. Returns
 * { violations: [{ file, line, literal, token? }], staleExceptions: [{ file, literal }] };
 * both empty means the check passes. `token` names the var() whose fallback
 * is wrong or whose name tokens.css does not declare.
 */
export function checkRoot(
  root,
  { files = [], dirs = ['src'], exceptions = [], tokenFiles = [], tokens, fallbackEqual = false }
) {
  const violations = [];
  const key = (file, literal) => `${file}\n${literal.toLowerCase()}`;
  // Uses of each listed literal still allowed; what is left at the end is stale.
  const remaining = new Map(
    exceptions.flatMap((e) => Object.entries(e.literals).map(([l, n]) => [key(e.file, l), n]))
  );
  for (const file of listFiles(root, files, dirs)) {
    if (tokenFiles.includes(file)) continue;
    let text;
    try {
      text = readFileSync(join(root, file), 'utf8');
    } catch {
      continue;
    }
    const code = stripComments(text, kindOf(file));
    for (const { index, ...hit } of scan(code, kindOf(file))) {
      const fallback = tokens && fallbackAt(code, index);
      if (fallback) {
        const declared = tokens.get(fallback.token);
        const equal = declared && colourKey(declared) === colourKey(fallback.value);
        if (declared && (equal || !fallbackEqual)) continue;
        violations.push({ file, ...hit, token: fallback.token });
        continue;
      }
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

// What the CLI checks, relative to the repository root.
export const ROOTS = [
  { dir: 'frontend/web', check: (root) => checkWebRoot(root) },
  {
    dir: 'packages/ui-graph-canvas',
    check: (root, tokens) =>
      checkRoot(root, { exceptions: CANVAS_EXCEPTIONS, tokens, fallbackEqual: true }),
  },
  {
    // The widget keeps its own palette until the new look, so its fallbacks
    // need only name a declared token.
    dir: 'frontend/widget',
    check: (root, tokens) => checkRoot(root, { files: ['index.html'], tokens }),
  },
];

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  const repoRoot = process.argv[2] || fileURLToPath(new URL('..', import.meta.url));
  const tokens = readTokens(readFileSync(join(repoRoot, 'frontend/web', TOKEN_FILES[0]), 'utf8'));
  let failed = false;
  for (const { dir, check } of ROOTS) {
    const { violations, staleExceptions } = check(join(repoRoot, dir), tokens);
    for (const v of violations) {
      const why = !v.token
        ? `literal colour ${v.literal}`
        : tokens.has(v.token)
          ? `fallback ${v.literal}… of ${v.token} differs from its value in tokens.css`
          : `${v.token} is not declared in tokens.css`;
      console.error(`${dir}/${v.file}:${v.line}: ${why}`);
    }
    for (const s of staleExceptions) {
      console.error(
        `scripts/check_literal_colors.mjs: exception ${s.literal} occurs fewer times in ${dir}/${s.file} than listed`
      );
    }
    failed ||= violations.length > 0 || staleExceptions.length > 0;
  }
  if (failed) {
    console.error(
      'Use a --co-* token from frontend/web/src/styles/tokens.css (add one there if none ' +
        'has the value; outside frontend/web as var(--co-name, <its value>)), or list a ' +
        'colour that cannot be a token in EXCEPTIONS or CANVAS_EXCEPTIONS.'
    );
    process.exit(1);
  }
  console.log('No literal colours outside the token files.');
}
