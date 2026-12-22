/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, vi } from 'vitest';
import { render, fireEvent } from '@testing-library/react';
import SessionActivityList from './SessionActivityList';

const at = '2026-12-22T10:00:00Z';

describe('SessionActivityList', () => {
  it('marks the node a row is about, and only rows about one node on the canvas', () => {
    const onSelectNode = vi.fn();
    render(
      <SessionActivityList
        records={[
          { id: 'r1', op: 'node_moved', actor: 'c1', affected: { id: 'n1' }, occurred_at: at },
          { id: 'r2', op: 'node_moved', actor: 'c1', affected: { id: 'gone' }, occurred_at: at },
          { id: 'r3', op: 'annotation_deleted', actor: 'c1', before: {}, occurred_at: at },
        ]}
        currentClientId="c1"
        nodesById={{ n1: { id: 'n1', name: 'Harbour City' } }}
        onSelectNode={onSelectNode}
      />
    );
    const targets = document.querySelectorAll('.activity-timeline-target');
    expect(targets).toHaveLength(1);
    fireEvent.click(targets[0]);
    expect(onSelectNode).toHaveBeenCalledWith('n1');
  });
});
