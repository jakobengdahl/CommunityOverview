import CreateNodeDialog from './CreateNodeDialog';
import EditNodeDialog from './EditNodeDialog';
import ConfirmDialog from './ConfirmDialog';
import InputDialog from './InputDialog';
import CreateSubscriptionDialog from './CreateSubscriptionDialog';
import CreateSkillDialog from './CreateSkillDialog';
import CreateAgentDialog from './CreateAgentDialog';
import AgentRunsDialog from './AgentRunsDialog';
import AgentProposalsDialog from './AgentProposalsDialog';
import CreateActiveKnowledgeCollectionDialog from './CreateActiveKnowledgeCollectionDialog';
import EditEdgeDialog from './EditEdgeDialog';
import NodeDetailDialog from './NodeDetailDialog';
import SettingsDialog from './SettingsDialog';

// Renders App's modal dialog / overlay stack from the state held in
// useDialogState plus the store-driven edit dialogs and their handlers
// (STRUCTURE_REVIEW B1 slice 3). Purely presentational: it opens/closes nothing
// on its own — every transition goes through the setters and handlers App owns,
// so behaviour is identical to the previous inline JSX.
function AppDialogs({
  dialogs,
  t,
  nodes,
  stats,
  // Store-driven dialogs (owned by the graph store, not useDialogState)
  editingNode,
  closeEditingNode,
  detailNode,
  closeDetailNode,
  onCopyNodeLink,
  // AKC intro overlay
  akcShortName,
  akcConfig,
  akcIntroShown,
  onAkcIntroShown,
  // Handlers
  onNodeCreated,
  onNodeUpdate,
  onEdit,
  onEdgeUpdate,
  onDeleteEdge,
  onConfirmDelete,
  onConfirmSaveView,
  onExportGraph,
  onSuggestFixes,
  llmAvailable,
  onConnectSession,
  onRenameSession,
  onConfirmDeleteSession,
  onSaveSubscription,
  onSaveSkill,
  onSaveAgent,
  onSaveAKC,
}) {
  const {
    createNodeType,
    createNodeName,
    setCreateNodeType,
    editingEdge,
    setEditingEdge,
    deleteDialog,
    setDeleteDialog,
    saveViewDialog,
    setSaveViewDialog,
    isSavingView,
    showSubscriptionDialog,
    setShowSubscriptionDialog,
    editingSubscriptionData,
    setEditingSubscriptionData,
    showAgentDialog,
    setShowAgentDialog,
    editingAgentData,
    setEditingAgentData,
    showAgentRunsDialog,
    setShowAgentRunsDialog,
    agentRunsAgentId,
    onViewAgentRuns,
    showAgentProposalsDialog,
    setShowAgentProposalsDialog,
    agentProposalsAgentId,
    onViewAgentProposals,
    skillDialogType,
    setSkillDialogType,
    editingSkillData,
    setEditingSkillData,
    showAKCDialog,
    setShowAKCDialog,
    editingAKCData,
    setEditingAKCData,
    settingsOpen,
    setSettingsOpen,
    connectDialogOpen,
    setConnectDialogOpen,
    renameDialog,
    setRenameDialog,
    deleteSessionDialog,
    setDeleteSessionDialog,
  } = dialogs;

  return (
    <>
      {createNodeType && (
        <CreateNodeDialog
          nodeType={createNodeType}
          initialName={createNodeName}
          onClose={() => setCreateNodeType(null)}
          onSave={onNodeCreated}
        />
      )}

      {editingNode && (
        <EditNodeDialog
          node={editingNode}
          onClose={closeEditingNode}
          onSave={(updates) => onNodeUpdate(editingNode.id, updates)}
        />
      )}

      {detailNode && (
        <NodeDetailDialog
          node={detailNode}
          initialView={detailNode.view}
          onClose={closeDetailNode}
          onCopyLink={onCopyNodeLink}
          onEdit={(nodeId, nodeData) => {
            closeDetailNode();
            onEdit(nodeId, nodeData);
          }}
        />
      )}

      {editingEdge && (
        <EditEdgeDialog
          edge={editingEdge}
          nodes={nodes}
          onClose={() => setEditingEdge(null)}
          onSave={onEdgeUpdate}
          onDelete={(edgeId) => {
            onDeleteEdge(edgeId);
            setEditingEdge(null);
          }}
        />
      )}

      {deleteDialog && (
        <ConfirmDialog
          title={
            deleteDialog.isMultiple
              ? t('delete_node_confirm.title_many', { count: deleteDialog.nodeIds.length })
              : t('delete_node_confirm.title_one', { name: deleteDialog.nodeName })
          }
          message={
            deleteDialog.isMultiple
              ? `${t('delete_node_confirm.message_many')}\n\n• ${deleteDialog.nodeNames
                  .slice(0, 5)
                  .join('\n• ')}${
                  deleteDialog.nodeNames.length > 5
                    ? `\n• ${t('delete_node_confirm.more', { count: deleteDialog.nodeNames.length - 5 })}`
                    : ''
                }`
              : t('delete_node_confirm.message_one')
          }
          confirmText={
            deleteDialog.isMultiple
              ? t('delete_node_confirm.confirm_many')
              : t('delete_node_confirm.confirm_one')
          }
          cancelText={t('delete_node_confirm.keep')}
          confirmStyle="danger"
          icon="delete"
          onConfirm={onConfirmDelete}
          onCancel={() => setDeleteDialog(null)}
        />
      )}

      {saveViewDialog && (
        <InputDialog
          title={t('save_view.title')}
          label={t('save_view.name')}
          placeholder={t('save_view.placeholder')}
          defaultValue={saveViewDialog.name || ''}
          confirmText={t('common.save')}
          cancelText={t('common.cancel')}
          loadingText={t('common.saving')}
          isLoading={isSavingView}
          onConfirm={onConfirmSaveView}
          onCancel={() => setSaveViewDialog(null)}
        />
      )}

      {settingsOpen && (
        <SettingsDialog
          stats={stats}
          onExportGraph={onExportGraph}
          onSuggestFixes={onSuggestFixes}
          onClose={() => setSettingsOpen(false)}
        />
      )}

      {connectDialogOpen && (
        <InputDialog
          title={t('sessions.connect_session_title')}
          label={t('sessions.connect_session_label')}
          placeholder={t('sessions.connect_session_placeholder')}
          confirmText={t('sessions.connect')}
          cancelText={t('common.cancel')}
          onConfirm={onConnectSession}
          onCancel={() => setConnectDialogOpen(false)}
        />
      )}

      {renameDialog && (
        <InputDialog
          title={t('sessions.rename_session_title')}
          label={t('sessions.session_name_label')}
          defaultValue={renameDialog.name}
          confirmText={t('common.save')}
          cancelText={t('common.cancel')}
          allowEmpty
          onConfirm={onRenameSession}
          onCancel={() => setRenameDialog(null)}
        />
      )}

      {deleteSessionDialog && (
        <ConfirmDialog
          title={t('sessions.delete_session_title')}
          message={
            (deleteSessionDialog.connectedOthers > 0
              ? t('sessions.delete_session_message_multi', {
                  count: deleteSessionDialog.connectedOthers,
                })
              : t('sessions.delete_session_message')) +
            (deleteSessionDialog.staged ? `\n\n${t('staged.delete_staged_warning')}` : '')
          }
          confirmText={t('sessions.delete_confirm')}
          cancelText={t('common.cancel')}
          confirmStyle="danger"
          icon="delete"
          onConfirm={onConfirmDeleteSession}
          onCancel={() => setDeleteSessionDialog(null)}
        />
      )}

      {showSubscriptionDialog && (
        <CreateSubscriptionDialog
          onClose={() => {
            setShowSubscriptionDialog(false);
            setEditingSubscriptionData(null);
          }}
          onSave={onSaveSubscription}
          initialData={editingSubscriptionData}
        />
      )}

      {skillDialogType && (
        <CreateSkillDialog
          nodeType={skillDialogType}
          initialName={createNodeName}
          initialData={editingSkillData}
          onClose={() => {
            setSkillDialogType(null);
            setEditingSkillData(null);
          }}
          onSave={onSaveSkill}
        />
      )}

      {showAgentDialog && (
        <CreateAgentDialog
          onClose={() => {
            setShowAgentDialog(false);
            setEditingAgentData(null);
          }}
          onSave={onSaveAgent}
          initialData={editingAgentData}
          onViewRuns={onViewAgentRuns}
          onViewProposals={onViewAgentProposals}
          llmAvailable={llmAvailable}
        />
      )}

      {showAgentRunsDialog && (
        <AgentRunsDialog agentId={agentRunsAgentId} onClose={() => setShowAgentRunsDialog(false)} />
      )}

      {showAgentProposalsDialog && (
        <AgentProposalsDialog
          agentId={agentProposalsAgentId}
          onClose={() => setShowAgentProposalsDialog(false)}
        />
      )}

      {showAKCDialog && (
        <CreateActiveKnowledgeCollectionDialog
          onClose={() => {
            setShowAKCDialog(false);
            setEditingAKCData(null);
          }}
          onSave={onSaveAKC}
          initialData={editingAKCData}
        />
      )}

      {akcShortName && akcConfig && !akcIntroShown && (
        <div
          style={{
            position: 'fixed',
            inset: 0,
            background: 'var(--co-shade-82)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 3000,
          }}
        >
          <div
            style={{
              background: 'var(--co-surface-app)',
              border: 'var(--co-outline)',
              borderRadius: 'var(--co-radius-dialog)',
              padding: '2.5rem 3rem',
              maxWidth: '520px',
              width: '90%',
              textAlign: 'center',
            }}
          >
            <h2 style={{ margin: '0 0 1rem 0', color: 'var(--co-text-strong)' }}>
              Knowledge Collection
            </h2>
            <p
              style={{
                color: 'var(--co-text-subtle)',
                fontSize: '0.95rem',
                lineHeight: 1.65,
                marginBottom: '1.5rem',
              }}
            >
              The AI assistant has been pre-loaded with special collection instructions.
            </p>
            <button
              onClick={onAkcIntroShown}
              style={{
                padding: '0.7rem 2rem',
                background: 'var(--co-warning)',
                color: 'var(--co-text-on-bright)',
                border: 'none',
                borderRadius: '8px',
                fontSize: '0.95rem',
                fontWeight: 600,
                cursor: 'pointer',
              }}
            >
              Open Graph
            </button>
          </div>
        </div>
      )}
    </>
  );
}

export default AppDialogs;
