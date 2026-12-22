import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { createRef, useEffect, useState } from 'react';
import useUserPreferencesStore from '../store/userPreferencesStore';
import * as api from '../services/api';
import { CommandRegistryContext, createCommandRegistry } from '../commands/commandRegistry';
import { NODE_QUERY_DEBOUNCE_MS } from '../commands/commandSuggestions';
import { showNodeOnCanvas } from '../utils/showNodeOnCanvas';
import ChatComposer, {
  DIALOG_OPEN_WAIT_MS,
  formatNodeReference,
  useCommandBoxShortcut,
} from './ChatComposer';

const scope = vi.hoisted(() => ({ language: 'en', federationDepth: 1, setChatPanelOpen: null }));
vi.mock('../services/api', () => ({ searchGraph: vi.fn(), listTemplates: vi.fn() }));
vi.mock('../i18n', () => ({ useI18n: () => ({ t: (key) => key, language: scope.language }) }));
vi.mock('../store/graphStore', () => ({
  default: Object.assign(
    (selector) => selector({ federationDepth: scope.federationDepth, schema: null }),
    { getState: () => ({ nodes: [], setChatPanelOpen: scope.setChatPanelOpen }) }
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
    useUserPreferencesStore.setState({ preferences: { hideClassicSurfaces: false } });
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
    expect(screen.getByRole('button', { name: 'command_box.ask_instead' })).toBeInTheDocument();
    key(input, 'Enter');
    expect(onSend).not.toHaveBeenCalled();
    expect(input).toHaveValue('zzz');
    key(input, 'Enter');
    expect(onSend).toHaveBeenCalledWith('zzz');
    expect(execute).toHaveBeenCalledTimes(2);

    // A list closed by blur or by Escape: Enter and Run both still run the
    // first match, or turn an unknown command into a question.
    const closings = [
      ['blur', () => act(() => input.blur()), () => composer.current.submit()],
      ['Escape', () => key(input, 'Escape'), () => key(input, 'Enter')],
      ['Escape', () => key(input, 'Escape'), () => composer.current.submit()],
    ];
    for (const [how, closeList, submit] of closings) {
      act(() => input.focus());
      const runs = execute.mock.calls.length;
      type(input, '/sett');
      closeList();
      expect(options(), how).toHaveLength(0);
      await act(async () => submit());
      expect(execute, how).toHaveBeenCalledTimes(runs + 1);
      type(input, '/zzz');
      closeList();
      act(() => submit());
      expect(input, how).toHaveValue('zzz');
    }
    expect(onSend).toHaveBeenCalledTimes(1);
  });

  it('mode buttons only change the leading slash and leading whitespace cannot run a command', async () => {
    const input = renderComposer();
    type(input, ' /alpha');
    await act(async () => key(input, 'Enter'));
    expect(registry.get('alpha').execute).not.toHaveBeenCalled();
    expect(onSend).toHaveBeenCalledWith(' /alpha');
    fireEvent.click(screen.getByRole('button', { name: 'command_box.command' }));
    expect(input).toHaveValue('/ /alpha');
    fireEvent.click(screen.getByRole('button', { name: 'command_box.ask' }));
    expect(input).toHaveValue(' /alpha');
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
    // A node row names its type.
    expect(options().map((o) => o.textContent)).toEqual([
      'Goalcommand_box.kind_node_type',
      'Goals 2030Goal',
    ]);

    // A bare slash lists every command by section, each with its description.
    registry.register({ ...command('settings'), descriptionKey: 'settings_description' });
    type(input, '  /');
    expect(options()).toHaveLength(0);
    type(input, '/');
    expect(options().map((o) => o.textContent)).toEqual([
      'command_box.find_commandcommand_box.kind_command',
      'settingssettings_descriptioncommand_box.kind_command',
      'alphacommand_box.kind_command',
      'betacommand_box.kind_command',
      'gammacommand_box.kind_command',
    ]);
    expect(
      [...screen.getByRole('listbox').children].map((li) => li.getAttribute('role') ?? 'option')
    ).toEqual([
      'presentation',
      'option',
      'presentation',
      'option',
      'presentation',
      'option',
      'option',
      'option',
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
      ...nodes.map((node) => `${node.name}Goal`),
    ]);
    ['ArrowDown', 'ArrowDown', 'ArrowDown'].forEach((k) => key(input, k));
    key(input, 'Enter', { ctrlKey: true });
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
    await settle();
    expect(options()).toHaveLength(0);
    expect(input).toHaveValue('@goal');
    expect(sheetKeyDown.mock.calls.map(([e]) => e.key)).not.toContain('Escape');
    // An unknown command says so. With no list, Escape clears the draft; an
    // empty box's Escape leaves the box and belongs to the hosting sheet.
    type(input, '/zzz');
    expect(document.querySelector('.command-box-empty')).toBeInTheDocument();
    expect(key(input, 'Escape')).toBe(false);
    expect(input).toHaveValue('/zzz');
    key(input, 'Escape');
    expect(input).toHaveValue('');
    expect(input).not.toHaveAttribute('data-owns-escape');
    expect(input).toHaveFocus();
    expect(key(input, 'Escape')).toBe(true);
    expect(input).not.toHaveFocus();
    expect(sheetKeyDown.mock.calls.filter(([e]) => e.key === 'Escape')).toHaveLength(1);
    act(() => input.focus());

    // Tab writes the chosen command into the draft without running it.
    type(input, '/');
    key(input, 'ArrowDown');
    expect(key(input, 'Tab')).toBe(false);
    expect(input).toHaveValue('/alpha');
    expect(registry.get('alpha').execute).not.toHaveBeenCalled();
    expect(selected()).toBe(0);
    await act(async () => key(input, 'Enter'));
    expect(registry.get('alpha').execute).toHaveBeenCalledTimes(1);
    expect(registry.get('beta').execute).not.toHaveBeenCalled();
  });

  it.each([
    ['language', { language: 'sv' }],
    ['graph scope', { federationDepth: 2 }],
  ])(
    'a %s change drops the arrow choice so Enter accepts the new first item',
    async (_, change) => {
      const input = renderComposer();
      type(input, '/a');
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

  it('inserts an @ node as a readable mention on Enter, Shift+Enter, a tap or Tab; Ctrl/Cmd+Enter adds it to the canvas', async () => {
    const input = renderComposer();
    // A slash-led word mid-sentence is ordinary text, not command mode.
    type(input, 'see /alpha');
    await settle();
    expect(options()).toHaveLength(0);

    const draft = 'tell me about @goals please';
    for (const modifier of [{ ctrlKey: true }, { metaKey: true }]) {
      type(input, draft, draft.indexOf(' please'));
      await settle();
      expect(api.searchGraph).toHaveBeenLastCalledWith('goals', expect.anything());
      expect(screen.getByText('command_box.mention_node_keys')).toBeInTheDocument();
      key(input, 'Enter', modifier);
      expect(input).toHaveValue('tell me about please');
      expect(input.selectionStart).toBe('tell me about '.length);
    }
    expect(showNodeOnCanvas).toHaveBeenCalledWith(
      goalNode,
      expect.anything(),
      expect.any(Function)
    );

    for (const accept of [
      () => key(input, 'Enter'),
      () => key(input, 'Enter', { shiftKey: true }),
      () => fireEvent.click(options()[0]),
    ]) {
      type(input, draft, draft.indexOf(' please'));
      await settle();
      accept();
      expect(input).toHaveValue('tell me about @Goals 2030 please');
      expect(input.selectionStart).toBe('tell me about @Goals 2030 '.length);
    }
    expect(showNodeOnCanvas).toHaveBeenCalledTimes(2);
    // The mention shows as a chip and typing on after it opens no list; its
    // label typed again is a new query, and a same-named node inserted there
    // keeps its own reference.
    expect(document.querySelector('.command-box-mention')).toHaveTextContent('@Goals 2030');
    type(input, `${input.value} now`);
    await settle();
    expect(options()).toHaveLength(0);
    // Nor does a caret placed inside the chip after an edit.
    act(() => {
      input.setSelectionRange('tell me about @Goals'.length, 'tell me about @Goals'.length);
      fireEvent.focusIn(input);
      fireEvent.select(input);
    });
    await settle();
    expect(options()).toHaveLength(0);
    const twin = { id: 'n3', name: 'Goals 2030', type: 'Goal' };
    api.searchGraph.mockResolvedValueOnce({ nodes: [twin] });
    type(input, `${input.value} and @Goals 2030 `);
    await settle();
    expect(api.searchGraph).toHaveBeenLastCalledWith('Goals 2030', expect.anything());
    key(input, 'Enter');
    expect(document.querySelectorAll('.command-box-mention')).toHaveLength(2);
    key(input, 'Enter');
    expect(onSend).toHaveBeenCalledWith(
      `tell me about ${formatNodeReference(goalNode)} please now and ${formatNodeReference(twin)} `
    );

    // An @ inside an inserted reference never becomes a trigger of its own.
    api.searchGraph.mockResolvedValueOnce({
      nodes: [{ id: 'n2', name: 'Team\\Ops @alpha', type: 'Goal' }],
    });
    type(input, '@team');
    await settle();
    key(input, 'Tab');
    expect(input).toHaveValue('@TeamOps alpha ');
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
      expect(input).toHaveValue(`use @${label} `);
    }
    expect(input).toHaveFocus();
    key(input, 'Enter');
    expect(onSend).toHaveBeenLastCalledWith('use [Plan Next](template:1234-5678) ');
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
    expect(screen.getByText('command_box.find_node_keys')).toBeInTheDocument();
    key(input, 'Tab');
    expect(input).toHaveValue('/find Goals 2030');
    await settle();
    key(input, 'Enter', { shiftKey: true });
    expect(input).toHaveValue('@Goals 2030 ');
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

  it('lists the nodes of a type from an @ type suggestion or /find type:', async () => {
    const input = renderComposer();
    type(input, 'who leads @goal');
    await settle();
    expect(screen.getByText('command_box.node_type_keys')).toBeInTheDocument();
    key(input, 'Enter');
    expect(input).toHaveValue('who leads @Goal:');
    await settle();
    expect(api.searchGraph).toHaveBeenLastCalledWith(
      '',
      expect.objectContaining({ nodeTypes: ['Goal'] })
    );
    expect(options().map((o) => o.textContent)).toEqual(['Goals 2030Goal']);
    key(input, 'Enter');
    expect(input).toHaveValue('who leads @Goals 2030 ');

    type(input, '/find type:goal 20');
    await settle();
    expect(api.searchGraph).toHaveBeenLastCalledWith(
      '20',
      expect.objectContaining({ nodeTypes: ['Goal'] })
    );
    key(input, 'Enter');
    expect(showNodeOnCanvas).toHaveBeenCalledWith(
      goalNode,
      expect.anything(),
      expect.any(Function)
    );
  });

  it('Ctrl/Cmd+K anywhere focuses the box, opening a closed chat panel; / outside a text field does only in the command-box-only layout, which focuses it on load', () => {
    let openPanel;
    scope.setChatPanelOpen = vi.fn((open) => openPanel(open));
    function App({ children }) {
      const [open, setOpen] = useState(false);
      useEffect(() => {
        openPanel = setOpen;
      }, []);
      useCommandBoxShortcut(true);
      return (
        <CommandRegistryContext.Provider value={registry}>
          {children}
          {open && <Harness />}
        </CommandRegistryContext.Provider>
      );
    }
    const classic = render(<App />);
    // The classic layout's search bar owns `/`.
    expect(fireEvent.keyDown(document.body, { key: '/' })).toBe(true);
    expect(screen.queryByRole('combobox')).toBeNull();
    act(() => {
      fireEvent.keyDown(document.body, { key: 'k', ctrlKey: true });
    });
    expect(scope.setChatPanelOpen).toHaveBeenCalledWith(true);
    expect(screen.getByRole('combobox')).toHaveFocus();
    // The help names `/` only in the layout where it is claimed.
    expect(screen.getByRole('combobox')).toHaveAccessibleDescription('command_box.help');
    classic.unmount();

    useUserPreferencesStore.setState({ preferences: { hideClassicSurfaces: true } });
    render(
      <App>
        <input aria-label="other" />
      </App>
    );
    act(() => openPanel(true));
    const input = screen.getByRole('combobox');
    expect(input).toHaveFocus();
    expect(input).toHaveAccessibleDescription('command_box.help command_box.help_slash');

    const other = screen.getByLabelText('other');
    act(() => other.focus());
    expect(fireEvent.keyDown(other, { key: '/' })).toBe(true);
    expect(other).toHaveFocus();
    expect(fireEvent.keyDown(other, { key: 'k', metaKey: true })).toBe(false);
    expect(input).toHaveFocus();
    act(() => input.blur());
    expect(fireEvent.keyDown(document.body, { key: '/' })).toBe(false);
    expect(input).toHaveFocus();
  });

  it('returns focus to the box when a dialog a command opened closes', async () => {
    const openDialog = () => {
      const dialog = document.createElement('div');
      dialog.setAttribute('role', 'dialog');
      const field = document.createElement('input');
      dialog.append(field);
      document.body.append(dialog);
      field.focus();
      return dialog;
    };
    let dialog;
    registry.register(
      command(
        'dialog',
        vi.fn(async () => (dialog = openDialog()))
      )
    );
    const input = renderComposer();
    type(input, '/dialog');
    await act(async () => key(input, 'Enter'));
    expect(input).not.toHaveFocus();
    await act(async () => dialog.remove());
    expect(input).toHaveFocus();

    // A dialog opened later, not by a command, keeps the usual focus.
    type(input, '/alpha');
    await act(async () => key(input, 'Enter'));
    await act(async () => vi.advanceTimersByTimeAsync(DIALOG_OPEN_WAIT_MS));
    const later = openDialog();
    await act(async () => later.remove());
    expect(input).not.toHaveFocus();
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
    expect(Object.values(before)).not.toContain(after['aaacommand_box.kind_command']);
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
      expect(document.querySelector('.command-box-popup').style.maxHeight).toBe(
        'min(20rem, 292px)'
      );
      // The keyboard opening scrolls the visual viewport down over the page.
      viewport.offsetTop = 200;
      act(() => viewport.dispatchEvent(new Event('scroll')));
      expect(document.querySelector('.command-box-popup').style.maxHeight).toBe('min(20rem, 92px)');
      // A bottom sheet's scrolling content starting lower clips the popup sooner.
      sheetTop = 250;
      act(() => viewport.dispatchEvent(new Event('resize')));
      expect(document.querySelector('.command-box-popup').style.maxHeight).toBe('min(20rem, 42px)');
      // Scrolling the sheet moves the box within it without any viewport event.
      boxTop = 350;
      act(() => document.querySelector('.sheet').dispatchEvent(new Event('scroll')));
      expect(document.querySelector('.command-box-popup').style.maxHeight).toBe('min(20rem, 92px)');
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
    const row = options()[2];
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
