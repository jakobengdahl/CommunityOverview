// covers: frontend/web/src/components/ChatPanel.jsx
/**
 * @vitest-environment jsdom
 */
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, act, cleanup } from '@testing-library/react';
import ChatPanel from './ChatPanel';
import useGraphStore from '../store/graphStore';
import * as api from '../services/api';
import { setCardPlacerRef } from '../utils/cardPlacement';

vi.mock('../i18n', () => ({
  useI18n: () => ({ t: (key) => key, language: 'en' }),
}));

vi.mock('@community-graph/ui-graph-canvas', () => ({
  positionNewNodes: (nodes) => nodes,
}));

vi.mock('./ExpertAgentSelector', () => ({ default: () => <div data-testid="expert-selector" /> }));
vi.mock('./CollectionForm', () => ({ default: () => <div data-testid="collection-form" /> }));

vi.mock('../services/api', () => ({
  sendChatMessage: vi.fn(),
  uploadFile: vi.fn(),
  addNodes: vi.fn(),
}));

// Uses the REAL store so addChatMessage, resetSessionScopedState and the
// assistant epoch all behave as in production — the epoch guard can only be
// exercised against the real reset action.
function resetStore() {
  useGraphStore.setState({
    presentation: {},
    nodes: [],
    edges: [],
    chatMessages: [{ id: 'welcome', role: 'assistant', content: 'welcome' }],
    activeExperts: [],
    selectedGraphNodes: [],
    selectedNodeId: null,
    detailNode: null,
    editingNode: null,
    modelProfiles: [],
    stats: { federation: { max_selectable_depth: 1 } },
    sessionEpoch: 0,
  });
}

const messageContents = () => useGraphStore.getState().chatMessages.map((m) => m.content);

async function sendMessage(text) {
  fireEvent.change(screen.getByRole('textbox'), { target: { value: text } });
  await act(async () => {
    fireEvent.click(screen.getByText('chat.send'));
  });
}

describe('ChatPanel session-switch epoch guard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    resetStore();
  });

  it('drops an in-flight assistant response when the session switched mid-request', async () => {
    let resolveSend;
    api.sendChatMessage.mockImplementation(() => new Promise((resolve) => (resolveSend = resolve)));

    render(<ChatPanel />);
    await sendMessage('question in session A');

    // The user's message is showing and the request is in flight.
    expect(messageContents()).toContain('question in session A');

    act(() => {
      api.sendChatMessage.mock.calls[0][2].onProgress({ kind: 'llm_started', round: 1 });
    });
    expect(screen.getAllByRole('listitem')).toHaveLength(1);

    // User switches visualization sessions while the reply is still pending.
    act(() => {
      useGraphStore.getState().resetSessionScopedState((k) => k, 'en');
    });
    expect(useGraphStore.getState().chatMessages).toHaveLength(1);
    act(() => {
      api.sendChatMessage.mock.calls[0][2].onProgress({
        kind: 'tool_started',
        tool: 'search_graph',
      });
    });
    expect(screen.queryAllByRole('listitem')).toHaveLength(0);

    // The previous session's reply finally arrives — it must not land here.
    await act(async () => {
      resolveSend({ content: 'STALE ANSWER FROM SESSION A', toolUsed: null, toolResult: null });
    });

    const contents = messageContents();
    expect(contents).not.toContain('STALE ANSWER FROM SESSION A');
    expect(contents).not.toContain('question in session A');
    expect(useGraphStore.getState().chatMessages).toHaveLength(1);
  });

  it('shows live ordered steps and keeps them collapsed with the final answer', async () => {
    let finish;
    api.sendChatMessage.mockImplementation(() => new Promise((resolve) => (finish = resolve)));
    render(<ChatPanel />);
    await sendMessage('question');
    const report = api.sendChatMessage.mock.calls[0][2].onProgress;
    act(() => {
      report({ kind: 'llm_started', round: 1 });
      report({ kind: 'tool_started', tool: 'search_graph' });
    });
    const items = screen.getAllByRole('listitem');
    expect(items).toHaveLength(2);
    expect(items[1]).toHaveAttribute('aria-current', 'step');
    await act(async () => {
      report({ kind: 'chat_finished' });
      finish({ content: 'answer', toolResult: null });
    });
    expect(screen.getAllByRole('listitem')).toHaveLength(3);
    // The finished reply's steps are kept, collapsed until opened.
    expect(document.querySelector('details.chat-progress-log').open).toBe(false);
    expect(useGraphStore.getState().chatMessages.at(-1).progressSteps).toEqual([
      { kind: 'llm_started', round: 1 },
      { kind: 'tool_started', tool: 'search_graph' },
      { kind: 'chat_finished' },
    ]);
  });

  it('keeps reasoning collapsed and excludes it from follow-up prompts', async () => {
    api.sendChatMessage.mockImplementation(async (_messages, _unused, options) => {
      options.onProgress({ kind: 'reasoning', round: 1, text: '<b>private reasoning</b>' });
      return { content: 'answer', toolResult: null };
    });
    render(<ChatPanel />);
    expect(document.querySelector('details.chat-reasoning')).toBeNull();
    await sendMessage('question');
    const details = document.querySelector('details.chat-reasoning');
    expect(details.open).toBe(false);
    fireEvent.click(details.querySelector('summary'));
    expect(details.open).toBe(true);
    expect(details.querySelector('b')).toBeNull();
    await sendMessage('follow up');
    expect(api.sendChatMessage.mock.calls[1][0]).toEqual([
      { role: 'user', content: 'question' },
      { role: 'assistant', content: 'answer' },
      { role: 'user', content: 'follow up' },
    ]);
  });

  it('tells the canvas before a turn that the cards it brings are an addition', async () => {
    const placer = { expect: vi.fn() };
    setCardPlacerRef({ current: placer });
    api.sendChatMessage.mockImplementation(() => {
      // Cards a turn's view tools add are drawn before it answers.
      expect(placer.expect).toHaveBeenCalledTimes(1);
      return Promise.resolve({ content: 'answer', toolResult: null });
    });
    render(<ChatPanel />);
    await sendMessage('add the guides');
    setCardPlacerRef(null);
    expect(api.sendChatMessage).toHaveBeenCalledTimes(1);
  });

  it('appends the response normally when no session switch happens', async () => {
    api.sendChatMessage.mockResolvedValue({
      content: 'fresh answer',
      toolUsed: null,
      toolResult: null,
    });

    render(<ChatPanel />);
    await sendMessage('question');

    expect(messageContents()).toContain('fresh answer');
  });

  it('sends a requested turn once the one under way is done, keeping the draft', async () => {
    let finish;
    api.sendChatMessage.mockImplementationOnce(() => new Promise((r) => (finish = r)));
    api.sendChatMessage.mockResolvedValue({ content: 'ok' });
    render(<ChatPanel />);
    await sendMessage('first');
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'my draft' } });

    act(() =>
      useGraphStore
        .getState()
        .requestAssistant({ content: 'shown', llmContent: 'sent', suggestFixes: true })
    );
    expect(api.sendChatMessage).toHaveBeenCalledTimes(1);
    await act(async () => finish({ content: 'done' }));

    expect(api.sendChatMessage).toHaveBeenCalledTimes(2);
    const [messages, , options] = api.sendChatMessage.mock.calls[1];
    expect(messages.map((m) => m.content)).toEqual(['first', 'done', 'sent']);
    expect(options.suggestFixes).toBe(true);
    expect(messageContents()).toContain('shown');
    expect(screen.getByRole('textbox').value).toBe('my draft');
  });

  it('waits for a turn under way in a panel that was closed, and sends once', async () => {
    let finish;
    api.sendChatMessage.mockImplementationOnce(() => new Promise((r) => (finish = r)));
    api.sendChatMessage.mockResolvedValue({ content: 'ok' });
    const closed = render(<ChatPanel variant="sheet" />);
    await sendMessage('first');
    closed.unmount();
    act(() => useGraphStore.getState().requestAssistant({ content: 'shown', llmContent: 'sent' }));
    render(
      <React.StrictMode>
        <ChatPanel variant="sheet" />
      </React.StrictMode>
    );
    expect(api.sendChatMessage).toHaveBeenCalledTimes(1);
    await act(async () => finish({ content: 'done' }));
    expect(api.sendChatMessage).toHaveBeenCalledTimes(2);

    cleanup();
    act(() => useGraphStore.getState().requestAssistant({ content: 'again', llmContent: 'again' }));
    await act(async () => {
      render(
        <React.StrictMode>
          <ChatPanel variant="sheet" />
        </React.StrictMode>
      );
    });
    expect(api.sendChatMessage).toHaveBeenCalledTimes(3);
  });
});
