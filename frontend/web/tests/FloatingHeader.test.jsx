// covers: frontend/web/src/components/FloatingHeader.jsx
import { readFileSync } from 'node:fs';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent, act } from '@testing-library/react';

import { relativeLuminance } from '@community-graph/ui-graph-canvas';
import FloatingHeader from '../src/components/FloatingHeader';
import { I18nProvider, useI18n } from '../src/i18n';
import en from '../src/i18n/en.json';

describe('FloatingHeader', () => {
  it('toggles the session drawer from the hamburger button', () => {
    const onToggleDrawer = vi.fn();
    render(
      <I18nProvider>
        <FloatingHeader title="Test Graph" sessionId="1234-5678" onToggleDrawer={onToggleDrawer} />
      </I18nProvider>
    );

    expect(screen.getByText('1234-5678')).toBeInTheDocument();

    fireEvent.click(screen.getByTitle('Menu'));
    expect(onToggleDrawer).toHaveBeenCalledTimes(1);
  });

  it('truncates the graph name with a tooltip while preserving staged status', () => {
    const { rerender } = render(
      <I18nProvider>
        <FloatingHeader graphName="A long graph name" writeModeProps={{ writeMode: 'staged' }} />
      </I18nProvider>
    );
    const name = screen.getByTitle('A long graph name');
    expect(name).not.toHaveClass('is-expanded');
    expect(name).not.toHaveAttribute('tabindex');
    expect(screen.getByTestId('write-mode-staged').closest('.floating-header-bar')).toHaveClass(
      'is-staged'
    );
    rerender(
      <I18nProvider>
        <FloatingHeader
          graphName="A long graph name"
          drawerOpen
          writeModeProps={{ writeMode: 'staged', diffUnavailable: true }}
        />
      </I18nProvider>
    );
    expect(screen.getByTitle('A long graph name')).toHaveClass('is-expanded');
    expect(screen.getByTestId('staged-pending-count')).toBeVisible();
    const css = readFileSync('src/components/FloatingHeader.css', 'utf8');
    expect(css).toMatch(
      /session-drawer-open[^}]*max-width:\s*min\(\s*calc\(\s*100vw - var\(--session-drawer-width/
    );
    // The name yields first; the count can then truncate without hiding the status.
    const expandedRule = css.match(/\.floating-header-title\.is-expanded\s*\{([^}]*)\}/)[1];
    expect(expandedRule).toMatch(/flex:\s*1 1 0;/);
    expect(expandedRule).toMatch(/min-width:\s*0;/);
    expect(css).toMatch(
      /\.floating-header-title\s*\{[^}]*overflow:\s*hidden;[^}]*text-overflow:\s*ellipsis;/
    );
    expect(screen.getByTestId('write-mode-staged')).toBeVisible();
    const modeCss = readFileSync('src/components/WriteModeBar.css', 'utf8');
    expect(modeCss).toMatch(/\.write-mode-wrap\s*\{[^}]*flex-shrink:\s*0/);
    expect(css).toMatch(
      /session-drawer-open[^}]*\.floating-header-session-id\s*\{[^}]*flex:\s*0 1/
    );
    expect(css).toMatch(
      /@media \(min-width: 601px\)\s*\{\s*\.app\.session-drawer-open:not\(\.is-mobile\) \.floating-header-bar > \.write-mode-chip\s*\{[^}]*min-width:\s*0;[^}]*flex-shrink:\s*1;/
    );
    expect(css).toMatch(
      /\/\* Preserve the controls[^]*?\*\/\s*\.app\.session-drawer-open:not\(\.is-mobile\) \.floating-header-bar\s*\{[^}]*gap:\s*2px/
    );
    expect(css).toMatch(/\.floating-header-presence\s*\{[^}]*flex-shrink:\s*1/);
    expect(css).toMatch(/\.write-mode-chip--staged > span:first-child\s*\{[^}]*flex-shrink:\s*0/);
    expect(css).toMatch(
      /\.write-mode-chip--staged > span:last-child[\s\S]*?text-overflow:\s*ellipsis/
    );
    expect(screen.getByTestId('staged-pending-count')).toHaveAttribute(
      'title',
      'Session layer changes unavailable'
    );
  });

  it('shows a named session by its name, keeps the id, and follows renames', () => {
    const header = (sessionName) => (
      <I18nProvider>
        <FloatingHeader graphName="Graph" sessionId="1626-9849" sessionName={sessionName} />
      </I18nProvider>
    );
    const { rerender } = render(header('Draft: Task Team review'));
    expect(screen.getByTitle('Draft: Task Team review')).toHaveClass('is-session-name');
    expect(screen.queryByText('Graph')).toBeNull();
    expect(screen.getByText('1626-9849')).toBeInTheDocument();

    rerender(header('Renamed'));
    expect(screen.getByTitle('Renamed')).toHaveClass('floating-header-title');

    rerender(header('  '));
    expect(screen.getByTitle('Graph')).not.toHaveClass('is-session-name');
    expect(screen.getByText('1626-9849')).toBeInTheDocument();
  });

  it('copies the session link from a labelled Share button, confirming only a successful copy', async () => {
    vi.useFakeTimers();
    const onCopyLink = vi.fn().mockResolvedValueOnce(false).mockResolvedValue(true);
    render(
      <I18nProvider>
        <FloatingHeader sessionId="1626-9849" onCopyLink={onCopyLink} />
      </I18nProvider>
    );
    const button = screen.getByRole('button', { name: en.header.share });
    expect(button).toHaveAttribute('title', en.header.copy_link);
    // A visible text label, not only an accessible name; CSS collapses it when narrow.
    expect(button.querySelector('.floating-header-share-label')).toHaveTextContent(en.header.share);
    const css = readFileSync('src/components/FloatingHeader.css', 'utf8');
    // The narrow collapse must follow the equally specific base rule, or it never applies.
    const baseRule = css.search(/\n\.floating-header-copy-link\s*\{[^}]*border:\s*1px solid/);
    const narrowRule = css.search(
      /@media \(max-width: 600px\)\s*\{\s*\.floating-header-share-label\s*\{\s*display:\s*none;\s*\}\s*\.floating-header-copy-link\s*\{\s*padding:\s*4px;\s*border-color:\s*transparent;/
    );
    expect(baseRule).toBeGreaterThan(-1);
    expect(narrowRule).toBeGreaterThan(baseRule);
    await act(async () => fireEvent.click(button));
    expect(screen.queryByRole('status')).toBeNull();

    await act(async () => fireEvent.click(button));
    expect(onCopyLink).toHaveBeenLastCalledWith('1626-9849');
    expect(screen.getByRole('status')).toHaveClass('floating-header-link-copied');
    act(() => vi.advanceTimersByTime(2000));
    expect(screen.queryByRole('status')).toBeNull();
    vi.useRealTimers();
  });

  it('renames the session from the title only when a session and a rename handler exist', () => {
    const onRename = vi.fn();
    const header = (props) => (
      <I18nProvider>
        <FloatingHeader graphName="Graph" sessionName="My view" {...props} />
      </I18nProvider>
    );
    const { rerender } = render(header({ onRename }));
    expect(screen.queryByRole('button', { name: 'My view' })).toBeNull();

    rerender(header({ onRename, sessionId: '1626-9849' }));
    const title = screen.getByRole('button', { name: 'My view' });
    // The tooltip carries the full name, which the ellipsis may hide.
    expect(title).toHaveAttribute('title', 'My view');
    expect(title).toHaveClass('floating-header-title', 'is-session-name');
    fireEvent.click(title);
    expect(onRename).toHaveBeenCalledWith('1626-9849');
  });

  it('falls back to the i18n default title when no title prop is given', () => {
    render(
      <I18nProvider>
        <FloatingHeader sessionId="1234-5678" />
      </I18nProvider>
    );
    expect(screen.getByText('Community Graph View')).toBeInTheDocument();
  });

  it('shows the configured logotype, named by the product name, which also stands in for the title', () => {
    render(
      <I18nProvider>
        <FloatingHeader
          sessionId="1234-5678"
          branding={{ name: 'Coastal Atlas', logo_url: '/branding/logo' }}
        />
      </I18nProvider>
    );
    expect(screen.getByRole('img', { name: 'Coastal Atlas' })).toHaveAttribute(
      'src',
      '/branding/logo'
    );
    expect(screen.getByTitle('Coastal Atlas')).toHaveClass('floating-header-title');
  });

  it('hides the presence roster when the local user is alone', () => {
    const { container } = render(
      <I18nProvider>
        <FloatingHeader
          sessionId="1234-5678"
          currentClientId="me"
          roster={[{ client_id: 'me', display_name: 'Me', color: '#111' }]}
        />
      </I18nProvider>
    );
    expect(container.querySelector('.floating-header-presence')).toBeNull();
  });

  it('offers "Bring everyone here" only when someone else is in the session', () => {
    const onSummonEveryone = vi.fn();
    const me = { client_id: 'me', display_name: 'Me', color: '#111' };
    const { rerender } = render(
      <I18nProvider>
        <FloatingHeader currentClientId="me" roster={[me]} onSummonEveryone={onSummonEveryone} />
      </I18nProvider>
    );
    expect(screen.queryByLabelText('Bring everyone here')).toBeNull();

    rerender(
      <I18nProvider>
        <FloatingHeader
          currentClientId="me"
          roster={[me, { client_id: 'you', display_name: 'You', color: '#222' }]}
          onSummonEveryone={onSummonEveryone}
        />
      </I18nProvider>
    );
    fireEvent.click(screen.getByLabelText('Bring everyone here'));
    expect(onSummonEveryone).toHaveBeenCalledTimes(1);
  });

  it('returns explicit fallback text when a translation key is missing (not the key name)', () => {
    // Regression for the t('key') || 'fallback' anti-pattern: t() used to return the key
    // name (truthy) on a miss, so the || branch never fired. The fix adds a 3rd fallback
    // parameter: t(key, params, fallback) returns fallback when the key is absent.
    function ProbeComponent() {
      const { t } = useI18n();
      const withFallback = t('nonexistent.key.xyz', undefined, 'Expected Fallback');
      const withoutFallback = t('nonexistent.key.xyz');
      return (
        <>
          <span data-testid="with-fallback">{withFallback}</span>
          <span data-testid="without-fallback">{withoutFallback}</span>
        </>
      );
    }
    render(
      <I18nProvider>
        <ProbeComponent />
      </I18nProvider>
    );

    // With explicit fallback: the fallback string is returned, not the key name.
    expect(screen.getByTestId('with-fallback')).toHaveTextContent('Expected Fallback');
    // Without fallback: key name is still returned (backward-compatible behaviour).
    expect(screen.getByTestId('without-fallback')).toHaveTextContent('nonexistent.key.xyz');
  });

  // Initials on every colour the server assigns (backend/core/session_hub.py) reach 4.5:1.
  const hub = readFileSync('../../backend/core/session_hub.py', 'utf8');
  const presenceColors = hub.match(/_PRESENCE_COLORS = \[([^\]]+)\]/)[1].match(/#[0-9a-f]{6}/gi);
  const tokens = readFileSync('src/styles/tokens.css', 'utf8');
  const tokenValue = (ref) =>
    tokens.match(new RegExp(`${ref.match(/--co-[\w-]+/)[0]}:\\s*(#[0-9a-f]+);`, 'i'))[1];

  it('lists all ten server presence colours', () => {
    expect(presenceColors).toHaveLength(10);
  });

  it.each(presenceColors)('renders a presence dot per member, initials on %s at 4.5:1', (color) => {
    const { container } = render(
      <I18nProvider>
        <FloatingHeader
          sessionId="1234-5678"
          currentClientId="me"
          roster={[
            { client_id: 'me', display_name: 'Me', color: '#111' },
            { client_id: 'other', display_name: 'Ada', color },
          ]}
        />
      </I18nProvider>
    );
    const dots = container.querySelectorAll('.floating-header-presence-dot');
    expect(dots).toHaveLength(2);
    // Self dot is flagged so it can be visually distinguished.
    expect(container.querySelector('.floating-header-presence-dot.is-self')).not.toBeNull();
    const [hi, lo] = [color, tokenValue(dots[1].style.color)]
      .map(relativeLuminance)
      .sort((a, b) => b - a);
    expect((hi + 0.05) / (lo + 0.05)).toBeGreaterThanOrEqual(4.5);
  });
});
