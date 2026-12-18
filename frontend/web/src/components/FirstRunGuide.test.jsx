// covers: frontend/web/src/components/FirstRunGuide.jsx
/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import FirstRunGuide, { useFirstRunGuide, FIRST_RUN_GUIDE_DISMISSED_KEY } from './FirstRunGuide';

function Harness({ enabled = true, canvasEmpty = true }) {
  const guide = useFirstRunGuide({ enabled, canvasEmpty });
  return (
    <>
      <button type="button" onClick={guide.reopen}>
        reopen
      </button>
      {guide.visible && <FirstRunGuide onDismiss={guide.dismiss} focusOnOpen={guide.reopened} />}
    </>
  );
}

const guideRegion = () => screen.queryByRole('region', { name: 'Getting started' });

describe('FirstRunGuide', () => {
  beforeEach(() => window.localStorage.clear());

  it('shows over an empty canvas until dismissed once in this browser', () => {
    const first = render(<Harness />);
    expect(guideRegion()).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Got it' }));
    expect(guideRegion()).not.toBeInTheDocument();
    expect(window.localStorage.getItem(FIRST_RUN_GUIDE_DISMISSED_KEY)).toBe('true');
    first.unmount();

    render(<Harness />);
    expect(guideRegion()).not.toBeInTheDocument();
  });

  it('stays away from a canvas with content, but the menu can reopen it with focus', () => {
    render(<Harness canvasEmpty={false} />);
    expect(guideRegion()).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'reopen' }));
    expect(guideRegion()).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Got it' })).toHaveFocus();

    fireEvent.click(screen.getByRole('button', { name: 'Close guide' }));
    expect(guideRegion()).not.toBeInTheDocument();
  });

  it('never shows when the installation turns it off', () => {
    render(<Harness enabled={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'reopen' }));
    expect(guideRegion()).not.toBeInTheDocument();
  });
});
