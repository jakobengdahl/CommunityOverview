// covers: frontend/web/src/components/ChatPanel.jsx, frontend/web/src/components/PendingActionCard.jsx
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import ChatPanel from './ChatPanel';
import useGraphStore from '../store/graphStore';
import en from '../i18n/en.json';
import fixture from '../../../../docs/fixtures/chat_turn2_request.json';
import { conversationStates, loadChatHistory } from '../services/chatHistory';

// The real api.js and store: the signed conversation_state is kept and sent by
// api.sendChatMessage per conversation key, so only the wire shows it.

const welcome = { id: 'welcome', role: 'assistant', content: 'welcome' };

function streamed(response) {
  const bytes = new TextEncoder().encode(
    `data: ${JSON.stringify({ kind: 'chat_finished', response })}\n\n`
  );
  const read = vi
    .fn()
    .mockResolvedValueOnce({ value: bytes, done: false })
    .mockResolvedValue({ done: true });
  return {
    ok: true,
    body: { getReader: () => ({ read, cancel: vi.fn(), releaseLock: vi.fn() }) },
  };
}

const json = (response) => ({ ok: true, json: async () => response });
const sentBody = (call) => JSON.parse(global.fetch.mock.calls[call][1].body);

function resetStore(patch = {}) {
  useGraphStore.setState({
    chatMessages: [welcome],
    chatConversationId: crypto.randomUUID(),
    nodes: [],
    edges: [],
    selectedGraphNodes: [],
    activeExperts: [],
    federationDepth: 1,
    selectedModelProfileId: null,
    modelProfiles: [],
    chatPanelOpen: true,
    presentation: {},
    chatSessionId: null,
    ...patch,
  });
}

// What a reload of the tab leaves: a fresh store and api state bound to the
// session in the URL, over the same sessionStorage.
function reloadInto(sessionId) {
  conversationStates.clear();
  resetStore();
  useGraphStore.getState().bindChatSession(sessionId);
}

const chatInput = () => document.querySelector('.chat-input');

async function send(text) {
  fireEvent.change(chatInput(), { target: { value: text } });
  fireEvent.click(screen.getByRole('button', { name: 'Send' }));
}

describe('ChatPanel conversation state', () => {
  beforeEach(() => {
    global.fetch.mockReset();
    window.sessionStorage.clear();
  });

  it('shows suggestions in a new chat and hides the expert row when no experts exist', () => {
    resetStore({ availableExperts: [] });
    const { container } = render(<ChatPanel />);
    expect(container.querySelector('.expert-row')).toBeNull();
    const suggestions = container.querySelectorAll('.chat-suggestions button');
    expect(suggestions).toHaveLength(3);
    fireEvent.click(suggestions[0]);
    expect(chatInput().value).toBe(en.chat.suggestion_1);
    useGraphStore.setState({
      chatMessages: [welcome, { id: 'sent', role: 'user', content: 'hello' }],
    });
  });

  it('asks the browser to confirm a capture without writing a graph node', async () => {
    resetStore();
    const listener = vi.fn();
    window.addEventListener('request-save-view', listener);
    global.fetch.mockResolvedValueOnce(
      streamed({
        content: 'Requested',
        toolResult: { action: 'save_view', name: 'Overview' },
      })
    );
    render(<ChatPanel />);
    await send('save');
    await waitFor(() => expect(listener).toHaveBeenCalledOnce());
    expect(listener.mock.calls[0][0].detail).toEqual({ name: 'Overview' });
    expect(global.fetch).toHaveBeenCalledTimes(1);
    window.removeEventListener('request-save-view', listener);
  });

  it("offers undo of exactly the reply's session activity entries", async () => {
    resetStore();
    const onUndoActivity = vi.fn(async () => ({ revision: 2 }));
    global.fetch.mockResolvedValueOnce(
      streamed({
        content: 'Arranged',
        toolResult: { session_view_changed: true, session_activity_ids: ['entry-1'] },
      })
    );
    render(<ChatPanel onUndoActivity={onUndoActivity} />);
    await send('arrange');
    fireEvent.click(await screen.findByRole('button', { name: en.chat.undo_aria }));
    await waitFor(() => expect(onUndoActivity).toHaveBeenCalledWith('entry-1'));
  });

  it('sends turn 2 exactly as the checked-in fixture after a selection and a cancelled delete', async () => {
    const agency = { id: 'n1', type: 'Actor', name: 'Agency' };
    resetStore({ nodes: [agency], selectedGraphNodes: [agency] });
    global.fetch
      .mockResolvedValueOnce(
        streamed({
          content: fixture.messages[1].content,
          toolUsed: 'delete_nodes',
          toolResult: {
            requires_confirmation: true,
            nodes_to_delete: [agency],
            affected_edges: [],
            node_ids: ['n1'],
          },
          conversation_state: 'state-1',
        })
      )
      .mockResolvedValueOnce(streamed({ content: 'ok', conversation_state: 'state-2' }));
    render(<ChatPanel />);

    await send('Delete the agency');
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByTitle('Clear selection'));
    await send(fixture.messages[2].content);

    await waitFor(() => expect(global.fetch).toHaveBeenCalledTimes(2));
    const body = sentBody(1);
    expect(body.conversation_state).toBe('state-1');
    expect(body.conversation_id).toBe(useGraphStore.getState().chatConversationId);
    expect({
      ...body,
      conversation_id: fixture.conversation_id,
      conversation_state: fixture.conversation_state,
    }).toEqual(fixture);
  });

  it('keeps the signed reply in the replayed history when a tool side effect throws', async () => {
    resetStore({
      setNodeMarks: () => {
        throw new Error('boom');
      },
    });
    vi.spyOn(console, 'error').mockImplementation(() => {});
    global.fetch
      .mockResolvedValueOnce(
        streamed({
          content: 'marked',
          toolResult: { action: 'mark_nodes', marks: [] },
          conversation_state: 'state-1',
        })
      )
      .mockResolvedValueOnce(streamed({ content: 'ok', conversation_state: 'state-2' }));
    render(<ChatPanel />);

    await send('mark them');
    await waitFor(() => expect(chatInput()).not.toBeDisabled());
    await send('next');

    await waitFor(() => expect(global.fetch).toHaveBeenCalledTimes(2));
    expect(sentBody(1).messages).toEqual([
      { role: 'user', content: 'mark them' },
      { role: 'assistant', content: 'marked' },
      { role: 'user', content: 'next' },
    ]);
  });

  it('carries the key through every call site and starts a new conversation from the New conversation button', async () => {
    const form = { title: 'F', fields: [{ id: 'q', label: 'Q', type: 'text' }] };
    resetStore({
      chatMessages: [
        welcome,
        { id: 'u', role: 'user', content: 'hi' },
        {
          id: 'a',
          role: 'assistant',
          content: 'cards',
          proposal: { node: { name: 'N', type: 'Actor' }, similar_nodes: [] },
          deleteConfirmation: { nodes_to_delete: [], affected_edges: [], node_ids: [] },
          form,
        },
      ],
    });
    let n = 0;
    global.fetch.mockImplementation(async () => {
      n += 1;
      return streamed({ content: `reply ${n}`, conversation_state: `state-${n}` });
    });
    render(<ChatPanel />);

    const actions = [
      () => send('typed'),
      () => fireEvent.click(screen.getByRole('button', { name: 'Approve' })),
      () => fireEvent.click(screen.getByRole('button', { name: 'Reject' })),
      () => fireEvent.click(screen.getByRole('button', { name: 'Confirm deletion' })),
      () => fireEvent.click(screen.getByRole('button', { name: 'Submit' })),
    ];
    for (const [index, act] of actions.entries()) {
      await waitFor(() => expect(chatInput()).not.toBeDisabled());
      await act();
      await waitFor(() => expect(global.fetch).toHaveBeenCalledTimes(index + 1));
      // Each request replays the state the previous one returned for this key.
      expect(sentBody(index).conversation_state).toBe(index ? `state-${index}` : undefined);
    }

    await waitFor(() => expect(chatInput()).not.toBeDisabled());
    fireEvent.click(screen.getByRole('button', { name: en.chat.new_conversation }));
    await send('fresh');
    await waitFor(() => expect(global.fetch).toHaveBeenCalledTimes(6));
    expect(sentBody(5).conversation_state).toBeUndefined();
    expect(sentBody(5).messages).toEqual([{ role: 'user', content: 'fresh' }]);
  });

  it('shows a pending action exactly as recorded, confirms it only through the confirmation route under the conversation that recorded it, and applies its result', async () => {
    resetStore();
    const { chatConversationId } = useGraphStore.getState();
    const action = { token: 't-1', tool: 'add_nodes', arguments: { nodes: [{ name: 'X' }] } };
    global.fetch
      .mockResolvedValueOnce(
        streamed({
          content: 'needs confirmation',
          pending_actions: [action],
          untrusted_content_used: true,
        })
      )
      .mockResolvedValueOnce(
        // An explicit outcome over the raw tool result, not a chat response.
        json({
          outcome: 'ok',
          message: 'Added X',
          result: {
            success: true,
            message: 'Added X',
            added_node_ids: ['x1'],
            action: 'add_to_visualization',
            nodes: [{ id: 'x1', type: 'Actor', name: 'X' }],
            edges: [],
          },
        })
      );
    render(<ChatPanel />);
    await send('read the file');

    const run = await screen.findByRole('button', { name: 'Confirm and run' });
    expect(screen.getByText('add_nodes')).toBeInTheDocument();
    const shown = document.querySelector('.pending-action-arguments').textContent;
    expect(JSON.parse(shown)).toEqual(action.arguments);
    fireEvent.click(run);

    await waitFor(() => expect(global.fetch).toHaveBeenCalledTimes(2));
    const [url, options] = global.fetch.mock.calls[1];
    expect(url).toMatch(/\/ui\/chat\/confirm$/);
    expect(sentBody(0).conversation_id).toBe(chatConversationId);
    expect(JSON.parse(options.body)).toEqual({
      token: 't-1',
      conversation_id: chatConversationId,
    });
    const status = await screen.findByRole('status');
    expect(within(status).getByText('Added X')).toBeInTheDocument();
    await waitFor(() =>
      expect(useGraphStore.getState().nodes.map((node) => node.id)).toEqual(['x1'])
    );
    expect(screen.queryByRole('button', { name: 'Confirm and run' })).toBeNull();
  });

  it('shows a failed confirmed action as failed with its message and applies nothing', async () => {
    resetStore();
    const action = { token: 't-2', tool: 'add_nodes', arguments: { nodes: [{ name: 'Y' }] } };
    const reason = 'Error validating input: bad annotation';
    global.fetch
      .mockResolvedValueOnce(streamed({ content: 'needs confirmation', pending_actions: [action] }))
      .mockResolvedValueOnce(
        json({
          outcome: 'failed',
          message: reason,
          // A raw result that would apply nodes if the card ignored the outcome.
          result: { success: false, message: reason, nodes: [{ id: 'y1', name: 'Y' }] },
        })
      );
    render(<ChatPanel />);
    await send('read the file');
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm and run' }));

    const status = await screen.findByRole('status');
    expect(status.textContent).toBe(en.chat.pending_action_failed.replace('{message}', reason));
    expect(useGraphStore.getState().nodes).toEqual([]);
  });

  it('a dismissed pending action stays dismissed when the panel remounts and sends nothing', async () => {
    resetStore();
    const action = { token: 't-3', tool: 'delete_nodes', arguments: { node_ids: ['n1'] } };
    global.fetch.mockResolvedValueOnce(
      streamed({ content: 'needs confirmation', pending_actions: [action] })
    );
    const { unmount } = render(<ChatPanel />);
    await send('read the file');
    fireEvent.click(await screen.findByRole('button', { name: en.chat.pending_action_dismiss }));
    expect((await screen.findByRole('status')).textContent).toBe(en.chat.pending_action_dismissed);

    // The mobile sheet unmounts with the panel; the card remounts from the store.
    unmount();
    render(<ChatPanel />);
    expect((await screen.findByRole('status')).textContent).toBe(en.chat.pending_action_dismissed);
    expect(screen.queryByRole('button', { name: 'Confirm and run' })).toBeNull();
    expect(global.fetch).toHaveBeenCalledTimes(1);
  });

  it('a card remounted while its confirm is in flight offers neither Confirm nor Dismiss and then shows the real outcome', async () => {
    resetStore();
    const action = { token: 't-4', tool: 'add_nodes', arguments: { nodes: [{ name: 'Z' }] } };
    let answer;
    global.fetch
      .mockResolvedValueOnce(streamed({ content: 'needs confirmation', pending_actions: [action] }))
      .mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
    const { unmount } = render(<ChatPanel />);
    await send('read the file');
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm and run' }));
    await waitFor(() => expect(global.fetch).toHaveBeenCalledTimes(2));

    unmount();
    render(<ChatPanel />);
    expect((await screen.findByRole('status')).textContent).toBe(en.chat.pending_action_running);
    expect(screen.queryByRole('button', { name: 'Confirm and run' })).toBeNull();
    expect(screen.queryByRole('button', { name: en.chat.pending_action_dismiss })).toBeNull();

    answer(json({ outcome: 'ok', message: '', result: { success: true, nodes: [], edges: [] } }));
    await waitFor(() =>
      expect(screen.getByRole('status').textContent).toBe(en.chat.pending_action_done)
    );
    const [stored] = useGraphStore.getState().chatMessages.at(-1).pendingActions;
    expect(stored.settled.key).toBe('chat.pending_action_done');
    expect(global.fetch).toHaveBeenCalledTimes(2);
  });
  it('reports a browser capture request without claiming a save', async () => {
    resetStore();
    const action = { token: 'save-token', tool: 'save_view', arguments: {} };
    global.fetch
      .mockResolvedValueOnce(streamed({ content: 'confirm', pending_actions: [action] }))
      .mockResolvedValueOnce(
        json({ outcome: 'ok', message: 'Saved', result: { action: 'save_view', name: 'View' } })
      );
    render(<ChatPanel />);
    await send('save');
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm and run' }));
    await waitFor(() =>
      expect(screen.getByRole('status').textContent).toBe(en.chat.pending_action_capture_requested)
    );
    expect(useGraphStore.getState().chatMessages.at(-1).pendingActions[0].settled.key).toBe(
      'chat.pending_action_capture_requested'
    );
    expect(global.fetch).toHaveBeenCalledTimes(2);
  });

  it('a restored card offers Confirm only while its lifetime runs and the server holds it', async () => {
    reloadInto('s-exp');
    let clock = Date.now();
    vi.spyOn(Date, 'now').mockImplementation(() => clock);
    const card = (token, expiresIn) => ({
      token,
      tool: 'add_nodes',
      arguments: { nodes: [{ name: token }] },
      expires_in: expiresIn,
    });
    global.fetch.mockImplementation(async (url, init) => {
      if (url.endsWith('/chat/confirm/status')) {
        // The server restarted between turns: only t-held survived.
        return json({ held: JSON.parse(init.body).token === 't-held' });
      }
      // The tokens are issued at the start of a turn that runs 100 s.
      clock += 100_000;
      return streamed({
        content: 'Should I proceed?',
        pending_actions: [card('t-old', 600), card('t-gone', 3600), card('t-held', 3600)],
        conversation_state: 'state-1',
      });
    });
    const { unmount } = render(<ChatPanel />);
    await send('add them');
    expect(await screen.findAllByRole('button', { name: 'Confirm and run' })).toHaveLength(3);
    unmount();

    clock += 501_000;
    reloadInto('s-exp');
    render(<ChatPanel />);
    expect(screen.getByText('Should I proceed?')).toBeInTheDocument();
    // Until the server answers, no restored card can be confirmed.
    expect(screen.getAllByRole('button', { name: 'Confirm and run' })).toHaveLength(2);
    screen
      .getAllByRole('button', { name: 'Confirm and run' })
      .forEach((button) => expect(button).toBeDisabled());

    await waitFor(() =>
      expect(screen.getAllByRole('status').map((s) => s.textContent)).toEqual([
        en.chat.pending_action_expired,
        en.chat.pending_action_expired,
      ])
    );
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Confirm and run' })).toBeEnabled()
    );
    expect(sentBody(1).token).toBe('t-gone');
    expect(sentBody(2).token).toBe('t-held');
    expect(global.fetch).toHaveBeenCalledTimes(3);
    vi.restoreAllMocks();
  });

  it('a turn after a capped restore sends the full history its signed state covers', async () => {
    reloadInto('s-cap');
    const earlier = Array.from({ length: 60 }, (_, i) => ({
      id: `m${i}`,
      role: i % 2 ? 'assistant' : 'user',
      content: `message ${i}`,
    }));
    useGraphStore.setState({ chatMessages: [welcome, ...earlier] });
    conversationStates.set(useGraphStore.getState().chatConversationId, {
      state: 'state-60',
      id: 'srv-cap',
    });
    useGraphStore.getState().addChatMessage({ id: 'm60', role: 'user', content: 'message 60' });
    useGraphStore
      .getState()
      .addChatMessage({ id: 'm61', role: 'assistant', content: 'message 61' });

    reloadInto('s-cap');
    global.fetch.mockResolvedValueOnce(streamed({ content: 'ok' }));
    render(<ChatPanel />);
    expect(screen.queryByText('message 0')).toBeNull();
    await send('next');
    await screen.findByText('ok');
    const body = sentBody(0);
    expect(body.conversation_state).toBe('state-60');
    expect(body.messages.map((m) => m.content)).toEqual([
      ...Array.from({ length: 62 }, (_, i) => `message ${i}`),
      'next',
    ]);
  });

  it('New conversation forgets the stored thread so a reload starts empty', async () => {
    reloadInto('s-new');
    global.fetch.mockResolvedValueOnce(streamed({ content: 'hello', conversation_state: 's-1' }));
    render(<ChatPanel />);
    await send('hi');
    await screen.findByText('hello');
    expect(loadChatHistory('s-new').messages).toHaveLength(2);

    fireEvent.click(screen.getByRole('button', { name: en.chat.new_conversation }));
    expect(loadChatHistory('s-new')).toBeNull();
    reloadInto('s-new');
    expect(useGraphStore.getState().chatMessages).toEqual([welcome]);
  });
});
