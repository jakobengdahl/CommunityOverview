/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, within } from '@testing-library/react';
import ContentWarnings, { MAX_SELECTED } from './ContentWarnings';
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
        check('relationship_rule', 'fix', [
          {
            edge_id: 'e',
            relationship_type: 'PART_OF',
            nodes: [node('a'), node('d')],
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
    expect(within(fix).queryByText(/unknown_node_type/)).toBeNull();
    expect(within(review).getByText('Name c')).toBeTruthy();
    expect(within(review).getByText(/warnings_more:3/)).toBeTruthy();
    expect(within(review).getByText(/warnings_more:7/)).toBeTruthy();
    // Nobody to hand them to, so nothing to pick.
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('offers a retry when the check fails, and says so when nothing is found', async () => {
    api.getContentWarnings.mockRejectedValueOnce(new Error('down'));
    api.getContentWarnings.mockResolvedValueOnce({ warning_count: 0, checks: [] });
    render(<ContentWarnings schema={{}} />);

    fireEvent.click(await screen.findByText('metamodel.warnings_retry'));
    expect(await screen.findByText('metamodel.warnings_none')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('hands the picked warnings over by id, at most the maximum', async () => {
    const items = Array.from({ length: MAX_SELECTED + 1 }, (_, i) => ({ nodes: [node(`n${i}`)] }));
    api.getContentWarnings.mockResolvedValue({
      warning_count: items.length,
      checks: [check('no_connections', 'fix', items)],
    });
    const onSuggestFixes = vi.fn();
    render(<ContentWarnings schema={{}} onSuggestFixes={onSuggestFixes} />);
    const boxes = await screen.findAllByRole('checkbox');
    const button = screen.getByRole('button');
    expect(button.disabled).toBe(true);

    boxes.slice(0, MAX_SELECTED).forEach((box) => fireEvent.click(box));
    expect(boxes.at(-1).disabled).toBe(true);
    boxes.slice(1, MAX_SELECTED).forEach((box) => fireEvent.click(box));
    fireEvent.click(button);

    const { content, llmContent } = onSuggestFixes.mock.calls[0][0];
    expect(content).toContain('Name n0');
    expect(JSON.parse(llmContent.split('\n')[1])).toEqual([
      { warning: 'no_connections', node_ids: ['n0'] },
    ]);
  });
});
