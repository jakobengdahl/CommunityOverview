import { useI18n } from '../i18n';

export const MODE_ERRORS = new Set([
  'invalid_agent_mode',
  'built_in_id_missing',
  'built_in_not_found',
  'built_in_disabled',
  'external_config_invalid',
  'connector_not_found',
  'connector_disabled',
]);

/** An Agent's availability and error as `GET /agents/modes?agent_id=` reports it. */
export default function AgentAvailability({ status }) {
  const { t } = useI18n();
  if (!status) return null;
  const code = status.error && (MODE_ERRORS.has(status.error.code) ? status.error.code : 'unknown');
  return (
    <p role="status">
      {t(`agent_dialog.availability_${status.availability}`)}
      {code && `: ${t(`agent_dialog.error_${code}`)}`}
    </p>
  );
}
