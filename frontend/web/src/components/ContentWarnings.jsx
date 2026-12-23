import { useEffect, useState } from 'react';
import * as api from '../services/api';
import { useI18n } from '../i18n';
import { resolveColor } from './FloatingToolbar';

const LEVELS = ['fix', 'review'];
export const MAX_SELECTED = 20;

const itemKey = (code, item) => `${code}:${item.edge_id ?? item.nodes.map((n) => n.id).join()}`;

const itemText = (item) =>
  item.nodes.map((n) => n.name).join(item.edge_id ? ` — ${item.relationship_type} → ` : ' · ');

// What the assistant reads: ids only, so that no text from the graph reaches
// it as part of the user's own message.
const itemRef = (code, item) => ({
  warning: code,
  ...(item.edge_id && { edge_id: item.edge_id }),
  node_ids: item.nodes.map((n) => n.id),
});

function NodeRef({ node, schema }) {
  return (
    <span>
      <span
        className="mme-table-dot"
        style={{ backgroundColor: resolveColor(node.type, schema) }}
      />
      {node.name} <span className="mme-warning-type">{node.type}</span>
    </span>
  );
}

/**
 * What in the graph breaks the schema or looks unfinished, checked on mount.
 * With `onSuggestFixes`, warnings can be picked and handed to the assistant:
 * it gets `{content, llmContent}`, the message as shown and as sent.
 */
function ContentWarnings({ schema, onSuggestFixes }) {
  const { t } = useI18n();
  const [result, setResult] = useState(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [selected, setSelected] = useState(() => new Map());

  useEffect(() => {
    let current = true;
    api
      .getContentWarnings()
      .then((data) => current && setResult(data))
      .catch(() => current && setFailed(true));
    return () => {
      current = false;
    };
  }, [attempt]);

  const toggle = (code, item) =>
    setSelected((prev) => {
      const next = new Map(prev);
      const key = itemKey(code, item);
      if (!next.delete(key) && next.size < MAX_SELECTED) next.set(key, { code, item });
      return next;
    });

  const suggestFixes = () => {
    const picked = [...selected.values()];
    const ask = t('metamodel.warnings_ask', { count: picked.length });
    onSuggestFixes({
      content: [ask, ...picked.map(({ item }) => `- ${itemText(item)}`)].join('\n'),
      llmContent: `${ask}\n${JSON.stringify(picked.map(({ code, item }) => itemRef(code, item)))}`,
    });
  };

  const retry = () => {
    setFailed(false);
    setAttempt((n) => n + 1);
  };

  if (failed) {
    return (
      <div className="mme-empty mme-warnings-error" role="alert">
        <span>{t('metamodel.warnings_error')}</span>
        <button onClick={retry}>{t('metamodel.warnings_retry')}</button>
      </div>
    );
  }
  if (!result) {
    return (
      <div className="mme-empty" role="status">
        {t('metamodel.warnings_loading')}
      </div>
    );
  }

  const checks = result.checks.filter((check) => check.count > 0);
  return (
    <div className="mme-table-view">
      <p className="mme-warnings-note">{t('metamodel.warnings_note')}</p>
      {checks.length === 0 && <div className="mme-empty">{t('metamodel.warnings_none')}</div>}
      {LEVELS.map((level) => {
        const ofLevel = checks.filter((check) => check.level === level);
        if (ofLevel.length === 0) return null;
        return (
          <section key={level} aria-labelledby={`mme-warnings-${level}`}>
            <h4 id={`mme-warnings-${level}`} className="mme-warnings-level">
              {t(`metamodel.warnings_level_${level}`)}
            </h4>
            {ofLevel.map((check) => (
              <details key={check.code} className="mme-warnings-check" open={level === 'fix'}>
                <summary>
                  {t(`metamodel.warnings_check_${check.code}`)} ({check.count})
                </summary>
                <ul>
                  {check.items.map((item) => {
                    const key = itemKey(check.code, item);
                    const content = (
                      <span>
                        {item.nodes.map((node, i) => (
                          <span key={node.id}>
                            {i > 0 && (item.edge_id ? ` — ${item.relationship_type} → ` : ' · ')}
                            <NodeRef node={node} schema={schema} />
                          </span>
                        ))}
                        {item.node_count > item.nodes.length &&
                          ` ${t('metamodel.warnings_more', {
                            count: item.node_count - item.nodes.length,
                          })}`}
                      </span>
                    );
                    return (
                      <li key={key}>
                        {onSuggestFixes ? (
                          <label className="mme-warning-pick">
                            <input
                              type="checkbox"
                              checked={selected.has(key)}
                              disabled={!selected.has(key) && selected.size >= MAX_SELECTED}
                              onChange={() => toggle(check.code, item)}
                            />
                            {content}
                          </label>
                        ) : (
                          content
                        )}
                      </li>
                    );
                  })}
                </ul>
                {check.count > check.items.length && (
                  <p className="mme-warnings-note">
                    {t('metamodel.warnings_more', { count: check.count - check.items.length })}
                  </p>
                )}
              </details>
            ))}
          </section>
        );
      })}
      {onSuggestFixes && checks.length > 0 && (
        <div className="mme-warnings-fix">
          <button type="button" disabled={selected.size === 0} onClick={suggestFixes}>
            {t('metamodel.warnings_suggest', { count: selected.size, max: MAX_SELECTED })}
          </button>
          <span className="mme-warnings-note">{t('metamodel.warnings_suggest_hint')}</span>
        </div>
      )}
    </div>
  );
}

export default ContentWarnings;
