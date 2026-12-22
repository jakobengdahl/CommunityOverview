/**
 * The visible cursor drawn into the page for recordings.
 *
 * Headless Chromium paints no pointer, so a recording would show clicks with
 * nothing moving. This overlay follows the real mouse events Playwright
 * dispatches and pulses on press; it ignores pointer events, so it never
 * becomes the element a click lands on.
 */
export function installCursorOverlay() {
  const ARROW =
    '<svg xmlns="http://www.w3.org/2000/svg" width="28" height="28" viewBox="0 0 28 28">' +
    '<path d="M3 2 L3 22 L8.5 17 L12.5 26 L16 24.5 L12 15.8 L19.5 15.8 Z" ' +
    'fill="#111" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg>';

  const mount = () => {
    if (document.getElementById('demo-cursor')) return;
    const style = document.createElement('style');
    style.textContent = `
      #demo-cursor { position: fixed; left: 0; top: 0; z-index: 2147483647;
        pointer-events: none; transform: translate(-100px, -100px); }
      #demo-cursor .demo-cursor-ring { position: absolute; left: -14px; top: -14px;
        width: 28px; height: 28px; border-radius: 50%;
        background: rgba(255, 196, 0, 0.45); transform: scale(0); transition: transform 120ms; }
      #demo-cursor.pressed .demo-cursor-ring { transform: scale(1); }
      #demo-cursor svg { position: absolute; left: -3px; top: -2px; }`;
    const cursor = document.createElement('div');
    cursor.id = 'demo-cursor';
    cursor.innerHTML = `<div class="demo-cursor-ring"></div>${ARROW}`;
    document.documentElement.append(style, cursor);

    const move = (event) => {
      cursor.style.transform = `translate(${event.clientX}px, ${event.clientY}px)`;
    };
    window.addEventListener('mousemove', move, true);
    window.addEventListener('mousedown', () => cursor.classList.add('pressed'), true);
    window.addEventListener('mouseup', () => cursor.classList.remove('pressed'), true);
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mount, { once: true });
  } else {
    mount();
  }
}
