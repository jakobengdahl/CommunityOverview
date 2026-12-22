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
 * gets the continue panel instead); once started it stays while the visitor
 * adds nodes, so it can point at them. reopen() shows it again on demand,
 * whatever the canvas holds. `enabled` is the installation's switch.
 */
export function useFirstRunGuide({ enabled, canvasEmpty, returning = false }) {
  const [dismissed, setDismissed] = useState(readDismissed);
  const [reopened, setReopened] = useState(false);
  const [started, setStarted] = useState(false);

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

  const firstRun = !dismissed && !returning && (canvasEmpty || started);
  if (Boolean(enabled) && firstRun && !started) setStarted(true);

  const visible = Boolean(enabled) && (reopened || firstRun);
  return { visible, reopened, dismiss, reopen };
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
function FirstRunGuide({ onDismiss, assistantAvailable, focusOnOpen = false }) {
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
    if (isLast) onDismiss();
    else setIndex((i) => i + 1);
  }, [isLast, onDismiss]);

  const handleKeyDown = useCallback(
    (e) => {
      if (e.key === 'Escape') onDismiss();
      // On the box itself; a focused button handles its own Enter.
      else if (e.key === 'Enter' && e.target === e.currentTarget) next();
    },
    [onDismiss, next]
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
