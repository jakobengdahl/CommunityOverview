import { Feather } from 'react-bootstrap-icons';
import './AppLogo.css';

/**
 * The app's mark in the header and menu: the installation's logotype when it
 * configures one (`branding.logo_url`), named by its product name for screen
 * readers, otherwise the built-in icon.
 */
function AppLogo({ branding, className }) {
  if (typeof branding?.logo_url === 'string') {
    return (
      <img
        src={branding.logo_url}
        alt={branding.name || ''}
        className={`${className} app-logo-image`}
      />
    );
  }
  return <Feather size={18} className={className} />;
}

export default AppLogo;
