import { useEffect, useRef, useState } from 'react';
import { useI18n } from '../i18n';
import './ConfirmDialog.css';
import './ExpandChooserDialog.css';

/**
 * Asks which neighbours an expand adds when there are more than `limit` new
 * ones: all of them, the first `limit`, or those linked by chosen relationship
 * types. `onChoose` gets a `pickNeighbours` choice (sessionScopedGraphEdits.js).
 */
function ExpandChooserDialog({ anchorName, total, limit, byType = [], onChoose, onCancel }) {
  const { t } = useI18n();
  const dialogRef = useRef(null);
  const [types, setTypes] = useState(() => new Set());

  useEffect(() => {
    dialogRef.current?.focus();
  }, []);

  const toggle = (type) =>
    setTypes((prev) => {
      const next = new Set(prev);
      if (next.has(type)) next.delete(type);
      else next.add(type);
      return next;
    });
  // A neighbour linked by two chosen types is still one card, so the button
  // says only how many types are chosen.
  const chosen = byType.filter((row) => types.has(row.type)).map((row) => row.type);

  return (
    <div className="confirm-dialog-overlay" onClick={onCancel}>
      <div
        ref={dialogRef}
        className="confirm-dialog expand-chooser"
        role="dialog"
        aria-modal="true"
        aria-labelledby="expand-chooser-title"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={(e) => e.key === 'Escape' && onCancel()}
        tabIndex={-1}
      >
        <div className="confirm-dialog-header">
          <h3 id="expand-chooser-title">{t('expand_chooser.title', { count: total })}</h3>
        </div>
        <div className="confirm-dialog-content">
          <p>{t('expand_chooser.message', { name: anchorName, count: total })}</p>
          {byType.length > 0 && (
            <fieldset className="expand-chooser-types">
              <legend>{t('expand_chooser.by_type')}</legend>
              {byType.map((row) => (
                <label key={row.type}>
                  <input
                    type="checkbox"
                    checked={types.has(row.type)}
                    onChange={() => toggle(row.type)}
                  />
                  <span className="expand-chooser-type">{row.type}</span>
                  <span className="expand-chooser-count">{row.count}</span>
                </label>
              ))}
              <button
                type="button"
                className="confirm-dialog-button cancel"
                disabled={chosen.length === 0}
                onClick={() => onChoose({ mode: 'types', types: chosen })}
              >
                {t('expand_chooser.add_types', { count: chosen.length })}
              </button>
            </fieldset>
          )}
        </div>
        <div className="confirm-dialog-actions">
          <button type="button" className="confirm-dialog-button cancel" onClick={onCancel}>
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className="confirm-dialog-button cancel"
            onClick={() => onChoose({ mode: 'first', limit })}
          >
            {t('expand_chooser.add_first', { count: limit })}
          </button>
          <button
            type="button"
            className="confirm-dialog-button primary"
            onClick={() => onChoose({ mode: 'all' })}
          >
            {t('expand_chooser.add_all', { count: total })}
          </button>
        </div>
      </div>
    </div>
  );
}

export default ExpandChooserDialog;
