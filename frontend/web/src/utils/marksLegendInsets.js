const SIDES = ['top', 'right', 'bottom', 'left'];

/**
 * The env(safe-area-inset-*) values in px, read from the --safe-area-* custom
 * properties App.css sets on `element` (the browser substitutes env() there).
 */
export function readSafeAreaInsets(element) {
  const style = element ? window.getComputedStyle(element) : null;
  return Object.fromEntries(
    SIDES.map((side) => [side, parseFloat(style?.getPropertyValue(`--safe-area-${side}`)) || 0])
  );
}

/**
 * The canvas margins the floating chrome covers, so a dragged legend can never
 * be parked under it. Mirrors the chrome's CSS, safe area included: header and
 * search above the toolbar's top (80px), the toolbar rail (and the session
 * drawer) on the left as App.css's --graph-marks-legend-left, the chat panel
 * (380px) or its minimized bar (40px) 16px from the right. `isMobile` is the
 * flag that mounts MobileShell instead of that chrome: its 44px top bar and
 * 64px bottom nav.
 */
export function marksLegendInsetsFor({
  fullscreen,
  isMobile,
  chatPanelOpen,
  drawerOpen,
  safeArea,
}) {
  if (fullscreen) return undefined;
  const { top, right, bottom, left } = safeArea;
  if (isMobile) return { top: 52 + top, right, bottom: 72 + bottom, left };
  return {
    top: 80 + top,
    right: (chatPanelOpen ? 404 : 64) + right,
    bottom,
    left: (drawerOpen ? 280 + 128 : 128) + left,
  };
}
