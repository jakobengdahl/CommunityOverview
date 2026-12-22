import { useI18n } from '../i18n';
import './StagedCountBadge.css';

/**
 * A recent session's mark that staged changes wait in it to be merged.
 * Renders nothing for a session holding none.
 */
function StagedCountBadge({ count }) {
  const { t } = useI18n();
  if (!(count > 0)) return null;
  const hint = t('staged.recent_badge_hint', { count });
  return (
    <span className="staged-count-badge" data-testid="staged-count-badge" title={hint}>
      <span aria-hidden="true">{t('staged.recent_badge', { count })}</span>
      <span className="staged-count-badge-hint">{hint}</span>
    </span>
  );
}

export default StagedCountBadge;
