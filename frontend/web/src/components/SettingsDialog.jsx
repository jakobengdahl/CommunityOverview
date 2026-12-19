import { useState, useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import {
  Download,
  Map,
  Eye,
  ChatDotsFill,
  BoxArrowRight,
  X,
  Diagram3Fill,
  Terminal,
} from 'react-bootstrap-icons';
import useGraphStore from '../store/graphStore';
import useUserPreferencesStore from '../store/userPreferencesStore';
import { useI18n } from '../i18n';
import { getDisplayName, setDisplayName } from '../services/api';
import { resolveColor } from './FloatingToolbar';
import NodeTypeStatsDialog from './NodeTypeStatsDialog';
import MetamodelExplorerDialog from './MetamodelExplorerDialog';
import MetamodelExplorerBoundary from './MetamodelExplorerBoundary';
import { getBuildInfo } from '../buildInfo';
import './SettingsDialog.css';

const MAX_INLINE_TYPES = 5;

/**
 * SettingsDialog — hosts the settings that previously lived directly in the
 * hamburger dropdown: graph stats, view options, language, admin actions and
 * logout. Opened from the session drawer.
 */
function SettingsDialog({ stats, onExportGraph, onClose }) {
  const { t, language, setLanguage, languageSwitchingEnabled } = useI18n();
  const {
    showMinimap,
    setShowMinimap,
    nodePreviewEnabled,
    setNodePreviewEnabled,
    edgeIntensity,
    setEdgeIntensity,
    chatPanelOpen,
    toggleChatPanel,
    resetChatPanelToDefault,
    schema,
    llmAvailable,
    authActive,
    adminCapability,
    signInUrl,
    exportRequiresAdmin,
  } = useGraphStore();
  const { signedIn, preferences, saving, saveFailed, setHideClassicSurfaces } =
    useUserPreferencesStore();
  const { version, sha } = getBuildInfo();
  const [statsDialogOpen, setStatsDialogOpen] = useState(false);
  const [metamodelExplorerOpen, setMetamodelExplorerOpen] = useState(false);
  const [displayName, setDisplayNameState] = useState(() => getDisplayName() || '');
  const dialogRef = useRef(null);

  // Keyboard users start inside the dialog: Tab reaches its controls and
  // Space toggles a switch, rather than typing into the box that opened it.
  useEffect(() => {
    dialogRef.current?.focus();
  }, []);

  useEffect(() => {
    const handleKeyDown = (e) => {
      // An open or loading suggestion list (the command box's) closes first.
      const listEscape = '[role="combobox"][aria-expanded="true"], [data-owns-escape]';
      if (e.key === 'Escape' && !e.target?.matches?.(listEscape)) {
        e.stopPropagation();
        if (metamodelExplorerOpen) {
          setMetamodelExplorerOpen(false);
        } else if (statsDialogOpen) {
          setStatsDialogOpen(false);
        } else {
          onClose();
        }
      }
    };
    document.addEventListener('keydown', handleKeyDown, true);
    return () => document.removeEventListener('keydown', handleKeyDown, true);
  }, [onClose, statsDialogOpen, metamodelExplorerOpen]);

  return (
    <div className="settings-dialog-overlay" onClick={onClose}>
      <div
        className="settings-dialog"
        ref={dialogRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-dialog-title"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="settings-dialog-header">
          <h3 id="settings-dialog-title">{t('settings.title')}</h3>
          <button
            className="settings-dialog-close"
            onClick={onClose}
            aria-label={t('settings.close')}
            title={t('settings.close')}
          >
            <X size={20} />
          </button>
        </div>

        <div className="settings-dialog-content">
          {stats && (
            <>
              <div className="settings-dialog-stats-summary">
                <div className="settings-dialog-stat">
                  <span className="settings-dialog-stat-value">{stats.total_nodes || 0}</span>
                  <span className="settings-dialog-stat-label">{t('settings.nodes')}</span>
                </div>
                <div className="settings-dialog-stat">
                  <span className="settings-dialog-stat-value">{stats.total_edges || 0}</span>
                  <span className="settings-dialog-stat-label">{t('settings.edges')}</span>
                </div>
              </div>

              {stats.nodes_by_type && Object.keys(stats.nodes_by_type).length > 0 && (
                <div className="settings-dialog-type-list">
                  <div className="settings-dialog-type-list-header">
                    <span className="settings-dialog-section-title">
                      {t('settings.nodes_by_type')}
                    </span>
                    {Object.keys(stats.nodes_by_type).length > MAX_INLINE_TYPES && (
                      <button
                        className="settings-dialog-type-details-btn"
                        aria-haspopup="dialog"
                        onClick={() => setStatsDialogOpen(true)}
                      >
                        {t('settings.details')}
                      </button>
                    )}
                  </div>
                  {Object.entries(stats.nodes_by_type)
                    .sort(([, a], [, b]) => b - a)
                    .slice(0, MAX_INLINE_TYPES)
                    .map(([type, count]) => (
                      <div key={type} className="settings-dialog-type-row">
                        <span
                          className="settings-dialog-type-dot"
                          style={{ backgroundColor: resolveColor(type, schema) }}
                        />
                        <span className="settings-dialog-type-name">{type}</span>
                        <span className="settings-dialog-type-count">{count}</span>
                      </div>
                    ))}
                </div>
              )}

              <button
                className="settings-dialog-menu-item"
                aria-haspopup="dialog"
                onClick={() => setMetamodelExplorerOpen(true)}
              >
                <Diagram3Fill size={14} />
                <span>{t('settings.metamodel_explorer')}</span>
              </button>
              <p className="settings-dialog-field-hint">{t('settings.metamodel_explorer_hint')}</p>

              <div className="settings-dialog-section-divider" />
            </>
          )}

          {exportRequiresAdmin === false && (
            <>
              <button className="settings-dialog-menu-item" onClick={() => onExportGraph?.()}>
                <Download size={14} />
                <span>{t('menu.export_graph')}</span>
              </button>
              <div className="settings-dialog-section-divider" />
            </>
          )}

          <div className="settings-dialog-section-title">{t('menu.view_section')}</div>
          <button
            className="settings-dialog-menu-item"
            onClick={() => setShowMinimap(!showMinimap)}
          >
            <Map size={14} />
            <span>{t('menu.show_minimap')}</span>
            <span className={`settings-dialog-toggle${showMinimap ? ' active' : ''}`} />
          </button>
          <button
            className="settings-dialog-menu-item"
            onClick={() => setNodePreviewEnabled(!nodePreviewEnabled)}
          >
            <Eye size={14} />
            <span>{t('menu.show_node_preview')}</span>
            <span className={`settings-dialog-toggle${nodePreviewEnabled ? ' active' : ''}`} />
          </button>
          <div className="settings-dialog-field">
            <label className="settings-dialog-field-label" htmlFor="settings-edge-intensity">
              {t('menu.edge_intensity')}
            </label>
            <input
              id="settings-edge-intensity"
              type="range"
              min="0.2"
              max="1"
              step="0.05"
              value={edgeIntensity}
              onChange={(e) => setEdgeIntensity(e.target.value)}
            />
            <p className="settings-dialog-field-hint">{t('menu.edge_intensity_hint')}</p>
          </div>
          <button className="settings-dialog-menu-item" onClick={() => toggleChatPanel()}>
            <ChatDotsFill size={14} />
            <span>{t('menu.show_assistant_panel')}</span>
            <span className={`settings-dialog-toggle${chatPanelOpen ? ' active' : ''}`} />
          </button>
          <button
            className="settings-dialog-type-details-btn settings-dialog-reset-btn"
            onClick={() => resetChatPanelToDefault()}
          >
            {t('menu.reset_assistant_panel_default')}
          </button>
          {/* The command box lives in the assistant panel; without it there
              would be no input left to replace the hidden surfaces. */}
          {llmAvailable && (
            <>
              <button
                type="button"
                role="switch"
                className="settings-dialog-menu-item"
                aria-checked={!!preferences.hideClassicSurfaces}
                disabled={!signedIn || saving}
                onClick={() => setHideClassicSurfaces(!preferences.hideClassicSurfaces)}
              >
                <Terminal size={14} />
                <span>{t('settings.hide_classic_surfaces')}</span>
                <span
                  className={`settings-dialog-toggle${preferences.hideClassicSurfaces ? ' active' : ''}`}
                />
              </button>
              <p className="settings-dialog-field-hint">
                {signedIn
                  ? t('settings.hide_classic_surfaces_hint')
                  : signInUrl
                    ? t('settings.hide_classic_surfaces_signed_out')
                    : authActive
                      ? t('settings.hide_classic_surfaces_managed_sign_in')
                      : t('settings.hide_classic_surfaces_no_sign_in')}
              </p>
              {!signedIn && signInUrl && (
                <a
                  className="settings-dialog-type-details-btn settings-dialog-reset-btn settings-dialog-sign-in-link"
                  href={`${signInUrl}?next=${encodeURIComponent(
                    window.location.pathname + window.location.search
                  )}`}
                >
                  {t('settings.sign_in')}
                </a>
              )}
              {saveFailed && (
                <p className="settings-dialog-field-hint settings-dialog-field-error" role="alert">
                  {t('settings.hide_classic_surfaces_error')}
                </p>
              )}
            </>
          )}

          <div className="settings-dialog-section-divider" />
          <div className="settings-dialog-section-title">{t('settings.presence_section')}</div>
          <div className="settings-dialog-field">
            <label className="settings-dialog-field-label" htmlFor="settings-display-name">
              {t('settings.display_name')}
            </label>
            <input
              id="settings-display-name"
              className="settings-dialog-field-input"
              type="text"
              maxLength={40}
              value={displayName}
              placeholder={t('settings.display_name_placeholder')}
              onChange={(e) => {
                setDisplayNameState(e.target.value);
                setDisplayName(e.target.value);
              }}
            />
            <p className="settings-dialog-field-hint">{t('settings.display_name_hint')}</p>
          </div>

          {languageSwitchingEnabled && (
            <>
              <div className="settings-dialog-section-divider" />
              <div className="settings-dialog-section-title">{t('menu.language_section')}</div>
              <button className="settings-dialog-menu-item" onClick={() => setLanguage('en')}>
                <span>{t('menu.language_en')}</span>
                <span className={`settings-dialog-toggle${language === 'en' ? ' active' : ''}`} />
              </button>
              <button className="settings-dialog-menu-item" onClick={() => setLanguage('sv')}>
                <span>{t('menu.language_sv')}</span>
                <span className={`settings-dialog-toggle${language === 'sv' ? ' active' : ''}`} />
              </button>
            </>
          )}

          {/* Export is the section's only action, and the backend refuses it
              without the admin action, so the section follows that grant. */}
          {exportRequiresAdmin === true && adminCapability && (
            <>
              <div className="settings-dialog-section-divider" />
              <div className="settings-dialog-section-title">{t('settings.admin_section')}</div>
              <button className="settings-dialog-menu-item" onClick={() => onExportGraph?.()}>
                <Download size={14} />
                <span>{t('menu.export_graph')}</span>
              </button>
            </>
          )}

          {authActive && (
            <>
              <div className="settings-dialog-section-divider" />
              <button
                className="settings-dialog-menu-item settings-dialog-menu-item-logout"
                onClick={() => {
                  window.location.href = '/auth/logout';
                }}
              >
                <BoxArrowRight size={14} />
                <span>{t('menu.logout')}</span>
              </button>
            </>
          )}

          <div className="settings-dialog-version">
            {t('settings.version')}:{' '}
            {version ? (sha ? `${version} (${sha})` : version) : t('settings.version_unknown')}
          </div>
        </div>
      </div>

      {statsDialogOpen &&
        stats?.nodes_by_type &&
        createPortal(
          <NodeTypeStatsDialog
            nodesByType={stats.nodes_by_type}
            schema={schema}
            onClose={() => setStatsDialogOpen(false)}
          />,
          document.body
        )}

      {metamodelExplorerOpen &&
        createPortal(
          <MetamodelExplorerBoundary onClose={() => setMetamodelExplorerOpen(false)}>
            <MetamodelExplorerDialog
              schema={schema}
              stats={stats}
              onClose={() => setMetamodelExplorerOpen(false)}
            />
          </MetamodelExplorerBoundary>,
          document.body
        )}
    </div>
  );
}

export default SettingsDialog;
