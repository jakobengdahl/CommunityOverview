import { useEffect, useMemo, useState } from 'react';
import { isFederatedNode } from '@community-graph/ui-graph-canvas';
import * as api from '../services/api';
import { useI18n } from '../i18n';
import useGraphStore from '../store/graphStore';
import { useCommandRegistry, useCommandRegistryVersion } from './commandRegistry';
import { getTypeLabel } from './appCommands';

// docs/COMMAND_BOX_DESIGN.md, "Suggestion lifecycle and ranking".
export const MAX_SUGGESTIONS = 8;
export const NODE_QUERY_DEBOUNCE_MS = 150;
const MIN_PLAIN_QUERY_CHARS = 2;
// `/find <text>` works in every language, beside the translated keyword.
export const FIND_KEYWORD = 'find';
const NO_TEMPLATES = [];

const TIER_EXACT = 0;
const TIER_PREFIX = 1;
const TIER_WORD_PREFIX = 2;
const TIER_SUBSTRING = 3;
const NO_MATCH = -1;

// Nodes, node types, then templates within a tier. Commands have their own set.
const KIND_ORDER = { node: 0, nodeType: 1, template: 2, command: 0 };

/**
 * Splits input into the command box's modes: `command` when the first
 * non-whitespace character is `/` (bare `/` lists every command), `find` when
 * that `/` starts one of `findKeywords` followed by whitespace (the node search
 * `/find <text>`), `plain` from two non-whitespace characters, otherwise `idle`.
 */
export function parseCommandInput(text, findKeywords = []) {
  const value = text || '';
  const leading = value.trimStart();
  if (leading.startsWith('/')) {
    const find = /^(\S+)\s+([\s\S]*)$/.exec(leading.slice(1));
    if (find && findKeywords.includes(find[1].toLowerCase())) {
      return { mode: 'find', query: find[2].trim() };
    }
    return { mode: 'command', query: leading.slice(1).trim() };
  }
  if (value.replace(/\s/g, '').length >= MIN_PLAIN_QUERY_CHARS) {
    return { mode: 'plain', query: value.trim() };
  }
  return { mode: 'idle', query: '' };
}

function textTier(text, query, locale) {
  const haystack = String(text || '').toLocaleLowerCase(locale);
  if (!haystack) return NO_MATCH;
  if (haystack === query) return TIER_EXACT;
  if (haystack.startsWith(query)) return TIER_PREFIX;
  let index = haystack.indexOf(query);
  if (index < 0) return NO_MATCH;
  // A word prefix is an occurrence starting at a word boundary; the query may
  // itself span several words or punctuation ('goal 2030', 'e-tj').
  while (index >= 0) {
    if (!/[\p{L}\p{N}]$/u.test(haystack.slice(0, index))) return TIER_WORD_PREFIX;
    index = haystack.indexOf(query, index + 1);
  }
  return TIER_SUBSTRING;
}

/** Best tier of the label and aliases for `query`, or -1 for no match. */
export function matchTier(label, aliases, query, locale) {
  const needle = query.toLocaleLowerCase(locale);
  let best = NO_MATCH;
  for (const text of [label, ...(aliases || [])]) {
    const tier = textTier(text, needle, locale);
    if (tier !== NO_MATCH && (best === NO_MATCH || tier < best)) best = tier;
  }
  return best;
}

/**
 * Ranks `{ kind, id, label, aliases? }` items for `query`: match tier, then
 * nodes before node types before templates, then locale-aware label, then id. An empty query
 * keeps every item in label/id order (bare `/`). No fuzzy match, no recency.
 */
export function rankSuggestions(items, query, locale, limit = MAX_SUGGESTIONS) {
  const collator = new Intl.Collator(locale);
  return items
    .map((item) => ({
      item,
      tier: query ? matchTier(item.label, item.aliases, query, locale) : TIER_EXACT,
    }))
    .filter(({ tier }) => tier !== NO_MATCH)
    .sort(
      (a, b) =>
        a.tier - b.tier ||
        KIND_ORDER[a.item.kind] - KIND_ORDER[b.item.kind] ||
        collator.compare(a.item.label, b.item.label) ||
        (a.item.id < b.item.id ? -1 : a.item.id > b.item.id ? 1 : 0)
    )
    .slice(0, limit)
    .map(({ item }) => item);
}

/** A command's translated label, one-line description and aliases, as ranking reads them. */
export function commandSuggestion(command, t) {
  return {
    kind: 'command',
    id: command.id,
    label: t(command.labelKey, command.labelParams),
    description: command.descriptionKey ? t(command.descriptionKey) : undefined,
    aliases: [...(command.aliasKeys || []).map((key) => t(key)), ...(command.aliases || [])],
    command,
  };
}

// The bare `/` list's sections, in display order.
export const COMMAND_GROUPS = [
  'find',
  'create',
  'session',
  'view',
  'annotate',
  'experts',
  'templates',
  'other',
];

/** The bare `/` list's section for a command id. */
export function commandGroup(id) {
  if (id === 'command-box:find') return 'find';
  if (id.startsWith('create:') || id === 'save-view' || id === 'save-template') return 'create';
  if (id.startsWith('session:') || id === 'new-session') return 'session';
  if (id.startsWith('canvas:') || id === 'settings' || id.startsWith('settings:')) return 'view';
  if (id.startsWith('annotation:')) return 'annotate';
  if (id.startsWith('expert:')) return 'experts';
  if (id.startsWith('template:')) return 'templates';
  return 'other';
}

/**
 * Splits a node-type scope off a node query: `type:<Type> <text>` in `/find`,
 * `<Type>:<text>` after `@`. The type matches a `nodeTypes` id or label, any
 * case; `/find` keeps an unmatched one (it then finds nothing), `@` treats
 * text whose prefix names no type as an ordinary query.
 */
export function parseTypeScope(query, nodeTypes, mode) {
  const match =
    mode === 'find'
      ? /^type:(\S+)\s*([\s\S]*)$/i.exec(query)
      : /^([^:]+):\s*([\s\S]*)$/.exec(query);
  if (!match) return { type: null, text: query };
  const token = match[1].trim().toLowerCase();
  const known = (nodeTypes || []).find(
    (type) => type.id.toLowerCase() === token || String(type.label).toLowerCase() === token
  );
  if (!known && mode !== 'find') return { type: null, text: query };
  return { type: known ? known.id : match[1], text: match[2].trim() };
}

/**
 * The graph search FloatingSearch runs, minus the types it never lists, shared
 * so the search bar and the command box offer the same nodes for a query; plus
 * whether every hit is a weak match. A hit is strong when its name, aliases and
 * type (key or the shown `typeLabel`) together contain each word of the query,
 * ignoring case and accents. When
 * the backend fell back to meaning-based ranking, its local hits are weak
 * whatever their names, but federated hits appended after them were still
 * matched on text. Weak hits are hinted and not preselected; the order is the
 * backend's.
 */
export async function searchVisibleNodeMatches(
  query,
  { limit = 10, federationDepth, typeLabel = (type) => type, nodeTypes } = {}
) {
  const result = await api.searchGraph(query, { limit, federationDepth, nodeTypes });
  const nodes = (result.nodes || []).filter((n) => n.type !== 'Community');
  const fold = (text) => text.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
  const needle = fold(query.trim());
  const words = needle.split(/\s+/);
  const isStrong = (node) => {
    if (result.semantic && !isFederatedNode(node)) return false;
    const texts = [node.name, ...(node.aliases || []), node.type, typeLabel(node.type)]
      .filter((text) => typeof text === 'string')
      .map(fold);
    return words.every((word) => texts.some((text) => text.includes(word)));
  };
  // An empty needle is a match-all query: every name "contains" it. Within a
  // type scope it lists that type, which is no weak match.
  return { nodes, weak: needle ? !nodes.some(isStrong) : !nodeTypes?.length };
}

/**
 * Suggestions for the command box's current `input`. Slash mode offers the
 * registry's available commands only, filtered immediately; plain mode offers
 * node types (`nodeTypes`: `{ id, label }`), nodes and readable templates once
 * the debounced searches settle, never commands. A superseded search's result is discarded.
 * With a `findKeyword`, slash mode also offers a find item completing to
 * `/<findKeyword> `, and `/find` or `/<findKeyword>` plus text searches nodes as
 * the search bar does, in its order. A type scope (parseTypeScope) lists
 * nodes of that type only. A bare `/` lists every command by COMMAND_GROUPS
 * section. `preselect` says whether the first item starts selected: not when
 * every find hit is a weak match, as in the search bar.
 */
export function useCommandSuggestions(
  input,
  context,
  nodeTypes,
  active = true,
  visible = true,
  findKeyword = null
) {
  const { t, language } = useI18n();
  const registry = useCommandRegistry();
  const registryVersion = useCommandRegistryVersion(registry);
  const federationDepth = useGraphStore((s) => s.federationDepth);
  const schema = useGraphStore((s) => s.schema);
  const findKeywords = findKeyword ? [FIND_KEYWORD, findKeyword.toLowerCase()] : [];
  const { mode, query } = parseCommandInput(input, findKeywords);
  const typeScope =
    mode === 'find' || mode === 'plain'
      ? parseTypeScope(query, nodeTypes, mode)
      : { type: null, text: query };
  const searchable =
    mode === 'find'
      ? Boolean(typeScope.type) || query.replace(/\s/g, '').length >= MIN_PLAIN_QUERY_CHARS
      : mode !== 'idle';
  const enabled = registry && context.view === 'interactive' && searchable && active;
  // A fresh identity also prevents a previous visit to the same query from resurfacing.
  const request = useMemo(
    () => (enabled ? {} : null),
    [enabled, input, mode, query, federationDepth]
  );
  // Keep an undisplayed request across dismissal; refresh once a list was shown.
  const [templateState, setTemplateState] = useState({ request: null, visible, current: null });
  let templateRequest = templateState.current;
  if (templateState.request !== request || templateState.visible !== visible) {
    templateRequest = !request
      ? null
      : templateState.request === request && (!visible || !templateRequest.displayed)
        ? templateRequest
        : { displayed: false };
    setTemplateState({ request, visible, current: templateRequest });
  }
  const [search, setSearch] = useState({
    request: null,
    nodes: [],
    weak: false,
    failed: false,
  });
  const [templateSearch, setTemplateSearch] = useState({ request: null, templates: [] });

  useEffect(() => {
    if (!templateRequest || mode === 'find') return undefined;
    let cancelled = false;
    const timer = setTimeout(
      () => {
        api.listTemplates().then(
          (result) => {
            if (cancelled) return;
            if (
              !templateRequest.displayed ||
              (mode === 'command' && ['mall', 'template'].includes(query.toLowerCase()))
            )
              setTemplateSearch({
                request: templateRequest,
                templates: result.templates || NO_TEMPLATES,
              });
          },
          () => {
            if (cancelled) return;
            if (!templateRequest.displayed)
              setTemplateSearch({ request: templateRequest, templates: NO_TEMPLATES });
          }
        );
      },
      mode === 'plain' ? NODE_QUERY_DEBOUNCE_MS : 0
    );
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [templateRequest, mode, query]);

  useEffect(() => {
    if (!request || mode === 'command') return undefined;
    let cancelled = false;
    const timer = setTimeout(() => {
      searchVisibleNodeMatches(typeScope.text, {
        federationDepth,
        typeLabel: (type) => getTypeLabel(schema, type, language),
        nodeTypes: typeScope.type ? [typeScope.type] : undefined,
      }).then(
        ({ nodes, weak }) => {
          if (!cancelled) setSearch({ request, nodes, weak, failed: false });
        },
        () => {
          if (!cancelled) setSearch({ request, nodes: [], weak: false, failed: true });
        }
      );
    }, NODE_QUERY_DEBOUNCE_MS);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [request, mode, typeScope.text, typeScope.type, federationDepth, schema, language]);

  const templates =
    templateSearch.request === templateRequest ? templateSearch.templates : NO_TEMPLATES;
  useEffect(() => {
    if (!registry || mode !== 'command' || !request) return undefined;
    const cleanups = templates.map((template) =>
      registry.register({
        id: `template:insert:${template.template_id}`,
        labelKey: 'template.insert_command',
        labelParams: { name: template.name },
        aliases: ['template', 'mall', template.name],
        isAvailable: (ctx) => ctx.view === 'interactive',
        execute: (ctx) => {
          const insert = registry.get('template:insert');
          if (!insert) throw new Error('Template insertion unavailable');
          return insert.execute(ctx, template);
        },
      })
    );
    return () => cleanups.forEach((cleanup) => cleanup());
  }, [registry, mode, request, templates]);

  const { locale } = context;
  const commandItems = useMemo(() => {
    if (!registry || mode !== 'command') return [];
    const items = registry
      .list(context)
      .filter(
        (command) =>
          !command.id.startsWith('template:insert:') ||
          templates.some((template) => command.id === `template:insert:${template.template_id}`)
      )
      .map((command) => commandSuggestion(command, t));
    if (findKeyword) {
      items.push({
        kind: 'command',
        id: 'command-box:find',
        label: t('command_box.find_command'),
        aliases: [...new Set([FIND_KEYWORD, findKeyword])],
        completion: `/${findKeyword} `,
      });
    }
    if (!query) {
      // Bare `/`: every command, by section.
      const collator = new Intl.Collator(locale);
      return items
        .map((item) => ({ ...item, group: commandGroup(item.id) }))
        .sort(
          (a, b) =>
            COMMAND_GROUPS.indexOf(a.group) - COMMAND_GROUPS.indexOf(b.group) ||
            collator.compare(a.label, b.label) ||
            (a.id < b.id ? -1 : a.id > b.id ? 1 : 0)
        );
    }
    const listAllTemplates = templates.length && ['mall', 'template'].includes(query.toLowerCase());
    const limit = listAllTemplates ? Infinity : MAX_SUGGESTIONS;
    return rankSuggestions(items, query, locale, limit);
    // registryVersion: a newly registered command must show without an edit.
  }, [registry, registryVersion, mode, query, context, locale, t, templates, findKeyword]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!request) return { mode, items: [], status: 'idle', preselect: true };
  if (mode === 'command') {
    if (
      visible &&
      commandItems.length &&
      (!['mall', 'template'].includes(query.toLowerCase()) ||
        templateSearch.request === templateRequest)
    )
      templateRequest.displayed = true;
    return { mode, items: commandItems, status: 'ready', preselect: true };
  }

  // Node types wait for the same debounced search as nodes, so the list
  // appears once and never reorders when the nodes arrive.
  const current = search.request === request;
  if (!current) return { mode, items: [], status: 'loading', preselect: true };
  const typeItems = (nodeTypes || []).map((type) => ({ kind: 'nodeType', ...type }));
  const nodeItems = search.nodes.map((node) => ({
    kind: 'node',
    id: node.id,
    label: node.name,
    typeLabel: node.type ? getTypeLabel(schema, node.type, language) : null,
    node,
  }));
  const templateItems = templates.map((template) => ({
    kind: 'template',
    id: template.template_id,
    label: template.name,
    template,
  }));
  const status = search.failed ? 'error' : 'ready';
  if (mode === 'find' || typeScope.type) {
    return { mode, items: nodeItems.slice(0, MAX_SUGGESTIONS), status, preselect: !search.weak };
  }
  const items = rankSuggestions([...nodeItems, ...typeItems, ...templateItems], query, locale);
  if (visible && items.length) templateRequest.displayed = true;
  return {
    mode,
    items,
    status,
    preselect: true,
  };
}
