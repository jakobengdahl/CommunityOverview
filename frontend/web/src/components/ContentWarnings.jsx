import { useEffect, useState } from 'react';
import * as api from '../services/api';
import { useI18n } from '../i18n';
import { resolveColor } from './FloatingToolbar';

const LEVELS = ['fix', 'review'];

function NodeRef({ node, schema, missingLabel }) {
  if (node.type === null) return <em>{missingLabel}</em>;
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

/** What in the graph breaks the schema or looks unfinished, checked on mount. */
function ContentWarnings({ schema }) {
  const { t } = useI18n();
  const [result, setResult] = useState(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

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

  const missingLabel = t('metamodel.warnings_missing_node');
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
                  {check.items.map((item) => (
                    <li key={item.edge_id ?? item.nodes.map((n) => n.id).join()}>
                      {item.nodes.map((node, i) => (
                        <span key={i}>
                          {i > 0 && (item.edge_id ? ` — ${item.relationship_type} → ` : ' · ')}
                          <NodeRef node={node} schema={schema} missingLabel={missingLabel} />
                        </span>
                      ))}
                      {item.node_count > item.nodes.length &&
                        ` ${t('metamodel.warnings_more', {
                          count: item.node_count - item.nodes.length,
                        })}`}
                    </li>
                  ))}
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
    </div>
  );
}

export default ContentWarnings;
