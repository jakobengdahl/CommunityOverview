// covers: frontend/web/src/components/SettingsDialog.jsx
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import SettingsDialog from './SettingsDialog';
import { AppearanceProvider } from '../utils/AppearanceProvider';
import { getBuildInfo } from '../buildInfo';
import useGraphStore from '../store/graphStore';
import useUserPreferencesStore from '../store/userPreferencesStore';

vi.mock('../buildInfo', () => ({ getBuildInfo: vi.fn() }));
vi.mock('../i18n', () => ({
  useI18n: () => ({
    // Distinct from the English strings so a hardcoded label fails the test.
    t: (k) => `[${k}]`,
    language: 'en',
    setLanguage: () => {},
    languageSwitchingEnabled: false,
  }),
}));

describe('SettingsDialog version line', () => {
  beforeEach(() => vi.clearAllMocks());

  it('shows the build version with the short SHA', () => {
    getBuildInfo.mockReturnValue({ version: '1.2.3', sha: 'abc1234' });
    render(<SettingsDialog stats={null} onClose={() => {}} />);
    expect(screen.getByText('[settings.version]: 1.2.3 (abc1234)')).toBeInTheDocument();
  });

  it('shows the version alone when no SHA is available', () => {
    getBuildInfo.mockReturnValue({ version: '1.2.3', sha: '' });
    render(<SettingsDialog stats={null} onClose={() => {}} />);
    expect(screen.getByText('[settings.version]: 1.2.3')).toBeInTheDocument();
  });

  it('falls back to "unknown" when no version resolves', () => {
    getBuildInfo.mockReturnValue({ version: '', sha: '' });
    render(<SettingsDialog stats={null} onClose={() => {}} />);
    expect(screen.getByText('[settings.version]: [settings.version_unknown]')).toBeInTheDocument();
  });
});

describe('SettingsDialog access gating', () => {
  beforeEach(() => {
    getBuildInfo.mockReturnValue({ version: '', sha: '' });
    useUserPreferencesStore.setState({ signedIn: false });
  });

  const renderWith = (capabilities) => {
    useGraphStore.getState().setAccessCapabilities(capabilities);
    render(<SettingsDialog stats={null} onClose={() => {}} />);
  };

  // One row per auth mode, as /ui/capabilities reports it. IAP/front-layer
  // and bearer-only share a shape: auth is active, no built-in sign-in.
  it.each([
    ['no auth', { auth_active: false, sign_in_url: null }, false, false, 'no_sign_in'],
    [
      'built-in password',
      { auth_active: true, sign_in_url: '/auth/login' },
      true,
      true,
      'signed_out',
    ],
    ['IAP/front-layer', { auth_active: true, sign_in_url: null }, true, false, 'managed_sign_in'],
    ['bearer-only', { auth_active: true, sign_in_url: null }, true, false, 'managed_sign_in'],
  ])(
    '%s: Log out=%s, sign-in link=%s, signed-out hint=%s',
    (_mode, capabilities, logout, link, hint) => {
      useGraphStore.setState({ llmAvailable: true });
      renderWith(capabilities);
      expect(screen.queryByText('[menu.logout]') !== null).toBe(logout);
      expect(screen.queryByRole('link', { name: '[settings.sign_in]' }) !== null).toBe(link);
      expect(screen.getByText(`[settings.hide_classic_surfaces_${hint}]`)).toBeInTheDocument();
    }
  );

  // Export appears exactly where the backend would serve it: for every reader
  // when export needs only read access, inside Admin for an admin otherwise.
  it.each([
    ['read access suffices', { export_requires_admin: false, admin: false }, true, false],
    ['admin required, not admin', { export_requires_admin: true, admin: false }, false, false],
    ['admin required, admin', { export_requires_admin: true, admin: true }, true, true],
  ])('%s: Export=%s, inside Admin=%s', (_case, capabilities, exportShown, inAdmin) => {
    renderWith({ auth_active: false, ...capabilities });
    expect(screen.queryByText('[menu.export_graph]') !== null).toBe(exportShown);
    expect(screen.queryByText('[settings.admin_section]') !== null).toBe(inAdmin);
  });

  it('shows neither Admin nor Log out before capabilities load', () => {
    renderWith({});
    expect(screen.queryByText('[menu.export_graph]')).toBeNull();
    expect(screen.queryByText('[menu.logout]')).toBeNull();
  });

  it.each([
    ['at the root', '/web/?session=s1', '/auth/login'],
    ['below a path prefix', '/g/abc/web/?session=s1', '/g/abc/auth/login'],
  ])('links the sign-in page %s with a return to the current page', (_c, page, signIn) => {
    useGraphStore.setState({ llmAvailable: true });
    window.history.replaceState(null, '', page);
    renderWith({ auth_active: true, sign_in_url: '/auth/login' });
    expect(screen.getByRole('link', { name: '[settings.sign_in]' })).toHaveAttribute(
      'href',
      `${signIn}?next=${encodeURIComponent(page)}`
    );
  });

  it('sends Log out to the auth route below the path prefix', () => {
    const realLocation = window.location;
    const fakeLocation = { pathname: '/g/abc/web/', search: '', href: '' };
    Object.defineProperty(window, 'location', { configurable: true, value: fakeLocation });
    try {
      renderWith({ auth_active: true, sign_in_url: null });
      fireEvent.click(screen.getByText('[menu.logout]'));
      expect(fakeLocation.href).toBe('/g/abc/auth/logout');
    } finally {
      Object.defineProperty(window, 'location', { configurable: true, value: realLocation });
    }
  });
});

describe('SettingsDialog Escape', () => {
  it.each([
    ['open', 'aria-expanded', 'true'],
    ['loading', 'data-owns-escape', 'true'],
  ])('leaves Escape to a %s suggestion list outside it, then closes on the next', (_, attr, on) => {
    getBuildInfo.mockReturnValue({ version: '', sha: '' });
    const onClose = vi.fn();
    render(
      <>
        <textarea role="combobox" aria-expanded="false" {...{ [attr]: on }} />
        <SettingsDialog stats={null} onClose={onClose} />
      </>
    );
    const box = document.querySelector('textarea[role=combobox]');
    fireEvent.keyDown(box, { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();
    box.removeAttribute(attr);
    fireEvent.keyDown(box, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

it('applies and persists the appearance selected in settings', () => {
  localStorage.removeItem('communityoverview.appearance');
  getBuildInfo.mockReturnValue({ version: '', sha: '' });
  const view = render(
    <AppearanceProvider>
      <SettingsDialog stats={null} onClose={() => {}} />
    </AppearanceProvider>
  );
  fireEvent.change(screen.getByLabelText('[settings.color_scheme]'), {
    target: { value: 'light' },
  });
  expect(document.documentElement.dataset.appearance).toBe('light');
  expect(localStorage.getItem('communityoverview.appearance')).toBe('light');
  view.unmount();
  localStorage.removeItem('communityoverview.appearance');
  delete document.documentElement.dataset.appearance;
});
