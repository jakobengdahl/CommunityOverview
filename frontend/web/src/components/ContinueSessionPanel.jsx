import { useCallback, useEffect, useMemo, useState } from 'react';
import { useI18n } from '../i18n';
import './FirstRunGuide.css';
import './ContinueSessionPanel.css';

export const CONTINUE_PANEL_MAX_SESSIONS = 5;

/**
 * Whether the "Continue where you left off" panel is on screen. It offers
 * this browser's recent sessions (those with content) when the app opened
 * without a link, until the user picks one, starts new, or fills the canvas.
 * `returning` is fixed at page load: a browser with recent sessions then is a
 * returning visitor, who gets this panel instead of the first-run guide.
 */
export function useContinueSessionPanel({ enabled, sessions, currentSessionId, canvasEmpty }) {
  const [returning] = useState(() => sessions.length > 0);
  const [dismissed, setDismissed] = useState(false);

  useEffect(() => {
    if (!canvasEmpty) setDismissed(true);
  }, [canvasEmpty]);

  const recent = useMemo(
    () => sessions.filter((s) => s.id !== currentSessionId).slice(0, CONTINUE_PANEL_MAX_SESSIONS),
    [sessions, currentSessionId]
  );
  const dismiss = useCallback(() => setDismissed(true), []);

  const visible = Boolean(enabled) && !dismissed && canvasEmpty && recent.length > 0;
  return { visible, returning, sessions: recent, dismiss };
}

/**
 * A small non-modal card over the empty canvas listing recent sessions to
 * reopen. Nothing opens by itself; "Start new" keeps the fresh session.
 */
function ContinueSessionPanel({ sessions, onOpenSession, onStartNew }) {
  const { t, language } = useI18n();
  const formatter = useMemo(
    () => new Intl.DateTimeFormat(language, { dateStyle: 'medium', timeStyle: 'short' }),
    [language]
  );

  return (
    <div
      className="first-run-guide continue-session-panel"
      role="region"
      aria-labelledby="continue-session-panel-title"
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
      <button type="button" className="first-run-guide-dismiss" onClick={onStartNew}>
        {t('continue_panel.start_new')}
      </button>
    </div>
  );
}

export default ContinueSessionPanel;
