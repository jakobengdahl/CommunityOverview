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
// op's broadcast), and a placed card keeps its spot reserved until then; both
// are dropped after this long if the cards never arrive.
const PENDING_WAIT_MS = 5000;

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
 *   A card placed but not drawn yet keeps its spot: a later place() avoids
 *   it, and gives the same card the same position.
 * - `reveal(ids, anchorIds)` moves the camera as little as needed to show
 *   those cards and their anchors outside the chrome, once they are drawn.
 *   Reveals waiting at the same time are all kept.
 *
 * `chromeInsets` are the screen px per side the host's floating chrome covers;
 * `sizeOf(node)` is a card's size when known before it is drawn, else null.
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
  sizeOf = null,
}) {
  const live = useRef({});
  // Declared first so it runs before the reveal effect below on every render.
  useEffect(() => {
    live.current = { getFlowNodes, getViewport, setViewport, chromeInsets, focusActive, sizeOf };
  });
  const pendingReveals = useRef([]);
  // id → { rect, expires } for cards placed but not drawn yet.
  const reserved = useRef(new Map());

  const paneSize = () => {
    const rect = wrapperRef.current?.getBoundingClientRect();
    return rect?.width > 0 ? { width: rect.width, height: rect.height } : null;
  };

  const tryReveal = () => {
    if (!pendingReveals.current.length) return;
    const { getFlowNodes: read, getViewport: camera, setViewport: move } = live.current;
    const flow = read?.() || [];
    const byId = new Map(flow.map((n) => [n.id, n]));
    const now = Date.now();
    const ready = [];
    pendingReveals.current = pendingReveals.current.filter((pending) => {
      if (pending.ids.every((id) => byId.has(id))) {
        ready.push(pending);
        return false;
      }
      return now <= pending.expires;
    });
    if (!ready.length) return;
    // Reveals that become ready together share one camera move.
    const rects = ready
      .flatMap((pending) => [...pending.ids, ...pending.anchorIds])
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
        const drawn = new Set(flow.map((n) => n.id));
        const now = Date.now();
        for (const [id, r] of reserved.current) {
          if (drawn.has(id) || now > r.expires) reserved.current.delete(id);
        }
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
        const kept = newNodes.filter((n) => reserved.current.has(n.id));
        const placed = placeNearAnchor({
          newNodes: newNodes.filter((n) => !reserved.current.has(n.id)),
          existing: [...existing.map(rectOf), ...[...reserved.current.values()].map((r) => r.rect)],
          anchor,
          visibleRect,
          sizeOf: live.current.sizeOf,
        });
        const expires = now + PENDING_WAIT_MS;
        for (const n of newNodes) {
          const pos = placed.get(n.id);
          if (!pos) continue;
          const size = live.current.sizeOf?.(n) || DEFAULT_CARD_SIZE;
          reserved.current.set(n.id, { rect: { ...pos, ...size }, expires });
        }
        kept.forEach((n) => {
          const { x, y } = reserved.current.get(n.id).rect;
          placed.set(n.id, { x, y });
        });
        return Object.fromEntries(placed);
      },
      reveal(ids, anchorIds = []) {
        if (!ids?.length) return;
        pendingReveals.current.push({ ids, anchorIds, expires: Date.now() + PENDING_WAIT_MS });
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
