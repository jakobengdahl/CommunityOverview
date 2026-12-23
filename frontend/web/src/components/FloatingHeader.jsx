import { useEffect, useRef, useState } from 'react';
import {
  ChevronDown,
  XCircle,
  BoundingBox,
  BroadcastPin,
  Easel,
  Link45deg,
  Check2,
} from 'react-bootstrap-icons';
import { relativeLuminance } from '@community-graph/ui-graph-canvas';
import { useI18n } from '../i18n';
import './FloatingHeader.css';
import AppLogo from './AppLogo';
import WriteModeBar from './WriteModeBar';
import NodeHistoryPanel from './NodeHistoryPanel';
import SessionContextMenu from './SessionContextMenu';

const MAX_VISIBLE_DOTS = 5;
const LINK_COPIED_MS = 2000;
// Presence colours come from the server. Black text contrasts more with a dot
// than white above this luminance, where (L + 0.05) / 0.05 equals 1.05 / (L + 0.05).
const BLACK_INITIAL_ABOVE_LUMINANCE = Math.sqrt(1.05 * 0.05) - 0.05;

function initialStyle(color) {
  const black = relativeLuminance(color) > BLACK_INITIAL_ABOVE_LUMINANCE;
  return { backgroundColor: color, color: black ? 'var(--co-shade-100)' : 'var(--co-gray-100)' };
}

function initialFor(name) {
  const trimmed = (name || '').trim();
  return trimmed ? trimmed[0].toUpperCase() : '?';
}

/**
 * Presence roster: one coloured dot per connected collaborator (design 3.5).
 * Only shown once at least one other user is present so a solo session stays
 * uncluttered.
 */
function PresenceRoster({ roster, currentClientId, t }) {
  const members = Array.isArray(roster) ? roster : [];
  const others = members.filter((m) => m.client_id !== currentClientId);
  if (others.length === 0) return null;

  // Show self first, then others; cap the visible dots and summarise the rest.
  const ordered = [...members.filter((m) => m.client_id === currentClientId), ...others];
  const visible = ordered.slice(0, MAX_VISIBLE_DOTS);
  const overflow = ordered.length - visible.length;

  return (
    <div className="floating-header-presence" aria-label={t('presence.collaborators')}>
      {visible.map((m) => {
        const isSelf = m.client_id === currentClientId;
        const label = isSelf ? `${m.display_name} (${t('presence.you')})` : m.display_name;
        return (
          <span
            key={m.client_id}
            className={`floating-header-presence-dot${isSelf ? ' is-self' : ''}`}
            style={initialStyle(m.color)}
            title={label}
          >
            {initialFor(m.display_name)}
          </span>
        );
      })}
      {overflow > 0 && (
        <span className="floating-header-presence-more" title={t('presence.collaborators')}>
          +{overflow}
        </span>
      )}
    </div>
  );
}

function FloatingHeader({
  title,
  branding,
  graphName,
  drawerOpen,
  writeModeProps,
  sessionId,
  sessionName,
  roster,
  currentClientId,
  onClear,
  onToggleDrawer,
  onSummonEveryone,
  onEnterPresentation,
  onOpenFrames,
  onCopyLink,
  onRename,
  children,
}) {
  const { t } = useI18n();
  const [linkCopied, setLinkCopied] = useState(false);
  const [shareOpen, setShareOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const headerRef = useRef(null);
  useEffect(() => {
    if (!shareOpen && !menuOpen) return undefined;
    const onKeyDown = (event) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        setShareOpen(false);
        setMenuOpen(false);
      }
    };
    const onPointerDown = (event) => {
      if (!headerRef.current?.contains(event.target)) setShareOpen(false);
    };
    document.addEventListener('keydown', onKeyDown, true);
    document.addEventListener('pointerdown', onPointerDown);
    return () => {
      document.removeEventListener('keydown', onKeyDown, true);
      document.removeEventListener('pointerdown', onPointerDown);
    };
  }, [shareOpen, menuOpen]);
  useEffect(() => {
    if (!linkCopied) return undefined;
    const timer = setTimeout(() => setLinkCopied(false), LINK_COPIED_MS);
    return () => clearTimeout(timer);
  }, [linkCopied]);
  // A named session is shown by its name so users can tell views apart; the
  // id remains available in the share panel.
  const name = sessionName?.trim();
  const heading = name || graphName?.trim() || title || branding?.name || t('header.title');
  // Summoning only makes sense with someone else to bring along.
  const hasOthers = (Array.isArray(roster) ? roster : []).some(
    (m) => m.client_id !== currentClientId
  );
  const titleClass = `floating-header-title${name ? ' is-session-name' : ''}${drawerOpen ? ' is-expanded' : ''}`;
  return (
    <div
      className="floating-header"
      id="guide-target-header"
      ref={headerRef}
      data-header-surface-open={shareOpen || menuOpen ? 'true' : undefined}
    >
      <div
        className={`floating-header-bar${writeModeProps?.writeMode === 'staged' ? ' is-staged' : ''}`}
      >
        <AppLogo branding={branding} className="floating-header-app-icon" />
        <button
          className={titleClass}
          onClick={() => {
            setShareOpen(false);
            onToggleDrawer?.();
          }}
          title={heading}
          aria-expanded={!!drawerOpen}
        >
          <span>{heading}</span>
          <ChevronDown size={14} />
        </button>
        {writeModeProps && <WriteModeBar {...writeModeProps} />}
        <NodeHistoryPanel />
        <PresenceRoster roster={roster} currentClientId={currentClientId} t={t} />
        {sessionId && onCopyLink && (
          <button
            className="floating-header-copy-link"
            onClick={() => {
              if (drawerOpen) onToggleDrawer?.();
              setShareOpen(!shareOpen);
            }}
            aria-expanded={shareOpen}
          >
            {t('header.share')}
          </button>
        )}
        {hasOthers && onSummonEveryone && (
          <button
            className="floating-header-summon"
            onClick={onSummonEveryone}
            title={t('summon.bring_everyone_tooltip')}
            aria-label={t('summon.bring_everyone')}
          >
            <BroadcastPin size={15} />
          </button>
        )}
        <SessionContextMenu
          open={menuOpen}
          onToggle={() => setMenuOpen(!menuOpen)}
          onClose={() => setMenuOpen(false)}
          triggerLabel={t('header.menu')}
          items={[
            ...(sessionId && onRename
              ? [
                  {
                    key: 'rename',
                    label: t('sessions.rename_session'),
                    onClick: () => onRename(sessionId),
                  },
                ]
              : []),
            ...(onOpenFrames
              ? [
                  {
                    key: 'frames',
                    label: t('frames.title'),
                    icon: <BoundingBox size={15} />,
                    onClick: onOpenFrames,
                  },
                ]
              : []),
            ...(onEnterPresentation
              ? [
                  {
                    key: 'present',
                    label: t('presentation.enter'),
                    icon: <Easel size={15} />,
                    onClick: onEnterPresentation,
                  },
                ]
              : []),
            ...(onClear
              ? [
                  {
                    key: 'clear',
                    label: t('header.clear_canvas_aria'),
                    icon: <XCircle size={15} />,
                    onClick: onClear,
                  },
                ]
              : []),
          ]}
        />
      </div>
      {shareOpen && !drawerOpen && sessionId && (
        <div className="floating-header-share-panel">
          <strong>{t('header.share_session')}</strong>
          <p>{t('header.share_edit')}</p>
          <button onClick={async () => setLinkCopied(!!(await onCopyLink(sessionId)))}>
            {linkCopied ? <Check2 size={15} /> : <Link45deg size={15} />} {t('header.copy_link')}
          </button>
          {linkCopied && <span role="status">{t('header.link_copied')}</span>}
          <div className="floating-header-session-id" title={t('header.session_id_tooltip')}>
            {sessionId}
          </div>
        </div>
      )}
      {children}
    </div>
  );
}

export default FloatingHeader;
