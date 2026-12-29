// covers: frontend/web/src/components/FirstRunGuide.jsx
/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { useState } from 'react';
import { render, screen, fireEvent, within, act } from '@testing-library/react';
import FirstRunGuide, { useFirstRunGuide, FIRST_RUN_GUIDE_DISMISSED_KEY } from './FirstRunGuide';
import useGraphStore from '../store/graphStore';
import en from '../i18n/en.json';

const g = en.guide;
const counter = (current, total) =>
  g.step_counter.replace('{current}', current).replace('{total}', total);

function Harness({ enabled = true, canvasEmpty: initiallyEmpty = true, assistant = true }) {
  const [canvasEmpty, setCanvasEmpty] = useState(initiallyEmpty);
  const guide = useFirstRunGuide({ enabled, canvasEmpty });
  return (
    <>
      <button type="button" onClick={guide.reopen}>
        reopen
      </button>
      <button type="button" onClick={() => setCanvasEmpty(false)}>
        fill
      </button>
      {guide.visible && (
        <FirstRunGuide
          onDismiss={guide.dismiss}
          onEngage={guide.engage}
          assistantAvailable={assistant}
          focusOnOpen={guide.reopened}
        />
      )}
    </>
  );
}

const guideRegion = () => screen.queryByRole('region', { name: 'Getting started' });
const initialState = useGraphStore.getState();

describe('FirstRunGuide', () => {
  beforeEach(() => window.localStorage.clear());
  afterEach(() => {
    useGraphStore.setState(initialState, true);
    document.querySelectorAll('.react-flow__node').forEach((el) => el.remove());
  });

  it('shows over an empty canvas until dismissed once in this browser', () => {
    const first = render(<Harness />);
    expect(guideRegion()).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: g.skip }));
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
    expect(guideRegion()).toHaveFocus();

    fireEvent.keyDown(guideRegion(), { key: 'Escape' });
    expect(guideRegion()).not.toBeInTheDocument();
  });

  it('closes on Escape while focus is elsewhere, but not on an Escape a dialog owns', () => {
    render(
      <>
        <div role="dialog">
          <input aria-label="other" />
        </div>
        <Harness />
      </>
    );
    fireEvent.keyDown(screen.getByRole('textbox', { name: 'other' }), { key: 'Escape' });
    expect(guideRegion()).toBeInTheDocument();
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(guideRegion()).not.toBeInTheDocument();
    expect(window.localStorage.getItem(FIRST_RUN_GUIDE_DISMISSED_KEY)).toBe('true');
  });

  it('hides when a loaded session fills the canvas, but stays once the visitor steps on', () => {
    const loaded = render(<Harness />);
    fireEvent.click(screen.getByRole('button', { name: 'fill' }));
    expect(guideRegion()).not.toBeInTheDocument();
    loaded.unmount();

    render(<Harness />);
    fireEvent.click(within(guideRegion()).getByRole('button', { name: g.next }));
    fireEvent.click(screen.getByRole('button', { name: 'fill' }));
    const total = Object.keys(en.first_run_guide.steps).length;
    for (let i = 2; i < total; i += 1) {
      expect(within(guideRegion()).getByText(counter(i, total))).toBeInTheDocument();
      expect(within(guideRegion()).getByRole('button', { name: g.skip })).toBeEnabled();
      fireEvent.click(within(guideRegion()).getByRole('button', { name: g.next }));
    }
    fireEvent.click(within(guideRegion()).getByRole('button', { name: g.close }));
    expect(guideRegion()).not.toBeInTheDocument();
    expect(window.localStorage.getItem(FIRST_RUN_GUIDE_DISMISSED_KEY)).toBe('true');
  });

  it('leaves out the assistant step when there is no assistant', () => {
    const total = Object.keys(en.first_run_guide.steps).length;
    const first = render(<Harness />);
    expect(screen.getByText(counter(1, total))).toBeInTheDocument();
    first.unmount();

    render(<Harness assistant={false} />);
    expect(screen.getByText(counter(1, total - 1))).toBeInTheDocument();
    for (let i = 1; i < total - 1; i += 1) {
      expect(
        screen.queryByRole('heading', { name: en.first_run_guide.steps.assistant.title })
      ).toBeNull();
      fireEvent.click(screen.getByRole('button', { name: g.next }));
    }
  });

  it('points its node step at the first node on the canvas and follows a pan', async () => {
    useGraphStore.setState({ nodes: [{ id: 'n1', type: 'Actor' }] });
    const viewport = document.createElement('div');
    viewport.className = 'react-flow__viewport';
    const el = document.createElement('div');
    el.className = 'react-flow__node';
    el.dataset.id = 'n1';
    let top = 120;
    el.getBoundingClientRect = () => ({
      left: 600,
      top,
      right: 800,
      bottom: top + 60,
      width: 200,
      height: 60,
    });
    viewport.appendChild(el);
    document.body.appendChild(viewport);
    render(<Harness canvasEmpty={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'reopen' }));

    const nodeTitle = en.first_run_guide.steps.node.title;
    while (!screen.queryByRole('heading', { name: nodeTitle })) {
      fireEvent.click(screen.getByRole('button', { name: g.next }));
    }
    expect(guideRegion().style.left).toBe('204px');
    expect(guideRegion().style.top).toBe('120px');

    // A pan restyles only the viewport; nothing in the store changes.
    top = 300;
    await act(async () => {
      viewport.style.transform = 'translate(0px, 180px) scale(1)';
    });
    expect(guideRegion().style.top).toBe('300px');
    viewport.remove();
  });

  it('never shows when the installation turns it off', () => {
    render(<Harness enabled={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'reopen' }));
    expect(guideRegion()).not.toBeInTheDocument();
  });
});
