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
 * The history to send: exactly what earlier requests sent and received, so the
 * server can verify the conversation's signed state (ADR 0010 §5). The welcome
 * text, system notes and display-only entries (error notices, "deletion
 * cancelled") were never sent, so they stay out.
 */
export const historyForLLM = (chatMessages) =>
  chatMessages
    .filter((m) => m.role !== 'system' && m.id !== 'welcome' && !m.displayOnly)
    .map((m) => ({ role: m.role, content: m.llmContent ?? m.content }));

// Each thread is capped but their total is not, so a full store gives way to
// the active thread: other sessions' threads are dropped and the write retried.
function storeEvictingOthers(key, raw) {
  const store = window.sessionStorage;
  try {
    store.setItem(key, raw);
  } catch {
    for (let i = store.length - 1; i >= 0; i -= 1) {
      const other = store.key(i);
      if (other?.startsWith(KEY_PREFIX) && other !== key) store.removeItem(other);
    }
    store.setItem(key, raw);
  }
}

/**
 * Store the thread's last messages (welcome excluded) with the conversation
 * key and its signed server state. Messages past the caps are kept only as
 * historyOnly entries, not shown, so the restored thread still sends the
 * history the state's hash covers. When that history alone exceeds the size
 * cap the state cannot verify anyway, and the oldest messages are dropped.
 */
export function saveChatHistory(sessionId, { messages, conversationId }) {
  if (!sessionId) return;
  try {
    const conversation = conversationStates.get(conversationId) ?? null;
    const first = Math.max(0, messages.length - MAX_STORED_MESSAGES);
    const fitting = (keep) => {
      for (let split = first; split < messages.length; split += 1) {
        const raw = JSON.stringify({ messages: keep(split), conversationId, conversation });
        if (raw.length <= MAX_STORED_CHARS) return raw;
      }
      return null;
    };
    const raw =
      fitting((split) => [
        ...historyForLLM(messages.slice(0, split)).map((m) => ({ ...m, historyOnly: true })),
        ...messages.slice(split),
      ]) ?? fitting((split) => messages.slice(split));
    if (raw) {
      storeEvictingOthers(keyFor(sessionId), raw);
    } else {
      window.sessionStorage.removeItem(keyFor(sessionId));
    }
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
