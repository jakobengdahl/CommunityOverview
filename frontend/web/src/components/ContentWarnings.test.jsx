/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, within } from '@testing-library/react';
import ContentWarnings from './ContentWarnings';
import * as api from '../services/api';

vi.mock('../i18n', () => ({
  useI18n: () => ({ t: (key, vars) => (vars ? `${key}:${vars.count}` : key), language: 'en' }),
}));
vi.mock('../services/api', () => ({ getContentWarnings: vi.fn() }));

const check = (code, level, items, count = items.length) => ({ code, level, items, count });
const node = (id) => ({ id, name: `Name ${id}`, type: 'Actor' });

describe('ContentWarnings', () => {
  beforeEach(() => vi.clearAllMocks());

  it('lists the found warnings under their level, with what the cap left out', async () => {
    api.getContentWarnings.mockResolvedValue({
      warning_count: 9,
      checks: [
        check('missing_node', 'fix', [
          {
            edge_id: 'e',
            relationship_type: 'PART_OF',
            nodes: [node('a'), { id: 'gone', name: null, type: null }],
          },
        ]),
        check('unknown_node_type', 'fix', []),
        check('duplicate_name', 'review', [{ nodes: [node('b'), node('c')], node_count: 5 }], 8),
      ],
    });
    render(<ContentWarnings schema={{}} />);

    const fix = await screen.findByRole('region', { name: 'metamodel.warnings_level_fix' });
    const review = screen.getByRole('region', { name: 'metamodel.warnings_level_review' });
    expect(within(fix).getByRole('listitem').textContent).toContain('PART_OF');
    expect(within(fix).getByText('metamodel.warnings_missing_node')).toBeTruthy();
    expect(within(fix).queryByText(/unknown_node_type/)).toBeNull();
    expect(within(review).getByText('Name c')).toBeTruthy();
    expect(within(review).getByText(/warnings_more:3/)).toBeTruthy();
    expect(within(review).getByText(/warnings_more:7/)).toBeTruthy();
  });

  it('offers a retry when the check fails, and says so when nothing is found', async () => {
    api.getContentWarnings.mockRejectedValueOnce(new Error('down'));
    api.getContentWarnings.mockResolvedValueOnce({ warning_count: 0, checks: [] });
    render(<ContentWarnings schema={{}} />);

    fireEvent.click(await screen.findByText('metamodel.warnings_retry'));
    expect(await screen.findByText('metamodel.warnings_none')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
