import { useCallback, useEffect, useRef, useState } from 'react';
import useGraphStore from '../store/graphStore';
import { useI18n } from '../i18n';
import * as api from '../services/api';
import { positionNewNodes } from '@community-graph/ui-graph-canvas';
import GuideBox, { useGuidePlacement } from './GuideBox';
import './GuideOverlay.css';

// All step types that trigger an async action before (or instead of) showing a tooltip
const ACTIONABLE_TYPES = [
  'search_nodes',
  'create_node',
  'delete_node',
  'show_node_detail',
  'update_node',
  'create_edge',
  'delete_edge',
  'clear_visualization',
  'clear',
  'focus_node',
  'fill_chat_input',
  'fill_search_input',
  'minimize_chat',
  'maximize_chat',
  'toggle_chat',
];

function GuideOverlay() {
  const { guide, advanceGuide, stopGuide, setGuideStepInput } = useGraphStore();
  const { t, language } = useI18n();

  const [inputValue, setInputValue] = useState('');
  const [actionError, setActionError] = useState(null);
  const tooltipRef = useRef(null);
  const inputRef = useRef(null);

  const { isActive, activeGuide, currentStepIndex, isExecutingAction } = guide;
  const steps = activeGuide?.steps || [];
  const currentStep = steps[currentStepIndex];
  const isLastStep = currentStepIndex >= steps.length - 1;

  const stepText =
    language === 'sv' && currentStep?.text_sv ? currentStep.text_sv : currentStep?.text || '';
  const inputLabel =
    language === 'sv' && currentStep?.input_label_sv
      ? currentStep.input_label_sv
      : currentStep?.input_label || '';
  const inputPlaceholder =
    language === 'sv' && currentStep?.input_placeholder_sv
      ? currentStep.input_placeholder_sv
      : currentStep?.input_placeholder || '';

  // Re-measured once a step's action has run: it may have put the node there.
  const { placement, ring } = useGuidePlacement(
    currentStep?.target || 'center',
    `${currentStepIndex}:${isExecutingAction}`,
    isActive && !!currentStep
  );

  // Focus tooltip div on each non-input step for keyboard navigation
  useEffect(() => {
    if (!isActive || !currentStep || currentStep.type === 'input') return;
    tooltipRef.current?.focus();
  }, [isActive, currentStepIndex, currentStep]);

  // Reset input and error when step changes
  useEffect(() => {
    setInputValue('');
    setActionError(null);
  }, [currentStepIndex]);

  // Focus input field on input steps
  useEffect(() => {
    if (!isActive || currentStep?.type !== 'input') return;
    const timer = setTimeout(() => inputRef.current?.focus(), 50);
    return () => clearTimeout(timer);
  }, [isActive, currentStep?.type, currentStepIndex]);

  // Execute action steps — reads live store state to avoid stale closures;
  // uses a cancelled flag to suppress async callbacks after guide is stopped or step changes.
  useEffect(() => {
    if (!isActive || !currentStep) return;

    const action =
      currentStep.action || (ACTIONABLE_TYPES.includes(currentStep.type) ? currentStep.type : null);
    if (!action) return;

    let cancelled = false;

    const executeAction = async () => {
      const store = useGraphStore.getState();
      store.setGuideExecutingAction(true);
      setActionError(null);

      try {
        // ── Node search ──────────────────────────────────────────────────
        if (action === 'search_nodes') {
          const result = await api.searchGraph(currentStep.query || '', {
            nodeTypes: currentStep.node_type ? [currentStep.node_type] : undefined,
            limit: 30,
          });
          if (!cancelled && result.nodes?.length > 0) {
            const s = useGraphStore.getState();
            const allEdges = [...s.edges, ...(result.edges || [])];
            s.publishMembership(
              'nodes_added',
              result.nodes.map((n) => n.id),
              {
                nodes: positionNewNodes(result.nodes, s.nodes, allEdges),
                edges: result.edges || [],
              }
            );
          }

          // ── Node CRUD ────────────────────────────────────────────────────
        } else if (action === 'create_node') {
          const nodeType = currentStep.node_type;
          const nodeData = currentStep.node_data || {};
          const result = await api.addNodes([{ type: nodeType, ...nodeData }], []);
          if (!cancelled && result.added_node_ids?.length > 0) {
            const nodeWithId = { type: nodeType, ...nodeData, id: result.added_node_ids[0] };
            const s = useGraphStore.getState();
            s.publishMembership('nodes_added', [nodeWithId.id], {
              nodes: positionNewNodes([nodeWithId], s.nodes, s.edges),
            });
          }
        } else if (action === 'update_node') {
          const nodeId = currentStep.node_id;
          const updates = currentStep.node_data || {};
          if (nodeId && !cancelled) {
            await api.updateNode(nodeId, updates);
            if (!cancelled) {
              const s = useGraphStore.getState();
              const updatedNodes = s.nodes.map((n) => (n.id === nodeId ? { ...n, ...updates } : n));
              s.updateVisualization(updatedNodes, s.edges);
            }
          }
        } else if (action === 'delete_node') {
          const nodeId = currentStep.node_id;
          if (nodeId && !cancelled) {
            await api.deleteNodes([nodeId], true);
            if (!cancelled) {
              useGraphStore.getState().publishMembership('nodes_removed', [nodeId]);
            }
          }
        } else if (action === 'show_node_detail') {
          const nodeId = currentStep.node_id;
          if (nodeId && !cancelled) {
            const result = await api.getNodeDetails(nodeId);
            if (!cancelled && result.success) {
              useGraphStore.getState().setDetailNode({ id: nodeId, data: result.node });
            }
          }

          // ── Edge CRUD ────────────────────────────────────────────────────
        } else if (action === 'create_edge') {
          const result = await api.addEdge(currentStep.source_id, currentStep.target_id, {
            type: currentStep.edge_type,
            label: currentStep.edge_label,
          });
          if (!cancelled && result.success && result.edge) {
            useGraphStore.getState().addNodesToVisualization([], [result.edge]);
          }
        } else if (action === 'delete_edge') {
          const edgeId = currentStep.edge_id;
          if (edgeId && !cancelled) {
            await api.deleteEdge(edgeId);
            if (!cancelled) useGraphStore.getState().removeEdge(edgeId);
          }

          // ── Visualization control ─────────────────────────────────────────
        } else if (action === 'clear_visualization' || action === 'clear') {
          if (!cancelled) {
            useGraphStore.getState().clearVisualization({ keepNodes: true });
            useGraphStore.getState().publishMembership('nodes_replaced', []);
          }
        } else if (action === 'focus_node') {
          const nodeId = currentStep.node_id;
          if (!cancelled && nodeId) useGraphStore.getState().setFocusNodeId(nodeId);

          // ── UI fill actions ───────────────────────────────────────────────
        } else if (action === 'fill_chat_input') {
          if (!cancelled) {
            useGraphStore.getState().setGuideChatInput({
              text: currentStep.query || currentStep.fill_text || '',
              animated: currentStep.animated !== false,
              auto_send: currentStep.auto_send === true,
            });
          }
        } else if (action === 'fill_search_input') {
          if (!cancelled) {
            useGraphStore.getState().setGuideSearchInput({
              text: currentStep.query || currentStep.fill_text || '',
              animated: currentStep.animated !== false,
            });
          }

          // ── Chat panel ────────────────────────────────────────────────────
        } else if (action === 'minimize_chat') {
          if (!cancelled) useGraphStore.getState().setChatPanelOpenTransient(false);
        } else if (action === 'maximize_chat') {
          if (!cancelled) useGraphStore.getState().setChatPanelOpenTransient(true);
        } else if (action === 'toggle_chat') {
          // Deliberately the transient setter, not toggleChatPanel: a scripted
          // tour step is staging the panel, not the visitor stating a real
          // preference, and must not persist over their actual choice.
          if (!cancelled) useGraphStore.getState().toggleChatPanelTransient();
        }
      } catch (err) {
        console.error('[GuideOverlay] Action error:', err);
        if (!cancelled) setActionError(err.message);
      } finally {
        if (!cancelled) useGraphStore.getState().setGuideExecutingAction(false);
      }
    };

    executeAction();
    return () => {
      cancelled = true;
    };
  }, [currentStepIndex, isActive]); // eslint-disable-line react-hooks/exhaustive-deps

  const handleNext = useCallback(() => {
    if (currentStep?.type === 'input' && currentStep.store_as) {
      setGuideStepInput(currentStep.store_as, inputValue);
    }
    advanceGuide();
  }, [currentStep, inputValue, setGuideStepInput, advanceGuide]);

  const handleKeyDown = useCallback(
    (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        handleNext();
      } else if (e.key === 'Escape') {
        stopGuide();
      }
    },
    [handleNext, stopGuide]
  );

  if (!isActive || !activeGuide || !currentStep) return null;

  const guideName =
    language === 'sv' && activeGuide.name_sv ? activeGuide.name_sv : activeGuide.name || '';

  const pick = (en, sv) => (language === 'sv' && sv ? sv : en || '');

  return (
    <>
      <div className="guide-backdrop" aria-hidden="true" />
      <GuideBox
        ref={tooltipRef}
        placement={placement}
        ring={ring}
        ariaLabel={guideName || t('guide.title')}
        title={pick(currentStep.title, currentStep.title_sv)}
        busy={isExecutingAction}
        error={actionError}
        current={currentStepIndex + 1}
        total={steps.length}
        nextLabel={isLastStep ? t('guide.close') : t('guide.next')}
        onNext={handleNext}
        nextDisabled={isExecutingAction}
        exitLabel={t('guide.stop')}
        onExit={stopGuide}
        onKeyDown={handleKeyDown}
      >
        <p className="guide-text">{stepText}</p>
        {currentStep.type === 'input' && (
          <div className="guide-input-wrap">
            {inputLabel && (
              <label className="guide-input-label" htmlFor="guide-input">
                {inputLabel}
              </label>
            )}
            <input
              id="guide-input"
              ref={inputRef}
              className="guide-input"
              type="text"
              value={inputValue}
              placeholder={inputPlaceholder}
              onChange={(e) => setInputValue(e.target.value)}
            />
          </div>
        )}
      </GuideBox>
    </>
  );
}

export default GuideOverlay;
