/**
 * The assistant thread of a visualization session, kept in sessionStorage so a
 * reload of the same tab restores it. sessionStorage, not localStorage: the
 * thread must not outlive the tab or reach another user of a shared browser.
 * Every access is best-effort: a full, disabled or corrupt store only means
 * the thread is not restored.
 */

const KEY_PREFIX = 'co.chatHistory.';
export const MAX_STORED_MESSAGES = 50;
// Characters of serialized JSON, roughly 200 KB.
export const MAX_STORED_CHARS = 200 * 1024;

const keyFor = (sessionId) => KEY_PREFIX + sessionId;

// Latest signed conversation_state and server conversation_id per conversation
// key. The server treats a continued conversation without a valid clean state
// as tainted, and serves only ids it minted (ADR 0010 §5). api.js reads and
// writes it per request; it lives here so a restored thread brings its state.
export const conversationStates = new Map();

/**
 * Store the thread's last messages (welcome excluded) with the conversation
 * key and its signed server state, dropping the oldest past the caps.
 */
export function saveChatHistory(sessionId, { messages, conversationId }) {
  if (!sessionId) return;
  try {
    const conversation = conversationStates.get(conversationId) ?? null;
    let kept = messages.slice(-MAX_STORED_MESSAGES);
    let raw = '';
    while (kept.length) {
      raw = JSON.stringify({ messages: kept, conversationId, conversation });
      if (raw.length <= MAX_STORED_CHARS) break;
      kept = kept.slice(1);
    }
    if (!kept.length) {
      window.sessionStorage.removeItem(keyFor(sessionId));
      return;
    }
    window.sessionStorage.setItem(keyFor(sessionId), raw);
  } catch {
    // Storage unavailable or full: the thread is just not restorable. An older
    // saved copy must not come back on a reload as if it were current.
    clearChatHistory(sessionId);
  }
}

// A restored card cannot be confirmed once its token expired, and one whose
// confirm was in flight at the reload has an outcome this tab never saw. Any
// other is marked restored: PendingActionCard asks the server before Confirm.
function restorePendingAction(action, now) {
  if (action.settled?.key === 'chat.pending_action_running') {
    return { ...action, settled: { key: 'chat.pending_action_outcome_unknown' } };
  }
  if (action.settled) return action;
  if (Number.isFinite(action.expiresAt) && action.expiresAt <= now) {
    return { ...action, settled: { key: 'chat.pending_action_expired' } };
  }
  return { ...action, restored: true };
}

/**
 * The stored thread for a session, or null when there is none or it is
 * unreadable. Re-adopts its signed server state for the next request.
 */
export function loadChatHistory(sessionId) {
  if (!sessionId) return null;
  try {
    const raw = window.sessionStorage.getItem(keyFor(sessionId));
    if (!raw) return null;
    const stored = JSON.parse(raw);
    if (!Array.isArray(stored?.messages) || !stored.messages.length) return null;
    if (typeof stored.conversationId !== 'string' || !stored.conversationId) return null;
    const { conversation } = stored;
    if (typeof conversation?.state === 'string' && typeof conversation.id === 'string') {
      conversationStates.set(stored.conversationId, {
        state: conversation.state,
        id: conversation.id,
      });
    }
    const now = Date.now();
    return {
      conversationId: stored.conversationId,
      messages: stored.messages.map((message) =>
        Array.isArray(message?.pendingActions)
          ? {
              ...message,
              pendingActions: message.pendingActions.map((a) => restorePendingAction(a, now)),
            }
          : message
      ),
    };
  } catch {
    return null;
  }
}

export function clearChatHistory(sessionId) {
  if (!sessionId) return;
  try {
    window.sessionStorage.removeItem(keyFor(sessionId));
  } catch {
    // Nothing to clear when storage is unavailable.
  }
}
