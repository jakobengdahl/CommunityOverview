/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import NodeDetailDialog from './NodeDetailDialog';

vi.mock('../store/graphStore', () => ({
  default: () => ({
    getNodeColor: () => '#123456',
    schema: { node_types: { Document: { allows_attachments: true } } },
  }),
}));

vi.mock('../i18n', () => ({
  useI18n: () => ({ t: (key) => key }),
}));

// Stub the history view so the tab-selection invariant is tested without any
// API calls; its identity is enough to assert which tab is active.
vi.mock('./EntityHistoryView', () => ({
  default: ({ entityKind, entityId }) => (
    <div data-testid="entity-history" data-kind={entityKind} data-id={entityId} />
  ),
}));

// The panel has its own tests; here only its placement and the flag it gets.
vi.mock('./NodeAttachmentsPanel', () => ({
  default: ({ nodeId, typeAllowsAttachments }) => (
    <div
      data-testid="attachments-panel"
      data-id={nodeId}
      data-allowed={String(typeAllowsAttachments)}
    />
  ),
}));

const node = { id: 'n1', data: { type: 'Actor', name: 'Alice' } };

describe('NodeDetailDialog', () => {
  it('opens on the details tab by default (no history view rendered)', () => {
    render(<NodeDetailDialog node={node} onClose={vi.fn()} />);
    expect(screen.queryByTestId('entity-history')).toBeNull();
    expect(
      screen.getByRole('tab', { name: 'detail.tab_details' }).getAttribute('aria-selected')
    ).toBe('true');
  });

  it('opens directly on the history tab when initialView is "history"', () => {
    render(<NodeDetailDialog node={node} onClose={vi.fn()} initialView="history" />);
    const history = screen.getByTestId('entity-history');
    expect(history.getAttribute('data-kind')).toBe('node');
    expect(history.getAttribute('data-id')).toBe('n1');
    expect(
      screen.getByRole('tab', { name: 'history.view_history' }).getAttribute('aria-selected')
    ).toBe('true');
  });

  it('passes the schema allows_attachments flag of the node type to the panel', () => {
    const { rerender } = render(<NodeDetailDialog node={node} onClose={vi.fn()} />);
    const panel = screen.getByTestId('attachments-panel');
    expect(panel.getAttribute('data-id')).toBe('n1');
    expect(panel.getAttribute('data-allowed')).toBe('false');
    rerender(
      <NodeDetailDialog node={{ id: 'd1', data: { type: 'Document' } }} onClose={vi.fn()} />
    );
    expect(screen.getByTestId('attachments-panel').getAttribute('data-allowed')).toBe('true');
  });

  it('copies a link to the card it shows when a handler is given', () => {
    const onCopyLink = vi.fn();
    render(<NodeDetailDialog node={node} onClose={vi.fn()} onCopyLink={onCopyLink} />);
    fireEvent.click(screen.getByRole('button', { name: 'detail.copy_link' }));
    expect(onCopyLink).toHaveBeenCalledWith('n1');
  });

  it('shows the attachments panel on the details tab only', () => {
    render(<NodeDetailDialog node={node} onClose={vi.fn()} initialView="history" />);
    expect(screen.queryByTestId('attachments-panel')).toBeNull();
  });

  it('shows an Agent node its availability and error from the API', async () => {
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        agent: { availability: 'unavailable', error: { code: 'connector_not_found' } },
      }),
    });
    render(<NodeDetailDialog node={{ id: 'ag 1', data: { type: 'Agent' } }} onClose={vi.fn()} />);
    expect(await screen.findByRole('status')).toHaveTextContent(
      'agent_dialog.availability_unavailable: agent_dialog.error_connector_not_found'
    );
    expect(global.fetch).toHaveBeenCalledWith('/agents/modes?agent_id=ag%201', expect.anything());
  });
});

it('moves focus into the non-modal panel and restores it when closed', () => {
  const trigger = document.createElement('button');
  document.body.appendChild(trigger);
  trigger.focus();
  const { unmount } = render(<NodeDetailDialog node={node} onClose={vi.fn()} />);
  const panel = screen.getByRole('complementary');
  expect(document.activeElement).toBe(panel);
  expect(panel.hasAttribute('aria-modal')).toBe(false);
  unmount();
  expect(document.activeElement).toBe(trigger);
  trigger.remove();
});
