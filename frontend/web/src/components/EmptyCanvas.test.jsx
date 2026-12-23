// covers: frontend/web/src/components/EmptyCanvas.jsx
/** @vitest-environment jsdom */
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import EmptyCanvas from './EmptyCanvas';
import * as api from '../services/api';
import useGraphStore from '../store/graphStore';

vi.mock('../services/api', () => ({ listTemplates: vi.fn(), listSessions: vi.fn() }));
vi.mock('./FloatingSearch', () => ({
  default: (props) => (
    <div data-testid="search" data-create={Boolean(props.onCreateNode)} data-ask={props.allowAsk} />
  ),
}));

describe('empty canvas', () => {
  it.each([
    [false, false],
    [false, true],
    [true, false],
    [true, true],
  ])('offers usable actions with assistant=%s and write=%s', async (assistant, write) => {
    const sessions = vi.fn();
    api.listSessions.mockResolvedValue({ sessions: [] });
    render(
      <EmptyCanvas
        canvasEmpty
        llmAvailable={assistant}
        canWrite={write}
        onCreateNode={() => {}}
        onSessions={sessions}
      />
    );
    expect(screen.getByTestId('search')).toHaveAttribute('data-create', String(write));
    expect(screen.getByTestId('search')).toHaveAttribute('data-ask', String(write));
    expect(Boolean(screen.queryByRole('button', { name: 'Ask the assistant' }))).toBe(
      assistant && write
    );
    expect(Boolean(screen.queryByRole('button', { name: 'Start from a template' }))).toBe(write);
    fireEvent.click(screen.getByRole('button', { name: 'Browse sessions' }));
    if (write) expect(sessions).toHaveBeenCalledOnce();
    else await waitFor(() => expect(api.listSessions).toHaveBeenCalled());
    if (assistant && write) {
      fireEvent.click(screen.getByRole('button', { name: 'Ask the assistant' }));
      expect(useGraphStore.getState().chatPanelOpen).toBe(true);
    }
  });
  it('opens a session returned by the shared session list for a reader', async () => {
    api.listSessions.mockResolvedValue({ sessions: [{ id: 'shared', name: 'Shared' }] });
    const select = vi.fn();
    render(
      <EmptyCanvas canvasEmpty canWrite={false} llmAvailable={false} onSelectSession={select} />
    );
    fireEvent.click(screen.getByRole('button', { name: 'Browse sessions' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Shared' }));
    expect(select).toHaveBeenCalledWith('shared');
  });
  it('leaves searching to the command box in command box only mode', () => {
    render(<EmptyCanvas canvasEmpty canWrite llmAvailable commandBoxOnly />);
    expect(screen.getByRole('region')).toBeInTheDocument();
    expect(screen.queryByTestId('search')).not.toBeInTheDocument();
  });
  it('disappears as soon as the first node is present', () => {
    const { rerender } = render(<EmptyCanvas canvasEmpty canWrite={false} llmAvailable={false} />);
    expect(screen.getByRole('region')).toBeInTheDocument();
    rerender(<EmptyCanvas canvasEmpty={false} canWrite={false} llmAvailable={false} />);
    expect(screen.queryByRole('region')).not.toBeInTheDocument();
  });
  it('lists each template with its thumbnail and inserts the selected one', async () => {
    const template = { template_id: 't1', name: 'Roadmap' };
    api.listTemplates.mockResolvedValue({ templates: [template] });
    const insert = vi.fn().mockResolvedValue();
    render(<EmptyCanvas canvasEmpty llmAvailable={false} canWrite onInsertTemplate={insert} />);
    fireEvent.click(screen.getByRole('button', { name: 'Start from a template' }));
    const button = await screen.findByRole('button', { name: 'Roadmap' });
    expect(button.querySelector('svg.template-thumbnail')).toBeInTheDocument();
    fireEvent.click(button);
    await waitFor(() => expect(insert).toHaveBeenCalledWith(template));
  });
});
