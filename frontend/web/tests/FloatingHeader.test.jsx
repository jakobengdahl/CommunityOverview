// covers: frontend/web/src/components/FloatingHeader.jsx, frontend/web/src/components/SessionDrawer.jsx
import { readFileSync } from 'node:fs';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent, act } from '@testing-library/react';

import { relativeLuminance } from '@community-graph/ui-graph-canvas';
import FloatingHeader from '../src/components/FloatingHeader';
import SessionDrawer from '../src/components/SessionDrawer';
import { I18nProvider, useI18n } from '../src/i18n';
import en from '../src/i18n/en.json';

describe('FloatingHeader', () => {
  it('keeps header controls and staged status when the session list opens', () => {
    const toggle = vi.fn();
    const props = {
      graphName: 'A very long graph name',
      sessionId: '1234-5678',
      onToggleDrawer: toggle,
      onCopyLink: vi.fn(),
      writeModeProps: { writeMode: 'staged', diffUnavailable: true },
      roster: [{ client_id: 'other', display_name: 'Ada', color: '#111' }],
    };
    const { rerender } = render(
      <I18nProvider>
        <FloatingHeader {...props} />
      </I18nProvider>
    );
    const name = screen.getByRole('button', { name: props.graphName });
    const bar = name.closest('.floating-header-bar');
    const controls = [...bar.children];
    fireEvent.click(name);
    expect(toggle).toHaveBeenCalledTimes(1);
    rerender(
      <I18nProvider>
        <FloatingHeader {...props} drawerOpen />
      </I18nProvider>
    );
    expect([...bar.children]).toEqual(controls);
    expect(name).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('write-mode-staged')).toBeVisible();
    const css = readFileSync('src/components/FloatingHeader.css', 'utf8');
    expect(css).toMatch(/\.floating-header-title span\s*\{[^}]*text-overflow:\s*ellipsis/);
    expect(css).toMatch(/\.floating-header-title\s*\{[^}]*min-width:\s*0/);
    expect(css).toMatch(
      /\.floating-header-bar \.session-context-menu-trigger\s*\{[^}]*opacity:\s*1/
    );
  });

  it('shares the current session and exposes actions in the menu', async () => {
    const onCopyLink = vi.fn().mockResolvedValue(true);
    const onClear = vi.fn();
    const onEnterPresentation = vi.fn();
    const onOpenFrames = vi.fn();
    const onRename = vi.fn();
    render(
      <I18nProvider>
        <FloatingHeader
          sessionId="1234-5678"
          onCopyLink={onCopyLink}
          onClear={onClear}
          onEnterPresentation={onEnterPresentation}
          onOpenFrames={onOpenFrames}
          onRename={onRename}
        />
      </I18nProvider>
    );
    expect(screen.queryByText('1234-5678')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: en.header.share }));
    expect(screen.getByText('1234-5678')).toBeVisible();
    await act(async () =>
      fireEvent.click(screen.getByRole('button', { name: en.header.copy_link }))
    );
    expect(onCopyLink).toHaveBeenCalledWith('1234-5678');
    expect(screen.getByRole('status')).toBeVisible();
    const css = readFileSync('src/components/FloatingHeader.css', 'utf8');
    expect(css).toMatch(/\.floating-header-share-panel\s*\{[^}]*left:\s*0;[^}]*right:\s*0/);
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByText('1234-5678')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: en.header.menu }));
    fireEvent.click(screen.getByRole('menuitem', { name: en.header.clear_canvas_aria }));
    expect(onClear).toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: en.header.menu }));
    fireEvent.click(screen.getByRole('menuitem', { name: en.frames.title }));
    expect(onOpenFrames).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: en.header.menu }));
    fireEvent.click(screen.getByRole('menuitem', { name: en.presentation.enter }));
    expect(onEnterPresentation).toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: en.header.menu }));
    fireEvent.click(screen.getByRole('menuitem', { name: en.sessions.rename_session }));
    expect(onRename).toHaveBeenCalledWith('1234-5678');
  });

  it('dismisses the header menu when Escape is pressed with the session list open', () => {
    const onClose = vi.fn();
    render(
      <I18nProvider>
        <FloatingHeader drawerOpen onClear={vi.fn()}>
          <SessionDrawer open onClose={onClose} sessions={[]} />
        </FloatingHeader>
      </I18nProvider>
    );
    const trigger = screen.getByRole('button', { name: en.header.menu });
    fireEvent.click(trigger);
    trigger.focus();
    fireEvent.keyDown(trigger, { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(onClose).toHaveBeenCalledTimes(1);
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
