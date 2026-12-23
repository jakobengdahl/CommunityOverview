import { useEffect, useState } from 'react';
import {
  List,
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
}) {
  const { t } = useI18n();
  const [linkCopied, setLinkCopied] = useState(false);
  useEffect(() => {
    if (!linkCopied) return undefined;
    const timer = setTimeout(() => setLinkCopied(false), LINK_COPIED_MS);
    return () => clearTimeout(timer);
  }, [linkCopied]);
  // A named session is shown by its name so users can tell views apart; the
  // id chip stays beside it for copying.
  const name = sessionName?.trim();
  const heading = name || graphName?.trim() || title || branding?.name || t('header.title');
  // Summoning only makes sense with someone else to bring along.
  const hasOthers = (Array.isArray(roster) ? roster : []).some(
    (m) => m.client_id !== currentClientId
  );
  const titleClass = `floating-header-title${name ? ' is-session-name' : ''}${drawerOpen ? ' is-expanded' : ''}`;
  return (
    <div className="floating-header" id="guide-target-header">
      <div
        className={`floating-header-bar${writeModeProps?.writeMode === 'staged' ? ' is-staged' : ''}`}
      >
        <AppLogo branding={branding} className="floating-header-app-icon" />
        <button
          className="floating-header-hamburger"
          onClick={() => onToggleDrawer?.()}
          title={t('header.menu')}
          aria-label={t('header.menu')}
        >
          <List size={20} />
        </button>
        {sessionId && onRename ? (
          <button
            className={`${titleClass} floating-header-title-rename`}
            onClick={() => onRename(sessionId)}
            title={heading}
          >
            {heading}
          </button>
        ) : (
          <span className={titleClass} title={heading}>
            {heading}
          </span>
        )}
        {sessionId && (
          <span className="floating-header-session-id" title={t('header.session_id_tooltip')}>
            {sessionId}
          </span>
        )}
        {sessionId && onCopyLink && (
          <span className="floating-header-copy-link-wrap">
            <button
              className="floating-header-copy-link"
              onClick={async () => setLinkCopied(!!(await onCopyLink(sessionId)))}
              title={t('header.copy_link')}
              aria-label={t('header.share')}
            >
              {linkCopied ? <Check2 size={15} /> : <Link45deg size={15} />}
              {/* Hidden by CSS at narrow widths; aria-label keeps the name. */}
              <span className="floating-header-share-label">{t('header.share')}</span>
            </button>
            {/* Floats below the bar so it never widens the row at narrow widths. */}
            {linkCopied && (
              <span className="floating-header-link-copied" role="status">
                {t('header.link_copied')}
              </span>
            )}
          </span>
        )}
        {writeModeProps && <WriteModeBar {...writeModeProps} />}
        <NodeHistoryPanel />
        <PresenceRoster roster={roster} currentClientId={currentClientId} t={t} />
        {hasOthers && onSummonEveryone && (
          <button
            className="floating-header-summon"
            onClick={() => onSummonEveryone()}
            title={t('summon.bring_everyone_tooltip')}
            aria-label={t('summon.bring_everyone')}
          >
            <BroadcastPin size={15} />
          </button>
        )}
        {onOpenFrames && (
          <button
            className="floating-header-present floating-header-frames"
            onClick={() => onOpenFrames()}
            title={t('frames.open_tooltip')}
            aria-label={t('frames.title')}
          >
            <BoundingBox size={15} />
          </button>
        )}
        {onEnterPresentation && (
          <button
            className="floating-header-present"
            onClick={() => onEnterPresentation()}
            title={t('presentation.enter_tooltip')}
            aria-label={t('presentation.enter')}
          >
            <Easel size={15} />
          </button>
        )}
        <button
          className="floating-header-clear"
          onClick={() => onClear?.()}
          title={t('header.clear_canvas_tooltip')}
          aria-label={t('header.clear_canvas_aria')}
        >
          <XCircle size={15} />
        </button>
      </div>
    </div>
  );
}

export default FloatingHeader;
