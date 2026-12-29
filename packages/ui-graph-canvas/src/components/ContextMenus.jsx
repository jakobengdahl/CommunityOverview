import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { findDateFields } from '../utils/graphLayout';
import { MenuIcon } from './MenuIcon';

/**
 * Presentational context-menu components for GraphCanvas.
 *
 * Each component owns only its own render + click wiring; the menu's open/close
 * state, position and the action callbacks stay in GraphCanvas, which passes the
 * current menu descriptor plus an `onClose` closer. A component returns null when
 * its menu is not open, so callers can render it unconditionally.
 *
 * Keyboard/focus contract shared by every menu below:
 * - Opening a menu moves focus to its first enabled item and remembers what was
 *   focused before, so closing it (Escape, an outside click, picking an action)
 *   restores focus there instead of stranding it on a removed element.
 * - ArrowUp/ArrowDown/Home/End rove focus between the menu's top-level items
 *   (`data-menu-item="root"`); a `<Submenu>` traps the same keys while its panel
 *   is open so the two levels never fight over focus.
 * - Every actionable element is a real `<button>` (native tab/click/Enter/Space
 *   support), so touch taps and assistive tech both work with no extra wiring —
 *   the only added affordance is bigger touch targets under `(pointer: coarse)`.
 */

const ROOT_ITEM_SELECTOR = '[data-menu-item="root"]:not([disabled])';

/** Reads the container ref lazily so callers can build the handler before mount. */
function focusableRootItems(containerRef) {
  const container = containerRef.current;
  if (!container) return [];
  return Array.from(container.querySelectorAll(ROOT_ITEM_SELECTOR));
}

/**
 * Moves focus into a just-opened menu and restores it to whatever had focus
 * beforehand once the menu closes (or unmounts).
 *
 * Keyed on the menu descriptor itself, not just "is a menu open" — GraphCanvas
 * retargets an already-open menu straight to a new node/edge (no intervening
 * close), which is a fresh descriptor object each time. Keying on a boolean
 * would miss that retarget, leaving focus on a button belonging to the
 * previous target that may no longer even be in the DOM (a different node
 * type can render fewer items).
 *
 * Restoring focus on close is skipped if focus already moved somewhere else
 * on the page while the menu was open (tracked via `focusin`) — e.g. the host
 * app closes menus as a side effect of the user focusing a search/chat input;
 * closing must not then yank focus back out of the field they just clicked.
 */
function useMenuOpenFocus(containerRef, menu) {
  const previousFocusRef = useRef(null);
  const focusMovedAwayRef = useRef(false);
  useEffect(() => {
    if (!menu) return undefined;
    previousFocusRef.current = document.activeElement;
    focusMovedAwayRef.current = false;
    const items = focusableRootItems(containerRef);
    items[0]?.focus();

    const handleFocusIn = (event) => {
      if (containerRef.current && !containerRef.current.contains(event.target)) {
        focusMovedAwayRef.current = true;
      }
    };
    document.addEventListener('focusin', handleFocusIn, true);

    return () => {
      document.removeEventListener('focusin', handleFocusIn, true);
      if (focusMovedAwayRef.current) return;
      const prev = previousFocusRef.current;
      if (prev && typeof prev.focus === 'function' && document.contains(prev)) {
        prev.focus();
      }
    };
  }, [menu, containerRef]);
}

/**
 * Given a list (in DOM order) and the arrow/Home/End key that fired, returns
 * the index to move focus to next, wrapping at either end. Shared by the
 * root-level roving nav and the Submenu panel's own roving nav below, so a
 * fix to the wrap-around/Home/End semantics only has to be made once.
 */
function nextRovingIndex(items, currentElement, key) {
  const currentIndex = items.indexOf(currentElement);
  if (key === 'Home') return 0;
  if (key === 'End') return items.length - 1;
  if (key === 'ArrowDown' || key === 'ArrowRight') {
    return currentIndex < 0 ? 0 : (currentIndex + 1) % items.length;
  }
  return currentIndex < 0 ? items.length - 1 : (currentIndex - 1 + items.length) % items.length;
}

/** ArrowUp/ArrowDown/Home/End roving navigation across a menu's top-level items. */
function useRootMenuKeyNav(containerRef) {
  return useCallback(
    (event) => {
      if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
      const items = focusableRootItems(containerRef);
      if (items.length === 0) return;
      event.preventDefault();
      items[nextRovingIndex(items, document.activeElement, event.key)]?.focus();
    },
    [containerRef]
  );
}

/**
 * ArrowUp/ArrowDown/Home/End roving navigation plus a Tab focus trap, for the
 * six annotation-kind context menus (NoteNode/LabelNode/ArrowNode/
 * GenericAnnotationNode/FreehandAnnotationNode/GroupNode). Reuses
 * `nextRovingIndex` — the same roving-index algorithm `useRootMenuKeyNav`
 * above uses for the graph-node/pane menu system — rather than a third
 * implementation (task-annotation-accessible-shared-controls, closing the
 * accessibility audit's "Arrow-key navigation between menu items" and "Focus
 * trap while open" gaps, both explicitly named MISSING for every annotation
 * kind there).
 *
 * Deliberately NOT `useRootMenuKeyNav` itself: that hook (and
 * `NodeContextMenu`/`MultiNodeContextMenu`, its callers) scope roving to
 * `[data-menu-item="root"]` because those menus nest `<Submenu>` panels with
 * their own, separately-roved `[data-menu-item="sub"]` items — a marker is
 * needed there to tell the two levels apart. None of the six annotation
 * menus has a submenu; every actionable element in one of their portals is a
 * real top-level `<button>`, so this operates on `button:not([disabled])`
 * directly and needs no markup changes across five files to add the marker.
 *
 * The focus trap is minimal by design: it does not fight Tab's natural
 * document-order movement between the menu's own buttons (already correct,
 * since they are real `<button>`s), only the two points where Tab would
 * otherwise leave the menu — wrapping Tab on the last item to the first, and
 * Shift+Tab on the first item to the last.
 */
export function useAnnotationMenuKeyNav(containerRef) {
  return useCallback(
    (event) => {
      const container = containerRef.current;
      if (!container) return;
      // Left/Right rove only in the horizontal property bar
      // (task-annotation-compact-property-bar), where they are the arrows a
      // user actually reaches for. They are deliberately NOT accepted in the
      // vertical menus this same hook also serves: ArrowRight already means
      // "open this submenu" there (see Submenu below), and roving on it too
      // would move focus off the trigger the submenu just opened from.
      const rovingKeys = container.classList.contains('graph-annotation-context-menu--bar')
        ? ['ArrowDown', 'ArrowUp', 'ArrowRight', 'ArrowLeft', 'Home', 'End']
        : ['ArrowDown', 'ArrowUp', 'Home', 'End'];
      if (rovingKeys.includes(event.key)) {
        const items = Array.from(container.querySelectorAll('button:not([disabled])'));
        if (items.length === 0) return;
        event.preventDefault();
        items[nextRovingIndex(items, document.activeElement, event.key)]?.focus();
        return;
      }
      if (event.key !== 'Tab') return;
      const items = Array.from(container.querySelectorAll('button:not([disabled])'));
      if (items.length === 0) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      } else if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      }
    },
    [containerRef]
  );
}

/** Combines an internal ref (used for focus/keynav) with an optional externally-owned ref. */
function useMergedContainerRef(externalRef) {
  const containerRef = useRef(null);
  const setRef = useCallback(
    (el) => {
      containerRef.current = el;
      if (!externalRef) return;
      if (typeof externalRef === 'function') externalRef(el);
      else externalRef.current = el;
    },
    [externalRef]
  );
  return [containerRef, setRef];
}

/**
 * Keep a root-level context menu on-screen: after it renders at the raw
 * click/long-press coordinates, clamp it back inside the viewport if it
 * would overflow the right or bottom edge (e.g. right-clicking a node near
 * the bottom-right corner). Mirrors the Submenu panel's own
 * getBoundingClientRect + before-paint correction below — but Submenu is
 * positioned relative to its trigger and flips to the opposite side via a
 * CSS class, while a root menu is positioned in raw viewport coordinates, so
 * here the fix is to adjust those coordinates directly instead. A layout
 * effect (not passive) so the correction lands before the browser paints the
 * newly (re)opened menu, the same guarantee Submenu's flip relies on.
 */
function useClampedMenuPosition(containerRef, menu) {
  useLayoutEffect(() => {
    const container = containerRef.current;
    if (!menu || !container) return;
    const rect = container.getBoundingClientRect();
    const overflowX = rect.right - window.innerWidth;
    const overflowY = rect.bottom - window.innerHeight;
    if (overflowX > 0) {
      container.style.left = `${Math.max(0, menu.x - overflowX)}px`;
    }
    if (overflowY > 0) {
      container.style.top = `${Math.max(0, menu.y - overflowY)}px`;
    }
  }, [menu, containerRef]);
}

/**
 * Build a URL from a template string, substituting {field} or [field] tokens
 * with URI-encoded values from the node's data object. Returns null if the
 * template is not a valid http/https URL after substitution.
 */
export function buildContextMenuUrl(urlTemplate, nodeData) {
  if (typeof urlTemplate !== 'string') return null;
  const trimmed = urlTemplate.trim();
  if (!/^https?:\/\//i.test(trimmed)) return null;
  return trimmed.replace(/\{(\w+)\}|\[(\w+)\]/g, (_match, curlyKey, bracketKey) => {
    const key = curlyKey || bracketKey;
    const value = nodeData[key] ?? '';
    return encodeURIComponent(String(value));
  });
}

/**
 * A single flyout submenu used to group a large option set (edge types, layout
 * actions) behind one root-level trigger instead of listing every option at the
 * top level. Opens on click/Enter/Space/ArrowRight (not hover-only, so it works
 * the same on touch); Escape/ArrowLeft closes it and returns focus to the
 * trigger without closing the parent menu.
 *
 * `resetKey` should be the enclosing menu's descriptor object. GraphCanvas can
 * retarget an already-open menu straight to a different node/edge without an
 * intervening close (a new descriptor, same component instance), which would
 * otherwise leave a submenu that was open for the old target still expanded —
 * showing the new target's items but never actually opened for it. Collapse
 * whenever the identity changes.
 */
function Submenu({ label, ariaLabel, icon, items, panelClassName, resetKey }) {
  const [open, setOpen] = useState(false);
  const [flip, setFlip] = useState({ x: false, y: false });
  const triggerRef = useRef(null);
  const panelRef = useRef(null);

  const close = useCallback(() => {
    setOpen(false);
    triggerRef.current?.focus();
  }, []);

  // Collapse if the enclosing menu retargets to a different node/edge (see
  // the `resetKey` doc above). Layout effect, not a passive one: this must
  // land before the browser paints the retargeted frame, or a submenu left
  // open for the previous target would flash on screen showing the new
  // target's items before collapsing. Guarded so a resetKey change that
  // finds the submenu already closed doesn't trigger a pointless extra
  // render.
  useLayoutEffect(() => {
    setOpen((wasOpen) => (wasOpen ? false : wasOpen));
  }, [resetKey]);

  // Focus the first enabled item as soon as the panel opens.
  useEffect(() => {
    if (!open) return undefined;
    const first = panelRef.current?.querySelector('[data-menu-item="sub"]:not([disabled])');
    first?.focus();
    return undefined;
  }, [open]);

  // Keep the panel on-screen: flip to the opposite side when it would overflow.
  useLayoutEffect(() => {
    if (!open || !panelRef.current) return;
    const rect = panelRef.current.getBoundingClientRect();
    setFlip({
      x: rect.right > window.innerWidth,
      y: rect.bottom > window.innerHeight,
    });
  }, [open]);

  // Dismiss on outside interaction, same convention as the other menus.
  useEffect(() => {
    if (!open) return undefined;
    const handleOutside = (event) => {
      if (panelRef.current?.contains(event.target)) return;
      if (triggerRef.current?.contains(event.target)) return;
      setOpen(false);
    };
    document.addEventListener('mousedown', handleOutside, true);
    return () => document.removeEventListener('mousedown', handleOutside, true);
  }, [open]);

  const handleTriggerKeyDown = useCallback(
    (event) => {
      if (event.key === 'ArrowRight' || event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        setOpen(true);
      } else if (open && (event.key === 'ArrowLeft' || event.key === 'Escape')) {
        event.preventDefault();
        event.stopPropagation();
        close();
      }
    },
    [open, close]
  );

  const handlePanelKeyDown = useCallback(
    (event) => {
      if (event.key === 'ArrowLeft' || event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        close();
        return;
      }
      if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
        event.preventDefault();
        event.stopPropagation();
        const focusable = Array.from(
          panelRef.current?.querySelectorAll('[data-menu-item="sub"]:not([disabled])') || []
        );
        if (focusable.length === 0) return;
        focusable[nextRovingIndex(focusable, document.activeElement, event.key)]?.focus();
      }
    },
    [close]
  );

  const panelClasses = [
    'graph-context-menu',
    'context-submenu-panel',
    panelClassName,
    flip.x ? 'context-submenu-panel-flip-x' : '',
    flip.y ? 'context-submenu-panel-flip-y' : '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <div className="context-submenu">
      <button
        ref={triggerRef}
        type="button"
        data-menu-item="root"
        aria-haspopup="true"
        aria-expanded={open}
        aria-label={ariaLabel || label}
        className="context-submenu-trigger"
        onClick={() => setOpen((o) => !o)}
        onKeyDown={handleTriggerKeyDown}
      >
        {icon && <MenuIcon name={icon} />}
        <span>{label}</span>
        <span className="context-submenu-caret" aria-hidden="true">
          ›
        </span>
      </button>
      {open && (
        <div
          ref={panelRef}
          aria-label={ariaLabel || label}
          className={panelClasses}
          onKeyDown={handlePanelKeyDown}
        >
          {items.map((item) => (
            <button
              key={item.key}
              type="button"
              data-menu-item="sub"
              disabled={item.disabled}
              aria-disabled={item.disabled || undefined}
              title={item.description || undefined}
              className={item.active ? 'edge-type-active' : ''}
              onClick={() => {
                if (item.disabled) return;
                item.onSelect();
                // Always return focus to this trigger, even when the item's
                // onSelect (e.g. the edge-type picker) also closes the whole
                // parent menu — that unmount happens on a later render, so
                // the trigger is still mounted right now. For actions where
                // the parent menu deliberately stays open (Organize), this is
                // what keeps focus from stranding on <body> after the button
                // it was on disappears.
                close();
              }}
            >
              {item.active && <MenuIcon name="check" />}
              <span>{item.label}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

/**
 * One quiet row of a menu: an outline icon and a label. `ariaLabel` carries
 * the full wording when the visible label is the short form.
 */
function MenuRow({ icon, label, ariaLabel, title, className, onClick }) {
  return (
    <button
      type="button"
      data-menu-item="root"
      className={className}
      aria-label={ariaLabel}
      title={title}
      onClick={onClick}
    >
      <MenuIcon name={icon} />
      <span>{label}</span>
    </button>
  );
}

/**
 * The node menu: up to four common actions as tiles on top, quiet rows below,
 * Select and Dim folded into submenus, and delete on its own at the bottom, so
 * the whole menu fits a 720 px high window without scrolling.
 */
export function NodeContextMenu({
  onSaveAsTemplate,
  menu,
  labels: cml,
  schema,
  onEdit,
  onAppearance,
  onHide,
  onExpand,
  onDelete,
  onContextMenuAction,
  selectNodesByType,
  onSelectRelated,
  onViewHistory,
  onCopyLink,
  dimmedNodeIds = [],
  dimmedEdgeIds = [],
  graphEdges = [],
  onDimNodes,
  onRestoreNodes,
  onDimEdges,
  onRestoreEdges,
  onTeleport,
  onClose,
}) {
  const [containerRef, setContainerRef] = useMergedContainerRef(null);
  useMenuOpenFocus(containerRef, menu);
  useClampedMenuPosition(containerRef, menu);
  const handleRootKeyDown = useRootMenuKeyNav(containerRef);

  if (!menu) return null;
  const nodeId = menu.node.id;
  const nodeType = menu.node.data?.nodeType || menu.node.data?.type;
  const isNodeDimmed = dimmedNodeIds.includes(nodeId);
  const incidentEdgeIds = graphEdges
    .filter((e) => e.source === nodeId || e.target === nodeId)
    .map((e) => e.id);
  const incidentEdgesDimmed =
    incidentEdgeIds.length > 0 && incidentEdgeIds.every((id) => dimmedEdgeIds.includes(id));
  const run = (action) => () => {
    action();
    onClose();
  };

  const tiles = [
    onEdit && {
      key: 'edit',
      icon: 'edit',
      label: cml.edit,
      onClick: run(() => onEdit(nodeId, menu.node.data)),
    },
    onExpand && {
      key: 'related',
      icon: 'related',
      label: cml.related,
      ariaLabel: cml.expand,
      onClick: run(() => onExpand(nodeId, menu.node.data)),
    },
    onHide && { key: 'hide', icon: 'hide', label: cml.hide, onClick: run(() => onHide(nodeId)) },
    onCopyLink && {
      key: 'link',
      icon: 'link',
      label: cml.copyLink,
      ariaLabel: cml.copyNodeLink,
      onClick: run(() => onCopyLink(nodeId)),
    },
  ].filter(Boolean);

  const selectItems = [
    {
      key: 'same-type',
      label: cml.selectSameType,
      onSelect: () => selectNodesByType([nodeType]),
    },
    onSelectRelated && {
      key: 'related',
      label: cml.selectRelated,
      onSelect: () => onSelectRelated(nodeId),
    },
  ].filter(Boolean);

  const dimItems = [
    onDimNodes &&
      onRestoreNodes && {
        key: 'node',
        label: isNodeDimmed ? cml.restoreNode : cml.dimNode,
        onSelect: run(() => (isNodeDimmed ? onRestoreNodes : onDimNodes)([nodeId])),
      },
    onDimEdges &&
      onRestoreEdges &&
      incidentEdgeIds.length > 0 && {
        key: 'edges',
        label: incidentEdgesDimmed ? cml.restoreIncidentEdges : cml.dimIncidentEdges,
        onSelect: run(() => (incidentEdgesDimmed ? onRestoreEdges : onDimEdges)(incidentEdgeIds)),
      },
  ].filter(Boolean);

  const customItems = (() => {
    const configured = schema?.node_types?.[nodeType]?.context_menu;
    if (!Array.isArray(configured) || configured.length === 0) return [];
    const nodeData = menu.node.data || {};
    return configured
      .map((item, idx) => {
        if (!item?.label || !item?.action) return null;
        // A configured `icon` is the installation's own choice and is kept;
        // without one the row uses the menu's outline icons.
        const content = (fallback) =>
          item.icon ? (
            <span className="context-menu-custom-icon" aria-hidden="true">
              {item.icon}
            </span>
          ) : (
            <MenuIcon name={fallback} />
          );
        if (item.action.type === 'open_url') {
          const url = buildContextMenuUrl(item.action.url, nodeData);
          if (!url) return null;
          return (
            <button
              key={idx}
              type="button"
              data-menu-item="root"
              onClick={run(() => window.open(url, '_blank', 'noopener,noreferrer'))}
            >
              {content('external')}
              <span>{item.label}</span>
            </button>
          );
        }
        if (item.action.type === 'callback') {
          const actionName = item.action.name;
          if (!actionName || !onContextMenuAction) return null;
          return (
            <button
              key={idx}
              type="button"
              data-menu-item="root"
              onClick={run(() => onContextMenuAction(actionName, nodeId, nodeData))}
            >
              {content('action')}
              <span>{item.label}</span>
            </button>
          );
        }
        return null;
      })
      .filter(Boolean);
  })();

  return (
    <div
      ref={setContainerRef}
      className="graph-context-menu node-context-menu"
      style={{ left: menu.x, top: menu.y }}
      onKeyDown={handleRootKeyDown}
    >
      {tiles.length > 0 && (
        <div className="context-menu-tiles">
          {tiles.map((tile) => (
            <button
              key={tile.key}
              type="button"
              data-menu-item="root"
              className="context-menu-tile"
              aria-label={tile.ariaLabel}
              title={tile.ariaLabel}
              onClick={tile.onClick}
            >
              <MenuIcon name={tile.icon} size={18} />
              <span>{tile.label}</span>
            </button>
          ))}
        </div>
      )}
      {onAppearance && (
        <MenuRow
          icon="appearance"
          label={cml.appearance}
          onClick={run(() => onAppearance(nodeId))}
        />
      )}
      {onViewHistory && (
        <MenuRow
          icon="history"
          label={cml.history}
          ariaLabel={cml.viewHistory}
          onClick={run(() => onViewHistory(nodeId, menu.node.data))}
        />
      )}
      {onSaveAsTemplate && (
        <MenuRow
          icon="template"
          label={cml.saveAsTemplate}
          onClick={run(() => onSaveAsTemplate([menu.node]))}
        />
      )}
      {/* Offered only for a node another graph owns; the host decides that from
          the node's provenance and passes no handler for a local node. */}
      {onTeleport && (
        <MenuRow
          icon="external"
          label={cml.openInSourceGraph}
          title={cml.openInSourceGraphTooltip}
          onClick={run(() => onTeleport(nodeId, menu.node.data))}
        />
      )}
      {customItems}
      <div className="context-menu-separator"></div>
      <Submenu
        label={cml.select}
        icon="select"
        items={selectItems}
        panelClassName="select-list"
        resetKey={menu}
      />
      {dimItems.length > 0 && (
        <Submenu
          label={cml.dim}
          icon="dim"
          items={dimItems}
          panelClassName="dim-list"
          resetKey={menu}
        />
      )}
      {onDelete && (
        <>
          <div className="context-menu-separator"></div>
          <MenuRow
            icon="delete"
            label={cml.deleteFromGraph}
            className="context-menu-danger"
            onClick={run(() => onDelete(nodeId))}
          />
        </>
      )}
    </div>
  );
}

export function MultiNodeContextMenu({
  onSaveAsTemplate,
  menu,
  labels: cml,
  onShowOnly,
  onHide,
  onHideMultiple,
  onHideSelection,
  onDelete,
  onDeleteMultiple,
  onDeleteSelection,
  selectNodesByType,
  onOrganize,
  onAlign,
  onDistribute,
  dimmedNodeIds = [],
  dimmedEdgeIds = [],
  graphEdges = [],
  onDimNodes,
  onRestoreNodes,
  onDimEdges,
  onRestoreEdges,
  onClose,
}) {
  const [containerRef, setContainerRef] = useMergedContainerRef(null);
  useMenuOpenFocus(containerRef, menu);
  useClampedMenuPosition(containerRef, menu);
  const handleRootKeyDown = useRootMenuKeyNav(containerRef);

  if (!menu) return null;
  const actionNodes = menu.actionNodes ?? menu.nodes;
  const nodeIds = actionNodes.map((n) => n.id);
  const nodeIdSet = new Set(nodeIds);
  const allNodesDimmed = nodeIds.length > 0 && nodeIds.every((id) => dimmedNodeIds.includes(id));
  const incidentEdgeIds = Array.from(
    new Set(
      graphEdges.filter((e) => nodeIdSet.has(e.source) || nodeIdSet.has(e.target)).map((e) => e.id)
    )
  );
  const incidentEdgesDimmed =
    incidentEdgeIds.length > 0 && incidentEdgeIds.every((id) => dimmedEdgeIds.includes(id));
  // Sort-by-date needs at least two selected nodes sharing a parseable date field;
  // otherwise the pair stays visible but disabled, with the reason as its tooltip.
  // A field choice is offered only when the selection shares more than one.
  const dateFields = onOrganize ? findDateFields(actionNodes) : [];
  const dateItems =
    dateFields.length === 0
      ? [
          {
            key: 'dateHorizontal',
            label: cml.organizeDateHorizontal,
            disabled: true,
            description: cml.organizeDateUnavailable,
          },
          {
            key: 'dateVertical',
            label: cml.organizeDateVertical,
            disabled: true,
            description: cml.organizeDateUnavailable,
          },
        ]
      : dateFields.flatMap((field) => {
          const suffix = dateFields.length > 1 ? ` (${field.replace(/^metadata\./, '')})` : '';
          return [
            {
              key: `dateHorizontal:${field}`,
              label: `${cml.organizeDateHorizontal}${suffix}`,
              onSelect: () => onOrganize('dateHorizontal', { dateField: field }),
            },
            {
              key: `dateVertical:${field}`,
              label: `${cml.organizeDateVertical}${suffix}`,
              onSelect: () => onOrganize('dateVertical', { dateField: field }),
            },
          ];
        });
  const organizeItems = onOrganize
    ? [
        { key: 'tidy', label: cml.autoTidy, onSelect: () => onOrganize('tidy') },
        { key: 'cluster', label: cml.organizeCluster, onSelect: () => onOrganize('cluster') },
        {
          key: 'horizontal',
          label: cml.organizeHorizontal,
          onSelect: () => onOrganize('horizontal'),
        },
        { key: 'vertical', label: cml.organizeVertical, onSelect: () => onOrganize('vertical') },
        { key: 'tree', label: cml.organizeTree, onSelect: () => onOrganize('tree') },
        ...dateItems,
      ]
    : [];
  const alignItems = onAlign
    ? [
        { key: 'left', label: cml.alignLeft, onSelect: () => onAlign('left') },
        { key: 'centerX', label: cml.alignCenterHorizontal, onSelect: () => onAlign('centerX') },
        { key: 'right', label: cml.alignRight, onSelect: () => onAlign('right') },
        { key: 'top', label: cml.alignTop, onSelect: () => onAlign('top') },
        { key: 'centerY', label: cml.alignCenterVertical, onSelect: () => onAlign('centerY') },
        { key: 'bottom', label: cml.alignBottom, onSelect: () => onAlign('bottom') },
      ]
    : [];
  const distributeItems = onDistribute
    ? [
        {
          key: 'horizontal',
          label: cml.distributeHorizontal,
          onSelect: () => onDistribute('horizontal'),
        },
        {
          key: 'vertical',
          label: cml.distributeVertical,
          onSelect: () => onDistribute('vertical'),
        },
      ]
    : [];

  return (
    <div
      ref={setContainerRef}
      className="graph-context-menu node-context-menu multi-node-context-menu"
      style={{ left: menu.x, top: menu.y }}
      onKeyDown={handleRootKeyDown}
    >
      <div className="context-menu-header">
        {cml.nodesSelected.replace('{count}', menu.nodes.length)}
      </div>
      {onSaveAsTemplate && (
        <button
          type="button"
          data-menu-item="root"
          onClick={() => {
            onSaveAsTemplate(menu.nodes);
            onClose();
          }}
        >
          {cml.saveAsTemplate}
        </button>
      )}
      {onShowOnly && nodeIds.length > 0 && (
        <button
          type="button"
          data-menu-item="root"
          onClick={() => {
            onShowOnly(nodeIds);
            onClose();
          }}
        >
          <MenuIcon name="showOnly" />
          <span>{cml.showOnly}</span>
        </button>
      )}
      {nodeIds.length > 0 && (
        <button
          type="button"
          data-menu-item="root"
          onClick={() => {
            const types = actionNodes.map((n) => n.data?.nodeType || n.data?.type);
            selectNodesByType(types);
          }}
        >
          <MenuIcon name="select" />
          <span>{cml.selectSameType}</span>
        </button>
      )}
      {onOrganize && (
        <>
          <div className="context-menu-separator"></div>
          <Submenu
            label={cml.organize}
            icon="organize"
            ariaLabel={cml.organize}
            items={organizeItems}
            panelClassName="organize-list"
            resetKey={menu}
          />
        </>
      )}
      {onAlign && (
        <Submenu
          label={cml.align}
          icon="align"
          ariaLabel={cml.align}
          items={alignItems}
          panelClassName="align-list"
          resetKey={menu}
        />
      )}
      {onDistribute && (
        <Submenu
          label={cml.distribute}
          icon="distribute"
          ariaLabel={cml.distribute}
          items={distributeItems}
          panelClassName="distribute-list"
          resetKey={menu}
        />
      )}
      {(onHideSelection || onHideMultiple || onHide) && (
        <button
          type="button"
          data-menu-item="root"
          onClick={() => {
            if (onHideSelection) {
              onHideSelection();
            } else if (onHideMultiple) {
              onHideMultiple(nodeIds);
            } else if (onHide) {
              nodeIds.forEach((id) => onHide(id));
            }
            onClose();
          }}
        >
          <MenuIcon name="hide" />
          <span>{cml.hideAll}</span>
        </button>
      )}
      {onDimNodes && onRestoreNodes && (
        <button
          type="button"
          data-menu-item="root"
          onClick={() => {
            (allNodesDimmed ? onRestoreNodes : onDimNodes)(nodeIds);
            onClose();
          }}
        >
          <MenuIcon name="dim" />
          <span>{allNodesDimmed ? cml.restoreSelected : cml.dimSelected}</span>
        </button>
      )}
      {onDimEdges && onRestoreEdges && incidentEdgeIds.length > 0 && (
        <button
          type="button"
          data-menu-item="root"
          onClick={() => {
            (incidentEdgesDimmed ? onRestoreEdges : onDimEdges)(incidentEdgeIds);
            onClose();
          }}
        >
          <MenuIcon name="dim" />
          <span>{incidentEdgesDimmed ? cml.restoreIncidentEdges : cml.dimIncidentEdges}</span>
        </button>
      )}
      {(onDeleteSelection || onDeleteMultiple || onDelete) && (
        <>
          <div className="context-menu-separator"></div>
          <button
            type="button"
            data-menu-item="root"
            className="context-menu-danger"
            onClick={() => {
              if (onDeleteSelection) {
                onDeleteSelection();
              } else if (onDeleteMultiple) {
                onDeleteMultiple(nodeIds);
              } else if (onDelete) {
                nodeIds.forEach((id) => onDelete(id));
              }
              onClose();
            }}
          >
            <MenuIcon name="delete" />
            <span>{cml.deleteAll}</span>
          </button>
        </>
      )}
    </div>
  );
}

export function EdgeContextMenu({
  menu,
  labels: cml,
  relationshipTypes,
  onSetEdgeType,
  onEditEdge,
  onHideEdge,
  onDeleteEdge,
  dimmedEdgeIds = [],
  onDimEdges,
  onRestoreEdges,
  onClose,
}) {
  const [containerRef, setContainerRef] = useMergedContainerRef(null);
  useMenuOpenFocus(containerRef, menu);
  useClampedMenuPosition(containerRef, menu);
  const handleRootKeyDown = useRootMenuKeyNav(containerRef);

  if (!menu) return null;
  // menu.edgeIds carries the whole multi-selection when the right-clicked
  // edge is part of one (see GraphCanvas's onEdgeContextMenu); otherwise
  // just this edge.
  const edgeIds = menu.edgeIds && menu.edgeIds.length > 0 ? menu.edgeIds : [menu.edge.id];
  const allEdgesDimmed = edgeIds.every((id) => dimmedEdgeIds.includes(id));

  const validRelationshipTypes = (relationshipTypes || []).filter(
    (rt) => rt && typeof rt.type === 'string' && rt.type.length > 0
  );
  // `label` is the canvas display text (a free-text label wins over the
  // type there), so the type comes from the domain fields in `data`.
  const currentType = menu.edge.data?.type || menu.edge.label || '';
  const isGeneral = !currentType || currentType === 'RELATES_TO';

  // The type an edge already has is not a valid "change to" target — offering
  // it as a selectable choice would be a no-op dressed up as an action.
  // Picking a type closes the whole edge menu (matching the other actions
  // below), not just the submenu, so onSelect closes the root menu itself.
  const edgeTypeItems = validRelationshipTypes.length
    ? [
        {
          key: 'RELATES_TO',
          label: cml.generalConnection,
          active: isGeneral,
          disabled: isGeneral,
          onSelect: () => {
            onSetEdgeType(menu.edge.id, 'RELATES_TO');
            onClose();
          },
        },
        ...validRelationshipTypes
          .filter((rt) => rt.type !== 'RELATES_TO')
          .map((rt) => ({
            key: rt.type,
            label: rt.type,
            description: rt.description,
            active: currentType === rt.type,
            disabled: currentType === rt.type,
            onSelect: () => {
              onSetEdgeType(menu.edge.id, rt.type);
              onClose();
            },
          })),
      ]
    : [];

  return (
    <div
      ref={setContainerRef}
      className="graph-context-menu edge-context-menu"
      style={{ left: menu.x, top: menu.y }}
      onKeyDown={handleRootKeyDown}
    >
      <div className="context-menu-header">
        {menu.edge.label || menu.edge.data?.type || 'Connection'}
      </div>
      {onSetEdgeType && edgeTypeItems.length > 0 && (
        <>
          <Submenu
            label={cml.changeType}
            items={edgeTypeItems}
            panelClassName="edge-type-list"
            resetKey={menu}
          />
          <div className="context-menu-separator"></div>
        </>
      )}
      {onEditEdge && (
        <button
          type="button"
          data-menu-item="root"
          onClick={() => {
            onEditEdge(menu.edge.id, menu.edge.data);
            onClose();
          }}
        >
          <MenuIcon name="edit" />
          <span>{cml.edit}</span>
        </button>
      )}
      {onHideEdge && (
        <button
          type="button"
          data-menu-item="root"
          onClick={() => {
            onHideEdge(menu.edge.id);
            onClose();
          }}
        >
          <MenuIcon name="hide" />
          <span>{cml.hide}</span>
        </button>
      )}
      {onDimEdges && onRestoreEdges && (
        <button
          type="button"
          data-menu-item="root"
          onClick={() => {
            (allEdgesDimmed ? onRestoreEdges : onDimEdges)(edgeIds);
            onClose();
          }}
        >
          <MenuIcon name="dim" />
          <span>{allEdgesDimmed ? cml.restoreEdge : cml.dimEdge}</span>
        </button>
      )}
      {onDeleteEdge && (
        <>
          <div className="context-menu-separator"></div>
          <button
            type="button"
            data-menu-item="root"
            className="context-menu-danger"
            onClick={() => {
              onDeleteEdge(menu.edge.id);
              onClose();
            }}
          >
            <MenuIcon name="delete" />
            <span>{cml.delete}</span>
          </button>
        </>
      )}
    </div>
  );
}

export function PaneContextMenu({ menu, labels: cml, menuRef, createAnnotation }) {
  const [containerRef, setContainerRef] = useMergedContainerRef(menuRef);
  useMenuOpenFocus(containerRef, menu);
  useClampedMenuPosition(containerRef, menu);
  const handleRootKeyDown = useRootMenuKeyNav(containerRef);

  if (!menu) return null;
  return (
    <div
      ref={setContainerRef}
      className="graph-context-menu pane-context-menu"
      style={{ left: menu.x, top: menu.y }}
      onKeyDown={handleRootKeyDown}
    >
      <button
        type="button"
        data-menu-item="root"
        onClick={() => createAnnotation('note', menu.flowPosition)}
      >
        <MenuIcon name="note" />
        <span>{cml.addNote}</span>
      </button>
      <button
        type="button"
        data-menu-item="root"
        onClick={() => createAnnotation('arrow', menu.flowPosition)}
      >
        <MenuIcon name="arrow" />
        <span>{cml.addArrow}</span>
      </button>
    </div>
  );
}
