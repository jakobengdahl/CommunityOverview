import FloatingHeader from './FloatingHeader';
import FloatingSearch from './FloatingSearch';
import FloatingToolbar from './FloatingToolbar';
import ChatPanel from './ChatPanel';
import SessionDrawer from './SessionDrawer';
import useGraphStore from '../store/graphStore';

/**
 * DesktopShell — the desktop chrome: FloatingHeader, SessionDrawer,
 * FloatingSearch, FloatingToolbar and ChatPanel as floating overlays around
 * the canvas, exactly as App.jsx rendered them before the shell split. App.jsx
 * still owns all state and handlers; this component only owns which chrome is
 * on screen for a wide/mouse viewport (see MobileShell for the touch/narrow
 * counterpart, chosen by App.jsx via useViewportMode().isMobile).
 */
function DesktopShell({
  sessionId,
  sessionName,
  graphName,
  branding,
  writeModeProps,
  roster,
  currentClientId,
  onClear,
  onSummonEveryone,
  onOpenFrames,
  drawerOpen,
  onToggleDrawer,
  onCloseDrawer,
  sessions,
  currentSessionId,
  onNewSession,
  onConnectSession,
  onSelectSession,
  onRenameSession,
  onDeleteSession,
  onCopySessionLink,
  onCopySession,
  onCopyTriggerUrl,
  onOpenSettings,
  onOpenFirstRunGuide,
  showPoweredByLink,
  onOpenActivity,
  canvasLocked,
  onToggleLock,
  onEnterFullscreen,
  suspendEscape,
  onCreateNodeForType,
  // Teleport a federated search result to the graph that owns it.
  onTeleportToSourceGraph,
  onCreateAgent,
  onCreateSubscription,
  onSaveView,
  flushBeforeCapture,
  getCaptureState,
  getPreviewNodes,
  onUndoActivity,
  onCreateGroup,
  onCreateActiveKnowledgeCollection,
  llmAvailable,
  akcShortName,
  // The user's "command box only" layout: no separate search or create toolbar.
  hideClassicSurfaces = false,
  annotationContainerRef,
  showMarkupTab = false,
}) {
  return (
    <>
      <FloatingHeader
        graphName={graphName}
        branding={branding}
        drawerOpen={drawerOpen}
        writeModeProps={writeModeProps}
        sessionId={sessionId}
        sessionName={sessionName}
        roster={roster}
        currentClientId={currentClientId}
        onClear={onClear}
        onToggleDrawer={onToggleDrawer}
        onSummonEveryone={onSummonEveryone}
        onEnterPresentation={onEnterFullscreen}
        onOpenFrames={onOpenFrames}
        onCopyLink={onCopySessionLink && ((id) => onCopySessionLink(id, { notify: false }))}
        onRename={onRenameSession}
      >
        <SessionDrawer
          graphName={graphName}
          branding={branding}
          preview={
            drawerOpen
              ? { nodes: getPreviewNodes?.() || [], edges: useGraphStore.getState().edges }
              : null
          }
          open={drawerOpen}
          onClose={onCloseDrawer}
          sessions={sessions}
          currentSessionId={currentSessionId}
          onNewSession={onNewSession}
          onConnectSession={onConnectSession}
          onSelectSession={onSelectSession}
          onRenameSession={onRenameSession}
          onDeleteSession={onDeleteSession}
          onCopySessionLink={onCopySessionLink}
          onCopySession={onCopySession}
          onCopyTriggerUrl={onCopyTriggerUrl}
          onOpenSettings={onOpenSettings}
          onOpenFirstRunGuide={onOpenFirstRunGuide}
          showPoweredByLink={showPoweredByLink}
          onOpenActivity={onOpenActivity}
          canvasLocked={canvasLocked}
          onToggleLock={onToggleLock}
          onEnterFullscreen={onEnterFullscreen}
          suspendEscape={suspendEscape}
        />
      </FloatingHeader>
      {!hideClassicSurfaces && (
        <>
          <FloatingSearch onTeleport={onTeleportToSourceGraph} onCreateNode={onCreateNodeForType} />
          <FloatingToolbar
            annotationContainerRef={annotationContainerRef}
            showMarkupTab={showMarkupTab}
            onCreateNode={onCreateNodeForType}
            onCreateAgent={onCreateAgent}
            onCreateSubscription={onCreateSubscription}
            onSaveView={onSaveView}
            onCreateGroup={onCreateGroup}
            onCreateActiveKnowledgeCollection={onCreateActiveKnowledgeCollection}
          />
        </>
      )}
      {llmAvailable && (
        <ChatPanel
          collectionShortName={akcShortName || undefined}
          flushBeforeCapture={flushBeforeCapture}
          getCaptureState={getCaptureState}
          onUndoActivity={onUndoActivity}
        />
      )}
    </>
  );
}

export default DesktopShell;
