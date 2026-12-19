# Unified command box interaction design

**Status: Design (target state), approved; partly implemented.**
The command registry and suggestion providers exist in
`frontend/web/src/commands/` (registry, ranking, node/type/command providers and
the interactive view's commands), and the chat composer uses them
(`frontend/web/src/components/ChatComposer.jsx`): suggestions, keyboard, touch
and combobox semantics as below. On mobile the composer is still the chat bottom
sheet's input, which keeps it above the keyboard while the sheet is open; it is
not yet visible with the sheet closed. The hide-classic-surfaces preference is
implemented as **Settings → Command box only**: the server keeps it per signed-in
user (`/api/user-preferences`), and it hides `FloatingSearch` and
`FloatingToolbar` (on mobile, the Search and Create slots) while the assistant
is available, with a dismissible first-use hint above the composer.
The five product choices below are settled. The remaining mechanics are design
choices made here under delegated authority, with a reason for each.

## Settled product choices

- Desktop: the box sits **below the chat history and replaces the chat input**;
  there is one place to type.
- Mobile: the box is **pinned to the bottom, above the on-screen keyboard, and
  always visible**, including when the keyboard is closed.
- Commands appear **only after a `/` prefix**. Otherwise suggestions mix nodes
  and node types; ordinary chat text never executes a command.
- Kiosk views get **neither the command box nor any of its features**. They do
  not register its commands, suggestion providers or keyboard handlers.
- **Hide classic surfaces** defaults to **off**, is **per-user and remembered**,
  and hides only the separate search bar and add-node / view buttons. Settings
  and account menus remain available.

## Suggestion lifecycle and ranking

| Choice | Rule | Reason |
|---|---|---|
| Trigger | With input focus, suggest nodes, node types and templates only after an `@` trigger (owner decision 2026-11-22): the query is the text from the nearest `@` before the caret up to the caret, may contain spaces, and needs two non-whitespace characters. An `@` directly after a non-whitespace character (an e-mail address) is not a trigger; without an active `@` there are no plain-text suggestions. A slash at the start of the input, ignoring leading whitespace, enters command mode immediately; bare `/` lists available commands. Slashes elsewhere are ordinary text. | Avoid noisy single-letter searches while keeping command discovery immediate. |
| Debounce | Debounce node/type queries by 150 ms after the last edit; filter the local command registry immediately. Cancel superseded work and discard results for an old query, scope or closed popup. | Reduce query traffic without delaying local commands or showing stale results. |
| Show | Open when the trigger is satisfied and at least one eligible result exists. The first item starts selected, as in the search bar (owner decision 2026-12-19), except when every `/find` hit is a weak match (no hit has the query in its name or aliases), where the search bar selects nothing either. Loading, no-results and error feedback are non-selectable status text. | One highlight model across the search bar and the box; keyboard users accept the top match without arrowing to it. Chat stays one Esc away. |
| Hide | Close on Esc, loss of focus outside the box and popup, cleared/short input, no results, submission or acceptance. After Esc, keep closed until the next edit or explicit ArrowDown request. | Dismissal stays effective and stale choices cannot be accepted. |
| Candidate sets | Plain text includes nodes, node types and readable templates; slash mode includes registered commands, including one insert command per readable template, matching the text after `/`, plus a built-in find item. Bare `/mall` and `/template` list template insert commands. `/find <text>` (or the translated keyword, `/hitta` in Swedish) followed by two non-whitespace characters lists the search bar's node results for the text, in its order. Respect current graph scope and permissions in all modes. | Commands cannot leak into ordinary chat completion; a node can reach the canvas without the search bar. |
| Ranking | Match case-insensitively against displayed labels and declared aliases: exact match, then prefix, then word prefix, then substring. Within a match tier put nodes before node types and templates after both; then sort by locale-aware label and stable ID. Commands use the same match tiers, label and ID tie-breaks in their separate set; `/mall` and `/template` show the full list of template commands. No recency boost or fuzzy matches. | Predictable primary match tiers prevent a weak node match from outranking an exact type match. |
| Size | Show at most eight results in a scrollable list, scrolling the active item into view. Bare `/` uses the command label/ID ordering. | Bound visual and assistive-technology navigation effort. |

For example, an exact node-type label beats a node's substring match. An exact
node label beats an exact type label. No command competes with either in plain
text mode. A language or graph-scope change clears selection and recomputes
results before acceptance is possible.

## Keyboard and acceptance

| Choice | Rule | Reason |
|---|---|---|
| Tab | Complete the **selected** suggestion into the draft without running or adding anything: a command becomes `/<label>`, the find item `/find `, a `/find` node `/find <name>`; an `@` node, type or template inserts its reference or label as on acceptance. Prevent default only when an item is selected. Otherwise use native focus traversal; Shift+Tab always traverses backwards. | Completion is reviewable before Enter executes, as in a shell. |
| Arrows | ArrowDown moves one item down (to the first when none is selected), ArrowUp one item up; both stop at the ends, as in the search bar. ArrowDown can reopen an eligible dismissed list. With no eligible list, preserve native caret movement. | One highlight model without accidental wraparound. |
| Enter | With a selected item, accept it. Shift+Enter on a selected node inserts its reference instead; otherwise Shift+Enter inserts a newline. With no list, send non-empty input as chat, including slash-prefixed text; never resolve or execute a command by parsing the submitted text. `/find` text is never sent as chat. | Keyboard users run the top match directly; chat stays the default once the list is closed. |
| Esc | Close the list and clear selection, leaving the draft intact; do not submit or move focus. With no list shown, Escape is left to the host: a dialog opened from the box closes on it although focus stayed in the box, before the next command opens. | Let users dismiss assistance without losing their message, then the dialog. |
| Composition | During IME composition, do not accept, submit or intercept composition keys; query after composition ends. | Keep text entry safe across input methods. |
| Edit | Any edit clears the active item immediately, including while awaiting results. | A selection must correspond to the visible, current query. |

Accepting a node (from `@` or `/find`) puts it on the canvas through the search
bar's add path (`utils/showNodeOnCanvas.js`) and removes the `@` reference or
`/find` draft it was found with. Inserting a node (Shift+Enter, Tab for `@`, or
a tap for `@`, as touch has no modifier) replaces the `@` trigger and its query,
or the whole `/find` draft, with a structured node reference. Accepting a
template inserts a structured template reference, and accepting a node type
inserts its displayed label in the same place. All close the list and keep the
draft focused without sending chat or creating graph data beyond the canvas add. Accepting a command
closes the list and invokes its handler only if the input is still in slash mode
and the command is still available. The handler opens its existing action flow;
destructive operations retain their existing confirmation. Clear a command draft
only after successful handoff; preserve it and announce failure otherwise.

A plain message can therefore neither display nor select nor execute a command.
Enter runs a command only in slash mode, where its label is visible and
highlighted before acceptance; Tab never runs one.

## Accessibility, touch and placement

| Choice | Rule | Reason |
|---|---|---|
| Combobox | Use an editable, labelled `role="combobox"` input with `aria-autocomplete="list"`, `aria-haspopup="listbox"`, `aria-expanded` and `aria-controls` pointing to the mounted popup. | Expose the relationship and open state to assistive technology. |
| Selection | Popup has `role="listbox"`; items have stable IDs, `role="option"` and `aria-selected`. Keep DOM focus in the input and set `aria-activedescendant` only for the explicitly active, mounted option; remove it on close or edit. | Screen readers can track arrow navigation without moving the typing focus. |
| Announcements | Use a separate polite status region for result counts, loading, empty results and failures. Include translated result-kind labels in option names; never announce the whole list on every edit. | Make mixed results and asynchronous feedback understandable without excessive speech. |
| Touch | Rows have at least 44 by 44 CSS-pixel targets; tapping accepts that row with the same semantics as Enter, except an `@` node, which a tap inserts as a reference. Handle the tap before blur dismisses the popup. Scrolling never accepts; tapping outside dismisses and preserves the draft. | Make deliberate selection possible without hover or a hardware keyboard. |
| Layout | Anchor the popup above the box, with bounded height and independent scrolling. On desktop it remains below the chat history; reserve space for the composer. On mobile use the visual viewport and safe-area inset to keep the composer above the keyboard and history clear of it. | Suggestions and the single typing surface remain reachable in small viewports. |

A visible send control follows Enter's rules, including the selected-item case,
so touch and keyboard have the same result. Closing the list does not hide the
mobile composer. Accessible labels and help explain the Tab and Enter behaviour.

## Localization and preference

**Choice:** Registry entries carry translation keys for labels and descriptions,
plus stable, language-independent IDs and optional aliases. Match localized
labels and aliases; display localized labels, never raw IDs. Add keys in both
English and Swedish and use the existing fallback rules in [I18N.md](I18N.md).
Language changes recompute the list without changing command identity. This
design does not change the current English-only language-switching lock.
**Reason:** Labels can change language without breaking dispatch or preferences.

**Choice:** Store `hideClassicSurfaces` with the signed-in user's remembered
preferences, never as a shared device-wide flag. Missing values mean false;
failed persistence leaves the previous saved value and reports an error. Changing
users reloads that user's value; anonymous sessions default off without inheriting
another user's value. Turning it off restores the classic surfaces immediately.
**Reason:** An opt-in layout must be reversible and must not affect another user.

The command box is the single chat composer regardless of this preference. The
preference controls only the settled classic surfaces listed above and has no
effect on kiosk views. It grants no permissions and changes no action semantics.

## Command registry sketch

Illustrative TypeScript contract, not implementation:

```ts
type CommandContext = {
  userId: string;
  graphId: string;
  view: 'interactive' | 'kiosk';
  locale: string;
};

type Command = {
  id: string; // Stable identity, independent of the translated label.
  labelKey: string;
  descriptionKey: string;
  aliasKeys?: readonly string[];
  isAvailable(context: CommandContext): boolean;
  execute(context: CommandContext): Promise<void>; // Opens existing action flow.
};

interface CommandRegistry {
  register(command: Command): () => void; // Reject duplicate IDs; return cleanup.
  list(context: CommandContext): readonly Command[];
  get(id: string): Command | undefined;
}
```

**Choice:** The interactive view registers commands; the suggestion controller
filters `list` by availability and translated query before ranking. Acceptance
rechecks slash mode, current context and availability before calling `execute`.
Kiosk never mounts this controller or registers these commands. Existing action
handlers and backend authorization remain authoritative.
**Reason:** Discovery and dispatch share one definition without making UI
visibility an authorization boundary.

## Review and consequences

The composer will need keyboard, screen-reader, touch and mobile-keyboard
verification, including ordinary text that resembles commands, IME entry, stale
suggestions and per-user preference isolation. The registry and providers alone
enable no user-visible feature, alter no saved data and need no rollout or
migration. The main implementation risks are interception of native editing keys
and keeping the composer visible as mobile viewports resize; the explicit
acceptance rules and viewport checks above bound those risks.
