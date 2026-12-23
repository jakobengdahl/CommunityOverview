import { useState, useEffect, useRef, useMemo } from 'react';
import {
  ChatDotsFill,
  ChevronRight,
  ChevronLeft,
  XCircleFill,
  Robot,
  Mortarboard,
  ChatSquare,
  Plus,
} from 'react-bootstrap-icons';
import useGraphStore, { isStaleSessionEpoch } from '../store/graphStore';
import { expectAddedCards } from '../utils/cardPlacement';
import { useI18n } from '../i18n';
import * as api from '../services/api';
import { historyForLLM } from '../services/chatHistory';
import ExpertAgentSelector from './ExpertAgentSelector';
import { buildExpertCommands } from '../commands/appCommands';
import { useRegisterCommands } from '../commands/commandRegistry';
import ChatComposer from './ChatComposer';
import CommandBoxHint from './CommandBoxHint';
import ChatUndoLink from './ChatUndoLink';
import CollectionForm from './CollectionForm';
import MarkdownMessage from './MarkdownMessage';
import PendingActionCard from './PendingActionCard';
import './ChatPanel.css';

/** Extract a present_form spec from a chat response, or null if none. */
const formFromResponse = (response) =>
  response?.toolResult?.action === 'present_form' ? response.toolResult.form : null;

/** Render one answer value for the human-readable summary. */
const formatAnswerValue = (value) => {
  if (Array.isArray(value)) return value.join(', ');
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  return String(value ?? '');
};

/** Max characters of node context to include with a message to the LLM */
const MAX_SELECTION_CONTEXT_CHARS = 6000;

/** Returns true when a graph node is of type "Skill".
 *  Checks all known locations for the type string to be resilient against
 *  different node-object shapes (plain data object, raw React-Flow node, etc.).
 */
// A similar node's score as a whole percent, or null when the backend sent
// none or a non-number, so the list never renders "NaN%".
const similarityPercent = (sim) => {
  const score = sim.similarity_score ?? sim.score;
  return Number.isFinite(score) ? Math.round(score * 100) : null;
};

const isSkillNode = (node) =>
  node.nodeType === 'Skill' ||
  node.type === 'Skill' ||
  node.data?.nodeType === 'Skill' ||
  node.data?.type === 'Skill';

function ChatPanel({
  collectionShortName,
  variant = 'floating',
  flushBeforeCapture,
  getCaptureState,
  onUndoActivity,
}) {
  const isSheet = variant === 'sheet';
  const {
    chatMessages,
    chatConversationId,
    clearChatMessages,
    sessionEpoch,
    addChatMessage,
    updateChatMessage,
    nodes,
    publishMembership,
    clearVisualization,
    chatPanelOpen,
    toggleChatPanel,
    selectedGraphNodes,
    federationDepth,
    stats,
    clearSelectedGraphNodes,
    activeExperts,
    availableExperts,
    toggleExpertAgent,
    showMinimap,
    startGuide,
    guideChatInput,
    clearGuideChatInput,
    assistantRequest,
    chatProcessing: isProcessing = false,
    getNodeColor,
    requestCloseMenus,
    modelProfiles,
    modelProfileSelectionEnabled,
    selectedModelProfileId,
    setSelectedModelProfileId,
  } = useGraphStore();

  const { t, language } = useI18n();
  const effectiveMaxDepth = Math.max(1, stats?.federation?.max_selectable_depth || 1);

  const [inputValue, setInputValue] = useState('');
  // In the store: closing the mobile sheet unmounts the panel mid-turn.
  const setIsProcessing = (value) => useGraphStore.setState({ chatProcessing: value });
  // Same availability as ExpertAgentSelector: nothing joins mid-request.
  const expertCommands = useMemo(
    () =>
      buildExpertCommands(
        availableExperts || [],
        { activeExperts: activeExperts || [], language, disabled: isProcessing },
        toggleExpertAgent
      ),
    [availableExperts, activeExperts, language, isProcessing, toggleExpertAgent]
  );
  useRegisterCommands(expertCommands);
  const [progressSteps, setProgressSteps] = useState([]);
  const [uploadedFile, setUploadedFile] = useState(null);
  const [isUploading, setIsUploading] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    setProgressSteps([]);
  }, [sessionEpoch]);

  // A turn's view tools draw cards over the session stream before the reveal
  // that settles them, so the canvas is told up front that they are an add.
  const beginProcessing = () => {
    expectAddedCards();
    setIsProcessing(true);
  };

  const messagesEndRef = useRef(null);
  const fileInputRef = useRef(null);
  const handleSendRef = useRef(null);
  const sendTurnRef = useRef(null);
  const composerRef = useRef(null);

  const scrollToBottom = () => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  };

  useEffect(() => {
    scrollToBottom();
  }, [chatMessages, progressSteps]);

  useEffect(() => {
    if (error) {
      const timer = setTimeout(() => setError(null), 5000);
      return () => clearTimeout(timer);
    }
  }, [error]);

  // Guide: animate typing into chat input
  useEffect(() => {
    if (!guideChatInput) return;
    const { text, animated, auto_send } = guideChatInput;
    clearGuideChatInput();

    if (!animated) {
      setInputValue(text);
      if (auto_send) setTimeout(() => handleSendRef.current?.(), 0);
      return;
    }

    let i = 0;
    setInputValue('');
    const interval = setInterval(() => {
      i++;
      setInputValue(text.slice(0, i));
      if (i >= text.length) {
        clearInterval(interval);
        if (auto_send) setTimeout(() => handleSendRef.current?.(), 300);
      }
    }, 30);
    return () => clearInterval(interval);
  }, [guideChatInput]); // eslint-disable-line react-hooks/exhaustive-deps

  // A turn another part of the app asked for; it waits for one under way and
  // leaves the user's draft alone.
  useEffect(() => {
    if (isProcessing) return;
    // Taken from the store, so an effect run twice sends once.
    const request = useGraphStore.getState().assistantRequest;
    if (!request) return;
    useGraphStore.setState({ assistantRequest: null });
    sendTurnRef.current(request);
  }, [assistantRequest, isProcessing]);

  const filterCommunityNodes = (nodeList) => {
    return nodeList.filter((n) => n.type !== 'Community' && n.data?.type !== 'Community');
  };

  // Keep a pending action's outcome in the stored message: the sheet variant
  // unmounts with the panel, and a remounted card must not offer Confirm again.
  const settlePendingAction = (messageId, token, settled) => {
    const message = useGraphStore.getState().chatMessages.find((m) => m.id === messageId);
    if (!message) return;
    updateChatMessage(messageId, {
      pendingActions: message.pendingActions.map((a) =>
        a.token === token ? { ...a, settled } : a
      ),
    });
  };

  const renderProgressSteps = (steps, live) => (
    <ol
      className="chat-progress"
      aria-live={live ? 'polite' : undefined}
      aria-label={t('chat.progress_label')}
    >
      {steps.map((step, index) =>
        step.kind === 'reasoning' ? (
          <li key={index}>
            <details className="chat-reasoning">
              <summary>{t('chat.reasoning_round', { round: step.round })}</summary>
              <div>{step.text}</div>
            </details>
          </li>
        ) : (
          <li key={index} aria-current={live && index === steps.length - 1 ? 'step' : undefined}>
            {t(`chat.progress_${step.kind}`, { round: step.round, tool: step.tool })}
          </li>
        )
      )}
    </ol>
  );

  // Apply the visualization side-effects a chat response's toolResult implies
  // (save view, clear, add/replace/update nodes, marks, guides). Shared by the
  // typed-message path (handleSend) and the form-submit path (handleSubmitForm)
  // so both entry points behave identically.
  const applyToolResultSideEffects = async (toolResult) => {
    if (!toolResult) return;
    // The assistant changed the session's stored layout or annotations; they
    // arrive over its op stream, which a not-yet-saved session must join. The
    // cards it added there are settled and revealed once drawn (App).
    if (toolResult.session_view_changed) {
      window.dispatchEvent(
        new CustomEvent('chat-session-view-changed', {
          detail: toolResult.session_nodes_added || null,
        })
      );
    }
    // Merge returned nodes into the current view (additive placement). Shared by
    // the explicit add_to_visualization action and the no-explicit-action default
    // so a plain additive request never clears the canvas.
    const addNodesToView = (result) => {
      if (!(result.nodes && result.nodes.length > 0)) return;
      const filteredNodes = filterCommunityNodes(result.nodes);
      publishMembership(
        'nodes_added',
        filteredNodes.map((n) => n.id),
        { nodes: filteredNodes, edges: result.edges || [], placeNear: 'assistant' }
      );
    };
    if (toolResult.action === 'save_view' || toolResult.action === 'save_visualization') {
      window.dispatchEvent(
        new CustomEvent('request-save-view', { detail: { name: toolResult.name } })
      );
    } else if (
      toolResult.action === 'clear_visualization' ||
      toolResult.action === 'load_visualization' ||
      toolResult.action === 'replace_visualization'
    ) {
      // Explicit clear/replace/load: swap the whole view for the results. Clear
      // first so a clear-and-add turn (clear_visualization carrying nodes) shows
      // the new nodes, and an empty replace ends up empty. Kept identical to the
      // useToolResultCommands path so both delivery channels behave the same.
      clearVisualization({ keepNodes: true });
      const filteredNodes = filterCommunityNodes(toolResult.nodes || []);
      publishMembership(
        'nodes_replaced',
        filteredNodes.map((n) => n.id),
        { nodes: filteredNodes, edges: toolResult.edges || [] }
      );
    } else if (toolResult.action === 'add_to_visualization') {
      addNodesToView(toolResult);
    } else if (toolResult.action === 'update_in_visualization') {
      // In-place update: replace matching nodes, keep the rest, append new ones.
      // Filter Community nodes like every other branch (and the hook path) so the
      // two delivery channels stay identical.
      const updatedNodes = filterCommunityNodes(toolResult.nodes || []);
      if (updatedNodes.length > 0) {
        const {
          nodes: currentNodes,
          edges: currentEdges,
          updateVisualization: update,
        } = useGraphStore.getState();
        const updatedNodeIds = new Set(updatedNodes.map((n) => n.id));
        const mergedNodes = currentNodes.map((n) =>
          updatedNodeIds.has(n.id) ? updatedNodes.find((un) => un.id === n.id) : n
        );
        const newNodes = updatedNodes.filter((n) => !currentNodes.some((cn) => cn.id === n.id));
        update(mergedNodes, currentEdges);
        publishMembership(
          'nodes_added',
          newNodes.map((n) => n.id),
          { nodes: newNodes }
        );
      }
    } else if (toolResult.action === 'mark_nodes') {
      useGraphStore.getState().setNodeMarks(toolResult.marks || []);
    } else if (toolResult.action === 'start_guide') {
      const guideId = toolResult.guide_id;
      const guides = useGraphStore.getState().presentation?.guides || [];
      const guide = guides.find((g) => g.id === guideId);
      if (guide) {
        startGuide(guide);
      } else {
        console.warn(
          `[ChatPanel] start_guide: guide "${guideId}" not found in presentation config`
        );
      }
    } else if (toolResult.nodes && toolResult.nodes.length > 0) {
      // No explicit view-content action: default to additive so a plain
      // additive request (or any node-returning tool) never silently clears the
      // current view. The view is replaced only on an explicit replace/clear/load
      // action handled above.
      addNodesToView(toolResult);
    }

    // Execute any pure-action tools that co-occurred with present_form in the same
    // turn.  The backend emits them as extra_actions so they are not dropped when
    // present_form wins the single toolResult.action slot.
    if (toolResult.extra_actions && toolResult.extra_actions.length > 0) {
      for (const extra of toolResult.extra_actions) {
        await applyToolResultSideEffects(extra);
      }
    }
  };

  // `assistantText` is the draft as the assistant reads it (the command box
  // expands its mentions to node references); the chat shows the draft.
  const handleSend = async (assistantText) => {
    if ((!inputValue.trim() && !uploadedFile) || isProcessing) return;

    let messageContent = inputValue.trim();
    let assistantContent =
      typeof assistantText === 'string' ? assistantText.trim() : messageContent;

    if (uploadedFile) {
      const fileContext = t('chat.file_context', {
        filename: uploadedFile.filename,
        text: uploadedFile.text,
      });
      const withFile = (text) =>
        text ? text + fileContext : t('chat.analyze_document', { fileContext });
      messageContent = withFile(messageContent);
      assistantContent = withFile(assistantContent);
    }

    // Append regular selected-node context to the user message (not shown in chat bubble)
    const selectionContext = buildSelectionContext();
    const messageForLLM = selectionContext ? assistantContent + selectionContext : assistantContent;
    setInputValue('');
    setUploadedFile(null);
    await sendTurn({
      content: messageContent, // Show only the user's text in chat
      llmContent: messageForLLM,
      hasFile: !!uploadedFile,
      filename: uploadedFile?.filename,
    });
  };

  const sendTurn = async ({ content, llmContent, suggestFixes, ...messageFields }) => {
    // Extract Skill-node instructions (sent as system context, not shown in chat)
    const skillsContext = buildSkillsContext();

    const activeSkillNodes = (selectedGraphNodes || []).filter(isSkillNode);
    const userMessage = {
      role: 'user',
      content,
      llmContent,
      timestamp: new Date(),
      ...messageFields,
      hasSelection: selectedGraphNodes.length > 0,
      selectionCount: selectedGraphNodes.length,
      activeSkillCount: activeSkillNodes.length,
      activeSkillNames: activeSkillNodes.map((n) => n.name || n.label || '?'),
    };
    addChatMessage(userMessage);
    beginProcessing();
    setProgressSteps([]);
    setError(null);
    const requestEpoch = useGraphStore.getState().sessionEpoch;
    const requestSteps = [];

    try {
      const conversationMessages = historyForLLM(chatMessages);

      conversationMessages.push({ role: 'user', content: llmContent });

      const response = await api.sendChatMessage(conversationMessages, null, {
        conversationId: chatConversationId,
        onProgress: (step) => {
          if (!isStaleSessionEpoch(requestEpoch)) {
            requestSteps.push(step);
            setProgressSteps([...requestSteps]);
          }
        },
        federationDepth,
        modelProfileId: selectedModelProfileId || undefined,
        expertAgentId:
          activeExperts.length > 0 ? activeExperts[activeExperts.length - 1] : undefined,
        skillsContext: skillsContext || undefined,
        collectionShortName,
        visibleNodeIds: nodes.map((n) => n.id),
        selectedNodeIds: selectedGraphNodes.map((n) => n.id),
        suggestFixes,
      });

      if (isStaleSessionEpoch(requestEpoch)) return;

      const toolResult = response.toolResult;

      const assistantMessage = {
        role: 'assistant',
        content: response.content,
        pendingActions: response.pending_actions,
        untrustedContentUsed: response.untrusted_content_used,
        timestamp: new Date(),
        progressSteps: requestSteps,
        toolUsed: response.toolUsed,
        proposal: toolResult?.proposed_node
          ? {
              node: toolResult.proposed_node,
              similar_nodes: toolResult.similar_nodes || [],
            }
          : null,
        deleteConfirmation: toolResult?.requires_confirmation
          ? {
              nodes_to_delete: toolResult.nodes_to_delete,
              affected_edges: toolResult.affected_edges,
              node_ids: toolResult.node_ids,
            }
          : null,
        form: formFromResponse(response),
        undoActivityIds: toolResult?.session_activity_ids,
      };
      // Record the reply before side effects: the signed state covers it, and a
      // throwing side effect must not drop it from the replayed history.
      addChatMessage(assistantMessage);
      await applyToolResultSideEffects(toolResult);
    } catch (err) {
      if (isStaleSessionEpoch(requestEpoch)) return;
      console.error('[ChatPanel] Error:', err);
      addChatMessage({
        role: 'assistant',
        content: t('chat.error_prefix', { message: err.message }),
        displayOnly: true,
        progressSteps: requestSteps,
        timestamp: new Date(),
      });
      setError(err.message);
    } finally {
      setIsProcessing(false);
    }
  };

  // Keep ref current so the guide animation can call the latest handleSend after animation
  // completes, picking up the fully-typed inputValue rather than a stale closure.
  handleSendRef.current = handleSend;
  sendTurnRef.current = sendTurn;

  const handleFileUpload = async (e) => {
    const file = e.target.files[0];
    if (!file) return;

    setIsUploading(true);
    setError(null);

    try {
      const result = await api.uploadFile(file, false, {
        modelProfileId: selectedModelProfileId || undefined,
      });
      if (result.success && result.text) {
        setUploadedFile({
          filename: result.filename,
          text: result.text,
        });
      } else {
        setError(t('chat.extract_error'));
      }
    } catch (err) {
      console.error('[ChatPanel] Upload error:', err);
      const reason = err.statusOnly ? t('chat.upload_status', { status: err.status }) : err.message;
      setError(t('chat.upload_error', { message: reason }));
    } finally {
      setIsUploading(false);
      if (fileInputRef.current) {
        fileInputRef.current.value = '';
      }
    }
  };

  const handleRemoveFile = () => {
    setUploadedFile(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
  };

  const handleApproveProposal = async (proposal) => {
    const msg = t('chat.approve_node', { name: proposal.node.name });
    addChatMessage({ role: 'user', content: msg, timestamp: new Date() });
    beginProcessing();
    setProgressSteps([]);
    const requestEpoch = useGraphStore.getState().sessionEpoch;
    const requestSteps = [];

    try {
      const conversationMessages = historyForLLM(chatMessages);
      conversationMessages.push({ role: 'user', content: msg });

      const response = await api.sendChatMessage(conversationMessages, null, {
        conversationId: chatConversationId,
        onProgress: (step) => {
          if (!isStaleSessionEpoch(requestEpoch)) {
            requestSteps.push(step);
            setProgressSteps([...requestSteps]);
          }
        },
        federationDepth,
        expertAgentId:
          activeExperts.length > 0 ? activeExperts[activeExperts.length - 1] : undefined,
        collectionShortName,
      });

      if (isStaleSessionEpoch(requestEpoch)) return;

      addChatMessage({
        role: 'assistant',
        content: response.content,
        pendingActions: response.pending_actions,
        untrustedContentUsed: response.untrusted_content_used,
        timestamp: new Date(),
        progressSteps: requestSteps,
        toolUsed: response.toolUsed,
      });

      if (response.toolResult?.nodes) {
        const filteredNodes = filterCommunityNodes(response.toolResult.nodes);
        publishMembership(
          'nodes_added',
          filteredNodes.map((n) => n.id),
          {
            nodes: filteredNodes,
            edges: response.toolResult.edges || [],
            placeNear: 'assistant',
          }
        );
      }
    } catch (err) {
      if (isStaleSessionEpoch(requestEpoch)) return;
      addChatMessage({
        role: 'assistant',
        content: t('chat.error_prefix', { message: err.message }),
        displayOnly: true,
        progressSteps: requestSteps,
        timestamp: new Date(),
      });
    } finally {
      setIsProcessing(false);
    }
  };

  const handleRejectProposal = async () => {
    const msg = t('chat.reject_node');
    addChatMessage({ role: 'user', content: msg, timestamp: new Date() });
    beginProcessing();
    setProgressSteps([]);
    const requestEpoch = useGraphStore.getState().sessionEpoch;
    const requestSteps = [];

    try {
      const conversationMessages = historyForLLM(chatMessages);
      conversationMessages.push({ role: 'user', content: msg });

      const response = await api.sendChatMessage(conversationMessages, null, {
        conversationId: chatConversationId,
        onProgress: (step) => {
          if (!isStaleSessionEpoch(requestEpoch)) {
            requestSteps.push(step);
            setProgressSteps([...requestSteps]);
          }
        },
        federationDepth,
        expertAgentId:
          activeExperts.length > 0 ? activeExperts[activeExperts.length - 1] : undefined,
        collectionShortName,
      });
      if (isStaleSessionEpoch(requestEpoch)) return;
      addChatMessage({
        role: 'assistant',
        content: response.content,
        pendingActions: response.pending_actions,
        untrustedContentUsed: response.untrusted_content_used,
        progressSteps: requestSteps,
        timestamp: new Date(),
      });
    } catch (err) {
      console.error(err);
    } finally {
      setIsProcessing(false);
    }
  };

  const handleConfirmDelete = async (deleteConfirmation) => {
    const msg = t('chat.confirm_delete');
    addChatMessage({ role: 'user', content: msg, timestamp: new Date() });
    beginProcessing();
    setProgressSteps([]);
    const requestEpoch = useGraphStore.getState().sessionEpoch;
    const requestSteps = [];

    try {
      const conversationMessages = historyForLLM(chatMessages);
      conversationMessages.push({ role: 'user', content: msg });

      const response = await api.sendChatMessage(conversationMessages, null, {
        conversationId: chatConversationId,
        onProgress: (step) => {
          if (!isStaleSessionEpoch(requestEpoch)) {
            requestSteps.push(step);
            setProgressSteps([...requestSteps]);
          }
        },
        federationDepth,
        expertAgentId:
          activeExperts.length > 0 ? activeExperts[activeExperts.length - 1] : undefined,
        collectionShortName,
      });

      if (isStaleSessionEpoch(requestEpoch)) return;

      addChatMessage({
        role: 'assistant',
        content: response.content,
        pendingActions: response.pending_actions,
        untrustedContentUsed: response.untrusted_content_used,
        timestamp: new Date(),
        progressSteps: requestSteps,
        toolUsed: response.toolUsed,
      });

      if (deleteConfirmation.node_ids) {
        publishMembership('nodes_removed', [...new Set(deleteConfirmation.node_ids)]);
      }
    } catch (err) {
      if (isStaleSessionEpoch(requestEpoch)) return;
      addChatMessage({
        role: 'assistant',
        content: t('chat.error_prefix', { message: err.message }),
        displayOnly: true,
        progressSteps: requestSteps,
        timestamp: new Date(),
      });
    } finally {
      setIsProcessing(false);
    }
  };

  const handleCancelDelete = () => {
    addChatMessage({
      role: 'assistant',
      content: t('chat.delete_cancelled'),
      displayOnly: true,
      timestamp: new Date(),
    });
  };

  const handleSubmitForm = async (messageId, answers) => {
    if (isProcessing) return;

    updateChatMessage(messageId, { formSubmitted: true });

    const readable = answers
      .map((a) => `- ${a.label || a.field_id}: ${formatAnswerValue(a.value)}`)
      .join('\n');
    const llmContent =
      `[Form answers submitted]\n${readable}\n\n` +
      `Structured answers to store with save_collection_response: ${JSON.stringify(answers)}`;

    // Persist llmContent on the message so the structured payload (not just the
    // human-readable summary) survives into later turns' history — matching the
    // kiosk, and keeping the answers aggregatable if the save is deferred.
    addChatMessage({ role: 'user', content: readable, llmContent, timestamp: new Date() });
    beginProcessing();
    setProgressSteps([]);
    const requestEpoch = useGraphStore.getState().sessionEpoch;
    const requestSteps = [];

    try {
      const conversationMessages = historyForLLM(chatMessages);
      conversationMessages.push({ role: 'user', content: llmContent });

      const response = await api.sendChatMessage(conversationMessages, null, {
        conversationId: chatConversationId,
        onProgress: (step) => {
          if (!isStaleSessionEpoch(requestEpoch)) {
            requestSteps.push(step);
            setProgressSteps([...requestSteps]);
          }
        },
        federationDepth,
        expertAgentId:
          activeExperts.length > 0 ? activeExperts[activeExperts.length - 1] : undefined,
        collectionShortName,
        // The server holds a clear or replace of a view with content for the
        // user's confirmation; it knows the view has content only from this.
        visibleNodeIds: nodes.map((n) => n.id),
      });

      if (isStaleSessionEpoch(requestEpoch)) return;

      addChatMessage({
        role: 'assistant',
        content: response.content,
        pendingActions: response.pending_actions,
        untrustedContentUsed: response.untrusted_content_used,
        timestamp: new Date(),
        progressSteps: requestSteps,
        toolUsed: response.toolUsed,
        form: formFromResponse(response),
      });
      await applyToolResultSideEffects(response.toolResult);
    } catch (err) {
      if (isStaleSessionEpoch(requestEpoch)) return;
      addChatMessage({
        role: 'assistant',
        content: t('chat.error_prefix', { message: err.message }),
        displayOnly: true,
        progressSteps: requestSteps,
        timestamp: new Date(),
      });
      setError(err.message);
    } finally {
      setIsProcessing(false);
    }
  };

  // Summarize selected nodes — skill nodes and regular nodes are split so the UI
  // can show skill nodes as active "persona" chips separate from the node-type chips.
  const selectionSummary = useMemo(() => {
    if (!selectedGraphNodes || selectedGraphNodes.length === 0) return null;

    const skillNodes = selectedGraphNodes.filter(isSkillNode);
    const regularNodes = selectedGraphNodes.filter((n) => !isSkillNode(n));

    const byType = {};
    for (const node of regularNodes) {
      const type = node.type || node.nodeType || 'Unknown';
      if (!byType[type]) byType[type] = [];
      byType[type].push(node);
    }

    return {
      total: selectedGraphNodes.length,
      skillNodes: skillNodes.map((n) => ({ id: n.id, name: n.name || n.label || '?' })),
      regularCount: regularNodes.length,
      types: Object.entries(byType).map(([type, nodes]) => ({
        type,
        count: nodes.length,
        color: getNodeColor(type),
        names: nodes.map((n) => n.name || n.label || '?').slice(0, 3),
      })),
    };
  }, [selectedGraphNodes]);

  // Build temporary system context from selected Skill nodes.
  // Injected as a skills_override after the base system prompt so it has
  // recency precedence over the base instructions.
  const buildSkillsContext = () => {
    const skillNodes = (selectedGraphNodes || []).filter(isSkillNode);
    if (skillNodes.length === 0) return null;

    const parts = [
      'ACTIVE SKILL INSTRUCTIONS — YOU MUST APPLY THESE TO THIS RESPONSE:',
      'The user has selected the following skills. These instructions OVERRIDE your default behavior and style for this response. Apply them precisely.',
    ];
    for (const node of skillNodes) {
      const name = node.name || node.label || '?';
      const description = node.description || '';
      const content = node.metadata?.content || '';
      const whenToUse = node.metadata?.when_to_use || '';

      let block = `<skill name="${name}">`;
      if (content) {
        // content is the primary SKILL.md body — use it directly as instructions
        block += `\n${content}`;
      } else {
        // Fall back to description/when_to_use as imperative instructions
        if (description) block += `\nInstruction: ${description}`;
        if (whenToUse) block += `\nApply when: ${whenToUse}`;
      }
      block += '\n</skill>';
      parts.push(block);
    }
    parts.push('END OF SKILL INSTRUCTIONS. Apply the above to your entire response.');
    return parts.join('\n\n');
  };

  // Build context string for selected non-Skill nodes to append to the user message.
  const buildSelectionContext = () => {
    const regularNodes = (selectedGraphNodes || []).filter((n) => !isSkillNode(n));
    if (regularNodes.length === 0) return '';

    let context = '\n\n[Selected nodes in the visualization:]\n';
    let charCount = context.length;

    for (const node of regularNodes) {
      const type = node.type || node.nodeType || 'Unknown';
      const name = node.name || node.label || '?';
      const id = node.id || '';
      const desc = node.description || '';
      const summary = node.summary || '';
      const tags = (node.tags || []).join(', ');
      const identifier = node.identifier || node.metadata?.identifier || '';

      let nodeStr = `- ${type}: "${name}" (ID: ${id})`;
      if (summary) nodeStr += `\n  Summary: ${summary}`;
      if (desc) nodeStr += `\n  Description: ${desc}`;
      if (tags) nodeStr += `\n  Tags: ${tags}`;
      if (identifier) nodeStr += `\n  Identifier/URL: ${identifier}`;
      nodeStr += '\n';

      if (charCount + nodeStr.length > MAX_SELECTION_CONTEXT_CHARS) {
        const remaining = regularNodes.length - regularNodes.indexOf(node);
        context += `\n(... and ${remaining} more selected nodes, truncated for brevity. Use get_node_details with the IDs above to get more information.)\n`;
        break;
      }

      context += nodeStr;
      charCount += nodeStr.length;
    }

    return context;
  };

  const formatTime = (timestamp) => {
    if (!timestamp) return '';
    const date = new Date(timestamp);
    const locale = language === 'sv' ? 'sv-SE' : 'en-US';
    return date.toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit' });
  };

  // Minimized state — the sheet variant is mounted (inside BottomSheet) only
  // while chatPanelOpen is true, and the mobile bottom nav's Chat slot is the
  // equivalent affordance while closed, so it has no minimized bar of its own.
  if (!chatPanelOpen) {
    if (isSheet) return null;
    return (
      <div className="chat-panel-minimized" onClick={toggleChatPanel}>
        <ChatDotsFill size={18} className="chat-panel-minimized-icon" />
        <span className="chat-panel-minimized-text">Graph assistant</span>
      </div>
    );
  }

  // Expanded state
  return (
    <div
      className={
        isSheet ? 'chat-panel-sheet' : `chat-panel-floating${!showMinimap ? ' minimap-hidden' : ''}`
      }
      id="guide-target-chat"
    >
      {!isSheet && (
        <div className="chat-header">
          <div className="chat-header-left" onClick={toggleChatPanel} style={{ cursor: 'pointer' }}>
            <ChatDotsFill size={16} />
            <h3>Graph assistant</h3>
            {effectiveMaxDepth > 1 && (
              <span
                className="chat-depth-indicator"
                title={t('federation.depth_indicator_tooltip')}
              >
                {t('federation.depth_indicator', {
                  current: federationDepth,
                  max: effectiveMaxDepth,
                })}
              </span>
            )}
          </div>
          <button
            className="chat-collapse-button"
            onClick={toggleChatPanel}
            title={t('chat.minimize')}
            aria-label={t('chat.minimize')}
          >
            <ChevronRight size={18} />
          </button>
        </div>
      )}

      <div className="chat-messages">
        {!chatMessages.some(
          (m) => m.id !== 'welcome' && !m.expertJoinNotification && !m.historyOnly
        ) && (
          <div className="chat-suggestions">
            {[1, 2, 3].map((number) => (
              <button
                key={number}
                type="button"
                onClick={() => setInputValue(t(`chat.suggestion_${number}`))}
              >
                {t(`chat.suggestion_${number}`)}
              </button>
            ))}
          </div>
        )}
        {chatMessages
          .filter((m) => !m.expertJoinNotification && !m.historyOnly)
          .map((msg, idx) => (
            <div
              key={msg.id || idx}
              className={`chat-message ${msg.role}${msg.role === 'expert' ? ' expert-message' : ''}${msg.isSystemEvent ? ' expert-system-event' : ''}`}
              style={
                msg.role === 'expert'
                  ? { '--expert-color': msg.expertColor || 'var(--co-slate-65b)' }
                  : undefined
              }
            >
              {msg.role === 'expert' && !msg.isSystemEvent && (
                <div className="expert-message-header">
                  <Robot size={11} style={{ color: msg.expertColor }} />
                  <span className="expert-message-name" style={{ color: msg.expertColor }}>
                    {msg.expertName}
                  </span>
                </div>
              )}
              <div className="message-content">
                {msg.role === 'assistant' || msg.role === 'expert' ? (
                  <MarkdownMessage>{msg.content}</MarkdownMessage>
                ) : (
                  msg.content
                )}

                {msg.undoActivityIds?.length > 0 && onUndoActivity && (
                  <ChatUndoLink activityIds={msg.undoActivityIds} onUndo={onUndoActivity} />
                )}

                {msg.role === 'user' && msg.activeSkillCount > 0 && (
                  <div className="message-skill-tag">
                    <Mortarboard size={10} />
                    {msg.activeSkillNames.join(', ')}
                  </div>
                )}

                {msg.role === 'user' && msg === chatMessages.at(-1) && isProcessing && (
                  <div className="message-loading">
                    <div className="loading-dots">
                      <span></span>
                      <span></span>
                      <span></span>
                    </div>
                    <span className="loading-text">{t('chat.processing')}</span>
                  </div>
                )}

                {/* A reply's tool steps stay collapsed; only a running request's
                    steps show open, as its progress. */}
                {msg.progressSteps?.length > 0 && (
                  <details className="chat-progress-log">
                    <summary>
                      {t('chat.progress_summary', { count: msg.progressSteps.length })}
                    </summary>
                    {renderProgressSteps(msg.progressSteps, false)}
                  </details>
                )}
                {!msg.progressSteps &&
                  isProcessing &&
                  msg === chatMessages.at(-1) &&
                  progressSteps.length > 0 &&
                  renderProgressSteps(progressSteps, true)}

                {msg.proposal && (
                  <div className="proposal-card">
                    <h4>{t('proposal.title')}</h4>
                    <div className="proposal-details">
                      <p>
                        <strong>{t('proposal.type')}</strong> {msg.proposal.node.type}
                      </p>
                      <p>
                        <strong>{t('proposal.name')}</strong> {msg.proposal.node.name}
                      </p>
                      <p>
                        <strong>{t('proposal.description')}</strong> {msg.proposal.node.description}
                      </p>
                      {msg.proposal.node.communities?.length > 0 && (
                        <p>
                          <strong>Communities:</strong> {msg.proposal.node.communities.join(', ')}
                        </p>
                      )}
                    </div>

                    {msg.proposal.similar_nodes?.length > 0 && (
                      <div className="similar-nodes-warning">
                        <p>
                          <strong>{t('proposal.similar_found')}</strong>
                        </p>
                        <ul>
                          {msg.proposal.similar_nodes.map((sim, i) => {
                            const percent = similarityPercent(sim);
                            return (
                              <li key={i}>
                                {sim.node?.name || sim.name}
                                {percent !== null && (
                                  <span className="similar-node-score">
                                    {' '}
                                    ({t('proposal.similar_match', { percent })})
                                  </span>
                                )}
                              </li>
                            );
                          })}
                        </ul>
                      </div>
                    )}

                    <div className="proposal-actions">
                      <button
                        className="approve-button"
                        onClick={() => handleApproveProposal(msg.proposal)}
                        disabled={isProcessing}
                      >
                        {t('proposal.approve')}
                      </button>
                      <button
                        className="reject-button"
                        onClick={() => handleRejectProposal(msg.proposal)}
                        disabled={isProcessing}
                      >
                        {t('proposal.reject')}
                      </button>
                    </div>
                  </div>
                )}

                {msg.deleteConfirmation && (
                  <div className="delete-card">
                    <h4>{t('delete_confirmation.title')}</h4>
                    <div className="proposal-details">
                      <p>
                        <strong>{t('delete_confirmation.nodes_to_delete')}</strong>
                      </p>
                      <ul>
                        {msg.deleteConfirmation.nodes_to_delete?.map((node, i) => (
                          <li key={i}>
                            {node.name} ({node.type})
                          </li>
                        ))}
                      </ul>
                      <p>
                        <strong>{t('delete_confirmation.affected_edges')}</strong>{' '}
                        {msg.deleteConfirmation.affected_edges?.length || 0}
                      </p>
                    </div>

                    <div className="similar-nodes-warning">
                      <p>
                        <strong>{t('delete_confirmation.warning')}</strong>
                      </p>
                    </div>

                    <div className="proposal-actions">
                      <button
                        className="reject-button"
                        onClick={() => handleConfirmDelete(msg.deleteConfirmation)}
                        disabled={isProcessing}
                      >
                        {t('delete_confirmation.confirm')}
                      </button>
                      <button
                        className="approve-button"
                        onClick={handleCancelDelete}
                        disabled={isProcessing}
                      >
                        {t('delete_confirmation.cancel')}
                      </button>
                    </div>
                  </div>
                )}

                {msg.untrustedContentUsed && (
                  <div className="message-untrusted-notice">{t('chat.untrusted_content_used')}</div>
                )}

                {msg.pendingActions?.map((action) => (
                  <PendingActionCard
                    key={action.token}
                    action={action}
                    conversationId={chatConversationId}
                    disabled={isProcessing}
                    onConfirmed={applyToolResultSideEffects}
                    onSettled={(settled) => settlePendingAction(msg.id, action.token, settled)}
                  />
                ))}

                {msg.form && (
                  <CollectionForm
                    form={msg.form}
                    submitted={!!msg.formSubmitted}
                    disabled={isProcessing}
                    onSubmit={(answers) => handleSubmitForm(msg.id, answers)}
                    labels={{
                      submit: t('chat.form_submit'),
                      submitted: t('chat.form_submitted'),
                      requiredHint: t('chat.form_required'),
                    }}
                  />
                )}
              </div>
              <div className="message-timestamp">{formatTime(msg.timestamp)}</div>
            </div>
          ))}
        <div ref={messagesEndRef} />
      </div>

      {error && <div className="chat-error">{error}</div>}

      <div className="chat-input-container">
        {selectionSummary && (
          <div className="selection-indicator">
            <div className="selection-indicator-content">
              {selectionSummary.skillNodes.length > 0 && (
                <div
                  className={`skill-nodes-indicator${selectionSummary.regularCount > 0 ? ' has-regular-nodes' : ''}`}
                >
                  <Mortarboard size={11} className="skill-nodes-icon" />
                  <span className="skill-nodes-label">Skills active:</span>
                  {selectionSummary.skillNodes.map((skill) => (
                    <span key={skill.id} className="skill-node-chip">
                      {skill.name}
                    </span>
                  ))}
                </div>
              )}
              {selectionSummary.regularCount > 0 && (
                <>
                  <span className="selection-indicator-label">
                    {t(
                      selectionSummary.regularCount === 1
                        ? 'chat.selected_nodes_one'
                        : 'chat.selected_nodes',
                      { count: selectionSummary.regularCount }
                    )}
                  </span>
                  <div className="selection-indicator-types">
                    {selectionSummary.types.map(({ type, count, color, names }) => (
                      <span key={type} className="selection-type-chip" title={names.join(', ')}>
                        <span className="selection-type-dot" style={{ backgroundColor: color }} />
                        {type} ({count})
                      </span>
                    ))}
                  </div>
                </>
              )}
            </div>
            <button
              className="selection-clear-button"
              onClick={clearSelectedGraphNodes}
              title={t('chat.clear_selection')}
              aria-label={t('chat.clear_selection')}
            >
              <XCircleFill size={14} />
            </button>
          </div>
        )}

        {uploadedFile && (
          <div className="file-indicator">
            <div className="file-info">
              <span className="file-icon">📄</span>
              <span className="file-name">{uploadedFile.filename}</span>
              <span className="file-size">({Math.round(uploadedFile.text.length / 1024)} KB)</span>
            </div>
            <button
              className="remove-file-button"
              onClick={handleRemoveFile}
              title={t('chat.remove_file')}
              aria-label={t('chat.remove_file')}
            >
              &times;
            </button>
          </div>
        )}

        <CommandBoxHint />
        <ChatComposer
          ref={composerRef}
          value={inputValue}
          onChange={setInputValue}
          onSend={handleSend}
          onFocus={requestCloseMenus}
          placeholder={
            uploadedFile
              ? t('chat.placeholder_with_file')
              : selectionSummary?.skillNodes?.length > 0
                ? `Skill${selectionSummary.skillNodes.length > 1 ? 's' : ''} active: ${selectionSummary.skillNodes.map((s) => s.name).join(', ')} — ask a question...`
                : selectionSummary
                  ? t('chat.placeholder_with_selection')
                  : t('chat.placeholder')
          }
          disabled={isProcessing}
        />

        {availableExperts.length > 0 && (
          <div className="expert-row">
            {activeExperts.length > 0 && (
              <div className="active-experts-indicator">
                <Robot size={11} className="active-experts-icon" />
                <span className="active-experts-label">
                  {activeExperts.map((id) => {
                    const agent = availableExperts.find((a) => a.id === id);
                    if (!agent) return null;
                    const name = language === 'sv' ? agent.name : agent.name_en || agent.name;
                    return (
                      <span
                        key={id}
                        className="active-expert-chip"
                        style={{ borderColor: agent.color }}
                      >
                        <span
                          className="active-expert-dot"
                          style={{ backgroundColor: agent.color }}
                        />
                        {name}
                      </span>
                    );
                  })}
                </span>
              </div>
            )}

            <ExpertAgentSelector disabled={isProcessing} />
          </div>
        )}
        <div className="button-row">
          {modelProfiles.length > 0 && (
            <select
              className="model-profile-select"
              aria-label={t('chat.model_profile')}
              value={selectedModelProfileId || ''}
              onChange={(e) => setSelectedModelProfileId(e.target.value || null)}
              disabled={isProcessing || !modelProfileSelectionEnabled}
              title={
                modelProfileSelectionEnabled
                  ? t('chat.model_profile')
                  : t('chat.model_profile_selection_disabled')
              }
            >
              {modelProfiles.map((profile) => (
                <option key={profile.id} value={profile.id}>
                  {profile.name || profile.id}
                  {profile.default ? ' (default)' : ''}
                </option>
              ))}
            </select>
          )}
          <input
            type="file"
            ref={fileInputRef}
            onChange={handleFileUpload}
            style={{ display: 'none' }}
            accept=".pdf,.docx,.doc,.txt"
          />
          <button
            className="chat-upload-button"
            onClick={() => fileInputRef.current?.click()}
            disabled={isUploading || isProcessing}
            title={t('chat.upload_tooltip')}
          >
            {isUploading ? t('chat.uploading') : t('chat.upload')}
          </button>
          <button
            className="chat-new-conversation-button"
            onClick={() => clearChatMessages(t, language)}
            disabled={isProcessing}
            title={t('chat.new_conversation_tooltip')}
          >
            <ChatSquare size={16} aria-hidden="true" />
            <Plus size={12} aria-hidden="true" /> {t('chat.new_conversation')}
          </button>
          <button
            className="chat-send-button"
            // Keeps focus (and an open suggestion list) in the composer.
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => composerRef.current.submit()}
            disabled={(!inputValue.trim() && !uploadedFile) || isProcessing}
          >
            {isProcessing
              ? t('chat.processing')
              : inputValue.startsWith('/')
                ? t('command_box.run')
                : t('chat.send')}
          </button>
        </div>
      </div>
    </div>
  );
}

export default ChatPanel;
