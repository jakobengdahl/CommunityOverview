import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useI18n } from '../i18n';
import * as api from '../services/api';
import { useStagedCounts } from '../hooks/useStagedCounts';
import { focusCommandBox } from '../utils/focusCommandBox';
import StagedCountBadge from './StagedCountBadge';
import './FirstRunGuide.css';
import './ContinueSessionPanel.css';

export const CONTINUE_PANEL_MAX_SESSIONS = 5;

const hasContent = (payload) =>
  Boolean(payload?.state?.node_refs?.length || payload?.state?.annotations?.length);

/**
 * Whether the "Continue where you left off" panel is on screen. It offers
 * this browser's recent sessions when the app opened without a link, until
 * the user picks one, starts new, or fills the canvas. Only entries the server
 * shows hold content are offered, so sessions emptied or gone since are not,
 * and each is listed once (by id, and by name when named).
 * `returning` is fixed at page load: a browser with recent sessions then is a
 * returning visitor, who gets this panel instead of the first-run guide.
 */
export function useContinueSessionPanel({ enabled, sessions, currentSessionId, canvasEmpty }) {
  const [returning] = useState(() => sessions.length > 0);
  const [dismissed, setDismissed] = useState(false);
  const [contentById, setContentById] = useState({});
  const requested = useRef(new Set());

  useEffect(() => {
    if (!canvasEmpty) setDismissed(true);
  }, [canvasEmpty]);

  // Newest first: the confirmed entries, and the unchecked ones that could
  // still be among the first CONTINUE_PANEL_MAX_SESSIONS. A name is taken by
  // the newest entry with content, or one still being checked; an empty one
  // leaves it to an older entry of the same name.
  const { recent, unchecked } = useMemo(() => {
    const found = [];
    const pending = [];
    const seen = new Set();
    for (const s of sessions) {
      if (found.length + pending.length >= CONTINUE_PANEL_MAX_SESSIONS) break;
      if (s.id === currentSessionId || seen.has(`id:${s.id}`)) continue;
      seen.add(`id:${s.id}`);
      const nameKey = s.name?.trim() ? `name:${s.name.trim().toLocaleLowerCase()}` : null;
      if (nameKey && seen.has(nameKey)) continue;
      if (contentById[s.id] === false) continue;
      if (contentById[s.id] === undefined) pending.push(s.id);
      else found.push(s);
      if (nameKey) seen.add(nameKey);
    }
    return { recent: found, unchecked: pending };
  }, [sessions, currentSessionId, contentById]);

  const checking = Boolean(enabled) && !dismissed && canvasEmpty;
  const uncheckedKey = unchecked.join(',');
  useEffect(() => {
    if (!checking) return;
    uncheckedKey
      .split(',')
      .filter((id) => id && !requested.current.has(id))
      .forEach((id) => {
        requested.current.add(id);
        api.getSession(id).then(
          (payload) => setContentById((prev) => ({ ...prev, [id]: hasContent(payload) })),
          () => setContentById((prev) => ({ ...prev, [id]: false }))
        );
      });
  }, [checking, uncheckedKey]);

  const dismiss = useCallback(() => setDismissed(true), []);

  const visible = checking && unchecked.length === 0 && recent.length > 0;
  return { visible, returning, sessions: recent, dismiss };
}

/**
 * A small non-modal card over the empty canvas listing recent sessions to
 * reopen. Nothing opens by itself; "Start new" or Escape keeps the fresh
 * session. It takes focus when nothing is being typed, arrow keys move between
 * its buttons, and closing it hands focus to the command box.
 */
function ContinueSessionPanel({ sessions, onOpenSession, onStartNew }) {
  const { t, language } = useI18n();
  const panelRef = useRef(null);
  const sessionIds = useMemo(() => sessions.map((s) => s.id), [sessions]);
  const stagedCounts = useStagedCounts(sessionIds, true);
  const formatter = useMemo(
    () => new Intl.DateTimeFormat(language, { dateStyle: 'medium', timeStyle: 'short' }),
    [language]
  );

  useEffect(() => {
    const current = document.activeElement;
    const idle =
      !current ||
      current === document.body ||
      (current.matches('[data-command-box]') && !current.value);
    if (idle) panelRef.current?.querySelector('button')?.focus();
  }, []);

  const startNew = useCallback(() => {
    const hadFocus = panelRef.current?.contains(document.activeElement);
    onStartNew();
    if (hadFocus) focusCommandBox();
  }, [onStartNew]);

  useEffect(() => {
    const handleKeyDown = (e) => {
      if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing) return;
      // A dialog above the panel takes its own Escape.
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return;
      startNew();
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [startNew]);

  const handleKeyDown = (e) => {
    const buttons = [...panelRef.current.querySelectorAll('button')];
    const index = buttons.indexOf(document.activeElement);
    const next = {
      ArrowDown: Math.min(buttons.length - 1, index + 1),
      ArrowUp: Math.max(0, index - 1),
      Home: 0,
      End: buttons.length - 1,
    }[e.key];
    if (next === undefined) return;
    e.preventDefault();
    buttons[next].focus();
  };

  return (
    <div
      ref={panelRef}
      className="first-run-guide continue-session-panel"
      role="region"
      aria-labelledby="continue-session-panel-title"
      onKeyDown={handleKeyDown}
    >
      <h2 id="continue-session-panel-title" className="first-run-guide-title">
        {t('continue_panel.title')}
      </h2>
      <ul className="continue-session-list">
        {sessions.map((session) => (
          <li key={session.id}>
            <button
              type="button"
              className="continue-session-item"
              onClick={() => onOpenSession(session.id)}
              title={session.name ? `${session.name} (${session.id})` : session.id}
            >
              <span className="continue-session-name">{session.name || session.id}</span>
              <StagedCountBadge count={stagedCounts[session.id]} />
              {session.updatedAt > 0 && (
                <time
                  className="continue-session-time"
                  dateTime={new Date(session.updatedAt).toISOString()}
                >
                  {t('continue_panel.last_opened', {
                    time: formatter.format(new Date(session.updatedAt)),
                  })}
                </time>
              )}
            </button>
          </li>
        ))}
      </ul>
      <button type="button" className="first-run-guide-dismiss" onClick={startNew}>
        {t('continue_panel.start_new')}
      </button>
    </div>
  );
}

export default ContinueSessionPanel;
