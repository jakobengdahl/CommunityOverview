import { useEffect, useRef } from 'react';
import { prefersReducedMotion } from './useAnimatedLayout';
import { VIEWPORT_REQUEST_DURATION_MS } from './useViewportRequest';
import {
  DEFAULT_CARD_SIZE,
  boundingRect,
  freeModelRect,
  placeNearAnchor,
  revealViewport,
} from '../utils/placement';

// A reveal waits for its cards to be drawn (a shared session draws them on the
// op's broadcast); one whose cards never arrive is dropped after this long.
const REVEAL_WAIT_MS = 5000;

// Cards and groups are what new cards must not cover; annotations are not.
const isObstacle = (n) => !n.hidden && (n.type === 'custom' || n.type === 'group');

const rectOf = (n) => ({
  x: (n.positionAbsolute ?? n.position).x,
  y: (n.positionAbsolute ?? n.position).y,
  width: n.width ?? DEFAULT_CARD_SIZE.width,
  height: n.height ?? DEFAULT_CARD_SIZE.height,
});

/**
 * Publish `{ place, reveal }` on the host's `cardPlacerRef`, so every path that
 * adds cards (expand, assistant, search) places them the same way:
 *
 * - `place(newNodes, { anchorIds })` → `{ id: {x, y} }` positions around the
 *   anchor cards on the canvas, or around the middle of the area the viewer
 *   sees past the chrome when none of them is drawn. Null while the focus view
 *   is shown: its ego-ring coordinates are not the layout to place into.
 * - `reveal(ids, anchorIds)` moves the camera as little as needed to show
 *   those cards and their anchors outside the chrome, once they are drawn.
 *
 * `chromeInsets` are the screen px per side the host's floating chrome covers.
 */
export function useCardPlacer({
  cardPlacerRef,
  nodes,
  getFlowNodes,
  getViewport,
  setViewport,
  wrapperRef,
  chromeInsets,
  focusActive,
}) {
  const live = useRef({});
  // Declared first so it runs before the reveal effect below on every render.
  useEffect(() => {
    live.current = { getFlowNodes, getViewport, setViewport, chromeInsets, focusActive };
  });
  const pendingReveal = useRef(null);

  const paneSize = () => {
    const rect = wrapperRef.current?.getBoundingClientRect();
    return rect?.width > 0 ? { width: rect.width, height: rect.height } : null;
  };

  const tryReveal = () => {
    const pending = pendingReveal.current;
    if (!pending) return;
    const { getFlowNodes: read, getViewport: camera, setViewport: move } = live.current;
    const flow = read?.() || [];
    const byId = new Map(flow.map((n) => [n.id, n]));
    if (!pending.ids.every((id) => byId.has(id))) {
      if (Date.now() > pending.expires) pendingReveal.current = null;
      return;
    }
    pendingReveal.current = null;
    const rects = [...pending.ids, ...pending.anchorIds]
      .map((id) => byId.get(id))
      .filter(Boolean)
      .map(rectOf);
    const next = revealViewport({
      viewport: camera?.(),
      pane: paneSize(),
      insets: live.current.chromeInsets,
      target: boundingRect(rects),
    });
    if (next) move?.(next, { duration: prefersReducedMotion() ? 0 : VIEWPORT_REQUEST_DURATION_MS });
  };

  useEffect(() => {
    if (!cardPlacerRef) return undefined;
    const placer = {
      place(newNodes, { anchorIds = [] } = {}) {
        const { getFlowNodes: read, getViewport: camera, chromeInsets: insets } = live.current;
        if (live.current.focusActive || !read) return null;
        const flow = read() || [];
        const existing = flow.filter(isObstacle);
        const visibleRect = freeModelRect(camera?.(), paneSize(), insets);
        const anchors = existing.filter((n) => anchorIds.includes(n.id)).map(rectOf);
        let anchor;
        if (anchors.length === 1) [anchor] = anchors;
        else if (anchors.length > 1) {
          // Several connected cards: the point between them, not their joint
          // box, which could swallow half the canvas.
          const cx = anchors.reduce((s, r) => s + r.x + r.width / 2, 0) / anchors.length;
          const cy = anchors.reduce((s, r) => s + r.y + r.height / 2, 0) / anchors.length;
          anchor = { x: cx, y: cy, width: 0, height: 0 };
        } else if (visibleRect) {
          anchor = {
            x: visibleRect.x + visibleRect.width / 2,
            y: visibleRect.y + visibleRect.height / 2,
            width: 0,
            height: 0,
          };
        } else return null;
        const placed = placeNearAnchor({
          newNodes,
          existing: existing.map(rectOf),
          anchor,
          visibleRect,
        });
        return Object.fromEntries(placed);
      },
      reveal(ids, anchorIds = []) {
        if (!ids?.length) return;
        pendingReveal.current = { ids, anchorIds, expires: Date.now() + REVEAL_WAIT_MS };
        tryReveal();
      },
    };
    cardPlacerRef.current = placer;
    return () => {
      if (cardPlacerRef.current === placer) cardPlacerRef.current = null;
    };
  }, [cardPlacerRef]); // eslint-disable-line react-hooks/exhaustive-deps

  // The cards a reveal waits for land in the flow on a later render.
  useEffect(tryReveal, [nodes]); // eslint-disable-line react-hooks/exhaustive-deps
}
