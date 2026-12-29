import { useState, useCallback, useId, useRef } from 'react';
import { ClipboardFill, PlusLg, XLg } from 'react-bootstrap-icons';
import useGraphStore from '../store/graphStore';
import { useI18n } from '../i18n';
import { useEscapeToClose } from '../hooks/useEscapeToClose';
import { getTypeLabel } from '../commands/appCommands';
import { getPathRoot } from '../services/api';
import CollectionGuide from './CollectionGuide';
import './CreateSubscriptionDialog.css'; // Shared dialog, form and button styles
import './CreateActiveKnowledgeCollectionDialog.css';

const EXCLUDED_TYPES = [
  'SavedView',
  'VisualizationView',
  'EventSubscription',
  'Agent',
  'Skill',
  'ActiveKnowledgeCollection',
  'CollectionResponse',
];

// Tools the collection kiosk assistant may be granted, keyed by the exact tool
// name the backend advertises. Mirrors ChatProcessor._generate_tool_definitions
// in backend/ui/chat_logic.py — keep in sync when tools are added/removed there.
// An unset/empty allowlist means "unrestricted" (all tools), matching the
// AIAgent tool-permission model; a non-empty list is enforced server-side.
const ASSISTANT_TOOLS = [
  { name: 'search_graph', label: 'Search the graph' },
  { name: 'get_related_nodes', label: 'Get related nodes' },
  { name: 'find_similar_nodes', label: 'Find similar nodes' },
  { name: 'find_similar_nodes_batch', label: 'Find similar nodes (batch)' },
  { name: 'list_node_types', label: 'List node types' },
  { name: 'get_subtypes', label: 'Get subtypes' },
  { name: 'get_schema', label: 'Get schema' },
  { name: 'get_presentation', label: 'Get presentation config' },
  { name: 'add_nodes', label: 'Add nodes' },
  { name: 'propose_new_node', label: 'Propose a new node' },
  { name: 'update_node', label: 'Update a node' },
  { name: 'delete_nodes', label: 'Delete nodes' },
  { name: 'delete_edges', label: 'Delete edges' },
  { name: 'list_visualization_sessions', label: 'List sessions' },
  { name: 'clear_visualization', label: 'Clear the visualization' },
  { name: 'mark_nodes', label: 'Mark nodes' },
  { name: 'present_form', label: 'Present an input form' },
  { name: 'save_collection_response', label: 'Save a collection response' },
];

const SHORTCUTS = ['tag', 'connect', 'ask'];

// A type missing from the stored permissions may not be touched (the server
// reads it that way), so the editor shows it with every operation off.
const NO_PERMS = { create: false, update: false, delete: false };

function filterExcludedPermissions(nodeTypePermissions = {}) {
  return Object.fromEntries(
    Object.entries(nodeTypePermissions)
      .filter(([type]) => !EXCLUDED_TYPES.includes(type))
      .map(([type, ops]) => [type, ops || NO_PERMS])
  );
}

/** Append a sentence to free text, after a blank line when the text has content. */
function appendSentence(text, sentence) {
  const kept = text.trimEnd();
  return kept ? `${kept}\n\n${sentence}` : sentence;
}

function storedToolState(meta) {
  // A stored tool_allowlist (non-empty array) means the assistant is
  // restricted to those tools; anything else means unrestricted.
  if (Array.isArray(meta.tool_allowlist) && meta.tool_allowlist.length > 0) {
    const allowed = new Set(meta.tool_allowlist);
    return {
      restrict: true,
      tools: Object.fromEntries(ASSISTANT_TOOLS.map((t) => [t.name, allowed.has(t.name)])),
    };
  }
  return {
    restrict: false,
    tools: Object.fromEntries(ASSISTANT_TOOLS.map((t) => [t.name, true])),
  };
}

function LinkRow({ label, help, url, placeholder, copyTitle, copied, onCopy, t }) {
  return (
    <div className="akc-link">
      <p className="akc-link-label">
        <strong>{label}</strong> {help}
      </p>
      <div className={`akc-link-row${url ? '' : ' is-empty'}`}>
        <span className="akc-link-url">{url || placeholder}</span>
        <button
          type="button"
          className={`akc-link-copy${copied ? ' is-copied' : ''}`}
          onClick={onCopy}
          disabled={!url}
          title={copyTitle}
        >
          <ClipboardFill size={12} />
          {copied ? t('active_data_collection.copied') : t('active_data_collection.copy')}
        </button>
      </div>
    </div>
  );
}

/**
 * Dialog for creating/editing an ActiveKnowledgeCollection node.
 *
 * Settings on the left, a static guide on the right. The stored fields are
 * unchanged: name, description, aliases and metadata (short_name,
 * introduction_text, prompt, link_results, node_type_permissions,
 * tool_allowlist). A new collection starts with the starting instructions and
 * no node type chosen; an existing one opens with exactly what is stored.
 *
 * Two shareable URLs are generated:
 *   1. Kiosk URL (/collect/{shortName}) — focused AI chat, no graph UI
 *   2. Full App URL (/web/?akc={shortName}) — full graph with special AI
 */
export default function CreateActiveKnowledgeCollectionDialog({ onClose, onSave, initialData }) {
  const titleId = useId();
  const schema = useGraphStore((state) => state.schema);
  const senderName = useGraphStore((state) => state.presentation?.branding?.name);
  const { t, language } = useI18n();
  const isNew = !initialData;
  const node = initialData?.node || {};
  const meta = node.metadata || {};

  // Basic info
  const [name, setName] = useState(node.name || '');
  const [shortName, setShortName] = useState(meta.short_name || '');
  const [description, setDescription] = useState(node.description || '');
  const [aliases, setAliases] = useState((node.aliases || []).join(', '));

  // Collection configuration
  const [introductionText, setIntroductionText] = useState(meta.introduction_text || '');
  const [prompt, setPrompt] = useState(() =>
    isNew ? t('active_data_collection.instructions_starter') : meta.prompt || ''
  );
  // Link each submission's response node to every node created/updated in that run.
  const [linkResults, setLinkResults] = useState(meta.link_results !== false);

  // Node type permissions: { TypeName: { create: bool, update: bool, delete: bool } }.
  // A type is "gathered" when the assistant may create it.
  const [nodeTypePermissions, setNodeTypePermissions] = useState(() =>
    filterExcludedPermissions(meta.node_type_permissions || {})
  );

  // Tool access: when restrictTools is false the assistant is unrestricted (no
  // allowlist saved). When true, only the checked tools are saved as the
  // per-collection tool_allowlist and enforced server-side.
  const [restrictTools, setRestrictTools] = useState(() => storedToolState(meta).restrict);
  const [allowedTools, setAllowedTools] = useState(() => storedToolState(meta).tools);

  // Copy feedback states
  const [copiedKiosk, setCopiedKiosk] = useState(false);
  const [copiedFull, setCopiedFull] = useState(false);

  const promptRef = useRef(null);

  // All domain node types from schema (excluding system types listed above)
  const nodeTypes = schema?.node_types
    ? Object.keys(schema.node_types).filter((type) => !EXCLUDED_TYPES.includes(type))
    : [];
  const permissionTypes = [
    ...nodeTypes,
    ...Object.keys(nodeTypePermissions).filter((type) => !nodeTypes.includes(type)),
  ];
  const chosenTypes = permissionTypes.filter((type) => nodeTypePermissions[type]?.create);
  const addableTypes = nodeTypes.filter((type) => !nodeTypePermissions[type]?.create);
  const changesExisting = Object.values(nodeTypePermissions).some(
    (ops) => ops?.update || ops?.delete
  );

  // Auto-generate a slug from the name (only when creating, not editing)
  const handleNameChange = (value) => {
    setName(value);
    if (isNew) {
      const slug = value
        .toLowerCase()
        .replace(/\s+/g, '-')
        .replace(/[^a-z0-9-]/g, '')
        .replace(/-+/g, '-')
        .replace(/^-|-$/g, '');
      setShortName(slug);
    }
  };

  const handlePermissionChange = (type, field, value) => {
    setNodeTypePermissions((prev) => ({
      ...prev,
      [type]: { ...(prev[type] || NO_PERMS), [field]: value },
    }));
  };

  const handleToolToggle = (toolName, value) => {
    setAllowedTools((prev) => ({ ...prev, [toolName]: value }));
  };

  // A shortcut only writes a sentence to complete; the caret lands after it.
  const insertShortcut = (key) => {
    const next = appendSentence(prompt, t(`active_data_collection.shortcut_${key}_text`));
    setPrompt(next);
    setTimeout(() => {
      const el = promptRef.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange(next.length, next.length);
    }, 0);
  };

  const introSuggestion = t('active_data_collection.intro_suggestion');

  const isShortNameValid = (value) => /^[a-z0-9]([a-z0-9-]{0,98}[a-z0-9])?$/.test(value);

  // Under a path prefix (a graph served below /g/<id>/) the links keep it.
  const appRoot = window.location.origin + getPathRoot();
  const kioskUrl = shortName ? `${appRoot}/collect/${shortName}` : '';
  const fullAppUrl = shortName ? `${appRoot}/web/?akc=${shortName}` : '';

  const copyToClipboard = useCallback(async (text, setCopied) => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      // Fallback for older browsers
      const el = document.createElement('textarea');
      el.value = text;
      document.body.appendChild(el);
      el.select();
      document.execCommand?.('copy');
      document.body.removeChild(el);
    }
    setCopied?.(true);
    if (setCopied) setTimeout(() => setCopied(false), 2000);
  }, []);

  const handleSubmit = (e) => {
    e.preventDefault();

    if (!name.trim()) {
      alert(t('active_data_collection.alert_name_required'));
      return;
    }

    if (!shortName.trim()) {
      alert(t('active_data_collection.alert_short_name_required'));
      return;
    }

    if (!isShortNameValid(shortName.trim())) {
      alert(t('active_data_collection.alert_short_name_invalid'));
      return;
    }

    // Only a new collection must gather something: an existing one is saved
    // with whatever types it already stores, even none.
    if (isNew && chosenTypes.length === 0) {
      alert(t('active_data_collection.alert_no_types'));
      return;
    }

    // Guard the "empty ⇒ unrestricted" model against a misleading UI outcome:
    // an enabled restriction with nothing checked would save an empty allowlist,
    // which the backend treats as "all tools". That inverts the admin's intent,
    // so require at least one tool or turning the restriction off.
    const selectedTools = ASSISTANT_TOOLS.filter((t) => allowedTools[t.name]).map((t) => t.name);
    if (restrictTools && selectedTools.length === 0) {
      alert(t('active_data_collection.alert_no_tools'));
      return;
    }

    // A new collection lists every type, so the editor shows the full table
    // later; an existing one keeps the types it stores plus any the user set.
    const permissions = isNew
      ? Object.fromEntries(
          permissionTypes.map((type) => [type, nodeTypePermissions[type] || NO_PERMS])
        )
      : nodeTypePermissions;

    const nodeObject = {
      name: name.trim(),
      type: 'ActiveKnowledgeCollection',
      description: description.trim(),
      summary: `Knowledge collection: ${name.trim()}`,
      tags: [],
      aliases: aliases
        .split(',')
        .map((a) => a.trim())
        .filter(Boolean),
      metadata: {
        short_name: shortName.trim(),
        introduction_text: introductionText.trim(),
        prompt: prompt.trim(),
        link_results: linkResults,
        node_type_permissions: filterExcludedPermissions(permissions),
        // Empty array = unrestricted (all tools). The backend normalizes a
        // falsy/empty allowlist to "no restriction", so turning restriction off
        // reliably clears any previously stored allowlist on update. When
        // restriction is on, selectedTools is guaranteed non-empty (see guard above).
        tool_allowlist: restrictTools ? selectedTools : [],
      },
    };

    if (node.id) {
      nodeObject.id = node.id;
    }

    if (isNew) copyToClipboard(kioskUrl);
    onSave(nodeObject);
    onClose();
  };

  const shortNameInvalid = shortName.length > 0 && !isShortNameValid(shortName);

  useEscapeToClose(onClose);

  return (
    <div className="dialog-overlay" onClick={onClose}>
      <div
        className="dialog-content akc-dialog"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <form className="akc-settings" onSubmit={handleSubmit}>
          <h2 id={titleId}>
            {isNew
              ? t('active_data_collection.heading_create')
              : t('active_data_collection.heading_edit')}
          </h2>
          <p className="dialog-description">{t('active_data_collection.lead')}</p>

          <div className="form-group">
            <label htmlFor="akc-name">{t('active_data_collection.name_label')}</label>
            <input
              id="akc-name"
              type="text"
              value={name}
              onChange={(e) => handleNameChange(e.target.value)}
              placeholder={t('active_data_collection.name_placeholder')}
              required
            />
          </div>

          <fieldset className="akc-gather">
            <legend>{t('active_data_collection.gather_label')}</legend>
            <p className="akc-hint">{t('active_data_collection.gather_help')}</p>
            <div className="akc-chips">
              {chosenTypes.map((type) => {
                const label = getTypeLabel(schema, type, language);
                const color = schema?.node_types?.[type]?.color;
                return (
                  <span key={type} className="akc-chip" data-node-type={type}>
                    <span
                      className="akc-type-dot"
                      style={color ? { background: color } : undefined}
                    />
                    {label}
                    <button
                      type="button"
                      className="akc-chip-remove"
                      aria-label={t('active_data_collection.gather_remove', { type: label })}
                      onClick={() => handlePermissionChange(type, 'create', false)}
                    >
                      <XLg size={10} />
                    </button>
                  </span>
                );
              })}
              {chosenTypes.length === 0 && (
                <span className="akc-hint">{t('active_data_collection.gather_none')}</span>
              )}
              {addableTypes.length > 0 && (
                <label className="akc-chip-add">
                  <PlusLg size={12} aria-hidden="true" />
                  <span>{t('active_data_collection.gather_add')}</span>
                  <select
                    aria-label={t('active_data_collection.gather_add_label')}
                    value=""
                    onChange={(e) => {
                      if (e.target.value) handlePermissionChange(e.target.value, 'create', true);
                    }}
                  >
                    <option value="" disabled>
                      {t('active_data_collection.gather_add_label')}
                    </option>
                    {addableTypes.map((type) => (
                      <option key={type} value={type}>
                        {getTypeLabel(schema, type, language)}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>
            {nodeTypes.length === 0 && (
              <p className="akc-hint">{t('active_data_collection.loading_node_types')}</p>
            )}
          </fieldset>

          <div className="form-group">
            <label htmlFor="akc-prompt">{t('active_data_collection.instructions_label')}</label>
            <textarea
              id="akc-prompt"
              ref={promptRef}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              placeholder={t('active_data_collection.prompt_placeholder')}
              rows={9}
            />
            <div
              className="akc-shortcuts"
              role="group"
              aria-label={t('active_data_collection.shortcuts_label')}
            >
              {SHORTCUTS.map((key) => (
                <button
                  key={key}
                  type="button"
                  className="akc-shortcut"
                  onClick={() => insertShortcut(key)}
                >
                  <PlusLg size={11} aria-hidden="true" />
                  {t(`active_data_collection.shortcut_${key}`)}
                </button>
              ))}
            </div>
            <small>{t('active_data_collection.instructions_help')}</small>
          </div>

          <details className="akc-fold">
            <summary>
              <span>{t('active_data_collection.start_page_section')}</span>
              <span className="akc-fold-hint">
                {shortName ? `${getPathRoot()}/collect/${shortName}` : ''}
              </span>
            </summary>
            <div className="akc-fold-body">
              <div className="form-group">
                <label htmlFor="akc-intro">{t('active_data_collection.intro_text_label')}</label>
                <textarea
                  id="akc-intro"
                  value={introductionText}
                  onChange={(e) => setIntroductionText(e.target.value)}
                  placeholder={introSuggestion}
                  rows={4}
                />
                {!introductionText.includes(introSuggestion) && (
                  <button
                    type="button"
                    className="akc-shortcut"
                    onClick={() =>
                      setIntroductionText(appendSentence(introductionText, introSuggestion))
                    }
                  >
                    <PlusLg size={11} aria-hidden="true" />
                    {t('active_data_collection.intro_use_suggestion')}
                  </button>
                )}
                <small>{t('active_data_collection.intro_text_help')}</small>
              </div>

              <div className="form-group">
                <label htmlFor="akc-short-name">
                  {t('active_data_collection.short_name_label')}{' '}
                  <span className="akc-label-note">
                    {t('active_data_collection.short_name_note')}
                  </span>
                </label>
                <input
                  id="akc-short-name"
                  type="text"
                  value={shortName}
                  onChange={(e) =>
                    setShortName(e.target.value.toLowerCase().replace(/[^a-z0-9-]/g, ''))
                  }
                  placeholder={t('active_data_collection.short_name_placeholder')}
                  required
                  aria-invalid={shortNameInvalid}
                  className={shortNameInvalid ? 'akc-invalid' : undefined}
                />
                {shortNameInvalid ? (
                  <small className="akc-error">
                    {t('active_data_collection.short_name_invalid')}
                  </small>
                ) : (
                  <small>{t('active_data_collection.short_name_help')}</small>
                )}
              </div>

              <LinkRow
                t={t}
                label={t('active_data_collection.kiosk_url_label')}
                help={t('active_data_collection.kiosk_url_help')}
                url={kioskUrl}
                placeholder={`${appRoot}/collect/…`}
                copyTitle={t('active_data_collection.copy_kiosk_title')}
                copied={copiedKiosk}
                onCopy={() => kioskUrl && copyToClipboard(kioskUrl, setCopiedKiosk)}
              />
              <LinkRow
                t={t}
                label={t('active_data_collection.full_url_label')}
                help={t('active_data_collection.full_url_help')}
                url={fullAppUrl}
                placeholder={`${appRoot}/web/?akc=…`}
                copyTitle={t('active_data_collection.copy_full_title')}
                copied={copiedFull}
                onCopy={() => fullAppUrl && copyToClipboard(fullAppUrl, setCopiedFull)}
              />
            </div>
          </details>

          <details className="akc-fold">
            <summary>
              <span>{t('active_data_collection.more_settings')}</span>
              <span className="akc-fold-hint">
                {changesExisting
                  ? t('active_data_collection.change_existing_on')
                  : t('active_data_collection.change_existing_off')}
              </span>
            </summary>
            <div className="akc-fold-body">
              <div className="form-group">
                <label htmlFor="akc-description">
                  {t('active_data_collection.description_label')}
                </label>
                <textarea
                  id="akc-description"
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder={t('active_data_collection.description_placeholder')}
                  rows={2}
                />
              </div>

              <div className="form-group">
                <label htmlFor="akc-aliases">{t('active_data_collection.aliases_label')}</label>
                <input
                  id="akc-aliases"
                  type="text"
                  value={aliases}
                  onChange={(e) => setAliases(e.target.value)}
                  placeholder={t('active_data_collection.aliases_placeholder')}
                />
              </div>

              <div className="form-section">
                <h3>{t('active_data_collection.section_permissions')}</h3>
                <p className="akc-hint">{t('active_data_collection.permissions_help')}</p>
                {permissionTypes.length === 0 ? (
                  <p className="akc-hint">{t('active_data_collection.loading_node_types')}</p>
                ) : (
                  <div className="akc-table-wrap">
                    <table className="akc-permissions">
                      <thead>
                        <tr>
                          <th>{t('active_data_collection.col_node_type')}</th>
                          <th>{t('active_data_collection.col_can_add')}</th>
                          <th>{t('active_data_collection.col_can_update')}</th>
                          <th>{t('active_data_collection.col_can_delete')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {permissionTypes.map((type) => {
                          const perms = nodeTypePermissions[type] || NO_PERMS;
                          const label = getTypeLabel(schema, type, language);
                          return (
                            <tr key={type}>
                              <td>{label}</td>
                              {['create', 'update', 'delete'].map((op) => (
                                <td key={op}>
                                  <input
                                    type="checkbox"
                                    aria-label={`${label}: ${t(
                                      op === 'create'
                                        ? 'active_data_collection.col_can_add'
                                        : `active_data_collection.col_can_${op}`
                                    )}`}
                                    checked={!!perms[op]}
                                    onChange={(e) =>
                                      handlePermissionChange(type, op, e.target.checked)
                                    }
                                  />
                                </td>
                              ))}
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              <div className="form-group">
                <label className="akc-check">
                  <input
                    type="checkbox"
                    checked={linkResults}
                    onChange={(e) => setLinkResults(e.target.checked)}
                  />
                  <span>{t('active_data_collection.link_results_label')}</span>
                </label>
                <small>{t('active_data_collection.link_results_help')}</small>
              </div>

              <div className="form-section">
                <h3>{t('active_data_collection.section_tools')}</h3>
                <p className="akc-hint">{t('active_data_collection.tools_help')}</p>
                <label className="akc-check">
                  <input
                    type="checkbox"
                    checked={restrictTools}
                    onChange={(e) => setRestrictTools(e.target.checked)}
                  />
                  <span>{t('active_data_collection.restrict_tools_label')}</span>
                </label>
                {restrictTools && (
                  <div className="akc-tools">
                    {ASSISTANT_TOOLS.map((tool) => (
                      <label key={tool.name} className="akc-check">
                        <input
                          type="checkbox"
                          checked={!!allowedTools[tool.name]}
                          onChange={(e) => handleToolToggle(tool.name, e.target.checked)}
                        />
                        <span>
                          {t(`active_data_collection.tools.${tool.name}`, undefined, tool.label)}
                        </span>
                      </label>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </details>

          <div className="dialog-actions akc-actions">
            <button type="submit" className="btn-primary">
              {isNew
                ? t('active_data_collection.create_and_copy')
                : t('active_data_collection.save_changes')}
            </button>
            <button type="button" className="btn-secondary" onClick={onClose}>
              {t('common.cancel')}
            </button>
          </div>
        </form>

        <CollectionGuide
          schema={schema}
          name={name}
          introductionText={introductionText}
          senderName={senderName}
        />
      </div>
    </div>
  );
}
