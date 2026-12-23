import { useState, useEffect, useLayoutEffect, useRef, useCallback } from 'react';
import { Search, BoxArrowUpRight } from 'react-bootstrap-icons';
import useGraphStore from '../store/graphStore';
import { resolveIcon, resolveColor } from './FloatingToolbar';
import { getSuggestedNodeTypes } from '../commands/appCommands';
import { searchVisibleNodeMatches } from '../commands/commandSuggestions';
import { showNodeOnCanvas } from '../utils/showNodeOnCanvas';
import './FloatingSearch.css';
import { useI18n } from '../i18n';
import { isFederatedNode, originGraphName } from '@community-graph/ui-graph-canvas';

function FloatingSearch({
  variant = 'floating',
  onTeleport,
  onCreateNode,
  allowAsk = true,
  placeholder,
}) {
  const { t, language } = useI18n();
  const {
    nodes: vizNodes,
    hiddenNodeIds,
    addNodesToVisualization,
    publishMembership,
    setFocusNodeId,
    federationDepth,
    stats,
    schema,
    guideSearchInput,
    clearGuideSearchInput,
    requestCloseMenus,
    llmAvailable,
    setChatPanelOpen,
    setGuideChatInput,
  } = useGraphStore();

  const [query, setQuery] = useState('');
  const [choosingType, setChoosingType] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [results, setResults] = useState([]);
  const [weakMatch, setWeakMatch] = useState(false);
  const [searchFailed, setSearchFailed] = useState(false);
  // The query Enter was pressed for before its results arrived; it searches at
  // once and selects the first result when they land.
  const [enterQuery, setEnterQuery] = useState(null);
  const [isLoading, setIsLoading] = useState(false);
  // The query whose results are rendered, so tests can wait on the applied outcome.
  const [resultsQuery, setResultsQuery] = useState(null);
  const [showDropdown, setShowDropdown] = useState(false);
  const [selectedIndex, setSelectedIndex] = useState(0);
  const inputRef = useRef(null);
  const containerRef = useRef(null);
  const debounceRef = useRef(null);
  const activeSearchRef = useRef(0);
  // The pending debounced search, so Enter can run it at once.
  const runSearchRef = useRef(null);
  const selectionRef = useRef(0);

  useLayoutEffect(() => {
    const search = containerRef.current;
<<<<<<< HEAD
    const header = document.querySelector('.floating-header');
    if (!search || !header || variant !== 'floating') return;
=======
    const header = document.querySelector('.floating-header-bar');
    if (!search || !header) return;
>>>>>>> origin/main

    let frame;
    const safeAreaProbe = document.createElement('div');
    safeAreaProbe.style.cssText =
      'position:fixed;visibility:hidden;pointer-events:none;padding-left:env(safe-area-inset-left);padding-right:env(safe-area-inset-right)';
    document.body.appendChild(safeAreaProbe);

    const applyMeasurement = () => {
      const headerRect = header.getBoundingClientRect();
      const viewportWidth = document.documentElement.clientWidth || window.innerWidth;
      const probeStyle = getComputedStyle(safeAreaProbe);
      const safeLeft = Number.parseFloat(probeStyle.paddingLeft) || 0;
      const safeRight = Number.parseFloat(probeStyle.paddingRight) || 0;
      const edgeGap = 16;
      const chromeGap = 12;
      const maximumWidth = 400;
      const leftEdge = safeLeft + edgeGap;
      const rightEdge = viewportWidth - safeRight - edgeGap;
      const centeredLeft = (viewportWidth - maximumWidth) / 2;
      const left = Math.max(leftEdge, centeredLeft, headerRect.right + chromeGap);
      const availableInlineWidth = rightEdge - left;
      const width = Math.max(0, Math.min(maximumWidth, availableInlineWidth));
      const drawer = document.querySelector(
        '.app.session-drawer-open:not(.is-mobile) .session-drawer.open'
      );
      const stacked = viewportWidth <= 600 || Boolean(drawer && availableInlineWidth < 260);
      const shouldCollapse = !stacked && !drawer && availableInlineWidth < 260;
      setCollapsed(shouldCollapse);
      // Expanded search never covers the staged indicator.
      const stagedRight =
        header.querySelector('[data-testid="write-mode-staged"]')?.getBoundingClientRect().right ||
        0;
      const expandedLeftEdge = Math.max(leftEdge, stagedRight ? stagedRight + chromeGap : 0);
      const collapsedWidth = expanded
        ? Math.max(0, Math.min(maximumWidth, rightEdge - expandedLeftEdge))
        : 44;
      const collapsedLeft = Math.max(expandedLeftEdge, rightEdge - collapsedWidth);
      const stackedLeft =
        viewportWidth > 600 && drawer
          ? Math.max(leftEdge, drawer.getBoundingClientRect().right + edgeGap)
          : leftEdge;
      const stackedWidth = Math.max(0, rightEdge - stackedLeft);

      search.dataset.stacked = String(stacked);
      search.style.setProperty(
        '--floating-search-left',
        `${Math.round(stacked ? stackedLeft : shouldCollapse ? collapsedLeft : left)}px`
      );
      search.style.setProperty(
        '--floating-search-width',
        `${Math.round(stacked ? stackedWidth : shouldCollapse ? collapsedWidth : width)}px`
      );
      search.style.setProperty('--floating-search-transform', 'translateX(0)');
      // Expanded from the icon, it stays on the header row and briefly covers the controls
      // after the staged indicator
      // rather than dropping below the row.
      search.style.zIndex = expanded && shouldCollapse ? '301' : '';
      search.style.setProperty('--floating-header-bottom', `${Math.ceil(headerRect.bottom)}px`);
    };
    const measure = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(applyMeasurement);
    };
    let positionTransitionActive = false;
    const measurePositionTransition = () => {
      if (!positionTransitionActive) return;
      applyMeasurement();
      frame = requestAnimationFrame(measurePositionTransition);
    };
    const handleTransitionRun = (event) => {
      if (event.propertyName !== 'left') return;
      positionTransitionActive = true;
      cancelAnimationFrame(frame);
      measurePositionTransition();
    };
    const handleTransitionEnd = (event) => {
      if (event.propertyName && event.propertyName !== 'left') return;
      positionTransitionActive = false;
      measure();
    };
    const handleTransitionCancel = (event) => {
      if (event.propertyName && event.propertyName !== 'left') return;
      positionTransitionActive = false;
      cancelAnimationFrame(frame);
    };

    const resizeObserver = new ResizeObserver(measure);
    resizeObserver.observe(header);
    const mutationObserver = new MutationObserver(measure);
    mutationObserver.observe(header, { childList: true, subtree: true, characterData: true });
    window.addEventListener('resize', measure);
    window.visualViewport?.addEventListener('resize', measure);
    header.addEventListener('transitionrun', handleTransitionRun);
    header.addEventListener('transitionend', handleTransitionEnd);
    header.addEventListener('transitioncancel', handleTransitionCancel);
    applyMeasurement();

    return () => {
      cancelAnimationFrame(frame);
      resizeObserver.disconnect();
      mutationObserver.disconnect();
      safeAreaProbe.remove();
      window.removeEventListener('resize', measure);
      window.visualViewport?.removeEventListener('resize', measure);
      positionTransitionActive = false;
      header.removeEventListener('transitionrun', handleTransitionRun);
      header.removeEventListener('transitionend', handleTransitionEnd);
      header.removeEventListener('transitioncancel', handleTransitionCancel);
    };
  }, [expanded, variant]);

  const getTypeLabel = useCallback(
    (nodeType) => {
      const labels = schema?.node_types?.[nodeType]?.labels;
      if (labels && language && labels[language]) {
        return labels[language];
      }
      return nodeType;
    },
    [schema, language]
  );

  const graphDisplayNames = stats?.federation?.graph_display_names || {};
  const showGraphPrefix = Boolean(stats?.federation?.search_has_multiple_graphs);
  const effectiveMaxDepth = Math.max(1, stats?.federation?.max_selectable_depth || 1);

  const getResultLabel = useCallback(
    (node) => {
      if (!showGraphPrefix) {
        return node.name;
      }

      // Same reader the canvas context menu uses to decide what is federated,
      // so one node cannot be labelled by one rule here and acted on by another
      // there.
      const graphName = originGraphName(node, {
        graphDisplayNames,
        localLabel: t('floating_search.local_graph'),
      });

      return `${graphName}: ${node.name}`;
    },
    [graphDisplayNames, showGraphPrefix, t]
  );

  // Debounced search
  useEffect(() => {
    if (query.trim().length < 2) {
      runSearchRef.current = null;
      activeSearchRef.current += 1;
      setResults([]);
      setResultsQuery(null);
      setShowDropdown(false);
      setIsLoading(false);
      return;
    }

    // Set when the query or depth changes, so a response that settles afterwards
    // cannot repopulate results the user has already typed past or cleared.
    let cancelled = false;
    const run = async () => {
      clearTimeout(debounceRef.current);
      runSearchRef.current = null;
      const searchId = activeSearchRef.current + 1;
      activeSearchRef.current = searchId;
      setIsLoading(true);
      try {
        const { nodes, weak } = await searchVisibleNodeMatches(query, {
          limit: 10,
          federationDepth,
          typeLabel: getTypeLabel,
        });
        if (cancelled || activeSearchRef.current !== searchId) return;
        setResults(nodes);
        setWeakMatch(weak);
        setSearchFailed(false);
        setResultsQuery(query);
        // Nothing is highlighted among weak matches, so Enter never picks one.
        setSelectedIndex(weak ? -1 : 0);
        setShowDropdown(true);
      } catch (err) {
        if (cancelled || activeSearchRef.current !== searchId) return;
        console.error('Search error:', err);
        setResults([]);
        setWeakMatch(false);
        setSearchFailed(true);
        setResultsQuery(query);
        setShowDropdown(true);
      } finally {
        if (!cancelled && activeSearchRef.current === searchId) {
          setIsLoading(false);
        }
      }
    };
    runSearchRef.current = run;
    clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(run, 300);

    return () => {
      cancelled = true;
      runSearchRef.current = null;
      clearTimeout(debounceRef.current);
    };
  }, [query, federationDepth, getTypeLabel]);

  // Click outside to close
  useEffect(() => {
    const handleClickOutside = (e) => {
      if (containerRef.current && !containerRef.current.contains(e.target)) {
        setShowDropdown(false);
        setExpanded(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  // Global keyboard shortcut: / to focus search
  useEffect(() => {
    if (variant === 'empty') return;
    const handleGlobalKey = (e) => {
      if (e.key === '/' || (e.shiftKey && e.key === '7')) {
        const tag = e.target.tagName;
        if (tag === 'INPUT' || tag === 'TEXTAREA' || e.target.isContentEditable) return;
        e.preventDefault();
        setExpanded(true);
        requestAnimationFrame(() => inputRef.current?.focus());
      }
    };
    document.addEventListener('keydown', handleGlobalKey);
    return () => document.removeEventListener('keydown', handleGlobalKey);
  }, [variant]);

  // Guide: animate typing into search input
  useEffect(() => {
    if (variant === 'empty' || !guideSearchInput) return;
    const { text, animated } = guideSearchInput;
    clearGuideSearchInput();

    if (!animated) {
      setQuery(text);
      return;
    }

    let i = 0;
    setQuery('');
    const interval = setInterval(() => {
      i++;
      setQuery(text.slice(0, i));
      if (i >= text.length) clearInterval(interval);
    }, 30);
    return () => clearInterval(interval);
  }, [guideSearchInput]); // eslint-disable-line react-hooks/exhaustive-deps

  const selectResult = useCallback(
    async (node) => {
      const selectionId = selectionRef.current + 1;
      selectionRef.current = selectionId;
      await showNodeOnCanvas(
        node,
        {
          nodes: vizNodes,
          hiddenNodeIds,
          addNodesToVisualization,
          publishMembership,
          setFocusNodeId,
        },
        () => selectionRef.current === selectionId
      );
      if (selectionRef.current !== selectionId) return;

      setQuery('');
      setResults([]);
      setResultsQuery(null);
      setShowDropdown(false);
    },
    [vizNodes, hiddenNodeIds, addNodesToVisualization, publishMembership, setFocusNodeId]
  );

  // Enter pressed before the results arrived: pick the first one once they do,
  // unless they are all weak, where the list and hint let the user choose.
  useEffect(() => {
    if (enterQuery === null || isLoading || resultsQuery !== enterQuery) return;
    setEnterQuery(null);
    if (results.length > 0 && !weakMatch) {
      const first =
        results.find(
          (node) => vizNodes.some((n) => n.id === node.id) && !hiddenNodeIds.includes(node.id)
        ) || results[0];
      selectResult(first);
    }
  }, [
    enterQuery,
    isLoading,
    resultsQuery,
    results,
    weakMatch,
    selectResult,
    vizNodes,
    hiddenNodeIds,
  ]);

  const orderedResults = [...results].sort((a, b) => {
    const inView = (node) =>
      vizNodes.some((n) => n.id === node.id) && !hiddenNodeIds.includes(node.id);
    return Number(inView(b)) - Number(inView(a));
  });
  const types = getSuggestedNodeTypes(schema, language);
  const actions = [
    ...(onCreateNode && types.length
      ? [
          {
            id: 'create',
            run: () => {
              setChoosingType(true);
              setSelectedIndex(0);
            },
          },
        ]
      : []),
    ...(llmAvailable && allowAsk
      ? [
          {
            id: 'ask',
            run: () => {
              setGuideChatInput({
                text: query.startsWith('/') ? ` ${query}` : query,
                animated: false,
                auto_send: false,
              });
              setChatPanelOpen(true);
              setShowDropdown(false);
            },
          },
        ]
      : []),
  ];
  const handleKeyDown = (e) => {
    if (choosingType) {
      if (e.key === 'Escape') {
        e.preventDefault();
        setChoosingType(false);
        setSelectedIndex(orderedResults.length);
      } else if (e.key === 'ArrowDown') {
        e.preventDefault();
        setSelectedIndex((i) => Math.min(i + 1, types.length - 1));
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        setSelectedIndex((i) => Math.max(i - 1, 0));
      } else if (e.key === 'Enter' && types[selectedIndex]) {
        e.preventDefault();
        onCreateNode(types[selectedIndex].id, query);
        setChoosingType(false);
        setShowDropdown(false);
      }
      return;
    }
    if (e.key === 'Enter') {
      e.preventDefault();
      if (query.trim().length < 2) return;
      if (resultsQuery !== query || isLoading) {
        setEnterQuery(query);
        runSearchRef.current?.();
      } else if (showDropdown && orderedResults[selectedIndex]) {
        selectResult(orderedResults[selectedIndex]);
      } else if (showDropdown && actions[selectedIndex - orderedResults.length]) {
        actions[selectedIndex - orderedResults.length].run();
      } else {
        setShowDropdown(true);
      }
      return;
    }
    if (!showDropdown) return;

    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setSelectedIndex((prev) => Math.min(prev + 1, orderedResults.length + actions.length - 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setSelectedIndex((prev) => Math.max(prev - 1, 0));
    } else if (e.key === 'Escape') {
      setShowDropdown(false);
      setQuery('');
      inputRef.current?.blur();
    }
  };

  const showHint = (weakMatch || searchFailed) && resultsQuery === query && !isLoading;

  return (
    <div
      className={`floating-search${variant !== 'floating' ? ' floating-search--sheet' : ''}${collapsed ? ' is-collapsed' : ''}${expanded ? ' is-expanded' : ''}`}
      id={variant === 'empty' ? undefined : 'guide-target-search'}
      ref={containerRef}
      data-results-query={resultsQuery ?? undefined}
    >
      {collapsed && !expanded && variant !== 'sheet' && (
        <button
          className="floating-search-expand"
          aria-label={t('floating_search.aria_label')}
          onClick={() => {
            setExpanded(true);
            requestAnimationFrame(() => inputRef.current?.focus());
          }}
        >
          <Search size={18} />
        </button>
      )}
      <div className="floating-search-bar">
        <Search size={18} className="floating-search-icon" aria-hidden="true" />
        <input
          ref={inputRef}
          type="text"
          className="floating-search-input"
          placeholder={placeholder || t('floating_search.placeholder')}
          aria-label={t('floating_search.aria_label')}
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setChoosingType(false);
            setEnterQuery(null);
          }}
          onKeyDown={(e) => {
            handleKeyDown(e);
            if (e.key === 'Escape') setExpanded(false);
          }}
          onFocus={() => {
            requestCloseMenus();
            if (resultsQuery !== null) setShowDropdown(true);
          }}
        />
        {isLoading && <div className="floating-search-spinner" />}
      </div>
      {effectiveMaxDepth > 1 && (
        <div
          className="floating-search-depth-indicator"
          title={t('federation.depth_indicator_tooltip')}
        >
          {t('federation.depth_indicator', { current: federationDepth, max: effectiveMaxDepth })}
        </div>
      )}

      {showDropdown && (results.length > 0 || showHint || actions.length > 0) && (
        <div className="floating-search-dropdown">
          {showHint && (
            <div className="floating-search-hint" role="status">
              {t(
                searchFailed
                  ? 'floating_search.search_failed'
                  : llmAvailable && allowAsk
                    ? 'floating_search.no_close_matches'
                    : 'floating_search.no_close_matches_without_assistant'
              )}
            </div>
          )}
          {!choosingType &&
            orderedResults.map((node, index) => {
              const Icon = resolveIcon(node.type, schema);
              const color = resolveColor(node.type, schema);
              const isInViz =
                vizNodes.some((n) => n.id === node.id) && !hiddenNodeIds.includes(node.id);

              // A result owned by another graph gets a second, explicit action
              // beside the ordinary one, so selecting the result still brings it
              // onto this canvas and only the teleport button leaves for the
              // source graph. The row is a wrapper rather than one button
              // because a button cannot nest inside another button.
              const canTeleport = Boolean(onTeleport) && isFederatedNode(node);

              return (
                <div key={node.id}>
                  {(index === 0 ||
                    (vizNodes.some((n) => n.id === orderedResults[index - 1].id) &&
                      !hiddenNodeIds.includes(orderedResults[index - 1].id)) !== isInViz) && (
                    <div className="floating-search-group">
                      {t(isInViz ? 'floating_search.on_canvas' : 'floating_search.in_graph')}
                    </div>
                  )}
                  <div className="floating-search-result-row">
                    <button
                      className={`floating-search-result ${index === selectedIndex ? 'selected' : ''}`}
                      onClick={() => selectResult(node)}
                      onMouseEnter={() => setSelectedIndex(index)}
                    >
                      <span
                        className="floating-search-result-dot"
                        style={{ backgroundColor: color }}
                      />
                      {Icon && <Icon size={14} style={{ color, flexShrink: 0 }} />}
                      <span className="floating-search-result-name">{getResultLabel(node)}</span>
                      <span className="floating-search-result-type">{getTypeLabel(node.type)}</span>
                      {isInViz && (
                        <span className="floating-search-result-badge">
                          {t('floating_search.in_view_badge')}
                        </span>
                      )}
                    </button>
                    {canTeleport && (
                      <button
                        className="floating-search-result-teleport"
                        title={t('federation.teleport_action_tooltip')}
                        aria-label={t('federation.teleport_action')}
                        onClick={() => onTeleport(node.id, node, { searchQuery: query })}
                      >
                        <BoxArrowUpRight size={13} aria-hidden="true" />
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          {!choosingType &&
            actions.map((action, index) => (
              <button
                key={action.id}
                className={`floating-search-result ${orderedResults.length + index === selectedIndex ? 'selected' : ''}`}
                onMouseEnter={() => setSelectedIndex(orderedResults.length + index)}
                onClick={action.run}
              >
                {t(`floating_search.${action.id}`)}
              </button>
            ))}
          {choosingType && (
            <div className="floating-search-types" aria-label={t('floating_search.choose_type')}>
              {types.map((type) => (
                <button
                  key={type.id}
                  className={`floating-search-result ${types.indexOf(type) === selectedIndex ? 'selected' : ''}`}
                  onMouseEnter={() => setSelectedIndex(types.indexOf(type))}
                  onClick={() => {
                    onCreateNode(type.id, query);
                    setChoosingType(false);
                    setShowDropdown(false);
                  }}
                >
                  {type.label}
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export default FloatingSearch;
