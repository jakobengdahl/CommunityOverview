import {
  useEffect,
  useId,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { useI18n } from '../i18n';
import useGraphStore from '../store/graphStore';
import useUserPreferencesStore from '../store/userPreferencesStore';
import { getSuggestedNodeTypes } from '../commands/appCommands';
import { useCommandRegistry } from '../commands/commandRegistry';
import { parseCommandInput, useCommandSuggestions } from '../commands/commandSuggestions';
import { showNodeOnCanvas } from '../utils/showNodeOnCanvas';
import { focusCommandBox } from '../utils/focusCommandBox';

const KIND_LABEL_KEYS = {
  node: 'command_box.kind_node',
  nodeType: 'command_box.kind_node_type',
  template: 'command_box.kind_template',
  command: 'command_box.kind_command',
};

/**
 * The text a node suggestion inserts: a reference the assistant can resolve by
 * id. A whitespace-preceded `@` in the name is dropped, as it would start a new
 * `@` trigger inside the reference.
 */
function formatReference(kind, id, displayName) {
  const display = String(displayName ?? id);
  const name = (kind === 'template' ? display.replace(/\\/g, '').replace(/[\r\n]+/g, ' ') : display)
    .replace(/[[\]]/g, '')
    .replace(/(?<=\s)@+/g, '');
  return `[${name}](${kind}:${id})`;
}

export function formatNodeReference(node) {
  return formatReference('node', node.id, node.name);
}

/**
 * What an inserted mention shows in the draft: `@` and the name on one line.
 * A whitespace-preceded `@` in the name is dropped, as in formatReference.
 */
export function formatMentionLabel(name) {
  const clean = String(name ?? '')
    .replace(/\\/g, '')
    .replace(/\s+/g, ' ')
    .replace(/(?<=\s)@+/g, '')
    .trim();
  return `@${clean}`;
}

/**
 * Where `mentions` (`{ label, reference, start }`) stand in `text`: each whose
 * label is still at its `start`, after whitespace (or the start) and not
 * followed by a letter or digit, never overlapping. Text typed to look like
 * a mention is not one.
 */
export function mentionRanges(text, mentions) {
  const ranges = [];
  for (const mention of mentions) {
    const { label, start } = mention;
    const end = start + label.length;
    if (!text.startsWith(label, start)) continue;
    if (start > 0 && !/\s/.test(text.charAt(start - 1))) continue;
    if (/[\p{L}\p{N}_]/u.test(text.charAt(end))) continue;
    if (ranges.some((r) => start < r.end && end > r.start)) continue;
    ranges.push({ start, end, mention });
  }
  return ranges.sort((a, b) => a.start - b.start);
}

/**
 * `mentions` after `[from, to)` is replaced by `length` characters: those
 * before it stay, those after it move, those it touches are gone.
 */
function spliceMentions(mentions, from, to, length) {
  const shift = length - (to - from);
  return mentions.flatMap((m) => {
    if (m.start + m.label.length <= from) return [m];
    if (m.start >= to) return [{ ...m, start: m.start + shift }];
    return [];
  });
}

/** `mentions` placed in `prev`, moved to where they stand in `next`. */
export function rebaseMentions(prev, next, mentions) {
  if (prev === next || !mentions.length) return mentions;
  let head = 0;
  while (head < prev.length && head < next.length && prev[head] === next[head]) head += 1;
  let tail = 0;
  while (
    tail < prev.length - head &&
    tail < next.length - head &&
    prev[prev.length - 1 - tail] === next[next.length - 1 - tail]
  )
    tail += 1;
  return spliceMentions(mentions, head, prev.length - tail, next.length - head - tail);
}

/** The draft as the assistant reads it: every mention as its reference. */
export function expandMentions(text, mentions) {
  let out = '';
  let at = 0;
  for (const { start, end, mention } of mentionRanges(text, mentions)) {
    out += text.slice(at, start) + mention.reference;
    at = end;
  }
  return out + text.slice(at);
}

const isComposingKey = (e) => e.nativeEvent?.isComposing || e.keyCode === 229;

// Space kept between the popup and the visual viewport's top edge, beyond the
// popup's own offset above the box.
const POPUP_VIEWPORT_MARGIN_PX = 8;
// How long after a command runs a dialog it opens counts as opened from the box.
export const DIALOG_OPEN_WAIT_MS = 1000;
const DIALOG_SELECTOR = '[role="dialog"], [role="alertdialog"]';
const MOD_KEY =
  typeof navigator !== 'undefined' && /Mac|iPhone|iPad|iPod/.test(navigator.platform || '')
    ? '⌘'
    : 'Ctrl';

// Set when the shortcut opened the chat panel; the box it mounts takes focus.
let focusOnMount = false;

/**
 * Ctrl/Cmd+K anywhere focuses the command box, and so does `/` outside a text
 * field in the command-box-only layout (the classic one keeps it for the
 * search bar); keys inside another dialog stay that dialog's. With the chat
 * panel closed the box is not mounted, so the shortcut opens the panel and the
 * box focuses itself on mount. Mounted once, where it outlives the panel.
 */
export function useCommandBoxShortcut(enabled) {
  const commandBoxOnly = useUserPreferencesStore((s) => s.preferences.hideClassicSurfaces);
  useEffect(() => {
    if (!enabled) return undefined;
    const handleGlobalKeyDown = (e) => {
      if (e.defaultPrevented || e.isComposing) return;
      const modK =
        (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'k';
      const target = e.target instanceof Element ? e.target : null;
      const editable = target?.closest(
        'input, textarea, select, [contenteditable=""], [contenteditable="true"]'
      );
      const slash =
        commandBoxOnly && e.key === '/' && !e.ctrlKey && !e.metaKey && !e.altKey && !editable;
      if (!modK && !slash) return;
      const input = document.querySelector('[data-command-box]');
      if (input?.disabled) return;
      const dialog = target?.closest(DIALOG_SELECTOR);
      if (dialog && !dialog.contains(input)) return;
      e.preventDefault();
      if (input) {
        input.focus();
        return;
      }
      focusOnMount = true;
      useGraphStore.getState().setChatPanelOpen(true);
    };
    document.addEventListener('keydown', handleGlobalKeyDown);
    return () => document.removeEventListener('keydown', handleGlobalKeyDown);
  }, [enabled, commandBoxOnly]);
}

/**
 * The node reference being typed at `caret`: the nearest `@` before it, unless
 * that `@` follows a non-whitespace character (an e-mail address), and the text
 * from there to the caret, spaces included so multi-word names can be queried.
 * `null` without one, or when that `@` starts a mention (`ranges`, from
 * mentionRanges), whether the caret is after it or inside it. Accepting a
 * suggestion replaces `[start, caret)`.
 */
export function mentionAtCaret(text, caret, ranges = []) {
  const start = text.lastIndexOf('@', caret - 1);
  if (start < 0 || /\S/.test(text.charAt(start - 1))) return null;
  if (ranges.some((r) => r.start === start)) return null;
  return { start, query: text.slice(start + 1, caret) };
}

/**
 * ChatPanel's single chat input. Inside the interactive App, which provides the
 * command registry, it is the command box (docs/COMMAND_BOX_DESIGN.md); without
 * a registry (kiosk views) it is a plain textarea with no suggestion machinery.
 * `ref.current.submit()` is the send control's action and follows Enter's rules.
 */
function ChatComposer(props) {
  const registry = useCommandRegistry();
  return registry ? <CommandBox {...props} registry={registry} /> : <PlainComposer {...props} />;
}

function PlainComposer({ ref, value, onChange, onSend, ...textareaProps }) {
  useImperativeHandle(ref, () => ({ submit: onSend }), [onSend]);
  return (
    <textarea
      className="chat-input"
      value={value}
      onChange={(e) => onChange(e.target.value)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' && !e.shiftKey && !isComposingKey(e)) {
          e.preventDefault();
          onSend();
        }
      }}
      rows={3}
      {...textareaProps}
    />
  );
}

function CommandBox({ ref, registry, value, onChange, onSend, onFocus, disabled, placeholder }) {
  const { t, language } = useI18n();
  const schema = useGraphStore((s) => s.schema);
  const federationDepth = useGraphStore((s) => s.federationDepth);
  const commandBoxOnly = useUserPreferencesStore((s) => s.preferences.hideClassicSurfaces);
  const baseId = useId();
  const boxRef = useRef(null);
  const inputRef = useRef(null);
  const backdropRef = useRef(null);
  const pendingCaret = useRef(null);
  const canvasPick = useRef(0);
  const dialogWatch = useRef(null);
  const autoFocused = useRef(false);

  const [focused, setFocused] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const [activeKey, setActiveKey] = useState(null);
  // The caret as last reported for `value`; any other value has it at the end.
  const [selection, setSelection] = useState({ value: '', caret: 0 });
  const [frozenInput, setFrozenInput] = useState(null);
  const [failure, setFailure] = useState(null);
  const [popupSpace, setPopupSpace] = useState(null);
  // The scope a `/find` Enter was pressed in before its results arrived.
  const [pendingFind, setPendingFind] = useState(null);
  // Inserted mentions: the draft shows `label` at `start`, the assistant gets
  // `reference`. Placed in `text`; any other value moves them along.
  const [mentionState, setMentionState] = useState({ text: value, list: [] });
  if (mentionState.text !== value) {
    setMentionState({
      text: value,
      list: rebaseMentions(mentionState.text, value, mentionState.list),
    });
  }
  const mentions = mentionState.list;
  const latestValue = useRef(value);
  useLayoutEffect(() => {
    latestValue.current = value;
  }, [value]);

  const context = useMemo(() => ({ view: 'interactive', locale: language }), [language]);
  const nodeTypes = useMemo(() => getSuggestedNodeTypes(schema, language), [schema, language]);
  const caret = selection.value === value ? selection.caret : value.length;
  const ranges = useMemo(() => mentionRanges(value, mentions), [value, mentions]);
  // During IME composition the query stays at its pre-composition text.
  const queried = frozenInput ?? { value, caret };
  // Slash mode reads the whole draft; plain text suggests only for an `@`
  // reference at the caret, whose query must never open command mode.
  let suggestionInput = queried.value;
  if (parseCommandInput(queried.value).mode !== 'command') {
    const query =
      mentionAtCaret(
        queried.value,
        queried.caret,
        mentionRanges(queried.value, rebaseMentions(value, queried.value, mentions))
      )?.query ?? '';
    suggestionInput = query.trimStart().startsWith('/') ? '' : query;
  }
  const findKeyword = t('command_box.find_keyword');
  // Keep command matches available to the Run control after the input blurs.
  const suggestionsActive =
    !disabled &&
    (focused ||
      parseCommandInput(suggestionInput, ['find', findKeyword.toLowerCase()]).mode === 'command');
  const { mode, items, status, preselect } = useCommandSuggestions(
    suggestionInput,
    context,
    nodeTypes,
    suggestionsActive,
    !dismissed,
    findKeyword
  );

  // A new query (a caret move included), language or graph scope drops an
  // arrow-key choice before the recomputed results render, so Enter accepts
  // the new list's first item, never one chosen for another query.
  const scope = `${language}|${federationDepth}|${suggestionInput}`;
  const [selectionScope, setSelectionScope] = useState(scope);
  if (selectionScope !== scope) {
    setSelectionScope(scope);
    setActiveKey(null);
  }
  if (pendingFind !== null && pendingFind !== scope) setPendingFind(null);

  const keyOf = (item) => `${item.kind}:${item.id}`;
  // Per item, so a reordered list keeps each option's id: an injective escape
  // of the key (`_` included), as item ids are arbitrary strings.
  const optionId = (item) =>
    `${baseId}-opt-${keyOf(item).replace(/[^A-Za-z0-9-]/g, (c) => `_${c.charCodeAt(0).toString(16)}_`)}`;
  const listboxId = `${baseId}-listbox`;
  const helpId = `${baseId}-help`;

  const active = mode !== 'idle' && focused && !disabled;
  const open = active && !dismissed && items.length > 0;
  // An unknown command says so instead of leaving the box silent.
  const noCommand = active && !dismissed && mode === 'command' && items.length === 0;
  const popupShown = open || noCommand;
  // Escape closes the list, or keeps pending results from opening one.
  const ownsEscape = popupShown || (active && !dismissed && status === 'loading');
  // A closed list holds no selection to reappear when it reopens. An open one
  // starts at its first item, as the search bar's does.
  if (!open && activeKey !== null) setActiveKey(null);
  let activeIndex = open ? items.findIndex((item) => keyOf(item) === activeKey) : -1;
  // A choice the same query's list no longer holds (late results re-ranked it
  // out, its command went away) falls back to the first item, as a new list.
  if (open && activeIndex < 0) {
    if (activeKey !== null) setActiveKey(null);
    activeIndex = preselect ? 0 : -1;
  }
  const activeItem = activeIndex >= 0 ? items[activeIndex] : null;

  useLayoutEffect(() => {
    if (pendingCaret.current === null || !inputRef.current) return;
    inputRef.current.setSelectionRange(pendingCaret.current, pendingCaret.current);
    pendingCaret.current = null;
  }, [value]);

  // dvh ignores an on-screen keyboard on iOS, so bound the popup by the room
  // left above the box in the visual viewport instead, and by the nearest
  // scrolling ancestor (the mobile bottom sheet's content), which clips it.
  // Re-measured while open: the box moves when an ancestor scrolls or content
  // above it (indicators, the sheet's header) changes size.
  useLayoutEffect(() => {
    const box = boxRef.current;
    if (!popupShown || !box) return undefined;
    const vv = window.visualViewport;
    let scroller = null;
    for (let el = box.parentElement; el && !scroller; el = el.parentElement) {
      if (getComputedStyle(el).overflowY !== 'visible') scroller = el;
    }
    const measure = () => {
      let ceiling = vv ? vv.offsetTop : 0;
      if (scroller) ceiling = Math.max(ceiling, scroller.getBoundingClientRect().top);
      const top = box.getBoundingClientRect().top;
      setPopupSpace(Math.max(0, Math.floor(top - ceiling - POPUP_VIEWPORT_MARGIN_PX)));
    };
    measure();
    vv?.addEventListener('resize', measure);
    vv?.addEventListener('scroll', measure);
    // Scroll does not bubble; capturing on window sees every ancestor's.
    window.addEventListener('scroll', measure, true);
    const resizeObserver = new ResizeObserver(measure);
    resizeObserver.observe(box);
    if (scroller) resizeObserver.observe(scroller);
    return () => {
      vv?.removeEventListener('resize', measure);
      vv?.removeEventListener('scroll', measure);
      window.removeEventListener('scroll', measure, true);
      resizeObserver.disconnect();
    };
  }, [popupShown]);

  useEffect(() => {
    if (activeIndex >= 0)
      document.getElementById(optionId(activeItem))?.scrollIntoView?.({ block: 'nearest' });
  }, [activeItem]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!focusOnMount) return;
    focusOnMount = false;
    inputRef.current?.focus();
  }, []);

  // In the command-box-only layout the box is where work starts: focus it
  // once on load, unless something else already has focus or the device
  // would raise an on-screen keyboard.
  useEffect(() => {
    if (!commandBoxOnly || autoFocused.current) return;
    autoFocused.current = true;
    const current = document.activeElement;
    if (current && current !== document.body) return;
    focusCommandBox();
  }, [commandBoxOnly]);

  useEffect(() => () => dialogWatch.current?.(), []);

  // Focus comes back to the box once a dialog a command opened has closed,
  // unless the dialog handed it somewhere else. Watched from before the
  // command runs; `settle()`, once it has run, gives it DIALOG_OPEN_WAIT_MS
  // to open one before the watch stops.
  const watchDialogs = () => {
    dialogWatch.current?.();
    const foreign = () =>
      [...document.querySelectorAll(DIALOG_SELECTOR)].filter((d) => !d.contains(boxRef.current));
    const before = new Set(foreign());
    let opened = false;
    let observer = null;
    let timer = null;
    const stop = () => {
      observer?.disconnect();
      clearTimeout(timer);
      if (dialogWatch.current === stop) dialogWatch.current = null;
    };
    const check = () => {
      const added = foreign().some((d) => !before.has(d));
      if (!opened) {
        if (added) {
          opened = true;
          clearTimeout(timer);
        }
        return;
      }
      if (added) return;
      stop();
      const current = document.activeElement;
      if (!current || current === document.body) inputRef.current?.focus();
    };
    observer = new MutationObserver(check);
    observer.observe(document.body, { childList: true, subtree: true });
    dialogWatch.current = stop;
    const settle = () => {
      if (opened || dialogWatch.current !== stop) return;
      timer = setTimeout(stop, DIALOG_OPEN_WAIT_MS);
    };
    return { stop, settle };
  };

  const close = () => {
    setDismissed(true);
    setActiveKey(null);
    setPendingFind(null);
  };

  const edit = (target) => {
    setActiveKey(null);
    setDismissed(false);
    setFailure(null);
    setSelection({ value: target.value, caret: target.selectionStart ?? target.value.length });
    onChange(target.value);
  };

  // Suggestions replace the `@` reference they were queried with. A text
  // kept open (a type scope) ends at the caret and keeps its list.
  const insert = (text, { mention = null, keepOpen = false } = {}) => {
    const found = mentionAtCaret(value, caret, ranges);
    if (!found) return;
    const { start } = found;
    const rest = value.slice(caret);
    const gap = keepOpen || /^\s/.test(rest) ? '' : ' ';
    const next = `${value.slice(0, start)}${text}${gap}${rest}`;
    const nextCaret = start + text.length + (keepOpen ? 0 : 1);
    pendingCaret.current = nextCaret;
    setSelection({ value: next, caret: nextCaret });
    const kept = spliceMentions(mentions, start, caret, next.length - value.length + caret - start);
    setMentionState({ text: next, list: mention ? [...kept, { ...mention, start }] : kept });
    if (keepOpen) {
      setActiveKey(null);
      setDismissed(false);
    } else close();
    onChange(next);
    inputRef.current?.focus();
  };

  // Replaces the whole draft and keeps the list open for it.
  const setDraft = (next) => {
    pendingCaret.current = next.length;
    setSelection({ value: next, caret: next.length });
    setActiveKey(null);
    setDismissed(false);
    setFailure(null);
    onChange(next);
    inputRef.current?.focus();
  };

  const nodeMention = (node) => ({
    label: formatMentionLabel(node.name ?? node.id),
    reference: formatNodeReference(node),
  });

  const insertNode = (node) => {
    const mention = nodeMention(node);
    if (mode === 'find') {
      const next = `${mention.label} `;
      setMentionState({ text: next, list: [{ ...mention, start: 0 }] });
      setDraft(next);
    } else insert(mention.label, { mention });
  };

  // The search bar's add path. The `@` reference or `/find` draft it was
  // found with is consumed; the rest of the draft stays.
  const addToCanvas = (node) => {
    const pick = canvasPick.current + 1;
    canvasPick.current = pick;
    showNodeOnCanvas(node, useGraphStore.getState(), () => canvasPick.current === pick);
    close();
    const mention = mode === 'find' ? null : mentionAtCaret(value, caret, ranges);
    if (!mention) {
      onChange('');
      return;
    }
    const before = value.slice(0, mention.start);
    let rest = value.slice(caret);
    if (!before || /\s$/.test(before)) rest = rest.replace(/^\s+/, '');
    pendingCaret.current = before.length;
    setSelection({ value: before + rest, caret: before.length });
    onChange(before + rest);
  };

  const runCommand = async (item) => {
    close();
    const command = registry.get(item.id);
    const accepted = latestValue.current;
    const stillOffered =
      parseCommandInput(accepted).mode === 'command' &&
      command === item.command &&
      command.isAvailable(context);
    const watch = stillOffered ? watchDialogs() : null;
    try {
      if (!stillOffered) throw new Error('command no longer available');
      await command.execute(context);
      watch.settle();
    } catch {
      watch?.stop();
      // A new sequence number remounts the announcement, so a repeated
      // identical failure still reaches the live region.
      setFailure((prev) => ({
        message: t('command_box.command_failed', { label: item.label }),
        seq: (prev?.seq ?? 0) + 1,
      }));
      return;
    }
    // Text typed while the handoff was pending is a new draft; keep it.
    if (latestValue.current === accepted) onChange('');
  };

  const insertItem = (item) => {
    if (item.kind === 'node') insertNode(item.node);
    else if (item.kind === 'template') {
      insert(formatMentionLabel(item.label), {
        mention: {
          label: formatMentionLabel(item.label),
          reference: formatReference('template', item.id, item.label),
        },
      });
    } else insert(item.label);
  };

  // Enter: run a command, list a type's nodes, put a /find node on the
  // canvas, insert an `@` node as a mention or anything else as text.
  const accept = (item) => {
    if (item.completion) setDraft(item.completion);
    else if (item.kind === 'command') runCommand(item);
    else if (item.kind === 'node' && mode === 'find') addToCanvas(item.node);
    else if (item.kind === 'nodeType') insert(`@${item.label}:`, { keepOpen: true });
    else insertItem(item);
  };

  // Tab: write the item into the draft without running or adding anything.
  const complete = (item) => {
    if (item.completion) setDraft(item.completion);
    else if (item.kind === 'command') setDraft(`/${item.label}`);
    else if (mode === 'find')
      setDraft(`${/^\s*\/\S+\s+(?:type:\S+\s*)?/i.exec(value)[0]}${item.label}`);
    else insertItem(item);
  };

  const submit = () => {
    // A closed list (the box blurred or Escape dismissed it) still runs the
    // first match, or asks the slashless text when nothing matches.
    const closedCommand = mode === 'command' && (!focused || dismissed);
    const submissionItem = activeItem || (closedCommand ? items[0] : null);
    if (submissionItem) accept(submissionItem);
    // `/find` text is a search, never a chat message. Before its results
    // arrive, Enter adds the first one once they do, as in the search bar.
    else if (mode === 'find') {
      if (status === 'loading') {
        setDismissed(false);
        setPendingFind(scope);
      }
    } else if (noCommand || closedCommand) {
      setDraft(value.slice(1));
    } else if (parseCommandInput(value).mode !== 'command') {
      close();
      onSend(expandMentions(value, mentions));
    }
  };

  useEffect(() => {
    if (pendingFind === null || status === 'loading') return;
    setPendingFind(null);
    // Weak hits stay listed for the user to choose from.
    if (mode === 'find' && preselect && items.length > 0) addToCanvas(items[0].node);
  }, [pendingFind, status]); // eslint-disable-line react-hooks/exhaustive-deps
  useImperativeHandle(ref, () => ({ submit }));

  const handleKeyDown = (e) => {
    if (isComposingKey(e)) return;
    const eligible = active && items.length > 0;
    const step = (index) => {
      e.preventDefault();
      setDismissed(false);
      setFailure(null);
      setActiveKey(keyOf(items[Math.max(0, Math.min(items.length - 1, index))]));
    };
    if (e.key === 'Tab') {
      if (!e.shiftKey && activeItem) {
        e.preventDefault();
        complete(activeItem);
      }
    } else if (e.key === 'ArrowDown' && eligible) {
      step(activeIndex + 1);
    } else if (e.key === 'ArrowUp' && open) {
      step(activeIndex - 1);
    } else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && activeItem?.kind === 'node') {
      e.preventDefault();
      addToCanvas(activeItem.node);
    } else if (e.key === 'Enter' && e.shiftKey && activeItem?.kind === 'node') {
      e.preventDefault();
      insertNode(activeItem.node);
    } else if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      submit();
    } else if (e.key === 'Escape' && (ownsEscape || value !== '')) {
      // The list's Escape, then one clearing the draft. The hosting panel or
      // sheet keeps an empty box's, which also leaves the box.
      e.preventDefault();
      e.stopPropagation();
      if (ownsEscape) close();
      else {
        setFailure(null);
        onChange('');
      }
    } else if (e.key === 'Escape') {
      inputRef.current?.blur();
    }
  };

  let announcement = failure ? <span key={failure.seq}>{failure.message}</span> : '';
  if (!failure && active && !dismissed) {
    if (status === 'loading') announcement = t('command_box.loading');
    else if (status === 'error') announcement = t('command_box.search_failed');
    else if (noCommand) announcement = t('command_box.no_command');
    else if (items.length === 0) announcement = t('command_box.no_results');
    else announcement = t('command_box.results', { count: items.length });
  }

  // The selected item's keys, below the list so no row loses room to them.
  let keysHint = null;
  if (activeItem?.kind === 'node') {
    keysHint =
      mode === 'find'
        ? t('command_box.find_node_keys')
        : t('command_box.mention_node_keys', { mod: MOD_KEY });
  } else if (activeItem?.kind === 'nodeType') keysHint = t('command_box.node_type_keys');
  else if (activeItem?.kind === 'command') keysHint = t('command_box.command_keys');
  else if (activeItem) keysHint = t('command_box.insert_keys');

  let backdrop = null;
  if (ranges.length) {
    const parts = [];
    let at = 0;
    ranges.forEach(({ start, end }) => {
      parts.push(value.slice(at, start));
      parts.push(
        <mark key={start} className="command-box-mention">
          {value.slice(start, end)}
        </mark>
      );
      at = end;
    });
    // A trailing newline needs a character after it to take up its line, as
    // the textarea gives it one.
    parts.push(`${value.slice(at)} `);
    backdrop = (
      <div ref={backdropRef} className="command-box-backdrop" aria-hidden="true">
        {parts}
      </div>
    );
  }

  return (
    <div className="command-box" ref={boxRef}>
      {popupShown && (
        <div
          className="command-box-popup"
          // Keep focus in the box, so blur cannot dismiss before a tap lands or
          // while the popup's padding or scrollbar is pressed.
          onMouseDown={(e) => e.preventDefault()}
          style={popupSpace === null ? undefined : { maxHeight: `min(20rem, ${popupSpace}px)` }}
        >
          {open && (
            <ul
              id={listboxId}
              className="command-box-list"
              role="listbox"
              aria-label={t('command_box.suggestions')}
              // An overflowing scroller is a Tab stop in some browsers; Shift+Tab
              // would land in the popup instead of leaving the box.
              tabIndex={-1}
            >
              {items.map((item, index) => {
                const selected = item === activeItem;
                const header =
                  item.group && item.group !== items[index - 1]?.group ? (
                    <li
                      key={`group:${item.group}`}
                      role="presentation"
                      className="command-box-group"
                    >
                      {t(`command_box.group_${item.group}`)}
                    </li>
                  ) : null;
                return [
                  header,
                  <li
                    key={keyOf(item)}
                    id={optionId(item)}
                    role="option"
                    aria-selected={selected}
                    className={`command-box-option${selected ? ' active' : ''}`}
                    // Accepting mid-composition would rewrite text the IME still owns.
                    onClick={() => {
                      if (frozenInput === null) accept(item);
                    }}
                  >
                    <span className="command-box-option-text">
                      <span className="command-box-option-label">{item.label}</span>
                      {item.description && (
                        <span className="command-box-option-description">{item.description}</span>
                      )}
                    </span>
                    <span className="command-box-option-kind">
                      {item.typeLabel || t(KIND_LABEL_KEYS[item.kind])}
                    </span>
                  </li>,
                ];
              })}
            </ul>
          )}
          {noCommand && (
            <div className="command-box-empty">
              {t('command_box.no_command')}
              <button type="button" onClick={() => setDraft(value.slice(1))}>
                {t('command_box.ask_instead')}
              </button>
            </div>
          )}
          {keysHint && (
            // The help text describes the keys to assistive technology.
            <div className="command-box-footer" aria-hidden="true">
              {keysHint}
            </div>
          )}
        </div>
      )}
      <div className="command-box-modes" role="group" aria-label={t('command_box.mode')}>
        <button
          type="button"
          aria-pressed={!value.startsWith('/')}
          disabled={disabled}
          onClick={() => setDraft(value.startsWith('/') ? value.slice(1) : value)}
        >
          {t('command_box.ask')}
        </button>
        <button
          type="button"
          aria-pressed={value.startsWith('/')}
          disabled={disabled}
          onClick={() => setDraft(value.startsWith('/') ? value : `/${value}`)}
        >
          {t('command_box.command')}
        </button>
      </div>
      <div className={`command-box-field${backdrop ? ' has-mentions' : ''}`}>
        {backdrop}
        <textarea
          ref={inputRef}
          className="chat-input"
          role="combobox"
          data-command-box=""
          aria-label={t('command_box.label')}
          aria-describedby={helpId}
          aria-autocomplete="list"
          aria-haspopup="listbox"
          aria-expanded={open}
          // Read by capture-phase Escape handlers (dialogs, the canvas's double
          // Escape), which leave this Escape to the box.
          data-owns-escape={ownsEscape || value !== '' || undefined}
          aria-controls={open ? listboxId : undefined}
          aria-activedescendant={activeItem ? optionId(activeItem) : undefined}
          value={value}
          onChange={(e) => edit(e.target)}
          onSelect={(e) =>
            setSelection({ value: e.target.value, caret: e.target.selectionStart ?? 0 })
          }
          onScroll={(e) => {
            if (backdropRef.current) backdropRef.current.scrollTop = e.target.scrollTop;
          }}
          onKeyDown={handleKeyDown}
          onCompositionStart={() => setFrozenInput({ value, caret })}
          onCompositionEnd={() => setFrozenInput(null)}
          onFocus={(e) => {
            setFocused(true);
            onFocus?.(e);
          }}
          onBlur={() => {
            setFocused(false);
            setActiveKey(null);
          }}
          placeholder={placeholder}
          rows={3}
          disabled={disabled}
        />
      </div>
      <span id={helpId} className="command-box-visually-hidden">
        {t('command_box.help', { mod: MOD_KEY })}
        {commandBoxOnly && ` ${t('command_box.help_slash')}`}
      </span>
      <span className="command-box-visually-hidden" role="status" aria-live="polite">
        {announcement}
      </span>
    </div>
  );
}

export default ChatComposer;
