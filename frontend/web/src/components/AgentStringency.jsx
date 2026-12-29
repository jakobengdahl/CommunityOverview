import { useState } from 'react';
import { useI18n } from '../i18n';
import { suggestAgentStringency } from '../services/api';

export const DEFAULT_STRINGENCY = 'follow_conventions';
const LEVELS = ['free', DEFAULT_STRINGENCY, 'strict'];

/**
 * How closely a helper agent is told to follow the metamodel's conventions.
 *
 * An empty value is an agent saved before the setting existed; it stays
 * selectable while `allowUnset`. With `onAddToPrompt` the assistant can suggest
 * a level and an addition to `taskPrompt`; both only change the form.
 */
export default function AgentStringency({
  value,
  onChange,
  allowUnset,
  taskPrompt,
  onAddToPrompt,
}) {
  const { t } = useI18n();
  const [suggestion, setSuggestion] = useState(null);
  const [status, setStatus] = useState('idle');

  const suggest = async () => {
    setStatus('loading');
    setSuggestion(null);
    try {
      setSuggestion(await suggestAgentStringency(taskPrompt.trim()));
      setStatus('idle');
    } catch {
      setStatus('error');
    }
  };

  const applySuggestion = () => {
    onChange(suggestion.level);
    if (suggestion.prompt_addition) onAddToPrompt(suggestion.prompt_addition);
    setSuggestion(null);
  };

  return (
    <div className="form-group">
      <label htmlFor="agent-stringency">{t('agent_dialog.stringency_label')}</label>
      <select id="agent-stringency" value={value} onChange={(e) => onChange(e.target.value)}>
        {allowUnset && <option value="">{t('agent_dialog.stringency_unset')}</option>}
        {LEVELS.map((level) => (
          <option key={level} value={level}>
            {t(`agent_dialog.stringency_${level}`)}
          </option>
        ))}
      </select>
      <small>{t('agent_dialog.stringency_help')}</small>
      {onAddToPrompt && (
        <div className="agent-suggestion">
          <button
            type="button"
            className="btn-secondary"
            onClick={suggest}
            disabled={!taskPrompt.trim() || status === 'loading'}
          >
            {t(
              status === 'loading'
                ? 'agent_dialog.stringency_suggesting'
                : 'agent_dialog.stringency_suggest'
            )}
          </button>
          {status === 'error' && <p role="alert">{t('agent_dialog.stringency_suggest_failed')}</p>}
          {suggestion && (
            <div role="status">
              <strong>
                {t('agent_dialog.stringency_suggested', {
                  level: t(`agent_dialog.stringency_${suggestion.level}`),
                })}
              </strong>
              {suggestion.prompt_addition && (
                <>
                  <p>{t('agent_dialog.stringency_suggested_addition')}</p>
                  <blockquote>{suggestion.prompt_addition}</blockquote>
                </>
              )}
              <button type="button" className="btn-secondary" onClick={applySuggestion}>
                {t('agent_dialog.stringency_use')}
              </button>{' '}
              <button type="button" className="btn-secondary" onClick={() => setSuggestion(null)}>
                {t('agent_dialog.stringency_dismiss')}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
