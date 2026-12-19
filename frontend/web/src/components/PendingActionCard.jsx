import { useEffect, useState } from 'react';
import { useI18n } from '../i18n';
import * as api from '../services/api';
import MarkdownMessage from './MarkdownMessage';
import './PendingActionCard.css';

/**
 * A call the server held for confirmation: a write after file content entered
 * the conversation (ADR 0010 §5), or a clear or replace of a view with content. Shows the tool and arguments exactly as the server recorded
 * them; only this button runs it, through the confirmation route. The route
 * answers with an explicit outcome (no assistant turn): a failure shows its
 * message; a successful run shows its message and hands the raw tool result to
 * onConfirmed, so the caller applies its side effects (e.g. confirmed nodes
 * join the view). conversationId is the key of the conversation whose turn
 * recorded the action; the server refuses a confirmation from any other.
 * Dismissing sends nothing; the token expires. The outcome (dismissed, done,
 * failed) goes to onSettled so the owner stores it as action.settled: a card
 * remounted from the stored message (e.g. a reopened mobile sheet) then shows
 * that outcome instead of offering Confirm again. A confirm in flight is stored
 * as a running outcome, so a card remounted before it answers offers neither
 * Confirm (a second run) nor Dismiss (overwriting the real outcome); the stored
 * outcome, when the owner keeps one, wins over this instance's own. A card
 * restored from a reloaded tab's thread arrives already settled as expired when
 * its token's lifetime ran out (services/chatHistory); otherwise it offers
 * Confirm only once the server says it still holds the token, and shows as
 * expired when it does not (a restart or an early drop).
 */
function PendingActionCard({ action, conversationId, disabled = false, onConfirmed, onSettled }) {
  const { t } = useI18n();
  const [localSettled, setSettled] = useState(null);
  const [busy, setBusy] = useState(false);
  const settled = action.settled ?? localSettled;
  const [held, setHeld] = useState(!action.restored);
  // The server also holds a clear or replace of a view with content.
  const isViewReplace = action.reason === 'view_replace';

  const settle = (key, params, reply = null) => {
    const outcome = { key, params, reply };
    setSettled(outcome);
    onSettled?.(outcome);
  };

  const checkHeld = action.restored && !settled && !held;
  useEffect(() => {
    if (!checkHeld) return undefined;
    let current = true;
    api
      .pendingActionHeld(action.token, conversationId)
      .catch(() => false)
      .then((isHeld) => {
        if (!current) return;
        if (isHeld) setHeld(true);
        else settle('chat.pending_action_expired');
      });
    return () => {
      current = false;
    };
    // settle only reports the outcome; the check runs once per token.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [checkHeld, action.token, conversationId]);

  const confirm = async () => {
    setBusy(true);
    onSettled?.({ key: 'chat.pending_action_running' });
    try {
      const response = await api.confirmChatAction(action.token, conversationId);
      // A card restored after a reload whose token the server no longer holds
      // (expired, or the server restarted) expired; it was not mistyped.
      if (response?.error_code === 'confirmation_unknown')
        settle(action.restored ? 'chat.pending_action_expired' : 'chat.pending_action_unknown');
      else if (response?.error_code === 'access_denied') settle('chat.pending_action_denied');
      // Anything but an explicit ok is a failure.
      else if (response?.outcome !== 'ok')
        settle(
          response?.message ? 'chat.pending_action_failed' : 'chat.pending_action_failed_no_reason',
          response?.message ? { message: response.message } : undefined
        );
      else {
        // A save signal opens the browser dialog; it does not complete a save.
        if (['save_view', 'save_visualization'].includes(response.result?.action)) {
          await onConfirmed?.(response.result);
        } else {
          try {
            await onConfirmed?.(response.result);
          } catch (err) {
            console.error('[PendingActionCard] Failed to apply the confirmed result:', err);
          }
        }
        if (['save_view', 'save_visualization'].includes(response.result?.action)) {
          settle('chat.pending_action_capture_requested');
        } else {
          settle('chat.pending_action_done', undefined, response.message || null);
        }
      }
    } catch (err) {
      settle('chat.pending_action_failed', { message: err.message });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="pending-action-card">
      <h4>{t(isViewReplace ? 'chat.pending_action_view_title' : 'chat.pending_action_title')}</h4>
      <p className="pending-action-notice">
        {t(isViewReplace ? 'chat.pending_action_view_notice' : 'chat.pending_action_notice')}
      </p>
      <p>
        <strong>{t('chat.pending_action_tool')}</strong> <code>{action.tool}</code>
      </p>
      <pre className="pending-action-arguments">{JSON.stringify(action.arguments, null, 2)}</pre>
      {settled ? (
        <div className="pending-action-status" role="status">
          <p>{t(settled.key, settled.params)}</p>
          {settled.reply && <MarkdownMessage>{settled.reply}</MarkdownMessage>}
        </div>
      ) : (
        <div className="pending-action-buttons">
          <button type="button" onClick={confirm} disabled={disabled || busy || !held}>
            {t('chat.pending_action_confirm')}
          </button>
          <button
            type="button"
            onClick={() => settle('chat.pending_action_dismissed')}
            disabled={busy}
          >
            {t('chat.pending_action_dismiss')}
          </button>
        </div>
      )}
    </div>
  );
}

export default PendingActionCard;
