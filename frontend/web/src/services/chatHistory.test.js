// covers: frontend/web/src/services/chatHistory.js
import { describe, it, expect, beforeEach, vi } from 'vitest';

// A reload is a fresh module graph over the same tab's sessionStorage.
async function reload() {
  vi.resetModules();
  const { default: store } = await import('../store/graphStore');
  const api = await import('./api');
  const history = await import('./chatHistory');
  return { store, api, history };
}

const user = (id, content) => ({ id, role: 'user', content });
const assistant = (id, content) => ({ id, role: 'assistant', content });

describe('chat history kept per session in sessionStorage', () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    window.localStorage.clear();
    global.fetch.mockReset();
  });

  it('restores the thread and its signed server state for the session after a reload', async () => {
    const before = await reload();
    before.store.getState().bindChatSession('s1');
    const { chatConversationId } = before.store.getState();
    before.store.getState().addChatMessage(user('u1', 'Delete the agency?'));
    // api.sendChatMessage keeps the state before the reply is added.
    before.history.conversationStates.set(chatConversationId, { state: 'state-1', id: 'srv-1' });
    before.store.getState().addChatMessage(assistant('a1', 'Should I proceed?'));
    expect(window.localStorage.length).toBe(0);

    const { store, api } = await reload();
    store.getState().bindChatSession('s1');
    expect(store.getState().chatConversationId).toBe(chatConversationId);
    expect(store.getState().chatMessages.slice(1)).toEqual([
      user('u1', 'Delete the agency?'),
      assistant('a1', 'Should I proceed?'),
    ]);

    global.fetch.mockResolvedValueOnce({ ok: true, json: async () => ({ content: 'done' }) });
    await api.sendChatMessage([], null, { conversationId: chatConversationId });
    const body = JSON.parse(global.fetch.mock.calls[0][1].body);
    expect(body).toMatchObject({ conversation_state: 'state-1', conversation_id: 'srv-1' });
  });

  it('keeps each session to its own thread', async () => {
    const before = await reload();
    before.store.getState().bindChatSession('s1');
    before.store.getState().addChatMessage(user('u1', 'in s1'));
    before.store.getState().resetSessionScopedState((k) => k, 'en', 's2');
    expect(before.store.getState().chatMessages.slice(1)).toEqual([]);
    before.store.getState().addChatMessage(user('u2', 'in s2'));
    // Back in s1 within the tab, then a reload of a tab on s2.
    before.store.getState().resetSessionScopedState((k) => k, 'en', 's1');
    expect(before.store.getState().chatMessages.slice(1)).toEqual([user('u1', 'in s1')]);

    const { store } = await reload();
    store.getState().bindChatSession('s2');
    expect(store.getState().chatMessages.slice(1)).toEqual([user('u2', 'in s2')]);
  });

  it('shows at most the last messages within the size cap yet sends the history the state signs', async () => {
    const { store, history } = await reload();
    store.getState().bindChatSession('s1');
    const restored = () => history.loadChatHistory('s1').messages;
    const shown = () => restored().filter((m) => !m.historyOnly);
    const many = Array.from({ length: history.MAX_STORED_MESSAGES + 5 }, (_, i) =>
      i % 2 ? assistant(`m${i}`, `reply ${i}`) : user(`m${i}`, `message ${i}`)
    );
    many.push({ ...user('d', 'display only'), displayOnly: true });
    store.setState({ chatMessages: [store.getState().chatMessages[0], ...many] });
    expect(shown()).toEqual(many.slice(-history.MAX_STORED_MESSAGES));
    expect(history.historyForLLM(restored())).toEqual(history.historyForLLM(many));

    // Display-heavy replies: only the text the server saw is kept for the hidden part.
    const big = 'x'.repeat(history.MAX_STORED_CHARS / 3);
    const heavy = [0, 1, 2, 3].map((i) => ({ ...assistant(`h${i}`, `r${i}`), toolResult: big }));
    store.setState({ chatMessages: [store.getState().chatMessages[0], ...heavy] });
    expect(shown()).toEqual(heavy.slice(2));
    expect(history.historyForLLM(restored())).toEqual(history.historyForLLM(heavy));

    // Past the cap even as bare history, the oldest is dropped.
    const large = [0, 1, 2, 3].map((i) => user(`b${i}`, big));
    store.setState({ chatMessages: [store.getState().chatMessages[0], ...large] });
    expect(restored()).toEqual(large.slice(2));
    expect(window.sessionStorage.getItem('co.chatHistory.s1').length).toBeLessThanOrEqual(
      history.MAX_STORED_CHARS
    );
  });

  it('a save the full store refuses leaves no older copy to restore', async () => {
    const { store, history } = await reload();
    store.getState().bindChatSession('s1');
    store.getState().addChatMessage(user('u1', 'saved'));
    const spy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError');
    });
    store.getState().addChatMessage(user('u2', 'not saved'));
    spy.mockRestore();
    expect(history.loadChatHistory('s1')).toBeNull();
  });

  it("a full store drops other sessions' threads before the active one", async () => {
    const { store, history } = await reload();
    window.sessionStorage.setItem('co.chatHistory.old', '{}');
    window.sessionStorage.setItem('unrelated', 'kept');
    store.getState().bindChatSession('s1');
    const setItem = Storage.prototype.setItem;
    const spy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (key, value) {
      if (this.getItem('co.chatHistory.old') !== null) {
        throw new DOMException('full', 'QuotaExceededError');
      }
      return setItem.call(this, key, value);
    });
    store.getState().addChatMessage(user('u1', 'current'));
    spy.mockRestore();
    expect(history.loadChatHistory('s1').messages).toEqual([user('u1', 'current')]);
    expect(window.sessionStorage.getItem('co.chatHistory.old')).toBeNull();
    expect(window.sessionStorage.getItem('unrelated')).toBe('kept');
  });

  it('a throwing sessionStorage neither breaks the chat nor restores anything', async () => {
    const { store, history } = await reload();
    const fail = () => {
      throw new Error('denied');
    };
    const spies = ['getItem', 'setItem', 'removeItem'].map((m) =>
      vi.spyOn(Storage.prototype, m).mockImplementation(fail)
    );
    store.getState().bindChatSession('s1');
    store.getState().addChatMessage(user('u1', 'hi'));
    store.getState().clearChatMessages((k) => k, 'en');
    expect(history.loadChatHistory('s1')).toBeNull();
    spies.forEach((spy) => spy.mockRestore());
  });
});
