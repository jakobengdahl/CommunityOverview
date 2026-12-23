// covers: frontend/web/src/components/CreateNodeDialog.jsx
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';

import CreateNodeDialog from '../src/components/CreateNodeDialog';
import useGraphStore from '../src/store/graphStore';
import * as api from '../src/services/api';

vi.mock('../src/services/api', () => ({
  getSubtypes: vi.fn().mockResolvedValue({ subtypes: {} }),
  getTypeConventions: vi.fn().mockResolvedValue({ node_types: [] }),
  addNodes: vi.fn(),
}));

function submitName(name) {
  fireEvent.change(screen.getByLabelText('Name *'), { target: { name: 'name', value: name } });
  fireEvent.submit(screen.getByLabelText('Name *').closest('form'));
}

describe('CreateNodeDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.spyOn(console, 'error').mockImplementation(() => {});
    useGraphStore.setState({ schema: { node_types: { Actor: { fields: [] } } } });
  });

  // The dialog hands the node to its owner instead of persisting it itself:
  // only the owner can tell whether the session it was opened in is still the
  // one to draw the created node into.
  it('hands the node to onSave to persist, then closes', async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    const onClose = vi.fn();
    render(<CreateNodeDialog nodeType="Actor" onClose={onClose} onSave={onSave} />);

    submitName('  Acme  ');

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(onSave).toHaveBeenCalledTimes(1);
    expect(onSave).toHaveBeenCalledWith(
      expect.objectContaining({ name: 'Acme', type: 'Actor', tags: [], aliases: [] })
    );
    expect(api.addNodes).not.toHaveBeenCalled();
  });

  it('folds optional fields while keeping them available', () => {
    render(<CreateNodeDialog nodeType="Actor" onClose={vi.fn()} onSave={vi.fn()} />);

    const details = screen.getByText('Optional fields').closest('details');
    expect(details.open).toBe(false);
    expect(within(details).getByLabelText('Description')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Optional fields'));
    expect(details.open).toBe(true);
  });

  it('starts with the search text as the editable node name', () => {
    render(
      <CreateNodeDialog nodeType="Actor" initialName="Water" onClose={vi.fn()} onSave={vi.fn()} />
    );
    expect(screen.getByLabelText('Name *').value).toBe('Water');
  });

  it('stays open and shows the error when saving fails', async () => {
    const onSave = vi.fn().mockRejectedValue(new Error('Server said no'));
    const onClose = vi.fn();
    render(<CreateNodeDialog nodeType="Actor" onClose={onClose} onSave={onSave} />);

    submitName('Acme');

    expect(await screen.findByText('Server said no')).toBeTruthy();
    expect(onClose).not.toHaveBeenCalled();
  });

  // A failed save must leave the form usable, or the user cannot retry
  // without closing the dialog and retyping everything.
  it('re-enables the submit button after a failed save so the user can retry', async () => {
    const onSave = vi
      .fn()
      .mockRejectedValueOnce(new Error('Server said no'))
      .mockResolvedValueOnce(true);
    const onClose = vi.fn();
    render(<CreateNodeDialog nodeType="Actor" onClose={onClose} onSave={onSave} />);

    submitName('Acme');

    await screen.findByText('Server said no');
    const submit = screen.getByRole('button', { name: 'Create Actor' });
    expect(submit.disabled).toBe(false);

    fireEvent.click(submit);
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(onSave).toHaveBeenCalledTimes(2);
  });

  it('passes the subtypes entered in the form on to onSave', async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    render(<CreateNodeDialog nodeType="Actor" onClose={vi.fn()} onSave={onSave} />);

    const subtypeInput = screen.getByPlaceholderText('Type to add...');
    fireEvent.change(subtypeInput, { target: { value: 'Agency' } });
    fireEvent.keyDown(subtypeInput, { key: 'Enter' });
    await screen.findByLabelText('Remove Agency');

    submitName('Acme');

    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave.mock.calls[0][0].subtypes).toEqual(['Agency']);
  });

  it('shows the generated hints for the chosen type, and none when there are none', async () => {
    api.getTypeConventions.mockResolvedValueOnce({
      node_types: [
        {
          node_type: 'Actor',
          hints: [
            {
              kind: 'relationship',
              direction: 'outgoing',
              relationship_type: 'BELONGS_TO',
              other_type: 'Initiative',
              share: 0.667,
            },
            { kind: 'subtypes', subtypes: [{ subtype: 'Agency', count: 2 }] },
            {
              kind: 'name_pattern',
              pattern: 'acronym_dash_name',
              share: 0.667,
              example: 'SCB - Statistics Sweden',
            },
          ],
        },
      ],
    });
    const { unmount } = render(
      <CreateNodeDialog nodeType="Actor" onClose={vi.fn()} onSave={vi.fn()} />
    );

    const items = within(await screen.findByRole('region')).getAllByRole('listitem');
    expect(api.getTypeConventions).toHaveBeenCalledWith('Actor');
    expect(items).toHaveLength(3);
    expect(items[0].textContent).toContain('BELONGS_TO');
    expect(items[0].textContent).toContain('67');
    expect(items[1].textContent).toContain('Agency');
    expect(items[2].textContent).toContain('SCB - Statistics Sweden');
    unmount();

    render(<CreateNodeDialog nodeType="Actor" onClose={vi.fn()} onSave={vi.fn()} />);
    await waitFor(() => expect(api.getTypeConventions).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole('region')).toBeNull();
  });

  it('lists authored rules before generated hints and lets them fill the list', async () => {
    const generated = { kind: 'subtypes', subtypes: [{ subtype: 'Agency', count: 2 }] };
    api.getTypeConventions.mockResolvedValueOnce({
      node_types: [
        {
          node_type: 'Actor',
          authored: { avoid: ['No personal names'], naming: ['Acronym - full name'] },
          hints: [generated],
        },
      ],
    });
    const { unmount } = render(
      <CreateNodeDialog nodeType="Actor" onClose={vi.fn()} onSave={vi.fn()} />
    );

    const items = within(await screen.findByRole('region')).getAllByRole('listitem');
    expect(items.map((item) => item.textContent)).toEqual([
      expect.stringContaining('Acronym - full name'),
      expect.stringContaining('No personal names'),
      expect.stringContaining('Agency'),
    ]);
    unmount();

    const rules = Array.from({ length: 7 }, (_, i) => `rule ${i}`);
    api.getTypeConventions.mockResolvedValueOnce({
      node_types: [{ node_type: 'Actor', authored: { quality: rules }, hints: [generated] }],
    });
    render(<CreateNodeDialog nodeType="Actor" onClose={vi.fn()} onSave={vi.fn()} />);

    const capped = within(await screen.findByRole('region')).getAllByRole('listitem');
    expect(capped.map((item) => item.textContent)).toEqual(
      rules.slice(0, 6).map((rule) => expect.stringContaining(rule))
    );
  });
});
