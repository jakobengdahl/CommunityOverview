// covers: frontend/web/src/components/NewSessionDialog.jsx
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import NewSessionDialog from './NewSessionDialog';

vi.mock('../i18n', () => ({ useI18n: () => ({ t: (key) => key }) }));

describe('NewSessionDialog', () => {
  it('defaults to the shared graph and offers a layer with its irreversible choice explained', () => {
    const onChoose = vi.fn();
    render(<NewSessionDialog onChoose={onChoose} onCancel={vi.fn()} />);
    expect(screen.getByTestId('new-session-direct').classList.contains('is-default')).toBe(true);
    expect(screen.getByTestId('new-session-staged')).toHaveTextContent('staged.new_staged_hint');
    fireEvent.click(screen.getByTestId('new-session-staged'));
    expect(onChoose).toHaveBeenCalledWith('staged');
  });
});
