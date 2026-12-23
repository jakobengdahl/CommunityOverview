import { useState, useEffect, useMemo, useRef, useCallback } from 'react';
import {
  X,
  PlusCircle,
  Search,
  BoxArrowInRight,
  GearFill,
  PencilSquare,
  Link45deg,
  BroadcastPin,
  Trash,
  ClockHistory,
  LockFill,
  UnlockFill,
  ArrowsFullscreen,
  QuestionCircle,
} from 'react-bootstrap-icons';
import { useI18n } from '../i18n';
import { useViewportMode } from '../hooks/useViewportMode';
import { useModalFocusTrap } from '../hooks/useModalFocusTrap';
import { useAppInstallPrompt } from '../pwa/useAppInstallPrompt';
import { useStagedCounts } from '../hooks/useStagedCounts';
import SessionContextMenu from './SessionContextMenu';
import AppLogo from './AppLogo';
import PoweredByLink from './PoweredByLink';
import StagedCountBadge from './StagedCountBadge';
import './SessionDrawer.css';

// Each row owns its pending press and the one release click it may suppress.
function SessionRow({ children, onOpenMenu, ...props }) {
  const press = useRef(null);
  const heldPointer = useRef(null);
  const suppressNextClick = useRef(false);
  const releaseTimer = useRef(null);
  const clearSuppression = useCallback(() => {
    clearTimeout(releaseTimer.current);
    releaseTimer.current = null;
    suppressNextClick.current = false;
  }, []);
  const cancel = useCallback(() => {
    clearTimeout(press.current?.timer);
    press.current = null;
  }, []);

  useEffect(() => {
    const reset = () => {
      heldPointer.current = null;
      clearSuppression();
      cancel();
    };
    const handleKeyDown = () => {
      // A held touch still owes a release click even if Escape closes its menu.
      if (heldPointer.current === null) clearSuppression();
      cancel();
    };
    const handleVisibilityChange = () => {
      if (document.hidden) reset();
    };
    const handlePointerDown = () => {
      cancel();
      // Another finger must not discard the held press's release suppression.
      if (heldPointer.current === null) clearSuppression();
    };
    document.addEventListener('pointerdown', handlePointerDown, true);
    // After release, keyboard input clears suppression if no click was emitted.
    document.addEventListener('keydown', handleKeyDown, true);
    window.addEventListener('blur', reset);
    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown, true);
      document.removeEventListener('keydown', handleKeyDown, true);
      window.removeEventListener('blur', reset);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      clearSuppression();
      cancel();
    };
  }, [cancel, clearSuppression]);

  const consumeClick = (e) => {
    if (!suppressNextClick.current) return false;
    // An intervening pointer's click must not consume the held touch's release.
    if (heldPointer.current === null) clearSuppression();
    e.preventDefault();
    e.stopPropagation();
    return true;
  };

  return (
    <div
      {...props}
      // Consume the release before descendant buttons can toggle or select.
      onClickCapture={consumeClick}
      onPointerDown={(e) => {
        cancel();
        if (heldPointer.current !== null) return;
        if (e.pointerType !== 'touch' && e.pointerType !== 'pen') return;
        heldPointer.current = e.pointerId;
        const { clientX: x, clientY: y, pointerId } = e;
        press.current = {
          x,
          y,
          pointerId,
          timer: setTimeout(() => {
            press.current = null;
            suppressNextClick.current = true;
            onOpenMenu({ x, y });
          }, 500),
        };
      }}
      onPointerMove={(e) => {
        const start = press.current;
        if (
          start &&
          start.pointerId === e.pointerId &&
          Math.hypot(e.clientX - start.x, e.clientY - start.y) > 10
        )
          cancel();
      }}
      onPointerUp={(e) => {
        if (heldPointer.current !== e.pointerId) return;
        heldPointer.current = null;
        cancel();
        // The release click follows pointerup in this event turn. If the
        // browser omits it, do not consume a later assistive activation.
        if (suppressNextClick.current) {
          clearTimeout(releaseTimer.current);
          releaseTimer.current = setTimeout(clearSuppression, 0);
        }
      }}
      onPointerCancel={(e) => {
        if (heldPointer.current !== e.pointerId) return;
        heldPointer.current = null;
        clearSuppression();
        cancel();
      }}
      onPointerLeave={cancel}
    >
      {children(consumeClick)}
    </div>
  );
}

function SessionPreview({ preview }) {
  const nodes = (preview?.nodes || []).filter(
    (node) => Number.isFinite(node.position?.x) && Number.isFinite(node.position?.y)
  );
  if (!nodes.length) return null;
  const xs = nodes.map((node) => node.position.x);
  const ys = nodes.map((node) => node.position.y);
  const minX = Math.min(...xs),
    minY = Math.min(...ys);
  const scale = Math.min(120 / (Math.max(...xs) - minX || 1), 56 / (Math.max(...ys) - minY || 1));
  const points = new Map(
    nodes.map((node) => [
      node.id,
      { x: 10 + (node.position.x - minX) * scale, y: 10 + (node.position.y - minY) * scale },
    ])
  );
  return (
    <svg className="session-drawer-preview" viewBox="0 0 140 76" aria-hidden="true">
      {(preview.edges || []).map((edge, index) => {
        const a = points.get(edge.source),
          b = points.get(edge.target);
        return a && b ? <line key={edge.id || index} x1={a.x} y1={a.y} x2={b.x} y2={b.y} /> : null;
      })}
      {nodes.map((node) => {
        const point = points.get(node.id);
        return <circle key={node.id} cx={point.x} cy={point.y} r="4" />;
      })}
    </svg>
  );
}

/**
 * SessionDrawer — full-height panel opened from the hamburger button (desktop)
 * or the Menu slot (mobile). Hosts session navigation (new / search / connect
 * / recent sessions) and the entry point to the Settings dialog.
 *
 * On a mobile-width viewport it becomes a full-width overlay sheet with a
 * scrim behind it, closable by tapping the scrim, instead of the docked
 * 280px pane desktop uses — see SessionDrawer.css for the `--mobile` variant.
 */
function SessionDrawer({
  graphName,
  preview,
  branding,
  open,
  onClose,
  sessions,
  currentSessionId,
  onNewSession,
  onConnectSession,
  onSelectSession,
  onRenameSession,
  onDeleteSession,
  onCopySessionLink,
  onCopySession,
  onCopyTriggerUrl,
  onOpenSettings,
  onOpenFirstRunGuide,
  showPoweredByLink = false,
  onOpenActivity,
  canvasLocked = false,
  onToggleLock,
  onEnterFullscreen,
  suspendEscape = false,
}) {
  const { t } = useI18n();
  const { isMobile } = useViewportMode();
  const { canInstall, promptInstall, showIosInstallHint, dismissIosInstallHint } =
    useAppInstallPrompt();
  const [searchOpen, setSearchOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [openMenuId, setOpenMenuId] = useState(null);
  const [pointerPosition, setPointerPosition] = useState(null);
  const [wasOpen, setWasOpen] = useState(open);
  const searchInputRef = useRef(null);
  const drawerRef = useRef(null);
  const sessionIds = useMemo(() => sessions.map((s) => s.id), [sessions]);
  const stagedCounts = useStagedCounts(sessionIds, open);

  // Closing while a descendant still holds focus would commit aria-hidden on
  // an ancestor of the active element in the same render that flips `open`
  // (the browser blocks this and force-blurs it, and axe/Lighthouse flag it)
  // — because unlike BottomSheet, this drawer stays mounted through close
  // for its slide-out transition rather than unmounting outright. Blurring
  // synchronously, before the state update that flips `open` is even
  // committed, avoids the race regardless of when the focus-restore effect
  // cleanup later runs. Exposed separately from closeDrawer() because some
  // actions (Activity) close the drawer from the *caller's* side — MobileShell
  // closes its own surface state around onOpenActivity rather than routing
  // through this component's onClose — so that click handler needs the same
  // blur without calling onClose itself (surface.close already does that).
  const blurFocusedDescendant = useCallback(() => {
    if (
      isMobile &&
      drawerRef.current &&
      document.activeElement &&
      drawerRef.current.contains(document.activeElement)
    ) {
      document.activeElement.blur();
    }
  }, [isMobile]);

  const closeDrawer = useCallback(() => {
    blurFocusedDescendant();
    onClose();
  }, [blurFocusedDescendant, onClose]);

  // Only one per-session menu is open at a time; drop it when the drawer closes
  // so it doesn't reappear on the next open. Reset during render (React's
  // recommended pattern for deriving from a prop change) rather than in an effect.
  if (open !== wasOpen) {
    setWasOpen(open);
    if (!open) {
      setOpenMenuId(null);
      setPointerPosition(null);
    }
  }

  // Modal focus management and body scroll lock for the mobile overlay only
  // — the same contract BottomSheet.jsx uses for the sibling search/create
  // sheets; the desktop docked panel keeps its untrapped focus behavior.
  // Without the scroll lock, a touch-scroll gesture reaching an ancestor of
  // #root would scroll the page behind the full-screen drawer. isMobile is a
  // plain input here (not specially excluded): App.jsx renders either
  // <MobileShell/> or <DesktopShell/> based on the identical isMobile value,
  // so any instance of this component only ever exists inside one of those
  // two mutually-exclusive subtrees — a real crossing of the breakpoint
  // unmounts this instance and mounts a fresh one in the other shell, rather
  // than flipping isMobile under a still-mounted SessionDrawer.
  const trapTabKey = useModalFocusTrap(drawerRef, open && isMobile);

  // Escape closes the drawer — except while a dialog is stacked on top of it
  // (settings, connect, rename), where Escape belongs to that dialog. An open
  // per-session menu is peeled off first, keeping the drawer in place. In
  // mobile mode (full-screen overlay), Tab is also trapped inside the drawer
  // the way BottomSheet already traps focus for the sibling search/create
  // sheets — desktop's docked panel keeps its untrapped tab order.
  useEffect(() => {
    if (!open || suspendEscape) return;
    const handleKeyDown = (e) => {
      if (e.key === 'Escape') {
        // Stop the event here so GraphCanvas's own Escape handler doesn't
        // also clear the canvas selection when the drawer closes.
        e.stopPropagation();
        if (openMenuId) {
          setOpenMenuId(null);
          setPointerPosition(null);
          return;
        }
        closeDrawer();
        return;
      }
      if (isMobile) trapTabKey(e);
    };
    document.addEventListener('keydown', handleKeyDown, true);
    return () => document.removeEventListener('keydown', handleKeyDown, true);
  }, [open, suspendEscape, openMenuId, closeDrawer, isMobile, trapTabKey]);

  useEffect(() => {
    if (!open || isMobile) return undefined;
    const closeOnCanvas = (event) => {
      if (event.target.closest('.app-canvas')) closeDrawer();
    };
    document.addEventListener('click', closeOnCanvas);
    return () => document.removeEventListener('click', closeOnCanvas);
  }, [open, isMobile, closeDrawer]);

  useEffect(() => {
    if (isMobile && searchOpen) searchInputRef.current?.focus();
  }, [searchOpen, isMobile]);

  const filteredSessions = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return sessions;
    return sessions.filter(
      (s) => (s.name || '').toLowerCase().includes(q) || s.id.toLowerCase().includes(q)
    );
  }, [sessions, query]);

  // --- Right-click / context-menu handlers ---

  const handleContextMenu = useCallback((sessionId, e) => {
    e.preventDefault();
    setOpenMenuId(sessionId);
    setPointerPosition({ x: e.clientX, y: e.clientY });
  }, []);

  return (
    <>
      {isMobile && (
        <div
          className={`session-drawer-scrim${open ? ' open' : ''}`}
          onClick={closeDrawer}
          data-testid="session-drawer-scrim"
          aria-hidden="true"
        />
      )}
      <div
        ref={drawerRef}
        className={`session-drawer${open ? ' open' : ''}${isMobile ? ' session-drawer--mobile' : ''}`}
        aria-hidden={!open}
        role={isMobile ? 'dialog' : undefined}
        aria-modal={isMobile ? open : undefined}
        aria-label={t('sessions.title')}
        // Matches BottomSheet.jsx's sheetRef: makes the container itself a
        // valid focus target so useModalFocusTrap's first-focusable-else-
        // container fallback can actually move focus into an (unreachable
        // today, but defensively handled) drawer with no focusable descendants.
        tabIndex={-1}
      >
        {isMobile && (
          <div className="session-drawer-header">
            <AppLogo branding={branding} className="session-drawer-app-icon" />
            <span className="session-drawer-title">{t('sessions.title')}</span>
            <button
              className="session-drawer-close"
              onClick={closeDrawer}
              title={t('sessions.close')}
              aria-label={t('sessions.close')}
            >
              <X size={20} />
            </button>
          </div>
        )}

        {isMobile && graphName?.trim() && (
          <div className="session-drawer-graph-name">{graphName.trim()}</div>
        )}

        <div className="session-drawer-actions">
          <button className="session-drawer-item" onClick={onNewSession}>
            <PlusCircle size={15} />
            <span>{t('sessions.new_session')}</span>
          </button>
          {isMobile && (
            <button
              className={`session-drawer-item${searchOpen ? ' active' : ''}`}
              onClick={() => {
                setSearchOpen(!searchOpen);
                if (searchOpen) setQuery('');
              }}
            >
              <Search size={15} />
              <span>{t('sessions.search_sessions')}</span>
            </button>
          )}
          {(searchOpen || !isMobile) && (
            <input
              ref={searchInputRef}
              type="text"
              className="session-drawer-search-input"
              aria-label={t('sessions.search_sessions')}
              placeholder={t('sessions.search_placeholder')}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          )}
          <button className="session-drawer-item" onClick={onConnectSession}>
            <BoxArrowInRight size={15} />
            <span>{t('sessions.connect_session')}</span>
          </button>
        </div>

        <div className="session-drawer-section-title">{t('sessions.recent_sessions')}</div>

        <div className="session-drawer-list">
          {filteredSessions.length === 0 && (
            <div className="session-drawer-empty">
              {query ? t('sessions.no_matches') : t('sessions.no_sessions')}
            </div>
          )}
          {filteredSessions.map((session) => (
            <SessionRow
              key={session.id}
              className={`session-drawer-session${session.id === currentSessionId ? ' current' : ''}`}
              onContextMenu={(e) => handleContextMenu(session.id, e)}
              onOpenMenu={(position) => {
                setOpenMenuId(session.id);
                setPointerPosition(position);
              }}
            >
              {(consumeClick) => (
                <>
                  <button
                    className="session-drawer-session-name"
                    onClick={(e) => {
                      if (consumeClick(e)) return;
                      onSelectSession(session.id);
                    }}
                    title={session.name ? `${session.name} (${session.id})` : session.id}
                  >
                    {session.id === currentSessionId && <SessionPreview preview={preview} />}
                    <span className="session-drawer-session-details">
                      <span className="session-drawer-session-label">
                        {session.name || session.id}
                      </span>
                      {session.name && (
                        <span className="session-drawer-session-id">{session.id}</span>
                      )}
                      <StagedCountBadge count={stagedCounts[session.id]} />
                    </span>
                  </button>
                  <SessionContextMenu
                    open={openMenuId === session.id}
                    onToggle={() => {
                      setPointerPosition(null);
                      setOpenMenuId((cur) => (cur === session.id ? null : session.id));
                    }}
                    onClose={() => {
                      setOpenMenuId(null);
                      setPointerPosition(null);
                    }}
                    triggerLabel={t('sessions.session_menu')}
                    items={[
                      {
                        key: 'rename',
                        label: t('sessions.rename_session'),
                        icon: <PencilSquare size={14} />,
                        onClick: () => onRenameSession(session.id),
                      },
                      {
                        key: 'copy-session',
                        label: t('sessions.create_copy'),
                        icon: <PlusCircle size={14} />,
                        onClick: () => onCopySession?.(session.id),
                      },
                      {
                        key: 'copy-link',
                        label: t('sessions.copy_link'),
                        icon: <Link45deg size={16} />,
                        onClick: () => onCopySessionLink?.(session.id),
                      },
                      // Only the session this browser is live on can receive pulses,
                      // so the trigger URL is offered on the current session only.
                      ...(session.id === currentSessionId && onCopyTriggerUrl
                        ? [
                            {
                              key: 'copy-trigger-url',
                              label: t('sessions.copy_trigger_url'),
                              icon: <BroadcastPin size={15} />,
                              onClick: () => onCopyTriggerUrl(session.id),
                            },
                          ]
                        : []),
                      {
                        key: 'delete',
                        label: t('sessions.delete_session'),
                        icon: <Trash size={14} />,
                        danger: true,
                        onClick: () => onDeleteSession?.(session.id),
                      },
                    ]}
                    pointerPosition={openMenuId === session.id ? pointerPosition : null}
                  />
                </>
              )}
            </SessionRow>
          ))}
        </div>

        <div className="session-drawer-footer">
          {canInstall && (
            <button className="session-drawer-item" onClick={promptInstall}>
              <PlusCircle size={15} />
              <span>{t('app_install.install')}</span>
            </button>
          )}
          {isMobile && showIosInstallHint && (
            <div className="session-drawer-install-hint" role="status">
              <span>{t('app_install.ios_hint')}</span>
              <button
                type="button"
                className="session-drawer-install-hint-dismiss"
                onClick={dismissIosInstallHint}
                aria-label={t('app_install.dismiss_hint')}
                title={t('app_install.dismiss_hint')}
              >
                <X size={16} />
              </button>
            </div>
          )}
          <button className="session-drawer-item" onClick={() => onEnterFullscreen?.()}>
            <ArrowsFullscreen size={15} />
            <span>{t('presentation.enter')}</span>
          </button>
          <button
            className={`session-drawer-item${canvasLocked ? ' active' : ''}`}
            onClick={() => onToggleLock?.()}
            aria-pressed={canvasLocked}
          >
            {canvasLocked ? <LockFill size={15} /> : <UnlockFill size={15} />}
            <span>{canvasLocked ? t('sessions.unlock_canvas') : t('sessions.lock_canvas')}</span>
          </button>
          {onOpenActivity && (
            <button
              className="session-drawer-item"
              onClick={() => {
                // MobileShell's onOpenActivity wrapper closes the surface
                // itself (surface.close()) rather than calling this
                // component's onClose, so it needs the same pre-close blur
                // closeDrawer() gives Escape/scrim/close-button — see the
                // comment on blurFocusedDescendant above.
                blurFocusedDescendant();
                onOpenActivity();
              }}
            >
              <ClockHistory size={15} />
              <span>{t('history.open')}</span>
            </button>
          )}
          {onOpenFirstRunGuide && (
            <button
              className="session-drawer-item"
              onClick={() => {
                // Same pre-close blur as Activity above: the caller closes the
                // drawer around this action.
                blurFocusedDescendant();
                onOpenFirstRunGuide();
              }}
            >
              <QuestionCircle size={15} />
              <span>{t('first_run_guide.menu_item')}</span>
            </button>
          )}
          <button className="session-drawer-item" onClick={onOpenSettings}>
            <GearFill size={15} />
            <span>{t('sessions.settings')}</span>
          </button>
          {showPoweredByLink && <PoweredByLink />}
        </div>
      </div>
    </>
  );
}

export default SessionDrawer;
