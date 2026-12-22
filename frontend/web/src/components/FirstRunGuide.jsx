import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useI18n } from '../i18n';
import { stepsForAssistant } from '../utils/guideTargets';
import GuideBox, { useGuidePlacement } from './GuideBox';

export const FIRST_RUN_GUIDE_DISMISSED_KEY = 'first_run_guide_dismissed';

function readDismissed() {
  try {
    return window.localStorage.getItem(FIRST_RUN_GUIDE_DISMISSED_KEY) === 'true';
  } catch {
    return false;
  }
}

/**
 * Whether the first-run guide is on screen. It starts over an empty canvas
 * until dismissed once in this browser, and not for a `returning` visitor (who
 * gets the continue panel instead). Nodes arriving before the visitor steps
 * on (a shared link or restored session loading) hide it; once engage() has
 * run it stays while the visitor adds nodes, so it can point at them. reopen()
 * shows it again on demand, whatever the canvas holds. `enabled` is the
 * installation's switch.
 */
export function useFirstRunGuide({ enabled, canvasEmpty, returning = false }) {
  const [dismissed, setDismissed] = useState(readDismissed);
  const [reopened, setReopened] = useState(false);
  const [engaged, setEngaged] = useState(false);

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
  const engage = useCallback(() => setEngaged(true), []);

  const firstRun = !dismissed && !returning && (canvasEmpty || engaged);
  const visible = Boolean(enabled) && (reopened || firstRun);
  return { visible, reopened, dismiss, reopen, engage };
}

// Targets use the configured-guide syntax; `type:*` is the first node on the
// canvas, and the centre while there is none.
const STEPS = [
  { key: 'welcome', target: 'center' },
  { key: 'assistant', target: 'chat' },
  { key: 'search', target: 'search' },
  { key: 'node', target: 'type:*' },
  { key: 'toolbar', target: 'toolbar' },
  { key: 'session', target: 'center' },
];

/**
 * The first-time guide: one thing at a time in the box configured guides use,
 * pointing at a real node once there is one. Non-modal, and always skippable.
 */
function FirstRunGuide({ onDismiss, onEngage, assistantAvailable, focusOnOpen = false }) {
  const { t } = useI18n();
  const boxRef = useRef(null);
  const steps = useMemo(() => stepsForAssistant(STEPS, assistantAvailable), [assistantAvailable]);
  const [index, setIndex] = useState(0);
  const step = steps[Math.min(index, steps.length - 1)];
  const isLast = index >= steps.length - 1;
  const { placement, ring } = useGuidePlacement(step.target, index);

  // Opened on request from the menu: take focus so keyboard users land in it.
  // Shown unasked on an empty canvas it must not steal focus from the page.
  useEffect(() => {
    if (focusOnOpen) boxRef.current?.focus();
  }, [focusOnOpen]);

  const next = useCallback(() => {
    if (isLast) {
      onDismiss();
      return;
    }
    onEngage?.();
    setIndex((i) => i + 1);
  }, [isLast, onDismiss, onEngage]);

  // Escape closes it from anywhere: shown unasked, the box does not hold focus.
  // An Escape another part of the page takes (a dialog, a list, a draft) is theirs.
  useEffect(() => {
    const onEscape = (e) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      const owner =
        e.target instanceof Element &&
        e.target.closest('[data-owns-escape], [role="dialog"], [aria-modal="true"]');
      if (owner && !boxRef.current?.contains(owner)) return;
      onDismiss();
    };
    document.addEventListener('keydown', onEscape);
    return () => document.removeEventListener('keydown', onEscape);
  }, [onDismiss]);

  const handleKeyDown = useCallback(
    (e) => {
      // On the box itself; a focused button handles its own Enter.
      if (e.key === 'Enter' && e.target === e.currentTarget) next();
    },
    [next]
  );

  return (
    <GuideBox
      ref={boxRef}
      role="region"
      layerBelow
      placement={placement}
      ring={ring}
      ariaLabel={t('first_run_guide.title')}
      title={t(`first_run_guide.steps.${step.key}.title`)}
      current={index + 1}
      total={steps.length}
      nextLabel={isLast ? t('guide.close') : t('guide.next')}
      onNext={next}
      exitLabel={t('guide.skip')}
      onExit={onDismiss}
      onKeyDown={handleKeyDown}
    >
      <p className="guide-text">
        {t(`first_run_guide.steps.${step.key}.text`, {
          annotation: t('annotation_toolbox.toggle_expand'),
        })}
      </p>
    </GuideBox>
  );
}

export default FirstRunGuide;
