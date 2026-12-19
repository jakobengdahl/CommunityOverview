import { useCallback, useEffect, useRef, useState } from 'react';
import { prefersReducedMotion } from './useAnimatedLayout';
import { VIEWPORT_REQUEST_DURATION_MS } from './useViewportRequest';
import {
  DEFAULT_CARD_SIZE,
  boundingRect,
  freeModelRect,
  intersects,
  placeNearAnchor,
  resolveGroupPlacement,
  revealViewport,
} from '../utils/placement';

// A reveal waits this long for all its cards to be drawn (a shared session
// draws them on the op's broadcast), then shows the ones that were.
const PENDING_WAIT_MS = 5000;
// A placed card keeps its spot reserved until the layout holds it. A slow
// session can take longer than a reveal waits; a stale hold only leaves a gap.
const RESERVE_MS = 60000;
// The reveal window lasts this long past the camera move: the move itself and
// the highlight the host plays on the revealed cards.
const REVEAL_SETTLE_MS = 2200;

// Cards and groups are what new cards must not cover; annotations are not.
const isObstacle = (n) => !n.hidden && (n.type === 'custom' || n.type === 'group');

// `at` holds where the session has a free card when the canvas may still be
// moving it there (an arrange tweening); a grouped card keeps its drawn spot.
const rectOf = (n, at = null) => {
  const pos = (!n.parentId && at?.[n.id]) || n.positionAbsolute || n.position;
  return {
    x: pos.x,
    y: pos.y,
    width: n.width ?? DEFAULT_CARD_SIZE.width,
    height: n.height ?? DEFAULT_CARD_SIZE.height,
  };
};
const centreOf = (r) => ({ x: r.x + r.width / 2, y: r.y + r.height / 2 });

/**
 * Publish `{ place, reveal }` on the host's `cardPlacerRef`, so every path that
 * adds cards (expand, assistant, search) places them the same way:
 *
 * - `place(newNodes, { anchorIds })` → `{ id: {x, y} }` positions around the
 *   anchor cards, or around the middle of the area the viewer sees past the
 *   chrome when none of them is laid out (the middle of the layout when that
 *   area is unknown). They avoid every card of `getLayoutNodes()` (falling
 *   back to the drawn ones): cards a large canvas has not drawn yet and hidden
 *   ones included, and under the focus view the layout it was entered from.
 *   `fixed` are new cards that already have a `_savedPosition`; they are not
 *   placed but kept clear of. A card placed but not laid out yet keeps its
 *   spot: a later place() avoids it, and gives the same card the same
 *   position while nothing laid out has moved onto it. `ignoreIds` are cards
 *   already drawn that are being placed anew, so they are no obstacle; `at`
 *   overrides positions as for rectOf. A new card drawn in a group box stays
 *   there unless it covers another card (then it gets a box-relative
 *   position off it); a fixed one is not moved.
 * - `resolve(cards, { ignoreIds, at })` → `{ id: {x, y} }` for new cards that
 *   come with positions of their own (`{id, x, y}`, an assistant's layout):
 *   kept as arranged, shifted as a group and then one by one until none
 *   overlaps another card (resolveGroupPlacement). A card drawn in a group
 *   box stays there unless it covers another card, as in place().
 * - `reveal(ids, anchorIds, onShown)` asks the host to draw those cards
 *   (`ensureDrawn(ids)`) and moves the camera as little as needed to show
 *   them and the anchor nearest them outside the chrome, once drawn; after
 *   PENDING_WAIT_MS it shows those that were. `onShown(drawnIds)` runs with
 *   that camera move, so a highlight plays while the cards are in view.
 *   Reveals waiting at the same time are all kept. `{ at }` gives positions
 *   the cards are on their way to, which the camera frames instead.
 * - `expect()` says cards are about to be added by a path that draws them
 *   before it calls the placer (an assistant turn writing the session).
 *
 * Every call above, and `expect()`, runs `onAdd()`: the host's cue that the
 * cards arriving next are an addition, whose reveal frames them, not a load.
 *
 * Returns `{ revealing, offscreen, fitOffscreen, dismissOffscreen }`:
 * `revealing` is true from a reveal() until its cards have been shown and
 * highlighted; `offscreen` is how many revealed cards the camera left out of
 * view to stay readable (0 for none), `fitOffscreen()` frames all of them and
 * `dismissOffscreen()` drops the count.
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
  getLayoutNodes = null,
  ensureDrawn = null,
  onAdd = null,
}) {
  const live = useRef({});
  // Declared first so it runs before the reveal effect below on every render.
  useEffect(() => {
    live.current = {
      getFlowNodes,
      getLayoutNodes,
      ensureDrawn,
      getViewport,
      setViewport,
      chromeInsets,
      focusActive,
      sizeOf,
      onAdd,
    };
  });
  const pendingReveals = useRef([]);
  const [revealing, setRevealing] = useState(false);
  // { count, anchor, cards } of the last reveal that left cards out of view.
  const [offscreen, setOffscreen] = useState(null);
  const settleTimer = useRef(null);
  useEffect(() => () => clearTimeout(settleTimer.current), []);
  const settleLater = () => {
    clearTimeout(settleTimer.current);
    settleTimer.current = setTimeout(() => {
      if (!pendingReveals.current.length) setRevealing(false);
    }, REVEAL_SETTLE_MS);
  };
  // id → { rect, expires } for cards placed but not drawn yet.
  const reserved = useRef(new Map());

  const paneSize = () => {
    const rect = wrapperRef.current?.getBoundingClientRect();
    return rect?.width > 0 ? { width: rect.width, height: rect.height } : null;
  };

  // The cards new ones must avoid, and the model rect the viewer sees; null
  // while the host has no layout to read.
  const readLayout = (ignoreIds, at) => {
    const {
      getFlowNodes,
      getLayoutNodes,
      getViewport: camera,
      chromeInsets: insets,
    } = live.current;
    const read = getLayoutNodes || getFlowNodes;
    if (!read) return null;
    const layout = read() || [];
    const existing = layout.filter((n) => isObstacle(n) && !ignoreIds.includes(n.id));
    return {
      layout,
      existing,
      existingRects: existing.map((n) => rectOf(n, at)),
      // The focus view's camera frames its ego ring, not the layout placed into.
      visibleRect: live.current.focusActive ? null : freeModelRect(camera?.(), paneSize(), insets),
    };
  };

  // A new card drawn in a group box keeps its spot unless it covers another
  // card; then its box's new cards move off together, their own box being no
  // obstacle, as a position relative to the box (how the box and the session
  // keep it). The box is not moved or resized, so they can end outside it.
  const unstackGrouped = (ids, view, others) => {
    const drawn = new Map(view.layout.map((n) => [n.id, n]));
    const out = {};
    for (const boxId of new Set(ids.map((id) => drawn.get(id).parentId))) {
      const box = drawn.get(boxId);
      if (!box) continue;
      const origin = rectOf(box);
      const mine = ids
        .filter((id) => drawn.get(id).parentId === boxId)
        .map((id) => ({ id, ...rectOf(drawn.get(id)) }));
      const skip = new Set([boxId, ...mine.map((c) => c.id)]);
      const existing = view.existingRects.filter((_, i) => !skip.has(view.existing[i].id));
      const moved = resolveGroupPlacement({
        cards: mine,
        existing: [...existing, ...others],
        visibleRect: view.visibleRect,
      });
      for (const card of mine) {
        const pos = moved.get(card.id);
        if (pos && (pos.x !== card.x || pos.y !== card.y)) {
          out[card.id] = { x: pos.x - origin.x, y: pos.y - origin.y };
        }
      }
    }
    return out;
  };

  const tryReveal = () => {
    if (!pendingReveals.current.length) return;
    const { getFlowNodes: read, getViewport: camera, setViewport: move } = live.current;
    const flow = read?.() || [];
    const byId = new Map(flow.map((n) => [n.id, n]));
    const now = Date.now();
    const ready = [];
    let dropped = false;
    pendingReveals.current = pendingReveals.current.filter((pending) => {
      const all = pending.ids.every((id) => byId.has(id));
      // Past its wait a reveal shows what was drawn rather than nothing: a card
      // can be dropped on the way (membership change, hidden, focus view).
      if (all || now > pending.expires) {
        if (all || pending.ids.some((id) => byId.has(id))) ready.push(pending);
        else dropped = true;
        return false;
      }
      return true;
    });
    if (!ready.length) {
      // A reveal with nothing left to show still ends the reveal window.
      if (dropped) settleLater();
      return;
    }
    // Reveals that become ready together share one camera move.
    const rectsOf = (key) => {
      const seen = new Set();
      return ready.flatMap((pending) =>
        pending[key]
          .filter((id) => !seen.has(id) && seen.add(id) && byId.has(id))
          .map((id) => rectOf(byId.get(id), pending.at))
      );
    };
    const cards = rectsOf('ids');
    // Of several anchors, the one nearest the cards: their joint box could
    // swallow half the canvas and leave no room at a readable zoom.
    const toCards = centreOf(boundingRect(cards));
    const anchor =
      rectsOf('anchorIds')
        .map((r) => ({ r, d: Math.hypot(centreOf(r).x - toCards.x, centreOf(r).y - toCards.y) }))
        .sort((p, q) => p.d - q.d)[0]?.r || null;
    const { viewport: next, offscreen: hidden } = revealViewport({
      viewport: camera?.(),
      pane: paneSize(),
      insets: live.current.chromeInsets,
      anchor,
      cards,
    });
    if (next) move?.(next, { duration: prefersReducedMotion() ? 0 : VIEWPORT_REQUEST_DURATION_MS });
    setOffscreen(hidden ? { count: hidden, anchor, cards } : null);
    ready.forEach((pending) => pending.onShown?.(pending.ids.filter((id) => byId.has(id))));
    settleLater();
  };
  // Each reveal's wait ends on a timer, not on the next render that may not come.
  const timers = useRef(new Set());
  useEffect(() => () => timers.current.forEach(clearTimeout), []);

  useEffect(() => {
    if (!cardPlacerRef) return undefined;
    const placer = {
      place(cards, { anchorIds = [], fixed: given = [], ignoreIds = [], at = null } = {}) {
        live.current.onAdd?.();
        const view = readLayout(ignoreIds, at);
        if (!view) return null;
        const { existing, visibleRect } = view;
        // A card drawn in a group box is placed by unstackGrouped (its own
        // position is relative to the box); meanwhile it is an obstacle.
        const drawn = new Map(view.layout.map((n) => [n.id, n]));
        const inBox = (n) => drawn.get(n.id)?.parentId;
        const existingRects = [
          ...view.existingRects,
          ...[...cards, ...given].filter(inBox).map((n) => rectOf(drawn.get(n.id))),
        ];
        const newNodes = cards.filter((n) => !inBox(n));
        const fixed = given.filter((n) => !inBox(n));
        const now = Date.now();
        for (const [id, r] of reserved.current) {
          if (drawn.has(id) || now > r.expires) reserved.current.delete(id);
        }
        const anchors = existing.filter((n) => anchorIds.includes(n.id)).map((n) => rectOf(n, at));
        let anchor;
        if (anchors.length === 1) [anchor] = anchors;
        else if (anchors.length > 1) {
          // Several connected cards: the point between them, not their joint
          // box, which could swallow half the canvas.
          const cx = anchors.reduce((s, r) => s + r.x + r.width / 2, 0) / anchors.length;
          const cy = anchors.reduce((s, r) => s + r.y + r.height / 2, 0) / anchors.length;
          anchor = { x: cx, y: cy, width: 0, height: 0 };
        } else {
          // The middle of the view, else of the layout: any start point gives
          // a free spot, the ring search only decides how close.
          const around = visibleRect || boundingRect(existingRects);
          anchor = around
            ? {
                x: around.x + around.width / 2,
                y: around.y + around.height / 2,
                width: 0,
                height: 0,
              }
            : { x: 0, y: 0, width: 0, height: 0 };
        }
        // A spot is kept only while no laid-out card has moved onto it since
        // (removed and re-added, with another card dragged or added there).
        for (const n of newNodes) {
          const r = reserved.current.get(n.id);
          if (r && existingRects.some((o) => intersects(o, r.rect))) reserved.current.delete(n.id);
        }
        const kept = newNodes.filter((n) => reserved.current.has(n.id));
        const fixedRects = fixed
          .filter((n) => n._savedPosition)
          .map((n) => ({
            ...n._savedPosition,
            ...(live.current.sizeOf?.(n) || DEFAULT_CARD_SIZE),
          }));
        const placed = placeNearAnchor({
          newNodes: newNodes.filter((n) => !reserved.current.has(n.id)),
          existing: [
            ...existingRects,
            ...fixedRects,
            ...[...reserved.current.values()].map((r) => r.rect),
          ],
          anchor,
          visibleRect,
          sizeOf: live.current.sizeOf,
        });
        const expires = now + RESERVE_MS;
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
        const boxed = unstackGrouped(
          cards.filter(inBox).map((n) => n.id),
          view,
          [...fixedRects, ...[...reserved.current.values()].map((r) => r.rect)]
        );
        return { ...Object.fromEntries(placed), ...boxed };
      },
      resolve(cards, { ignoreIds = [], at = null } = {}) {
        live.current.onAdd?.();
        const view = readLayout(ignoreIds, at);
        if (!view || !cards?.length) return null;
        const drawn = new Map(view.layout.map((n) => [n.id, n]));
        // A card in a group box stays where the box has it, as an obstacle,
        // unless it covers a card (unstackGrouped).
        const grouped = cards.filter((c) => drawn.get(c.id)?.parentId);
        const free = cards.filter((c) => !drawn.get(c.id)?.parentId);
        const sized = free.map((c) => {
          const n = drawn.get(c.id);
          const size = n
            ? {
                width: n.width ?? DEFAULT_CARD_SIZE.width,
                height: n.height ?? DEFAULT_CARD_SIZE.height,
              }
            : live.current.sizeOf?.(c) || DEFAULT_CARD_SIZE;
          return { id: c.id, x: c.x, y: c.y, ...size };
        });
        const now = Date.now();
        const held = [...reserved.current]
          .filter(([id, r]) => !drawn.has(id) && !ignoreIds.includes(id) && now <= r.expires)
          .map(([, r]) => r.rect);
        const settled = resolveGroupPlacement({
          cards: sized,
          existing: [
            ...view.existingRects,
            ...held,
            ...grouped.map((c) => rectOf(drawn.get(c.id))),
          ],
          visibleRect: view.visibleRect,
        });
        const freeRects = sized.map((c) => ({ ...c, ...settled.get(c.id) }));
        return {
          ...Object.fromEntries(settled),
          ...unstackGrouped(
            grouped.map((c) => c.id),
            view,
            [...held, ...freeRects]
          ),
        };
      },
      reveal(ids, anchorIds = [], onShown = null, { at = null } = {}) {
        if (!ids?.length) return;
        live.current.onAdd?.();
        clearTimeout(settleTimer.current);
        setRevealing(true);
        pendingReveals.current.push({
          ids,
          anchorIds,
          at,
          onShown,
          expires: Date.now() + PENDING_WAIT_MS,
        });
        // A large canvas draws only a slice of its cards; new ones must be in it.
        live.current.ensureDrawn?.(ids);
        tryReveal();
        const timer = setTimeout(() => {
          timers.current.delete(timer);
          tryReveal();
        }, PENDING_WAIT_MS + 1);
        timers.current.add(timer);
      },
      expect() {
        live.current.onAdd?.();
      },
    };
    cardPlacerRef.current = placer;
    return () => {
      if (cardPlacerRef.current === placer) cardPlacerRef.current = null;
    };
  }, [cardPlacerRef]); // eslint-disable-line react-hooks/exhaustive-deps

  // The cards a reveal waits for land in the flow on a later render.
  useEffect(tryReveal, [nodes]); // eslint-disable-line react-hooks/exhaustive-deps

  const fitOffscreen = useCallback(() => {
    if (!offscreen) return;
    const { getViewport: camera, setViewport: move, chromeInsets: insets } = live.current;
    // Asked for, so past the readable zoom if that is what it takes.
    const { viewport: next } = revealViewport({
      viewport: camera?.(),
      pane: paneSize(),
      insets,
      anchor: offscreen.anchor,
      cards: offscreen.cards,
      minZoom: 0.1,
    });
    if (next) move?.(next, { duration: prefersReducedMotion() ? 0 : VIEWPORT_REQUEST_DURATION_MS });
    setOffscreen(null);
  }, [offscreen]); // eslint-disable-line react-hooks/exhaustive-deps
  const dismissOffscreen = useCallback(() => setOffscreen(null), []);

  return { revealing, offscreen: offscreen?.count || 0, fitOffscreen, dismissOffscreen };
}
