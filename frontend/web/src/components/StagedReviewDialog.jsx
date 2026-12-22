import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import * as api from '../services/api';
import { useI18n } from '../i18n';
import ConfirmDialog from './ConfirmDialog';
import {
  allowedChoices,
  heldByDroppedCreate,
  withStatuses,
  buildMergeRequest,
  conflictingFields,
  dependants,
  dependencyClosure,
  describeEntry,
  entryKey,
  entryLabel,
  entryRef,
  formatValue,
  groupItems,
  nodeName,
  itemKey,
  mergeOutcomeUnknown,
  nextMergeAttempt,
  parseManualValue,
  itemFingerprint,
  refusalText,
  reviewDrift,
  reviewSummary,
  unresolvedKeys,
} from '../utils/stagedReview';
import './StagedReviewDialog.css';

function newMergeId() {
  return crypto.randomUUID();
}

// Fields whose name the readable view shows in the UI language; any other
// shows as the diff names it.
const NAMED_FIELDS = ['name', 'type', 'description', 'tags', 'label', 'source', 'target'];
// Longer values are clipped until expanded.
const CLIP_LENGTH = 160;

function ClippedValue({ value }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const text = formatValue(value);
  if (text.length <= CLIP_LENGTH) return <span>{text}</span>;
  return (
    <span>
      {open ? text : `${text.slice(0, CLIP_LENGTH)}…`}{' '}
      <button type="button" className="staged-review-more" onClick={() => setOpen(!open)}>
        {t(open ? 'staged.show_less' : 'staged.show_more')}
      </button>
    </span>
  );
}

/**
 * Review, merge and discard a staged session's changes
 * (docs/SESSION_OVERLAY_CONTRACT.md §10–§12, §17).
 *
 * `items` is the diff as the server last answered it for this session; it
 * follows live changes. A tick remembers the entry as it was on screen; one
 * that changes afterwards drops out. A merge or discard always names the
 * ticked entries — never `all` — and is sent only after a fresh read shows
 * each of them as it was ticked. Each entry goes with the version it was
 * reviewed at, so the server refuses (merge_raced) one restaged after that
 * read too (contract §11.4).
 *
 * Entries are listed by group (new cards, new connections, changes,
 * removals) and named by what they are, not by id; `graphEntity(kind, id)`
 * gives the graph's node or edge for what the diff leaves out. The raw
 * per-field table is behind "Show technical details".
 */
function StagedReviewDialog({
  sessionId,
  items,
  diffError,
  onRefresh,
  onMerged,
  onDiscarded,
  onClose,
  graphEntity,
  typeLabel = (type) => type,
}) {
  const { t } = useI18n();
  const [technical, setTechnical] = useState(false);
  const [discardMenu, setDiscardMenu] = useState(false);
  // Ticked entries, each with the fingerprint of the entry as it was on
  // screen when ticked: what the user reviewed is that, not whatever the
  // live diff later turns it into.
  const [selected, setSelected] = useState(() => new Map());
  const [resolutions, setResolutions] = useState({});
  const [manualText, setManualText] = useState({});
  const [collapsed, setCollapsed] = useState(() => new Set());
  const [blockedKeys, setBlockedKeys] = useState(() => new Set());
  // Statuses the last merge_blocked answer gave, which can differ from the
  // plain diff's (a status that exists only within that merge).
  const [blockedStatus, setBlockedStatus] = useState(() => new Map());
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);
  const [confirmDiscard, setConfirmDiscard] = useState(null);
  const attemptRef = useRef(null);
  const sessionRef = useRef(sessionId);
  const dialogRef = useRef(null);

  useEffect(() => {
    dialogRef.current?.focus();
  }, []);

  // The dialog belongs to one session; a switch closes it rather than
  // carrying a selection over.
  useEffect(() => {
    if (sessionRef.current !== sessionId) onClose();
  }, [sessionId, onClose]);

  const byKey = useMemo(() => new Map(items.map((item) => [itemKey(item), item])), [items]);
  // What resolutions are judged against; fingerprints stay on `items`.
  const judged = useMemo(() => withStatuses(items, blockedStatus), [items, blockedStatus]);
  const runs = useMemo(() => {
    const groups = new Map();
    for (const item of items) {
      const origin = item.function_origin;
      if (!origin) continue;
      const key = JSON.stringify([origin.function_id, origin.function_version, origin.run_id]);
      if (!groups.has(key)) groups.set(key, { origin, keys: [] });
      groups.get(key).keys.push(itemKey(item));
    }
    return [...groups.entries()];
  }, [items]);

  // A tick holds only while the entry is still what was ticked: one merged,
  // discarded or restaged since (by anyone) drops out, and must be looked at
  // and ticked again.
  const liveSelected = useMemo(
    () =>
      new Set(
        [...selected]
          .filter(([key, print]) => byKey.has(key) && itemFingerprint(byKey.get(key)) === print)
          .map(([key]) => key)
      ),
    [selected, byKey]
  );
  const staleTicks = selected.size - liveSelected.size;
  // Likewise a resolution: it decides the entry as it was when chosen, and an
  // entry changed since (a new conflict, say) is decided again.
  const liveResolutions = useMemo(
    () =>
      Object.fromEntries(
        Object.entries(resolutions).filter(
          ([key, resolution]) =>
            byKey.has(key) && itemFingerprint(byKey.get(key)) === resolution.print
        )
      ),
    [resolutions, byKey]
  );
  // A tick that went stale can leave a ticked entry without one it depends
  // on; such a selection is not merged until the dependency is ticked again.
  const selectionOpen = useMemo(
    () => [...dependencyClosure(items, liveSelected)].some((k) => !liveSelected.has(k)),
    [items, liveSelected]
  );

  const labelOf = useCallback((item) => entryLabel(item, items, graphEntity), [items, graphEntity]);
  const labelOfRef = useCallback(
    (ref) => {
      const item = byKey.get(entryKey(ref.kind, ref.entity_id));
      return item ? labelOf(item) : '?';
    },
    [byKey, labelOf]
  );

  const ticked = (keys) =>
    new Map([...keys].filter((k) => byKey.has(k)).map((k) => [k, itemFingerprint(byKey.get(k))]));

  // A merge_blocked answer's statuses hold for that selection and those
  // resolutions only.
  // Ticks that went stale are kept (unticked) until the user ticks that
  // entry again or clears the selection, so they are never re-ticked on the
  // way to ticking something that depends on them.
  const changeSelection = (next) => {
    setBlockedStatus(new Map());
    for (const [key, print] of selected) {
      if (!liveSelected.has(key) && !next.has(key) && byKey.has(key)) next.set(key, print);
    }
    setSelected(next);
  };

  const toggle = (key) => {
    if (liveSelected.has(key)) {
      const drop = new Set([key, ...dependants(items, key)]);
      changeSelection(ticked([...liveSelected].filter((k) => !drop.has(k))));
      return;
    }
    const closure = dependencyClosure(items, [...liveSelected, key]);
    // An entry whose tick went stale (it changed after it was ticked) is not
    // ticked again on the way: the user looks at it and ticks it first.
    const stale = [...closure].filter((k) => k !== key && selected.has(k) && !liveSelected.has(k));
    if (stale.length) {
      setMessage({
        kind: 'warning',
        text: t('staged.recheck_first', {
          names: stale.map((k) => labelOf(byKey.get(k))).join(', '),
        }),
      });
      return;
    }
    changeSelection(ticked(closure));
  };

  const selectAll = () => changeSelection(ticked(items.map(itemKey)));
  const toggleRun = (keys) => {
    if (keys.every((key) => liveSelected.has(key))) {
      const drop = new Set(keys.flatMap((key) => [key, ...dependants(items, key)]));
      changeSelection(ticked([...liveSelected].filter((key) => !drop.has(key))));
      return;
    }
    const closure = dependencyClosure(items, [...liveSelected, ...keys]);
    const stale = [...closure].filter(
      (key) => !keys.includes(key) && selected.has(key) && !liveSelected.has(key)
    );
    if (stale.length) {
      setMessage({
        kind: 'warning',
        text: t('staged.recheck_first', {
          names: stale.map((k) => labelOf(byKey.get(k))).join(', '),
        }),
      });
      return;
    }
    changeSelection(ticked(closure));
  };
  const selectNone = () => {
    setBlockedStatus(new Map());
    setSelected(new Map());
  };

  const setChoice = (item, choice) => {
    const key = itemKey(item);
    // Resolving a blocked entry keeps that answer's statuses; changing any
    // other entry's resolution can change them, so they no longer hold.
    if (!blockedStatus.has(key)) setBlockedStatus(new Map());
    // The entry as the diff gives it, not with a merge_blocked status laid on.
    const print = itemFingerprint(byKey.get(key) || item);
    setResolutions((prev) => ({ ...prev, [key]: { choice, print } }));
    if (choice === 'manual') {
      // Seed each conflicting field not yet typed in, keeping what was typed.
      const seeded = {};
      for (const field of conflictingFields(item)) {
        seeded[field] = formatValue(item.fields[field]?.staged);
      }
      setManualText((prev) => ({ ...prev, [key]: { ...seeded, ...prev[key] } }));
    }
  };

  // Resolutions with every manual value parsed; null when one does not parse.
  const resolvedForRequest = () => {
    const out = {};
    for (const [key, resolution] of Object.entries(liveResolutions)) {
      if (resolution.choice !== 'manual') {
        out[key] = resolution;
        continue;
      }
      const item = byKey.get(key);
      if (!item) continue;
      const values = {};
      for (const field of conflictingFields(item)) {
        const text = manualText[key]?.[field];
        // A field that came to conflict after 'manual' was chosen has no value
        // the user saw or typed: leave it unresolved rather than send ''.
        if (text === undefined) continue;
        const parsed = parseManualValue(text, item.fields[field]?.staged);
        if (!parsed.ok) {
          setMessage({ kind: 'error', text: t('staged.manual_invalid', { field }) });
          return null;
        }
        values[field] = parsed.value;
      }
      out[key] = { choice: 'manual', values };
    }
    return out;
  };

  // Read the diff again and check every chosen entry is still exactly what
  // was on screen when it was ticked (`prints`: key -> fingerprint).
  const freshUnchanged = async (prints) => {
    const fresh = await onRefresh();
    if (!fresh) {
      setMessage({ kind: 'error', text: t('staged.refresh_failed') });
      return null;
    }
    const drift = reviewDrift(prints, fresh);
    if (drift.length) {
      // A merge whose outcome was unknown is settled now: it landed (its
      // entries are gone) or the entries changed. Either way its id must
      // not be replayed for whatever is merged next.
      attemptRef.current = null;
      setMessage({ kind: 'warning', text: t('staged.review_drift', { count: drift.length }) });
      return null;
    }
    return fresh;
  };

  const merge = async () => {
    const keys = liveSelected;
    if (!keys.size) return;
    const prints = new Map([...keys].map((k) => [k, selected.get(k)]));
    const resolved = resolvedForRequest();
    if (!resolved) return;
    const unresolved = unresolvedKeys(judged, keys, resolved);
    if (unresolved.length) {
      setBlockedKeys(new Set(unresolved));
      setMessage({
        kind: 'warning',
        text: t('staged.needs_decision', { count: unresolved.length }),
      });
      return;
    }
    setBusy(true);
    setMessage(null);
    try {
      const fresh = await freshUnchanged(prints);
      if (!fresh) return;
      const request = buildMergeRequest(withStatuses(fresh, blockedStatus), keys, resolved);
      const attempt = nextMergeAttempt(attemptRef.current, request, newMergeId);
      attemptRef.current = attempt;
      let result;
      try {
        result = await api.mergeStagedChanges(sessionId, { merge_id: attempt.mergeId, ...request });
      } catch (error) {
        if (mergeOutcomeUnknown(error)) {
          // It may have landed: the retry must replay this merge id.
          attempt.outcomeUnknown = true;
          setMessage({ kind: 'error', text: t('staged.merge_unknown') });
          return;
        }
        attemptRef.current = null;
        await handleMergeRefusal(error);
        return;
      }
      attemptRef.current = null;
      setSelected(new Map());
      setResolutions({});
      setManualText({});
      setBlockedKeys(new Set());
      setBlockedStatus(new Map());
      const count = (result?.merged || []).length;
      setMessage({
        kind: 'success',
        text: result?.replayed ? t('staged.merge_replayed') : t('staged.merged', { count }),
      });
      onMerged?.(result);
    } finally {
      setBusy(false);
    }
  };

  const handleMergeRefusal = async (error) => {
    const data = error.data || {};
    switch (error.code) {
      case 'merge_blocked': {
        const blocking = (data.items || []).map(itemKey);
        setBlockedKeys(new Set(blocking));
        setBlockedStatus(new Map((data.items || []).map((item) => [itemKey(item), item.status])));
        await onRefresh();
        setMessage({
          kind: 'warning',
          text: t('staged.merge_blocked', { count: blocking.length }),
        });
        return;
      }
      case 'merge_raced':
        // An entry was restaged since it was reviewed, or the graph moved:
        // read again. A changed entry loses its tick, so it is reviewed again
        // before any merge sends it.
        await onRefresh();
        setMessage({ kind: 'warning', text: t('staged.merge_raced') });
        return;
      case 'merge_incomplete': {
        // Name what is missing; the user ticks it after looking at it.
        const missing = data.missing || [];
        setBlockedKeys(new Set(missing.map((ref) => entryKey(ref.kind, ref.entity_id))));
        await onRefresh();
        setMessage({
          kind: 'warning',
          text: t('staged.merge_incomplete', {
            count: missing.length,
            names: missing.map(labelOfRef).join(', '),
          }),
        });
        return;
      }
      default:
        setMessage({ kind: 'error', text: refusalText(t, error, 'staged.merge_failed') });
    }
  };

  // The entries asked to be discarded are fixed, with their fingerprints, when
  // the user asks; the confirm does not pick up anything changed since.
  const requestDiscard = () => {
    if (liveSelected.size) {
      setConfirmDiscard(new Map([...liveSelected].map((k) => [k, selected.get(k)])));
    }
  };

  const discard = async () => {
    const prints = confirmDiscard;
    setConfirmDiscard(null);
    if (!prints?.size) return;
    setBusy(true);
    setMessage(null);
    let entries = [];
    const discarded = (result) => {
      setSelected(new Map());
      setMessage({
        kind: 'success',
        text: t('staged.discarded', { count: (result?.removed_entries || []).length }),
      });
      onDiscarded?.(result);
    };
    try {
      const fresh = await freshUnchanged(prints);
      if (!fresh) return;
      entries = fresh.filter((item) => prints.has(itemKey(item))).map(entryRef);
      discarded(await api.discardStagedChanges(sessionId, entries));
    } catch (error) {
      if (entries.length && mergeOutcomeUnknown(error)) {
        // The answer was lost, not necessarily the discard: the diff says
        // whether its entries are still staged. A discard removes all of them
        // or none, but so may someone else's merge, so all gone is reported
        // as no longer staged, not as discarded.
        const after = await onRefresh();
        const left = new Set((after || []).map(itemKey));
        const gone = entries.filter((ref) => !left.has(entryKey(ref.kind, ref.entity_id)));
        if (after && gone.length === entries.length) {
          setSelected(new Map());
          setMessage({ kind: 'success', text: t('staged.discard_gone', { count: gone.length }) });
          onDiscarded?.({ removed_entries: gone.map((ref) => [ref.kind, ref.entity_id]) });
          return;
        }
        setMessage({
          kind: 'error',
          text: t(after && !gone.length ? 'staged.discard_failed' : 'staged.discard_unknown'),
        });
        return;
      }
      if (error?.code === 'merge_raced') {
        // Restaged since it was reviewed: read again, and the changed entries
        // lose their ticks until looked at again.
        await onRefresh();
        setMessage({ kind: 'warning', text: t('staged.discard_raced') });
        return;
      }
      setMessage({ kind: 'error', text: refusalText(t, error, 'staged.discard_failed') });
    } finally {
      setBusy(false);
    }
  };

  const toggleExpanded = (key) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  const renderFields = (item) => {
    const fields = Object.entries(item.fields || {});
    if (!fields.length) return null;
    return (
      <table className="staged-review-fields">
        <thead>
          <tr>
            <th>{t('staged.field')}</th>
            <th>{t('staged.value_base')}</th>
            <th>{t('staged.value_staged')}</th>
            <th>{t('staged.value_main')}</th>
          </tr>
        </thead>
        <tbody>
          {fields.map(([name, diff]) => (
            <tr key={name} className={diff?.conflict ? 'is-conflict' : ''}>
              <th scope="row">
                {name}
                {diff?.conflict && (
                  <span className="staged-review-conflict-mark">{t('staged.conflict_mark')}</span>
                )}
              </th>
              {['base', 'staged', 'main'].map((version) => (
                <td key={version}>
                  {formatValue(
                    item.kind === 'edge' && ['source', 'target'].includes(name) &&
                    typeof diff?.[version] === 'string' && diff[version]
                      ? nodeName(diff?.[version], items, graphEntity)
                      : diff?.[version]
                  )}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    );
  };

  const renderResolution = (item) => {
    const choices = allowedChoices(item, heldByDroppedCreate(item, judged, liveResolutions));
    if (!choices.length) return null;
    const key = itemKey(item);
    const current = liveResolutions[key]?.choice || '';
    return (
      <div className="staged-review-resolution">
        <label>
          {t('staged.resolution')}
          <select
            value={current}
            onChange={(e) => setChoice(item, e.target.value)}
            data-testid={`resolution-${key}`}
          >
            <option value="" disabled>
              {t('staged.choose')}
            </option>
            {choices.map((choice) => (
              <option key={choice} value={choice}>
                {t(`staged.choice.${choice}`)}
              </option>
            ))}
          </select>
        </label>
        {current === 'manual' &&
          conflictingFields(item).map((field) => (
            <label key={field} className="staged-review-manual">
              {field}
              <input
                type="text"
                value={manualText[key]?.[field] ?? ''}
                onChange={(e) =>
                  setManualText((prev) => ({
                    ...prev,
                    [key]: { ...prev[key], [field]: e.target.value },
                  }))
                }
                data-testid={`manual-${key}-${field}`}
              />
            </label>
          ))}
      </div>
    );
  };

  // Per changed field, what it was and what it becomes; a conflicting field
  // also shows what the graph holds now. A connection's endpoints show as
  // node names and a card's type by its label, as in the entry's title.
  const renderChanges = (item) => {
    const fields = Object.entries(item.fields || {});
    if (!fields.length) return null;
    const shown = (name, value) => {
      if (typeof value !== 'string' || !value) return value;
      if (item.kind === 'edge' && (name === 'source' || name === 'target')) {
        return nodeName(value, items, graphEntity);
      }
      if (item.kind !== 'edge' && name === 'type') return typeLabel(value);
      return value;
    };
    return (
      <dl className="staged-review-changes">
        {fields.map(([name, diff]) => (
          <div key={name} className={diff?.conflict ? 'is-conflict' : ''}>
            <dt>
              {NAMED_FIELDS.includes(name) ? t(`staged.field_name.${name}`) : name}
              {diff?.conflict && (
                <span className="staged-review-conflict-mark">{t('staged.conflict_mark')}</span>
              )}
            </dt>
            <dd>
              <span className="staged-review-change-label">{t('staged.change_before')}</span>
              <ClippedValue value={shown(name, diff?.base)} />
            </dd>
            <dd>
              <span className="staged-review-change-label">{t('staged.change_after')}</span>
              <ClippedValue value={shown(name, diff?.staged)} />
            </dd>
            {diff?.conflict && (
              <dd>
                <span className="staged-review-change-label">{t('staged.value_main')}</span>
                <ClippedValue value={shown(name, diff?.main)} />
              </dd>
            )}
          </div>
        ))}
      </dl>
    );
  };

  // The diff as the server gives it: every field's three values, and ids.
  const renderTechnical = (item) => (
    <>
      {renderFields(item)}
      {item.depends_on?.length > 0 && (
        <p className="staged-review-deps">
          {t('staged.depends_on')} {item.depends_on.map(labelOfRef).join(', ')}
        </p>
      )}
      {item.unstaged_edges?.length > 0 && (
        <p className="staged-review-deps">
          {t('staged.unstaged_edges', { count: item.unstaged_edges.length })}{' '}
          {item.unstaged_edges
            .map((id) => {
              const edge = graphEntity?.('edge', id);
              return edge ? entryLabel({ kind: 'edge', entity_id: id }, items, graphEntity) : id;
            })
            .join(', ')}
        </p>
      )}
    </>
  );

  const renderTitle = (item) => {
    const entry = describeEntry(item, items, graphEntity);
    if (item.kind === 'edge') {
      return (
        <>
          {entry.source}
          {entry.relationship && (
            <span className="staged-review-relationship"> — {entry.relationship}</span>
          )}
          {` → ${entry.target}`}
          {entry.id && ` (${entry.id})`}
        </>
      );
    }
    return (
      <>
        {entry.name}
        {entry.type && <span className="staged-review-type">{typeLabel(entry.type)}</span>}
      </>
    );
  };

  const renderItem = (item) => {
    const key = itemKey(item);
    // Open unless the user folded it: a change is reviewed by its values.
    const isOpen = !collapsed.has(key);
    return (
      <li
        key={key}
        className={`staged-review-item status-${item.status}${blockedKeys.has(key) ? ' is-blocked' : ''}`}
        data-testid={`staged-item-${key}`}
      >
        <div className="staged-review-item-head">
          <input
            type="checkbox"
            checked={liveSelected.has(key)}
            onChange={() => toggle(key)}
            aria-label={t('staged.select_entry', { name: labelOf(item) })}
            disabled={busy}
          />
          <button
            type="button"
            className="staged-review-item-name"
            onClick={() => toggleExpanded(key)}
          >
            {renderTitle(item)}
          </button>
          {item.function_origin && (
            <span className="staged-review-badge">
              {t('staged.function_origin')}: {item.function_origin.function_id} ·{' '}
              {item.function_origin.function_version} · {item.function_origin.run_id}
            </span>
          )}
          {technical && (
            <>
              <span className="staged-review-badge">{t(`staged.kind.${item.kind}`)}</span>
              <span className={`staged-review-badge action-${item.action}`}>
                {t(`staged.action.${item.action}`)}
              </span>
            </>
          )}
          <span className={`staged-review-badge status-badge-${item.status}`}>
            {t(`staged.status.${item.status}`)}
          </span>
        </div>
        {isOpen && (
          <div className="staged-review-item-body">
            {(technical || item.status !== 'clean') && (
              <p className="staged-review-status-hint">{t(`staged.status_hint.${item.status}`)}</p>
            )}
            {technical ? renderTechnical(item) : item.action === 'update' && renderChanges(item)}

            {(item.staged_by || item.staged_at) && (
              <p className="staged-review-meta">
                {t('staged.staged_by', { by: item.staged_by || '?', at: item.staged_at || '' })}
              </p>
            )}

            {renderResolution(item)}
          </div>
        )}
      </li>
    );
  };

  // Judged as a merge would judge it; a manual value counts once typed.
  const summary = reviewSummary(
    judged,
    Object.fromEntries(
      Object.entries(liveResolutions).map(([key, resolution]) => [
        key,
        resolution.choice === 'manual' ? { ...resolution, values: manualText[key] } : resolution,
      ])
    )
  );
  const plural = (count) => (count === 1 ? 'one' : 'other');
  const summaryText = t('staged.summary.line', {
    changes: Object.entries(summary.counts)
      .filter(([, count]) => count)
      .map(([group, count]) => t(`staged.summary.${group}_${plural(count)}`, { count }))
      .join(', '),
    decisions: summary.undecided
      ? t(`staged.summary.decisions_${plural(summary.undecided)}`, { count: summary.undecided })
      : t('staged.summary.decisions_none'),
  });

  return (
    <>
      <div className="staged-review-overlay" onClick={busy ? undefined : onClose}>
        <div
          ref={dialogRef}
          className="staged-review-dialog"
          role="dialog"
          aria-modal="false"
          aria-labelledby="staged-review-title"
          onClick={(e) => e.stopPropagation()}
          onKeyDown={(e) => {
            if (e.key === 'Escape' && !busy && !confirmDiscard) onClose();
          }}
          tabIndex={-1}
          data-testid="staged-review-dialog"
        >
          <div className="staged-review-header">
            <h3 id="staged-review-title">{t('staged.review_title')}</h3>
            <span className="staged-review-count">
              {t('staged.pending_count', { count: items.length })}
            </span>
            <button type="button" onClick={() => onRefresh()} disabled={busy}>
              {t('staged.refresh')}
            </button>
          </div>
          <p className="staged-review-intro">{t('staged.review_intro')}</p>
          {diffError && (
            <p className="staged-review-message kind-error">{t('staged.diff_unavailable')}</p>
          )}
          {staleTicks > 0 && (
            <p className="staged-review-message kind-warning" role="status">
              {t('staged.ticks_dropped', { count: staleTicks })}
            </p>
          )}
          {message && (
            <p className={`staged-review-message kind-${message.kind}`} role="status">
              {message.text}
            </p>
          )}
          {items.length === 0 ? (
            <p className="staged-review-empty">{t('staged.nothing_pending')}</p>
          ) : (
            <>
              <p className="staged-review-summary" data-testid="staged-summary">
                {summaryText}
              </p>
              <div className="staged-review-select">
                <button type="button" onClick={selectAll} disabled={busy}>
                  {t('staged.select_all')}
                </button>
                <button type="button" onClick={selectNone} disabled={busy}>
                  {t('staged.select_none')}
                </button>
                <button
                  type="button"
                  className="staged-review-technical-toggle"
                  aria-pressed={technical}
                  onClick={() => setTechnical(!technical)}
                >
                  {t(technical ? 'staged.hide_technical' : 'staged.show_technical')}
                </button>
              </div>
              {runs.map(([key, { origin, keys }]) => (
                <label key={key} className="staged-review-select">
                  <input
                    type="checkbox"
                    checked={keys.every((entry) => liveSelected.has(entry))}
                    onChange={() => toggleRun(keys)}
                    disabled={busy}
                  />
                  {t('staged.select_run')}: {origin.function_id} · {origin.function_version} ·{' '}
                  {origin.run_id}
                </label>
              ))}
              <div className="staged-review-list">
                {[
                  ['conflicts', judged.filter((item) => item.status !== 'clean')],
                  ...groupItems(judged.filter((item) => item.status === 'clean')),
                ]
                  .filter(([, members]) => members.length)
                  .map(([group, members]) => (
                    <section key={group} className="staged-review-group">
                      <h4>
                        {group === 'conflicts' ? t('staged.conflicts') : t(`staged.group.${group}`)}{' '}
                        <span className="staged-review-group-count">{members.length}</span>
                      </h4>
                      <ul>{members.map(renderItem)}</ul>
                    </section>
                  ))}
              </div>
            </>
          )}
          <div className="staged-review-actions">
            <div className="staged-review-discard-menu">
              <button
                type="button"
                className="confirm-dialog-button cancel"
                aria-expanded={discardMenu}
                onClick={() => setDiscardMenu(!discardMenu)}
              >
                {t('staged.more_actions')}
              </button>
              {discardMenu && (
                <button
                  type="button"
                  className="confirm-dialog-button danger"
                  onClick={() => {
                    setDiscardMenu(false);
                    requestDiscard();
                  }}
                  disabled={busy || liveSelected.size === 0}
                >
                  {t('staged.discard_selected', { count: liveSelected.size })}
                </button>
              )}
            </div>
            <button
              type="button"
              className="confirm-dialog-button cancel"
              onClick={onClose}
              disabled={busy}
            >
              {t('staged.keep_here')}
            </button>
            <button
              type="button"
              className="confirm-dialog-button primary"
              onClick={() => merge()}
              disabled={busy || liveSelected.size === 0 || selectionOpen}
              data-testid="staged-merge"
            >
              {t('staged.merge_selected', { count: liveSelected.size })}
            </button>
          </div>
        </div>
      </div>
      {confirmDiscard && (
        <ConfirmDialog
          title={t('staged.discard_title')}
          message={t('staged.discard_message', { count: confirmDiscard.size })}
          confirmText={t('staged.discard_confirm')}
          cancelText={t('common.cancel')}
          confirmStyle="danger"
          onConfirm={discard}
          onCancel={() => setConfirmDiscard(null)}
        />
      )}
    </>
  );
}

export default StagedReviewDialog;
