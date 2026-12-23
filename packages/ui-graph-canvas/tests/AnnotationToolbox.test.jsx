// covers: packages/ui-graph-canvas/src/components/AnnotationToolbox.jsx
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, act, within } from '@testing-library/react';
import AnnotationToolbox from '../src/components/AnnotationToolbox';
import { resolveTokens } from '../../../scripts/check_literal_colors.mjs';

// Read the stylesheet as text: jsdom applies no layout and vitest resolves a
// CSS import to an empty module, so the only way to assert a rule from here is
// to read the source. Named so the limitation is obvious at the call site.
// Tokens resolve to their fallbacks, as the package renders on its own.
function readStylesheet(file = 'AnnotationToolbox.css') {
  const css = readFileSync(join(process.cwd(), 'src/components', file), 'utf8');
  return resolveTokens(css, new Map());
}

// Opens the shape slot's picker and selects `name` (a role name regex) from
// it, scoped to the picker panel (`within`) so an ambiguous match against the
// slot's own current-shape button — e.g. selecting "Rectangle" while the slot
// is already showing "Rectangle" — can never occur.
function selectShapeVariant(name) {
  fireEvent.click(screen.getByRole('button', { name: /choose a shape/i }));
  const picker = screen.getByRole('group', { name: /^shapes$/i });
  fireEvent.click(within(picker).getByRole('button', { name }));
}

function selectIconVariant(name) {
  fireEvent.click(screen.getByRole('button', { name: /choose an icon/i }));
  const picker = screen.getByRole('group', { name: /^icons$/i });
  fireEvent.click(within(picker).getByRole('button', { name }));
}

// jsdom has no PointerEvent constructor — build one from MouseEvent, the same
// pattern GraphCanvasFreehandDrawing.test.jsx and GraphCanvasTouch.test.jsx
// use for the identical limitation. Module-scoped (not just inside the
// 'drag-to-create' describe below) so the 'shape slot' describe can drive the
// same coarse-pointer drag path.
function pointerEvent(type, { pointerId = 1, clientX = 0, clientY = 0 } = {}) {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, clientX, clientY });
  Object.defineProperty(event, 'pointerId', { value: pointerId });
  return event;
}

// The pointer handlers are attached via plain addEventListener (see
// AnnotationToolbox's handlePointerDown), not React's synthetic event system,
// so a dispatch outside act() leaves the resulting state update unflushed
// when the very next line asserts on it.
function dispatch(target, event) {
  act(() => {
    target.dispatchEvent(event);
  });
}

describe('AnnotationToolbox', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('renders collapsed by default, showing only the toggle', () => {
    render(<AnnotationToolbox onCreate={vi.fn()} />);
    expect(screen.getByTestId('annotation-toolbox')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /add annotation/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^note$/i })).not.toBeInTheDocument();
  });

  it('expands to show every wired annotation kind on toggle click, with slots standing in for shapes and icons', () => {
    render(<AnnotationToolbox onCreate={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

    expect(screen.getByRole('button', { name: /^note$/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^text$/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^label$/i })).not.toBeInTheDocument();
    // The shape slot shows the default shape (rectangle) as its own name;
    // every other variant now lives in the picker, not as a top-level button.
    expect(screen.getByRole('button', { name: /^rectangle$/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^circle$/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^triangle$/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^rhombus$/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^hexagon$/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^process arrow$/i })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^icon: check$/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /choose an icon/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^vote dot$/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^image$/i })).toBeInTheDocument();
  });

  it('collapses again on a second toggle click', () => {
    render(<AnnotationToolbox onCreate={vi.fn()} />);
    const toggle = screen.getByRole('button', { name: /add annotation/i });
    fireEvent.click(toggle);
    expect(screen.getByRole('button', { name: /^note$/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /collapse annotation toolbox/i }));
    expect(screen.queryByRole('button', { name: /^note$/i })).not.toBeInTheDocument();
  });

  it.each([
    [/choose an icon/i, /^icons$/i],
    [/choose a vote dot colour/i, /^vote dot colours$/i],
  ])('keeps picker choices named and titled without captions (%s)', (opener, group) => {
    render(<AnnotationToolbox onCreate={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
    fireEvent.click(screen.getByRole('button', { name: opener }));
    const picker = screen.getByRole('group', { name: group });
    expect(picker.querySelector('.tool-slot-picker-item-label')).toBeNull();
    for (const button of within(picker).getAllByRole('button')) {
      expect(button.getAttribute('aria-label')).toBeTruthy();
      expect(button.title).toBe(button.getAttribute('aria-label'));
    }
  });

  it('calls onCreate with the kind for note/text', () => {
    const onCreate = vi.fn();
    render(<AnnotationToolbox onCreate={onCreate} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

    fireEvent.click(screen.getByRole('button', { name: /^note$/i }));
    expect(onCreate).toHaveBeenLastCalledWith('note', undefined);

    fireEvent.click(screen.getByRole('button', { name: /^text$/i }));
    expect(onCreate).toHaveBeenLastCalledWith('text', undefined);

    expect(screen.queryByRole('button', { name: /^label$/i })).not.toBeInTheDocument();
  });

  // Every accepted content.shape variant is still offered — now via the
  // shape slot's picker rather than its own top-level button
  // (docs/ANNOTATION_CONTRACT.md, `shape` row).
  it.each([
    [/^rectangle$/i, 'rectangle'],
    [/^circle$/i, 'circle'],
    [/^triangle$/i, 'triangle'],
    [/^rhombus$/i, 'rhombus'],
    [/^hexagon$/i, 'hexagon'],
    [/^process arrow$/i, 'process_arrow'],
  ])(
    'calls onCreate with the shape kind and the %s variant once selected in the picker',
    (name, shape) => {
      const onCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      selectShapeVariant(name);
      expect(screen.queryByRole('group', { name: /^shapes$/i })).not.toBeInTheDocument();

      // Selecting made the slot itself this shape; clicking it creates it.
      fireEvent.click(screen.getByRole('button', { name }));
      expect(onCreate).toHaveBeenLastCalledWith('shape', { shape });
    }
  );

  it('draws the process shape toolbox icon as a process block, not as an arrow glyph', () => {
    const onCreate = vi.fn();
    render(<AnnotationToolbox onCreate={onCreate} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

    fireEvent.click(screen.getByRole('button', { name: /choose a shape/i }));
    const picker = screen.getByRole('group', { name: /^shapes$/i });
    const processOption = within(picker).getByRole('button', { name: /^process arrow$/i });
    expect(
      processOption.querySelector('.annotation-toolbox-shape-glyph--process-arrow')
    ).toBeTruthy();
    expect(processOption.querySelector('.tool-slot-picker-item-glyph').textContent).not.toContain(
      '➜'
    );

    fireEvent.click(processOption);
    const processSlot = screen.getByRole('button', { name: /^process arrow$/i });
    expect(
      processSlot.querySelector('.annotation-toolbox-shape-glyph--process-arrow')
    ).toBeTruthy();
    expect(processSlot.querySelector('.annotation-toolbox-item-glyph').textContent).not.toContain(
      '➜'
    );

    const css = readStylesheet();
    expect(css).toMatch(
      /\.annotation-toolbox-shape-glyph--process-arrow \{[^}]*clip-path:\s*polygon\(0% 0%, 70% 0%, 100% 50%, 70% 100%, 0% 100%\)/
    );

    fireEvent.click(processSlot);
    expect(onCreate).toHaveBeenLastCalledWith('shape', { shape: 'process_arrow' });
  });

  it('calls onCreate with the image kind and no options, like the other simple kinds', () => {
    const onCreate = vi.fn();
    render(<AnnotationToolbox onCreate={onCreate} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

    fireEvent.click(screen.getByRole('button', { name: /^image$/i }));
    expect(onCreate).toHaveBeenLastCalledWith('image', undefined);
  });

  it('calls onCreate with the icon kind and default icon option', () => {
    const onCreate = vi.fn();
    render(<AnnotationToolbox onCreate={onCreate} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

    fireEvent.click(screen.getByRole('button', { name: /^icon: check$/i }));
    expect(onCreate).toHaveBeenLastCalledWith('icon', { icon: 'check' });
  });

  it('creates directly on Enter/Space instead of arming, so a keyboard user can still place', () => {
    // Arming is a pointer contract: what completes it is a pointerdown on the
    // canvas. Routing keyboard activation through it too would leave a
    // keyboard user with a live tool and no way to place anything — removing
    // the only keyboard route to a standalone annotation.
    const onCreate = vi.fn();
    const onSelectTool = vi.fn();
    render(<AnnotationToolbox onCreate={onCreate} onSelectTool={onSelectTool} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

    fireEvent.keyDown(screen.getByRole('button', { name: /^note$/i }), { key: 'Enter' });
    expect(onCreate).toHaveBeenLastCalledWith('note', undefined);

    fireEvent.keyDown(screen.getByRole('button', { name: /^vote dot$/i }), { key: ' ' });
    expect(onCreate).toHaveBeenLastCalledWith('vote_dot', { color: '#94a3b8' });

    // The pointer path is untouched: a click still arms.
    fireEvent.click(screen.getByRole('button', { name: /^note$/i }));
    expect(onSelectTool).toHaveBeenLastCalledWith('note', undefined);
  });

  it('arms rather than creates when Enter lands on a tool with nothing to create', () => {
    // `select`, `eraser`, `freehand` and `image` are not kinds
    // `createAnnotation` can build: passing one through fell out of every
    // branch into its terminal `else` and produced an ARROW, so
    // keyboard-activating the Select tool dropped an arrow on the canvas.
    const onCreate = vi.fn();
    const onSelectTool = vi.fn();
    render(<AnnotationToolbox onCreate={onCreate} onSelectTool={onSelectTool} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

    for (const name of [/^select$/i, /^eraser$/i, /^freehand$/i, /^image$/i]) {
      fireEvent.keyDown(screen.getByRole('button', { name }), { key: 'Enter' });
    }

    expect(onCreate).not.toHaveBeenCalled();
    expect(onSelectTool.mock.calls.map((c) => c[0])).toEqual([
      'select',
      'eraser',
      'freehand',
      'image',
    ]);
  });

  it('ignores auto-repeat, so holding the key does not spray objects', () => {
    const onCreate = vi.fn();
    render(<AnnotationToolbox onCreate={onCreate} onSelectTool={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

    const note = screen.getByRole('button', { name: /^note$/i });
    fireEvent.keyDown(note, { key: 'Enter' });
    fireEvent.keyDown(note, { key: 'Enter', repeat: true });
    fireEvent.keyDown(note, { key: 'Enter', repeat: true });

    expect(onCreate).toHaveBeenCalledTimes(1);
  });

  it('does not report a pressed state for image, which never becomes the armed tool', () => {
    render(<AnnotationToolbox onCreate={vi.fn()} onSelectTool={vi.fn()} activeKind="select" />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
    expect(screen.getByRole('button', { name: /^image$/i })).not.toHaveAttribute('aria-pressed');
    expect(screen.getByRole('button', { name: /^select$/i })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
  });

  it('calls onCreate with the vote_dot kind and the slot’s current colour', () => {
    // vote_dot is a collapsed slot now, like shape and icon, where the variant
    // IS the colour — placing a run of dots in one colour was otherwise eight
    // trips through the property editor to recolour each default-grey dot.
    const onCreate = vi.fn();
    render(<AnnotationToolbox onCreate={onCreate} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

    fireEvent.click(screen.getByRole('button', { name: /^vote dot$/i }));
    expect(onCreate).toHaveBeenLastCalledWith('vote_dot', { color: '#94a3b8' });
  });

  it('creates the colour picked in the vote-dot slot, and previews it on the button', () => {
    const onCreate = vi.fn();
    render(<AnnotationToolbox onCreate={onCreate} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

    fireEvent.click(screen.getByRole('button', { name: /choose a vote dot colour/i }));
    const picker = screen.getByRole('group', { name: /^vote dot colours$/i });
    fireEvent.click(within(picker).getByRole('button', { name: '#eab308' }));

    expect(onCreate).toHaveBeenLastCalledWith('vote_dot', { color: '#eab308' });
    // The slot shows the colour it will place, so the toolbox answers "which
    // colour am I about to drop?" without opening the picker.
    const swatch = screen
      .getByRole('button', { name: /^vote dot$/i })
      .querySelector('.annotation-toolbox-visual--vote-dot');
    expect(swatch.style.backgroundColor).toBe('rgb(234, 179, 8)');
  });

  it('accepts a labels override so the host app can localize it', () => {
    render(
      <AnnotationToolbox
        onCreate={vi.fn()}
        labels={{ toggleExpand: 'Lägg till kommentar', note: 'Anteckning' }}
      />
    );
    expect(screen.getByRole('button', { name: /lägg till kommentar/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /lägg till kommentar/i }));
    expect(screen.getByRole('button', { name: /^anteckning$/i })).toBeInTheDocument();
  });

  it('gives every item a fixed square cell and takes the caption out of the flow', () => {
    // The reported defect: with the caption inside the button, a row holding
    // a two-word name ("Process arrow") grew taller than the row above it.
    // flex-wrap sizes each line to its own content, so evenness has to come
    // from the cells being identical — no amount of stretching inside a
    // button evens out two lines of different heights.
    //
    // jsdom does no layout, so this asserts the rule rather than the rendered
    // height. That is a real limitation and worth naming: a rule that is
    // present but overridden would still pass here. It does, however, fail if
    // the fix is reverted, which the structural assertion it replaces did not
    // — that one held for main's markup too.
    const css = readStylesheet();
    const cell = css.match(/\.annotation-toolbox-item \{([^}]*)\}/);
    expect(cell).toBeTruthy();
    expect(cell[1]).toMatch(/width:\s*44px/);
    expect(cell[1]).toMatch(/height:\s*44px/);

    const caption = css.match(/\.annotation-toolbox-item-label \{([^}]*)\}/);
    expect(caption).toBeTruthy();
    expect(caption[1]).toMatch(/display:\s*none/);

    // And the element the rule reveals actually exists, once per item. Every
    // other assertion about the caption reads the stylesheet, so without this
    // the touch and keyboard fallback that justifies dropping the visible
    // names could be deleted from the markup with the suite still green.
    render(<AnnotationToolbox onCreate={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
    const items = document.querySelectorAll('.annotation-toolbox-item');
    const captions = document.querySelectorAll('.annotation-toolbox-item-label');
    expect(items.length).toBeGreaterThan(1);
    expect(captions.length).toBe(items.length);
    expect([...captions].every((c) => c.textContent.trim())).toBe(true);
  });

  it('never captions the items, so the row stays one line on any pointer', () => {
    // Inverted from what this test used to assert (task-annotation-toolbox-
    // icons-only). The visible caption existed because a coarse pointer has
    // no hover to reveal a tooltip — but widening every cell to fit a word
    // is what wrapped the row onto a second line, and a two-row toolbox costs
    // canvas height exactly where a phone has least of it. The glyph carries
    // the meaning, the aria-label carries the name (asserted by the test
    // below), and the tooltip still covers hover-capable pointers.
    render(<AnnotationToolbox onCreate={vi.fn()} touch />);
    expect(screen.getByTestId('annotation-toolbox').className).toContain(
      'annotation-toolbox--touch'
    );

    const css = readStylesheet();
    // The sheet variant keeps its caption — it is a dedicated full-width
    // surface inside the mobile BottomSheet, where a caption costs no canvas.
    expect(css).toMatch(
      /\.annotation-toolbox--sheet \.annotation-toolbox-item-label \{[^}]*display:\s*inline/
    );
    // The labelled bar and sheet are the only variants that reveal captions.
    const withoutSheetRule = css.replace(
      /\.annotation-toolbox--(?:sheet|bar) \.annotation-toolbox-item-label \{[^}]*\}/g,
      ''
    );
    expect(withoutSheetRule).not.toMatch(
      /\.annotation-toolbox-item-label \{[^}]*display:\s*inline/
    );
    // The row must not be allowed to wrap; that is the outcome the caption
    // removal exists to guarantee.
    expect(css).toMatch(/\.annotation-toolbox-items \{[^}]*flex-wrap:\s*nowrap/);
  });

  it('keeps the name as the accessible label while the tooltip carries the description', () => {
    // Losing the visible caption must not lose the accessible name: a hover
    // description is not reachable by a screen reader or by touch.
    render(<AnnotationToolbox onCreate={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

    const note = screen.getByRole('button', { name: /^note$/i });
    // No `title`: it would give the same text a second, native tooltip on top
    // of the styled one — the clutter this redesign exists to reduce.
    expect(note).not.toHaveAttribute('title');
    expect(screen.queryByRole('tooltip')).toBeNull();
    expect(note).not.toHaveAttribute('aria-describedby');

    fireEvent.mouseEnter(note);
    const tip = screen.getByRole('tooltip');
    expect(tip).toHaveTextContent('Add a sticky note');
    // Referenced, not orphaned: the description reaches assistive tech
    // through the button rather than as a stray node.
    expect(note.getAttribute('aria-describedby')).toBe(tip.id);
    fireEvent.mouseLeave(note);
    expect(screen.queryByRole('tooltip')).toBeNull();
  });

  it('dismisses the description when the item is used, so a tap does not strand it', () => {
    // A tap fires the emulated mouseenter but no mouseleave until the user
    // touches something else, so without this the tooltip stays on screen
    // after the item has been used — on exactly the devices where the design
    // says captions replace it.
    render(<AnnotationToolbox onCreate={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

    const note = screen.getByRole('button', { name: /^note$/i });
    fireEvent.mouseEnter(note);
    expect(screen.getByRole('tooltip')).toBeInTheDocument();
    fireEvent.click(note);
    expect(screen.queryByRole('tooltip')).toBeNull();
  });

  it('shows the description on keyboard focus too, not only on hover', () => {
    // A pointer-only affordance would make the descriptions unreachable by
    // keyboard, which is the accessibility trap in replacing captions with
    // hover text.
    render(<AnnotationToolbox onCreate={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

    fireEvent.focus(screen.getByRole('button', { name: /^freehand$/i }));
    expect(screen.getByRole('tooltip')).toHaveTextContent('Draw a freehand stroke');
  });

  it('translates the descriptions through the same labels prop as the names', () => {
    render(
      <AnnotationToolbox
        onCreate={vi.fn()}
        labels={{
          toggleExpand: 'Lägg till kommentar',
          note: 'Anteckning',
          noteHint: 'Lägg till en klisterlapp',
        }}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: /lägg till kommentar/i }));
    fireEvent.mouseEnter(screen.getByRole('button', { name: /^anteckning$/i }));
    expect(screen.getByRole('tooltip')).toHaveTextContent('Lägg till en klisterlapp');
  });

  it('draws toolbox visuals from one modern glyph system, with the note as a post-it', () => {
    render(<AnnotationToolbox onCreate={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

    const note = screen.getByRole('button', { name: /^note$/i });
    expect(note.querySelector('.annotation-toolbox-visual--note')).toBeTruthy();
    expect(note.querySelector('.annotation-toolbox-item-glyph').textContent).not.toContain('🗒');

    // 'select' and 'eraser' are the two mode tools (task-annotation-tool-modes)
    // and draw from the same pseudo-element glyph system as everything else,
    // rather than reaching for an emoji that renders differently per platform.
    for (const name of ['text', 'vote-dot', 'image', 'freehand', 'select', 'eraser']) {
      expect(document.querySelector(`.annotation-toolbox-visual--${name}`)).toBeTruthy();
    }
    expect(document.querySelector('.annotation-toolbox-icon-glyph')).toBeTruthy();

    const css = readStylesheet();
    expect(css).toMatch(/\.annotation-toolbox-visual--note \{[^}]*background:\s*#fde047/);
    expect(css).toMatch(/\.annotation-toolbox-visual--note::before \{[^}]*bottom:\s*0/);
    // The icon slot draws the bare glyph (task-annotation-icon-no-chrome):
    // the circular ring/fill it used to carry is gone, here and on the canvas
    // annotation itself, so the preview matches what actually gets drawn.
    expect(css).toMatch(/\.annotation-toolbox-icon-glyph \{[^}]*border:\s*none/);
    expect(css).toMatch(/\.annotation-toolbox-icon-glyph \{[^}]*background:\s*transparent/);
  });

  it('applies the compact modifier class for narrow/touch viewports', () => {
    render(<AnnotationToolbox onCreate={vi.fn()} compact />);
    expect(screen.getByTestId('annotation-toolbox').className).toContain(
      'annotation-toolbox--compact'
    );
    expect(readStylesheet()).toMatch(
      /\.annotation-toolbox--compact \.annotation-toolbox-item--draggable \{[^}]*touch-action:\s*pan-x/
    );
  });

  describe('variant="sheet" (mobile shared-surface integration)', () => {
    it('is expanded from the start, with no toggle button to expand', () => {
      render(<AnnotationToolbox onCreate={vi.fn()} variant="sheet" />);

      expect(screen.queryByRole('button', { name: /add annotation/i })).not.toBeInTheDocument();
      expect(
        screen.queryByRole('button', { name: /collapse annotation toolbox/i })
      ).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: /^note$/i })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /^rectangle$/i })).toBeInTheDocument();
    });

    it('applies the sheet modifier class and not the toolbar toggle chrome', () => {
      render(<AnnotationToolbox onCreate={vi.fn()} variant="sheet" />);
      const toolbox = screen.getByTestId('annotation-toolbox');
      expect(toolbox).toHaveClass('annotation-toolbox--sheet');
      expect(toolbox.querySelector('.annotation-toolbox-toggle')).toBeNull();
    });

    it('still creates every kind exactly as the toolbar variant does', () => {
      const onCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} variant="sheet" />);

      fireEvent.click(screen.getByRole('button', { name: /^note$/i }));
      expect(onCreate).toHaveBeenCalledWith('note', undefined);
    });

    it('defaults to the toolbar variant (collapsed, own toggle) when no variant prop is given', () => {
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      expect(screen.getByTestId('annotation-toolbox')).not.toHaveClass('annotation-toolbox--sheet');
      expect(screen.getByRole('button', { name: /add annotation/i })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /^note$/i })).not.toBeInTheDocument();
    });
  });

  describe('drag-to-create', () => {
    it('is HTML5-draggable by default (fine pointer) for every kind that creates an object', () => {
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      expect(screen.getByRole('button', { name: /^note$/i })).toHaveAttribute('draggable', 'true');
      expect(screen.getByRole('button', { name: /^rectangle$/i })).toHaveAttribute(
        'draggable',
        'true'
      );
    });

    it('never makes image or freehand draggable, on a fine pointer or a coarse one', () => {
      for (const touch of [false, true]) {
        const { unmount } = render(<AnnotationToolbox onCreate={vi.fn()} touch={touch} />);
        fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

        expect(screen.getByRole('button', { name: /^image$/i })).toHaveAttribute(
          'draggable',
          'false'
        );
        expect(screen.getByRole('button', { name: /^freehand$/i })).toHaveAttribute(
          'draggable',
          'false'
        );
        unmount();
      }
    });

    it('sets the annotation-kind dataTransfer payload on dragstart for a plain kind', () => {
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const setData = vi.fn();
      fireEvent.dragStart(screen.getByRole('button', { name: /^note$/i }), {
        dataTransfer: { setData, effectAllowed: '' },
      });
      expect(setData).toHaveBeenCalledWith(
        'application/annotation-kind',
        JSON.stringify({ kind: 'note' })
      );
    });

    it("includes the shape option in the dataTransfer payload for the slot's current shape variant", () => {
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
      selectShapeVariant(/^hexagon$/i);

      const setData = vi.fn();
      fireEvent.dragStart(screen.getByRole('button', { name: /^hexagon$/i }), {
        dataTransfer: { setData, effectAllowed: '' },
      });
      expect(setData).toHaveBeenCalledWith(
        'application/annotation-kind',
        JSON.stringify({ kind: 'shape', shape: 'hexagon' })
      );
    });

    it("includes the icon option in the dataTransfer payload for the slot's current icon variant", () => {
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
      selectIconVariant(/^star$/i);

      const setData = vi.fn();
      fireEvent.dragStart(screen.getByRole('button', { name: /^icon: star$/i }), {
        dataTransfer: { setData, effectAllowed: '' },
      });
      expect(setData).toHaveBeenCalledWith(
        'application/annotation-kind',
        JSON.stringify({ kind: 'icon', icon: 'star' })
      );
    });

    it('never fires a dataTransfer payload for image or freehand (no dragstart handler at all)', () => {
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const setData = vi.fn();
      fireEvent.dragStart(screen.getByRole('button', { name: /^image$/i }), {
        dataTransfer: { setData, effectAllowed: '' },
      });
      fireEvent.dragStart(screen.getByRole('button', { name: /^freehand$/i }), {
        dataTransfer: { setData, effectAllowed: '' },
      });
      expect(setData).not.toHaveBeenCalled();
    });

    it('turns off native draggable on a coarse pointer, for every kind', () => {
      render(<AnnotationToolbox onCreate={vi.fn()} touch />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
      expect(screen.getByRole('button', { name: /^note$/i })).toHaveAttribute('draggable', 'false');
    });

    it.each([false, true])('creates via a coarse-pointer drag (compact=%s)', (compact) => {
      const onCreate = vi.fn();
      const onDragCreate = vi.fn();
      render(
        <AnnotationToolbox
          onCreate={onCreate}
          onDragCreate={onDragCreate}
          touch
          compact={compact}
        />
      );
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const note = screen.getByRole('button', { name: /^note$/i });
      dispatch(note, pointerEvent('pointerdown', { clientX: 100, clientY: 100 }));
      // Under the threshold: no ghost, no creation yet.
      dispatch(window, pointerEvent('pointermove', { clientX: 102, clientY: 100 }));
      expect(document.querySelector('.annotation-toolbox-drag-ghost')).toBeNull();

      // Clears the threshold: the ghost appears and follows the pointer.
      dispatch(window, pointerEvent('pointermove', { clientX: 140, clientY: 220 }));
      const ghost = document.querySelector('.annotation-toolbox-drag-ghost');
      expect(ghost).not.toBeNull();
      expect(ghost.style.left).toBe('140px');
      expect(ghost.style.top).toBe('220px');

      dispatch(window, pointerEvent('pointerup', { clientX: 150, clientY: 230 }));
      expect(onDragCreate).toHaveBeenCalledWith('note', undefined, { x: 150, y: 230 });
      expect(onCreate).not.toHaveBeenCalled();
      expect(document.querySelector('.annotation-toolbox-drag-ghost')).toBeNull();
    });

    it.each([/^note$/i, /^rectangle$/i, /^icon: check$/i])(
      'leaves compact horizontal swipes on %s to the scroller',
      (name) => {
        const onDragCreate = vi.fn();
        render(<AnnotationToolbox onCreate={vi.fn()} onDragCreate={onDragCreate} touch compact />);
        fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
        dispatch(
          screen.getByRole('button', { name }),
          pointerEvent('pointerdown', { clientX: 100, clientY: 100 })
        );
        dispatch(window, pointerEvent('pointermove', { clientX: 140, clientY: 102 }));
        expect(document.querySelector('.annotation-toolbox-drag-ghost')).toBeNull();
        dispatch(window, pointerEvent('pointerup', { clientX: 150, clientY: 103 }));
        expect(onDragCreate).not.toHaveBeenCalled();
      }
    );

    it("passes the shape option through onDragCreate for the slot's current shape variant", () => {
      const onDragCreate = vi.fn();
      render(<AnnotationToolbox onCreate={vi.fn()} onDragCreate={onDragCreate} touch />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
      selectShapeVariant(/^circle$/i);

      const circle = screen.getByRole('button', { name: /^circle$/i });
      dispatch(circle, pointerEvent('pointerdown', { clientX: 0, clientY: 0 }));
      dispatch(window, pointerEvent('pointermove', { clientX: 50, clientY: 50 }));
      dispatch(window, pointerEvent('pointerup', { clientX: 60, clientY: 60 }));

      expect(onDragCreate).toHaveBeenCalledWith('shape', { shape: 'circle' }, { x: 60, y: 60 });
    });

    it("passes the icon option through onDragCreate for the slot's current icon variant", () => {
      const onDragCreate = vi.fn();
      render(<AnnotationToolbox onCreate={vi.fn()} onDragCreate={onDragCreate} touch />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
      selectIconVariant(/^flag$/i);

      const icon = screen.getByRole('button', { name: /^icon: flag$/i });
      dispatch(icon, pointerEvent('pointerdown', { clientX: 0, clientY: 0 }));
      dispatch(window, pointerEvent('pointermove', { clientX: 50, clientY: 50 }));
      dispatch(window, pointerEvent('pointerup', { clientX: 60, clientY: 60 }));

      expect(onDragCreate).toHaveBeenCalledWith('icon', { icon: 'flag' }, { x: 60, y: 60 });
    });

    it('treats a press-and-release under the threshold as a plain click, not a drag', () => {
      const onCreate = vi.fn();
      const onDragCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} onDragCreate={onDragCreate} touch />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const note = screen.getByRole('button', { name: /^note$/i });
      dispatch(note, pointerEvent('pointerdown', { clientX: 10, clientY: 10 }));
      dispatch(window, pointerEvent('pointerup', { clientX: 11, clientY: 10 }));
      expect(onDragCreate).not.toHaveBeenCalled();

      // The tap's own click still creates normally — drag is additive.
      fireEvent.click(note);
      expect(onCreate).toHaveBeenCalledWith('note', undefined);
    });

    it('suppresses the click that follows a completed drag, without blocking the next real tap', () => {
      const onCreate = vi.fn();
      const onDragCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} onDragCreate={onDragCreate} touch />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const note = screen.getByRole('button', { name: /^note$/i });
      dispatch(note, pointerEvent('pointerdown', { clientX: 0, clientY: 0 }));
      dispatch(window, pointerEvent('pointermove', { clientX: 50, clientY: 50 }));
      dispatch(window, pointerEvent('pointerup', { clientX: 50, clientY: 50 }));
      expect(onDragCreate).toHaveBeenCalledTimes(1);

      // The synthetic click a touch release can produce right after pointerup.
      fireEvent.click(note);
      expect(onCreate).not.toHaveBeenCalled();

      // A later, unrelated tap on the same item still works.
      fireEvent.click(note);
      expect(onCreate).toHaveBeenCalledWith('note', undefined);
    });

    it('does not let a second pointer’s own gesture on a different item disturb the first pointer’s pending suppression', () => {
      // Regression test: suppression is keyed per-item (suppressClickRef is a
      // Set of item keys), not a single shared flag. A second pointer
      // starting and completing its own gesture on a DIFFERENT item while a
      // first pointer's completed drag is still in its own pending-suppress
      // window (waiting for its synthetic click, or the fallback timeout)
      // must neither erase the first item's suppression nor be swallowed by
      // it — each item's suppression is independent.
      const onCreate = vi.fn();
      const onDragCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} onDragCreate={onDragCreate} touch />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const note = screen.getByRole('button', { name: /^note$/i });
      // `text` stands in for the old `circle` shape button as "a different
      // item" here — any two distinct toolbox buttons prove the same
      // per-item independence; the shape slot collapsing six of them into
      // one is orthogonal to what this regression test is about.
      const text = screen.getByRole('button', { name: /^text$/i });

      // Pointer 1 completes a drag on `note` — opens note's suppression window.
      dispatch(note, pointerEvent('pointerdown', { pointerId: 1, clientX: 0, clientY: 0 }));
      dispatch(window, pointerEvent('pointermove', { pointerId: 1, clientX: 50, clientY: 50 }));
      dispatch(window, pointerEvent('pointerup', { pointerId: 1, clientX: 50, clientY: 50 }));
      expect(onDragCreate).toHaveBeenCalledTimes(1);

      // Before note's own synthetic click arrives, pointer 2 presses and
      // releases `text` as a plain tap (under the drag threshold) — a
      // genuine, unrelated click on a different button.
      dispatch(text, pointerEvent('pointerdown', { pointerId: 2, clientX: 5, clientY: 5 }));
      dispatch(window, pointerEvent('pointerup', { pointerId: 2, clientX: 6, clientY: 5 }));
      fireEvent.click(text);
      // text's own click must NOT be swallowed by note's pending suppression.
      expect(onCreate).toHaveBeenCalledWith('text', undefined);

      // note's own synthetic click now arrives — it must still be suppressed.
      fireEvent.click(note);
      expect(onCreate).toHaveBeenCalledTimes(1); // only text's, not note's
      expect(onDragCreate).toHaveBeenCalledTimes(1);
    });

    it('keeps two pointers’ suppression windows on the same item independent, so consuming one never erases the other’s', () => {
      // Regression test: suppression is a per-item FIFO queue of per-gesture
      // tokens, not a per-item membership flag. Two different pointers can
      // each complete a drag on the very same button close together (e.g. a
      // fast two-finger touch); each drag's own pending synthetic click must
      // be suppressed, and consuming the first must not erase the second's
      // still-open window.
      const onCreate = vi.fn();
      const onDragCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} onDragCreate={onDragCreate} touch />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const note = screen.getByRole('button', { name: /^note$/i });

      // Pointer 1 completes a drag on `note`.
      dispatch(note, pointerEvent('pointerdown', { pointerId: 1, clientX: 0, clientY: 0 }));
      dispatch(window, pointerEvent('pointermove', { pointerId: 1, clientX: 50, clientY: 50 }));
      dispatch(window, pointerEvent('pointerup', { pointerId: 1, clientX: 50, clientY: 50 }));

      // Before pointer 1's synthetic click arrives, pointer 2 also completes
      // a drag on the SAME button.
      dispatch(note, pointerEvent('pointerdown', { pointerId: 2, clientX: 1, clientY: 1 }));
      dispatch(window, pointerEvent('pointermove', { pointerId: 2, clientX: 60, clientY: 60 }));
      dispatch(window, pointerEvent('pointerup', { pointerId: 2, clientX: 60, clientY: 60 }));

      expect(onDragCreate).toHaveBeenCalledTimes(2);

      // Both gestures' synthetic clicks arrive — both must be suppressed.
      fireEvent.click(note);
      fireEvent.click(note);
      expect(onCreate).not.toHaveBeenCalled();

      // A genuine third tap, after both suppression windows are consumed,
      // still works normally.
      fireEvent.click(note);
      expect(onCreate).toHaveBeenCalledWith('note', undefined);
    });

    it('leaves nothing behind once every stale fallback timer has actually run, so a later genuine tap still works', async () => {
      // Regression test for a gap the token-queue design (see the
      // `pendingSuppressionsRef` declaration) specifically closes: each
      // completed drag schedules a REAL fallback timer that removes its own
      // gesture's specific token (a no-op if a click already consumed it,
      // which is the ordinary case — a synthetic click fires synchronously
      // with its own pointerup, before any later macrotask). With a bare
      // count instead of per-gesture tokens, a stale timer left over from an
      // earlier, already-consumed gesture could blindly decrement whatever
      // the CURRENT count was for that item — including a different,
      // still-open gesture's on the very same button — once the event loop
      // got a chance to run it, silently letting a later gesture's own
      // synthetic click through as an unwanted extra creation. Real timers
      // (not fake) are used deliberately: firing both gestures' fallback
      // timers together via fake-timer flush cannot be avoided since they
      // share the same nominal delay, so the only way to observe each
      // timer's real no-op behaviour is to let the actual event loop run it
      // after both suppressions are already consumed by their own clicks.
      const onCreate = vi.fn();
      const onDragCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} onDragCreate={onDragCreate} touch />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const note = screen.getByRole('button', { name: /^note$/i });

      // Pointer 1 completes a drag and its own click consumes the
      // suppression immediately, matching real browsers (a completed
      // gesture's synthetic click is synchronous with its own pointerup;
      // its fallback timer is a later macrotask, still pending here).
      dispatch(note, pointerEvent('pointerdown', { pointerId: 1, clientX: 0, clientY: 0 }));
      dispatch(window, pointerEvent('pointermove', { pointerId: 1, clientX: 50, clientY: 50 }));
      dispatch(window, pointerEvent('pointerup', { pointerId: 1, clientX: 50, clientY: 50 }));
      fireEvent.click(note);
      expect(onCreate).not.toHaveBeenCalled();

      // Pointer 2 completes its own drag on the SAME button before pointer
      // 1's stale timer has run, and its own click likewise consumes its
      // suppression immediately.
      dispatch(note, pointerEvent('pointerdown', { pointerId: 2, clientX: 1, clientY: 1 }));
      dispatch(window, pointerEvent('pointermove', { pointerId: 2, clientX: 60, clientY: 60 }));
      dispatch(window, pointerEvent('pointerup', { pointerId: 2, clientX: 60, clientY: 60 }));
      expect(onDragCreate).toHaveBeenCalledTimes(2);
      fireEvent.click(note);
      expect(onCreate).not.toHaveBeenCalled();

      // Only now let both gestures' now-superfluous fallback timers actually
      // run in the real event loop. Each should find its own token already
      // gone (removed by its own click above) and do nothing.
      await new Promise((resolve) => setTimeout(resolve, 20));

      // A later, genuinely unrelated tap must still work normally — nothing
      // from either stale timer is left behind to swallow it.
      fireEvent.click(note);
      expect(onCreate).toHaveBeenCalledWith('note', undefined);
    });

    it('cleans up in-flight pointer listeners on unmount mid-drag, without throwing or creating anything', () => {
      const onCreate = vi.fn();
      const onDragCreate = vi.fn();
      const { unmount } = render(
        <AnnotationToolbox onCreate={onCreate} onDragCreate={onDragCreate} touch />
      );
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const note = screen.getByRole('button', { name: /^note$/i });
      dispatch(note, pointerEvent('pointerdown', { clientX: 0, clientY: 0 }));
      dispatch(window, pointerEvent('pointermove', { clientX: 50, clientY: 50 }));
      expect(document.querySelector('.annotation-toolbox-drag-ghost')).not.toBeNull();

      act(() => {
        unmount();
      });

      // The component's cleanup effect must have torn down the window
      // listeners this drag attached — a stale pointerup/pointermove
      // dispatched after unmount must neither throw (a listener closing over
      // a torn-down component's setState) nor create anything.
      expect(() => {
        dispatch(window, pointerEvent('pointermove', { clientX: 80, clientY: 80 }));
        dispatch(window, pointerEvent('pointerup', { clientX: 80, clientY: 80 }));
      }).not.toThrow();
      expect(onDragCreate).not.toHaveBeenCalled();
    });

    it('never starts a pointer drag for image or freehand even on a coarse pointer', () => {
      const onCreate = vi.fn();
      const onDragCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} onDragCreate={onDragCreate} touch />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const image = screen.getByRole('button', { name: /^image$/i });
      dispatch(image, pointerEvent('pointerdown', { clientX: 0, clientY: 0 }));
      dispatch(window, pointerEvent('pointermove', { clientX: 100, clientY: 100 }));
      dispatch(window, pointerEvent('pointerup', { clientX: 100, clientY: 100 }));

      expect(onDragCreate).not.toHaveBeenCalled();
      expect(document.querySelector('.annotation-toolbox-drag-ghost')).toBeNull();

      // Click-only behaviour is unaffected.
      fireEvent.click(image);
      expect(onCreate).toHaveBeenCalledWith('image', undefined);
    });

    it('drops the in-progress drag with no creation on pointercancel', () => {
      const onDragCreate = vi.fn();
      render(<AnnotationToolbox onCreate={vi.fn()} onDragCreate={onDragCreate} touch />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const note = screen.getByRole('button', { name: /^note$/i });
      dispatch(note, pointerEvent('pointerdown', { clientX: 0, clientY: 0 }));
      dispatch(window, pointerEvent('pointermove', { clientX: 100, clientY: 100 }));
      dispatch(window, pointerEvent('pointercancel', { clientX: 100, clientY: 100 }));

      expect(onDragCreate).not.toHaveBeenCalled();
      expect(document.querySelector('.annotation-toolbox-drag-ghost')).toBeNull();
    });
  });

  describe('shape slot', () => {
    const STORAGE_KEY = 'communityoverview:annotation-toolbox:shape-slot';

    it('creates the current (default) shape on a plain click, same as any other item', () => {
      const onCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      fireEvent.click(screen.getByRole('button', { name: /^rectangle$/i }));
      expect(onCreate).toHaveBeenCalledWith('shape', { shape: 'rectangle' });
    });

    it('closes an open picker when the main slot button itself is clicked', () => {
      // Regression test: the main button sits inside the picker's own
      // anchor (the slot wrapper), so ToolSlotPicker's outside-click check
      // treats a click on it as "inside the anchor" and leaves the picker
      // open on its own — the slot's click handler has to close it
      // explicitly.
      const onCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      fireEvent.click(screen.getByRole('button', { name: /choose a shape/i }));
      expect(screen.getByRole('group', { name: /^shapes$/i })).toBeInTheDocument();

      // While the picker is open, its own "Rectangle" option shares the
      // slot's accessible name — the picker is portalled to document.body,
      // so it is not a descendant of the toolbox itself, and `within` the
      // toolbox unambiguously reaches the slot's own button, not the
      // picker's option.
      const toolbox = screen.getByTestId('annotation-toolbox');
      fireEvent.click(within(toolbox).getByRole('button', { name: /^rectangle$/i }));

      expect(onCreate).toHaveBeenCalledWith('shape', { shape: 'rectangle' });
      expect(screen.queryByRole('group', { name: /^shapes$/i })).not.toBeInTheDocument();
    });

    it('moves focus onto the main slot button itself when it closes an open picker on click', () => {
      // Regression test: relying on the browser's own click-focuses-the-
      // button behaviour is not cross-browser (WebKit does not focus a
      // <button> on click/tap) — without an explicit focus() call here,
      // ToolSlotPicker's cleanup effect would see focus as never having
      // moved and force it onto the corner button instead of leaving it on
      // the control the user actually activated.
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
      fireEvent.click(screen.getByRole('button', { name: /choose a shape/i }));

      const toolbox = screen.getByTestId('annotation-toolbox');
      const slot = within(toolbox).getByRole('button', { name: /^rectangle$/i });
      fireEvent.click(slot);

      expect(slot).toHaveFocus();
    });

    it('closes an open picker when a drag-to-create is performed on the main slot button (coarse-pointer path)', () => {
      // Regression test: the picker-closing fix originally lived only in the
      // main button's onClick, but a completed drag never fires onClick (the
      // browser's synthetic click after a real drag release, if any,
      // typically lands away from the button — see finishDrag's own comment
      // in AnnotationToolbox.jsx) — so a drag-to-create used to leave the
      // picker dangling open above the toolbox after the shape had already
      // been created.
      const onDragCreate = vi.fn();
      render(<AnnotationToolbox onCreate={vi.fn()} onDragCreate={onDragCreate} touch />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
      fireEvent.click(screen.getByRole('button', { name: /choose a shape/i }));
      expect(screen.getByRole('group', { name: /^shapes$/i })).toBeInTheDocument();

      const toolbox = screen.getByTestId('annotation-toolbox');
      const slot = within(toolbox).getByRole('button', { name: /^rectangle$/i });
      dispatch(slot, pointerEvent('pointerdown', { clientX: 0, clientY: 0 }));
      dispatch(window, pointerEvent('pointermove', { clientX: 50, clientY: 50 }));
      dispatch(window, pointerEvent('pointerup', { clientX: 50, clientY: 50 }));

      expect(onDragCreate).toHaveBeenCalledWith('shape', { shape: 'rectangle' }, { x: 50, y: 50 });
      expect(screen.queryByRole('group', { name: /^shapes$/i })).not.toBeInTheDocument();
    });

    it('closes an open picker as soon as an HTML5 (fine-pointer) drag starts on the main slot button', () => {
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
      fireEvent.click(screen.getByRole('button', { name: /choose a shape/i }));
      expect(screen.getByRole('group', { name: /^shapes$/i })).toBeInTheDocument();

      const toolbox = screen.getByTestId('annotation-toolbox');
      const slot = within(toolbox).getByRole('button', { name: /^rectangle$/i });
      fireEvent.mouseDown(slot);

      expect(screen.queryByRole('group', { name: /^shapes$/i })).not.toBeInTheDocument();
    });

    it('does not let a right-click on the main slot button also fire the left-click picker-close handler', () => {
      // Regression test: mousedown always precedes contextmenu for a real
      // right-click, so the mousedown-driven close above must ignore
      // anything but the primary (left) button — otherwise right-clicking
      // an already-open picker would close it via mousedown and then
      // immediately reopen it via onContextMenu, a visible flicker that
      // also resets whatever option had focus. Real event order (mousedown
      // then contextmenu), not the RTL fireEvent.contextMenu shortcut alone,
      // which dispatches only a bare contextmenu event.
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const toolbox = screen.getByTestId('annotation-toolbox');
      const slot = within(toolbox).getByRole('button', { name: /^rectangle$/i });

      fireEvent.mouseDown(slot, { button: 2 });
      fireEvent.contextMenu(slot);
      expect(screen.getByRole('group', { name: /^shapes$/i })).toBeInTheDocument();

      // A second right-click's own mousedown, on the now-open picker, must
      // not close it before its contextmenu re-opens it.
      fireEvent.mouseDown(slot, { button: 2 });
      expect(screen.getByRole('group', { name: /^shapes$/i })).toBeInTheDocument();
    });

    it('moves focus onto the main slot button after selecting a shape in the picker', () => {
      // Regression test: without this, ToolSlotPicker's cleanup effect would
      // land focus on the corner button instead of the slot the user just
      // gave a new shape to — surprising right after picking one, and it
      // would silently turn a keyboard user's next Enter/Space (expecting
      // to create the shape they just chose) into reopening the picker.
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      selectShapeVariant(/^hexagon$/i);

      const toolbox = screen.getByTestId('annotation-toolbox');
      expect(within(toolbox).getByRole('button', { name: /^hexagon$/i })).toHaveFocus();
    });

    it('opens the picker on a corner-button click, without creating a shape', () => {
      const onCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
      expect(screen.queryByRole('group', { name: /^shapes$/i })).not.toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: /choose a shape/i }));

      expect(screen.getByRole('group', { name: /^shapes$/i })).toBeInTheDocument();
      expect(onCreate).not.toHaveBeenCalled();
    });

    it('opens the picker on a right-click of the slot, without creating a shape', () => {
      const onCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      fireEvent.contextMenu(screen.getByRole('button', { name: /^rectangle$/i }));

      expect(screen.getByRole('group', { name: /^shapes$/i })).toBeInTheDocument();
      expect(onCreate).not.toHaveBeenCalled();
    });

    it('is keyboard-reachable: the corner button is a real, enabled, native <button> distinct from the slot, so Enter/Space opens the picker', () => {
      // jsdom does not synthesize the browser's native "Enter/Space on a
      // focused <button> fires click" behaviour, so there is nothing to
      // dispatch here beyond what any real user agent already guarantees for
      // a native, enabled <button>. What actually has to be proven is that
      // the corner button IS that — not a div/span standing in for one,
      // which Enter/Space would silently do nothing to.
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const slot = screen.getByRole('button', { name: /^rectangle$/i });
      const corner = screen.getByRole('button', { name: /choose a shape/i });
      expect(corner).not.toBe(slot);
      expect(corner.tagName).toBe('BUTTON');
      expect(corner).toHaveAttribute('type', 'button');
      expect(corner).not.toBeDisabled();

      fireEvent.click(corner);
      expect(screen.getByRole('group', { name: /^shapes$/i })).toBeInTheDocument();
    });

    it('keeps the slot and the corner button as two separate, sequential elements in tab order', () => {
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const slot = screen.getByRole('button', { name: /^rectangle$/i });
      const corner = screen.getByRole('button', { name: /choose a shape/i });
      expect(slot).not.toBe(corner);
      // Neither opts out of the natural tab order.
      expect(slot).not.toHaveAttribute('tabindex', '-1');
      expect(corner).not.toHaveAttribute('tabindex', '-1');
      // DOM order is tab order here (both at the default tabIndex) — the
      // slot's own button must precede its corner button.
      const position = slot.compareDocumentPosition(corner);
      expect(Boolean(position & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true);
    });

    it('selecting a shape in the picker updates the slot and persists the choice to localStorage', () => {
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      selectShapeVariant(/^hexagon$/i);

      expect(screen.queryByRole('group', { name: /^shapes$/i })).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: /^hexagon$/i })).toBeInTheDocument();
      expect(localStorage.getItem(STORAGE_KEY)).toBe('hexagon');
    });

    it('reads the remembered shape from localStorage on mount, not the built-in default', () => {
      localStorage.setItem(STORAGE_KEY, 'triangle');
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      expect(screen.getByRole('button', { name: /^triangle$/i })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /^rectangle$/i })).not.toBeInTheDocument();
    });

    it('falls back to the built-in default for a stored value that names no real shape', () => {
      localStorage.setItem(STORAGE_KEY, 'not-a-real-shape');
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      expect(screen.getByRole('button', { name: /^rectangle$/i })).toBeInTheDocument();
    });

    it('closes the picker on Escape and returns focus to the corner button', () => {
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      fireEvent.click(screen.getByRole('button', { name: /choose a shape/i }));
      const picker = screen.getByRole('group', { name: /^shapes$/i });
      fireEvent.keyDown(picker, { key: 'Escape' });

      expect(screen.queryByRole('group', { name: /^shapes$/i })).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: /choose a shape/i })).toHaveFocus();
    });

    it('closes on Escape even when focus is on the corner button rather than inside the panel', () => {
      // Regression test: the corner button can legitimately hold focus while
      // the picker is open (e.g. a second click on an already-open picker's
      // corner button re-focuses it natively without remounting/refocusing
      // the panel) — Escape has to close the picker from there too, not only
      // while focus is inside the panel itself.
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      const corner = screen.getByRole('button', { name: /choose a shape/i });
      fireEvent.click(corner);
      expect(screen.getByRole('group', { name: /^shapes$/i })).toBeInTheDocument();

      act(() => {
        corner.focus();
      });
      fireEvent.keyDown(corner, { key: 'Escape' });

      expect(screen.queryByRole('group', { name: /^shapes$/i })).not.toBeInTheDocument();
    });

    it('stops propagation so a host document Escape handler (e.g. GraphCanvas clearing the canvas selection) never sees it', () => {
      // Regression test: GraphCanvas.jsx has its own document-level,
      // bubble-phase Escape handler that clears the canvas selection and
      // closes menus, with no special case for this picker's buttons (only
      // INPUT/TEXTAREA/contentEditable are excluded there). Dismissing the
      // picker with Escape must not let that handler also fire — simulated
      // here with an extra bubble-phase document listener standing in for
      // GraphCanvas's own, registered the same way (no capture flag).
      const hostEscapeHandler = vi.fn();
      document.addEventListener('keydown', hostEscapeHandler);
      try {
        render(<AnnotationToolbox onCreate={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
        fireEvent.click(screen.getByRole('button', { name: /choose a shape/i }));

        const picker = screen.getByRole('group', { name: /^shapes$/i });
        fireEvent.keyDown(picker, { key: 'Escape' });

        expect(screen.queryByRole('group', { name: /^shapes$/i })).not.toBeInTheDocument();
        expect(hostEscapeHandler).not.toHaveBeenCalled();
      } finally {
        document.removeEventListener('keydown', hostEscapeHandler);
      }
    });

    it('closes the picker on an outside click, without creating a shape', () => {
      const onCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      fireEvent.click(screen.getByRole('button', { name: /choose a shape/i }));
      expect(screen.getByRole('group', { name: /^shapes$/i })).toBeInTheDocument();

      fireEvent.mouseDown(document.body);

      expect(screen.queryByRole('group', { name: /^shapes$/i })).not.toBeInTheDocument();
      expect(onCreate).not.toHaveBeenCalled();
    });

    it('does not open the picker or create anything from a plain click inside the picker background', () => {
      // Regression guard for the outside-click handler: clicking one of the
      // picker's own option buttons must select it (covered elsewhere), not
      // be treated as "outside" and just close without effect.
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      fireEvent.click(screen.getByRole('button', { name: /choose a shape/i }));
      const picker = screen.getByRole('group', { name: /^shapes$/i });
      fireEvent.mouseDown(picker);

      expect(screen.getByRole('group', { name: /^shapes$/i })).toBeInTheDocument();
    });

    it('closes the picker when the toolbox itself collapses', () => {
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      const toggle = screen.getByRole('button', { name: /add annotation/i });
      fireEvent.click(toggle);
      fireEvent.click(screen.getByRole('button', { name: /choose a shape/i }));
      expect(screen.getByRole('group', { name: /^shapes$/i })).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: /collapse annotation toolbox/i }));

      expect(screen.queryByRole('group', { name: /^shapes$/i })).not.toBeInTheDocument();
    });

    it("positions the panel with `top` (paired with the CSS translateY(-100%)), not `bottom`, so it isn't double-offset away from the slot", () => {
      // Regression test: `position: fixed` + `bottom: Npx` already anchors
      // the panel's own bottom edge N px above the viewport bottom: pairing
      // that with the stylesheet's translateY(-100%) (meant for the `top`
      // convention AnnotationToolbox's own hover tooltip uses — see
      // `showTip`) shifts it up by its own height a second time, landing it
      // detached from the slot instead of flush above it.
      render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
      fireEvent.click(screen.getByRole('button', { name: /choose a shape/i }));

      const picker = screen.getByRole('group', { name: /^shapes$/i });
      expect(picker.style.top).not.toBe('');
      expect(picker.style.bottom).toBe('');
    });

    it('does not steal focus back on close once it has already moved elsewhere while the picker was open', () => {
      // Regression test: once focus has genuinely moved to some other
      // focusable element while the picker is open (a `focusin` outside the
      // panel), closing the picker must not yank it back onto the corner
      // button — mirrors ContextMenus.jsx's useMenuOpenFocus, which skips its
      // own restore once a `focusin` fired somewhere outside the menu.
      render(
        <div>
          <button type="button">elsewhere</button>
          <AnnotationToolbox onCreate={vi.fn()} />
        </div>
      );
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
      fireEvent.click(screen.getByRole('button', { name: /choose a shape/i }));
      const picker = screen.getByRole('group', { name: /^shapes$/i });

      // Focus genuinely moves elsewhere while the picker is still open.
      const elsewhere = screen.getByRole('button', { name: /^elsewhere$/i });
      act(() => {
        elsewhere.focus();
      });

      // Close via Escape — must not restore focus to the corner button now
      // that it has already moved away on its own.
      fireEvent.keyDown(picker, { key: 'Escape' });

      expect(screen.queryByRole('group', { name: /^shapes$/i })).not.toBeInTheDocument();
      expect(elsewhere).toHaveFocus();
    });
  });

  describe('icon slot', () => {
    const STORAGE_KEY = 'communityoverview:annotation-toolbox:icon-slot';

    it('creates the current default icon on a plain click', () => {
      const onCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      fireEvent.click(screen.getByRole('button', { name: /^icon: check$/i }));
      expect(onCreate).toHaveBeenCalledWith('icon', { icon: 'check' });
    });

    it('creates the selected icon after picking it from the slot picker', () => {
      const onCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

      fireEvent.click(screen.getByRole('button', { name: /choose an icon/i }));
      const css = readStylesheet('ToolSlotPicker.css');
      expect(css).toMatch(
        /\.tool-slot-picker \{[^}]*max-height:\s*min\(360px, calc\(100vh - 120px\)\)/
      );
      expect(css).toMatch(/\.tool-slot-picker \{[^}]*overflow-y:\s*auto/);
      fireEvent.click(
        within(screen.getByRole('group', { name: /^icons$/i })).getByRole('button', {
          name: /^star$/i,
        })
      );
      expect(screen.queryByRole('group', { name: /^icons$/i })).not.toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: /^icon: star$/i }));
      expect(onCreate).toHaveBeenLastCalledWith('icon', { icon: 'star' });
    });

    it('remembers the selected icon in localStorage and ignores stale values', () => {
      localStorage.setItem(STORAGE_KEY, 'flag');
      const { unmount } = render(<AnnotationToolbox onCreate={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
      selectIconVariant(/^star$/i);
      expect(localStorage.getItem(STORAGE_KEY)).toBe('star');
      unmount();

      localStorage.setItem(STORAGE_KEY, 'missing-icon');
      const onCreate = vi.fn();
      render(<AnnotationToolbox onCreate={onCreate} />);
      fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));
      fireEvent.click(screen.getByRole('button', { name: /^icon: check$/i }));
      expect(onCreate).toHaveBeenCalledWith('icon', { icon: 'check' });
    });
  });
});

describe('AnnotationToolbox pen options fold-out', () => {
  const STORAGE_KEY = 'communityoverview:annotation-toolbox:freehand-options';
  const open = () => fireEvent.click(screen.getByRole('button', { name: /add annotation/i }));

  beforeEach(() => {
    window.localStorage.removeItem(STORAGE_KEY);
  });

  it('reports the default pen options on mount', () => {
    const onFreehandOptionsChange = vi.fn();
    render(<AnnotationToolbox onFreehandOptionsChange={onFreehandOptionsChange} />);
    expect(onFreehandOptionsChange).toHaveBeenCalledWith({
      color: '#111827',
      strokeWidth: 2,
      smoothing: 0.3,
      opacity: 1,
    });
  });

  it('opens from a corner button next to the pen, listing colour, width, smoothing and opacity', () => {
    render(<AnnotationToolbox />);
    open();
    fireEvent.click(screen.getByRole('button', { name: /choose pen options/i }));
    const panel = screen.getByRole('group', { name: /^pen options$/i });
    ['Colour', 'Stroke width', 'Smoothing', 'Opacity'].forEach((title) =>
      expect(within(panel).getByText(title)).toBeTruthy()
    );
  });

  it('applies a chosen option, remembers it, and arms the pen', () => {
    const onFreehandOptionsChange = vi.fn();
    const onSelectTool = vi.fn();
    render(
      <AnnotationToolbox
        onFreehandOptionsChange={onFreehandOptionsChange}
        onSelectTool={onSelectTool}
      />
    );
    open();
    fireEvent.click(screen.getByRole('button', { name: /choose pen options/i }));
    const panel = screen.getByRole('group', { name: /^pen options$/i });
    fireEvent.click(within(panel).getByRole('button', { name: '#60A5FA' }));
    expect(onFreehandOptionsChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ color: '#60A5FA' })
    );
    expect(onSelectTool).toHaveBeenCalledWith('freehand', undefined);
    expect(JSON.parse(window.localStorage.getItem(STORAGE_KEY)).color).toBe('#60A5FA');
  });

  it('does not toggle an already armed pen off when an option is chosen', () => {
    const onSelectTool = vi.fn();
    render(<AnnotationToolbox activeKind="freehand" onSelectTool={onSelectTool} />);
    open();
    fireEvent.click(screen.getByRole('button', { name: /choose pen options/i }));
    fireEvent.click(
      within(screen.getByRole('group', { name: /^pen options$/i })).getByRole('button', {
        name: '#FB923C',
      })
    );
    expect(onSelectTool).not.toHaveBeenCalled();
  });

  it('restores remembered options and ignores a corrupt stored value', () => {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ color: '#F472B6', strokeWidth: 5 }));
    const first = vi.fn();
    const { unmount } = render(<AnnotationToolbox onFreehandOptionsChange={first} />);
    expect(first).toHaveBeenCalledWith(
      expect.objectContaining({ color: '#F472B6', strokeWidth: 5 })
    );
    unmount();
    window.localStorage.setItem(STORAGE_KEY, '{not json');
    const second = vi.fn();
    render(<AnnotationToolbox onFreehandOptionsChange={second} />);
    expect(second).toHaveBeenCalledWith(expect.objectContaining({ color: '#111827' }));
  });

  it('survives localStorage.setItem throwing: the choice still applies, nothing crashes', () => {
    const onFreehandOptionsChange = vi.fn();
    const onSelectTool = vi.fn();
    const spy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota');
    });
    try {
      render(
        <AnnotationToolbox
          onFreehandOptionsChange={onFreehandOptionsChange}
          onSelectTool={onSelectTool}
        />
      );
      open();
      fireEvent.click(screen.getByRole('button', { name: /choose pen options/i }));
      fireEvent.click(
        within(screen.getByRole('group', { name: /^pen options$/i })).getByRole('button', {
          name: '#4ADE80',
        })
      );
      expect(onFreehandOptionsChange).toHaveBeenLastCalledWith(
        expect.objectContaining({ color: '#4ADE80' })
      );
      // The throw must not abort the handler before the pen is armed.
      expect(onSelectTool).toHaveBeenCalledWith('freehand', undefined);
    } finally {
      spy.mockRestore();
    }
  });

  it('persists a chosen option across unmount and remount', () => {
    const { unmount } = render(<AnnotationToolbox />);
    open();
    fireEvent.click(screen.getByRole('button', { name: /choose pen options/i }));
    const panel = screen.getByRole('group', { name: /^pen options$/i });
    fireEvent.click(within(panel).getByRole('button', { name: '#FB923C' }));
    const opacityRow = within(panel).getByText('Opacity').parentElement;
    fireEvent.click(within(opacityRow).getByRole('button', { name: '75%' }));
    unmount();
    const onChange = vi.fn();
    render(<AnnotationToolbox onFreehandOptionsChange={onChange} />);
    expect(onChange).toHaveBeenCalledWith(
      expect.objectContaining({ color: '#FB923C', opacity: 0.75 })
    );
  });

  it('replaces a stored colour or opacity outside the offered set with the defaults', () => {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ color: 'nope', opacity: 7 }));
    const onChange = vi.fn();
    render(<AnnotationToolbox onFreehandOptionsChange={onChange} />);
    expect(onChange).toHaveBeenCalledWith(
      expect.objectContaining({ color: '#111827', opacity: 1 })
    );
  });

  it('wires the sheet variant (always expanded, no toggle) to onFreehandOptionsChange', () => {
    const onChange = vi.fn();
    render(<AnnotationToolbox variant="sheet" onFreehandOptionsChange={onChange} />);
    expect(screen.queryByRole('button', { name: /add annotation/i })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /choose pen options/i }));
    const panel = screen.getByRole('group', { name: /^pen options$/i });
    fireEvent.click(within(panel).getByRole('button', { name: '#60A5FA' }));
    const smoothingRow = within(panel).getByText('Smoothing').parentElement;
    fireEvent.click(within(smoothingRow).getByRole('button', { name: '60%' }));
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ color: '#60A5FA', smoothing: 0.6 })
    );
  });

  it('opens the pen options on right-click of the pen item', () => {
    render(<AnnotationToolbox />);
    open();
    expect(screen.queryByRole('group', { name: /^pen options$/i })).toBeNull();
    fireEvent.contextMenu(screen.getByRole('button', { name: /^freehand$/i }));
    expect(screen.getByRole('group', { name: /^pen options$/i })).toBeTruthy();
  });

  it('closes an open pen picker when the toolbox collapses', () => {
    render(<AnnotationToolbox />);
    open();
    fireEvent.click(screen.getByRole('button', { name: /choose pen options/i }));
    expect(screen.getByRole('group', { name: /^pen options$/i })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /collapse annotation toolbox/i }));
    expect(screen.queryByRole('group', { name: /^pen options$/i })).toBeNull();
    open();
    expect(screen.queryByRole('group', { name: /^pen options$/i })).toBeNull();
  });

  it('keeps the plain Freehand button name so existing arming paths are unchanged', () => {
    render(<AnnotationToolbox />);
    open();
    expect(screen.getByRole('button', { name: /^freehand$/i })).toBeTruthy();
  });
});

describe('bar and tab variants', () => {
  it('keeps the same ordered tools and allows the bar to be hidden', () => {
    const bar = render(<AnnotationToolbox variant="bar" onCreate={vi.fn()} />);
    const names = () =>
      [...document.querySelectorAll('.annotation-toolbox-item')].map((el) =>
        el.getAttribute('aria-label')
      );
    const barNames = names();
    expect(barNames.length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole('button', { name: /collapse annotation toolbox/i }));
    expect(names()).toHaveLength(0);
    bar.unmount();
    render(<AnnotationToolbox variant="sheet" onCreate={vi.fn()} />);
    expect(names()).toEqual(barNames);
  });

  it('exposes drawing colour and width above the bar with a pressed state', () => {
    const onFreehandOptionsChange = vi.fn();
    render(
      <AnnotationToolbox
        variant="bar"
        activeKind="freehand"
        onCreate={vi.fn()}
        onFreehandOptionsChange={onFreehandOptionsChange}
      />
    );
    const options = document.querySelector('.annotation-toolbox-stroke-options');
    const choices = within(options).getAllByRole('button');
    expect(choices.filter((choice) => choice.getAttribute('aria-pressed') === 'true')).toHaveLength(
      2
    );
    fireEvent.click(choices[1]);
    expect(choices[1]).toHaveAttribute('aria-pressed', 'true');
    expect(onFreehandOptionsChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ color: choices[1].getAttribute('aria-label') })
    );
    expect(screen.getByRole('button', { name: /^freehand$/i })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
  });
});
