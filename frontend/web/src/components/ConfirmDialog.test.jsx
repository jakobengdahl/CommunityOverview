/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import ConfirmDialog from './ConfirmDialog';
import en from '../i18n/en.json';
import sv from '../i18n/sv.json';

describe('ConfirmDialog', () => {
  let onConfirm;
  let onCancel;

  beforeEach(() => {
    onConfirm = vi.fn();
    onCancel = vi.fn();
  });

  it('renders title and message', () => {
    render(
      <ConfirmDialog
        title="Delete node"
        message="Are you sure you want to delete this node?"
        onConfirm={onConfirm}
        onCancel={onCancel}
      />
    );
    expect(screen.getByText('Delete node')).toBeDefined();
    expect(screen.getByText('Are you sure you want to delete this node?')).toBeDefined();
  });

  it('renders custom confirm and cancel text', () => {
    render(
      <ConfirmDialog
        title="Test"
        message="Message"
        confirmText="Delete"
        cancelText="Keep"
        onConfirm={onConfirm}
        onCancel={onCancel}
      />
    );
    expect(screen.getByText('Delete')).toBeDefined();
    expect(screen.getByText('Keep')).toBeDefined();
  });

  it('calls onConfirm when confirm button clicked', () => {
    render(
      <ConfirmDialog
        title="Test"
        message="Message"
        confirmText="OK"
        onConfirm={onConfirm}
        onCancel={onCancel}
      />
    );
    fireEvent.click(screen.getByText('OK'));
    expect(onConfirm).toHaveBeenCalled();
    expect(onCancel).not.toHaveBeenCalled();
  });

  it('calls onCancel when cancel button clicked', () => {
    render(
      <ConfirmDialog
        title="Test"
        message="Message"
        cancelText="No"
        onConfirm={onConfirm}
        onCancel={onCancel}
      />
    );
    fireEvent.click(screen.getByText('No'));
    expect(onCancel).toHaveBeenCalled();
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it('calls onCancel when overlay is clicked', () => {
    render(
      <ConfirmDialog title="Test" message="Message" onConfirm={onConfirm} onCancel={onCancel} />
    );
    const overlay = document.querySelector('.confirm-dialog-overlay');
    fireEvent.click(overlay);
    expect(onCancel).toHaveBeenCalled();
  });

  it('calls onConfirm on Enter key', () => {
    render(
      <ConfirmDialog title="Test" message="Message" onConfirm={onConfirm} onCancel={onCancel} />
    );
    const dialog = document.querySelector('.confirm-dialog');
    fireEvent.keyDown(dialog, { key: 'Enter' });
    expect(onConfirm).toHaveBeenCalled();
  });

  it('calls onCancel on Escape key', () => {
    render(
      <ConfirmDialog title="Test" message="Message" onConfirm={onConfirm} onCancel={onCancel} />
    );
    const dialog = document.querySelector('.confirm-dialog');
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(onCancel).toHaveBeenCalled();
  });

  it('applies danger style to confirm button when confirmStyle is danger', () => {
    render(
      <ConfirmDialog
        title="Test"
        message="Message"
        confirmText="Delete"
        confirmStyle="danger"
        onConfirm={onConfirm}
        onCancel={onCancel}
      />
    );
    const btn = screen.getByText('Delete');
    expect(btn.className).toContain('danger');
  });

  it('repeats the title verb on every confirmation button, in both languages', () => {
    const pairs = [
      ['clear_confirm', 'title', 'confirm'],
      ['clear_confirm', 'locked_title', 'confirm'],
      ['delete_node_confirm', 'title_one', 'confirm_one'],
      ['delete_node_confirm', 'title_many', 'confirm_many'],
      ['sessions', 'delete_session_title', 'delete_confirm'],
      ['staged', 'discard_title', 'discard_confirm'],
      ['staged', 'switch_title', 'switch_confirm'],
    ];
    for (const dict of [en, sv]) {
      for (const [section, title, confirm] of pairs) {
        const verb = dict[section][confirm].split(' ')[0].toLowerCase();
        expect(dict[section][title].toLowerCase().startsWith(verb)).toBe(true);
      }
    }
  });
});
