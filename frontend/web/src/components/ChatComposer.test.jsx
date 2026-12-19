import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { createRef, useState } from 'react';
import * as api from '../services/api';
import { CommandRegistryContext, createCommandRegistry } from '../commands/commandRegistry';
import { NODE_QUERY_DEBOUNCE_MS } from '../commands/commandSuggestions';
import { showNodeOnCanvas } from '../utils/showNodeOnCanvas';
import ChatComposer, { formatNodeReference } from './ChatComposer';

const scope = vi.hoisted(() => ({ language: 'en', federationDepth: 1 }));
vi.mock('../services/api', () => ({ searchGraph: vi.fn(), listTemplates: vi.fn() }));
vi.mock('../i18n', () => ({ useI18n: () => ({ t: (key) => key, language: scope.language }) }));
vi.mock('../store/graphStore', () => ({
  default: Object.assign(
    (selector) => selector({ federationDepth: scope.federationDepth, schema: null }),
    { getState: () => ({ nodes: [] }) }
  ),
}));
vi.mock('../utils/showNodeOnCanvas', () => ({ showNodeOnCanvas: vi.fn() }));

const goalNode = { id: 'n1', name: 'Goals 2030', type: 'Goal' };
let registry;
let onSend;
let rerenderComposer;
const composer = createRef();

function Harness({ initial = '' }) {
  const [value, setValue] = useState(initial);
  return (
    <ChatComposer
      ref={composer}
      value={value}
      onChange={setValue}
      onSend={onSend}
      placeholder="p"
    />
  );
}

const renderComposer = (wrap = (composerElement) => composerElement) => {
  const tree = () => (
    <CommandRegistryContext.Provider value={registry}>
      {wrap(<Harness />)}
    </CommandRegistryContext.Provider>
  );
  const { rerender } = render(tree());
  rerenderComposer = () => rerender(tree());
  const input = screen.getByRole('combobox');
  act(() => input.focus());
  return input;
};
const type = (input, value, caret = value.length) =>
  fireEvent.change(input, { target: { value, selectionStart: caret, selectionEnd: caret } });
const settle = () => act(async () => vi.advanceTimersByTimeAsync(NODE_QUERY_DEBOUNCE_MS));
const options = () => screen.queryAllByRole('option');
const key = (input, k, init = {}) => fireEvent.keyDown(input, { key: k, ...init });
const selected = () => options().findIndex((o) => o.getAttribute('aria-selected') === 'true');

function command(id, execute = vi.fn(async () => {})) {
  return { id, labelKey: id, isAvailable: () => true, execute };
}

describe('ChatComposer', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    Object.assign(scope, { language: 'en', federationDepth: 1 });
    registry = createCommandRegistry();
    ['alpha', 'beta', 'gamma'].forEach((id) => registry.register(command(id)));
    onSend = vi.fn();
    showNodeOnCanvas.mockReset();
    api.searchGraph.mockReset().mockResolvedValue({ nodes: [goalNode] });
    api.listTemplates.mockReset().mockResolvedValue({ templates: [] });
  });
  afterEach(() => vi.useRealTimers());

  it('preselects the first suggestion so Enter runs it; without a list Enter and the send control send chat', async () => {
    const execute = vi.fn();
    registry.register(command('settings', execute));
    const input = renderComposer();
    type(input, '/sett');
    expect(selected()).toBe(0);
    expect(input).toHaveAttribute('aria-activedescendant', options()[0].id);

    expect(key(input, 'Enter', { shiftKey: true })).toBe(true);
    expect(execute).not.toHaveBeenCalled();
    await act(async () => expect(key(input, 'Enter')).toBe(false));
    expect(execute).toHaveBeenCalledTimes(1);
    expect(onSend).not.toHaveBeenCalled();

    // An arrow choice that leaves the open list falls back to the first item.
    let unregister;
    act(() => (unregister = registry.register(command('settlers'))));
    type(input, '/sett');
    key(input, 'ArrowDown');
    expect(selected()).toBe(1);
    act(() => unregister());
    expect(options()).toHaveLength(1);
    expect(selected()).toBe(0);
    await act(async () => expect(key(input, 'Enter')).toBe(false));
    expect(execute).toHaveBeenCalledTimes(2);
    expect(onSend).not.toHaveBeenCalled();

    type(input, '/zzz');
    key(input, 'Enter');
    act(() => composer.current.submit());
    expect(onSend).toHaveBeenCalledTimes(2);
    expect(execute).toHaveBeenCalledTimes(2);
  });

  it('offers nodes and node types only after an @ trigger and only commands in slash mode', async () => {
    const input = renderComposer();
    type(input, 'goals');
    await settle();
    expect(options()).toHaveLength(0);
    // An @ after a non-whitespace character is an e-mail address.
    type(input, 'mail bob@goals');
    await settle();
    expect(api.searchGraph).not.toHaveBeenCalled();
    type(input, '@g');
    await settle();
    expect(options()).toHaveLength(0);

    // The query runs to the caret, spaces included.
    type(input, 'about @goals 20');
    await settle();
    expect(api.searchGraph).toHaveBeenLastCalledWith('goals 20', expect.anything());

    type(input, '@goal');
    await settle();
    expect(options().map((o) => o.textContent)).toEqual([
      'Goalcommand_box.kind_node_type',
      'Goals 2030command_box.kind_node',
    ]);

    type(input, '  /');
    expect(options().map((o) => o.textContent)).toEqual([
      'alphacommand_box.kind_command',
      'betacommand_box.kind_command',
      'command_box.find_commandcommand_box.kind_command',
      'gammacommand_box.kind_command',
    ]);
  });

  it('keeps the highlighted item when a template response arrives late', async () => {
    let resolveTemplates;
    api.listTemplates.mockImplementationOnce(
      () => new Promise((resolve) => (resolveTemplates = resolve))
    );
    const nodes = Array.from({ length: 2 }, (_, i) => ({
      id: `n${i}`,
      name: `Goal ${i}`,
      type: 'Goal',
    }));
    api.searchGraph.mockResolvedValue({ nodes });
    const input = renderComposer();
    type(input, '@goal');
    await settle();
    key(input, 'ArrowDown');
    const original = options().map((option) => option.textContent);
    expect(original).toHaveLength(3);
    const highlightedId = input.getAttribute('aria-activedescendant');

    await act(async () => resolveTemplates({ templates: [{ template_id: 't1', name: 'Goal' }] }));
    expect(options().map((option) => option.textContent)).toEqual(original);
    expect(input).toHaveAttribute('aria-activedescendant', highlightedId);
    api.listTemplates.mockResolvedValueOnce({ templates: [{ template_id: 't1', name: 'Goal' }] });
    type(input, '@goal ');
    await settle();
    expect(options().map((option) => option.textContent)).toEqual([
      'Goalcommand_box.kind_node_type',
      'Goalcommand_box.kind_template',
      ...nodes.map((node) => `${node.name}command_box.kind_node`),
    ]);
    ['ArrowDown', 'ArrowDown', 'ArrowDown'].forEach((k) => key(input, k));
    key(input, 'Enter');
    expect(showNodeOnCanvas).toHaveBeenCalledWith(
      nodes[1],
      expect.anything(),
      expect.any(Function)
    );
    expect(onSend).not.toHaveBeenCalled();
  });

  it('moves with arrows from the first item without wrapping, completes on Tab and keeps native keys otherwise', async () => {
    const sheetKeyDown = vi.fn();
    const input = renderComposer((composerElement) => (
      <div onKeyDown={sheetKeyDown}>{composerElement}</div>
    ));
    type(input, '/');
    expect(input).toHaveAttribute('aria-expanded', 'true');
    expect(input).toHaveAttribute('aria-controls', screen.getByRole('listbox').id);
    // The scrolling popup is no Tab stop, so Shift+Tab leaves the box natively.
    expect(screen.getByRole('listbox')).toHaveAttribute('tabindex', '-1');

    key(input, 'ArrowUp');
    expect(selected()).toBe(0);
    ['ArrowDown', 'ArrowDown', 'ArrowDown', 'ArrowDown'].forEach((k) => key(input, k));
    expect(selected()).toBe(3);
    key(input, 'ArrowUp');
    expect(input).toHaveAttribute('aria-activedescendant', options()[2].id);

    // IME composition and Shift+Tab pass through untouched.
    expect(key(input, 'Enter', { isComposing: true })).toBe(true);
    expect(key(input, 'Tab', { shiftKey: true })).toBe(true);

    // An edit drops the arrow choice back to the first item; Esc closes and keeps the draft.
    type(input, '/a');
    expect(selected()).toBe(0);
    expect(key(input, 'Escape')).toBe(false);
    expect(options()).toHaveLength(0);
    expect(input).toHaveValue('/a');
    expect(input).toHaveAttribute('aria-expanded', 'false');
    expect(input).not.toHaveAttribute('aria-controls');
    expect(key(input, 'Tab')).toBe(true);
    // Esc while @ results load keeps them closed when they arrive and stays in the box.
    // Dialogs' capture-phase Escape handlers defer to the box by this attribute.
    type(input, '@goal');
    expect(input).toHaveAttribute('data-owns-escape', 'true');
    expect(key(input, 'Escape')).toBe(false);
    expect(input).not.toHaveAttribute('data-owns-escape');
    await settle();
    expect(options()).toHaveLength(0);
    expect(sheetKeyDown.mock.calls.map(([e]) => e.key)).not.toContain('Escape');
    // With no list shown, Escape belongs to the hosting sheet.
    type(input, '/zzz');
    expect(key(input, 'Escape')).toBe(true);
    api.searchGraph.mockResolvedValueOnce({ nodes: [] });
    type(input, '@zz');
    await settle();
    expect(key(input, 'Escape')).toBe(true);
    expect(sheetKeyDown.mock.calls.filter(([e]) => e.key === 'Escape')).toHaveLength(2);

    // Tab writes the chosen command into the draft without running it.
    type(input, '/');
    key(input, 'ArrowDown');
    expect(key(input, 'Tab')).toBe(false);
    expect(input).toHaveValue('/beta');
    expect(registry.get('beta').execute).not.toHaveBeenCalled();
    expect(selected()).toBe(0);
    await act(async () => key(input, 'Enter'));
    expect(registry.get('beta').execute).toHaveBeenCalledTimes(1);
    expect(registry.get('alpha').execute).not.toHaveBeenCalled();
  });

  it.each([
    ['language', { language: 'sv' }],
    ['graph scope', { federationDepth: 2 }],
  ])(
    'a %s change drops the arrow choice so Enter accepts the new first item',
    async (_, change) => {
      const input = renderComposer();
      type(input, '/');
      key(input, 'ArrowDown');
      expect(selected()).toBe(1);
      Object.assign(scope, change);
      rerenderComposer();
      expect(selected()).toBe(0);
      await act(async () => key(input, 'Enter'));
      expect(registry.get('alpha').execute).toHaveBeenCalledTimes(1);
      expect(registry.get('beta').execute).not.toHaveBeenCalled();
    }
  );

  it('a caret move that changes the @ query drops the selection until its results arrive', async () => {
    const input = renderComposer();
    type(input, '@goals 2030');
    await settle();
    expect(selected()).toBe(0);
    const moveCaret = (caret) =>
      act(() => {
        input.setSelectionRange(caret, caret);
        fireEvent.select(input);
      });
    moveCaret(6);
    expect(input).not.toHaveAttribute('aria-activedescendant');
    key(input, 'Enter');
    expect(onSend).toHaveBeenCalledTimes(1);
    expect(showNodeOnCanvas).not.toHaveBeenCalled();
  });

  it('adds an @ node to the canvas on Enter, consuming its reference; Shift+Enter, a tap or Tab insert it', async () => {
    const input = renderComposer();
    // A slash-led word mid-sentence is ordinary text, not command mode.
    type(input, 'see /alpha');
    await settle();
    expect(options()).toHaveLength(0);

    const draft = 'tell me about @goals please';
    type(input, draft, draft.indexOf(' please'));
    await settle();
    expect(api.searchGraph).toHaveBeenLastCalledWith('goals', expect.anything());
    expect(screen.getByText('command_box.node_keys')).toBeInTheDocument();
    key(input, 'Enter');
    expect(showNodeOnCanvas).toHaveBeenCalledWith(
      goalNode,
      expect.anything(),
      expect.any(Function)
    );
    expect(input).toHaveValue('tell me about please');
    expect(input.selectionStart).toBe('tell me about '.length);

    const reference = formatNodeReference(goalNode);
    for (const accept of [
      () => key(input, 'Enter', { shiftKey: true }),
      () => fireEvent.click(options()[0]),
    ]) {
      type(input, draft, draft.indexOf(' please'));
      await settle();
      accept();
      expect(input).toHaveValue(`tell me about ${reference} please`);
      expect(input.selectionStart).toBe(`tell me about ${reference} `.length);
    }
    expect(showNodeOnCanvas).toHaveBeenCalledTimes(1);

    // An @ inside an inserted reference never becomes a trigger of its own.
    api.searchGraph.mockResolvedValueOnce({
      nodes: [{ id: 'n2', name: 'Team\\Ops @alpha', type: 'Goal' }],
    });
    type(input, '@team');
    await settle();
    key(input, 'Tab');
    expect(input).toHaveValue('[Team\\Ops alpha](node:n2) ');
    type(input, `${input.value}x`);
    await settle();
    expect(api.searchGraph).toHaveBeenLastCalledWith('team', expect.anything());
    expect(options()).toHaveLength(0);

    type(input, '@goal');
    await settle();
    key(input, 'Tab');
    expect(input).toHaveValue('Goal ');

    for (const [name, label] of [
      ['Plan\\', 'Plan'],
      ['Plan\n\nNext', 'Plan Next'],
      ['Plan\r\n\r\nNext', 'Plan Next'],
    ]) {
      api.listTemplates.mockResolvedValue({ templates: [{ template_id: '1234-5678', name }] });
      type(input, 'use @plan');
      await settle();
      key(input, 'Tab');
      expect(input).toHaveValue(`use [${label}](template:1234-5678) `);
    }
    expect(input).toHaveFocus();
    expect(onSend).not.toHaveBeenCalled();
  });

  it('clears a command draft after handoff and keeps it with an announced failure', async () => {
    registry.register(
      command(
        'broken',
        vi.fn(async () => Promise.reject(new Error('x')))
      )
    );
    const input = renderComposer();
    type(input, '/alpha');
    await act(async () => key(input, 'Enter'));
    expect(registry.get('alpha').execute).toHaveBeenCalledWith({
      view: 'interactive',
      locale: 'en',
    });
    expect(input).toHaveValue('');

    // Text typed while the handoff is pending is a new draft and survives it.
    let finish;
    registry.register(
      command(
        'slow',
        vi.fn(() => new Promise((resolve) => (finish = resolve)))
      )
    );
    type(input, '/slow');
    await act(async () => key(input, 'Enter'));
    type(input, 'next question');
    await act(async () => finish());
    expect(input).toHaveValue('next question');

    // A command that became unavailable after it was listed is not run.
    const stale = command('stale');
    registry.register(stale);
    type(input, '/stale');
    stale.isAvailable = () => false;
    await act(async () => key(input, 'Enter'));
    expect(stale.execute).not.toHaveBeenCalled();
    expect(input).toHaveValue('/stale');
    expect(screen.getByRole('status')).toHaveTextContent('command_box.command_failed');

    type(input, '/broken');
    await act(async () => key(input, 'Enter'));
    expect(input).toHaveValue('/broken');
    const status = screen.getByRole('status');
    expect(status).toHaveTextContent('command_box.command_failed');

    // Reopening shows the count again; a repeated failure is a new announcement.
    const firstFailure = status.firstChild;
    key(input, 'ArrowDown');
    expect(status).toHaveTextContent('command_box.results');
    await act(async () => key(input, 'Enter'));
    expect(status).toHaveTextContent('command_box.command_failed');
    expect(status.firstChild).not.toBe(firstFailure);
  });

  it('/find searches nodes as the search bar does: Enter adds to the canvas, Shift+Enter inserts, Tab completes', async () => {
    const input = renderComposer();
    type(input, '/fi');
    expect(options().map((o) => o.textContent)).toEqual([
      'command_box.find_commandcommand_box.kind_command',
    ]);
    key(input, 'Enter');
    expect(input).toHaveValue('/command_box.find_keyword ');
    expect(options()).toHaveLength(0);

    type(input, '/find goals');
    await settle();
    expect(api.searchGraph).toHaveBeenLastCalledWith('goals', expect.anything());
    key(input, 'Tab');
    expect(input).toHaveValue('/find Goals 2030');
    await settle();
    key(input, 'Enter', { shiftKey: true });
    expect(input).toHaveValue(`${formatNodeReference(goalNode)} `);
    expect(showNodeOnCanvas).not.toHaveBeenCalled();

    // Enter before the results arrive adds the first one once they do.
    type(input, '/find goals');
    key(input, 'Enter');
    expect(showNodeOnCanvas).not.toHaveBeenCalled();
    await settle();
    expect(showNodeOnCanvas).toHaveBeenCalledWith(
      goalNode,
      expect.anything(),
      expect.any(Function)
    );
    expect(input).toHaveValue('');

    // Meaning-only hits start unselected, and Enter then neither adds nor sends.
    api.searchGraph.mockResolvedValueOnce({
      nodes: [{ id: 'n3', name: 'Targets' }],
      semantic: true,
    });
    type(input, '/find aims');
    key(input, 'Enter');
    await settle();
    expect(options()).toHaveLength(1);
    expect(selected()).toBe(-1);
    key(input, 'Enter');
    expect(showNodeOnCanvas).toHaveBeenCalledTimes(1);
    expect(onSend).not.toHaveBeenCalled();
  });

  it('gives every item a distinct option id that stays its own when the list reorders', async () => {
    api.searchGraph.mockResolvedValue({
      nodes: [
        { id: 'a b', name: 'Goal A', type: 'Goal' },
        { id: 'a_b', name: 'Goal B', type: 'Goal' },
      ],
    });
    const input = renderComposer();
    type(input, '@goal');
    await settle();
    const ids = options().map((o) => o.id);
    expect(ids).toHaveLength(3);
    expect(new Set(ids).size).toBe(3);
    key(input, 'ArrowDown');
    expect(input).toHaveAttribute('aria-activedescendant', ids[1]);

    type(input, '/');
    const before = Object.fromEntries(options().map((o) => [o.textContent, o.id]));
    // A command sorting first shifts every row of the same query down.
    act(() => registry.register(command('aaa')));
    const after = Object.fromEntries(options().map((o) => [o.textContent, o.id]));
    expect(Object.keys(after)).toHaveLength(5);
    Object.keys(before).forEach((label) => expect(after[label]).toBe(before[label]));
    expect(Object.values(before)).not.toContain(Object.values(after)[0]);
  });

  it('bounds the popup by the room above the box in the visual viewport and its scroll container', () => {
    const viewport = Object.assign(new EventTarget(), { offsetTop: 0, height: 400 });
    vi.stubGlobal('visualViewport', viewport);
    let sheetTop = 0;
    let boxTop = 300;
    const rect = vi
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockImplementation(function () {
        return { top: this.classList.contains('sheet') ? sheetTop : boxTop };
      });
    const removeListener = vi.spyOn(window, 'removeEventListener');
    try {
      const input = renderComposer((composerElement) => (
        <div className="sheet" style={{ overflowY: 'auto' }}>
          {composerElement}
        </div>
      ));
      type(input, '/');
      expect(screen.getByRole('listbox').style.maxHeight).toBe('min(20rem, 292px)');
      // The keyboard opening scrolls the visual viewport down over the page.
      viewport.offsetTop = 200;
      act(() => viewport.dispatchEvent(new Event('scroll')));
      expect(screen.getByRole('listbox').style.maxHeight).toBe('min(20rem, 92px)');
      // A bottom sheet's scrolling content starting lower clips the popup sooner.
      sheetTop = 250;
      act(() => viewport.dispatchEvent(new Event('resize')));
      expect(screen.getByRole('listbox').style.maxHeight).toBe('min(20rem, 42px)');
      // Scrolling the sheet moves the box within it without any viewport event.
      boxTop = 350;
      act(() => document.querySelector('.sheet').dispatchEvent(new Event('scroll')));
      expect(screen.getByRole('listbox').style.maxHeight).toBe('min(20rem, 92px)');
      // Closing the list stops listening for ancestor scrolls.
      key(input, 'Escape');
      expect(screen.queryByRole('listbox')).toBeNull();
      expect(removeListener).toHaveBeenCalledWith('scroll', expect.any(Function), true);
    } finally {
      removeListener.mockRestore();
      rect.mockRestore();
      vi.unstubAllGlobals();
    }
  });

  it('accepts a tapped row before blur can dismiss it; leaving the box closes the list', async () => {
    const input = renderComposer();
    type(input, '/');
    const row = options()[1];
    // A tap during IME composition does not accept.
    fireEvent.compositionStart(input);
    await act(async () => fireEvent.click(row));
    expect(registry.get('beta').execute).not.toHaveBeenCalled();
    fireEvent.compositionEnd(input);
    expect(fireEvent.mouseDown(row)).toBe(false);
    // Pressing the popup's padding or scrollbar keeps focus too.
    expect(fireEvent.mouseDown(screen.getByRole('listbox'))).toBe(false);
    await act(async () => fireEvent.click(row));
    expect(registry.get('beta').execute).toHaveBeenCalledTimes(1);

    type(input, '/g');
    act(() => input.blur());
    expect(options()).toHaveLength(0);
    expect(input).toHaveValue('/g');
  });

  it('without a registry (kiosk) is a plain textarea that never intercepts keys', () => {
    render(<ChatComposer value="/al" onChange={() => {}} onSend={onSend} />);
    const input = screen.getByRole('textbox');
    expect(screen.queryByRole('combobox')).toBeNull();
    expect(key(input, 'ArrowDown')).toBe(true);
    expect(key(input, 'Tab')).toBe(true);
    key(input, 'Enter');
    expect(onSend).toHaveBeenCalledTimes(1);
    expect(api.searchGraph).not.toHaveBeenCalled();
  });
});
