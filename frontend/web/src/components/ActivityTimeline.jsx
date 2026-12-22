import './ActivityTimeline.css';

/**
 * The one list behind session activity, graph history and node history: a
 * timeline of who did what, newest first. Each item supplies its own content;
 * an item with `onSelect` makes its headline a button that marks the node it
 * is about.
 *
 * Item: { key, marker: { initial?, color? }, headline, time: { iso, rel, abs },
 *         detail?, action?, onSelect?, selectLabel? }
 */
function ActivityTimeline({ items, className = '' }) {
  return (
    <ol className={`activity-timeline ${className}`.trim()}>
      {items.map((item) => (
        <li key={item.key} className="activity-timeline-row">
          <span
            className="activity-timeline-marker"
            style={item.marker?.color ? { backgroundColor: item.marker.color } : undefined}
            aria-hidden="true"
          >
            {item.marker?.initial || ''}
          </span>
          <div className="activity-timeline-body">
            {item.onSelect ? (
              <button
                type="button"
                className="activity-timeline-headline activity-timeline-target"
                onClick={item.onSelect}
                title={item.selectLabel}
              >
                {item.headline}
              </button>
            ) : (
              <div className="activity-timeline-headline">{item.headline}</div>
            )}
            <time className="activity-timeline-time" dateTime={item.time.iso} title={item.time.abs}>
              {item.time.rel}
            </time>
            {item.detail}
          </div>
          {item.action && <div className="activity-timeline-action">{item.action}</div>}
        </li>
      ))}
    </ol>
  );
}

export default ActivityTimeline;
