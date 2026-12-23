// covers: frontend/web/src/App.jsx
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

// Fullscreen canvas mode hides every direct child of `.app` but the canvas and
// its control row (exit button, frame controls); a summoned fullscreen viewer
// is still moved, so the summon notice (a direct child of `.app`) must be
// exempt or Return is unreachable.
// Prettier may wrap a long `:not()` chain inside its parentheses.
function readAppCss() {
  const here = dirname(fileURLToPath(import.meta.url));
  return readFileSync(join(here, '../src/App.css'), 'utf8').replace(/\(\s+([^()]*?)\s+\)/g, '($1)');
}

describe('fullscreen canvas mode', () => {
  it('keeps the summon notice visible', () => {
    const css = readAppCss();
    const rule = css.match(/\.app\.fullscreen-canvas-mode\s*>\s*([^{]+)\{/);
    expect(rule).not.toBeNull();
    expect(rule[1]).toContain(':not(.app-summon-notice)');
  });

  it('hides every other child of the app, so chat and tools stay hidden', () => {
    const css = readAppCss();
    const rule = css.match(/\.app\.fullscreen-canvas-mode\s*>\s*([^{]+)\{([^}]*)\}/);
    const exempt = [...rule[1].matchAll(/:not\(\.([\w-]+)\)/g)].map((m) => m[1]).sort();
    expect(exempt).toEqual([
      'app-canvas',
      'app-summon-notice',
      'fullscreen-canvas-exit',
      'presentation-frame-controls',
    ]);
    expect(rule[2]).toMatch(/display:\s*none/);
  });

  it('lets a tap pass through the faded exit control instead of exiting', () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const css = readFileSync(join(here, '../src/App.css'), 'utf8');
    const rule = css.match(/\.fullscreen-canvas-exit\[data-idle='true'\]\s*\{([^}]*)\}/);
    expect(rule[1]).toMatch(/opacity:\s*0/);
    expect(rule[1]).toMatch(/pointer-events:\s*none/);
  });
});
