import { useCallback, useEffect, useRef, useState } from 'react';
import { X } from 'react-bootstrap-icons';
import { useI18n } from '../i18n';
import './FirstRunGuide.css';

export const FIRST_RUN_GUIDE_DISMISSED_KEY = 'first_run_guide_dismissed';

function readDismissed() {
  try {
    return window.localStorage.getItem(FIRST_RUN_GUIDE_DISMISSED_KEY) === 'true';
  } catch {
    return false;
  }
}

/**
 * Whether the first-run guide is on screen. It shows over an empty canvas
 * until dismissed once in this browser, and not to a `returning` visitor (who
 * gets the continue panel instead); reopen() shows it again on demand,
 * whatever the canvas holds. `enabled` is the installation's switch.
 */
export function useFirstRunGuide({ enabled, canvasEmpty, returning = false }) {
  const [dismissed, setDismissed] = useState(readDismissed);
  const [reopened, setReopened] = useState(false);

  const dismiss = useCallback(() => {
    setDismissed(true);
    setReopened(false);
    try {
      window.localStorage.setItem(FIRST_RUN_GUIDE_DISMISSED_KEY, 'true');
    } catch {
      // Not remembered then; it stays dismissed for this page.
    }
  }, []);

  const reopen = useCallback(() => setReopened(true), []);

  const visible = Boolean(enabled) && (reopened || (!dismissed && canvasEmpty && !returning));
  return { visible, reopened, dismiss, reopen };
}

/**
 * A short, non-modal orientation card over the canvas for a first-time user:
 * what the graph is, where to start, and what a session is.
 */
function FirstRunGuide({ onDismiss, assistantAvailable, focusOnOpen = false }) {
  const { t } = useI18n();
  const dismissRef = useRef(null);

  // Opened on request from the menu: take focus so keyboard users land in it.
  // Shown unasked on an empty canvas it must not steal focus from the page.
  useEffect(() => {
    if (focusOnOpen) dismissRef.current?.focus();
  }, [focusOnOpen]);

  return (
    <div className="first-run-guide" role="region" aria-labelledby="first-run-guide-title">
      <div className="first-run-guide-header">
        <h2 id="first-run-guide-title" className="first-run-guide-title">
          {t('first_run_guide.title')}
        </h2>
        <button
          type="button"
          className="first-run-guide-close"
          onClick={onDismiss}
          aria-label={t('first_run_guide.close')}
          title={t('first_run_guide.close')}
        >
          <X size={16} />
        </button>
      </div>
      <p>{t('first_run_guide.intro')}</p>
      <ul>
        <li>
          {assistantAvailable
            ? t('first_run_guide.start_assistant')
            : t('first_run_guide.start_search')}
        </li>
        <li>{t('first_run_guide.expand')}</li>
        <li>
          {t('first_run_guide.toolbar', {
            annotation: t('annotation_toolbox.toggle_expand'),
          })}
        </li>
        <li>{t('first_run_guide.session')}</li>
      </ul>
      <button
        ref={dismissRef}
        type="button"
        className="first-run-guide-dismiss"
        onClick={onDismiss}
      >
        {t('first_run_guide.dismiss')}
      </button>
    </div>
  );
}

export default FirstRunGuide;
