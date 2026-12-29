import { BroadcastPin, ChevronLeft, ChevronRight } from 'react-bootstrap-icons';
import { useI18n } from '../i18n';

/**
 * Back, the current frame's place and name, forward, and "bring everyone
 * along", for the presentation control row (FullscreenExitButton's children).
 */
function PresentationFrameControls({ presentation }) {
  const { t } = useI18n();
  const { index, count, frame, previous, next, bringAlong, toggleBringAlong } = presentation;
  const position = t('frames.position', { current: index + 1, total: count });
  return (
    <>
      <button
        type="button"
        onClick={previous}
        disabled={index <= 0}
        aria-label={t('frames.previous')}
        title={t('frames.previous')}
      >
        <ChevronLeft size={16} aria-hidden="true" />
      </button>
      <span className="presentation-frame-name" aria-live="polite">
        {position}
        {frame?.name ? ` · ${frame.name}` : ''}
      </span>
      <button
        type="button"
        onClick={next}
        disabled={index >= count - 1}
        aria-label={t('frames.next')}
        title={t('frames.next')}
      >
        <ChevronRight size={16} aria-hidden="true" />
      </button>
      <button
        type="button"
        onClick={toggleBringAlong}
        aria-pressed={bringAlong}
        aria-label={t('frames.bring_along')}
        title={t('frames.bring_along_tooltip')}
      >
        <BroadcastPin size={15} aria-hidden="true" />
      </button>
    </>
  );
}

export default PresentationFrameControls;
