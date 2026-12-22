import { useI18n } from '../i18n';

/**
 * "This session has N staged changes waiting to be merged" with Review,
 * shown when a session opened from a link or the recents holds some.
 */
function StagedPendingNotice({ count, onReview, onDismiss }) {
  const { t } = useI18n();
  if (!(count > 0)) return null;
  return (
    <div
      className="app-notification app-notification-info app-summon-notice"
      role="status"
      data-testid="staged-pending-notice"
    >
      <span>{t('staged.open_notice', { count })}</span>
      <button type="button" className="app-summon-return" onClick={onReview}>
        {t('staged.open_notice_review')}
      </button>
      <button
        type="button"
        onClick={onDismiss}
        aria-label={t('common.close')}
        title={t('common.close')}
      >
        ×
      </button>
    </div>
  );
}

export default StagedPendingNotice;
