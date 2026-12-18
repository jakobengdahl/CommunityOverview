// covers: packages/ui-graph-canvas/src/components/GraphCanvas.jsx
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, fireEvent, act, cleanup, screen } from '@testing-library/react';
import { useContext } from 'react';
import { GraphCanvas } from '../src/index';
import { AnnotationContext } from '../src/components/AnnotationContext';

// task-annotation-accessible-shared-controls: the cross-cutting mechanisms
// that live in GraphCanvas.jsx itself rather than in one annotation kind's
// own component — the overlap-object picker, explicit touch multi-select
// mode, and "ready to edit" selection/focus on creation. Same store-based
// `<ReactFlow>` mock as GraphCanvasAlignDistribute.test.jsx (captures every
// prop GraphCanvas passes to `<ReactFlow>`, including `onNodeClick`, and
// actually applies `setNodes` updaters to a live array) — reused rather than
// a second mock shape, since this file needs exactly the same access.
const store = vi.hoisted(() => ({ nodes: [], edges: [], handlers: {} }));

// Creating from the toolbox is a two-step gesture (task-annotation-tool-modes):
// the toolbox arms a tool, and the next press on empty canvas is where the
// object goes. That press is a real pointer gesture on the canvas wrapper, not
// ReactFlow's `onPaneClick` — that callback never fires while the pane is in
// selection mode, which is the desktop default, so placement rode on a
// callback that was never delivered. The mock therefore renders a stand-in
// pane element for the gesture to land on.
function pointerEvent(
  type,
  { pointerId = 1, pointerType = 'mouse', clientX = 0, clientY = 0 } = {}
) {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, clientX, clientY });
  Object.defineProperty(event, 'pointerId', { value: pointerId });
  Object.defineProperty(event, 'pointerType', { value: pointerType });
  return event;
}

// Placement is a pointer gesture on the canvas wrapper (press then release),
// not ReactFlow's `onPaneClick` — that callback never fires while the pane is
// in selection mode, which is the desktop default.
function placeOnPane(x = 120, y = 90) {
  const pane = screen.getByTestId('pane');
  act(() => {
    pane.dispatchEvent(pointerEvent('pointerdown', { clientX: x, clientY: y }));
    pane.dispatchEvent(pointerEvent('pointerup', { clientX: x, clientY: y }));
  });
}

// Stands in for an annotation's own "Attach to…" menu item.
function AttachProbe() {
  const { enterAttachMode } = useContext(AnnotationContext);
  return <button onClick={() => enterAttachMode('a')}>Attach probe</button>;
}

vi.mock('reactflow', () => {
  const MockReactFlow = (props) => {
    store.handlers = { ...store.handlers, ...props };
    return (
      <div data-testid="react-flow" className="react-flow">
        {/* Placement only starts on empty canvas, which the gesture checks for
            by looking for this class on the event target. */}
        <div data-testid="pane" className="react-flow__pane" />
        {props.children}
        <AttachProbe />
      </div>
    );
  };
  return {
    __esModule: true,
    default: MockReactFlow,
    ReactFlow: MockReactFlow,
    ReactFlowProvider: ({ children }) => <div>{children}</div>,
    useNodesState: () => [
      store.nodes,
      (updater) => {
        store.nodes = typeof updater === 'function' ? updater(store.nodes) : updater;
      },
      (changes) => {
        store.handlers.lastNodesChangeCall = changes;
      },
    ],
    useEdgesState: () => [store.edges, vi.fn(), vi.fn()],
    addEdge: (_params, edges) => edges,
    useReactFlow: () => ({
      getNodes: () => store.nodes,
      getEdges: () => [],
      getNode: (id) => store.nodes.find((n) => n.id === id),
      setNodes: (updater) => {
        store.nodes = typeof updater === 'function' ? updater(store.nodes) : updater;
      },
      setEdges: vi.fn(),
      screenToFlowPosition: ({ x, y }) => ({ x, y }),
      setCenter: vi.fn(),
      getViewport: () => ({ x: 0, y: 0, zoom: 1 }),
      fitView: vi.fn(),
      zoomIn: vi.fn(),
      zoomOut: vi.fn(),
    }),
    useOnSelectionChange: ({ onChange }) => {
      store.handlers.selectionOnChange = onChange;
    },
    Background: () => <div />,
    Controls: () => <div />,
    MiniMap: () => <div />,
    SelectionMode: { Partial: 'partial' },
  };
});

const nodeById = (id) => store.nodes.find((n) => n.id === id);
const noteNode = (id, x, y, w = 40, h = 40, dataOverrides = {}) => ({
  id,
  type: 'note',
  position: { x, y },
  width: w,
  height: h,
  data: dataOverrides,
});

function clickNode(node, clientX = 0, clientY = 0) {
  act(() => {
    store.handlers.onNodeClick?.({ clientX, clientY }, node);
  });
}

// `useNodesState`'s mock returns `store.nodes` fresh on every GraphCanvas
// render, but mutating `store.nodes` directly (as the tests below do, to set
// up a scenario) does not itself trigger one — mirrors
// GraphCanvasAlignDistribute.test.jsx's `openMultiMenu` forcing a render via
// `selectionOnChange` before reading anything that closure captured. Every
// call site below that mutates `store.nodes` needs this before the next
// `onNodeClick`/toolbox click, or that handler still runs against whatever
// `nodes` array closed over the LAST real render.
function setNodesAndRerender(nodes) {
  store.nodes = nodes;
  act(() => {
    store.handlers.selectionOnChange?.({ nodes: [], edges: [] });
  });
}

describe('GraphCanvas: the overlap-object picker', () => {
  beforeEach(() => {
    store.nodes = [];
    store.edges = [];
    store.handlers = {};
  });
  afterEach(() => cleanup());

  it("offers a picker when a click lands inside more than one annotation's box, listing each by its accessible name", () => {
    render(<GraphCanvas nodes={[]} edges={[]} />);
    const a = noteNode('a', -10, -10, 40, 40, { text: 'First' });
    const b = noteNode('b', -5, -5, 30, 30, { text: 'Second' });
    setNodesAndRerender([a, b]);

    clickNode(a, 0, 0); // screenToFlowPosition echoes (0,0) back — inside both boxes.

    expect(screen.getByText('Multiple objects here — choose one')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sticky note, First' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sticky note, Second' })).toBeInTheDocument();
  });

  // Round 3 of the review loop: round 2 threaded the host's broken verdict into
  // the node accessible names and this call site kept building its labels
  // without it, so the same tile was drawn dashed with no open control and
  // announced here as live. The contract's "the accessible name carries the
  // broken state, so it is never only a colour" has to hold wherever a name is
  // built, not only in the one place that was edited.
  const referenceNode = (id, x, y, data) => ({
    id,
    type: 'reference',
    position: { x, y },
    width: 40,
    height: 40,
    data,
  });

  it("carries a reference's host-reported broken state into the picker's label", () => {
    // The host DISCRIMINATES on its arguments, and the stored target is padded.
    // A host callback that ignores what it is passed cannot tell a correct call
    // from one with the arguments swapped or the target untrimmed — round 4's
    // mutation pass flipped both and the whole suite stayed green. Swapping them
    // against the real host makes every session reference report `undefined`,
    // so none is ever announced broken: a dashed, unopenable tile announced as
    // live, which is round 3's own G7 fix reinstated.
    const isReferenceTargetAvailable = vi.fn((kind, target) =>
      kind === 'session' && target === '1234-5678-9012-3456' ? false : undefined
    );
    render(
      <GraphCanvas nodes={[]} edges={[]} isReferenceTargetAvailable={isReferenceTargetAvailable} />
    );
    const ref = referenceNode('r1', -10, -10, {
      target_kind: 'session',
      target: '\u00851234-5678-9012-3456 ',
      label: 'Programme board',
    });
    const note = noteNode('n1', -5, -5, 30, 30, { text: 'Second' });
    setNodesAndRerender([ref, note]);

    clickNode(ref, 0, 0);

    expect(isReferenceTargetAvailable).toHaveBeenCalledWith('session', '1234-5678-9012-3456');
    expect(
      screen.getByRole('button', { name: 'Reference, session, Programme board, broken target' })
    ).toBeInTheDocument();
  });

  it('does not call a reference broken in the picker when the host has no opinion', () => {
    // `undefined` is "cannot judge", which is what a host that resolves no
    // targets returns for everything — reading it as broken would grey out
    // every reference on such a host.
    render(<GraphCanvas nodes={[]} edges={[]} isReferenceTargetAvailable={() => undefined} />);
    const ref = referenceNode('r1', -10, -10, {
      target_kind: 'session',
      target: '1234-5678-9012-3456',
      label: 'Programme board',
    });
    const note = noteNode('n1', -5, -5, 30, 30, { text: 'Second' });
    setNodesAndRerender([ref, note]);

    clickNode(ref, 0, 0);

    expect(
      screen.getByRole('button', { name: 'Reference, session, Programme board' })
    ).toBeInTheDocument();
  });

  it('offers nothing when the click point is inside exactly one box', () => {
    render(<GraphCanvas nodes={[]} edges={[]} />);
    const a = noteNode('a', -10, -10, 40, 40);
    const farAway = noteNode('far', 900, 900, 10, 10);
    setNodesAndRerender([a, farAway]);

    clickNode(a, 0, 0);

    expect(screen.queryByText('Multiple objects here — choose one')).toBeNull();
  });

  const circleUnder = (id) => ({
    id,
    type: 'shape',
    position: { x: -20, y: -20 },
    width: 60,
    height: 60,
    zIndex: -1,
    data: { shape: 'ellipse' },
  });
  const pickerOpen = () => document.querySelector('.graph-overlap-picker') !== null;

  it('a click on a graph node card never opens the picker, even with shapes under it', () => {
    render(<GraphCanvas nodes={[]} edges={[]} />);
    const card = { id: 'n1', type: 'custom', position: { x: -10, y: -10 }, width: 40, height: 40 };
    setNodesAndRerender([circleUnder('s1'), circleUnder('s2'), card]);

    clickNode(card, 0, 0);

    expect(pickerOpen()).toBe(false);
  });

  it('a click on an annotation counts only objects on its own layer as alternatives', () => {
    render(<GraphCanvas nodes={[]} edges={[]} />);
    const top = noteNode('top', -10, -10);
    setNodesAndRerender([circleUnder('s1'), circleUnder('s2'), top]);
    clickNode(top, 0, 0);
    expect(pickerOpen()).toBe(false);

    clickNode(circleUnder('s1'), 0, 0);
    expect(pickerOpen()).toBe(true);
  });

  it('selects an annotation over a card without offering the card as an alternative', () => {
    render(<GraphCanvas nodes={[]} edges={[]} />);
    const top = noteNode('top', -10, -10, 40, 40, { text: 'Top' });
    const card = {
      id: 'card',
      type: 'custom',
      position: { x: -10, y: -10 },
      width: 40,
      height: 40,
    };
    setNodesAndRerender([card, top]);
    clickNode(top, 0, 0);
    expect(pickerOpen()).toBe(false);

    const peer = noteNode('peer', -10, -10, 40, 40, { text: 'Peer' });
    setNodesAndRerender([card, top, peer]);
    clickNode(top, 0, 0);
    expect(screen.getByRole('button', { name: 'Sticky note, Top' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sticky note, Peer' })).toBeInTheDocument();
    expect(document.querySelectorAll('.graph-overlap-picker button')).toHaveLength(2);
  });

  it.each([
    [0, 0.5],
    [0.5, -0.5],
    [2147483647, 1730000000000],
    [1730000000000, 1730000000001],
    [-2147483648, -1730000000000],
  ])('offers annotations sharing the rendered layer for z %s and %s only', (aZ, bZ) => {
    render(<GraphCanvas nodes={[]} edges={[]} />);
    const a = { ...noteNode('a', -10, -10, 40, 40, { text: 'First' }), zIndex: aZ };
    const b = { ...noteNode('b', -10, -10, 40, 40, { text: 'Second' }), zIndex: bZ };
    const otherLayer = { ...noteNode('other', -10, -10), zIndex: 7 };
    setNodesAndRerender([a, b, otherLayer]);
    clickNode(a, 0, 0);
    expect(screen.getByRole('button', { name: 'Sticky note, First' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sticky note, Second' })).toBeInTheDocument();
    expect(document.querySelectorAll('.graph-overlap-picker button')).toHaveLength(2);
  });

  it('picking a candidate selects only that node and dismisses the picker', () => {
    render(<GraphCanvas nodes={[]} edges={[]} />);
    const a = noteNode('a', -10, -10, 40, 40, { text: 'First' });
    const b = noteNode('b', -5, -5, 30, 30, { text: 'Second' });
    setNodesAndRerender([a, b]);
    clickNode(a, 0, 0);

    fireEvent.click(screen.getByRole('button', { name: 'Sticky note, Second' }));

    expect(screen.queryByText('Multiple objects here — choose one')).toBeNull();
    // selectAndFocusNode dispatches through onNodesChange (the ReactFlow
    // change-descriptor API), not a raw setNodes mutation — assert the call
    // shape rather than store.nodes, matching this mock's own onNodesChange
    // (a spy, not wired to applyNodeChanges — see GraphCanvasAlignDistribute
    // .test.jsx's identical mock for why).
    expect(store.handlers.lastNodesChangeCall).toEqual(
      expect.arrayContaining([{ id: 'b', type: 'select', selected: true }])
    );
  });

  it.each([
    ['the overlap picker', () => clickNode(nodeById('a'), 0, 0), '.graph-overlap-picker'],
    [
      'a pending Attach to… pick',
      () => fireEvent.click(screen.getByRole('button', { name: 'Attach probe' })),
      '.graph-attach-mode-hint',
    ],
  ])('entering read-only dismisses %s', (_label, open, selector) => {
    const props = { nodes: [], edges: [], onAnnotationChange: vi.fn() };
    const { rerender } = render(<GraphCanvas {...props} />);
    const card = {
      id: 'card',
      type: 'custom',
      position: { x: -10, y: -10 },
      width: 40,
      height: 40,
    };
    setNodesAndRerender([noteNode('a', -10, -10), noteNode('b', -5, -5, 30, 30), card]);
    open();
    expect(document.querySelector(selector)).not.toBeNull();

    rerender(<GraphCanvas {...props} readOnly />);
    expect(document.querySelector(selector)).toBeNull();
    const before = store.nodes;
    clickNode(card, 0, 0);
    expect(store.nodes).toBe(before);
  });

  it('Escape dismisses an open overlap picker', () => {
    render(<GraphCanvas nodes={[]} edges={[]} />);
    const a = noteNode('a', -10, -10, 40, 40);
    const b = noteNode('b', -5, -5, 30, 30);
    setNodesAndRerender([a, b]);
    clickNode(a, 0, 0);
    expect(screen.getByText('Multiple objects here — choose one')).toBeInTheDocument();

    fireEvent.keyDown(document, { key: 'Escape' });

    expect(screen.queryByText('Multiple objects here — choose one')).toBeNull();
  });
});

describe('GraphCanvas: explicit touch multi-select mode', () => {
  beforeEach(() => {
    store.nodes = [];
    store.edges = [];
    store.handlers = {};
  });
  afterEach(() => cleanup());

  it('the toggle is offered only on a compact (touch-first) host', () => {
    render(<GraphCanvas nodes={[]} edges={[]} compactMode="off" />);
    expect(screen.queryByRole('button', { name: 'Select multiple' })).toBeNull();
  });

  it('once active, tapping a node ADDS it to the selection rather than replacing it — the touch equivalent of holding Shift/Ctrl', () => {
    render(<GraphCanvas nodes={[]} edges={[]} compactMode="on" />);
    const a = noteNode('a', 0, 0);
    const b = noteNode('b', 900, 900); // far away — no overlap-picker interference
    setNodesAndRerender([a, b]);

    const toggle = screen.getByRole('button', { name: 'Select multiple' });
    expect(toggle.getAttribute('aria-pressed')).toBe('false');
    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-pressed')).toBe('true');

    // Simulate what ReactFlow's own click-to-select already did to the store
    // by the time onNodeClick fires for the second tap (select `a` alone —
    // exactly the "replace" default this mode exists to override).
    setNodesAndRerender([{ ...a, selected: true }, b]);
    act(() => {
      store.handlers.selectionOnChange({ nodes: [{ ...a, selected: true }], edges: [] });
    });

    clickNode({ ...b, selected: true }, 900, 900);

    // Net effect: `a` (selected before this click) is restored alongside
    // `b` — an ADD, not a replace.
    expect(store.handlers.lastNodesChangeCall).toEqual(
      expect.arrayContaining([{ id: 'a', type: 'select', selected: true }])
    );
  });

  it('inactive (the default): a plain tap does not synthesize any extra selection changes', () => {
    render(<GraphCanvas nodes={[]} edges={[]} compactMode="on" />);
    const a = noteNode('a', 0, 0);
    const b = noteNode('b', 900, 900);
    setNodesAndRerender([a, b]);
    act(() => {
      store.handlers.selectionOnChange({ nodes: [{ ...a, selected: true }], edges: [] });
    });
    store.handlers.lastNodesChangeCall = undefined;

    clickNode(b, 900, 900);

    expect(store.handlers.lastNodesChangeCall).toBeUndefined();
  });
});

describe('GraphCanvas: keyboard creation lands selected and focused, ready to edit', () => {
  beforeEach(() => {
    store.nodes = [];
    store.edges = [];
    store.handlers = {};
  });
  afterEach(() => cleanup());

  it('a toolbox-created annotation is selected immediately, and every previously-selected node is deselected', () => {
    render(<GraphCanvas nodes={[]} edges={[]} onAnnotationChange={vi.fn()} />);
    store.nodes = [{ ...noteNode('already-selected', 0, 0), selected: true }];

    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
    fireEvent.click(screen.getByRole('button', { name: /^note$/i }));
    placeOnPane();

    const created = store.nodes.find((n) => n.type === 'note' && n.id !== 'already-selected');
    expect(created?.selected).toBe(true);
    expect(nodeById('already-selected').selected).toBe(false);
  });
});

describe('GraphCanvas: creation focus must never escape an open modal mobile sheet', () => {
  // This suite's `reactflow` mock (above) never actually renders a real
  // `.react-flow__node[data-id]` wrapper for a created node - real ReactFlow
  // does that internally from the `nodes` prop, which this mock ignores in
  // favour of just rendering `children`. createAnnotation's own focus call
  // (GraphCanvas.jsx) looks one up by querying `reactFlowWrapper.current`,
  // so each test here plants a stand-in matching what production would have
  // rendered, inside the mocked `<ReactFlow>`'s own DOM (a real descendant
  // of the wrapper `reactFlowWrapper` is `ref`ed to) - then asserts on real
  // DOM focus, not on an implementation detail.
  let dateNowSpy;

  beforeEach(() => {
    store.nodes = [];
    store.edges = [];
    store.handlers = {};
    // Deterministic id (createAnnotation: `${kind}-${Date.now()}`) so the
    // stand-in element below can be planted with the exact data-id the real
    // focus call will look up.
    dateNowSpy = vi.spyOn(Date, 'now').mockReturnValue(1735500000000);
    // createAnnotation defers its focus call to a rAF; running it
    // synchronously keeps these tests assertion-after-act rather than
    // needing a real animation-frame wait.
    vi.stubGlobal('requestAnimationFrame', (cb) => {
      cb();
      return 0;
    });
  });

  afterEach(() => {
    dateNowSpy.mockRestore();
    vi.unstubAllGlobals();
    cleanup();
  });

  function mountFocusTarget(id) {
    const el = document.createElement('div');
    el.className = 'react-flow__node';
    el.setAttribute('data-id', id);
    el.tabIndex = -1; // focusable in jsdom, matching ReactFlow's own node wrapper
    screen.getByTestId('react-flow').appendChild(el);
    return el;
  }

  it('DESKTOP (no modal sheet open): focus lands on the newly created annotation — the keyboard-accessibility case this behaviour exists to establish', () => {
    render(<GraphCanvas nodes={[]} edges={[]} compactMode="off" onAnnotationChange={vi.fn()} />);
    const target = mountFocusTarget('note-1735500000000');

    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
    fireEvent.click(screen.getByRole('button', { name: /^note$/i }));
    placeOnPane();

    expect(document.activeElement).toBe(target);
  });

  it("MOBILE with the annotate BottomSheet open (isCompact + annotationToolboxPortalContainer, the sheet's own open signal): focus must NOT move onto the canvas node hidden behind the still-open modal sheet", () => {
    const portalContainer = document.createElement('div');
    document.body.appendChild(portalContainer);
    try {
      render(
        <GraphCanvas
          nodes={[]}
          edges={[]}
          compactMode="on"
          annotationToolboxPortalContainer={portalContainer}
          onAnnotationChange={vi.fn()}
        />
      );
      const target = mountFocusTarget('note-1735500000000');

      fireEvent.click(screen.getByRole('button', { name: /^note$/i }));
      placeOnPane();

      expect(document.activeElement).not.toBe(target);
      // The invariant is "focus never left the sheet", not merely "focus
      // avoided this one element" - confirm it landed nowhere inside the
      // canvas wrapper at all, mobile sheet or not.
      expect(screen.getByTestId('react-flow').contains(document.activeElement)).toBe(false);
    } finally {
      portalContainer.remove();
    }
  });

  it('MOBILE compact but with NO modal sheet open (no portal container - the fallback inline strip): focus still lands on the new annotation, same as desktop', () => {
    render(<GraphCanvas nodes={[]} edges={[]} compactMode="on" onAnnotationChange={vi.fn()} />);
    const target = mountFocusTarget('note-1735500000000');

    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
    fireEvent.click(screen.getByRole('button', { name: /^note$/i }));
    placeOnPane();

    expect(document.activeElement).toBe(target);
  });
});
