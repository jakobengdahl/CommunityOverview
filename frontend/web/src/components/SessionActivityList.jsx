import { ArrowCounterclockwise } from 'react-bootstrap-icons';
import { useI18n } from '../i18n';
import { relativeTime, absoluteTime } from '../utils/history';
import { describeActivity, isUndoableRecord } from '../utils/sessionActivity';
import ActivityTimeline from './ActivityTimeline';
import './SessionActivityList.css';

function actorFor(clientId, roster) {
  return (roster || []).find((m) => m.client_id === clientId);
}

// The one node a record is about, when there is exactly one; annotation and
// edge records name no node.
const SINGLE_NODE_OPS = new Set([
  'nodes_hidden',
  'nodes_shown',
  'nodes_dimmed',
  'nodes_undimmed',
  'layout_applied',
]);
function recordNodeId(record) {
  const affected = record.affected || {};
  if (record.op === 'node_moved') return affected.id || null;
  if (!SINGLE_NODE_OPS.has(record.op)) return null;
  const ids = affected.node_ids || affected.ids || [];
  return ids.length === 1 ? ids[0] : null;
}

/**
 * One session activity record as a timeline item: who (actor initial and
 * colour), what (human description), when, and — only on the single record
 * `findLatestUndoable` (see ActivityDrawer.jsx) picked out for the current
 * actor — the Undo action. Data fetching and undo invocation stay in
 * ActivityDrawer.jsx.
 */
function sessionActivityItem({
  record,
  isSelf,
  actor,
  isLatestUndoable,
  undoing,
  onUndo,
  nodesById,
  onSelectNode,
  t,
  language,
}) {
  const { key, params } = describeActivity(record, {
    nodeName: (id) => nodesById?.[id]?.name,
  });
  const description = t(key, {
    ...params,
    // Interpolate the annotation-type phrase itself through i18n so it is
    // localized too, not left as its raw i18n key inside the sentence.
    type: params.type ? t(params.type) : undefined,
  });
  const rel = relativeTime(record.occurred_at);
  // Prefer the roster's display name, but "You" is knowable from
  // `currentClientId` alone (isSelf) even before presence has echoed this
  // browser's own roster entry back — so self-attribution never regresses to
  // a raw client id just because the roster hasn't caught up yet. A
  // collaborator who has since left the roster still falls back to their raw
  // client id, which is the best identity left to show.
  const automatedLabel =
    record.actor === 'mcp-agent'
      ? t('history.via_mcp')
      : String(record.actor || '').startsWith('auto-add-agent:')
        ? t('history.via_auto_add')
        : null;
  const actorLabel =
    automatedLabel ||
    (isSelf
      ? actor
        ? `${actor.display_name} (${t('presence.you')})`
        : t('presence.you')
      : (actor?.display_name ?? record.actor));
  const nodeId = recordNodeId(record);
  const selectable = onSelectNode && nodeId && nodesById?.[nodeId];

  return {
    key: record.id,
    marker: {
      initial: automatedLabel ? '' : String(actor?.display_name || actorLabel || '').charAt(0),
      color: actor?.color,
    },
    headline: (
      <>
        <strong title={record.actor}>{actorLabel}</strong>
        <span className="session-activity-desc">{description}</span>
      </>
    ),
    time: {
      iso: record.occurred_at,
      rel: t(rel.key, { count: rel.count }),
      abs: absoluteTime(record.occurred_at, language),
    },
    detail: record.undone ? (
      <span className="session-activity-undone-badge">{t('history.session_undone_badge')}</span>
    ) : null,
    action:
      isLatestUndoable && !record.undone ? (
        <button
          type="button"
          className="session-activity-undo-button"
          onClick={onUndo}
          disabled={undoing}
          aria-label={t('history.session_undo_aria')}
        >
          <ArrowCounterclockwise size={13} />
          <span>{undoing ? t('history.session_undoing') : t('history.session_undo')}</span>
        </button>
      ) : null,
    onSelect: selectable ? () => onSelectNode(nodeId) : undefined,
    selectLabel: selectable ? t('history.mark_node') : undefined,
  };
}

/**
 * Session tab body: the per-session annotation/canvas activity log
 * (GET /sessions/{id}/activity, PR #423), newest first. Read-only aside from
 * the single Undo affordance on the current actor's own latest eligible
 * record — see `isUndoableRecord`/`findLatestUndoable` in
 * utils/sessionActivity.js, which this list's `latestUndoableId` prop is
 * computed from by the caller so both the toolbar button and this row agree
 * on which record undo actually targets.
 */
function SessionActivityList({
  records,
  currentClientId,
  roster,
  latestUndoableId,
  undoing,
  onUndo,
  nodesById,
  onSelectNode,
}) {
  const { t, language } = useI18n();

  if (!records || records.length === 0) {
    return <div className="session-activity-empty">{t('history.session_empty')}</div>;
  }

  const items = records.map((record) =>
    sessionActivityItem({
      record,
      actor: actorFor(record.actor, roster),
      isSelf: record.actor === currentClientId,
      isLatestUndoable: record.id === latestUndoableId && isUndoableRecord(record),
      undoing,
      onUndo,
      nodesById,
      onSelectNode,
      t,
      language,
    })
  );
  return <ActivityTimeline items={items} className="session-activity-list" />;
}

export default SessionActivityList;
