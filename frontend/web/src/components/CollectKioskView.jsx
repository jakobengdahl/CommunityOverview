import { useState, useEffect, useRef, useCallback } from 'react';
import { FunnelFill, SendFill } from 'react-bootstrap-icons';
import * as api from '../services/api';
import CollectionForm from './CollectionForm';
import MarkdownMessage from './MarkdownMessage';
import PendingActionCard from './PendingActionCard';
import { useI18n } from '../i18n';
import './CollectKioskView.css';

/** Extract a present_form spec from a chat response, or null if none. */
function formFromResponse(response) {
  return response?.toolResult?.action === 'present_form' ? response.toolResult.form : null;
}

/** Render one answer value for the human-readable summary. */
function formatAnswerValue(value) {
  if (Array.isArray(value)) return value.join(', ');
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  return String(value ?? '');
}

/**
 * The history to send: exactly what earlier requests sent and received, so the
 * server can verify the conversation's signed state (ADR 0010 §5). The hidden
 * kickstart was sent and stays; client-made error notices were not.
 */
function historyForLLM(messages) {
  return messages
    .filter((m) => !m.displayOnly)
    .map((m) => ({ role: m.role, content: m.llmContent ?? m.content }));
}

/** An assistant message from a chat response; its content is replayed unchanged. */
function assistantMessage(response) {
  return {
    id: crypto.randomUUID(),
    role: 'assistant',
    content: response.content,
    timestamp: new Date(),
    toolUsed: response.toolUsed,
    form: formFromResponse(response),
    pendingActions: response.pending_actions,
    untrustedContentUsed: response.untrusted_content_used,
  };
}

/** Build the visible summary and the LLM-facing content for a submitted form. */
function buildFormSubmission(answers) {
  const readable = answers
    .map((a) => `- ${a.label || a.field_id}: ${formatAnswerValue(a.value)}`)
    .join('\n');
  const display = readable;
  const llmContent =
    `[Form answers submitted]\n${readable}\n\n` +
    `Structured answers to store with save_collection_response: ${JSON.stringify(answers)}`;
  return { display, llmContent };
}

/**
 * CollectKioskView — Full-screen AI-assistant kiosk for data collection.
 *
 * Activated when the URL contains ?collect=<shortName>.
 * Fetches the ActiveKnowledgeCollection config, shows an intro overlay,
 * then presents a focused full-screen chat UI (no graph, no toolbar).
 *
 * The AI assistant receives the collection's `prompt` as a system prompt
 * prefix, along with a summary of the permitted operations derived from
 * `node_type_permissions`.
 */
function CollectKioskView({ shortName }) {
  const { t } = useI18n();
  // Opening a kiosk starts a new conversation with its own key.
  const [conversationId] = useState(() => crypto.randomUUID());
  const [config, setConfig] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [introShown, setIntroShown] = useState(false);
  // The installation's name, shown as the sender on the start page; optional.
  const [senderName, setSenderName] = useState('');

  // Chat state (local, not in Zustand — this is a standalone view)
  const [messages, setMessages] = useState([]);
  const [inputValue, setInputValue] = useState('');
  const [isProcessing, setIsProcessing] = useState(false);
  const [chatError, setChatError] = useState(null);

  const messagesEndRef = useRef(null);
  const textareaRef = useRef(null);
  const kickstartFiredRef = useRef(false);

  // Scroll to bottom when messages change
  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  // Fetch config on mount
  useEffect(() => {
    async function fetchConfig() {
      try {
        setLoading(true);
        const data = await api.getCollectConfig(shortName);
        setConfig(data);
      } catch (err) {
        setError(err.message || 'Collection not found');
      } finally {
        setLoading(false);
      }
    }
    fetchConfig();
  }, [shortName]);

  useEffect(() => {
    let active = true;
    Promise.resolve()
      .then(() => api.getPresentation())
      .then((presentation) => {
        const name = presentation?.branding?.name;
        if (active && typeof name === 'string') setSenderName(name);
      })
      .catch(() => {
        // The start page works without the sender's name.
      });
    return () => {
      active = false;
    };
  }, []);

  // Auto-trigger AI opening message when the intro overlay is dismissed.
  // kickstartFiredRef prevents the effect from running twice under React StrictMode.
  useEffect(() => {
    if (!introShown || !config || kickstartFiredRef.current) return;
    kickstartFiredRef.current = true;

    const kickstartMsg = { role: 'user', content: '[COLLECTION_START]' };
    setMessages([
      {
        id: crypto.randomUUID(),
        role: 'user',
        content: '[COLLECTION_START]',
        timestamp: new Date(),
        hidden: true,
      },
    ]);
    setIsProcessing(true);

    api
      .sendChatMessage([kickstartMsg], null, { collectionShortName: shortName, conversationId })
      .then((response) => {
        setMessages((prev) => [...prev, assistantMessage(response)]);
      })
      .catch((err) => {
        console.error('[CollectKioskView] Kickstart error:', err);
        setMessages((prev) => [
          ...prev,
          {
            id: crypto.randomUUID(),
            role: 'assistant',
            content: 'Error starting the collection session. Please type a message to begin.',
            timestamp: new Date(),
            displayOnly: true,
          },
        ]);
      })
      .finally(() => {
        setIsProcessing(false);
        setTimeout(() => textareaRef.current?.focus(), 100);
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [introShown]);

  const handleSend = useCallback(async () => {
    if (!inputValue.trim() || isProcessing) return;

    const userText = inputValue.trim();

    // Capture history synchronously before state updates to avoid stale-closure issues.
    // Hidden messages (e.g. the [COLLECTION_START] kickstart) must stay in the API history
    // so the conversation starts with a user turn as required by the Anthropic API.
    // A form submission carries its structured payload in llmContent (not shown in chat).
    const conversationHistory = [...historyForLLM(messages), { role: 'user', content: userText }];

    setMessages((prev) => [
      ...prev,
      {
        id: crypto.randomUUID(),
        role: 'user',
        content: userText,
        timestamp: new Date(),
      },
    ]);
    setInputValue('');
    setIsProcessing(true);
    setChatError(null);

    try {
      const response = await api.sendChatMessage(conversationHistory, null, {
        collectionShortName: shortName,
        conversationId,
      });

      setMessages((prev) => [...prev, assistantMessage(response)]);
    } catch (err) {
      console.error('[CollectKioskView] Chat error:', err);
      setChatError(err.message);
      setMessages((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: 'assistant',
          content: `Error: ${err.message}`,
          timestamp: new Date(),
          displayOnly: true,
        },
      ]);
    } finally {
      setIsProcessing(false);
      setTimeout(() => textareaRef.current?.focus(), 100);
    }
  }, [inputValue, isProcessing, messages, shortName, conversationId]);

  const handleFormSubmit = useCallback(
    async (messageId, answers) => {
      if (isProcessing) return;

      const { display, llmContent } = buildFormSubmission(answers);

      // Lock the submitted form so it can't be resubmitted.
      setMessages((prev) =>
        prev.map((m) => (m.id === messageId ? { ...m, formSubmitted: true } : m))
      );

      const conversationHistory = [
        ...historyForLLM(messages),
        { role: 'user', content: llmContent },
      ];

      setMessages((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: 'user',
          content: display,
          llmContent,
          timestamp: new Date(),
        },
      ]);
      setIsProcessing(true);
      setChatError(null);

      try {
        const response = await api.sendChatMessage(conversationHistory, null, {
          collectionShortName: shortName,
          conversationId,
        });
        setMessages((prev) => [...prev, assistantMessage(response)]);
      } catch (err) {
        console.error('[CollectKioskView] Form submit error:', err);
        setChatError(err.message);
        setMessages((prev) => [
          ...prev,
          {
            id: crypto.randomUUID(),
            role: 'assistant',
            content: `Error: ${err.message}`,
            timestamp: new Date(),
            displayOnly: true,
          },
        ]);
      } finally {
        setIsProcessing(false);
        setTimeout(() => textareaRef.current?.focus(), 100);
      }
    },
    [isProcessing, messages, shortName, conversationId]
  );

  const handleKeyPress = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const formatTime = (timestamp) => {
    if (!timestamp) return '';
    return new Date(timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  };

  // ── Loading state ──────────────────────────────────────────────
  if (loading) {
    return (
      <div className="kiosk-root">
        <div className="kiosk-loading">
          <div className="kiosk-spinner" />
          <p>{t('collect_kiosk.loading')}</p>
        </div>
      </div>
    );
  }

  // ── Error state ────────────────────────────────────────────────
  if (error || !config) {
    return (
      <div className="kiosk-root">
        <div className="kiosk-error-card">
          <FunnelFill size={36} style={{ color: 'var(--co-warning)', marginBottom: '1rem' }} />
          <h2>Collection not found</h2>
          <p style={{ color: 'var(--co-text-faint)' }}>
            The collection <strong style={{ color: 'var(--co-text-soft)' }}>{shortName}</strong>{' '}
            does not exist or has been removed.
          </p>
          {error && (
            <p style={{ color: 'var(--co-text-faint)', fontSize: '0.85rem', marginTop: '0.5rem' }}>
              {error}
            </p>
          )}
        </div>
      </div>
    );
  }

  // ── Start page ─────────────────────────────────────────────────
  // Light, with the sender's name; the conversation starts on Start, so the
  // page itself has no command box.
  if (!introShown) {
    return (
      <div className="kiosk-root">
        <main className="kiosk-start">
          {senderName && (
            <p className="kiosk-start-sender">
              <span className="kiosk-start-sender-dot" aria-hidden="true" />
              {senderName}
            </p>
          )}
          <div className="kiosk-start-content">
            <h1 className="kiosk-start-title">{config.name || 'Knowledge Collection'}</h1>
            <div className="kiosk-start-text">
              {config.introduction_text ? (
                config.introduction_text.split('\n').map((line, i) => <p key={i}>{line}</p>)
              ) : (
                <p>{t('collect_kiosk.default_intro')}</p>
              )}
            </div>
            <button className="kiosk-start-button" onClick={() => setIntroShown(true)}>
              {t('collect_kiosk.start')}
            </button>
          </div>
          <svg
            className="kiosk-start-lines"
            viewBox="0 0 1200 320"
            preserveAspectRatio="none"
            aria-hidden="true"
          >
            <path
              className="kiosk-line-a"
              d="M0 190 C 260 170, 360 20, 520 30 S 820 170, 1200 110"
            />
            <path
              className="kiosk-line-b"
              d="M0 110 C 220 90, 340 230, 560 240 S 900 60, 1200 90"
            />
            <path
              className="kiosk-line-c"
              d="M0 300 C 240 300, 420 120, 640 120 S 1000 220, 1200 270"
            />
          </svg>
        </main>
      </div>
    );
  }

  // ── Main chat UI ───────────────────────────────────────────────
  return (
    <div className="kiosk-root">
      {/* Header */}
      <div className="kiosk-header">
        <div className="kiosk-header-left">
          <FunnelFill size={18} style={{ color: 'var(--co-warning)' }} />
          <span className="kiosk-header-title">{config.name || 'Knowledge Collection'}</span>
        </div>
        <div className="kiosk-header-right">
          <span className="kiosk-header-badge">Collection Mode</span>
        </div>
      </div>

      {/* Messages area */}
      <div className="kiosk-messages">
        {messages
          .filter((m) => !m.hidden)
          .map((msg) => (
            <div key={msg.id} className={`kiosk-message kiosk-message-${msg.role}`}>
              <div className="kiosk-message-bubble">
                <div className="kiosk-message-content">
                  {msg.role === 'assistant' ? (
                    <MarkdownMessage>{msg.content}</MarkdownMessage>
                  ) : (
                    msg.content
                  )}
                </div>
                {msg.untrustedContentUsed && (
                  <div className="kiosk-untrusted-notice">{t('chat.untrusted_content_used')}</div>
                )}
                {msg.pendingActions?.map((action) => (
                  <PendingActionCard
                    key={action.token}
                    action={action}
                    conversationId={conversationId}
                    disabled={isProcessing}
                  />
                ))}
                {msg.form && (
                  <CollectionForm
                    form={msg.form}
                    submitted={!!msg.formSubmitted}
                    disabled={isProcessing}
                    onSubmit={(answers) => handleFormSubmit(msg.id, answers)}
                  />
                )}
                <div className="kiosk-message-meta">
                  {msg.role === 'assistant' ? 'Assistant' : 'You'}
                  {msg.timestamp && (
                    <span style={{ marginLeft: '0.4rem', opacity: 0.6 }}>
                      · {formatTime(msg.timestamp)}
                    </span>
                  )}
                  {msg.toolUsed && <span className="kiosk-tool-badge">tool: {msg.toolUsed}</span>}
                </div>
              </div>
            </div>
          ))}

        {/* Processing indicator */}
        {isProcessing && (
          <div className="kiosk-message kiosk-message-assistant">
            <div className="kiosk-message-bubble kiosk-thinking">
              <div className="kiosk-dots">
                <span />
                <span />
                <span />
              </div>
            </div>
          </div>
        )}

        <div ref={messagesEndRef} />
      </div>

      {/* Error banner */}
      {chatError && <div className="kiosk-chat-error">{chatError}</div>}

      {/* Input area */}
      <div className="kiosk-input-area">
        <textarea
          ref={textareaRef}
          className="kiosk-input"
          value={inputValue}
          onChange={(e) => setInputValue(e.target.value)}
          onKeyDown={handleKeyPress}
          placeholder="Type your message… (Enter to send, Shift+Enter for new line)"
          rows={3}
          disabled={isProcessing}
          autoFocus
        />
        <button
          className="kiosk-send-button"
          onClick={handleSend}
          disabled={!inputValue.trim() || isProcessing}
          title="Send message"
          aria-label="Send message"
        >
          <SendFill size={20} />
        </button>
      </div>
    </div>
  );
}

export default CollectKioskView;
