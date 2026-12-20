import { useRef, useState } from 'react';
import { ArrowCounterclockwise } from 'react-bootstrap-icons';
import { useI18n } from '../i18n';
import { classifyUndoError } from '../utils/sessionActivity';

// Refusals that will not clear by retrying: a later change touched the same
// state, or the entry is gone or already undone.
const PERMANENT_REASONS = new Set(['conflict', 'unavailable']);

/**
 * "Undo" on an assistant reply that changed the view: undoes that reply's
 * session activity entries, newest first, through the session's existing
 * per-entry undo (`onUndo(activityId)`). Disabled, with the reason, once that
 * undo refuses for good.
 */
function ChatUndoLink({ activityIds, onUndo }) {
  const { t } = useI18n();
  const [status, setStatus] = useState('idle'); // idle | undoing | done | refused
  const [reason, setReason] = useState(null);
  const undoneIds = useRef(new Set());

  const handleClick = async () => {
    setStatus('undoing');
    setReason(null);
    try {
      for (const id of [...activityIds].reverse()) {
        if (undoneIds.current.has(id)) continue;
        if (!(await onUndo(id))) throw new Error('undo not applied');
        undoneIds.current.add(id);
      }
      setStatus('done');
    } catch (err) {
      const why = classifyUndoError(err);
      setReason(why);
      setStatus(PERMANENT_REASONS.has(why) ? 'refused' : 'idle');
    }
  };

  if (status === 'done') {
    return <span className="chat-undo-link chat-undo-link--done">{t('chat.undo_done')}</span>;
  }
  const reasonText = reason
    ? t(reason === 'unavailable' ? 'chat.undo_unavailable' : `history.session_undo_${reason}`)
    : null;
  return (
    <span className="chat-undo-link">
      <button
        type="button"
        onClick={handleClick}
        disabled={status !== 'idle'}
        title={reasonText || t('chat.undo_aria')}
        aria-label={t('chat.undo_aria')}
      >
        <ArrowCounterclockwise size={11} />
        {status === 'undoing' ? t('history.session_undoing') : t('chat.undo')}
      </button>
      {reasonText && <span className="chat-undo-link-reason">{reasonText}</span>}
    </span>
  );
}

export default ChatUndoLink;
