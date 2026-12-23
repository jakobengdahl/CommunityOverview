import { useEffect, useState } from 'react';
import { ChevronDown, ChevronUp, Eye, PlusSquareDotted, Trash } from 'react-bootstrap-icons';
import { useI18n } from '../i18n';
import SidePanel from './SidePanel';
import './FramesPanel.css';

function FrameNameInput({ frame, onRename }) {
  const { t } = useI18n();
  const [draft, setDraft] = useState(frame.name);
  // Another participant's rename replaces a draft that was not being edited.
  const [shown, setShown] = useState(frame.name);
  if (shown !== frame.name) {
    setShown(frame.name);
    setDraft(frame.name);
  }
  const commit = () => {
    const name = draft.trim();
    if (name && name !== frame.name) onRename(frame.id, name);
    else setDraft(frame.name);
  };
  return (
    <input
      className="frames-panel-name"
      value={draft}
      maxLength={200}
      aria-label={t('frames.name')}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === 'Enter') e.currentTarget.blur();
      }}
    />
  );
}

/**
 * The session's frames, in presentation order: draw a new one, rename,
 * reorder, delete, or show one. Esc ends drawing first, then closes.
 */
function FramesPanel({
  frames,
  drawing,
  onToggleDrawing,
  onRename,
  onMove,
  onDelete,
  onShow,
  onClose,
}) {
  const { t } = useI18n();

  useEffect(() => {
    const onKeyDown = (e) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      if (drawing) onToggleDrawing(false);
      else onClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [drawing, onToggleDrawing, onClose]);

  return (
    <SidePanel className="frames-panel" labelledBy="frames-panel-title">
      <header className="frames-panel-header">
        <h2 id="frames-panel-title">{t('frames.title')}</h2>
        <button className="close-button" onClick={onClose} aria-label={t('common.close')}>
          &times;
        </button>
      </header>
      <p className="frames-panel-hint">{drawing ? t('frames.draw_hint') : t('frames.intro')}</p>
      <button
        type="button"
        className="frames-panel-draw"
        aria-pressed={drawing}
        onClick={() => onToggleDrawing(!drawing)}
      >
        <PlusSquareDotted size={15} aria-hidden="true" />
        {drawing ? t('frames.cancel_draw') : t('frames.draw')}
      </button>
      {frames.length === 0 ? (
        <p className="frames-panel-empty">{t('frames.empty')}</p>
      ) : (
        <ol className="frames-panel-list">
          {frames.map((frame, i) => (
            <li key={frame.id}>
              <span className="frames-panel-number">{i + 1}</span>
              <FrameNameInput frame={frame} onRename={onRename} />
              <button
                type="button"
                onClick={() => onShow(frame)}
                aria-label={t('frames.show')}
                title={t('frames.show')}
              >
                <Eye size={14} aria-hidden="true" />
              </button>
              <button
                type="button"
                onClick={() => onMove(frame.id, -1)}
                disabled={i === 0}
                aria-label={t('frames.move_up')}
                title={t('frames.move_up')}
              >
                <ChevronUp size={14} aria-hidden="true" />
              </button>
              <button
                type="button"
                onClick={() => onMove(frame.id, 1)}
                disabled={i === frames.length - 1}
                aria-label={t('frames.move_down')}
                title={t('frames.move_down')}
              >
                <ChevronDown size={14} aria-hidden="true" />
              </button>
              <button
                type="button"
                onClick={() => onDelete(frame.id)}
                aria-label={t('frames.delete')}
                title={t('frames.delete')}
              >
                <Trash size={14} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ol>
      )}
    </SidePanel>
  );
}

export default FramesPanel;
