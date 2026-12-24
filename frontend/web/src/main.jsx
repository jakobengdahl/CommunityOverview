import React from 'react';
import ReactDOM from 'react-dom/client';
import { I18nProvider } from './i18n';
import App from './App';
import { AppearanceProvider } from './utils/AppearanceProvider';
import { registerAppServiceWorker } from './pwa/registerServiceWorker';
import './styles/fonts.css';
import './styles/tokens.css';
import './index.css';

// The collection start page (App.jsx routes ?collect= to the kiosk) is always light.
const forcedAppearance = new URLSearchParams(window.location.search).get('collect')
  ? 'light'
  : undefined;

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <AppearanceProvider forced={forcedAppearance}>
      <I18nProvider>
        <App />
      </I18nProvider>
    </AppearanceProvider>
  </React.StrictMode>
);

registerAppServiceWorker();
