// covers: frontend/web/src/components/FloatingToolbar.jsx
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import FloatingToolbar from './FloatingToolbar';

const state = vi.hoisted(() => ({ schema: { node_types: {} } }));
vi.mock('../store/graphStore', () => ({ default: (selector) => selector(state) }));

vi.mock('../i18n', () => ({
  useI18n: () => ({ t: (key) => key }),
}));

describe('FloatingToolbar variant prop', () => {
  it('defaults to the floating (fixed) chrome, unchanged from before the shell split', () => {
    const { container } = render(<FloatingToolbar />);
    const toolbar = container.querySelector('.floating-toolbar');
    expect(toolbar).not.toBeNull();
    expect(toolbar).not.toHaveClass('floating-toolbar--sheet');
  });

  it('adds the sheet modifier class when mounted inside MobileShell’s BottomSheet', () => {
    const { container } = render(<FloatingToolbar variant="sheet" />);
    const toolbar = container.querySelector('.floating-toolbar');
    expect(toolbar).toHaveClass('floating-toolbar--sheet');
  });
});

describe('type list layout', () => {
  it.each([12, 13, 32])('shows %i types and selects the column count', (count) => {
    state.schema.node_types = Object.fromEntries(
      Array.from({ length: count }, (_, i) => [`Type${i}`, { category: 'domain' }])
    );
    const { container } = render(<FloatingToolbar />);
    const list = container.querySelector('.floating-toolbar-list');
    expect(list.style.getPropertyValue('--toolbar-columns')).toBe(count > 12 ? '2' : '1');
    for (let i = 0; i < count; i++) expect(screen.getByText(`Type${i}`)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'toolbar.fold' }));
    expect(list).toHaveClass('floating-toolbar-list--collapsed');
    fireEvent.click(screen.getByRole('button', { name: 'toolbar.expand' }));
    expect(list).not.toHaveClass('floating-toolbar-list--collapsed');
  });

  it('switches between node and markup content', () => {
    const { container } = render(<FloatingToolbar showMarkupTab />);
    fireEvent.click(screen.getByRole('tab', { name: 'toolbar.markup' }));
    expect(container.querySelector('.floating-toolbar-list')).not.toBeVisible();
    expect(container.querySelector('.floating-toolbar-markup')).toBeVisible();
    fireEvent.click(screen.getByRole('tab', { name: 'toolbar.nodes' }));
    expect(container.querySelector('.floating-toolbar-list')).toBeVisible();
  });
});
