import { useState, useEffect, useId } from 'react';
import useGraphStore from '../store/graphStore';
import { useI18n } from '../i18n';
import { useEscapeToClose } from '../hooks/useEscapeToClose';
import './CreateSubscriptionDialog.css';

/**
 * Dialog for creating an EventSubscription node.
 *
 * EventSubscription nodes define webhook targets for graph mutation events.
 * Configuration is stored in metadata:
 * - filters: { target: { entity_kind, node_types }, operations, keywords }
 * - delivery: { webhook_url, ignore_origins, ignore_session_ids }
 */
export default function CreateSubscriptionDialog({ onClose, onSave, initialData }) {
  const titleId = useId();
  const schema = useGraphStore((state) => state.schema);
  const { t } = useI18n();

  const isEditing = !!initialData;

  // Basic info
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [aliases, setAliases] = useState('');

  // Filter settings
  const [selectedNodeTypes, setSelectedNodeTypes] = useState([]);
  const [operations, setOperations] = useState({
    create: true,
    update: true,
    delete: true,
  });
  const [keywords, setKeywords] = useState('');

  // Delivery settings
  const [webhookUrl, setWebhookUrl] = useState('');
  const [ignoreOrigins, setIgnoreOrigins] = useState('');

  // Populate form when editing an existing subscription
  useEffect(() => {
    if (!initialData) return;
    setName(initialData.name || '');
    setDescription(initialData.description || '');
    setAliases((initialData.aliases || []).join(', '));
    const filters = initialData.metadata?.filters || {};
    const delivery = initialData.metadata?.delivery || {};
    if (filters.target?.node_types) setSelectedNodeTypes(filters.target.node_types);
    if (filters.operations) {
      setOperations({
        create: filters.operations.includes('create'),
        update: filters.operations.includes('update'),
        delete: filters.operations.includes('delete'),
      });
    }
    if (filters.keywords?.any) setKeywords(filters.keywords.any.join(', '));
    const url = delivery.webhook_url || '';
    setWebhookUrl(url.startsWith('internal://') ? '' : url);
    if (delivery.ignore_origins) setIgnoreOrigins(delivery.ignore_origins.join(', '));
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

  const handleSubmit = (e) => {
    e.preventDefault();

    if (!name.trim() || !webhookUrl.trim()) {
      alert(t('subscription_dialog.validation_error'));
      return;
    }

    // Build the subscription node
    const aliasList = aliases
      .split(',')
      .map((a) => a.trim())
      .filter(Boolean);
    const activeOps = Object.entries(operations)
      .filter(([_, v]) => v)
      .map(([k]) => k)
      .join(', ');
    const metadata = {
      ...(initialData?.metadata || {}),
      filters: {
        target: { entity_kind: 'node', node_types: selectedNodeTypes },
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
        ...(initialData?.metadata?.delivery || {}),
        webhook_url: webhookUrl.trim(),
        ignore_origins: ignoreOrigins
          .split(',')
          .map((o) => o.trim())
          .filter((o) => o),
        ignore_session_ids: initialData?.metadata?.delivery?.ignore_session_ids || [],
      },
    };

    if (isEditing) {
      onSave({
        id: initialData.id,
        updates: {
          name: name.trim(),
          description:
            description.trim() ||
            t('subscription_dialog.webhook_description', { name: name.trim() }),
          summary: t('subscription_dialog.webhook_summary', { events: activeOps }),
          aliases: aliasList,
          metadata,
        },
      });
    } else {
      onSave({
        id: crypto.randomUUID(),
        name: name.trim(),
        type: 'EventSubscription',
        description:
          description.trim() || t('subscription_dialog.webhook_description', { name: name.trim() }),
        summary: t('subscription_dialog.webhook_summary', { events: activeOps }),
        aliases: aliasList,
        metadata,
        communities: [],
      });
    }
    onClose();
  };

  useEscapeToClose(onClose);

  return (
    <div className="dialog-overlay" onClick={onClose}>
      <div
        className="dialog-content subscription-dialog"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <h2 id={titleId}>
          {isEditing ? t('subscription_dialog.title_edit') : t('subscription_dialog.title')}
        </h2>
        <p className="dialog-description">{t('subscription_dialog.description')}</p>

        <form onSubmit={handleSubmit}>
          <div className="form-section">
            <h3>{t('subscription_dialog.basic_info')}</h3>

            <div className="form-group">
              <label htmlFor="sub-name">{t('subscription_dialog.name_label')}</label>
              <input
                id="sub-name"
                type="text"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder={t('subscription_dialog.name_placeholder')}
                required
              />
            </div>

            <div className="form-group">
              <label htmlFor="sub-description">{t('subscription_dialog.description_label')}</label>
              <textarea
                id="sub-description"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder={t('subscription_dialog.description_placeholder')}
                rows={2}
              />
            </div>

            <div className="form-group">
              <label htmlFor="sub-aliases">{t('subscription_dialog.aliases_label')}</label>
              <input
                id="sub-aliases"
                type="text"
                value={aliases}
                onChange={(e) => setAliases(e.target.value)}
                placeholder={t('subscription_dialog.aliases_placeholder')}
              />
            </div>
          </div>

          <div className="form-section">
            <h3>{t('subscription_dialog.filters')}</h3>

            <div className="form-group">
              <label>{t('subscription_dialog.node_types_label')}</label>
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
              <label>{t('subscription_dialog.operations_label')}</label>
              <div className="checkbox-group">
                <label className="checkbox-label">
                  <input
                    type="checkbox"
                    checked={operations.create}
                    onChange={() => handleToggleOperation('create')}
                  />
                  {t('subscription_dialog.op_create')}
                </label>
                <label className="checkbox-label">
                  <input
                    type="checkbox"
                    checked={operations.update}
                    onChange={() => handleToggleOperation('update')}
                  />
                  {t('subscription_dialog.op_update')}
                </label>
                <label className="checkbox-label">
                  <input
                    type="checkbox"
                    checked={operations.delete}
                    onChange={() => handleToggleOperation('delete')}
                  />
                  {t('subscription_dialog.op_delete')}
                </label>
              </div>
            </div>

            <div className="form-group">
              <label htmlFor="sub-keywords">{t('subscription_dialog.keywords_label')}</label>
              <input
                id="sub-keywords"
                type="text"
                value={keywords}
                onChange={(e) => setKeywords(e.target.value)}
                placeholder={t('subscription_dialog.keywords_placeholder')}
              />
              <small>{t('subscription_dialog.keywords_hint')}</small>
            </div>
          </div>

          <div className="form-section">
            <h3>{t('subscription_dialog.delivery')}</h3>

            <div className="form-group">
              <label htmlFor="sub-webhook">{t('subscription_dialog.webhook_label')}</label>
              <input
                id="sub-webhook"
                type="url"
                value={webhookUrl}
                onChange={(e) => setWebhookUrl(e.target.value)}
                placeholder="https://example.com/webhook"
                required
              />
            </div>

            <div className="form-group">
              <label htmlFor="sub-ignore-origins">
                {t('subscription_dialog.ignore_origins_label')}
              </label>
              <input
                id="sub-ignore-origins"
                type="text"
                value={ignoreOrigins}
                onChange={(e) => setIgnoreOrigins(e.target.value)}
                placeholder={t('subscription_dialog.ignore_origins_placeholder')}
              />
              <small>{t('subscription_dialog.ignore_origins_hint')}</small>
            </div>
          </div>

          <div className="dialog-actions">
            <button type="button" className="btn-secondary" onClick={onClose}>
              {t('subscription_dialog.cancel')}
            </button>
            <button type="submit" className="btn-primary">
              {isEditing ? t('subscription_dialog.submit_edit') : t('subscription_dialog.submit')}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
