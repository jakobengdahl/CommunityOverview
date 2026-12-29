/**
 * Pure helpers for reviewing, merging and discarding a staged session's
 * changes (docs/SESSION_OVERLAY_CONTRACT.md §10–§12). The diff items are the
 * ones GET /api/sessions/{id}/staged answers; nothing here talks to the
 * server, so the rules the review dialog follows can be tested on their own.
 */

export const STATUS_CLEAN = 'clean';

/** A stable key for one layer entry. */
export function entryKey(kind, entityId) {
  return `${kind}:${entityId}`;
}

export function itemKey(item) {
  return entryKey(item.kind, item.entity_id);
}

function keyOfRef(ref) {
  return entryKey(ref.kind, ref.entity_id);
}

/**
 * How a merge or discard request names an entry: with the version the diff
 * gave it, so the server refuses (merge_raced) an entry restaged since it was
 * reviewed (§11.4, §12).
 */
export function entryRef(item) {
  const ref = { kind: item.kind, entity_id: item.entity_id };
  if (typeof item.version === 'string' && item.version) ref.version = item.version;
  return ref;
}

/**
 * How each staged entity shows on the canvas, from the diff: `created`,
 * `updated`, `orphaned` (an update of an entity the graph no longer holds,
 * §8.1) or `deleted` (a tombstone).
 * @param {Array} items
 * @returns {{nodes: Object<string, string>, edges: Object<string, string>}}
 */
export function stagedStatesFromDiff(items) {
  const out = { nodes: {}, edges: {} };
  for (const item of items || []) {
    let state;
    if (item.action === 'create') state = 'created';
    else if (item.action === 'delete') state = 'deleted';
    else state = item.status === 'orphaned' ? 'orphaned' : 'updated';
    out[item.kind === 'edge' ? 'edges' : 'nodes'][item.entity_id] = state;
  }
  return out;
}

/**
 * `selected` grown by every entry it depends on, transitively (§11.4), so a
 * selection the user ticks is always one the server accepts.
 * @param {Array} items
 * @param {Iterable<string>} selected - entry keys
 * @returns {Set<string>}
 */
export function dependencyClosure(items, selected) {
  const byKey = new Map((items || []).map((item) => [itemKey(item), item]));
  const out = new Set();
  const stack = [...selected];
  while (stack.length) {
    const key = stack.pop();
    if (out.has(key)) continue;
    out.add(key);
    for (const dep of byKey.get(key)?.depends_on || []) stack.push(keyOfRef(dep));
  }
  return out;
}

/**
 * The entries that depend on `key`, transitively: unticking `key` must untick
 * them too, or the selection stops being closed.
 * @param {Array} items
 * @param {string} key
 * @returns {Set<string>}
 */
export function dependants(items, key) {
  const out = new Set();
  let grew = true;
  while (grew) {
    grew = false;
    for (const item of items || []) {
      const k = itemKey(item);
      if (out.has(k)) continue;
      if ((item.depends_on || []).some((d) => keyOfRef(d) === key || out.has(keyOfRef(d)))) {
        out.add(k);
        grew = true;
      }
    }
  }
  return out;
}

/** Field names of an item whose values conflict with the main graph. */
export function conflictingFields(item) {
  return Object.entries(item?.fields || {})
    .filter(([, diff]) => diff && diff.conflict)
    .map(([name]) => name);
}

/**
 * Whether a dangling edge is the dependant of a node create the user drops
 * with keep_main: only then may it be kept, attached to the graph's node that
 * holds the id (§11.2).
 */
export function heldByDroppedCreate(item, items, resolutions) {
  const creates = new Set(
    (items || [])
      .filter((i) => i.kind === 'node' && i.action === 'create')
      .map(itemKey)
      .filter((key) => resolutions?.[key]?.choice === 'keep_main')
  );
  return (item?.depends_on || []).some((dep) => creates.has(keyOfRef(dep)));
}

/**
 * The resolutions §11.2 allows for an item, in the order the dialog offers
 * them. A clean item needs none. A dangling one can only be dropped, unless
 * it depends on a create dropped with keep_main (`heldByDropped`).
 * @param {Object} item
 * @param {boolean} [heldByDropped]
 * @returns {string[]}
 */
export function allowedChoices(item, heldByDropped = false) {
  if (!item || item.status === STATUS_CLEAN) return [];
  if (item.status === 'dangling')
    return heldByDropped ? ['take_session', 'keep_main'] : ['keep_main'];
  const choices = ['take_session', 'keep_main'];
  const nodeNotDelete = item.kind === 'node' && item.action !== 'delete';
  if (nodeNotDelete && ['conflict', 'orphaned', 'id_taken'].includes(item.status)) {
    choices.push('as_new');
  }
  if (item.status === 'conflict' && item.action === 'update') choices.push('manual');
  return choices;
}

/**
 * Whether a resolution covers an item: a non-clean item needs one of its
 * allowed choices, and `manual` a final value for every conflicting field.
 */
export function isResolved(item, resolution, heldByDropped = false) {
  if (!item || item.status === STATUS_CLEAN) return true;
  const choice = resolution?.choice;
  if (!allowedChoices(item, heldByDropped).includes(choice)) return false;
  if (choice !== 'manual') return true;
  const values = resolution.values || {};
  return conflictingFields(item).every((field) => Object.hasOwn(values, field));
}

/**
 * The selected items that still need a resolution before a merge can go.
 * @param {Array} items
 * @param {Set<string>} selected
 * @param {Object<string, Object>} resolutions - by entry key
 * @returns {string[]} entry keys
 */
export function unresolvedKeys(items, selected, resolutions) {
  return (items || [])
    .filter((item) => selected.has(itemKey(item)))
    .filter(
      (item) =>
        !isResolved(item, resolutions[itemKey(item)], heldByDroppedCreate(item, items, resolutions))
    )
    .map(itemKey);
}

/**
 * The merge request body, without its merge id. The selection is always the
 * explicit list of entries the user reviewed, never `all`: an entry staged
 * after the review was read must not ride along unseen.
 * @param {Array} items
 * @param {Set<string>} selected
 * @param {Object<string, Object>} resolutions
 */
export function buildMergeRequest(items, selected, resolutions) {
  const chosen = (items || []).filter((item) => selected.has(itemKey(item)));
  const entries = chosen.map(entryRef);
  const resolved = [];
  for (const item of chosen) {
    const resolution = resolutions[itemKey(item)];
    if (!resolution?.choice || item.status === STATUS_CLEAN) continue;
    const out = { kind: item.kind, entity_id: item.entity_id, choice: resolution.choice };
    if (resolution.choice === 'manual') {
      const fields = conflictingFields(item);
      out.values = Object.fromEntries(fields.map((f) => [f, resolution.values?.[f]]));
    }
    resolved.push(out);
  }
  const request = { entries };
  if (resolved.length) request.resolutions = resolved;
  return request;
}

/**
 * What a user has seen of an entry: everything the review shows that decides
 * what merging it does. Two reads with the same fingerprint show the same.
 */
export function itemFingerprint(item) {
  return JSON.stringify([
    item.action,
    item.status,
    item.fields,
    item.depends_on,
    item.unstaged_edges || null,
    item.session_seq,
    item.version ?? null,
    item.function_origin ?? null,
  ]);
}

/**
 * The entries whose fresh read no longer matches the fingerprint taken when
 * the user ticked them: restaged, merged or discarded meanwhile, or judged
 * differently against the main graph. A merge or discard is sent only when
 * this is empty; the request then names each entry's version, so the server
 * refuses a restage after this read (§11.4).
 * @param {Map<string, string>} prints - entry key -> fingerprint when ticked
 * @param {Array} fresh
 * @returns {string[]} entry keys
 */
export function reviewDrift(prints, fresh) {
  const freshByKey = new Map((fresh || []).map((item) => [itemKey(item), item]));
  const drift = [];
  for (const [key, print] of prints) {
    const now = freshByKey.get(key);
    if (!now || itemFingerprint(now) !== print) drift.push(key);
  }
  return drift;
}

/**
 * `items` with the statuses a merge_blocked answer gave: some (a dangling
 * dependant of a dropped create) exist only within that merge, so the plain
 * diff shows them clean and would offer no resolution.
 * @param {Array} items
 * @param {Map<string, string>} statuses - entry key -> status
 */
export function withStatuses(items, statuses) {
  if (!statuses?.size) return items;
  return (items || []).map((item) => {
    const status = statuses.get(itemKey(item));
    return status ? { ...item, status } : item;
  });
}

/**
 * Whether a failed merge may have landed. Then a retry must reuse its merge id
 * so the server replays the first result instead of merging twice (I9); any
 * refusal the server answered with a code wrote nothing.
 * @param {Error} error
 */
export function mergeOutcomeUnknown(error) {
  if (!error || typeof error.status !== 'number') return true; // network failure
  return error.status >= 500;
}

/**
 * The attempt a merge request goes out as. A merge id is reused only to
 * retry the very same request whose outcome is unknown; any other request,
 * or one after a definite answer, takes a fresh id. Reusing an id for a
 * different request would make the server replay the first one's result.
 * @param {{mergeId: string, fingerprint: string, outcomeUnknown: boolean}|null} previous
 * @param {Object} request - the body without merge id
 * @param {() => string} newId
 */
export function nextMergeAttempt(previous, request, newId) {
  const fingerprint = JSON.stringify(request);
  if (previous && previous.outcomeUnknown && previous.fingerprint === fingerprint) {
    return previous;
  }
  return { mergeId: newId(), fingerprint, outcomeUnknown: false };
}

// The groups the review lists entries under, in the order shown.
export const REVIEW_GROUPS = [
  'new_cards',
  'new_connections',
  'changed_cards',
  'changed_connections',
  'removed',
];

/** The review group an entry is listed under. */
export function reviewGroup(item) {
  if (item.action === 'delete') return 'removed';
  const edge = item.kind === 'edge';
  if (item.action === 'create') return edge ? 'new_connections' : 'new_cards';
  return edge ? 'changed_connections' : 'changed_cards';
}

/**
 * `items` by review group, in REVIEW_GROUPS order, leaving out empty groups.
 * @returns {Array<[string, Array]>}
 */
export function groupItems(items) {
  const groups = new Map(REVIEW_GROUPS.map((group) => [group, []]));
  for (const item of items || []) groups.get(reviewGroup(item)).push(item);
  return [...groups].filter(([, members]) => members.length);
}

/**
 * What the review's one-line summary counts: entries per group, and those
 * still without a resolution that decides them (per `isResolved`, as a merge
 * judges them) — any status but clean, not only a conflict, so the count is
 * not worded as conflicts.
 * @param {Array} items
 * @param {Object<string, Object>} [resolutions] - by entry key
 */
export function reviewSummary(items, resolutions = {}) {
  const counts = Object.fromEntries(REVIEW_GROUPS.map((group) => [group, 0]));
  let undecided = 0;
  for (const item of items || []) {
    counts[reviewGroup(item)] += 1;
    const held = heldByDroppedCreate(item, items, resolutions);
    if (!isResolved(item, resolutions[itemKey(item)], held)) undecided += 1;
  }
  return { counts, undecided };
}

// A field's value as the entry stands: as staged, else as the graph or the
// base holds it (a delete, or an update that leaves the field alone).
function currentValue(item, field) {
  const diff = item?.fields?.[field];
  return diff ? (diff.staged ?? diff.main ?? diff.base) : undefined;
}

/**
 * Who staged an entry: the display name the server recorded from the signed-in
 * identity, else the actor id, else null.
 */
export function stagedAuthor(item) {
  return item?.staged_by_name || item?.staged_by || null;
}

/**
 * The name of node `id`: as the staged layer holds it, else as the graph
 * does, else a placeholder with its ID.
 * @param {string} id
 * @param {Array} items
 * @param {(kind: string, id: string) => Object|null} [graphEntity]
 */
export function nodeName(id, items, graphEntity) {
  const staged = (items || []).find((item) => item.kind === 'node' && item.entity_id === id);
  const name = currentValue(staged, 'name');
  if (typeof name === 'string' && name) return name;
  return graphEntity?.('node', id)?.name || `? (${id})`;
}

/**
 * How the readable review names an entry. A card: `{name, type}`. A
 * connection: `{source, relationship, target, id}` with the endpoints named
 * per `nodeName`; unknown endpoints retain their IDs when available. Each value is read from the diff first and from the graph's entity
 * for what the diff leaves out (an update holds only changed fields, a delete
 * often none).
 * @param {Object} item
 * @param {Array} items - the whole diff, to name endpoints staged in it
 * @param {(kind: string, id: string) => Object|null} [graphEntity]
 */
export function describeEntry(item, items, graphEntity) {
  const graph = graphEntity?.(item.kind, item.entity_id) || {};
  const value = (field) => currentValue(item, field) ?? graph[field];
  if (item.kind !== 'edge') {
    const name = value('name');
    return {
      name: typeof name === 'string' && name ? name : `? (${item.entity_id})`,
      type: value('type') || null,
    };
  }
  const source = value('source');
  const target = value('target');
  return {
    source: source ? nodeName(source, items, graphEntity) : '?',
    relationship: value('label') || value('type') || null,
    target: target ? nodeName(target, items, graphEntity) : '?',
    id: !source || !target ? item.entity_id : null,
  };
}

/**
 * An entry as one line of text: a card's name, or a connection as
 * `Source — relationship → Target`, using placeholders for unknown endpoints.
 */
export function entryLabel(item, items, graphEntity) {
  const entry = describeEntry(item, items, graphEntity);
  if (item.kind !== 'edge') return entry.name;
  const relationship = entry.relationship ? ` — ${entry.relationship}` : '';
  const id = entry.id ? ` (${entry.id})` : '';
  return `${entry.source}${relationship} → ${entry.target}${id}`;
}

/**
 * Parse what the user typed as a manual value: text for a field whose
 * staged value is text, JSON otherwise.
 * @returns {{ok: boolean, value?: any}}
 */
export function parseManualValue(text, stagedValue) {
  if (typeof stagedValue === 'string' || stagedValue === undefined) {
    return { ok: true, value: text };
  }
  try {
    return { ok: true, value: JSON.parse(text) };
  } catch {
    return { ok: false };
  }
}

// Refusals the staged-session routes answer with a code the UI can name in
// the user's language; any other keeps the server's (English) message.
export const KNOWN_REFUSALS = [
  'invalid_merge_request',
  'merge_id_taken',
  'session_not_staged',
  'session_not_found',
  'session_not_supported',
  'session_mismatch',
  'staged_unsupported',
  'layer_full',
  'layer_not_empty',
];

/**
 * The text to show for a failed staged-session request.
 * @param {(key: string, params?: Object) => string} t
 * @param {Error & {code?: string}} error
 * @param {string} fallbackKey - shown when the error carries no message
 */
export function refusalText(t, error, fallbackKey) {
  if (KNOWN_REFUSALS.includes(error?.code)) return t(`staged.refusal.${error.code}`);
  // Only a coded refusal carries a server sentence worth showing; a network
  // failure or a bare status says nothing the fallback does not.
  return (error?.code && error.message) || t(fallbackKey);
}

/** Render a field value for display. */
export function formatValue(value) {
  if (value === null || value === undefined) return '';
  return typeof value === 'string' ? value : JSON.stringify(value);
}
