import { CodeSlash } from 'react-bootstrap-icons';
import { useI18n } from '../i18n';
import { getBuildInfo } from '../buildInfo';

export const PROJECT_REPOSITORY_URL = 'https://github.com/jakobengdahl/CommunityOverview';

/** Main-menu footer link to the open-source project this app is built on. */
function PoweredByLink() {
  const { t } = useI18n();
  const { version } = getBuildInfo();
  return (
    <a
      className="session-drawer-item session-drawer-powered-by"
      href={PROJECT_REPOSITORY_URL}
      target="_blank"
      rel="noopener noreferrer"
    >
      <CodeSlash size={15} aria-hidden="true" />
      <span className="session-drawer-powered-by-text">
        <span>{t('powered_by.title')}</span>
        <span className="session-drawer-powered-by-subtitle">
          {t('powered_by.subtitle')}
          {version && ` · v${version}`}
        </span>
      </span>
    </a>
  );
}

export default PoweredByLink;
