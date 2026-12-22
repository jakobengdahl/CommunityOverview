/**
 * Decide what should happen when the user asks to clear the visualization,
 * given how protected the board is and where the request came from.
 *
 * Clearing always asks first:
 *   - locked    → the board is guarded via the navigation-menu lock. A
 *                 keyboard esc-esc is ignored entirely; the clear button asks
 *                 for an emphatic confirmation.
 *   - otherwise → both esc-esc and the button ask for a plain confirmation,
 *                 named session or not.
 *
 * @param {Object} params
 * @param {boolean} params.locked  Navigation-menu lock enabled for the board.
 * @param {'keyboard'|'button'} params.source  How the clear was triggered.
 * @returns {'noop'|'confirm-locked'|'confirm'}
 */
export function decideClearAction({ locked, source }) {
  if (locked) {
    return source === 'keyboard' ? 'noop' : 'confirm-locked';
  }
  return 'confirm';
}
