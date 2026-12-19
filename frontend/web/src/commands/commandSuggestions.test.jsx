import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import * as api from '../services/api';
import { CommandRegistryContext, createCommandRegistry } from './commandRegistry';
import {
  MAX_SUGGESTIONS,
  NODE_QUERY_DEBOUNCE_MS,
  parseCommandInput,
  rankSuggestions,
  useCommandSuggestions,
} from './commandSuggestions';

vi.mock('../services/api', () => ({ searchGraph: vi.fn(), listTemplates: vi.fn() }));
vi.mock('../i18n', () => ({ useI18n: () => ({ t: (key) => key }) }));
vi.mock('../store/graphStore', () => ({
  default: (selector) => selector({ federationDepth: 1 }),
}));

const ids = (items) => items.map((item) => `${item.kind}:${item.id}`);

describe('parseCommandInput', () => {
  it.each([
    ['  /new', { mode: 'command', query: 'new' }],
    ['/', { mode: 'command', query: '' }],
    ['a / b', { mode: 'plain', query: 'a / b' }],
    [' a ', { mode: 'idle', query: '' }],
    ['ab', { mode: 'plain', query: 'ab' }],
    // Only a find keyword followed by whitespace starts a node search.
    [' /Hitta  goal 2030 ', { mode: 'find', query: 'goal 2030' }],
    ['/find ', { mode: 'find', query: '' }],
    ['/find', { mode: 'command', query: 'find' }],
    ['/finder x', { mode: 'command', query: 'finder x' }],
  ])('%j parses as %j', (input, expected) => {
    expect(parseCommandInput(input, ['find', 'hitta'])).toEqual(expected);
  });
});

describe('rankSuggestions', () => {
  it.each([
    ['goal 2030', 'Strategic goal 2030'],
    ['e-tj', 'Ny e-tjänst'],
  ])('%j at a word boundary of %j is a word prefix, not a substring', (query, label) => {
    const items = [
      // Substring only, and first by label, so only the tier can order them.
      { kind: 'node', id: 'sub', label: label.replace(query, `a${query}`) },
      { kind: 'node', id: 'word', label },
    ];
    expect(ids(rankSuggestions(items, query, 'en'))).toEqual(['node:word', 'node:sub']);
  });

  it('ranks by match tier first, so a weak node match never beats a stronger type match', () => {
    const items = [
      { kind: 'node', id: 'n1', label: 'Strategic goal' }, // word prefix
      { kind: 'node', id: 'n2', label: 'Subgoals' }, // substring
      { kind: 'nodeType', id: 'Goal', label: 'Goal' }, // exact
      { kind: 'node', id: 'n3', label: 'Goals 2030' }, // prefix
      { kind: 'node', id: 'n4', label: 'GOAL' }, // exact, case-insensitive
      { kind: 'template', id: 't1', label: 'Goal' },
      { kind: 'template', id: 't2', label: 'Goals 2030' },
      { kind: 'node', id: 'n5', label: 'Gaol' }, // no fuzzy match
    ];
    expect(ids(rankSuggestions(items, 'goal', 'en'))).toEqual([
      'node:n4',
      'nodeType:Goal',
      'template:t1',
      'node:n3',
      'template:t2',
      'node:n1',
      'node:n2',
    ]);
  });

  it('matches aliases, breaks ties by locale-aware label then id, and caps the list', () => {
    const alias = {
      kind: 'command',
      id: 'sub',
      label: 'Create subscription',
      aliases: ['Webhook'],
    };
    expect(ids(rankSuggestions([alias], 'webhook', 'en'))).toEqual(['command:sub']);

    const sv = [
      { kind: 'node', id: 'b', label: 'Ö' },
      { kind: 'node', id: 'a', label: 'Ä' },
      { kind: 'node', id: 'c', label: 'Ä' },
    ];
    expect(ids(rankSuggestions(sv, '', 'sv'))).toEqual(['node:a', 'node:c', 'node:b']);

    const many = Array.from({ length: 12 }, (_, i) => ({ kind: 'node', id: `n${i}`, label: 'x' }));
    expect(rankSuggestions(many, 'x', 'en')).toHaveLength(MAX_SUGGESTIONS);
  });
});

describe('useCommandSuggestions', () => {
  const context = { view: 'interactive', locale: 'en' };
  const nodeTypes = [{ id: 'Goal', label: 'Goal' }];
  let registry;
  const wrapper = ({ children }) => (
    <CommandRegistryContext.Provider value={registry}>{children}</CommandRegistryContext.Provider>
  );

  beforeEach(() => {
    vi.useFakeTimers();
    registry = createCommandRegistry();
    registry.register({
      id: 'goal-command',
      labelKey: 'Goal command',
      isAvailable: () => true,
      execute: async () => {},
    });
    api.searchGraph.mockReset();
    api.listTemplates.mockReset().mockResolvedValue({ templates: [] });
  });
  afterEach(() => vi.useRealTimers());

  const settle = (ms) => act(async () => vi.advanceTimersByTimeAsync(ms));

  it('plain text yields debounced nodes and node types only; slash yields commands only', async () => {
    api.searchGraph.mockResolvedValue({
      nodes: [
        { id: 'n1', name: 'Goals 2030', type: 'Goal' },
        { id: 'c1', name: 'Goal community', type: 'Community' },
      ],
    });
    api.listTemplates.mockResolvedValue({ templates: [{ template_id: 't1', name: 'Goal' }] });
    const { result, rerender } = renderHook(
      ({ input }) => useCommandSuggestions(input, context, nodeTypes),
      { wrapper, initialProps: { input: 'goal' } }
    );
    await settle(NODE_QUERY_DEBOUNCE_MS - 1);
    expect(api.searchGraph).not.toHaveBeenCalled();
    // Node types are debounced with the nodes, not shown ahead of them.
    expect(result.current).toMatchObject({ status: 'loading', items: [] });

    await settle(1);
    expect(api.searchGraph).toHaveBeenCalledWith('goal', { limit: 10, federationDepth: 1 });
    expect(ids(result.current.items)).toEqual(['nodeType:Goal', 'template:t1', 'node:n1']);

    rerender({ input: '/goal' });
    await settle(NODE_QUERY_DEBOUNCE_MS);
    expect(ids(result.current.items)).toEqual(['command:goal-command']);
    expect(api.searchGraph).toHaveBeenCalledTimes(1);
  });

  it('discards a superseded search and offers nothing without a registry', async () => {
    let resolveFirst;
    api.searchGraph
      .mockImplementationOnce(() => new Promise((resolve) => (resolveFirst = resolve)))
      .mockResolvedValueOnce({ nodes: [{ id: 'n2', name: 'Goal B', type: 'Goal' }] });
    const { result, rerender } = renderHook(
      ({ input }) => useCommandSuggestions(input, context, nodeTypes),
      { wrapper, initialProps: { input: 'goal a' } }
    );
    await settle(NODE_QUERY_DEBOUNCE_MS);
    rerender({ input: 'goal b' });
    await act(async () => resolveFirst({ nodes: [{ id: 'n1', name: 'Goal A', type: 'Goal' }] }));
    expect(ids(result.current.items)).toEqual([]);

    await settle(NODE_QUERY_DEBOUNCE_MS);
    expect(ids(result.current.items)).toEqual(['node:n2']);

    registry = null;
    const kiosk = renderHook(() => useCommandSuggestions('/', context, nodeTypes), { wrapper });
    expect(kiosk.result.current.items).toEqual([]);
  });

  it.each(['/goal', 'goal'])('discards late templates for displayed %s results', async (input) => {
    let resolveTemplates;
    api.listTemplates.mockImplementationOnce(
      () => new Promise((resolve) => (resolveTemplates = resolve))
    );
    api.searchGraph.mockResolvedValue({ nodes: [{ id: 'n1', name: 'Goal', type: 'Goal' }] });
    const { result, rerender } = renderHook(
      ({ value }) => useCommandSuggestions(value, context, nodeTypes),
      { wrapper, initialProps: { value: input } }
    );
    await settle(NODE_QUERY_DEBOUNCE_MS);
    const initial = ids(result.current.items);
    await act(async () => resolveTemplates({ templates: [{ template_id: 't1', name: 'Goal' }] }));
    expect(ids(result.current.items)).toEqual(initial);
    api.listTemplates.mockImplementation(() => new Promise(() => {}));
    rerender({ value: `${input} ` });
    await settle(NODE_QUERY_DEBOUNCE_MS);
    expect(ids(result.current.items)).toEqual(initial);
    expect(api.listTemplates).toHaveBeenCalledTimes(2);
  });

  it('registers template commands and executes the existing insert command', async () => {
    const insert = vi.fn();
    registry.register({ id: 'template:insert', isAvailable: () => false, execute: insert });
    api.listTemplates.mockResolvedValue({ templates: [{ template_id: 't1', name: 'Goal' }] });
    const { result, rerender } = renderHook(
      ({ input }) => useCommandSuggestions(input, context, nodeTypes),
      { wrapper, initialProps: { input: '/mall' } }
    );
    await settle(1);
    expect(ids(result.current.items)).toEqual(['command:template:insert:t1']);
    await act(async () => result.current.items[0].command.execute(context));
    expect(insert).toHaveBeenCalledWith(context, { template_id: 't1', name: 'Goal' });
    rerender({ input: '/template' });
    await settle(1);
    expect(ids(result.current.items)).toEqual(['command:template:insert:t1']);
  });

  it.each(['/mall', 'goal'])('updates an empty %s list when templates arrive', async (input) => {
    let resolveTemplates;
    api.listTemplates.mockImplementationOnce(
      () => new Promise((resolve) => (resolveTemplates = resolve))
    );
    api.searchGraph.mockResolvedValue({ nodes: [] });
    const { result } = renderHook(() => useCommandSuggestions(input, context, []), { wrapper });
    await settle(NODE_QUERY_DEBOUNCE_MS);
    expect(result.current.items).toEqual([]);
    await act(async () => resolveTemplates({ templates: [{ template_id: 't1', name: 'Goal' }] }));
    expect(ids(result.current.items)).toEqual([
      input === '/mall' ? 'command:template:insert:t1' : 'template:t1',
    ]);
  });

  it.each([false, true])('refetches templates on reopen (visibility: %s)', async (visibility) => {
    api.listTemplates.mockResolvedValue({ templates: [{ template_id: 't1', name: 'Goal' }] });
    const { result, rerender } = renderHook(
      ({ active, visible }) => useCommandSuggestions('/mall', context, [], active, visible),
      { wrapper, initialProps: { active: true, visible: true } }
    );
    await settle(1);
    expect(ids(result.current.items)).toEqual(['command:template:insert:t1']);
    rerender({ active: visibility, visible: false });
    await settle(1); // A hidden refresh must not replace the next visible refresh.
    api.listTemplates.mockResolvedValueOnce({ templates: [] });
    rerender({ active: true, visible: true });
    expect(ids(result.current.items)).toEqual([]);
    await settle(1);
    expect(api.listTemplates).toHaveBeenCalledTimes(2);
    expect(ids(result.current.items)).toEqual([]);
  });

  it.each([false, true])(
    'reuses a pending template request when reopened (response while hidden: %s)',
    async (resolveWhileHidden) => {
      let resolveTemplates;
      api.listTemplates.mockImplementation(
        () => new Promise((resolve) => (resolveTemplates = resolve))
      );
      registry.register({
        id: 'template:save',
        labelKey: 'Save template',
        aliases: ['mall'],
        isAvailable: () => true,
        execute: async () => {},
      });
      const { result, rerender } = renderHook(
        ({ visible }) => useCommandSuggestions('/mall', context, [], true, visible),
        { wrapper, initialProps: { visible: true } }
      );
      await settle(1);
      rerender({ visible: false });
      if (resolveWhileHidden) {
        await act(async () =>
          resolveTemplates({ templates: [{ template_id: 't1', name: 'Goal' }] })
        );
      }
      rerender({ visible: true });
      if (!resolveWhileHidden) {
        await act(async () =>
          resolveTemplates({ templates: [{ template_id: 't1', name: 'Goal' }] })
        );
      }
      expect(ids(result.current.items)).toEqual(
        expect.arrayContaining(['command:template:save', 'command:template:insert:t1'])
      );
      await settle(1);
      expect(api.listTemplates).toHaveBeenCalledTimes(1);
    }
  );

  it.each(['/template', '/mall'])(
    'shows late insert commands alongside save for %s',
    async (input) => {
      let resolveTemplates;
      api.listTemplates.mockImplementation(
        () => new Promise((resolve) => (resolveTemplates = resolve))
      );
      registry.register({
        id: 'template:save',
        labelKey: 'Save template',
        aliases: ['template', 'mall'],
        isAvailable: () => true,
        execute: async () => {},
      });
      const { result } = renderHook(() => useCommandSuggestions(input, context, []), { wrapper });
      await settle(1);
      expect(ids(result.current.items)).toEqual(['command:template:save']);
      await act(async () => resolveTemplates({ templates: [{ template_id: 't1', name: 'Goal' }] }));
      expect(ids(result.current.items)).toEqual(
        expect.arrayContaining(['command:template:save', 'command:template:insert:t1'])
      );
    }
  );

  it('keeps existing commands visible while templates load', async () => {
    api.listTemplates.mockImplementation(() => new Promise(() => {}));
    const { result } = renderHook(() => useCommandSuggestions('/goal', context, nodeTypes), {
      wrapper,
    });
    expect(ids(result.current.items)).toEqual(['command:goal-command']);
    await settle(1);
    expect(ids(result.current.items)).toEqual(['command:goal-command']);
    expect(result.current.status).toBe('ready');
  });
});
