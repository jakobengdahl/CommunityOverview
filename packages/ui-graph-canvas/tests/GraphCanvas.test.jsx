// covers: packages/ui-graph-canvas/src/components/GraphCanvas.jsx
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, act } from '@testing-library/react';
import { GraphCanvas } from '../src/index';
import { contrastRatio, nodeShapeAreaValues } from '../src/utils/nodeShapes';
import { readFileSync } from 'node:fs';
import { URL as NodeURL } from 'node:url';
import { resolveTokens } from '../../../scripts/check_literal_colors.mjs';

vi.mock('../src/utils/nodeShapes', async (importOriginal) => {
  const actual = await importOriginal();
  return { ...actual, nodeShapeAreaValues: vi.fn(actual.nodeShapeAreaValues) };
});

const hoisted = vi.hoisted(() => ({
  onNodesChange: null,
  selectionOnChange: null,
  flowProps: null,
  fitView: vi.fn(),
  fitBounds: vi.fn(),
  getViewport: vi.fn(() => ({ x: 0, y: 0, zoom: 1 })),
  setViewport: vi.fn(),
}));

vi.mock('reactflow', () => {
  const MockFlowView = ({
    children,
    nodes,
    edges,
    onEdgeContextMenu,
    onEdgeDoubleClick,
    onNodeContextMenu,
  }) => (
    <div data-testid="react-flow" className="react-flow">
      <div data-testid="nodes">
        {nodes?.map((node) => (
          <div
            key={node.id}
            data-testid={`node-${node.id}`}
            className={node.className}
            aria-label={node.ariaLabel}
            data-shape-base={node.geometry?.base}
            onContextMenu={(event) => onNodeContextMenu?.(event, node)}
          >
            {node.data?.label}
          </div>
        ))}
      </div>
      <div data-testid="edges">
        {edges?.map((edge) => (
          <div
            key={edge.id}
            data-testid={`edge-${edge.id}`}
            className={`react-flow__edge${edge.className ? ` ${edge.className}` : ''}`}
            data-animated={String(!!edge.animated)}
            data-stroke={edge.style?.stroke ?? ''}
            data-stroke-width={String(edge.style?.strokeWidth ?? '')}
            data-stroke-opacity={String(edge.style?.strokeOpacity ?? '')}
            data-edge-opacity-var={String(edge.style?.['--edge-opacity'] ?? '')}
            data-marker-end={edge.markerEnd ? String(edge.markerEnd.type) : ''}
            data-marker-start={edge.markerStart ? String(edge.markerStart.type) : ''}
            data-label-fill={edge.labelStyle?.fill ?? ''}
            onContextMenu={(event) => onEdgeContextMenu?.(event, edge)}
            onDoubleClick={(event) => onEdgeDoubleClick?.(event, edge)}
          >
            {edge.label || edge.type}
          </div>
        ))}
      </div>
      {children}
    </div>
  );

  const MockReactFlow = (props) => {
    hoisted.flowProps = props;
    return MockFlowView(props);
  };

  return {
    default: MockReactFlow,
    ReactFlow: MockReactFlow,
    ReactFlowProvider: ({ children }) => <div>{children}</div>,
    useNodesState: (initialNodes) => {
      if (!hoisted.onNodesChange) hoisted.onNodesChange = vi.fn();
      return [initialNodes || [], vi.fn(), hoisted.onNodesChange];
    },
    useEdgesState: (initialEdges) => [initialEdges || [], vi.fn(), vi.fn()],
    useReactFlow: () => ({
      fitView: hoisted.fitView,
      fitBounds: hoisted.fitBounds,
      getViewport: hoisted.getViewport,
      setViewport: hoisted.setViewport,
      getNodes: () => [],
      getEdges: () => [],
      setNodes: vi.fn(),
      setEdges: vi.fn(),
      screenToFlowPosition: () => ({ x: 0, y: 0 }),
      setCenter: vi.fn(),
    }),
    useOnSelectionChange: ({ onChange }) => {
      hoisted.selectionOnChange = onChange;
    },
    Background: () => <div data-testid="background" />,
    Controls: () => <div data-testid="controls" />,
    MiniMap: () => <div data-testid="minimap" />,
    SelectionMode: { Partial: 'partial' },
    Handle: ({ type }) => <div data-testid={`handle-${type}`} />,
    Position: { Top: 'top', Bottom: 'bottom', Left: 'left', Right: 'right' },
    MarkerType: { ArrowClosed: 'arrowclosed', Arrow: 'arrow' },
  };
});

const sampleNodes = [
  { id: 'node-1', name: 'Node 1', type: 'Actor', description: 'a' },
  { id: 'node-2', name: 'Node 2', type: 'Initiative', description: 'b' },
];

const sampleEdges = [{ id: 'edge-1', source: 'node-1', target: 'node-2', type: 'RELATES_TO' }];

describe('GraphCanvas', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  describe('teleport gate (task-federated-graph-teleport)', () => {
    // The provenance gate is GraphCanvas's decision to hand the handler down;
    // ContextMenus only sees whether it got one. A regression that passes
    // onTeleportToSourceGraph unconditionally would offer "Open in source
    // graph" on every local node, so the gate needs a test at this level.
    const localNode = { id: 'local-1', name: 'Local', type: 'Actor', metadata: {} };
    const federatedNode = {
      id: 'federated::esam-main::remote-1',
      name: 'Remote',
      type: 'Actor',
      metadata: { origin_graph_id: 'esam-main', origin_graph_name: 'eSam' },
    };

    function openMenuOn(nodeId, nodes, props = {}) {
      render(<GraphCanvas nodes={nodes} edges={[]} {...props} />);
      fireEvent.contextMenu(screen.getByTestId(`node-${nodeId}`));
    }

    it('offers the action on a node another graph owns', () => {
      openMenuOn('federated::esam-main::remote-1', [federatedNode], {
        onTeleportToSourceGraph: vi.fn(),
      });

      expect(screen.getByRole('button', { name: /open in source graph/i })).toBeTruthy();
    });

    it('withholds the action on a node this graph owns', () => {
      openMenuOn('local-1', [localNode], { onTeleportToSourceGraph: vi.fn() });

      expect(screen.queryByRole('button', { name: /open in source graph/i })).toBeNull();
    });

    it('withholds the action when the host supplies no handler', () => {
      openMenuOn('federated::esam-main::remote-1', [federatedNode]);

      expect(screen.queryByRole('button', { name: /open in source graph/i })).toBeNull();
    });

    it('calls the host handler with the node id and its data', () => {
      const onTeleportToSourceGraph = vi.fn();
      openMenuOn('federated::esam-main::remote-1', [federatedNode], {
        onTeleportToSourceGraph,
      });

      fireEvent.click(screen.getByRole('button', { name: /open in source graph/i }));

      expect(onTeleportToSourceGraph).toHaveBeenCalledTimes(1);
      expect(onTeleportToSourceGraph.mock.calls[0][0]).toBe('federated::esam-main::remote-1');
      expect(onTeleportToSourceGraph.mock.calls[0][1].metadata.origin_graph_id).toBe('esam-main');
    });

    it('uses the host label when one is supplied', () => {
      openMenuOn('federated::esam-main::remote-1', [federatedNode], {
        onTeleportToSourceGraph: vi.fn(),
        contextMenuLabels: { openInSourceGraph: 'Oppna i kallgrafen' },
      });

      expect(screen.getByRole('button', { name: /oppna i kallgrafen/i })).toBeTruthy();
    });
  });

  it('resolves a configured type shape onto its nodes and leaves other types on the card', () => {
    const schema = {
      node_shapes: {
        risk: {
          version: 1,
          base: 'triangle-down',
          scale: 1.5,
          placement: 'bottom',
          areas: { first: 'name', second: 'risk_level', third: null },
        },
      },
      node_types: { Risk: { shape: 'risk', fields: ['risk_level'] }, Actor: { shape: 'risk' } },
    };
    const canvas = (savedShapes) => (
      <GraphCanvas
        nodes={[
          { id: 'r1', name: 'Supply delay', type: 'Risk', risk_level: 'high' },
          { id: 'r2', name: 'Saved', type: 'Risk' },
          { id: 'a1', name: 'Agency', type: 'Actor' },
        ]}
        edges={[]}
        schema={schema}
        savedShapes={savedShapes}
        shapeOverrides={{ r2: { ref: 'saved:flat' } }}
        // A session type default outranks the configured one.
        typeShapes={{ Actor: { builtin: true } }}
      />
    );
    const flat = { ...schema.node_shapes.risk, base: 'rectangle-flat', placement: 'middle-centre' };
    const fetch = vi.fn();
    vi.stubGlobal('fetch', fetch);
    const { rerender } = render(canvas({ flat: { name: 'Flat', definition: flat, revision: 1 } }));
    const risk = screen.getByTestId('node-r1');
    expect(risk.dataset.shapeBase).toBe('triangle-down');
    expect(risk.className).toBe('graph-shaped-flow-node');
    expect(risk.getAttribute('aria-label')).toBe('Risk, Supply delay, high');
    const actor = screen.getByTestId('node-a1');
    expect(actor.dataset.shapeBase).toBeUndefined();
    expect(actor.getAttribute('aria-label')).toBeNull();
    expect(screen.getByTestId('node-r2').dataset.shapeBase).toBe('rectangle-flat');
    // A deleted library entry falls back to the card, not the configured type shape.
    rerender(canvas({}));
    expect(screen.getByTestId('node-r2').dataset.shapeBase).toBeUndefined();
    // Area texts come from the loaded nodes: a shaped node never fetches.
    vi.unstubAllGlobals();
    expect(fetch).not.toHaveBeenCalled();
  });

  it('resolves a node look once across overlay changes and again when shape selections change', () => {
    const risk = {
      version: 1,
      base: 'triangle-down',
      scale: 1,
      placement: 'bottom',
      areas: { first: 'name', second: 'risk_level', third: null },
    };
    const schema = {
      node_shapes: { risk },
      node_types: { Risk: { shape: 'risk', fields: ['risk_level'] } },
    };
    const nodes = [{ id: 'r1', name: 'Supply delay', type: 'Risk', risk_level: 'high' }];
    const flat = { ...risk, base: 'rectangle-flat', placement: 'middle-centre' };
    const savedShapes = { flat: { name: 'Flat', definition: flat, revision: 1 } };
    const canvas = (props) => (
      <GraphCanvas nodes={nodes} edges={[]} schema={schema} savedShapes={savedShapes} {...props} />
    );
    nodeShapeAreaValues.mockClear();
    const { rerender } = render(canvas({}));
    const node = () => screen.getByTestId('node-r1');
    rerender(
      canvas({ highlightedNodeIds: ['r1'], nodeMarks: { r1: { color: '#f00', label: 'Watch' } } })
    );
    expect(node().getAttribute('aria-label')).toBe('Risk, Supply delay, high, Watch');
    rerender(canvas({ dimmedNodeIds: ['r1'] }));
    expect(node().getAttribute('aria-label')).toBe('Risk, Supply delay, high');
    expect(nodeShapeAreaValues).toHaveBeenCalledTimes(1);
    rerender(canvas({ typeShapes: { Risk: { ref: 'saved:flat' } } }));
    expect(node().dataset.shapeBase).toBe('rectangle-flat');
    expect(nodeShapeAreaValues).toHaveBeenCalledTimes(2);
  });

  it('renders graph container and react-flow', () => {
    render(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} />);
    expect(screen.getByTestId('react-flow')).toBeInTheDocument();
    expect(document.querySelector('.graph-canvas-container')).toBeInTheDocument();
  });

  it('shows depth selector when multiple levels exist', () => {
    render(
      <GraphCanvas
        nodes={sampleNodes}
        edges={sampleEdges}
        federationDepth={1}
        federationDepthLevels={[1, 3, 5]}
      />
    );

    expect(screen.getByLabelText('Federated search depth selector')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '1' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '3' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '5' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '2' })).not.toBeInTheDocument();
  });

  it('hides depth selector when only one level exists', () => {
    render(
      <GraphCanvas
        nodes={sampleNodes}
        edges={sampleEdges}
        federationDepth={1}
        federationDepthLevels={[1]}
      />
    );

    expect(screen.queryByLabelText('Federated search depth selector')).not.toBeInTheDocument();
  });

  it('renders edges without visual metadata using the default look', () => {
    render(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} />);
    const edge = screen.getByTestId('edge-edge-1');
    expect(edge).toHaveAttribute('data-stroke', 'currentColor');
    expect(edge).toHaveAttribute('data-stroke-width', '2');
    expect(edge).toHaveAttribute('data-animated', 'false');
    expect(edge).toHaveAttribute('data-marker-end', '');
    expect(edge).toHaveAttribute('data-marker-start', '');
    expect(edge.className).toBe('react-flow__edge');
  });

  // task-session-focus-dimming-controls: a dimmed edge's opacity must reach
  // the rendered edge both as a plain inline style (the non-animated case)
  // and as the `--edge-opacity` custom property the rf-edge-pulse keyframe
  // reads via calc() — a CSS animation overrides a plain inline style for
  // the property it drives, so without this second copy an animated edge's
  // dim/edge-intensity opacity would be silently cancelled by its own pulse.
  it('carries the resolved edge opacity both as stroke-opacity and as --edge-opacity', () => {
    render(
      <GraphCanvas
        nodes={sampleNodes}
        edges={sampleEdges}
        edgeIntensity={0.6}
        dimmedEdgeIds={['edge-1']}
      />
    );
    const edge = screen.getByTestId('edge-edge-1');
    // Dimmed at intensity 0.6 caps at the dimmed ceiling (0.25).
    expect(edge).toHaveAttribute('data-stroke-opacity', '0.25');
    expect(edge).toHaveAttribute('data-edge-opacity-var', '0.25');
  });

  it('renders a non-dimmed edge at the plain edge-intensity baseline', () => {
    render(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} edgeIntensity={0.6} />);
    const edge = screen.getByTestId('edge-edge-1');
    expect(edge).toHaveAttribute('data-stroke-opacity', '0.6');
    expect(edge).toHaveAttribute('data-edge-opacity-var', '0.6');
  });

  it('forgets the hovered node once it leaves the canvas, so a re-added node is not lit', () => {
    const { rerender } = render(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} />);
    const hoverStore = () => hoisted.flowProps.edgeTypes.floating({}).props.hoveredNodes;
    act(() => hoisted.flowProps.onNodeMouseEnter(null, { id: 'node-2' }));
    expect(hoverStore().get()).toBe('node-2');

    rerender(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} hiddenNodeIds={['node-2']} />);
    rerender(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} />);

    expect(hoverStore().get()).toBeNull();
  });

  // Endpoint-presence contract behind edge recovery on reload: when a load hands
  // the canvas resolved nodes and their edges together, the visibleEdges filter
  // must keep every edge whose *both* endpoints are present and drop an edge that
  // references an absent node (you cannot draw a half-edge). A filter too strict
  // would drop valid edges when a session is reloaded; one too loose would leave
  // dangling edges. This pins the by-endpoint-presence contract both ways. (The
  // reload glue that feeds resolved edges here is covered in useSharedSession.test.)
  it('renders edges between present nodes and drops edges with an absent endpoint', () => {
    render(
      <GraphCanvas
        nodes={sampleNodes}
        edges={[
          { id: 'edge-present', source: 'node-1', target: 'node-2', type: 'RELATES_TO' },
          { id: 'edge-dangling', source: 'node-2', target: 'node-absent', type: 'RELATES_TO' },
        ]}
      />
    );
    expect(screen.getByTestId('edge-edge-present')).toBeInTheDocument();
    expect(screen.queryByTestId('edge-edge-dangling')).not.toBeInTheDocument();
  });

  // Regression: reloading a session with more than LAZY_LOAD_THRESHOLD (200)
  // nodes renders only the first INITIAL_LOAD_COUNT (100) in order, and
  // visibleEdges drops every edge whose other endpoint sits in the un-loaded
  // remainder. Those edges used to vanish silently. The lazy-load banner must
  // now disclose how many connections from loaded nodes are hidden, counting
  // only real (non-dangling) edges that would reappear on "Load More".
  it('discloses connections hidden by the lazy-load slice on a >200-node reload', () => {
    const manyNodes = Array.from({ length: 250 }, (_, i) => ({
      id: `node-${i}`,
      name: `Node ${i}`,
      type: 'Actor',
    }));
    const edges = [
      // both endpoints in the loaded slice -> drawn, not counted as hidden
      { id: 'edge-loaded', source: 'node-0', target: 'node-1', type: 'RELATES_TO' },
      // source loaded, target in the un-loaded remainder -> dropped, counted
      { id: 'edge-crosses', source: 'node-0', target: 'node-200', type: 'RELATES_TO' },
      // both endpoints un-loaded -> dropped, not counted (no visible end)
      { id: 'edge-offscreen', source: 'node-210', target: 'node-220', type: 'RELATES_TO' },
    ];

    render(<GraphCanvas nodes={manyNodes} edges={edges} />);

    expect(screen.getByTestId('edge-edge-loaded')).toBeInTheDocument();
    expect(screen.queryByTestId('edge-edge-crosses')).not.toBeInTheDocument();
    expect(screen.queryByTestId('edge-edge-offscreen')).not.toBeInTheDocument();

    expect(screen.getByText('Showing 100 of 250 nodes')).toBeInTheDocument();
    expect(
      screen.getByText(
        '1 connections to nodes not yet loaded are hidden — Load More to reveal them'
      )
    ).toBeInTheDocument();
  });

  it('reflects edge visual metadata onto the rendered React Flow edge', () => {
    const styledEdges = [
      {
        id: 'edge-1',
        source: 'node-1',
        target: 'node-2',
        type: 'RELATES_TO',
        metadata: {
          color: '#ff8800',
          thickness: 5,
          direction: 'both',
          arrow: 'open',
          animated: true,
        },
      },
    ];
    render(<GraphCanvas nodes={sampleNodes} edges={styledEdges} />);
    const edge = screen.getByTestId('edge-edge-1');
    expect(edge).toHaveAttribute('data-stroke', '#ff8800');
    expect(edge).toHaveAttribute('data-stroke-width', '5');
    expect(edge).toHaveAttribute('data-animated', 'true');
    expect(edge).toHaveAttribute('data-marker-end', 'arrow');
    expect(edge).toHaveAttribute('data-marker-start', 'arrow');
    expect(edge.className).toContain('rf-edge-pulse');
  });

  it("shows an edge's label over its type and double-click edits the domain edge", () => {
    const onEditEdge = vi.fn();
    const labelled = [{ ...sampleEdges[0], label: 'funds' }];
    render(<GraphCanvas nodes={sampleNodes} edges={labelled} onEditEdge={onEditEdge} />);
    const edge = screen.getByTestId('edge-edge-1');
    expect(edge.textContent).toBe('funds');
    fireEvent.doubleClick(edge);
    expect(onEditEdge).toHaveBeenCalledWith(
      'edge-1',
      expect.objectContaining({ type: 'RELATES_TO', label: 'funds' })
    );
  });

  it("draws an edge's type, staged or not, legible at rest on the canvas in every theme", () => {
    const staged = { ...sampleEdges[0], id: 'edge-2', source: 'node-2', target: 'node-1' };
    render(
      <GraphCanvas
        nodes={sampleNodes}
        edges={[{ ...sampleEdges[0], label: '  ' }, staged]}
        stagedStates={{ nodes: {}, edges: { 'edge-2': 'created' } }}
      />
    );
    const edge = screen.getByTestId('edge-edge-1');
    expect(edge.textContent).toBe('RELATES_TO');
    // An inline fill would pin the colour to one theme over the CSS below.
    expect(edge.dataset.labelFill).toBe('');
    const stagedEdge = screen.getByTestId('edge-edge-2');
    expect(stagedEdge.dataset.labelFill).toBe('');
    expect(stagedEdge.classList.contains('staged-edge')).toBe(true);

    // Tokens resolve to their fallbacks, as the package renders on its own.
    const css = resolveTokens(
      readFileSync(new NodeURL('../src/components/GraphCanvas.css', import.meta.url), 'utf8'),
      new Map()
    );
    expect(css).toMatch(
      /\.staged-edge \.react-flow__edge-text \{\s*fill: var\(--graph-edge-label-staged\);/
    );
    const themes = [...css.matchAll(/\.graph-canvas-container[\w.-]* \{([^}]*)\}/g)]
      .map(([, body]) => body)
      .filter((body) => body.includes('--graph-edge-label-text'));
    const value = (body, prop) =>
      body.match(new RegExp(`${prop}: (#\\w+)`))[1].replace(/^#(\w)(\w)(\w)$/, '#$1$1$2$2$3$3');
    const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
    const blend = (fg, bg, alpha) =>
      `#${rgb(fg)
        .map((c, i) => Math.round(c * alpha + rgb(bg)[i] * (1 - alpha)))
        .map((c) => c.toString(16).padStart(2, '0'))
        .join('')}`;
    // Dark default, the light media query and both pinned themes.
    expect(themes).toHaveLength(5);
    // The explicit app theme is used with the web token palette, while the
    // other themes also work with the standalone package's fallbacks.
    const tokenCss = readFileSync(
      new NodeURL('../../../frontend/web/src/styles/tokens.css', import.meta.url),
      'utf8'
    );
    const lightBlock = tokenCss.match(/:root\[data-appearance='light'\]\s*\{([^}]*)\}/)[1];
    const palette = new Map(
      [...lightBlock.matchAll(/(--co-[\w-]+):\s*([^;]+);/g)].map(([, name, value]) => [name, value])
    );
    const original = readFileSync(
      new NodeURL('../src/components/GraphCanvas.css', import.meta.url),
      'utf8'
    );
    const explicit = original.match(
      /:where\(:root\[data-appearance='light'\]\) \.graph-canvas-container \{([^}]*)\}/
    )[1];
    themes[2] = resolveTokens(explicit, palette);
    // Status controls must not inherit a deployment's accent foreground.
    const statusRule = original.match(
      /:root\[data-appearance='light'\] \.graph-annotation-context-menu \.context-menu-delete:hover,\s*:root\[data-appearance='light'\] \.graph-group-context-menu \.context-menu-delete:hover,\s*:root\[data-appearance='light'\] \.graph-edit-button \{([^}]*)\}/
    )[1];
    const statusColors = [
      [
        'NoteNode.css',
        /\.graph-annotation-context-menu \.context-menu-delete:hover \{([^}]*)\}/,
        'background',
      ],
      [
        'GroupNode.css',
        /\.graph-group-context-menu \.context-menu-delete:hover \{([^}]*)\}/,
        'background',
      ],
      ['CustomNode.css', /\.graph-edit-button \{([^}]*)\}/, 'background-color'],
      ['CustomNode.css', /\.graph-edit-button:hover \{([^}]*)\}/, 'background-color'],
    ];
    for (const colors of [new Map(), new Map([...palette, ['--co-accent-contrast', '#000000']])]) {
      const foreground = value(resolveTokens(statusRule, colors), 'color');
      for (const [file, selector, property] of statusColors) {
        const source = readFileSync(
          new NodeURL(`../src/components/${file}`, import.meta.url),
          'utf8'
        );
        const background = value(resolveTokens(source.match(selector)[1], colors), property);
        expect(contrastRatio(foreground, background)).toBeGreaterThanOrEqual(4.5);
      }
    }
    for (const body of themes) {
      const canvas = value(body, 'background');
      expect(value(body, '--graph-edge-label-bg')).toBe(canvas);
      for (const prop of ['--graph-edge-label-text', '--graph-edge-label-staged']) {
        const text = blend(value(body, prop), canvas, 1);
        expect(contrastRatio(text, canvas)).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  it('suppresses text selection while modifier-clicking to multi-select', () => {
    render(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} />);
    const wrapper = screen.getByTestId('react-flow').parentElement;

    expect(document.body.classList.contains('graph-suppress-selection')).toBe(false);

    // Shift-click (multi-select) should suppress text selection on the body.
    fireEvent.mouseDown(wrapper, { button: 0, shiftKey: true });
    expect(document.body.classList.contains('graph-suppress-selection')).toBe(true);

    // Releasing the mouse lifts the suppression.
    fireEvent.mouseUp(document);
    expect(document.body.classList.contains('graph-suppress-selection')).toBe(false);
  });

  it('does not suppress text selection on a plain click', () => {
    render(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} />);
    const wrapper = screen.getByTestId('react-flow').parentElement;

    fireEvent.mouseDown(wrapper, { button: 0 });
    expect(document.body.classList.contains('graph-suppress-selection')).toBe(false);
  });

  it('suppresses text selection for a modifier-drag that starts outside the canvas wrapper, e.g. a floating overlay', () => {
    render(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} />);

    // A press on document.body itself stands in for a press that lands on
    // FloatingSearch/FloatingToolbar, which render as siblings of the canvas
    // wrapper (see App.jsx/DesktopShell.jsx) rather than inside it — a
    // listener scoped to the wrapper would never see this mousedown at all.
    fireEvent.mouseDown(document.body, { button: 0, ctrlKey: true });
    expect(document.body.classList.contains('graph-suppress-selection')).toBe(true);

    fireEvent.mouseUp(document);
    expect(document.body.classList.contains('graph-suppress-selection')).toBe(false);
  });

  it('suppresses text selection once the modifier is pressed after the drag has already started', () => {
    render(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} />);
    const wrapper = screen.getByTestId('react-flow').parentElement;

    // Button goes down first with no modifier — no suppression yet.
    fireEvent.mouseDown(wrapper, { button: 0 });
    expect(document.body.classList.contains('graph-suppress-selection')).toBe(false);

    // Ctrl is pressed mid-drag, while the button is still held.
    fireEvent.keyDown(document, { key: 'Control' });
    expect(document.body.classList.contains('graph-suppress-selection')).toBe(true);

    fireEvent.mouseUp(document);
    expect(document.body.classList.contains('graph-suppress-selection')).toBe(false);
  });

  it('does not suppress on a bare keydown when no mouse button is held', () => {
    render(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} />);

    fireEvent.keyDown(document, { key: 'Control' });
    expect(document.body.classList.contains('graph-suppress-selection')).toBe(false);
  });

  it('lifts suppression on window blur, covering the pointer-released-outside-the-window escape path', () => {
    render(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} />);
    const wrapper = screen.getByTestId('react-flow').parentElement;

    fireEvent.mouseDown(wrapper, { button: 0, ctrlKey: true });
    expect(document.body.classList.contains('graph-suppress-selection')).toBe(true);

    // No mouseup ever reaches the page when the button is released outside
    // the browser window — window 'blur' is the only signal available.
    fireEvent(window, new Event('blur'));
    expect(document.body.classList.contains('graph-suppress-selection')).toBe(false);
  });

  it('collapses an active <input>/<textarea> selection during a modifier-drag, not just window.getSelection()', () => {
    render(
      <div>
        <input defaultValue="Search graph..." data-testid="search-input" />
        <GraphCanvas nodes={sampleNodes} edges={sampleEdges} />
      </div>
    );
    const wrapper = screen.getByTestId('react-flow').parentElement;
    const input = screen.getByTestId('search-input');

    // Simulate the browser having selected text inside the input's value —
    // this lives in selectionStart/selectionEnd, not in document.Selection,
    // so window.getSelection().removeAllRanges() alone cannot clear it.
    input.focus();
    input.setSelectionRange(0, 6);
    expect(input.selectionStart).toBe(0);
    expect(input.selectionEnd).toBe(6);

    fireEvent.mouseDown(wrapper, { button: 0, ctrlKey: true });

    expect(input.selectionStart).toBe(input.selectionEnd);
  });

  it('calls onFederationDepthChange when level is clicked', () => {
    const onFederationDepthChange = vi.fn();

    render(
      <GraphCanvas
        nodes={sampleNodes}
        edges={sampleEdges}
        federationDepth={1}
        federationDepthLevels={[1, 3]}
        onFederationDepthChange={onFederationDepthChange}
      />
    );

    fireEvent.click(screen.getByRole('button', { name: '3' }));
    expect(onFederationDepthChange).toHaveBeenCalledWith(3);
  });

  it('calls onDeleteEdge from edge context menu when delete is clicked', () => {
    const onDeleteEdge = vi.fn();

    render(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} onDeleteEdge={onDeleteEdge} />);

    fireEvent.contextMenu(screen.getByTestId('edge-edge-1'));
    fireEvent.click(screen.getByRole('button', { name: /delete/i }));

    expect(onDeleteEdge).toHaveBeenCalledWith('edge-1');
  });

  it('lets you change an edge relationship type from its context menu', () => {
    const onSetEdgeType = vi.fn();
    const schema = {
      relationship_types: {
        RELATES_TO: { description: 'Relates to (general connection)' },
        BELONGS_TO: { description: 'Belongs to' },
      },
    };

    render(
      <GraphCanvas
        nodes={sampleNodes}
        edges={sampleEdges}
        schema={schema}
        onSetEdgeType={onSetEdgeType}
      />
    );

    fireEvent.contextMenu(screen.getByTestId('edge-edge-1'));

    // Types are grouped behind a "Change type" submenu instead of the root menu.
    fireEvent.click(screen.getByRole('button', { name: /^change type$/i }));

    // General connection is always offered and reflects the RELATES_TO edge.
    expect(screen.getByRole('button', { name: /general connection/i })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /^belongs_to$/i }));

    expect(onSetEdgeType).toHaveBeenCalledWith('edge-1', 'BELONGS_TO');
  });

  it('filters edge relationship types by source and target node type', () => {
    const schema = {
      relationship_types: {
        RELATES_TO: { description: 'Relates to' },
        WORKS_FOR: {
          description: 'Applies to Actor -> Initiative',
          source_types: ['Actor'],
          target_types: ['Initiative'],
        },
        IMPLEMENTS: {
          description: 'Wrong direction for this edge',
          source_types: ['Initiative'],
          target_types: ['Actor'],
        },
      },
    };

    render(
      <GraphCanvas
        nodes={sampleNodes}
        edges={sampleEdges}
        schema={schema}
        onSetEdgeType={vi.fn()}
      />
    );

    fireEvent.contextMenu(screen.getByTestId('edge-edge-1'));
    fireEvent.click(screen.getByRole('button', { name: /^change type$/i }));

    expect(screen.getByRole('button', { name: /^works_for$/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^implements$/i })).toBeNull();
  });

  it('resets an edge to a general connection from its context menu', () => {
    const onSetEdgeType = vi.fn();
    const schema = { relationship_types: { BELONGS_TO: { description: 'Belongs to' } } };

    render(
      <GraphCanvas
        nodes={sampleNodes}
        edges={[{ id: 'edge-1', source: 'node-1', target: 'node-2', type: 'BELONGS_TO' }]}
        schema={schema}
        onSetEdgeType={onSetEdgeType}
      />
    );

    fireEvent.contextMenu(screen.getByTestId('edge-edge-1'));
    fireEvent.click(screen.getByRole('button', { name: /^change type$/i }));
    fireEvent.click(screen.getByRole('button', { name: /general connection/i }));

    expect(onSetEdgeType).toHaveBeenCalledWith('edge-1', 'RELATES_TO');
  });

  it('reaches Node appearance and the full detail of a shaped node by keyboard', () => {
    const onAppearance = vi.fn();
    const onViewNodeHistory = vi.fn();
    const description = 'd'.repeat(300);
    render(
      <GraphCanvas
        nodes={[{ id: 'node-1', name: 'Node 1', type: 'Actor', description }]}
        edges={[]}
        schema={{
          node_shapes: {
            s: {
              version: 1,
              base: 'rectangle',
              scale: 1,
              placement: 'middle-centre',
              areas: { first: 'name', second: null, third: null },
            },
          },
          node_types: { Actor: { shape: 's' } },
        }}
        onAppearance={onAppearance}
        onViewNodeHistory={onViewNodeHistory}
      />
    );
    const node = screen.getByTestId('node-node-1');
    expect(node.dataset.shapeBase).toBe('rectangle');
    const openMenuFor = (name) => {
      // The canvas leaves Shift+F10 to the browser, which then fires
      // `contextmenu` at the focused wrapper, where React Flow binds the handler.
      expect(fireEvent.keyDown(node, { key: 'F10', shiftKey: true })).toBe(true);
      fireEvent.contextMenu(node, { clientX: 0, clientY: 0 });
      const item = screen.getByRole('button', { name });
      for (let i = 0; i < 20 && document.activeElement !== item; i++) {
        fireEvent.keyDown(document.activeElement, { key: 'ArrowDown' });
      }
      expect(document.activeElement).toBe(item);
      fireEvent.click(item);
    };

    openMenuFor('Node appearance');
    expect(onAppearance).toHaveBeenCalledWith('node-1');
    // The detail dialog gets the original node, not the clipped area text.
    openMenuFor(/view change history/i);
    expect(onViewNodeHistory.mock.calls[0][1].description).toBe(description);
  });

  it('read-only keeps expand but turns off every editing path, and frames the view', () => {
    vi.spyOn(globalThis, 'requestAnimationFrame').mockImplementation((cb) => {
      cb();
      return 1;
    });
    const onExpand = vi.fn();
    const props = {
      nodes: sampleNodes,
      edges: sampleEdges,
      onExpand,
      onEdit: vi.fn(),
      onDeleteMultiple: vi.fn(),
    };
    const { rerender } = render(<GraphCanvas {...props} />);
    expect(screen.getByTestId('annotation-toolbox')).toBeInTheDocument();
    fireEvent.contextMenu(screen.getByTestId('node-node-1'));
    // The node menu's Select submenu, always present while the menu is open.
    const sameType = { name: /^select$/i };
    expect(screen.getByRole('button', sameType)).toBeInTheDocument();
    hoisted.fitView.mockClear();

    rerender(<GraphCanvas {...props} readOnly />);
    expect(screen.queryByRole('button', sameType)).toBeNull();
    expect(hoisted.fitView).toHaveBeenCalledTimes(1);
    act(() => window.dispatchEvent(new Event('resize')));
    expect(hoisted.fitView).toHaveBeenCalledTimes(2);
    // A presented frame is what a resize reframes, not the whole view.
    const frame = { x: 5, y: 5, width: 100, height: 50 };
    rerender(<GraphCanvas {...props} readOnly presentationBounds={frame} />);
    act(() => window.dispatchEvent(new Event('resize')));
    expect(hoisted.fitView).toHaveBeenCalledTimes(2);
    expect(hoisted.fitBounds).toHaveBeenLastCalledWith(frame, expect.anything());

    const flow = hoisted.flowProps;
    expect(flow.nodesDraggable).toBe(false);
    expect(flow.nodesConnectable).toBe(false);
    expect(flow.onConnect).toBeUndefined();
    expect(flow.onDrop).toBeUndefined();
    expect(flow.nodes.every((n) => n.draggable === false)).toBe(true);
    const graphNode = flow.nodes.find((n) => n.id === 'node-1');
    expect(graphNode.data.onEdit).toBeNull();
    graphNode.data.onExpand();
    expect(onExpand).toHaveBeenCalledWith('node-1', expect.anything());

    fireEvent.contextMenu(screen.getByTestId('node-node-1'));
    expect(screen.queryByRole('button', sameType)).toBeNull();
    expect(screen.queryByTestId('annotation-toolbox')).toBeNull();
  });

  it('leaving read-only restores the viewport the user had before entering it', () => {
    const before = { x: 120, y: -40, zoom: 1.7 };
    hoisted.getViewport.mockReturnValue(before);
    hoisted.setViewport.mockClear();
    const props = { nodes: sampleNodes, edges: sampleEdges };
    const { rerender } = render(<GraphCanvas {...props} />);

    rerender(<GraphCanvas {...props} readOnly />);
    hoisted.getViewport.mockReturnValue({ x: 0, y: 0, zoom: 0.5 });
    expect(hoisted.setViewport).not.toHaveBeenCalled();

    rerender(<GraphCanvas {...props} />);
    expect(hoisted.setViewport).toHaveBeenCalledTimes(1);
    expect(hoisted.setViewport.mock.calls[0][0]).toEqual(before);
  });

  it('selects every node of the same type from a single node context menu', () => {
    render(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} />);

    fireEvent.contextMenu(screen.getByTestId('node-node-1'));
    fireEvent.click(screen.getByRole('button', { name: /^select$/i }));
    fireEvent.click(screen.getByRole('button', { name: /select all nodes of the same type/i }));

    // node-1 is an Actor, so it is selected while the Initiative node-2 is not.
    expect(hoisted.onNodesChange).toHaveBeenCalledWith(
      expect.arrayContaining([
        { id: 'node-1', type: 'select', selected: true },
        { id: 'node-2', type: 'select', selected: false },
      ])
    );
  });

  it('makes a focused node the sole selection only when focusSelect is set', () => {
    const { rerender } = render(
      <GraphCanvas nodes={sampleNodes} edges={sampleEdges} focusNodeId="node-2" />
    );
    expect(hoisted.onNodesChange).not.toHaveBeenCalled();

    rerender(
      <GraphCanvas nodes={sampleNodes} edges={sampleEdges} focusNodeId="node-2" focusSelect />
    );
    expect(hoisted.onNodesChange).toHaveBeenCalledWith([
      { id: 'node-2', type: 'select', selected: true },
    ]);
  });

  it('selects same-type nodes that were not part of the original selection', () => {
    const nodes = [
      { id: 'node-1', name: 'Actor 1', type: 'Actor' },
      { id: 'node-2', name: 'Initiative 1', type: 'Initiative' },
      { id: 'node-3', name: 'Actor 2', type: 'Actor' },
      { id: 'node-4', name: 'Theme 1', type: 'Theme' },
    ];

    render(<GraphCanvas nodes={nodes} edges={[]} />);

    // Right-clicking the one Actor should still select the other Actor (node-3).
    fireEvent.contextMenu(screen.getByTestId('node-node-1'));
    fireEvent.click(screen.getByRole('button', { name: /^select$/i }));
    fireEvent.click(screen.getByRole('button', { name: /select all nodes of the same type/i }));

    expect(hoisted.onNodesChange).toHaveBeenCalledWith(
      expect.arrayContaining([
        { id: 'node-1', type: 'select', selected: true },
        { id: 'node-2', type: 'select', selected: false },
        { id: 'node-3', type: 'select', selected: true },
        { id: 'node-4', type: 'select', selected: false },
      ])
    );
  });

  it('selects the union of all selected types from the multi-node context menu', () => {
    const nodes = [
      { id: 'node-1', name: 'Actor 1', type: 'Actor' },
      { id: 'node-2', name: 'Initiative 1', type: 'Initiative' },
      { id: 'node-3', name: 'Actor 2', type: 'Actor' },
      { id: 'node-4', name: 'Theme 1', type: 'Theme' },
    ];

    render(<GraphCanvas nodes={nodes} edges={[]} />);

    // Simulate a multi-selection spanning two types (Actor + Initiative).
    act(() => {
      hoisted.selectionOnChange({
        nodes: [
          { id: 'node-1', data: { nodeType: 'Actor' } },
          { id: 'node-2', data: { nodeType: 'Initiative' } },
        ],
        edges: [],
      });
    });

    // Right-clicking a node that is part of the multi-selection opens the multi menu.
    fireEvent.contextMenu(screen.getByTestId('node-node-1'));
    fireEvent.click(screen.getByRole('button', { name: /select all nodes of the same type/i }));

    // Every Actor and Initiative node is selected; the Theme node is not.
    expect(hoisted.onNodesChange).toHaveBeenCalledWith(
      expect.arrayContaining([
        { id: 'node-1', type: 'select', selected: true },
        { id: 'node-2', type: 'select', selected: true },
        { id: 'node-3', type: 'select', selected: true },
        { id: 'node-4', type: 'select', selected: false },
      ])
    );
  });

  it('closes an open context menu when closeMenusSignal increases', () => {
    const { rerender } = render(
      <GraphCanvas nodes={sampleNodes} edges={sampleEdges} closeMenusSignal={0} />
    );

    fireEvent.contextMenu(screen.getByTestId('edge-edge-1'));
    expect(document.querySelector('.edge-context-menu')).toBeInTheDocument();

    rerender(<GraphCanvas nodes={sampleNodes} edges={sampleEdges} closeMenusSignal={1} />);

    expect(document.querySelector('.edge-context-menu')).not.toBeInTheDocument();
  });
});
