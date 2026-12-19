/**
 * Puts focus in the command box (ChatComposer's `data-command-box` textarea),
 * if one is on screen, except where focusing a text field would raise an
 * on-screen keyboard.
 */
export function focusCommandBox() {
  if (window.matchMedia?.('(pointer: coarse)').matches) return;
  document.querySelector('[data-command-box]')?.focus();
}
