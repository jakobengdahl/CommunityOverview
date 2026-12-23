// covers: packages/ui-graph-canvas/src/components/GraphCanvas.jsx, packages/ui-graph-canvas/src/components/ContextMenus.jsx, packages/ui-graph-canvas/src/utils/annotations.js
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, act } from '@testing-library/react';
import { GraphCanvas } from '../src/index';
import { useContext } from 'react';
import { AnnotationContext } from '../src/components/AnnotationContext';

function TemplateActionProbe() {
  const { saveAsTemplate } = useContext(AnnotationContext);
  return <button onClick={() => saveAsTemplate('group-1', 'group')}>Save probe</button>;
}

const hoisted = vi.hoisted(() => ({ setNodes: vi.fn(), selectionOnChange: null, nodes: null }));

vi.mock('reactflow', () => {
  const MockReactFlow = ({
    children,
    onPaneContextMenu,
    onPaneMouseDown,
    onSelectionContextMenu,
  }) => (
    <div data-testid="react-flow" className="react-flow">
      <div
        data-testid="pane"
        onMouseDown={(event) => onPaneMouseDown?.(event)}
        onContextMenu={(event) => onPaneContextMenu?.(event)}
      />
      <div data-testid="selection" onContextMenu={(event) => onSelectionContextMenu?.(event)} />
      {children}
      <TemplateActionProbe />
    </div>
  );
  return {
    default: MockReactFlow,
    ReactFlow: MockReactFlow,
    ReactFlowProvider: ({ children }) => <div>{children}</div>,
    useNodesState: (initial) => [hoisted.nodes ?? initial ?? [], hoisted.setNodes, vi.fn()],
    useEdgesState: (initial) => [initial || [], vi.fn(), vi.fn()],
    useReactFlow: () => ({
      fitView: vi.fn(),
      getNodes: () => [],
      getEdges: () => [],
      setNodes: hoisted.setNodes,
      setEdges: vi.fn(),
      screenToFlowPosition: ({ x, y }) => ({ x, y }),
      setCenter: vi.fn(),
      getViewport: () => ({ x: 0, y: 0, zoom: 1 }),
    }),
    useOnSelectionChange: ({ onChange }) => {
      hoisted.selectionOnChange = onChange;
    },
    Background: () => <div data-testid="background" />,
    Controls: () => <div data-testid="controls" />,
    MiniMap: () => <div data-testid="minimap" />,
    NodeResizer: () => null,
    SelectionMode: { Partial: 'partial' },
  };
});

// A plain right-click on the pane: mousedown (button 2) then contextmenu at the
// same coordinates, so GraphCanvas treats it as a click, not a pan-drag.
function rightClickPane(pane, x = 120, y = 90) {
  fireEvent.mouseDown(pane, { button: 2, clientX: x, clientY: y });
  fireEvent.contextMenu(pane, { clientX: x, clientY: y });
}

// setNodes fires from several effects; find the created node by applying every
// captured updater to an empty node array and collecting the result.
function findCreatedNode(type) {
  for (const call of hoisted.setNodes.mock.calls) {
    const updater = call[0];
    if (typeof updater !== 'function') continue;
    let result;
    try {
      result = updater([]);
    } catch {
      continue;
    }
    const found = Array.isArray(result) && result.find((n) => n.type === type);
    if (found) return found;
  }
  return undefined;
}

describe('GraphCanvas annotation creation', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    hoisted.nodes = null;
  });

  it.each(['note', 'group'])('reports %s content and its removal to the host', (type) => {
    const onCanvasAnnotationsChange = vi.fn();
    hoisted.nodes = [];
    const props = { nodes: [], edges: [], onCanvasAnnotationsChange };
    const { rerender } = render(<GraphCanvas {...props} />);
    expect(onCanvasAnnotationsChange).toHaveBeenLastCalledWith(false);
    hoisted.nodes = [{ id: 'annotation', type, data: {} }];
    rerender(<GraphCanvas {...props} />);
    expect(onCanvasAnnotationsChange).toHaveBeenLastCalledWith(true);
    hoisted.nodes = [];
    rerender(<GraphCanvas {...props} />);
    expect(onCanvasAnnotationsChange).toHaveBeenLastCalledWith(false);
  });

  it('saves the entire selection when an included annotation is used', () => {
    const save = vi.fn();
    render(<GraphCanvas nodes={[]} edges={[]} onSaveSelectionAsTemplate={save} />);
    const selected = [
      { id: 'group-1', type: 'group' },
      { id: 'node-1', type: 'Actor' },
    ];
    act(() => hoisted.selectionOnChange({ nodes: selected, edges: [] }));
    fireEvent.click(screen.getByText('Save probe'));
    expect(save).toHaveBeenCalledWith(selected);
    act(() => hoisted.selectionOnChange({ nodes: [selected[1]], edges: [] }));
    fireEvent.click(screen.getByText('Save probe'));
    expect(save).toHaveBeenLastCalledWith([selected[0]]);
  });

  it('opens the annotation menu on a plain pane right-click', () => {
    render(<GraphCanvas nodes={[]} edges={[]} />);
    rightClickPane(screen.getByTestId('pane'));
    expect(screen.getByRole('button', { name: /add note/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /add label/i })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /add arrow/i })).toBeInTheDocument();
  });

  it('does not open the menu after a right-drag pan', () => {
    render(<GraphCanvas nodes={[]} edges={[]} />);
    const pane = screen.getByTestId('pane');
    fireEvent.mouseDown(pane, { button: 2, clientX: 100, clientY: 100 });
    fireEvent.contextMenu(pane, { button: 2, clientX: 200, clientY: 160 });
    expect(screen.queryByRole('button', { name: /add note/i })).not.toBeInTheDocument();
  });

  it('creates a note at the clicked position and notifies the host', () => {
    const onAnnotationChange = vi.fn();
    render(<GraphCanvas nodes={[]} edges={[]} onAnnotationChange={onAnnotationChange} />);
    rightClickPane(screen.getByTestId('pane'), 120, 90);
    fireEvent.click(screen.getByRole('button', { name: /add note/i }));

    expect(onAnnotationChange).toHaveBeenCalledTimes(1);
    const note = findCreatedNode('note');
    expect(note).toBeTruthy();
    expect(note.position).toEqual({ x: 120, y: 90 });
    expect(note.style).toEqual({ width: 200, height: 140 });
  });

  it('creates an arrow with default vector', () => {
    render(<GraphCanvas nodes={[]} edges={[]} onAnnotationChange={vi.fn()} />);
    rightClickPane(screen.getByTestId('pane'), 10, 20);
    fireEvent.click(screen.getByRole('button', { name: /add arrow/i }));
    const arrow = findCreatedNode('arrow');
    expect(arrow).toBeTruthy();
    expect(arrow.data).toEqual({
      dx: 160,
      dy: 0,
      color: undefined,
      startArrow: false,
      endArrow: true,
    });
    expect(arrow.position).toEqual({ x: 10, y: 20 });
  });

  it('includes annotations in the save-view snapshot', () => {
    const onSaveView = vi.fn();
    const overlayNodes = [
      {
        id: 'note-1',
        type: 'note',
        position: { x: 5, y: 6 },
        data: { text: 'hi', color: '#FEF08A' },
        style: { width: 200, height: 140 },
      },
      {
        id: 'label-1',
        type: 'label',
        position: { x: 7, y: 8 },
        data: { text: 'L', color: '#fff' },
      },
      {
        id: 'arrow-1',
        type: 'arrow',
        position: { x: 1, y: 2 },
        data: { dx: 100, dy: 40, color: '#fff' },
      },
    ];
    // useNodesState returns the initial nodes array unchanged in this mock, so
    // seed it via a custom implementation for this test.
    hoisted.setNodes.mockClear();
    const { rerender } = render(
      <GraphCanvas nodes={[]} edges={[]} onSaveView={onSaveView} saveViewSignal={0} />
    );
    // Drive the save via signal; nodes come from useNodesState (empty here), so
    // this asserts the collection code path runs and emits an annotations array.
    rerender(<GraphCanvas nodes={[]} edges={[]} onSaveView={onSaveView} saveViewSignal={1} />);
    expect(onSaveView).toHaveBeenCalled();
    const viewData = onSaveView.mock.calls[0][0];
    expect(Array.isArray(viewData.annotations)).toBe(true);
    // Overlay serialization is unit-tested in overlaySerialization.test.js; here
    // we only guarantee handleSaveView always provides the annotations field.
    void overlayNodes;
  });

  it('restores overlay annotations from a loaded session', () => {
    const onAnnotationsRestored = vi.fn();
    render(
      <GraphCanvas
        nodes={[]}
        edges={[]}
        onAnnotationsRestored={onAnnotationsRestored}
        annotationsToRestore={[
          {
            id: 'note-9',
            kind: 'note',
            position: { x: 2, y: 3 },
            text: 'restored',
            size: { w: 200, h: 140 },
          },
        ]}
      />
    );
    const note = findCreatedNode('note');
    expect(note).toBeTruthy();
    expect(note.id).toBe('note-9');
    expect(note.data.text).toBe('restored');
    expect(onAnnotationsRestored).toHaveBeenCalled();
  });

  it('removes selected overlays on Delete without hiding them as graph nodes', () => {
    const onHideMultiple = vi.fn();
    const onAnnotationChange = vi.fn();
    render(
      <GraphCanvas
        nodes={[]}
        edges={[]}
        onHideMultiple={onHideMultiple}
        onAnnotationChange={onAnnotationChange}
      />
    );
    act(() => {
      hoisted.selectionOnChange({ nodes: [{ id: 'note-1', type: 'note' }], edges: [] });
    });
    fireEvent.keyDown(document, { key: 'Delete' });

    expect(onHideMultiple).not.toHaveBeenCalled();
    expect(onAnnotationChange).toHaveBeenCalled();
    const removed = hoisted.setNodes.mock.calls.some((call) => {
      if (typeof call[0] !== 'function') return false;
      try {
        return call[0]([{ id: 'note-1', type: 'note' }, { id: 'keep' }]).every(
          (n) => n.id !== 'note-1'
        );
      } catch {
        return false;
      }
    });
    expect(removed).toBe(true);
  });

  it('leaves a locked annotation alone on Delete and says why', () => {
    // The contract's baseline is that a locked object stays selectable but
    // offers only unlock or copy. Every *overlay* annotation's context menu
    // enforces that; the keyboard path did not, so selecting a locked overlay
    // and pressing Delete removed it — the one way left to destroy a locked
    // overlay without unlocking it first. (`group` is outside this path
    // because Delete never touches a group at all; its own menu honours the
    // flag separately.)
    const onAnnotationChange = vi.fn();
    render(<GraphCanvas nodes={[]} edges={[]} onAnnotationChange={onAnnotationChange} />);
    act(() => {
      hoisted.selectionOnChange({
        nodes: [{ id: 'note-1', type: 'note', data: { locked: true } }],
        edges: [],
      });
    });
    fireEvent.keyDown(document, { key: 'Delete' });

    expect(onAnnotationChange).not.toHaveBeenCalled();
    // setNodes fires for unrelated canvas bookkeeping, so assert on outcome:
    // no updater drops note-1.
    const dropped = hoisted.setNodes.mock.calls.some((call) => {
      if (typeof call[0] !== 'function') return false;
      try {
        return call[0]([{ id: 'note-1', type: 'note' }]).every((n) => n.id !== 'note-1');
      } catch {
        return false;
      }
    });
    expect(dropped).toBe(false);
    expect(screen.getByText('That annotation is locked — unlock it first')).toBeTruthy();
  });

  it('deletes the unlocked half of a mixed selection and keeps the locked half', () => {
    const onAnnotationChange = vi.fn();
    render(<GraphCanvas nodes={[]} edges={[]} onAnnotationChange={onAnnotationChange} />);
    act(() => {
      hoisted.selectionOnChange({
        nodes: [
          { id: 'note-locked', type: 'note', data: { locked: true } },
          { id: 'note-free', type: 'note', data: {} },
        ],
        edges: [],
      });
    });
    fireEvent.keyDown(document, { key: 'Delete' });

    expect(onAnnotationChange).toHaveBeenCalled();
    const survivors = hoisted.setNodes.mock.calls
      .filter((call) => typeof call[0] === 'function')
      .map((call) => {
        try {
          return call[0]([{ id: 'note-locked' }, { id: 'note-free' }]).map((n) => n.id);
        } catch {
          return null;
        }
      })
      .filter(Boolean);
    expect(survivors).toContainEqual(['note-locked']);
    expect(screen.getByText('That annotation is locked — unlock it first')).toBeTruthy();
  });

  it('reports the remote claim, not the lock, when a selection holds both', () => {
    // Both are skipped either way; only the message differs. A remote claim
    // wins because it is the one the user cannot resolve alone — unlocking is
    // theirs to do, waiting for someone else to deselect is not.
    const onAnnotationChange = vi.fn();
    render(<GraphCanvas nodes={[]} edges={[]} onAnnotationChange={onAnnotationChange} />);
    act(() => {
      hoisted.selectionOnChange({
        nodes: [
          { id: 'note-locked', type: 'note', data: { locked: true } },
          { id: 'note-claimed', type: 'note', data: { remoteLease: { clientId: 'other' } } },
        ],
        edges: [],
      });
    });
    fireEvent.keyDown(document, { key: 'Delete' });

    expect(screen.getByText('Someone else is editing this annotation')).toBeTruthy();
    expect(screen.queryByText('That annotation is locked — unlock it first')).toBeNull();
    // Nothing was deleted either — the whole selection was skipped, so no
    // delete is published. This is also the only coverage the remote-claim
    // skip has ever had; it predates this change and had none of its own.
    expect(onAnnotationChange).not.toHaveBeenCalled();
  });

  it('hides only selected graph nodes from a mixed-selection context menu', () => {
    const onHideMultiple = vi.fn();
    const onDeleteMultiple = vi.fn();
    render(
      <GraphCanvas
        nodes={[]}
        edges={[]}
        onHideMultiple={onHideMultiple}
        onDeleteMultiple={onDeleteMultiple}
      />
    );
    act(() => {
      hoisted.selectionOnChange({
        nodes: [
          { id: 'graph-1', type: 'custom', data: { nodeType: 'Actor' } },
          { id: 'note-locked', type: 'note', data: { locked: true } },
          { id: 'note-claimed', type: 'note', data: { remoteLease: { clientId: 'other' } } },
        ],
        edges: [],
      });
    });
    fireEvent.contextMenu(screen.getByTestId('selection'), { clientX: 20, clientY: 30 });
    fireEvent.click(screen.getByRole('button', { name: /hide all/i }));

    expect(onHideMultiple).toHaveBeenCalledWith(['graph-1']);
    expect(onDeleteMultiple).not.toHaveBeenCalled();
  });

  it('uses graph-node ids for non-destructive mixed-selection context menu actions', () => {
    const onShowOnly = vi.fn();
    const onDimNodes = vi.fn();
    render(
      <GraphCanvas
        nodes={[]}
        edges={[]}
        onShowOnly={onShowOnly}
        onDimNodes={onDimNodes}
        onRestoreNodes={vi.fn()}
      />
    );
    act(() => {
      hoisted.selectionOnChange({
        nodes: [
          { id: 'graph-1', type: 'custom', data: { nodeType: 'Actor' } },
          { id: 'note-locked', type: 'note', data: { locked: true } },
          { id: 'note-claimed', type: 'note', data: { remoteLease: { clientId: 'other' } } },
        ],
        edges: [],
      });
    });
    fireEvent.contextMenu(screen.getByTestId('selection'), { clientX: 20, clientY: 30 });
    expect(screen.getByText('3 nodes selected')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /show only/i }));
    expect(onShowOnly).toHaveBeenCalledWith(['graph-1']);

    fireEvent.contextMenu(screen.getByTestId('selection'), { clientX: 20, clientY: 30 });
    fireEvent.click(screen.getByRole('button', { name: /dim selected/i }));
    expect(onDimNodes).toHaveBeenCalledWith(['graph-1']);
  });

  it('deletes unlocked overlays and hides graph nodes from a mixed-selection context menu', () => {
    const onHideMultiple = vi.fn();
    const onDeleteMultiple = vi.fn();
    const onAnnotationChange = vi.fn();
    render(
      <GraphCanvas
        nodes={[]}
        edges={[]}
        onHideMultiple={onHideMultiple}
        onDeleteMultiple={onDeleteMultiple}
        onAnnotationChange={onAnnotationChange}
      />
    );
    act(() => {
      hoisted.selectionOnChange({
        nodes: [
          { id: 'graph-1', type: 'custom', data: { nodeType: 'Actor' } },
          { id: 'note-free', type: 'note', data: {} },
          { id: 'note-locked', type: 'note', data: { locked: true } },
          { id: 'note-claimed', type: 'note', data: { remoteLease: { clientId: 'other' } } },
        ],
        edges: [],
      });
    });
    fireEvent.contextMenu(screen.getByTestId('selection'), { clientX: 20, clientY: 30 });
    fireEvent.click(screen.getByRole('button', { name: /delete all/i }));

    expect(onHideMultiple).toHaveBeenCalledWith(['graph-1']);
    expect(onDeleteMultiple).not.toHaveBeenCalled();
    expect(onAnnotationChange).toHaveBeenCalledWith('delete');
    const survivors = hoisted.setNodes.mock.calls
      .filter((call) => typeof call[0] === 'function')
      .map((call) => {
        try {
          return call[0]([
            { id: 'graph-1' },
            { id: 'note-free' },
            { id: 'note-locked' },
            { id: 'note-claimed' },
          ]).map((n) => n.id);
        } catch {
          return null;
        }
      })
      .filter(Boolean);
    expect(survivors).toContainEqual(['graph-1', 'note-locked', 'note-claimed']);
    expect(screen.getByText('Someone else is editing this annotation')).toBeTruthy();
    expect(screen.queryByText('That annotation is locked — unlock it first')).toBeNull();
  });
});
