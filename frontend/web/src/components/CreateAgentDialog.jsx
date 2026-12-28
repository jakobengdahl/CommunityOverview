import { useState, useEffect, useId, useRef } from 'react';
import useGraphStore from '../store/graphStore';
import { useI18n } from '../i18n';
import { useEscapeToClose } from '../hooks/useEscapeToClose';
import { getAgentModes, getPathRoot } from '../services/api';
import AgentStringency, { DEFAULT_STRINGENCY } from './AgentStringency';
import AgentAvailability, { MODE_ERRORS } from './AgentAvailability';
import './CreateSubscriptionDialog.css'; // Reuse the same styles

// The backend caps an agent name at 185 so "<name> - Subscription" fits the
// 200-character Node.name limit; a longer name fails the whole create.
const AGENT_NAME_MAX_LENGTH = 185;
// The server's rule (backend/config/agent_modes.py, _SECRET_REF_RE plus the
// connector match), mirrored exactly: the field takes a reference, never the
// secret, and the client accepts what the server accepts.
const SECRET_REF =
  /^secret:\/\/([a-z]{1,12}[0-9]{0,2}(?:-[a-z]{1,12}[0-9]{0,2}){0,5})\/((?!(?:sk|pk|rk|glpat|gldt|glrt|glptt|xox[a-z])-)[a-z]{1,12}[0-9]{0,2}(?:-[a-z]{1,12}[0-9]{0,2}){0,5})(?![\s\S])/;
const validRef = (ref, connector) => Boolean(connector && SECRET_REF.exec(ref)?.[1] === connector);

// The dialog names an agent `<prefix>-node` and its subscription
// `<prefix>-subscription`. Agents saved before the loop guard used the node id
// stored `agent:<prefix>`, which never matches the `agent:<agent node id>`
// origin the runtime stamps on the agent's own writes; saving rewrites it.
function healedIgnoreOrigins(agentId, subscriptionId, origins) {
  if (!agentId.endsWith('-node') || !Array.isArray(origins)) return {};
  const prefix = agentId.slice(0, -'-node'.length);
  if (subscriptionId !== `${prefix}-subscription` || !origins.includes(`agent:${prefix}`)) {
    return {};
  }
  const healed = origins.map((o) => (o === `agent:${prefix}` ? `agent:${agentId}` : o));
  return { ignore_origins: [...new Set(healed)] };
}

/**
 * Dialog for creating an Agent node with its associated EventSubscription.
 *
 * When creating an Agent, we also create an EventSubscription that the agent
 * will use to receive events. The Agent node links to the subscription via
 * metadata.subscription_id.
 *
 * The agent runtime will start a background worker for enabled agents and
 * route matching events to the agent's LLM-based processing loop.
 */
export default function CreateAgentDialog({
  onClose,
  onSave,
  initialData,
  onViewRuns,
  onViewProposals,
  llmAvailable,
}) {
  const titleId = useId();
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const { t } = useI18n();
  const schema = useGraphStore((state) => state.schema);
  const editingAgentId = initialData?.agent?.id || null;

  // Agent info
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [aliases, setAliases] = useState('');
  const [enabled, setEnabled] = useState(true);
  const [taskPrompt, setTaskPrompt] = useState('');
  // Empty: an agent saved without a level, whose prompt then stays as it is.
  const [stringency, setStringency] = useState(DEFAULT_STRINGENCY);
  const [mode, setMode] = useState('manual');
  const [builtInId, setBuiltInId] = useState('');
  const [connectorId, setConnectorId] = useState('');
  const [secretRef, setSecretRef] = useState('');
  const [catalog, setCatalog] = useState(null);
  const [catalogError, setCatalogError] = useState(false);
  const [modeError, setModeError] = useState('');
  const [serverError, setServerError] = useState('');
  const [saving, setSaving] = useState(false);

  // MCP Integrations
  const [availableIntegrations, setAvailableIntegrations] = useState([]);
  const [selectedIntegrations, setSelectedIntegrations] = useState([]);
  const [loadingIntegrations, setLoadingIntegrations] = useState(true);

  // Subscription settings (simplified - agent creates its own subscription)
  const [selectedNodeTypes, setSelectedNodeTypes] = useState([]);
  const [operations, setOperations] = useState({
    create: true,
    update: true,
    delete: false,
  });
  const [keywords, setKeywords] = useState('');
  const [webhookUrl, setWebhookUrl] = useState('');

  // Initialize form with initialData if provided
  useEffect(() => {
    if (initialData) {
      const { agent, subscription } = initialData;

      const metadata = agent.metadata || {};
      setMode(metadata.agent_mode || 'manual');
      setStringency(metadata.stringency || '');
      setBuiltInId(metadata.built_in_id || '');
      // Prefill only a stored pair the server accepts, so an invalid
      // imported value is never shown back.
      const external = metadata.external;
      const storedValid = validRef(external?.secret_ref, external?.connector_id);
      setConnectorId(storedValid ? external.connector_id : '');
      setSecretRef(storedValid ? external.secret_ref : '');
      // Agent fields
      setName(agent.name || '');
      setDescription(agent.description || '');
      setAliases((agent.aliases || []).join(', '));

      if (agent.metadata) {
        // Try new structure first (flattened)
        if (agent.metadata.prompts || agent.metadata.mcp_integration_ids) {
          setEnabled(agent.metadata.enabled ?? true);
          setTaskPrompt(agent.metadata.prompts?.task_prompt || '');
          setSelectedIntegrations(agent.metadata.mcp_integration_ids || []);
        }
        // Fallback to legacy nested "agent" structure
        else if (agent.metadata.agent) {
          setEnabled(agent.metadata.agent.enabled ?? true);
          setTaskPrompt(agent.metadata.agent.task_prompt || '');
          if (agent.metadata.agent.mcp_integrations) {
            setSelectedIntegrations(agent.metadata.agent.mcp_integrations);
          }
        }
      }

      // Subscription fields
      if (subscription?.metadata) {
        const filters = subscription.metadata.filters || {};
        const delivery = subscription.metadata.delivery || {};

        if (filters.target?.node_types) {
          setSelectedNodeTypes(filters.target.node_types);
        }

        if (filters.operations) {
          setOperations({
            create: filters.operations.includes('create'),
            update: filters.operations.includes('update'),
            delete: filters.operations.includes('delete'),
          });
        }

        if (filters.keywords?.any) {
          setKeywords(filters.keywords.any.join(', '));
        }

        if (delivery.webhook_url && !delivery.webhook_url.startsWith('internal://')) {
          setWebhookUrl(delivery.webhook_url);
        }
      }
    }
  }, [initialData]);

  useEffect(() => {
    let active = true;
    getAgentModes(editingAgentId)
      .then((data) => {
        if (active) setCatalog(data);
      })
      .catch(() => {
        if (active) setCatalogError(true);
      });
    return () => {
      active = false;
    };
  }, [editingAgentId]);

  // Fetch available MCP integrations from server
  useEffect(() => {
    async function fetchIntegrations() {
      try {
        const response = await fetch(`${getPathRoot()}/agents/integrations`);
        if (response.ok) {
          const data = await response.json();
          setAvailableIntegrations(data);

          // Select GRAPH by default if available (only if not editing)
          if (!initialData) {
            const graphIntegration = data.find((i) => i.id === 'GRAPH');
            if (graphIntegration) {
              setSelectedIntegrations(['GRAPH']);
            }
          }
        }
      } catch (error) {
        console.error('Failed to fetch MCP integrations:', error);
      } finally {
        setLoadingIntegrations(false);
      }
    }
    fetchIntegrations();
  }, [initialData]);

  // Get available node types from schema
  const nodeTypes = schema?.node_types
    ? Object.keys(schema.node_types).filter(
        (t) => !['SavedView', 'VisualizationView', 'EventSubscription', 'Agent'].includes(t)
      )
    : [];

  const handleToggleNodeType = (type) => {
    if (selectedNodeTypes.includes(type)) {
      setSelectedNodeTypes(selectedNodeTypes.filter((t) => t !== type));
    } else {
      setSelectedNodeTypes([...selectedNodeTypes, type]);
    }
  };

  const handleToggleOperation = (op) => {
    setOperations({ ...operations, [op]: !operations[op] });
  };

  const handleToggleIntegration = (integrationId) => {
    if (selectedIntegrations.includes(integrationId)) {
      setSelectedIntegrations(selectedIntegrations.filter((id) => id !== integrationId));
    } else {
      setSelectedIntegrations([...selectedIntegrations, integrationId]);
    }
  };

  const handleSubmit = async (e) => {
    e.preventDefault();

    if (!name.trim()) {
      alert(t('agent_dialog.name_required'));
      return;
    }

    if (name.trim().length > AGENT_NAME_MAX_LENGTH) {
      alert(t('agent_dialog.name_too_long', { max: AGENT_NAME_MAX_LENGTH }));
      return;
    }

    if (mode === 'manual' && !taskPrompt.trim()) {
      alert(t('agent_dialog.task_prompt_required'));
      return;
    }

    if (mode === 'built_in' && !builtInId) {
      setModeError('built_in_id_missing');
      return;
    }
    if (mode === 'external' && !validRef(secretRef, connectorId)) {
      setModeError('external_config_invalid');
      return;
    }
    setModeError('');
    const modeMetadata = { agent_mode: mode };
    if (mode === 'built_in') modeMetadata.built_in_id = builtInId;
    if (mode === 'external')
      modeMetadata.external = { connector_id: connectorId, secret_ref: secretRef };
    // Clear stale external data on mode changes, including invalid imported data.
    if (initialData?.agent?.metadata?.external && mode !== 'external') modeMetadata.external = null;
    setSaving(true);
    try {
      const aliasList = aliases
        .split(',')
        .map((a) => a.trim())
        .filter(Boolean);

      // Logic for Create vs Update
      if (initialData) {
        // UPDATE existing agent
        const agentId = initialData.agent.id;
        const subscriptionId = initialData.subscription?.id;

        // Update Agent Node
        const agentUpdates = {
          name: name.trim(),
          description: description.trim(),
          summary: `MCP agent with ${selectedIntegrations.length} integration(s)`,
          aliases: aliasList,
          metadata: {
            ...initialData.agent.metadata,
            ...modeMetadata,
            subscription_id: subscriptionId, // Preserve or set ID
            // New structure
            enabled: enabled,
            prompts: {
              task_prompt: taskPrompt.trim(),
            },
            mcp_integration_ids: selectedIntegrations,
            stringency: stringency || undefined,
            // Remove legacy key if it exists to avoid confusion
            agent: undefined,
          },
        };

        // Update Subscription Node (if exists)
        let subscriptionUpdates = null;
        if (subscriptionId && initialData.subscription) {
          subscriptionUpdates = {
            name: `${name.trim()} - Subscription`,
            description: `Event subscription for agent: ${name.trim()}`,
            summary: `Listens to ${Object.entries(operations)
              .filter(([_, v]) => v)
              .map(([k]) => k)
              .join(', ')} events`,
            metadata: {
              ...initialData.subscription.metadata,
              filters: {
                target: {
                  entity_kind: 'node',
                  node_types: selectedNodeTypes,
                },
                operations: Object.entries(operations)
                  .filter(([_, v]) => v)
                  .map(([k]) => k),
                keywords: {
                  any: keywords
                    .split(',')
                    .map((k) => k.trim())
                    .filter((k) => k),
                },
              },
              delivery: {
                ...initialData.subscription.metadata.delivery,
                webhook_url: webhookUrl.trim() || `internal://agent/${agentId}`,
                ...healedIgnoreOrigins(
                  agentId,
                  subscriptionId,
                  initialData.subscription.metadata.delivery?.ignore_origins
                ),
              },
            },
          };
        }

        await onSave({
          agentId,
          agentUpdates,
          subscriptionId,
          subscriptionUpdates,
        });
      } else {
        // CREATE new agent
        const idPrefix = 'agent-' + Date.now().toString(36);
        const subscriptionId = idPrefix + '-subscription';
        const agentId = idPrefix + '-node';

        // Create the EventSubscription node
        const subscriptionNode = {
          id: subscriptionId,
          name: `${name.trim()} - Subscription`,
          type: 'EventSubscription',
          description: `Event subscription for agent: ${name.trim()}`,
          summary: `Listens to ${Object.entries(operations)
            .filter(([_, v]) => v)
            .map(([k]) => k)
            .join(', ')} events`,
          metadata: {
            filters: {
              target: {
                entity_kind: 'node',
                node_types: selectedNodeTypes,
              },
              operations: Object.entries(operations)
                .filter(([_, v]) => v)
                .map(([k]) => k),
              keywords: {
                any: keywords
                  .split(',')
                  .map((k) => k.trim())
                  .filter((k) => k),
              },
            },
            delivery: {
              webhook_url: webhookUrl.trim() || `internal://agent/${agentId}`,
              // Prevent loops: the runtime stamps the agent's own writes with
              // `agent:<agent node id>`, and the dispatcher matches it exactly.
              ignore_origins: [`agent:${agentId}`],
              ignore_session_ids: [],
            },
          },
        };

        // Create the Agent node
        const agentNode = {
          id: agentId,
          name: name.trim(),
          type: 'Agent',
          description: description.trim() || `AI agent: ${name.trim()}`,
          summary: `MCP agent with ${selectedIntegrations.length} integration(s)`,
          aliases: aliasList,
          metadata: {
            subscription_id: subscriptionId,
            ...modeMetadata,
            enabled: enabled,
            prompts: {
              task_prompt: taskPrompt.trim(),
            },
            mcp_integration_ids: selectedIntegrations,
            stringency,
          },
        };

        // Save both nodes (and optionally a relationship edge)
        await onSave({
          nodes: [subscriptionNode, agentNode],
          edges: [
            {
              source: agentNode.id,
              target: subscriptionNode.id,
              type: 'RELATES_TO',
            },
          ],
        });
      }
      if (mounted.current) onClose();
    } catch (error) {
      const code = error?.data?.agent_mode_error;
      setModeError(MODE_ERRORS.has(code) ? code : 'save_failed');
      // A server refusal without a known mode code still says why, inline.
      setServerError(error?.status && !error.statusOnly ? error.message : '');
    } finally {
      setSaving(false);
    }
  };

  useEscapeToClose(onClose);

  const stringencyField = (
    <AgentStringency
      value={stringency}
      onChange={setStringency}
      allowUnset={Boolean(initialData) && !initialData.agent.metadata?.stringency}
      taskPrompt={taskPrompt}
      onAddToPrompt={
        llmAvailable && mode === 'manual'
          ? (text) => setTaskPrompt((prompt) => `${prompt.trimEnd()}\n\n${text}`)
          : undefined
      }
    />
  );

  return (
    <div className="dialog-overlay" onClick={onClose}>
      <div
        className="dialog-content subscription-dialog"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <h2 id={titleId}>{initialData ? t('agent_dialog.title_edit') : t('agent_dialog.title')}</h2>
        <p className="dialog-description">{t('agent_dialog.description')}</p>

        <form onSubmit={handleSubmit}>
          <div className="form-section">
            <h3>{t('agent_dialog.section_config')}</h3>

            <div className="form-group">
              <label className="checkbox-label" style={{ marginBottom: '0.75rem' }}>
                <input
                  type="checkbox"
                  checked={enabled}
                  onChange={(e) => setEnabled(e.target.checked)}
                />
                <strong>{t('agent_dialog.enabled_label')}</strong>
                <span
                  style={{
                    marginLeft: '0.5rem',
                    color: 'var(--co-text-faint)',
                    fontSize: '0.85rem',
                  }}
                >
                  {t('agent_dialog.enabled_hint')}
                </span>
              </label>
            </div>

            <div className="form-group">
              <label htmlFor="agent-name">{t('agent_dialog.name_label')}</label>
              <input
                id="agent-name"
                type="text"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder={t('agent_dialog.name_placeholder')}
                maxLength={AGENT_NAME_MAX_LENGTH}
                required
              />
            </div>

            <div className="form-group">
              <label htmlFor="agent-description">{t('agent_dialog.description_label')}</label>
              <textarea
                id="agent-description"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder={t('agent_dialog.description_placeholder')}
                rows={2}
              />
            </div>

            <div className="form-group">
              <label htmlFor="agent-aliases">{t('agent_dialog.aliases_label')}</label>
              <input
                id="agent-aliases"
                type="text"
                value={aliases}
                onChange={(e) => setAliases(e.target.value)}
                placeholder={t('agent_dialog.aliases_placeholder')}
              />
            </div>

            <div className="form-group">
              <label htmlFor="agent-mode">{t('agent_dialog.mode_label')}</label>
              <select
                id="agent-mode"
                value={mode}
                onChange={(e) => {
                  setMode(e.target.value);
                  setModeError('');
                }}
              >
                <option value="manual">{t('agent_dialog.mode_manual')}</option>
                <option value="built_in">{t('agent_dialog.mode_built_in')}</option>
                <option value="external">{t('agent_dialog.mode_external')}</option>
              </select>
              {catalogError ? (
                <p role="alert">{t('agent_dialog.catalog_error')}</p>
              ) : !catalog ? (
                <p>{t('agent_dialog.catalog_loading')}</p>
              ) : null}
              <AgentAvailability status={catalog?.agent} />
            </div>
            {mode === 'built_in' && (
              <div className="form-group">
                <label htmlFor="agent-built-in">{t('agent_dialog.built_in_label')}</label>
                <select
                  id="agent-built-in"
                  value={builtInId}
                  onChange={(e) => {
                    setBuiltInId(e.target.value);
                    setModeError('');
                  }}
                >
                  <option value="">{t('agent_dialog.built_in_select')}</option>
                  {builtInId && !catalog?.built_in?.some((item) => item.id === builtInId) && (
                    <option value={builtInId}>
                      {builtInId} ({t('agent_dialog.availability_unavailable')})
                    </option>
                  )}
                  {(catalog?.built_in || []).map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
                </select>
                {catalog && !catalog.built_in?.length && (
                  <small>{t('agent_dialog.built_in_empty')}</small>
                )}
              </div>
            )}
            {mode === 'built_in' && stringencyField}
            {mode === 'external' && (
              <>
                <div className="form-group">
                  <label htmlFor="agent-connector">{t('agent_dialog.connector_label')}</label>
                  <input
                    id="agent-connector"
                    value={connectorId}
                    onChange={(e) => {
                      setConnectorId(e.target.value);
                      setModeError('');
                    }}
                  />
                </div>
                <div className="form-group">
                  <label htmlFor="agent-secret-ref">{t('agent_dialog.secret_ref_label')}</label>
                  <input
                    id="agent-secret-ref"
                    value={secretRef}
                    onChange={(e) => {
                      setSecretRef(e.target.value);
                      setModeError('');
                    }}
                    autoComplete="off"
                  />
                  <small>{t('agent_dialog.secret_ref_help')}</small>
                </div>
              </>
            )}
            {modeError && (
              <p role="alert">
                {modeError === 'save_failed' && serverError
                  ? t('agent_dialog.error_save_rejected', { detail: serverError })
                  : t(`agent_dialog.error_${modeError}`)}
              </p>
            )}
          </div>

          <div className="form-section">
            <h3 className="agent-step-title">
              <span className="agent-step-number" aria-hidden="true">
                1
              </span>
              {t('agent_dialog.step_wake')}
            </h3>

            <div className="form-group">
              <label>{t('agent_dialog.node_types_label')}</label>
              <div className="checkbox-group node-types-grid">
                {nodeTypes.map((type) => (
                  <label key={type} className="checkbox-label">
                    <input
                      type="checkbox"
                      checked={selectedNodeTypes.includes(type)}
                      onChange={() => handleToggleNodeType(type)}
                    />
                    {type}
                  </label>
                ))}
              </div>
            </div>

            <div className="form-group">
              <label>{t('agent_dialog.operations_label')}</label>
              <div className="checkbox-group">
                <label className="checkbox-label">
                  <input
                    type="checkbox"
                    checked={operations.create}
                    onChange={() => handleToggleOperation('create')}
                  />
                  {t('agent_dialog.op_create')}
                </label>
                <label className="checkbox-label">
                  <input
                    type="checkbox"
                    checked={operations.update}
                    onChange={() => handleToggleOperation('update')}
                  />
                  {t('agent_dialog.op_update')}
                </label>
                <label className="checkbox-label">
                  <input
                    type="checkbox"
                    checked={operations.delete}
                    onChange={() => handleToggleOperation('delete')}
                  />
                  {t('agent_dialog.op_delete')}
                </label>
              </div>
            </div>

            <div className="form-group">
              <label htmlFor="agent-keywords">{t('agent_dialog.keywords_label')}</label>
              <input
                id="agent-keywords"
                type="text"
                value={keywords}
                onChange={(e) => setKeywords(e.target.value)}
                placeholder={t('agent_dialog.keywords_placeholder')}
              />
              <small>{t('agent_dialog.keywords_help')}</small>
            </div>
          </div>

          {mode === 'manual' && (
            <div className="form-section">
              <h3 className="agent-step-title">
                <span className="agent-step-number" aria-hidden="true">
                  2
                </span>
                {t('agent_dialog.step_ask')}
              </h3>
              <div className="form-group">
                <label htmlFor="agent-task-prompt">{t('agent_dialog.task_prompt_label')}</label>
                <textarea
                  id="agent-task-prompt"
                  value={taskPrompt}
                  onChange={(e) => setTaskPrompt(e.target.value)}
                  placeholder={t('agent_dialog.task_prompt_placeholder')}
                  rows={8}
                  required
                  style={{ fontFamily: 'monospace', fontSize: '0.85rem' }}
                />
                <small>{t('agent_dialog.task_prompt_help')}</small>
              </div>
              {stringencyField}
            </div>
          )}

          <div className="form-section">
            <h3 className="agent-step-title">
              <span className="agent-step-number" aria-hidden="true">
                {mode === 'manual' ? 3 : 2}
              </span>
              {t('agent_dialog.step_let')}
            </h3>
            {mode === 'manual' && (
              <>
                <h4>{t('agent_dialog.section_integrations')}</h4>
                <p
                  style={{
                    margin: '0 0 0.75rem 0',
                    color: 'var(--co-text-faint)',
                    fontSize: '0.85rem',
                  }}
                >
                  {t('agent_dialog.integrations_help')}
                </p>

                {loadingIntegrations ? (
                  <p style={{ color: 'var(--co-text-faint)' }}>
                    {t('agent_dialog.integrations_loading')}
                  </p>
                ) : availableIntegrations.length === 0 ? (
                  <p style={{ color: 'var(--co-text-faint)' }}>
                    {t('agent_dialog.integrations_empty')}
                  </p>
                ) : (
                  <div className="checkbox-group">
                    {availableIntegrations.map((integration) => (
                      <label
                        key={integration.id}
                        className="checkbox-label"
                        style={{ marginBottom: '0.5rem' }}
                      >
                        <input
                          type="checkbox"
                          checked={selectedIntegrations.includes(integration.id)}
                          onChange={() => handleToggleIntegration(integration.id)}
                        />
                        <span>
                          <strong>{integration.id}</strong>
                          {integration.description && (
                            <span style={{ color: 'var(--co-text-faint)', marginLeft: '0.5rem' }}>
                              - {integration.description}
                            </span>
                          )}
                        </span>
                      </label>
                    ))}
                  </div>
                )}
              </>
            )}
            {/* Every helper agent's change to the graph waits for review on the
                server; no setting here lets it add without asking. */}
            <div className="agent-switch-row">
              <span className="agent-switch-text">
                <span id={`${titleId}-auto-add`}>{t('agent_dialog.add_without_asking')}</span>
                <small>{t('agent_dialog.add_without_asking_off')}</small>
              </span>
              <button
                type="button"
                role="switch"
                aria-checked="false"
                aria-labelledby={`${titleId}-auto-add`}
                className="agent-switch"
                disabled
              />
            </div>
          </div>

          <div className="dialog-actions">
            {editingAgentId && onViewRuns && (
              <button
                type="button"
                className="btn-secondary"
                onClick={() => onViewRuns(editingAgentId)}
              >
                {t('agent_runs.view_runs')}
              </button>
            )}
            {editingAgentId && onViewProposals && (
              <button
                type="button"
                className="btn-secondary"
                onClick={() => onViewProposals(editingAgentId)}
              >
                {t('agent_proposals.view_proposals')}
              </button>
            )}
            <button type="button" className="btn-secondary" onClick={onClose}>
              {t('agent_dialog.cancel')}
            </button>
            <button type="submit" className="btn-primary" disabled={saving}>
              {initialData ? t('agent_dialog.submit_edit') : t('agent_dialog.submit')}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
