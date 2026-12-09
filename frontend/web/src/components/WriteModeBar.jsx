import { useState } from 'react';
import { Pencil } from 'react-bootstrap-icons';
import { useI18n } from '../i18n';
import './WriteModeBar.css';

function WriteModeBar({
  writeMode,
  stagedAvailable,
  pendingCount = 0,
  diffUnavailable = false,
  onReview,
  onSwitchToStaged,
  onRetryMode,
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  if (writeMode === 'unknown')
    return (
      <button
        className="write-mode-chip write-mode-chip--unknown"
        data-testid="write-mode-unknown"
        title={t('staged.mode_unknown')}
        onClick={onRetryMode}
      >
        <span>{t('staged.mode_loading')}</span> · {t('staged.mode_retry')}
      </button>
    );
  if (writeMode === 'staged')
    return (
      <button
        className="write-mode-chip write-mode-chip--staged"
        data-testid="write-mode-staged"
        title={t('staged.mode_staged_hint')}
        onClick={onReview}
      >
        <span>{t('staged.mode_staged')} –</span>{' '}
        <span
          data-testid="staged-pending-count"
          title={diffUnavailable ? t('staged.pending_unknown') : undefined}
        >
          {diffUnavailable ? t('staged.pending_unknown') : pendingCount}
        </span>
      </button>
    );
  if (!stagedAvailable || writeMode !== 'direct') return null;
  return (
    <div className="write-mode-wrap">
      <button
        className="write-mode-chip"
        data-testid="write-mode-direct"
        title={t('staged.mode_direct_hint')}
        aria-label={t('staged.mode_direct_hint')}
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <Pencil size={15} />
      </button>
      {open && (
        <div className="write-mode-menu">
          <button
            onClick={() => {
              setOpen(false);
              onSwitchToStaged?.();
            }}
          >
            {t('staged.switch_to_staged')}
          </button>
        </div>
      )}
    </div>
  );
}
export default WriteModeBar;
