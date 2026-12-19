/**
 * The one placement step every add path goes through (expand, assistant,
 * search): cards new to the view get a position near their anchor before they
 * are drawn or sent to the session, and once drawn the camera reveals them and
 * they pulse briefly. Cards already in the view are neither moved nor pulsed.
 *
 * The placer is the canvas's `{ place, reveal }` (ui-graph-canvas
 * useCardPlacer), held in the ref App hands the canvas.
 */

let placerRef = null;

export function setCardPlacerRef(ref) {
  placerRef = ref;
}

const NEW_CARD_PULSE = { style: 'glow', durationMs: 1600 };

/**
 * Cards are about to arrive by a path that draws them before it places them
 * (an assistant turn writing the session), so the canvas frames them with the
 * add's reveal rather than fitting the whole view to them.
 */
export function expectAddedCards() {
  placerRef?.current?.expect?.();
}

/**
 * The anchor of an assistant addition: the selected cards if any, else the
 * cards in view the new ones connect to (empty: the middle of the view).
 */
export function assistantAnchorIds({ selectedIds = [], inViewIds, newIds, edges = [] }) {
  const selected = selectedIds.filter((id) => inViewIds.has(id));
  if (selected.length) return selected;
  const fresh = new Set(newIds);
  const connected = new Set();
  for (const e of edges) {
    if (fresh.has(e.source) && inViewIds.has(e.target)) connected.add(e.target);
    if (fresh.has(e.target) && inViewIds.has(e.source)) connected.add(e.source);
  }
  return [...connected];
}

/**
 * Place the cards of `nodes` that are new to `viewNodes` around `anchor`:
 * `{ ids }` for given anchor cards, `'assistant'` to resolve it with
 * assistantAnchorIds, anything else for the middle of the view. A card with a
 * `_savedPosition` keeps it (the session already placed it), and the others
 * are placed clear of it.
 *
 * @returns {{ nodes: Array, reveal: Function|null }} `nodes` with positions
 *   set as `_savedPosition`, and `reveal(pulseNode, drawnIds?)` to call once
 *   they are drawn (null when nothing is new). `drawnIds` limits it to the
 *   new cards actually drawn, when the caller drops some: a reveal waits for
 *   every card it names. The cards pulse when the camera reveals them, so the
 *   pulse is not over before they are in view.
 */
export function placeNewCards({ nodes, viewNodes, edges = [], selectedIds = [], anchor = null }) {
  const inViewIds = new Set(viewNodes.map((n) => n.id));
  const newIds = [...new Set(nodes.filter((n) => !inViewIds.has(n.id)).map((n) => n.id))];
  if (!newIds.length) return { nodes, reveal: null };
  let anchorIds = [];
  if (anchor === 'assistant') {
    anchorIds = assistantAnchorIds({ selectedIds, inViewIds, newIds, edges });
  } else if (anchor?.ids) {
    anchorIds = anchor.ids.filter((id) => inViewIds.has(id));
  }
  const placer = placerRef?.current;
  const fresh = nodes.filter((n) => !inViewIds.has(n.id));
  const unplaced = fresh.filter((n) => !n._savedPosition);
  const fixed = fresh.filter((n) => n._savedPosition);
  const positions = unplaced.length ? placer?.place(unplaced, { anchorIds, fixed }) : null;
  const placed = positions
    ? nodes.map((n) =>
        positions[n.id] && !inViewIds.has(n.id) ? { ...n, _savedPosition: positions[n.id] } : n
      )
    : nodes;
  const reveal = (pulseNode, drawnIds = null) => {
    const drawn = drawnIds ? new Set(drawnIds) : null;
    revealCards(drawn ? newIds.filter((id) => drawn.has(id)) : newIds, anchorIds, pulseNode);
  };
  return { nodes: placed, reveal };
}

function revealCards(ids, anchorIds, pulseNode, ...options) {
  const pulse = (shown) => shown.forEach((id) => pulseNode?.(id, NEW_CARD_PULSE));
  const current = placerRef?.current;
  if (current) current.reveal(ids, anchorIds, pulse, ...options);
  else pulse(ids);
}

/**
 * Settle the cards the assistant put in the session with its view tools,
 * once they are drawn: those it gave a position (`positionedIds`) keep its
 * arrangement, moved as a group and then one by one until none overlaps
 * another card; the rest are placed around the assistant's anchor. `at` is
 * where the session holds each card, which the canvas may still be tweening
 * towards; the reveal frames those targets for cards settle leaves alone.
 * Cards that were in the view before are never moved, also after a turn
 * that rearranged them (`at` holds where they are going).
 * A card drawn in a group box stays where the box has it (the placer gives
 * it no position: its `at` is relative to the box).
 *
 * @returns {{ positions: Object, reveal: Function|null }} id → {x, y} for
 *   the new cards, and `reveal(pulseNode)` to call once they are applied
 *   (null when none of them is drawn).
 */
export function settleAssistantCards({
  addedIds,
  positionedIds = [],
  viewNodes,
  edges = [],
  selectedIds = [],
  at = {},
}) {
  const added = new Set(addedIds);
  const fresh = viewNodes.filter((n) => added.has(n.id));
  if (!fresh.length) return { positions: {}, reveal: null };
  const newIds = fresh.map((n) => n.id);
  const inViewIds = new Set(viewNodes.filter((n) => !added.has(n.id)).map((n) => n.id));
  const anchorIds = assistantAnchorIds({ selectedIds, inViewIds, newIds, edges });
  const placer = placerRef?.current;
  const own = new Set(positionedIds);
  const arranged = fresh.filter((n) => own.has(n.id) && at[n.id]);
  const resolved =
    (arranged.length &&
      placer?.resolve(
        arranged.map((n) => ({ id: n.id, ...at[n.id] })),
        { ignoreIds: newIds, at }
      )) ||
    {};
  const rest = fresh.filter((n) => !own.has(n.id) || !at[n.id]);
  const fixed = arranged.map((n) => ({ ...n, _savedPosition: resolved[n.id] || at[n.id] }));
  const placed =
    (rest.length && placer?.place(rest, { anchorIds, fixed, ignoreIds: newIds, at })) || {};
  const positions = { ...resolved, ...placed };
  const reveal = (pulseNode) =>
    revealCards(newIds, anchorIds, pulseNode, {
      at: { ...at, ...positions },
    });
  return { positions, reveal };
}
