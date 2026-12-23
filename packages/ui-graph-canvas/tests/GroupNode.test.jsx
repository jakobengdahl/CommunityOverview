// covers: packages/ui-graph-canvas/src/components/GroupNode.jsx
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import GroupNode, { GROUP_TEXT_COLORS } from '../src/components/GroupNode';
import { DUPLICATE_OFFSET } from '../src/components/AnnotationDuplicateControl';
import { AnnotationContext } from '../src/components/AnnotationContext';

const hoisted = vi.hoisted(() => ({ setNodes: vi.fn(), nodes: [] }));

vi.mock('reactflow', () => ({
  // Expose onResizeEnd via a clickable stub so the test can fire a resize.
  // `isVisible` is honoured because it is what withholds the handles from a
  // locked group; the real NodeResizer renders nothing when it is false.
  NodeResizer: ({ onResizeEnd, isVisible }) =>
    isVisible ? <button data-testid="resize" onClick={() => onResizeEnd?.()} /> : null,
  // `getNodes` backs the group-order control's resolveGroupOrderZ lookup
  // (handleChangeGroupLayer) — seeded per test via `hoisted.nodes`, the same
  // idiom GroupLockRoundTrip.test.jsx uses for its own seeded canvas.
  useReactFlow: () => ({ setNodes: hoisted.setNodes, getNodes: () => hoisted.nodes }),
}));

const LABELS = {
  unlock: 'Unlock',
  duplicate: 'Duplicate',
  saveAsTemplate: 'Save as template',
  groupLayer: 'Group order',
  groupLayerFront: 'Bring forward',
  groupLayerBack: 'Send backward',
  groupTextColor: 'Text colour',
  groupTextColorAuto: 'Automatic',
};

function renderGroup(
  data = { label: 'G', color: '#646cff' },
  notifyChange = vi.fn(),
  notifyRemoteLockedAttempt = vi.fn(),
  { canvasNodes, saveAsTemplate } = {}
) {
  hoisted.nodes = canvasNodes || [{ id: 'group-1', type: 'group', data }];
  return {
    notifyChange,
    notifyRemoteLockedAttempt,
    ...render(
      <AnnotationContext.Provider
        value={{ notifyChange, notifyRemoteLockedAttempt, saveAsTemplate, labels: LABELS }}
      >
        <GroupNode id="group-1" data={data} selected />
      </AnnotationContext.Provider>
    ),
  };
}

const REMOTE_CLAIM = { clientId: 'c2', color: '#e6194b', displayName: 'Ada' };

describe('GroupNode host notification (design step 6)', () => {
  beforeEach(() => vi.clearAllMocks());

  it.each([false, true])('offers template saving for a group (locked: %s)', (locked) => {
    const saveAsTemplate = vi.fn();
    renderGroup({ label: 'G', locked }, vi.fn(), vi.fn(), { saveAsTemplate });
    fireEvent.contextMenu(screen.getByText('G'));
    fireEvent.click(screen.getByRole('button', { name: 'Save as template' }));
    expect(saveAsTemplate).toHaveBeenCalledExactlyOnceWith('group-1', 'group');
    expect(document.querySelector('.graph-group-context-menu')).toBeNull();
  });

  it('notifies on rename and writes the new label', () => {
    const { notifyChange } = renderGroup();
    fireEvent.doubleClick(screen.getByText('G'));
    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: 'Team map' } });
    fireEvent.blur(input);
    expect(notifyChange).toHaveBeenCalledTimes(1);
    const updater = hoisted.setNodes.mock.calls.at(-1)[0];
    expect(updater([{ id: 'group-1', data: { label: 'G' } }])[0].data.label).toBe('Team map');
  });

  it('does not notify when the label is unchanged', () => {
    const { notifyChange } = renderGroup();
    fireEvent.doubleClick(screen.getByText('G'));
    const input = screen.getByRole('textbox');
    fireEvent.blur(input); // committed unchanged
    expect(notifyChange).not.toHaveBeenCalled();
  });

  it('notifies on colour change', () => {
    const { notifyChange } = renderGroup();
    fireEvent.contextMenu(screen.getByText('G'));
    // The colour menu renders through a portal to document.body.
    const colorButtons = document.querySelectorAll('.color-button');
    expect(colorButtons.length).toBeGreaterThan(0);
    fireEvent.click(colorButtons[1]);
    expect(notifyChange).toHaveBeenCalledTimes(1);
  });

  it('defaults the label text to whichever of dark/white contrasts more with the fill', () => {
    const header = (color) =>
      renderGroup({ label: 'G', color }).container.querySelector('.graph-group-header');
    expect(header('#FEF3C7').style.color).toBe('rgb(17, 24, 39)');
    expect(header('#1E3A8A').style.color).toBe('rgb(255, 255, 255)');
    // Light named/hsl() fills (as MCP may send) and a non-colour get dark text.
    expect(header('yellow').style.color).toBe('rgb(17, 24, 39)');
    expect(header('hsl(60, 100%, 90%)').style.color).toBe('rgb(17, 24, 39)');
    expect(header('not-a-colour').style.color).toBe('rgb(17, 24, 39)');
  });

  it('keeps the default label readable on dark rgb(), 8-digit hex and named fills', () => {
    const white = 'rgb(255, 255, 255)';
    const header = (color) =>
      renderGroup({ label: 'G', color }).container.querySelector('.graph-group-header');
    expect(header('rgb(30, 58, 138)').style.color).toBe(white);
    expect(header('#1E3A8AFF').style.color).toBe(white);
    expect(header('navy').style.color).toBe(white);
    // A mostly transparent dark fill shows the light canvas through it.
    expect(header('rgba(0, 0, 0, 0.1)').style.color).toBe('rgb(17, 24, 39)');
    // So does a 4-digit hex one: no opaque tint is painted under its label.
    const { container } = renderGroup({ label: 'G', color: '#0002' });
    expect(container.querySelector('.graph-group-node').style.backgroundColor).toBe('');
    expect(container.querySelector('.graph-group-header').style.color).toBe('rgb(17, 24, 39)');
  });

  it('judges CSS Color 4 fills by their rendered sRGB pixel', () => {
    // jsdom has no canvas: paint what a browser would for these two fills.
    const pixels = {
      'oklch(0.3 0.1 260)': [30, 40, 90, 255],
      'lab(95 0 20)': [250, 240, 200, 255],
    };
    const spy = vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => {
      let fill;
      return {
        set fillStyle(v) {
          fill = v;
        },
        fillRect() {},
        getImageData: () => ({ data: pixels[fill] }),
      };
    });
    const header = (color) =>
      renderGroup({ label: 'G', color }).container.querySelector('.graph-group-header');
    expect(header('oklch(0.3 0.1 260)').style.color).toBe('rgb(255, 255, 255)');
    expect(header('lab(95 0 20)').style.color).toBe('rgb(17, 24, 39)');
    spy.mockRestore();
  });

  it('writes the chosen text colour, marks it active, and Auto clears it', () => {
    const { notifyChange } = renderGroup({ label: 'G', color: '#646cff', textColor: '#FDE047' });
    expect(document.querySelector('.graph-group-header').style.color).toBe('rgb(253, 224, 71)');
    fireEvent.contextMenu(screen.getByText('G'));
    const swatches = [...document.querySelectorAll('.text-color-button')];
    expect(swatches.map((b) => b.classList.contains('active'))).toEqual([
      false,
      ...GROUP_TEXT_COLORS.map((c) => c === '#FDE047'),
    ]);
    fireEvent.click(swatches[1]);
    const updater = hoisted.setNodes.mock.calls.at(-1)[0];
    expect(updater([{ id: 'group-1', data: { label: 'G' } }])[0].data.textColor).toBe(
      GROUP_TEXT_COLORS[0]
    );
    fireEvent.contextMenu(screen.getByText('G'));
    fireEvent.click(screen.getByRole('button', { name: 'Automatic' }));
    const cleared = hoisted.setNodes.mock.calls.at(-1)[0];
    expect(cleared([{ id: 'group-1', data: { textColor: '#FDE047' } }])[0].data.textColor).toBe('');
    expect(notifyChange).toHaveBeenCalledTimes(2);
  });

  it('marks the matching text-colour swatch active regardless of stored casing', () => {
    renderGroup({ label: 'G', color: '#646cff', textColor: '#fde047' });
    fireEvent.contextMenu(screen.getByText('G'));
    const active = [...document.querySelectorAll('.text-color-button')].map((b) =>
      b.classList.contains('active')
    );
    expect(active).toEqual([false, ...GROUP_TEXT_COLORS.map((c) => c === '#FDE047')]);
  });

  it('notifies on delete', () => {
    const { notifyChange } = renderGroup();
    fireEvent.contextMenu(screen.getByText('G'));
    fireEvent.click(screen.getByRole('button', { name: /delete group/i }));
    expect(notifyChange).toHaveBeenCalledTimes(1);
  });

  it('notifies on resize end', () => {
    const { notifyChange } = renderGroup();
    fireEvent.click(screen.getByTestId('resize'));
    expect(notifyChange).toHaveBeenCalledTimes(1);
  });
});

describe('GroupNode interaction fixes', () => {
  beforeEach(() => vi.clearAllMocks());

  it('label input opts out of canvas dragging (nodrag)', () => {
    renderGroup();
    fireEvent.doubleClick(screen.getByText('G'));
    expect(screen.getByRole('textbox').className).toContain('nodrag');
  });

  it('closes the context menu when keyboard focus lands outside it (focusin)', async () => {
    renderGroup();
    fireEvent.contextMenu(screen.getByText('G'));
    expect(document.querySelector('.graph-group-context-menu')).not.toBeNull();
    // Dismiss listeners attach on a 0 ms timer so the opening event can't self-close.
    await new Promise((r) => setTimeout(r, 0));
    const outside = document.createElement('input');
    document.body.appendChild(outside);
    fireEvent.focusIn(outside);
    expect(document.querySelector('.graph-group-context-menu')).toBeNull();
    outside.remove();
  });

  it('keeps the context menu open when focus moves inside it', async () => {
    renderGroup();
    fireEvent.contextMenu(screen.getByText('G'));
    await new Promise((r) => setTimeout(r, 0));
    fireEvent.focusIn(screen.getByRole('button', { name: /delete group/i }));
    expect(document.querySelector('.graph-group-context-menu')).not.toBeNull();
  });
});

// task-annotation-shared-session-realtime: a group box is itself an
// annotation kind, so it gets the same exclusive-lease treatment as
// note/label/arrow/generic annotations.
describe('GroupNode remote selection claim exclusivity', () => {
  beforeEach(() => vi.clearAllMocks());

  it('refuses a rename while another client holds the claim, notifying instead', () => {
    const { notifyChange, notifyRemoteLockedAttempt } = renderGroup({
      label: 'G',
      remoteLease: REMOTE_CLAIM,
    });
    fireEvent.doubleClick(screen.getByText('G'));
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(notifyRemoteLockedAttempt).toHaveBeenCalledTimes(1);
    expect(notifyChange).not.toHaveBeenCalled();
  });

  it('refuses to open the context menu while another client holds the claim', () => {
    const { notifyRemoteLockedAttempt } = renderGroup({
      label: 'G',
      remoteLease: REMOTE_CLAIM,
    });
    fireEvent.contextMenu(screen.getByText('G'));
    expect(document.querySelector('.graph-group-context-menu')).toBeNull();
    expect(notifyRemoteLockedAttempt).toHaveBeenCalledTimes(1);
  });

  it("renders the claiming collaborator's badge and outline", () => {
    const { container } = renderGroup({ label: 'G', remoteLease: REMOTE_CLAIM });
    expect(container.querySelector('.graph-node-remote-badge').textContent).toBe('Ada');
    expect(container.querySelector('.graph-group-node').style.outline).toContain('#e6194b');
  });

  it('a mere remoteSelection (no edit lease) still shows the badge but never refuses a rename', () => {
    // task-annotation-exclusive-edit-leases: selection stays a purely
    // cosmetic marker — it must never gate a rename or menu open.
    const { container, notifyRemoteLockedAttempt } = renderGroup({
      label: 'G',
      remoteSelection: REMOTE_CLAIM,
    });
    expect(container.querySelector('.graph-node-remote-badge').textContent).toBe('Ada');
    fireEvent.doubleClick(screen.getByText('G'));
    expect(screen.getByRole('textbox')).toBeInTheDocument();
    expect(notifyRemoteLockedAttempt).not.toHaveBeenCalled();
  });

  it('edits normally once no claim is present', () => {
    const { notifyChange } = renderGroup({ label: 'G' });
    fireEvent.doubleClick(screen.getByText('G'));
    expect(screen.getByRole('textbox')).toBeInTheDocument();
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Team map' } });
    fireEvent.blur(screen.getByRole('textbox'));
    expect(notifyChange).toHaveBeenCalledWith('text');
  });
});

// The capability baseline (docs/ANNOTATION_CONTRACT.md) is that a locked
// object "remains selectable but offers only unlock or copy". Every overlay
// kind has rendered a `locked ? <unlock only> : <full menu>` branch since
// PR #455 closed the last one (`line`). `group` did not — it read the remote
// claim above but never the persisted flag, which the group translators were
// dropping before it could reach this component. A group locked over MCP
// therefore showed its full Group Color / Hide Group / Delete Group menu with
// no way to unlock it from the GUI at all. `group` now follows the baseline
// exactly: Unlock and Duplicate.
describe('GroupNode locked context menu', () => {
  beforeEach(() => vi.clearAllMocks());

  const lockedData = { label: 'G', color: '#646cff', locked: true };

  // Counts the whole subtree, not just buttons: a `div` with an onClick is a
  // working control that role-scoped assertions miss.
  it('offers unlock and duplicate and nothing else when the group is locked', () => {
    renderGroup(lockedData);
    fireEvent.contextMenu(screen.getByText('G'));
    const menu = document.querySelector('.graph-group-context-menu');
    expect([...menu.querySelectorAll('*')]).toEqual([
      screen.getByRole('button', { name: /unlock/i }),
      screen.getByRole('button', { name: /duplicate/i }),
    ]);
  });

  // Delete Group is now the single path to removeGroupKeepChildren. It used to
  // share that handler with a Hide Group button whose label promised something
  // it did not do — both dissolved the box and kept the members — so Hide was
  // removed rather than made real. This pins what the surviving button does,
  // because "keeps the members" is the part a user has to be able to rely on:
  // deleting a group must not take the nodes inside it with it.
  it('dissolves the group but keeps its members when Delete Group is used', () => {
    const { notifyChange } = renderGroup();
    fireEvent.contextMenu(screen.getByText('G'));
    fireEvent.click(screen.getByRole('button', { name: /delete group/i }));
    const updater = hoisted.setNodes.mock.calls.at(-1)[0];
    const remaining = updater([
      { id: 'group-1', data: { label: 'G' }, position: { x: 10, y: 20 } },
      { id: 'n1', parentId: 'group-1', position: { x: 5, y: 5 } },
    ]);
    expect(remaining.map((n) => n.id)).toEqual(['n1']);
    // Un-parented and re-based to absolute coordinates, so the member stays
    // where it looked rather than jumping to the canvas origin.
    expect(remaining[0].parentId).toBeUndefined();
    expect(remaining[0].position).toEqual({ x: 15, y: 25 });
    expect(notifyChange).toHaveBeenCalledWith('delete');
  });

  // Hide Group was a second, differently-labelled Delete. This guards against
  // it coming back, which is what this PR exists to prevent. Two assertions,
  // and it is worth being exact about what each one forbids, because they are
  // not the same shape.
  //
  // The text is the on-axis guard: nothing in this menu may say hide in any
  // form, whatever tag carries it. The pattern covers "hidden" and "hiding"
  // as well as "hide", because "Hidden members" is a hide-flavoured label
  // that a bare /hide/ misses — `hidden` does not contain `hide`. The shared
  // `hid` is what the alternation factors out.
  // That is the claim this PR is about, so a future "Unhide" or "Hidden
  // members" failing here is correct: it should stop and make someone confirm
  // the button is not creeping back under a softer name.
  //
  // The button count is a deliberate pin, not a growth allowance. An honest
  // new `<button>` — a Rename, say — fails it, and whoever adds one should
  // update the number consciously, the same trade the locked case takes with
  // its subtree count above. What slips through both is a differently-worded
  // non-button control (`<div role="button">Archive Group</div>`); that gap is
  // real and accepted, but it is a gap, not a policy of letting the menu grow.
  it('offers colour, group order, duplicate and delete on an unlocked group, and nothing that hides', () => {
    renderGroup();
    fireEvent.contextMenu(screen.getByText('G'));
    expect(screen.getByRole('button', { name: /delete group/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /bring forward/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /send backward/i })).toBeInTheDocument();
    const titles = [...document.querySelectorAll('.context-menu-title')].map((n) => n.textContent);
    // The third, empty title is AnnotationSizeControl's own
    // `<div className="context-menu-title">{labels.width}</div>` — this
    // suite's LABELS constant does not define `width`, so it renders empty
    // rather than absent; still a real title slot, just an untranslated one
    // in this test's fixture.
    expect(titles).toEqual(['Group Color', 'Text colour', 'Group order', '']);
    expect(document.querySelectorAll('.color-button:not(.text-color-button)')).toHaveLength(6);
    expect(document.querySelectorAll('.text-color-button')).toHaveLength(
      GROUP_TEXT_COLORS.length + 1
    );
    const menu = document.querySelector('.graph-group-context-menu');
    // Not `queryByRole('button', …)`: a `div` or `a` labelled Hide Group is a
    // working control that a role query reports as absent. Text sees it.
    expect(menu.textContent).not.toMatch(/hid(e|den|ing)/i);
    // Six fill swatches, the text-colour swatches (Auto plus
    // GROUP_TEXT_COLORS), two group-order buttons, the non-drag size
    // control's Apply button (its number inputs are not <button>s),
    // Duplicate and Delete Group.
    expect(screen.getByRole('button', { name: /duplicate/i })).toBeInTheDocument();
    expect(menu.querySelectorAll('button')).toHaveLength(11 + GROUP_TEXT_COLORS.length + 1);
  });

  it('unlocks the group and publishes the change', () => {
    const { notifyChange } = renderGroup(lockedData);
    fireEvent.contextMenu(screen.getByText('G'));
    fireEvent.click(screen.getByRole('button', { name: /unlock/i }));
    // Counts, not just contents. Reading only the last `setNodes` call and
    // matching `notifyChange` with any call let a `removeGroupKeepChildren()`
    // inserted ahead of the unlock body pass every assertion here — clicking
    // Unlock destroyed the group and 21/21 still went green. Unlock does
    // exactly one of each; anything else on this button is a second.
    expect(hoisted.setNodes).toHaveBeenCalledTimes(1);
    expect(notifyChange).toHaveBeenCalledTimes(1);
    const updater = hoisted.setNodes.mock.calls.at(-1)[0];
    const updated = updater([{ id: 'group-1', data: lockedData, draggable: false }])[0];
    expect(updated.data.locked).toBe(false);
    // No local path recomputes a group's `draggable`, so clearing only
    // `data.locked` would give back the menu but leave the box pinned until
    // reload. It must go back to `undefined`, not `true`: ReactFlow treats an
    // explicit boolean as an override of the canvas-wide `nodesDraggable`
    // switch, so `true` would keep the group draggable during a freehand
    // stroke, which that switch exists to prevent.
    expect(updated.draggable).toBeUndefined();
    expect('draggable' in updated).toBe(true);
    // Without this the unlock is purely local: no op is published, so the
    // group is locked again on reload and no collaborator ever sees it.
    expect(notifyChange).toHaveBeenCalledWith('style');
  });

  it('withholds the resize handles while the group is locked', () => {
    renderGroup(lockedData);
    // The NodeResizer stub renders only when isVisible is true.
    expect(screen.queryByTestId('resize')).toBeNull();
  });

  it('keeps the full menu and the resizer when the group is not locked', () => {
    renderGroup();
    expect(screen.getByTestId('resize')).toBeInTheDocument();
    fireEvent.contextMenu(screen.getByText('G'));
    expect(screen.queryByRole('button', { name: /unlock/i })).toBeNull();
    expect(screen.getByRole('button', { name: /delete group/i })).toBeInTheDocument();
    expect(document.querySelectorAll('.color-button:not(.text-color-button)')).toHaveLength(6);
  });

  // smallfix-groupnode-colour-swatch-no-active-marker: the swatch grid had no
  // indication of the group's current colour at all, the same gap PR #510
  // fixed for the sibling annotation menus (see ArrowNode.test.jsx's "marks
  // the swatch matching the current colour as active" case).
  it('marks the swatch matching the current colour as active, and no other', () => {
    renderGroup({ label: 'G', color: '#F97316' });
    fireEvent.contextMenu(screen.getByText('G'));

    const buttons = [...document.querySelectorAll('.color-button')];
    const active = buttons.find((b) => b.style.backgroundColor === 'rgb(249, 115, 22)');
    const inactive = buttons.find((b) => b.style.backgroundColor === 'rgb(100, 108, 255)');
    expect(active.className).toContain('active');
    expect(inactive.className).not.toContain('active');
  });

  it('refuses to open the rename input while the group is locked', () => {
    const { notifyChange } = renderGroup(lockedData);
    fireEvent.doubleClick(screen.getByText('G'));
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(notifyChange).not.toHaveBeenCalled();
  });

  it('closes the rename input as soon as the lock arrives, rather than letting it fill', () => {
    const notifyChange = vi.fn();
    const notifyRemoteLockedAttempt = vi.fn();
    const { rerender } = renderGroup(
      { label: 'G', color: '#646cff' },
      notifyChange,
      notifyRemoteLockedAttempt
    );
    fireEvent.doubleClick(screen.getByText('G'));
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Team map' } });
    rerender(
      <AnnotationContext.Provider
        value={{ notifyChange, notifyRemoteLockedAttempt, labels: { unlock: 'Unlock' } }}
      >
        <GroupNode id="group-1" data={lockedData} selected />
      </AnnotationContext.Provider>
    );
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(hoisted.setNodes).not.toHaveBeenCalled();
    expect(notifyChange).not.toHaveBeenCalled();
  });

  it('drops the abandoned draft, so a later unlock does not resurrect it', () => {
    // Closing the input is not enough on its own: `editedLabel` is component
    // state that outlives it. Without the reset, unlocking and double-clicking
    // again pre-fills the input with the text the lock refused, and the next
    // blur commits it as a rename nobody asked for.
    const notifyChange = vi.fn();
    const notifyRemoteLockedAttempt = vi.fn();
    const unlockedData = { label: 'G', color: '#646cff' };
    const { rerender } = renderGroup(unlockedData, notifyChange, notifyRemoteLockedAttempt);
    const withData = (data) => (
      <AnnotationContext.Provider
        value={{ notifyChange, notifyRemoteLockedAttempt, labels: { unlock: 'Unlock' } }}
      >
        <GroupNode id="group-1" data={data} selected />
      </AnnotationContext.Provider>
    );
    fireEvent.doubleClick(screen.getByText('G'));
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Abandoned' } });
    rerender(withData(lockedData));
    rerender(withData(unlockedData));
    fireEvent.doubleClick(screen.getByText('G'));
    expect(screen.getByRole('textbox')).toHaveValue('G');
    fireEvent.blur(screen.getByRole('textbox'));
    expect(hoisted.setNodes).not.toHaveBeenCalled();
    expect(notifyChange).not.toHaveBeenCalled();
  });

  it('surfaces the attempt instead of unlocking while another client holds the claim', () => {
    // The menu cannot be opened under a remote claim, so the unlock handler is
    // reached only if the claim arrives while the menu is already open. It must
    // still refuse rather than write.
    const { notifyChange, notifyRemoteLockedAttempt, rerender } = renderGroup(lockedData);
    fireEvent.contextMenu(screen.getByText('G'));
    rerender(
      <AnnotationContext.Provider
        value={{ notifyChange, notifyRemoteLockedAttempt, labels: { unlock: 'Unlock' } }}
      >
        <GroupNode id="group-1" data={{ ...lockedData, remoteLease: REMOTE_CLAIM }} selected />
      </AnnotationContext.Provider>
    );
    fireEvent.click(screen.getByRole('button', { name: /unlock/i }));
    expect(notifyRemoteLockedAttempt).toHaveBeenCalledTimes(1);
    expect(hoisted.setNodes).not.toHaveBeenCalled();
    expect(notifyChange).not.toHaveBeenCalled();
  });
});

// smallfix-group-annotation-has-no-layer-control /
// dec-annotation-group-background-layering: group backgrounds relative to
// each other only. Never against a graph node or any other annotation kind
// (that invariant is structural — reorderNodesForParentChild's own
// bucketing plus GroupNode.css's z-index pin — and covered at the
// reorderNodesForParentChild/resolveGroupOrderZ level, not here), and never
// touching member position/z/parentId (also covered at that level, in
// reorderNodesForParentChild.test.js). What is specific to this component:
// the buttons themselves, and the two guards every other mutation here has
// (persisted lock, live remote edit lease).
describe('GroupNode group-order layer control', () => {
  beforeEach(() => vi.clearAllMocks());

  it('bring forward writes a z past the other group and reorders the canvas', () => {
    const other = { id: 'group-2', type: 'group', data: { z: 0 } };
    const { notifyChange } = renderGroup({ label: 'G', color: '#646cff' }, vi.fn(), vi.fn(), {
      canvasNodes: [
        { id: 'group-1', type: 'group', data: { label: 'G', color: '#646cff' } },
        other,
      ],
    });
    fireEvent.contextMenu(screen.getByText('G'));
    fireEvent.click(screen.getByRole('button', { name: /bring forward/i }));
    expect(notifyChange).toHaveBeenCalledWith('style');
    const updater = hoisted.setNodes.mock.calls.at(-1)[0];
    const result = updater([
      { id: 'group-1', type: 'group', data: { label: 'G', color: '#646cff' } },
      other,
    ]);
    const g1 = result.find((n) => n.id === 'group-1');
    expect(g1.data.z).toBe(1);
    // The other group's own data is untouched — only the clicked group's z
    // changed, matching resolveGroupOrderZ's single-write contract.
    expect(result.find((n) => n.id === 'group-2').data).toEqual({ z: 0 });
  });

  it('send backward writes a z behind the other group', () => {
    const other = { id: 'group-2', type: 'group', data: { z: 0 } };
    renderGroup({ label: 'G', color: '#646cff' }, vi.fn(), vi.fn(), {
      canvasNodes: [
        { id: 'group-1', type: 'group', data: { label: 'G', color: '#646cff' } },
        other,
      ],
    });
    fireEvent.contextMenu(screen.getByText('G'));
    fireEvent.click(screen.getByRole('button', { name: /send backward/i }));
    const updater = hoisted.setNodes.mock.calls.at(-1)[0];
    const result = updater([
      { id: 'group-1', type: 'group', data: { label: 'G', color: '#646cff' } },
      other,
    ]);
    expect(result.find((n) => n.id === 'group-1').data.z).toBe(-1);
  });

  it('is a silent no-op when this is the only group on the canvas', () => {
    const { notifyChange } = renderGroup(); // renderGroup's default seeds only this one group
    fireEvent.contextMenu(screen.getByText('G'));
    fireEvent.click(screen.getByRole('button', { name: /bring forward/i }));
    expect(hoisted.setNodes).not.toHaveBeenCalled();
    expect(notifyChange).not.toHaveBeenCalled();
  });

  it('is a silent no-op when this group is already alone at that end among groups', () => {
    const other = { id: 'group-2', type: 'group', data: { z: -5 } };
    const { notifyChange } = renderGroup({ label: 'G', color: '#646cff', z: 0 }, vi.fn(), vi.fn(), {
      canvasNodes: [
        { id: 'group-1', type: 'group', data: { label: 'G', color: '#646cff', z: 0 } },
        other,
      ],
    });
    fireEvent.contextMenu(screen.getByText('G'));
    // group-1 (z 0) is already in front of group-2 (z -5).
    fireEvent.click(screen.getByRole('button', { name: /bring forward/i }));
    expect(hoisted.setNodes).not.toHaveBeenCalled();
    expect(notifyChange).not.toHaveBeenCalled();
  });

  it('refuses and surfaces the attempt under a live remote edit lease, publishing nothing', () => {
    const other = { id: 'group-2', type: 'group', data: { z: 0 } };
    const { notifyChange, notifyRemoteLockedAttempt, rerender } = renderGroup(
      { label: 'G', color: '#646cff' },
      vi.fn(),
      vi.fn(),
      {
        canvasNodes: [
          { id: 'group-1', type: 'group', data: { label: 'G', color: '#646cff' } },
          other,
        ],
      }
    );
    fireEvent.contextMenu(screen.getByText('G'));
    rerender(
      <AnnotationContext.Provider
        value={{ notifyChange, notifyRemoteLockedAttempt, labels: LABELS }}
      >
        <GroupNode
          id="group-1"
          data={{ label: 'G', color: '#646cff', remoteLease: REMOTE_CLAIM }}
          selected
        />
      </AnnotationContext.Provider>
    );
    fireEvent.click(screen.getByRole('button', { name: /bring forward/i }));
    expect(notifyRemoteLockedAttempt).toHaveBeenCalledTimes(1);
    expect(hoisted.setNodes).not.toHaveBeenCalled();
    expect(notifyChange).not.toHaveBeenCalled();
  });

  it('the row is absent entirely on a locked group, closing the same hole a bare markup check would leave', () => {
    // Mirrors the existing "offers unlock and duplicate and nothing else" pin: locked
    // withholds recolour/delete AND the new group-order row, all in one
    // branch.
    renderGroup({ label: 'G', color: '#646cff', locked: true });
    fireEvent.contextMenu(screen.getByText('G'));
    expect(screen.queryByRole('button', { name: /bring forward/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /send backward/i })).toBeNull();
  });
});

describe('GroupNode duplicate', () => {
  beforeEach(() => vi.clearAllMocks());

  it.each([false, true])(
    'copies the box only, unlocked, and leaves members in the original (locked: %s)',
    (locked) => {
      const data = { label: 'G', description: 'D', color: '#10B981', textColor: '#fff', z: 2 };
      const source = {
        id: 'group-1',
        type: 'group',
        position: { x: 10, y: 20 },
        style: { width: 400, height: 250 },
        data: { ...data, locked },
        draggable: locked ? false : undefined,
      };
      const member = { id: 'n1', type: 'custom', parentId: 'group-1', position: { x: 5, y: 5 } };
      const { notifyChange } = renderGroup(source.data, vi.fn(), vi.fn(), {
        canvasNodes: [source, member],
      });
      fireEvent.contextMenu(screen.getByText('G'));
      fireEvent.click(screen.getByRole('button', { name: /duplicate/i }));

      const result = hoisted.setNodes.mock.calls.at(-1)[0]([source, member]);
      expect(result).toHaveLength(3);
      expect(result).toContain(source);
      expect(result).toContain(member);
      const copy = result.find((n) => n !== source && n !== member);
      expect(copy.id).not.toBe('group-1');
      expect(copy).toMatchObject({
        type: 'group',
        position: { x: 10 + DUPLICATE_OFFSET, y: 20 + DUPLICATE_OFFSET },
        style: source.style,
        data: { ...data, locked: false },
      });
      // `true` would override the canvas-wide `nodesDraggable` switch.
      expect(copy.draggable).toBeUndefined();
      expect(notifyChange).toHaveBeenCalledExactlyOnceWith('create');
    }
  );
});
