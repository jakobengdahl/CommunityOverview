// covers: frontend/web/src/components/SettingsDialog.jsx
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import SettingsDialog from './SettingsDialog';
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

  it.each([
    [{ auth_active: false, admin: false }, true, false],
    [{ auth_active: true, admin: false }, false, true],
    [{ auth_active: true, admin: true }, true, true],
    [{}, false, false],
  ])('with %o shows Admin=%s and Log out=%s', (capabilities, admin, logout) => {
    renderWith(capabilities);
    expect(screen.queryByText('[menu.export_graph]') !== null).toBe(admin);
    expect(screen.queryByText('[menu.logout]') !== null).toBe(logout);
  });

  it('offers the sign-in page, returning here, only where one exists', () => {
    useGraphStore.setState({ llmAvailable: true });
    window.history.replaceState(null, '', '/web/?session=s1');
    renderWith({ auth_active: true, sign_in_url: '/auth/login' });
    expect(screen.getByRole('link', { name: '[settings.sign_in]' })).toHaveAttribute(
      'href',
      `/auth/login?next=${encodeURIComponent('/web/?session=s1')}`
    );
  });

  it.each([
    [false, '[settings.hide_classic_surfaces_no_sign_in]'],
    [true, '[settings.hide_classic_surfaces_signed_out]'],
  ])(
    'without a built-in sign-in page and auth_active=%s shows no link and %s',
    (authActive, hint) => {
      useGraphStore.setState({ llmAvailable: true });
      renderWith({ auth_active: authActive, sign_in_url: null });
      expect(screen.queryByRole('link', { name: '[settings.sign_in]' })).toBeNull();
      expect(screen.getByText(hint)).toBeInTheDocument();
    }
  );
});
