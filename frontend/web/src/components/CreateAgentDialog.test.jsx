/**
 * @vitest-environment jsdom
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import CreateAgentDialog from './CreateAgentDialog';
import {
  addNodes,
  setActiveSessionForRequests,
  setSessionStaged,
  updateNode,
} from '../services/api';
import { SESSION_ID_HEADER } from '../services/stagedSessionHeader';
import en from '../i18n/en.json';
import { expectAllKeysResolved, missingKeys } from '../test/strictI18n';

vi.mock('../i18n', async () => (await import('../test/strictI18n')).strictI18nModule);

vi.mock('../store/graphStore', () => ({
  default: (selector) =>
    selector({
      schema: { node_types: { Actor: {}, Initiative: {}, EventSubscription: {}, Agent: {} } },
    }),
}));

const NOW = 1_700_000_000_000;
const PREFIX = `agent-${NOW.toString(36)}`;
const d = en.agent_dialog;

beforeEach(() => {
  missingKeys.length = 0;
  vi.spyOn(Date, 'now').mockReturnValue(NOW);
  global.fetch = vi.fn().mockImplementation(async (url) => ({
    ok: true,
    json: async () =>
      url.includes('/agents/modes')
        ? { built_in: [{ id: 'helper', name: 'Helper' }], external_connectors: [] }
        : [
            { id: 'GRAPH', description: 'Graph tools' },
            { id: 'WEB', description: 'Web search' },
          ],
  }));
  vi.spyOn(window, 'alert').mockImplementation(() => {});
});

afterEach(() => {
  vi.restoreAllMocks();
  // Every t() call, including placeholders and alert messages, resolved.
  expectAllKeysResolved();
});

const typeInto = (label, value) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe('CreateAgentDialog', () => {
  it('builds an Agent and its EventSubscription whose loop guard matches the agent origin', async () => {
    const onSave = vi.fn();
    const onClose = vi.fn();
    render(<CreateAgentDialog onClose={onClose} onSave={onSave} />);

    // GRAPH is preselected once integrations load; WEB is added on top.
    expect(await screen.findByRole('checkbox', { name: /GRAPH/ })).toBeChecked();
    fireEvent.click(screen.getByRole('checkbox', { name: /WEB/ }));

    typeInto(d.name_label, ' Enricher ');
    typeInto(d.aliases_label, 'enr, , bot');
    typeInto(d.task_prompt_label, ' Enrich new initiatives ');
    expect(screen.queryByRole('checkbox', { name: 'Agent' })).toBeNull();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Initiative' }));
    fireEvent.click(screen.getByRole('checkbox', { name: d.op_update }));
    fireEvent.click(screen.getByRole('checkbox', { name: d.op_delete }));
    typeInto(d.keywords_label, 'ai, data ,');
    fireEvent.click(screen.getByRole('button', { name: d.submit }));

    const agentId = `${PREFIX}-node`;
    const subscriptionId = `${PREFIX}-subscription`;
    expect(onSave).toHaveBeenCalledTimes(1);
    expect(onSave.mock.calls[0][0]).toEqual({
      nodes: [
        {
          id: subscriptionId,
          name: 'Enricher - Subscription',
          type: 'EventSubscription',
          description: 'Event subscription for agent: Enricher',
          summary: 'Listens to create, delete events',
          metadata: {
            filters: {
              target: { entity_kind: 'node', node_types: ['Initiative'] },
              operations: ['create', 'delete'],
              keywords: { any: ['ai', 'data'] },
            },
            delivery: {
              webhook_url: `internal://agent/${agentId}`,
              // The runtime writes as `agent:<node id>` (EventOrigin.agent) and
              // the dispatcher compares origins exactly.
              ignore_origins: [`agent:${agentId}`],
              ignore_session_ids: [],
            },
          },
        },
        {
          id: agentId,
          name: 'Enricher',
          type: 'Agent',
          description: 'AI agent: Enricher',
          summary: 'MCP agent with 2 integration(s)',
          aliases: ['enr', 'bot'],
          metadata: {
            subscription_id: subscriptionId,
            agent_mode: 'manual',
            enabled: true,
            prompts: { task_prompt: 'Enrich new initiatives' },
            mcp_integration_ids: ['GRAPH', 'WEB'],
            stringency: 'follow_conventions',
          },
        },
      ],
      edges: [{ source: agentId, target: subscriptionId, type: 'RELATES_TO' }],
    });
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('saves a configured built-in without a manual prompt', async () => {
    window.history.replaceState({}, '', '/prefix/web/');
    const onSave = vi.fn();
    render(<CreateAgentDialog onClose={vi.fn()} onSave={onSave} />);
    typeInto(d.name_label, 'Helper');
    typeInto(d.mode_label, 'built_in');
    await screen.findByRole('option', { name: 'Helper' });
    expect(global.fetch).toHaveBeenCalledWith('/prefix/agents/modes', expect.anything());
    expect(global.fetch).toHaveBeenCalledWith('/prefix/agents/integrations');
    const stepNumbers = [...document.querySelectorAll('.agent-step-number')].map(
      (el) => el.textContent
    );
    expect(stepNumbers).toEqual(['1', '2']);
    window.history.replaceState({}, '', '/');
    typeInto(d.built_in_label, 'helper');
    fireEvent.click(screen.getByRole('button', { name: d.submit }));
    expect(onSave.mock.calls[0][0].nodes[1].metadata).toMatchObject({
      agent_mode: 'built_in',
      built_in_id: 'helper',
    });
  });

  it.each(['create', 'edit'])(
    'validates external references and shows REST errors on %s',
    async (action) => {
      const onClose = vi.fn();
      global.fetch.mockImplementation(async (url, options) =>
        options?.method
          ? {
              ok: false,
              status: 422,
              json: async () => ({
                detail: { message: 'Invalid connector', agent_mode_error: 'connector_not_found' },
              }),
            }
          : { ok: true, json: async () => (url.includes('/agents/modes') ? { built_in: [] } : []) }
      );
      const onSave = vi.fn((data) =>
        action === 'create'
          ? addNodes(data.nodes, data.edges)
          : updateNode(data.agentId, data.agentUpdates)
      );
      const initialData =
        action === 'edit' ? { agent: { id: 'existing', name: 'Remote', metadata: {} } } : undefined;
      render(<CreateAgentDialog onClose={onClose} onSave={onSave} initialData={initialData} />);
      typeInto(d.name_label, 'Remote');
      typeInto(d.mode_label, 'external');
      typeInto(d.connector_label, 'bridge');
      typeInto(d.secret_ref_label, 'secret://other/name');
      fireEvent.click(
        screen.getByRole('button', { name: action === 'edit' ? d.submit_edit : d.submit })
      );
      expect(screen.getByText(d.error_external_config_invalid)).toBeInTheDocument();
      expect(onSave).not.toHaveBeenCalled();
      typeInto(d.secret_ref_label, 'secret://bridge/name');
      fireEvent.click(
        screen.getByRole('button', { name: action === 'edit' ? d.submit_edit : d.submit })
      );
      expect(await screen.findByText(d.error_connector_not_found)).toBeInTheDocument();
      // A refusal without a mode code still shows the server's reason inline,
      // inside a translated message.
      global.fetch.mockResolvedValue({
        ok: false,
        status: 400,
        json: async () => ({ detail: 'Server reason' }),
      });
      fireEvent.click(
        screen.getByRole('button', { name: action === 'edit' ? d.submit_edit : d.submit })
      );
      expect(await screen.findByRole('alert')).toHaveTextContent(
        d.error_save_rejected.replace('{detail}', 'Server reason')
      );
      expect(
        (action === 'edit'
          ? onSave.mock.calls[0][0].agentUpdates
          : onSave.mock.calls[0][0].nodes[1]
        ).metadata.external
      ).toEqual({
        connector_id: 'bridge',
        secret_ref: 'secret://bridge/name',
      });
      expect(onClose).not.toHaveBeenCalled();
    }
  );

  it('shows availability for an unavailable existing agent, read in the staged session', async () => {
    setActiveSessionForRequests('staged-1');
    setSessionStaged('staged-1', true);
    global.fetch.mockImplementation(async (url) => ({
      ok: true,
      json: async () =>
        url.includes('/agents/modes')
          ? {
              built_in: [],
              agent: { availability: 'unavailable', error: { code: 'built_in_not_found' } },
            }
          : [],
    }));
    render(
      <CreateAgentDialog
        onClose={vi.fn()}
        onSave={vi.fn()}
        initialData={{
          agent: {
            id: 'a',
            name: 'Old',
            metadata: { agent_mode: 'built_in', built_in_id: 'removed' },
          },
        }}
      />
    );
    expect(await screen.findByRole('status')).toHaveTextContent(d.error_built_in_not_found);
    expect(screen.getByLabelText(d.built_in_label)).toHaveValue('removed');
    const [, options] = global.fetch.mock.calls.find(([url]) => url.includes('/agents/modes'));
    expect(options.headers[SESSION_ID_HEADER]).toBe('staged-1');
    setSessionStaged('staged-1', false);
    setActiveSessionForRequests(null);
  });

  it.each([
    ['bridge', 'secret://bridge/name', true],
    ['bridge-two', 'secret://bridge-two/key12-alt', true],
    ['Bridge_1', 'secret://Bridge_1/name', false],
    ['bridge', 'secret://bridge/MixedCase', false],
    ['bridge', 'secret://bridge/name_x', false],
    ['bridge', 'secret://bridge/name123', false],
    ['bridge', 'secret://bridge/name ', false],
  ])('submits %s + %j only when the server grammar accepts it', (connector, ref, accepted) => {
    const onSave = vi.fn();
    render(<CreateAgentDialog onClose={vi.fn()} onSave={onSave} />);
    typeInto(d.name_label, 'Remote');
    typeInto(d.mode_label, 'external');
    typeInto(d.connector_label, connector);
    typeInto(d.secret_ref_label, ref);
    // No input filter beyond the grammar: what is typed stays in the fields.
    expect(screen.getByLabelText(d.connector_label)).toHaveValue(connector);
    expect(screen.getByLabelText(d.secret_ref_label)).toHaveValue(ref);
    fireEvent.click(screen.getByRole('button', { name: d.submit }));
    expect(onSave).toHaveBeenCalledTimes(accepted ? 1 : 0);
  });

  it('prefills a stored external pair only when the server grammar accepts it', () => {
    const external = (secret_ref) => ({
      agent: {
        id: 'a',
        metadata: { agent_mode: 'external', external: { connector_id: 'bridge', secret_ref } },
      },
    });
    const { rerender } = render(
      <CreateAgentDialog
        onClose={vi.fn()}
        onSave={vi.fn()}
        initialData={external('RawValueNotAReference')}
      />
    );
    expect(screen.getByLabelText(d.connector_label)).toHaveValue('');
    expect(screen.getByLabelText(d.secret_ref_label)).toHaveValue('');
    rerender(
      <CreateAgentDialog
        onClose={vi.fn()}
        onSave={vi.fn()}
        initialData={external('secret://bridge/name')}
      />
    );
    expect(screen.getByLabelText(d.secret_ref_label)).toHaveValue('secret://bridge/name');
  });

  it('shows adding without asking as off, and not switchable, from the start', async () => {
    render(<CreateAgentDialog onClose={vi.fn()} onSave={vi.fn()} />);
    await screen.findByRole('checkbox', { name: /GRAPH/ });
    const autoAdd = screen.getByRole('switch', { name: d.add_without_asking });
    expect(autoAdd).toHaveAttribute('aria-checked', 'false');
    expect(autoAdd).toBeDisabled();
  });

  it('names every helper agent surface a helper agent, in both languages', async () => {
    const sv = (await import('../i18n/sv.json')).default;
    for (const [dict, word] of [
      [en, /helper agent/i],
      [sv, /hjälpagent/i],
    ]) {
      for (const section of ['agent_dialog', 'agent_runs', 'agent_proposals']) {
        for (const value of Object.values(dict[section])) {
          if (/\bagent/i.test(value)) expect(value).toMatch(word);
        }
      }
    }
  });

  it('titles the dialog for creating, and for editing when given an agent', async () => {
    const { unmount } = render(<CreateAgentDialog onClose={vi.fn()} onSave={vi.fn()} />);
    await screen.findByRole('checkbox', { name: /GRAPH/ });
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent(d.title);
    unmount();

    render(
      <CreateAgentDialog
        onClose={vi.fn()}
        onSave={vi.fn()}
        initialData={{
          agent: { id: 'a1', name: 'Old', aliases: [], metadata: { subscription_id: 's1' } },
          subscription: { id: 's1', metadata: { filters: {}, delivery: {} } },
        }}
      />
    );
    await screen.findByRole('checkbox', { name: /GRAPH/ });
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent(d.title_edit);
  });

  it('says no integrations are configured and saves an agent with none', async () => {
    global.fetch.mockResolvedValue({ ok: true, json: async () => [] });
    const onSave = vi.fn();
    render(<CreateAgentDialog onClose={vi.fn()} onSave={onSave} />);

    expect(await screen.findByText(d.integrations_empty)).toBeInTheDocument();
    typeInto(d.name_label, 'Lone');
    typeInto(d.task_prompt_label, 'Do it');
    fireEvent.click(screen.getByRole('button', { name: d.submit }));

    const agent = onSave.mock.calls[0][0].nodes[1];
    expect(agent.summary).toBe('MCP agent with 0 integration(s)');
    expect(agent.metadata.mcp_integration_ids).toEqual([]);
  });

  it('shows the translated placeholder on every free-text field', async () => {
    render(<CreateAgentDialog onClose={vi.fn()} onSave={vi.fn()} />);
    await screen.findByRole('checkbox', { name: /GRAPH/ });
    for (const field of ['name', 'description', 'aliases', 'task_prompt', 'keywords']) {
      expect(screen.getByLabelText(d[`${field}_label`])).toHaveAttribute(
        'placeholder',
        d[`${field}_placeholder`]
      );
    }
  });

  it('falls back to "AI agent: <name>" for a whitespace-only description', async () => {
    const onSave = vi.fn();
    render(<CreateAgentDialog onClose={vi.fn()} onSave={onSave} />);
    await screen.findByRole('checkbox', { name: /GRAPH/ });

    typeInto(d.name_label, ' Enricher ');
    typeInto(d.description_label, ' \n\t ');
    typeInto(d.task_prompt_label, 'Do it');
    fireEvent.click(screen.getByRole('button', { name: d.submit }));

    expect(onSave.mock.calls[0][0].nodes[1].description).toBe('AI agent: Enricher');
  });

  it('refuses a blank name or task prompt without saving', async () => {
    const onSave = vi.fn();
    const { container } = render(<CreateAgentDialog onClose={vi.fn()} onSave={onSave} />);
    await screen.findByRole('checkbox', { name: /GRAPH/ });
    const form = container.querySelector('form');

    typeInto(d.name_label, '   ');
    typeInto(d.task_prompt_label, 'Do it');
    fireEvent.submit(form);
    expect(window.alert).toHaveBeenLastCalledWith(d.name_required);

    typeInto(d.name_label, 'Agent');
    typeInto(d.task_prompt_label, '  ');
    fireEvent.submit(form);
    expect(window.alert).toHaveBeenLastCalledWith(d.task_prompt_required);
    expect(onSave).not.toHaveBeenCalled();
  });

  // The backend keeps 185 characters so "<name> - Subscription" stays within
  // the 200-character Node.name limit.
  it('accepts a 185-character name, whose subscription name fits in 200 characters', async () => {
    const onSave = vi.fn();
    render(<CreateAgentDialog onClose={vi.fn()} onSave={onSave} />);
    await screen.findByRole('checkbox', { name: /GRAPH/ });
    expect(screen.getByLabelText(d.name_label)).toHaveAttribute('maxLength', '185');

    typeInto(d.name_label, 'n'.repeat(185));
    typeInto(d.task_prompt_label, 'Do it');
    fireEvent.click(screen.getByRole('button', { name: d.submit }));

    expect(window.alert).not.toHaveBeenCalled();
    const [subscription, agent] = onSave.mock.calls[0][0].nodes;
    expect(agent.name).toHaveLength(185);
    expect(subscription.name).toHaveLength(200);
  });

  it('measures the cap on the trimmed name', async () => {
    const onSave = vi.fn();
    render(<CreateAgentDialog onClose={vi.fn()} onSave={onSave} />);
    await screen.findByRole('checkbox', { name: /GRAPH/ });

    typeInto(d.name_label, `  ${'n'.repeat(185)}  `);
    typeInto(d.task_prompt_label, 'Do it');
    fireEvent.click(screen.getByRole('button', { name: d.submit }));

    expect(window.alert).not.toHaveBeenCalled();
    expect(onSave.mock.calls[0][0].nodes[1].name).toHaveLength(185);
  });

  it('refuses a 186-character name instead of sending a create the backend rejects', async () => {
    const onSave = vi.fn();
    const onClose = vi.fn();
    render(<CreateAgentDialog onClose={onClose} onSave={onSave} />);
    await screen.findByRole('checkbox', { name: /GRAPH/ });

    // jsdom does not apply maxLength to a scripted value, as a browser would
    // not to an initial or pasted-over value; the submit check still holds.
    typeInto(d.name_label, 'n'.repeat(186));
    typeInto(d.task_prompt_label, 'Do it');
    fireEvent.click(screen.getByRole('button', { name: d.submit }));

    expect(window.alert).toHaveBeenCalledWith(d.name_too_long.replace('{max}', '185'));
    expect(onSave).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });

  it('refuses a 186-character name when editing too', async () => {
    const onSave = vi.fn();
    render(
      <CreateAgentDialog
        onClose={vi.fn()}
        onSave={onSave}
        initialData={{
          agent: { id: 'a1', name: 'Old', aliases: [], metadata: { subscription_id: 's1' } },
          subscription: { id: 's1', metadata: { filters: {}, delivery: {} } },
        }}
      />
    );
    await screen.findByRole('checkbox', { name: /GRAPH/ });

    typeInto(d.name_label, 'n'.repeat(186));
    typeInto(d.task_prompt_label, 'Do it');
    fireEvent.click(screen.getByRole('button', { name: d.submit_edit }));

    expect(window.alert).toHaveBeenCalledWith(d.name_too_long.replace('{max}', '185'));
    expect(onSave).not.toHaveBeenCalled();
  });

  it('keeps the subscription link and delivery when editing, and drops the legacy agent key', async () => {
    const onSave = vi.fn();
    render(
      <CreateAgentDialog
        onClose={vi.fn()}
        onSave={onSave}
        onViewRuns={vi.fn()}
        onViewProposals={vi.fn()}
        initialData={{
          agent: {
            id: 'a1',
            name: ' Old ',
            aliases: [],
            metadata: {
              subscription_id: 's1',
              agent: { enabled: false, task_prompt: 'legacy prompt', mcp_integrations: ['WEB'] },
            },
          },
          subscription: {
            id: 's1',
            metadata: {
              filters: { target: { node_types: ['Actor'] }, operations: ['update'] },
              delivery: {
                webhook_url: 'internal://agent/a1',
                ignore_origins: ['agent:a1'],
                ignore_session_ids: ['sess'],
              },
            },
          },
        }}
      />
    );
    await screen.findByRole('checkbox', { name: /GRAPH/ });
    // The agent's action buttons are translated, not raw keys.
    expect(screen.getByRole('button', { name: en.agent_runs.view_runs })).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: en.agent_proposals.view_proposals })
    ).toBeInTheDocument();
    expect(screen.getByLabelText(d.task_prompt_label)).toHaveValue('legacy prompt');
    fireEvent.click(screen.getByRole('button', { name: d.submit_edit }));

    const saved = onSave.mock.calls[0][0];
    expect(saved.agentId).toBe('a1');
    expect(saved.subscriptionId).toBe('s1');
    expect(saved.agentUpdates.name).toBe('Old');
    expect(saved.subscriptionUpdates.name).toBe('Old - Subscription');
    expect(saved.subscriptionUpdates.description).toBe('Event subscription for agent: Old');
    expect(saved.agentUpdates.metadata).toEqual({
      subscription_id: 's1',
      agent_mode: 'manual',
      enabled: false,
      prompts: { task_prompt: 'legacy prompt' },
      mcp_integration_ids: ['WEB'],
      agent: undefined,
    });
    expect(saved.subscriptionUpdates.metadata).toEqual({
      filters: {
        target: { entity_kind: 'node', node_types: ['Actor'] },
        operations: ['update'],
        keywords: { any: [] },
      },
      delivery: {
        webhook_url: 'internal://agent/a1',
        ignore_origins: ['agent:a1'],
        ignore_session_ids: ['sess'],
      },
    });
  });

  const editUiAgent = async (
    delivery,
    { agentId = 'p-node', subscriptionId = 'p-subscription' } = {}
  ) => {
    const onSave = vi.fn();
    render(
      <CreateAgentDialog
        onClose={vi.fn()}
        onSave={onSave}
        initialData={{
          agent: {
            id: agentId,
            name: 'P',
            aliases: [],
            metadata: { subscription_id: subscriptionId, prompts: { task_prompt: 'Do it' } },
          },
          subscription: {
            id: subscriptionId,
            metadata: { filters: { operations: ['create'] }, delivery },
          },
        }}
      />
    );
    await screen.findByRole('checkbox', { name: /GRAPH/ });
    fireEvent.click(screen.getByRole('button', { name: d.submit_edit }));
    return onSave.mock.calls[0][0].subscriptionUpdates.metadata.delivery;
  };

  it.each([
    [['agent:p'], ['agent:p-node']],
    [
      ['agent:p', 'external-change'],
      ['agent:p-node', 'external-change'],
    ],
    [['agent:p', 'agent:p-node'], ['agent:p-node']],
    [
      ['agent:p', 'agent:p-other'],
      ['agent:p-node', 'agent:p-other'],
    ],
  ])(
    'saving an agent stored with the legacy loop guard %j persists the node-id form',
    async (stored, saved) => {
      const delivery = await editUiAgent({
        webhook_url: 'internal://agent/p',
        ignore_origins: stored,
        ignore_session_ids: [],
      });

      expect(delivery).toEqual({
        webhook_url: 'internal://agent/p-node',
        ignore_origins: saved,
        ignore_session_ids: [],
      });
    }
  );

  it('saves a correctly formed agent delivery unchanged', async () => {
    const stored = {
      webhook_url: 'internal://agent/p-node',
      ignore_origins: ['agent:p-node'],
      ignore_session_ids: ['sess'],
    };
    expect(await editUiAgent(stored)).toEqual(stored);
  });

  it('keeps an external webhook URL while healing the legacy loop guard', async () => {
    const delivery = await editUiAgent({
      webhook_url: 'https://hooks.example.org/agent/p',
      ignore_origins: ['agent:p'],
      ignore_session_ids: [],
    });

    expect(delivery).toEqual({
      webhook_url: 'https://hooks.example.org/agent/p',
      ignore_origins: ['agent:p-node'],
      ignore_session_ids: [],
    });
  });

  it.each([
    ['p', 'p-subscription'],
    ['pxnode', 'p-subscription'],
    ['p-node', 'other-subscription'],
  ])(
    'leaves agent:p alone for agent %s with subscription %s, outside the dialog naming',
    async (agentId, subscriptionId) => {
      const delivery = await editUiAgent(
        { webhook_url: 'https://hooks.example.org/x', ignore_origins: ['agent:p'] },
        { agentId, subscriptionId }
      );

      expect(delivery.ignore_origins).toEqual(['agent:p']);
    }
  );

  it('saves a paired agent whose delivery has no ignore_origins without adding one', async () => {
    expect(
      await editUiAgent({ webhook_url: 'internal://agent/p', ignore_session_ids: [] })
    ).toEqual({ webhook_url: 'internal://agent/p-node', ignore_session_ids: [] });
  });

  it('leaves the origins of a paired agent without the legacy entry untouched', async () => {
    const delivery = await editUiAgent({
      webhook_url: 'internal://agent/p-node',
      ignore_origins: ['x', 'x'],
    });

    expect(delivery.ignore_origins).toEqual(['x', 'x']);
  });

  it('does not heal on an origin that only shares the legacy prefix', async () => {
    // Listed twice: healing would also de-duplicate, so a wrongly entered
    // heal shows even though no entry equals agent:p.
    const delivery = await editUiAgent({
      webhook_url: 'internal://agent/p-node',
      ignore_origins: ['agent:p-other', 'agent:p-other'],
    });

    expect(delivery.ignore_origins).toEqual(['agent:p-other', 'agent:p-other']);
  });

  const stored = (metadata) => ({
    agent: { id: 'a', name: 'A', metadata: { prompts: { task_prompt: 'x' }, ...metadata } },
  });
  it.each([
    [{}, undefined, ''],
    [{ stringency: 'strict' }, 'strict', 'strict'],
  ])('keeps the stringency an edited agent has (%o)', async (metadata, saved, shown) => {
    const onSave = vi.fn();
    render(<CreateAgentDialog onClose={vi.fn()} onSave={onSave} initialData={stored(metadata)} />);
    expect(screen.getByLabelText(d.stringency_label)).toHaveValue(shown);
    // Without an assistant there is nobody to suggest a level.
    expect(screen.queryByRole('button', { name: d.stringency_suggest })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: d.submit_edit }));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(onSave.mock.calls[0][0].agentUpdates.metadata.stringency).toBe(saved);
  });

  it('has a level for the agents that run here, and suggests one from a prompt only', () => {
    render(<CreateAgentDialog onClose={vi.fn()} onSave={vi.fn()} llmAvailable />);
    const shown = (mode) => {
      typeInto(d.mode_label, mode);
      return [
        screen.queryByLabelText(d.stringency_label),
        screen.queryByRole('button', { name: d.stringency_suggest }),
      ].map(Boolean);
    };
    expect(shown('built_in')).toEqual([true, false]);
    expect(shown('external')).toEqual([false, false]);
    expect(shown('manual')).toEqual([true, true]);
  });

  it('changes the form only when a suggested level is accepted', async () => {
    const answers = global.fetch.getMockImplementation();
    let fail = true;
    global.fetch.mockImplementation(async (url, options) => {
      if (!url.includes('/agent-stringency')) return answers(url);
      expect(JSON.parse(options.body)).toEqual({ task_prompt: 'Tidy up' });
      const body = { level: 'strict', prompt_addition: 'Check names.' };
      return fail
        ? { ok: false, status: 502, json: async () => ({ detail: 'x' }) }
        : { ok: true, status: 200, json: async () => body };
    });
    const onSave = vi.fn();
    render(<CreateAgentDialog onClose={vi.fn()} onSave={onSave} llmAvailable />);
    const suggest = screen.getByRole('button', { name: d.stringency_suggest });
    expect(suggest).toBeDisabled();
    typeInto(d.name_label, 'A');
    typeInto(d.task_prompt_label, 'Tidy up');
    fireEvent.click(suggest);
    expect(await screen.findByText(d.stringency_suggest_failed)).toBeInTheDocument();

    fail = false;
    fireEvent.click(suggest);
    fireEvent.click(await screen.findByRole('button', { name: d.stringency_dismiss }));
    expect(screen.getByLabelText(d.stringency_label)).toHaveValue('follow_conventions');
    expect(screen.getByLabelText(d.task_prompt_label)).toHaveValue('Tidy up');

    fireEvent.click(suggest);
    fireEvent.click(await screen.findByRole('button', { name: d.stringency_use }));
    expect(screen.getByLabelText(d.stringency_label)).toHaveValue('strict');
    expect(screen.getByLabelText(d.task_prompt_label)).toHaveValue('Tidy up\n\nCheck names.');
    expect(onSave).not.toHaveBeenCalled();
  });
});
