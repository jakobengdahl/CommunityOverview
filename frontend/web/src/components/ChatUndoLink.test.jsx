import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import ChatUndoLink from './ChatUndoLink';

vi.mock('../i18n', () => ({ useI18n: () => ({ t: (key) => key }) }));

const refusal = (status, message) => Object.assign(new Error(message), { status });

describe('ChatUndoLink', () => {
  it("undoes exactly the reply's entries, newest first", async () => {
    const onUndo = vi.fn(async () => ({ revision: 1 }));
    render(<ChatUndoLink activityIds={['first', 'second']} onUndo={onUndo} />);

    fireEvent.click(screen.getByRole('button', { name: 'chat.undo_aria' }));

    await screen.findByText('chat.undo_done');
    expect(onUndo.mock.calls).toEqual([['second'], ['first']]);
  });

  it('is disabled with the reason when undo refuses a later conflicting change', async () => {
    const onUndo = vi.fn().mockRejectedValue(refusal(409, 'affected state changed'));
    render(<ChatUndoLink activityIds={['entry']} onUndo={onUndo} />);
    const button = screen.getByRole('button', { name: 'chat.undo_aria' });

    fireEvent.click(button);

    await waitFor(() => expect(button.disabled).toBe(true));
    expect(button.title).toBe('history.session_undo_conflict');
  });

  it('stays available after a transient refusal, retrying only what is left', async () => {
    const onUndo = vi
      .fn()
      .mockResolvedValueOnce({ revision: 2 })
      .mockRejectedValueOnce(refusal(409, 'session busy, retry'))
      .mockResolvedValue({ revision: 3 });
    render(<ChatUndoLink activityIds={['first', 'second']} onUndo={onUndo} />);
    const button = screen.getByRole('button', { name: 'chat.undo_aria' });

    fireEvent.click(button);
    await waitFor(() => expect(button.title).toBe('history.session_undo_busy'));
    expect(button.disabled).toBe(false);
    fireEvent.click(button);

    await screen.findByText('chat.undo_done');
    expect(onUndo.mock.calls).toEqual([['second'], ['first'], ['first']]);
  });
});
