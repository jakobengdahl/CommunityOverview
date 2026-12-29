import { useI18n } from '../i18n';
import {
  relativeTime,
  absoluteTime,
  entityName,
  computeDiff,
  formatValue,
  isUpdate,
  changeAuthors,
} from '../utils/history';
import ActivityTimeline from './ActivityTimeline';
import './HistoryList.css';

/** Map a dotted event type ("node.create") to its i18n key segment. */
function eventKey(eventType) {
  const KNOWN = new Set([
    'node.create',
    'node.update',
    'node.delete',
    'edge.create',
    'edge.update',
    'edge.delete',
  ]);
  return KNOWN.has(eventType) ? eventType.replace('.', '_') : 'unknown';
}

/**
 * Compact before→after diff for an update entry, derived from the patch
 * (or the before/after snapshots when no patch is present).
 */
function HistoryDiff({ entry, t }) {
  const changes = computeDiff(entry);
  if (changes.length === 0) return null;
  return (
    <div className="history-diff">
      {changes.map(({ field, before, after }) => (
        <div key={field} className="history-diff-row">
          <span className="history-diff-field">{field}</span>
          <span className="history-diff-before" title={t('history.before')}>
            {formatValue(before)}
          </span>
          <span className="history-diff-arrow" aria-hidden="true">
            →
          </span>
          <span className="history-diff-after" title={t('history.after')}>
            {formatValue(after)}
          </span>
        </div>
      ))}
    </div>
  );
}

/**
 * One history record as a timeline item: event type and entity, an AI badge,
 * relative time (absolute on hover), author, origin, and a diff for updates. A node
 * entry the caller can show gets a headline that marks that node.
 */
function historyItem(entry, { t, language, onSelectNode, canSelectNode }) {
  const eventLabel = t(`history.event.${eventKey(entry.event_type)}`);
  const rel = relativeTime(entry.occurred_at);
  const abs = absoluteTime(entry.occurred_at, language);
  const name = entityName(entry);
  const { author, addedBy } = changeAuthors(entry);
  const selectable =
    onSelectNode && entry.entity_kind === 'node' && canSelectNode?.(entry.entity_id);

  return {
    key: entry.event_id || `${entry.entity_id}-${entry.occurred_at}`,
    marker: { initial: entry.is_ai_action ? t('history.ai_badge').charAt(0) : '' },
    headline: (
      <>
        <span className={`history-event-type history-event-${entry.entity_kind}`}>
          {eventLabel}
        </span>{' '}
        {entry.entity_type && <span className="history-entity-type">{entry.entity_type}</span>}{' '}
        <strong className="history-entity-name" title={entry.entity_id}>
          {name}
        </strong>
        {entry.is_ai_action && (
          <span className="history-ai-badge" title={t('history.ai_badge_title')}>
            {t('history.ai_badge')}
          </span>
        )}
      </>
    ),
    time: { iso: entry.occurred_at, rel: t(rel.key, { count: rel.count }), abs },
    detail: (
      <>
        {isUpdate(entry) && <HistoryDiff entry={entry} t={t} />}
        {author && (
          <span className="history-entry-author">
            {t('history.author_label', { name: author })}
          </span>
        )}
        {addedBy && (
          <span className="history-entry-author">
            {t('history.added_by_label', { name: addedBy })}
          </span>
        )}
        {entry.event_origin && (
          <span className="history-entry-origin">
            {t('history.origin_label', { origin: entry.event_origin })}
          </span>
        )}
      </>
    ),
    onSelect: selectable ? () => onSelectNode(entry.entity_id) : undefined,
    selectLabel: selectable ? t('history.mark_node') : undefined,
  };
}

/**
 * Read-only list of graph history records, on the same timeline as session
 * activity. Presentational only — data fetching, pagination and error
 * handling live in the hosting view.
 */
function HistoryList({ entries, onSelectNode, canSelectNode }) {
  const { t, language } = useI18n();
  if (!entries || entries.length === 0) {
    return <div className="history-empty">{t('history.empty')}</div>;
  }
  const items = entries.map((entry) =>
    historyItem(entry, { t, language, onSelectNode, canSelectNode })
  );
  return <ActivityTimeline items={items} className="history-list" />;
}

export default HistoryList;
