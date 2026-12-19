import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import ExpandChooserDialog from './ExpandChooserDialog';

vi.mock('../i18n', () => ({
  useI18n: () => ({ t: (key, params) => (params ? `${key}:${params.count}` : key) }),
}));

const byType = [
  { type: 'OWNS', count: 30 },
  { type: 'FUNDS', count: 9 },
];

function renderDialog() {
  const onChoose = vi.fn();
  const onCancel = vi.fn();
  render(
    <ExpandChooserDialog
      anchorName="Hub"
      total={39}
      limit={15}
      byType={byType}
      onChoose={onChoose}
      onCancel={onCancel}
    />
  );
  return { onChoose, onCancel };
}

describe('ExpandChooserDialog', () => {
  it('answers each option with its pickNeighbours choice', () => {
    const { onChoose, onCancel } = renderDialog();

    fireEvent.click(screen.getByRole('button', { name: 'expand_chooser.add_all:39' }));
    expect(onChoose).toHaveBeenLastCalledWith({ mode: 'all' });

    fireEvent.click(screen.getByRole('button', { name: 'expand_chooser.add_first:15' }));
    expect(onChoose).toHaveBeenLastCalledWith({ mode: 'first', limit: 15 });

    const addTypes = () => screen.getByRole('button', { name: /^expand_chooser\.add_types/ });
    expect(addTypes()).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox', { name: /FUNDS/ }));
    fireEvent.click(addTypes());
    expect(onChoose).toHaveBeenLastCalledWith({ mode: 'types', types: ['FUNDS'] });

    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    expect(onCancel).toHaveBeenCalledTimes(1);
  });
});
