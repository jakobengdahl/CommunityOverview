// covers: frontend/web/src/components/PoweredByLink.jsx
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import SessionDrawer from './SessionDrawer';
import { PROJECT_REPOSITORY_URL } from './PoweredByLink';

vi.mock('../buildInfo', () => ({ getBuildInfo: () => ({ version: '1.2.3', sha: '' }) }));

function renderDrawer(props) {
  return render(
    <SessionDrawer open onClose={vi.fn()} sessions={[]} onOpenSettings={vi.fn()} {...props} />
  );
}

const repoLink = () =>
  screen.queryAllByRole('link').find((a) => a.getAttribute('href') === PROJECT_REPOSITORY_URL);

describe('SessionDrawer powered-by link', () => {
  it('links to the repository in a new tab without leaking the opener', () => {
    renderDrawer({ showPoweredByLink: true });
    const link = repoLink();
    expect(link.getAttribute('target')).toBe('_blank');
    expect(link.getAttribute('rel')).toBe('noopener noreferrer');
    expect(link.textContent).toContain('1.2.3');
  });

  it('is absent when the installation hides it', () => {
    renderDrawer({ showPoweredByLink: false });
    expect(repoLink()).toBeUndefined();
  });
});
