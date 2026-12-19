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
import { getSuggestedNodeTypes } from '../commands/appCommands';
import { useCommandRegistry } from '../commands/commandRegistry';
import { parseCommandInput, useCommandSuggestions } from '../commands/commandSuggestions';
import { showNodeOnCanvas } from '../utils/showNodeOnCanvas';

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

const isComposingKey = (e) => e.nativeEvent?.isComposing || e.keyCode === 229;

// Space kept between the popup and the visual viewport's top edge, beyond the
// popup's own offset above the box.
const POPUP_VIEWPORT_MARGIN_PX = 8;

/**
 * The node reference being typed at `caret`: the nearest `@` before it, unless
 * that `@` follows a non-whitespace character (an e-mail address), and the text
 * from there to the caret, spaces included so multi-word names can be queried.
 * `null` without one. Accepting a suggestion replaces `[start, caret)`.
 */
export function mentionAtCaret(text, caret) {
  const start = text.lastIndexOf('@', caret - 1);
  if (start < 0 || /\S/.test(text.charAt(start - 1))) return null;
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
  const baseId = useId();
  const boxRef = useRef(null);
  const inputRef = useRef(null);
  const pendingCaret = useRef(null);
  const canvasPick = useRef(0);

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
  const latestValue = useRef(value);
  useLayoutEffect(() => {
    latestValue.current = value;
  }, [value]);

  const context = useMemo(() => ({ view: 'interactive', locale: language }), [language]);
  const nodeTypes = useMemo(() => getSuggestedNodeTypes(schema, language), [schema, language]);
  const caret = selection.value === value ? selection.caret : value.length;
  // During IME composition the query stays at its pre-composition text.
  const queried = frozenInput ?? { value, caret };
  // Slash mode reads the whole draft; plain text suggests only for an `@`
  // reference at the caret, whose query must never open command mode.
  let suggestionInput = queried.value;
  if (parseCommandInput(queried.value).mode !== 'command') {
    const query = mentionAtCaret(queried.value, queried.caret)?.query ?? '';
    suggestionInput = query.trimStart().startsWith('/') ? '' : query;
  }
  const suggestionsActive = focused && !disabled;
  const findKeyword = t('command_box.find_keyword');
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
  // Escape closes the list, or keeps pending results from opening one.
  const ownsEscape = open || (active && !dismissed && status === 'loading');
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
    if (!open || !box) return undefined;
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
  }, [open]);

  useEffect(() => {
    if (activeIndex >= 0)
      document.getElementById(optionId(activeItem))?.scrollIntoView?.({ block: 'nearest' });
  }, [activeItem]); // eslint-disable-line react-hooks/exhaustive-deps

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

  // Suggestions replace the `@` reference they were queried with.
  const insert = (text) => {
    const mention = mentionAtCaret(value, caret);
    if (!mention) return;
    const { start } = mention;
    const rest = value.slice(caret);
    const next = `${value.slice(0, start)}${text}${/^\s/.test(rest) ? '' : ' '}${rest}`;
    const nextCaret = start + text.length + 1;
    pendingCaret.current = nextCaret;
    setSelection({ value: next, caret: nextCaret });
    close();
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

  const insertNode = (node) => {
    if (mode === 'find') setDraft(`${formatNodeReference(node)} `);
    else insert(formatNodeReference(node));
  };

  // The search bar's add path. The `@` reference or `/find` draft it was
  // found with is consumed; the rest of the draft stays.
  const addToCanvas = (node) => {
    const pick = canvasPick.current + 1;
    canvasPick.current = pick;
    showNodeOnCanvas(node, useGraphStore.getState(), () => canvasPick.current === pick);
    close();
    const mention = mode === 'find' ? null : mentionAtCaret(value, caret);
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
    try {
      if (!stillOffered) throw new Error('command no longer available');
      await command.execute(context);
    } catch {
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
    else if (item.kind === 'template') insert(formatReference('template', item.id, item.label));
    else insert(item.label);
  };

  // Enter: run a command, put a node on the canvas, insert anything else.
  const accept = (item) => {
    if (item.completion) setDraft(item.completion);
    else if (item.kind === 'command') runCommand(item);
    else if (item.kind === 'node') addToCanvas(item.node);
    else insertItem(item);
  };

  // Tab: write the item into the draft without running or adding anything.
  const complete = (item) => {
    if (item.completion) setDraft(item.completion);
    else if (item.kind === 'command') setDraft(`/${item.label}`);
    else if (mode === 'find') setDraft(`${/^\s*\/\S+\s+/.exec(value)[0]}${item.label}`);
    else insertItem(item);
  };

  const submit = () => {
    if (activeItem) accept(activeItem);
    // `/find` text is a search, never a chat message. Before its results
    // arrive, Enter adds the first one once they do, as in the search bar.
    else if (mode === 'find') {
      if (status === 'loading') {
        setDismissed(false);
        setPendingFind(scope);
      }
    } else {
      close();
      onSend();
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
    } else if (e.key === 'Enter' && e.shiftKey && activeItem?.kind === 'node') {
      e.preventDefault();
      insertNode(activeItem.node);
    } else if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      submit();
    } else if (e.key === 'Escape' && ownsEscape) {
      // Only the list's Escape: the hosting panel or sheet keeps the rest, an
      // empty list's too.
      e.preventDefault();
      e.stopPropagation();
      close();
    }
  };

  let announcement = failure ? <span key={failure.seq}>{failure.message}</span> : '';
  if (!failure && active && !dismissed) {
    if (status === 'loading') announcement = t('command_box.loading');
    else if (status === 'error') announcement = t('command_box.search_failed');
    else if (items.length === 0) announcement = t('command_box.no_results');
    else announcement = t('command_box.results', { count: items.length });
  }

  return (
    <div className="command-box" ref={boxRef}>
      {open && (
        <ul
          id={listboxId}
          className="command-box-popup"
          role="listbox"
          aria-label={t('command_box.suggestions')}
          // An overflowing scroller is a Tab stop in some browsers; Shift+Tab
          // would land in the popup instead of leaving the box.
          tabIndex={-1}
          // Keep focus in the box, so blur cannot dismiss before a tap lands or
          // while the popup's padding or scrollbar is pressed.
          onMouseDown={(e) => e.preventDefault()}
          style={popupSpace === null ? undefined : { maxHeight: `min(20rem, ${popupSpace}px)` }}
        >
          {items.map((item) => {
            const selected = item === activeItem;
            return (
              <li
                key={keyOf(item)}
                id={optionId(item)}
                role="option"
                aria-selected={selected}
                className={`command-box-option${selected ? ' active' : ''}`}
                // Accepting mid-composition would rewrite text the IME still owns.
                // Touch has no Shift: a tapped `@` node is inserted as before.
                onClick={() => {
                  if (frozenInput !== null) return;
                  if (item.kind === 'node' && mode !== 'find') insertNode(item.node);
                  else accept(item);
                }}
              >
                <span className="command-box-option-label">{item.label}</span>
                {selected && item.kind === 'node' && (
                  // The help text describes the keys to assistive technology.
                  <span className="command-box-option-keys" aria-hidden="true">
                    {t('command_box.node_keys')}
                  </span>
                )}
                <span className="command-box-option-kind">{t(KIND_LABEL_KEYS[item.kind])}</span>
              </li>
            );
          })}
        </ul>
      )}
      <textarea
        ref={inputRef}
        className="chat-input"
        role="combobox"
        aria-label={t('command_box.label')}
        aria-describedby={helpId}
        aria-autocomplete="list"
        aria-haspopup="listbox"
        aria-expanded={open}
        // Read by dialogs' capture-phase Escape handlers, which defer to it.
        data-owns-escape={ownsEscape || undefined}
        aria-controls={open ? listboxId : undefined}
        aria-activedescendant={activeItem ? optionId(activeItem) : undefined}
        value={value}
        onChange={(e) => edit(e.target)}
        onSelect={(e) =>
          setSelection({ value: e.target.value, caret: e.target.selectionStart ?? 0 })
        }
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
      <span id={helpId} className="command-box-visually-hidden">
        {t('command_box.help')}
      </span>
      <span className="command-box-visually-hidden" role="status" aria-live="polite">
        {announcement}
      </span>
    </div>
  );
}

export default ChatComposer;
