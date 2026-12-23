import { useState, useCallback, useEffect, useLayoutEffect, useMemo, useRef } from 'react';
import {
  GraphCanvas,
  CANVAS_ANNOTATION_TYPES,
  isSafeReferenceUrl,
  trimReferenceTarget,
} from '@community-graph/ui-graph-canvas';
import '@community-graph/ui-graph-canvas/styles';
import useGraphStore from './store/graphStore';
import useUserPreferencesStore from './store/userPreferencesStore';
import { useI18n } from './i18n';
import DesktopShell from './components/DesktopShell';
import MobileShell from './components/MobileShell';
import { useCommandBoxShortcut } from './components/ChatComposer';
import CollectKioskView from './components/CollectKioskView';
import GuideOverlay from './components/GuideOverlay';
import FirstRunGuide, { useFirstRunGuide } from './components/FirstRunGuide';
import EmptyCanvas from './components/EmptyCanvas';
import ContinueSessionPanel, { useContinueSessionPanel } from './components/ContinueSessionPanel';
import ActivityDrawer from './components/ActivityDrawer';
import AppDialogs from './components/AppDialogs';
import NodeAppearanceDialog, { appearanceOperation } from './components/NodeAppearanceDialog';
import ConfirmDialog from './components/ConfirmDialog';
import ExpandChooserDialog from './components/ExpandChooserDialog';
import SaveTemplateDialog from './components/SaveTemplateDialog';
import AppInstallPrompt from './components/AppInstallPrompt';
import * as api from './services/api';
import { teleportToSourceGraph } from './utils/teleport';
import * as sessionStore from './services/sessionStore';
import {
  annotationsToGroups,
  annotationsToOverlays,
  legacyMetadataToAnnotationDocument,
} from './utils/sessionAnnotations';
import { serverStateToMirror, useSharedSession } from './hooks/useSharedSession';
import {
  DEFAULT_REQUEST_TIMEOUT_MS as SYNC_REQUEST_TIMEOUT_MS,
  MEMBERSHIP_OPS,
  hydrateAddedNodes,
} from './services/sessionSyncClient';
import { useSyncConnection } from './hooks/useSyncConnection';
import { useStagedSession } from './hooks/useStagedSession';
import { useStagedOpenNotice } from './hooks/useStagedOpenNotice';
import NewSessionDialog from './components/NewSessionDialog';
import StagedReviewDialog from './components/StagedReviewDialog';
import StagedPendingNotice from './components/StagedPendingNotice';
import { useToolResultCommands } from './hooks/useToolResultCommands';
import { useViewportSummon } from './hooks/useViewportSummon';
import { useSessionFrames } from './hooks/useSessionFrames';
import { usePresentationFrames } from './hooks/usePresentationFrames';
import { isFrameOp } from './utils/sessionFrames';
import SummonNotice from './components/SummonNotice';
import { useViewportMode } from './hooks/useViewportMode';
import { useFullscreenCanvas } from './hooks/useFullscreenCanvas';
import FullscreenExitButton from './components/FullscreenExitButton';
import PresentationFrameControls from './components/PresentationFrameControls';
import FramesPanel from './components/FramesPanel';
import FrameDrawOverlay from './components/FrameDrawOverlay';
import { decideClearAction } from './utils/clearBoard';
import { nodeShareUrl, sessionShareUrl } from './utils/sessionShareUrl';
import { openUrlFocusNode } from './utils/urlFocusNode';
import { showNodeOnCanvas } from './utils/showNodeOnCanvas';
import { dropIntoFreshSession, receiveRemoteSessionDeleted } from './utils/sessionLifecycle';
import {
  agentCreateToCanvas,
  agentUpdateEntries,
  applyEdgeUpdate,
  captureCanvasScope,
  confirmNodeDelete,
  connectNodes,
  createDialogNode,
  createdNodesToCanvas,
  deleteEdgeEverywhere,
  expandNode,
  openAgentEditor,
  persistNewNodes,
  persistNodeUpdates,
  serialChooser,
  setEdgeType,
} from './utils/sessionScopedGraphEdits';
import {
  captureCanvasSession,
  createHistoryReplayQueue,
  replayCanvasHistory,
} from './utils/sessionActivity';
import { createCaptureFlushQueue, syncForSession } from './utils/captureFlush';
import { buildCaptureContents, readyBaseline } from './utils/captureContents';
import { createAnnotationChangeScheduler } from './utils/annotationChangeScheduler';
import { prepareTemplateCapture } from './utils/templateCapture';
import { createSelfEchoDedup } from './utils/selfEchoDedup';
import { applyIngestedImageOptimistically } from './utils/imageIngestApply';
import { shouldPersistSnapshot } from './utils/sessionSnapshotGuard';
import { refusalText } from './utils/stagedReview';
import { marksLegendInsetsFor, readSafeAreaInsets } from './utils/marksLegendInsets';
import { setCardPlacerRef, settleAssistantCards } from './utils/cardPlacement';
import { applyBranding, applyTheme, exportFileStem } from './utils/theme';
import { CommandRegistryContext, createCommandRegistry } from './commands/commandRegistry';
import { buildAppCommands, getTypeLabel } from './commands/appCommands';
import './App.css';

// Ceiling on how long one resyncFromServer call may stay in flight before its
// reentrancy guard self-heals. The call spans up to RESYNC_MAX_FETCHES
// api.getSession() requests plus the replay's node fetches, and the timer
// covers all of them together, not each request. api.js's fetch carries
// no timeout (unlike SessionSyncClient's own outbound ops POST, which bounds
// itself against exactly this: "SSE deployments commonly sit behind Cloud
// Run / an ingress that can hold a half-open request open indefinitely" —
// sessionSyncClient.js), so a hung reload must not permanently disable
// reconnect recovery for the rest of the session (review round 3). Reuses
// that same request's own timeout value (imported, not duplicated — a
// hardcoded copy could silently drift out of sync, review round 6).
const RESYNC_GUARD_TIMEOUT_MS = SYNC_REQUEST_TIMEOUT_MS;
// How many times one resync may fetch the session while the op stream keeps
// running ahead of each payload (see resyncFromServer).
const RESYNC_MAX_FETCHES = 3;

// A broadcast op's node read, bounded like the sync requests: ops apply one
// at a time, so a read that never settles would hold every later op (and a
// held autosave) with it. A read that times out is aborted and counts as
// failed; the race still settles it when a fetch ignores the signal.
function readNodeForRemoteOp(nodeId) {
  const controller = new AbortController();
  let timer;
  return Promise.race([
    api.getNodeDetails(nodeId, { signal: controller.signal }),
    new Promise((_, reject) => {
      timer = setTimeout(() => {
        controller.abort();
        reject(new Error('node read timed out'));
      }, SYNC_REQUEST_TIMEOUT_MS);
    }),
  ]).finally(() => clearTimeout(timer));
}

const _urlParams = new URLSearchParams(window.location.search);
const _collectShortName = _urlParams.get('collect');
const _akcShortName = _urlParams.get('akc');
// Opened without a link that decides what the canvas shows: only then are
// recent sessions offered to continue.
const _openedWithoutLink = !['session', 'view', 'node', 'akc', 'collect'].some((key) =>
  _urlParams.get(key)
);

// Reflect the active session id in the URL so it can be shared/bookmarked
// (design 3.6). replaceState avoids polluting history on every switch.
function reflectSessionUrl(id) {
  try {
    const url = new URL(window.location.href);
    url.searchParams.set('session', id);
    window.history.replaceState({}, '', url);
  } catch {
    // ignore — URL reflection is best-effort
  }
}

// A consumed ?node= is dropped, so neither a reload nor a later session switch
// opens the card again.
function clearUrlFocusNode() {
  try {
    const url = new URL(window.location.href);
    url.searchParams.delete('node');
    window.history.replaceState({}, '', url);
  } catch {
    // ignore — URL reflection is best-effort
  }
}

function App() {
  const akcShortName = _akcShortName;
  const {
    nodes,
    edges,
    schema,
    highlightedNodeIds,
    hiddenNodeIds,
    hiddenEdgeIds,
    dimmedNodeIds,
    dimmedEdgeIds,
    edgeIntensity,
    clearGroupsFlag,
    canvasBaselineEpoch,
    addNodesToVisualization,
    publishMembership,
    setMembershipPublisher,
    updateVisualization,
    toggleNodeVisibility,
    toggleEdgeVisibility,
    setHiddenNodeIds,
    setHiddenEdgeIds,
    dimNodes,
    restoreNodes,
    setDimmedNodeIds,
    dimEdges,
    restoreEdges,
    setDimmedEdgeIds,
    setEdgeIntensity,
    stats,
    setStats,
    llmAvailable,
    canWrite,
    setLlmAvailable,
    setAccessCapabilities,
    setModelProfilesCapability,
    editingNode,
    setEditingNode,
    closeEditingNode,
    removeNode,
    removeEdge,
    updateEdgeData,
    setNodes,
    setEdges,
    presentation,
    setConfig,
    focusNodeId,
    focusSelect,
    clearFocusNode,
    setFocusNodeId,
    setGuideSearchInput,
    pendingGroups,
    setPendingGroups,
    pendingAnnotations,
    setPendingAnnotations,
    setSelectedGraphNodes,
    setDetailNode,
    detailNode,
    closeDetailNode,
    clearVisualization,
    federationDepth,
    setFederationDepth,
    showMinimap,
    nodePreviewEnabled,
    canvasLocked,
    setCanvasLocked,
    nodeMarks,
    pulsedNodeIds,
    startGuide,
    getNodeColor,
    shapeOverrides,
    typeShapes,
    closeMenusSignal,
    resetSessionScopedState,
    editingEdge,
    setEditingEdge,
    deleteDialog,
    setDeleteDialog,
  } = useGraphStore();

  const { t, setLanguage, language } = useI18n();

  const urlGuideStartedRef = useRef(false);
  const urlFocusNodeLoadedRef = useRef(false);
  const urlSessionBootstrapRef = useRef(null);
  const latestViewport = useRef(null);
  const dialogOpenRef = useRef(false);
  const lastEscapeRef = useRef(0);
  const [appearanceDialog, setAppearanceDialog] = useState(null);
  const [appearancePreview, setAppearancePreview] = useState(null);
  const [appearanceError, setAppearanceError] = useState(null);
  const appearancePendingRef = useRef(null);
  const appRef = useRef(null);
  const canvasContainerRef = useRef(null);
  // Image annotation ids this browser has already rendered optimistically
  // (handleImageIngest below); see createSelfEchoDedup for why the confirming
  // SSE echo of the same op must be swallowed, not reapplied.
  const selfIngestedImageAnnotationIdsRef = useRef(createSelfEchoDedup());
  // Presentation mode: the fullscreen canvas plus a read-only canvas and the
  // session name as a title.
  const { enterFullscreenCanvas, exitFullscreenCanvas, fullscreenCanvasActive } =
    useFullscreenCanvas(appRef);
  const presentationActiveRef = useRef(false);
  useLayoutEffect(() => {
    presentationActiveRef.current = fullscreenCanvasActive;
  }, [fullscreenCanvasActive]);
  const [notification, setNotification] = useState(null);
  const [isOffline, setIsOffline] = useState(() => window.navigator?.onLine === false);
  const [saveViewDialog, setSaveViewDialog] = useState(null);
  const [templateDialog, setTemplateDialog] = useState(null);
  const templateDialogIdRef = useRef(0);
  const templateSelectionRef = useRef([]);
  const [showSubscriptionDialog, setShowSubscriptionDialog] = useState(false);
  const [editingSubscriptionData, setEditingSubscriptionData] = useState(null);
  const [showAgentDialog, setShowAgentDialog] = useState(false);
  const [editingAgentData, setEditingAgentData] = useState(null);
  const [showAgentRunsDialog, setShowAgentRunsDialog] = useState(false);
  const [agentRunsAgentId, setAgentRunsAgentId] = useState(null);
  const [showAgentProposalsDialog, setShowAgentProposalsDialog] = useState(false);
  const [agentProposalsAgentId, setAgentProposalsAgentId] = useState(null);
  const [createNodeType, setCreateNodeType] = useState(null);
  const [createNodeName, setCreateNodeName] = useState('');
  // Flow position of the toolbar drop that opened the current create dialog;
  // null when it was opened any other way. Cleared only once a create
  // succeeds: a failed one leaves the dialog open, and its retry still lands there.
  const dropPositionRef = useRef(null);
  const createAtDropPosition = useCallback(async (create) => {
    const result = await create(dropPositionRef.current || undefined);
    dropPositionRef.current = null;
    return result;
  }, []);
  const [createGroupSignal, setCreateGroupSignal] = useState(0);
  const [saveViewSignal, setSaveViewSignal] = useState(0);
  const [isSavingView, setIsSavingView] = useState(false);
  const [skillDialogType, setSkillDialogType] = useState(null);
  const [editingSkillData, setEditingSkillData] = useState(null);
  const [showAKCDialog, setShowAKCDialog] = useState(false);
  const [editingAKCData, setEditingAKCData] = useState(null);
  const [akcIntroShown, setAkcIntroShown] = useState(false);
  const [akcConfig, setAkcConfig] = useState(null);

  useEffect(() => {
    const request = (event) => {
      viewDialogRequestedRef.current = event.detail?.name || true;
      setSaveViewSignal((prev) => prev + 1);
    };
    window.addEventListener('request-save-view', request);
    return () => window.removeEventListener('request-save-view', request);
  }, []);

  // ── Session navigation state ────────────────────────────────────────────
  // The visualization session ID doubles as the working-session identity.
  // It is state (not a constant) so the user can switch sessions; the SSE
  // stream and state uploads reconnect automatically when it changes.
  // StrictMode calls the initializer below twice and React 19 keeps the first
  // result, so a second call must return the same id its side effects named.
  const initialSessionIdRef = useRef(null);
  const [sessionId, setSessionIdState] = useState(() => {
    if (initialSessionIdRef.current) return initialSessionIdRef.current;
    const urlSession = _urlParams.get('session');
    const initial = sessionStore.isValidSessionId(urlSession)
      ? urlSession
      : api.generateVisualizationSessionId();
    api.setActiveSessionForRequests(initial);
    // A linked session may be staged: hold graph writes until its load says.
    // So may the starting one, until the capabilities say whether the app
    // starts in a server-created session of the installation's default mode.
    api.setSessionModeUnknown(initial);
    initialSessionIdRef.current = initial;
    return initial;
  });
  // Written together with the state, not from an effect: a switch bumps the
  // session epoch before React re-renders, and the ?view= load must not see the
  // previous id in that gap.
  const sessionIdRef = useRef(sessionId);
  // Bumped on every session switch. A broadcast op is bound to the generation
  // it arrived in and stops at its next step once that is no longer current,
  // so nothing queued in the session left behind lands in the next one.
  const sessionGenerationRef = useRef(0);
  // Broadcast ops apply one at a time, in stream order: a replace awaiting its
  // node reads must not draw its annotations over a later op's. A switch
  // starts a new chain, so an op left behind cannot hold the new session's.
  const remoteOpsChainRef = useRef(Promise.resolve());
  const setSessionId = useCallback((id) => {
    if (id !== sessionIdRef.current) {
      setTemplateDialog(null);
      useGraphStore.getState().setCanWrite(null);
      sessionGenerationRef.current += 1;
      appearancePendingRef.current = null;
      setAppearanceDialog(null);
      setAppearancePreview(null);
      setAppearanceError(null);
      remoteOpsChainRef.current = Promise.resolve();
    }
    sessionIdRef.current = id;
    // Before any request is made from the new session: graph requests carry a
    // session's header only while it is the active one and known staged.
    api.setActiveSessionForRequests(id);
    useGraphStore.getState().bindChatSession(id);
    setSessionIdState(id);
  }, []);
  // The starting session's stored thread comes back on a reload of the tab.
  useEffect(() => {
    useGraphStore.getState().bindChatSession(sessionIdRef.current);
  }, []);
  const [drawerOpen, setDrawerOpen] = useState(false);
  // Set once the user switches session: the continue panel then has done its job.
  const [userSwitchedSession, setUserSwitchedSession] = useState(false);
  // Annotations and group boxes live only in the canvas, never in the graph
  // store, so the last snapshot is where App learns the canvas holds them.
  const [canvasHasAnnotations, setCanvasHasAnnotations] = useState(false);
  // Independent viewport signals (WAVE 0 mobile-shell enabler) — isMobile is a
  // width breakpoint, isCoarsePointer is an input-type signal; neither implies
  // the other (e.g. a touch-enabled laptop is coarse but not mobile-width).
  const { isMobile, isCoarsePointer, width } = useViewportMode();
  const [desktopAnnotationContainer, setDesktopAnnotationContainer] = useState(null);
  // The mobile annotate sheet's content DOM node (MobileShell renders it,
  // GraphCanvas portals AnnotationToolbox into it) — see MobileShell.jsx's
  // component doc comment and GraphCanvas's annotationToolboxPortalContainer
  // prop. null whenever the sheet is closed or MobileShell isn't mounted.
  const [mobileAnnotationContainer, setMobileAnnotationContainer] = useState(null);
  // The EDIT-time counterpart of mobileAnnotationContainer above
  // (task-annotation-responsive-bottom-toolbox): the mobile Edit sheet's own
  // content DOM node, and the `{open, close}` pair MobileShell hands up so a
  // node component deep inside GraphCanvas can ask MobileShell's own
  // `useSurfaceManager` instance to open/close the `'detail'` surface — see
  // MobileShell.jsx's component doc comment. Starts `null` (not stable
  // no-ops): GraphCanvas's `editSheet.capable` is gated on this being
  // present, so a node's Edit button correctly falls back to the floating
  // menu rather than silently no-op'ing during the one-paint window between
  // MobileShell mounting and its own ready-effect actually firing.
  const [mobileAnnotationEditContainer, setMobileAnnotationEditContainer] = useState(null);
  const [detailSheetController, setDetailSheetController] = useState(null);
  const [activityOpen, setActivityOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [connectDialogOpen, setConnectDialogOpen] = useState(false);
  const [renameDialog, setRenameDialog] = useState(null);
  const [deleteSessionDialog, setDeleteSessionDialog] = useState(null);
  // Pending clear-board confirmation. null when closed; { locked: boolean }
  // otherwise — the locked variant shows a stronger warning (see requestClear).
  const [clearConfirm, setClearConfirm] = useState(null);
  const [sessionsVersion, setSessionsVersion] = useState(0);
  const sessions = useMemo(() => sessionStore.listSessions(), [sessionsVersion]);
  // Entries saved before the store recorded content stay unlisted until the
  // server says whether they hold any; a gone session (404) never will.
  useEffect(() => {
    sessionStore.unsettledSessionIds().forEach((id) => {
      api.getSession(id).then(
        (payload) => {
          sessionStore.settleSession(
            id,
            Boolean(payload?.state?.node_refs?.length || payload?.state?.annotations?.length)
          );
          setSessionsVersion((v) => v + 1);
        },
        (error) => {
          if (error?.status !== 404) return;
          sessionStore.settleSession(id, false);
          setSessionsVersion((v) => v + 1);
        }
      );
    });
  }, []);
  // A session is "named" once the user has given it a title; the clear-board
  // guard treats named boards as worth protecting (unnamed ones clear freely).
  // Read from the whole index: a named session is not listed until it has
  // content, but its title still shows.
  const currentSessionName = useMemo(
    () => sessionStore.getSession(sessionId)?.name || '',
    [sessionsVersion, sessionId] // eslint-disable-line react-hooks/exhaustive-deps
  );

  // ── Realtime sync (design step 6) ───────────────────────────────────────
  // The sync client owns the op-protocol stream and op emission for the active
  // session. Its create / connect / teardown lifecycle and the connection-scoped
  // state (remote positions/annotations, roster, remote selections, op-stream
  // readiness) live in useSyncConnection (STRUCTURE_REVIEW B1 slice 2); handlers
  // are routed through syncHandlersRef so the long-lived client always calls the
  // latest closures. Positions arriving from other clients reach the canvas via
  // remotePositions.
  const {
    syncRef,
    syncHandlersRef,
    ensureSyncConnected,
    remotePositions,
    setRemotePositions,
    animatedLayout,
    setAnimatedLayout,
    remoteAnnotationOps,
    setRemoteAnnotationOps,
    roster,
    setRoster,
    remoteSelections,
    setRemoteSelections,
    remoteLeases,
    setRemoteLeases,
    opStreamReady,
    savedShapes,
    savedShapesRevision,
    refreshSavedShapes,
  } = useSyncConnection(sessionId);
  // The active session's write mode and staged changes
  // (docs/SESSION_OVERLAY_CONTRACT.md §17).
  const {
    writeMode: sessionWriteMode,
    items: stagedItems,
    pendingCount: stagedPendingCount,
    diffRead: stagedDiffRead,
    diffError: stagedDiffError,
    stagedStates,
    adoptWriteMode,
    adoptSessionPayload,
    markModeUnknown,
    forgetSession: forgetStagedSession,
    refreshDiff: refreshStagedDiff,
    handleSessionOp: handleStagedSessionOp,
  } = useStagedSession(sessionId);
  // api.js's own messages (held writes, a changed session) in the UI language.
  useEffect(() => {
    api.setMessageTranslator(t);
  }, [t]);
  // The signed-in user's layout choice, read once per page load: signing in as
  // another user reloads the page and so reads that user's value.
  const loadUserPreferences = useUserPreferencesStore((state) => state.load);
  useEffect(() => {
    loadUserPreferences();
  }, [loadUserPreferences]);
  // Without the assistant there is no command box to take over their work.
  const hideClassicSurfaces =
    useUserPreferencesStore((state) => state.preferences.hideClassicSurfaces) && llmAvailable;
  useCommandBoxShortcut(llmAvailable);
  const preferencesSignedIn = useUserPreferencesStore((state) => state.signedIn);
  const handleToggleCommandBoxOnly = useCallback(async () => {
    const { preferences, setHideClassicSurfaces } = useUserPreferencesStore.getState();
    await setHideClassicSurfaces(!preferences.hideClassicSurfaces);
    // The box announces a failed save, as for any command.
    if (useUserPreferencesStore.getState().saveFailed) throw new Error('preference not saved');
  }, []);
  const sessionWriteModeRef = useRef(sessionWriteMode);
  sessionWriteModeRef.current = sessionWriteMode;
  const setStoreWriteMode = useGraphStore((state) => state.setSessionWriteMode);
  useEffect(() => {
    setStoreWriteMode(sessionWriteMode);
  }, [sessionWriteMode, setStoreWriteMode]);
  const [stagedAvailable, setStagedAvailable] = useState(false);
  const stagedAvailableRef = useRef(false);
  stagedAvailableRef.current = stagedAvailable;
  // The browser-made id the app opened in without a ?session= link, until
  // the capabilities settle how it starts (settleStartingSession).
  const startingSessionRef = useRef(null);
  const settleStartingSessionRef = useRef(null);
  // While the start is settled its mode bar is not shown: graph writes are
  // held meanwhile, and its Retry would settle the start before the
  // capabilities say how it starts. An installation without staging sees no
  // bar at all, as before.
  const [settlingStartId, setSettlingStartId] = useState(() =>
    sessionStore.isValidSessionId(_urlParams.get('session')) ? null : sessionIdRef.current
  );
  const [defaultWriteMode, setDefaultWriteMode] = useState('direct');
  const defaultWriteModeRef = useRef('direct');
  defaultWriteModeRef.current = defaultWriteMode;
  const [newSessionDialogOpen, setNewSessionDialogOpen] = useState(false);
  const [stagedReviewOpen, setStagedReviewOpen] = useState(false);
  const stagedOpenNotice = useStagedOpenNotice({
    sessionId,
    linkedSessionId: sessionStore.isValidSessionId(_urlParams.get('session'))
      ? _urlParams.get('session')
      : null,
    writeMode: sessionWriteMode,
    pendingCount: stagedPendingCount,
    diffRead: stagedDiffRead,
  });
  const { noteOpened: noteSessionOpened, dismiss: dismissStagedOpenNotice } = stagedOpenNotice;
  const [switchToStagedConfirm, setSwitchToStagedConfirm] = useState(false);
  // Sessions this tab is deleting, so its own delete notice is told apart from
  // one another tab of the same browser (same client id) caused.
  const locallyDeletingRef = useRef(new Set());
  // A deleted direct id can be opened again (a link recreates it): once this
  // tab switches to it, a later delete of it is someone else's again.
  // Not while its delete is still in flight, or the delete's own notice would
  // read as someone else's and the session be left twice.
  const deletesInFlightRef = useRef(new Set());
  const previousSessionIdRef = useRef(sessionId);
  useEffect(() => {
    if (previousSessionIdRef.current === sessionId) return;
    previousSessionIdRef.current = sessionId;
    if (!deletesInFlightRef.current.has(sessionId)) locallyDeletingRef.current.delete(sessionId);
  }, [sessionId]);
  // Sessions this tab is deleting that the server's notice says were staged,
  // even if this tab had not learnt it: they are replaced by staged ones.
  const deletedStagedRef = useRef(new Set());
  const applyServerSessionRef = useRef(null);
  // Guards resyncFromServer against overlapping reconnects (review round 2):
  // a flaky connection can drop and reconnect more than once before a slow
  // reload request settles, and running two resyncs concurrently would
  // replay the same pending ops twice and show a duplicate recovery toast.
  // resyncGuardTokenRef lets a request that eventually settles after its own
  // timeout guard already self-cleared (review round 3 — api.js's fetch has
  // no timeout, unlike SessionSyncClient's own outbound ops POST, so a hung
  // GET must not wedge reconnect recovery forever) recognise it is no longer
  // the current owner and not stomp on a newer resync that started meanwhile.
  // Holds `{ client }`, the sync client the in-flight resync was started
  // for (null when idle), not a bare boolean or a session id: a slow resync
  // for the session being left must not swallow the first resync of the
  // session just switched to, and switching away and back builds a new
  // client for the same id whose first resync must not be swallowed either.
  const resyncInFlightRef = useRef(null);
  const resyncGuardTokenRef = useRef(0);
  // Ops the sync client has told us (via onDropped) were terminally rejected
  // by the server — 400/413/404/410, never retryable — since the current
  // resyncFromServer call captured its `pendingOpsBefore` snapshot (review
  // round 10). A drop concurrent with a resync's own getSession() wait can
  // otherwise resurrect the rejected content: the op is gone from a second
  // capture taken after the wait (so a plain "union the two reads" keeps it
  // only via the *first* capture, which predates the drop), gets folded into
  // the sync baseline as if it had synced successfully, and gets replayed
  // onto the canvas — silently undoing the very rejection the "change not
  // saved" notice just reported. The reentrancy guard suppresses onDropped's
  // *own* resync call while one is already in flight for the same sync
  // client and its guard timer has not fired, so that in-flight call is the
  // only thing that will ever act on this — it reads and clears this set for
  // itself right before finalising which ops to fold/replay. A resync for a
  // newer client, or one started after the guard timer fired, is not
  // suppressed: it supersedes the older call by token, which stops at its
  // next checkpoint, so whichever call reads this set next is the newer one.
  const recentlyDroppedOpsRef = useRef(new Set());
  // MCP tool-result push application (external AI agent commands → canvas) and
  // the legacy SSE push stream. The op-stream `command` events are wired below
  // through syncHandlersRef and route through these same appliers. Pulse
  // commands (external pulse-trigger URLs) share the channel and dedup.
  // Join a session's op stream, reloading from seq 0 unless a client already
  // holds a baseline for it. Connecting stores the session on the server, so
  // every session the app creates is stored at once (design D15) and the
  // assistant always finds its state.
  const connectSessionStream = useCallback(
    (id) => {
      if (syncRef.current?.sessionId === id) {
        ensureSyncConnected(id);
        return;
      }
      ensureSyncConnected(id)?.setBaseline({}, { seq: 0 });
    },
    [syncRef, ensureSyncConnected]
  );
  // A push the server applied membership for materialised the session.
  const joinPushedSession = useCallback(
    () => connectSessionStream(sessionId),
    [sessionId, connectSessionStream]
  );
  const { applyToolResultCommand, applyPulseCommand } = useToolResultCommands({
    sessionId,
    opStreamReady,
    syncRef,
    onServerMembership: joinPushedSession,
  });
  // The built-in assistant's layout and annotation tools write the stored
  // session, like an MCP push does, so their changes arrive the same way.
  useEffect(() => {
    window.addEventListener('chat-session-view-changed', joinPushedSession);
    return () => window.removeEventListener('chat-session-view-changed', joinPushedSession);
  }, [joinPushedSession]);

  // Apply a single remote op incrementally onto the local store + canvas. This
  // touches only the entities the op names, so a concurrent local edit is never
  // clobbered (unlike a wholesale reload). The sync client has already folded
  // the op into its baseline, so the store changes here do not echo back out.
  // The actual canvas-mutating half of an annotation create/update — shared by
  // applyRemoteOp's claim-gated case below (a genuine remote op, or one of an
  // image ingest's two racing deliveries — see createSelfEchoDedup) and by
  // onLocalAnnotationsApplied (this client's own op just acked with a fresh
  // server version — see sessionSyncClient.js's _flush). The two callers must
  // NOT share the claim() gate: onLocalAnnotationsApplied's id was never
  // markPending'd for an image-ingest race (that mechanism is scoped to the
  // dedicated ingest endpoint, never the ops queue this ack comes from), but
  // claim() cannot tell "an id that happens to collide with an unrelated
  // in-flight ingest race" apart from "the second half of that race" — routing
  // an ack through claim() risks consuming a marker the real echo still needs
  // (e.g. an image annotation moved immediately after being pasted, before its
  // own echo has arrived), silently reverting that move when the stale echo
  // then lands unguarded.
  const applyAnnotationUpsertToCanvas = useCallback(
    (ann) => {
      if (!ann || !ann.id) return false;
      if (ann.kind === 'group') {
        const [group] = annotationsToGroups([ann]).groups;
        setRemoteAnnotationOps((prev) => [
          ...(prev || []),
          { action: 'upsert-group', group, members: ann.member_node_ids || [] },
        ]);
      } else {
        const [overlay] = annotationsToOverlays([ann]);
        if (overlay)
          setRemoteAnnotationOps((prev) => [
            ...(prev || []),
            { action: 'upsert-overlay', overlay },
          ]);
      }
      return true;
    },
    [setRemoteAnnotationOps]
  );

  // When each edge was last removed by a remote op (a running count), so a
  // composed re-read still in flight does not put back an edge removed after
  // it started.
  // inFlight counts the re-reads started at each seq (several can share one).
  const edgeRemovalSeqRef = useRef({ seq: 0, removed: new Map(), inFlight: new Map() });
  // Autosave holds released once the canvas has drawn what a broadcast
  // queued: each waits for the commit of the tick it was queued with, and
  // App's effects run after GraphCanvas's in that commit, so the snapshot a
  // release may request renders with the drawn nodes.
  const layoutReleasesRef = useRef({ tick: 0, pending: [] });
  const [layoutReleaseTick, setLayoutReleaseTick] = useState(0);
  useEffect(() => {
    const releases = layoutReleasesRef.current;
    const due = releases.pending.filter((entry) => entry.tick <= layoutReleaseTick);
    releases.pending = releases.pending.filter((entry) => entry.tick > layoutReleaseTick);
    due.forEach((entry) => entry.release());
  }, [layoutReleaseTick]);
  const releaseAfterDraw = useCallback((release) => {
    const releases = layoutReleasesRef.current;
    releases.tick += 1;
    releases.pending.push({ tick: releases.tick, release });
    setLayoutReleaseTick(releases.tick);
  }, []);
  const applyRemoteOp = useCallback(
    async (op, heldLayoutRelease = null, generation = sessionGenerationRef.current) => {
      const isCurrent = () => sessionGenerationRef.current === generation;
      if (!isCurrent()) {
        heldLayoutRelease?.();
        return false; // queued in a session since left
      }
      const store = useGraphStore.getState();
      if (
        (op?.op === 'edges_added' || op?.op === 'edges_updated') &&
        api.isActiveSessionPossiblyStaged()
      ) {
        // In a staged session the edge an op carries is staged content, and
        // the stream reaches anyone holding the session id: read it from the
        // composed view instead, which asks the authorization hook
        // (docs/SESSION_OVERLAY_CONTRACT.md §15).
        const removalsAtStart = edgeRemovalSeqRef.current.seq;
        const inFlight = edgeRemovalSeqRef.current.inFlight;
        inFlight.set(removalsAtStart, (inFlight.get(removalsAtStart) || 0) + 1);
        const onCanvas = new Set(store.nodes.map((n) => n.id));
        const wanted = (op.edges || []).filter(
          (e) => e && e.id && onCanvas.has(e.source) && onCanvas.has(e.target)
        );
        const sources = [...new Set(wanted.map((e) => e.source))];
        let reads;
        try {
          reads = await Promise.all(sources.map((id) => readNodeForRemoteOp(id).catch(() => null)));
        } finally {
          const left = inFlight.get(removalsAtStart) - 1;
          if (left > 0) inFlight.set(removalsAtStart, left);
          else inFlight.delete(removalsAtStart);
        }
        if (!isCurrent()) return false; // switched away while fetching
        const listed = new Map(reads.flatMap((r) => r?.edges || []).map((e) => [e.id, e]));
        const have = new Set(useGraphStore.getState().edges.map((e) => e.id));
        const fresh = wanted.map((e) => listed.get(e.id)).filter(Boolean);
        fresh.filter((e) => have.has(e.id)).forEach((e) => updateEdgeData(e.id, e));
        // Only an add adds, and not an edge a later op removed while this
        // read was in flight (the sync baseline already has that removal).
        const added =
          op.op === 'edges_added'
            ? fresh.filter(
                (e) =>
                  !have.has(e.id) &&
                  !((edgeRemovalSeqRef.current.removed.get(e.id) ?? -1) > removalsAtStart)
              )
            : [];
        if (added.length) addNodesToVisualization([], added);
        return fresh.length > 0;
      }
      switch (op?.op) {
        case 'nodes_added':
        case 'nodes_replaced': {
          // A replace (a saved-view load or clear anywhere) keeps only the
          // nodes it names; both then draw the named nodes this canvas lacks.
          // This is the only place a node joins the canvas, this browser's
          // own adds included: they are drawn from what they were sent with,
          // and a node an own replace carries is redrawn from it, so a view
          // load places a node already shown where the view has it.
          const keep = new Set(op.node_ids || []);
          const client = syncRef.current;
          const sent = client?.takeSentNodes(op.node_ids);
          const dropped =
            op.op === 'nodes_replaced'
              ? store.nodes.filter((n) => !keep.has(n.id) || sent?.nodes.has(n.id))
              : [];
          dropped.forEach((n) => removeNode(n.id));
          // The op carries the layout it leaves (positions, hidden ids, a
          // loaded view's annotations); until all of it is drawn, autosave
          // waits, so no part of it is saved back as this user's change. A
          // streamed op's hold was taken when it was queued (onRemoteOps).
          const release = heldLayoutRelease || client?.holdLayoutSave() || (() => {});
          const releaseSoon = () => releaseAfterDraw(release);
          const droppedIds = new Set(dropped.map((n) => n.id));
          const shown = new Set(store.nodes.map((n) => n.id));
          const moved = Object.fromEntries(
            Object.entries(op.positions || {}).filter(
              ([id]) => shown.has(id) && !droppedIds.has(id)
            )
          );
          if (Object.keys(moved).length)
            setRemotePositions((prev) => ({ ...(prev || {}), ...moved }));
          // Only a replace carries a view's hidden ids and annotations, and
          // only for a replace does the mirror fold them (applyOpToMirror).
          const isReplace = op.op === 'nodes_replaced';
          if (isReplace && Array.isArray(op.hidden_node_ids)) setHiddenNodeIds(op.hidden_node_ids);
          if (isReplace && op.inserted_shape_overrides) {
            useGraphStore.setState((state) => ({
              shapeOverrides: { ...state.shapeOverrides, ...op.inserted_shape_overrides },
              shapeRevisions: Object.fromEntries(
                Object.entries({ ...state.shapeRevisions, ...op.inserted_shape_revisions }).map(
                  ([key, revision]) => [key, Math.max(revision, state.shapeRevisions[key] || 0)]
                )
              ),
            }));
          }
          const drawAnnotations = () => {
            if (!isReplace || !Array.isArray(op.annotations)) return;
            const removed = op.removed_annotation_ids || [];
            if (removed.length)
              setRemoteAnnotationOps((prev) => [
                ...(prev || []),
                ...removed.map((id) => ({ action: 'delete', id })),
              ]);
            op.annotations.forEach(applyAnnotationUpsertToCanvas);
          };
          // An own add's result edges between nodes already on the canvas
          // have no node to hydrate them with: draw those from what was sent.
          const drawSentEdges = () => {
            const now = useGraphStore.getState();
            const onCanvas = new Set(now.nodes.map((n) => n.id));
            const haveEdges = new Set(now.edges.map((e) => e.id));
            const edges = (sent?.edges || []).filter(
              (e) =>
                e?.id && !haveEdges.has(e.id) && onCanvas.has(e.source) && onCanvas.has(e.target)
            );
            if (edges.length) addNodesToVisualization([], edges);
            return edges.length > 0;
          };
          const have = new Set(useGraphStore.getState().nodes.map((n) => n.id));
          const missing = (op.node_ids || []).filter((id) => !have.has(id));
          if (!missing.length || !client) {
            const drew = drawSentEdges();
            drawAnnotations();
            releaseSoon();
            sent?.onDrawn();
            return dropped.length > 0 || drew;
          }
          // The only case here with an internal await, so the only one where
          // the session or its membership can change out from under it: a
          // session switch mid-fetch (review round 5), or a membership change
          // that lands before the reads settle (hydrateAddedNodes).
          let read;
          try {
            read = await hydrateAddedNodes(client, missing, readNodeForRemoteOp, sent);
          } catch (err) {
            release();
            throw err;
          }
          if (!isCurrent() || syncRef.current !== client) {
            release();
            return false; // switched away while fetching
          }
          const { nodes: addNodes, edges: addEdges } = read;
          // Seed positions from the sync baseline: the originator emits nodes_added
          // then node_moved as separate ops, so by the time this async resolve
          // finishes the follow-up position is already folded into the baseline.
          // Placing the node here (rather than relying on the racing remotePositions
          // op, which is dropped when the node isn't mounted yet) prevents the node
          // from settling at an auto-layout spot and re-emitting a wrong position.
          if (addNodes.length) {
            // Where the op placed each node; the server gives every node it
            // brings in a position.
            const positioned = addNodes.map((n) => {
              const pos = syncRef.current?.baselinePosition(n.id);
              return pos ? { ...n, _savedPosition: pos } : n;
            });
            addNodesToVisualization(positioned, addEdges);
            drawSentEdges();
            drawAnnotations();
            releaseSoon();
            sent.onDrawn();
            return true;
          }
          const drew = drawSentEdges();
          drawAnnotations();
          releaseSoon();
          return drew || dropped.length > 0;
        }
        case 'node_shape_set':
        case 'type_shape_set': {
          const node = op.op === 'node_shape_set';
          useGraphStore.setState((state) => {
            const shapeOverrides = { ...state.shapeOverrides };
            const typeShapes = { ...state.typeShapes };
            const map = node ? shapeOverrides : typeShapes;
            const key = node ? op.node_id : op.type;
            if (op.selection == null) delete map[key];
            else
              Object.defineProperty(map, key, {
                value: op.selection,
                enumerable: true,
                configurable: true,
                writable: true,
              });
            if (!node && op.clear_node_id != null) {
              delete shapeOverrides[op.clear_node_id];
              if (op.restore_selection != null) {
                Object.defineProperty(shapeOverrides, op.clear_node_id, {
                  value: op.restore_selection,
                  enumerable: true,
                  configurable: true,
                  writable: true,
                });
              }
            }
            return {
              shapeOverrides,
              typeShapes,
              shapeRevisions: Object.fromEntries(
                Object.entries({ ...state.shapeRevisions, ...op.revisions }).map(
                  ([key, revision]) => [key, Math.max(revision, state.shapeRevisions[key] || 0)]
                )
              ),
            };
          });
          return true;
        }
        case 'nodes_removed': {
          const removeIds = op.node_ids || [];
          const existing = new Set(store.nodes.map((n) => n.id));
          removeIds.forEach((id) => removeNode(id));
          return removeIds.some((id) => existing.has(id));
        }
        case 'nodes_hidden': {
          const current = store.hiddenNodeIds || [];
          const currentSet = new Set(current);
          const additions = (op.node_ids || []).filter((id) => !currentSet.has(id));
          if (!additions.length) return false;
          setHiddenNodeIds(Array.from(new Set([...current, ...additions])));
          return true;
        }
        case 'nodes_shown': {
          const drop = new Set(op.node_ids || []);
          if (!(store.hiddenNodeIds || []).some((id) => drop.has(id))) return false;
          setHiddenNodeIds((store.hiddenNodeIds || []).filter((id) => !drop.has(id)));
          return true;
        }
        case 'edges_added': {
          // A collaborator drew an edge between nodes already present here. Its
          // endpoints are in the graph, so render it directly; addNodesToVisualization
          // dedupes by edge id, so a redraw after a later re-hydration is harmless.
          const list = (op.edges || []).filter((e) => e && e.id);
          const haveEdges = new Set(store.edges.map((e) => e.id));
          const missingEdges = list.filter((e) => !haveEdges.has(e.id));
          if (missingEdges.length) {
            addNodesToVisualization([], missingEdges);
            return true;
          }
          return false;
        }
        case 'edges_removed': {
          const removeIds = op.edge_ids || [];
          const removals = edgeRemovalSeqRef.current;
          removeIds.forEach((id) => {
            removals.seq += 1;
            removals.removed.set(id, removals.seq);
          });
          if (removals.removed.size > 1000) {
            // Forget only removals no re-read still in flight could compare
            // against.
            const oldest = Math.min(removals.seq, ...removals.inFlight.keys());
            for (const [id, seq] of removals.removed) {
              if (seq <= oldest) removals.removed.delete(id);
            }
          }
          const existing = new Set(store.edges.map((e) => e.id));
          removeIds.forEach((id) => removeEdge(id));
          return removeIds.some((id) => existing.has(id));
        }
        case 'edges_updated': {
          // A collaborator changed an edge's attributes (e.g. its relationship
          // type). Merge them in place; if the edge isn't present here,
          // updateEdgeData is a harmless no-op and a later hydration recovers
          // the current value from the graph.
          const existing = new Set(store.edges.map((e) => e.id));
          let applied = false;
          (op.edges || []).forEach((e) => {
            if (e && e.id) {
              if (existing.has(e.id)) applied = true;
              updateEdgeData(e.id, e);
            }
          });
          return applied;
        }
        case 'edges_hidden': {
          const current = store.hiddenEdgeIds || [];
          const currentSet = new Set(current);
          const additions = (op.edge_ids || []).filter((id) => !currentSet.has(id));
          if (!additions.length) return false;
          setHiddenEdgeIds(Array.from(new Set([...current, ...additions])));
          return true;
        }
        case 'edges_shown': {
          const drop = new Set(op.edge_ids || []);
          if (!(store.hiddenEdgeIds || []).some((id) => drop.has(id))) return false;
          setHiddenEdgeIds((store.hiddenEdgeIds || []).filter((id) => !drop.has(id)));
          return true;
        }
        case 'nodes_dimmed': {
          const current = store.dimmedNodeIds || [];
          const currentSet = new Set(current);
          const additions = (op.node_ids || []).filter((id) => !currentSet.has(id));
          if (!additions.length) return false;
          setDimmedNodeIds(Array.from(new Set([...current, ...additions])));
          return true;
        }
        case 'nodes_undimmed': {
          const drop = new Set(op.node_ids || []);
          if (!(store.dimmedNodeIds || []).some((id) => drop.has(id))) return false;
          setDimmedNodeIds((store.dimmedNodeIds || []).filter((id) => !drop.has(id)));
          return true;
        }
        case 'edges_dimmed': {
          const current = store.dimmedEdgeIds || [];
          const currentSet = new Set(current);
          const additions = (op.edge_ids || []).filter((id) => !currentSet.has(id));
          if (!additions.length) return false;
          setDimmedEdgeIds(Array.from(new Set([...current, ...additions])));
          return true;
        }
        case 'edges_undimmed': {
          const drop = new Set(op.edge_ids || []);
          if (!(store.dimmedEdgeIds || []).some((id) => drop.has(id))) return false;
          setDimmedEdgeIds((store.dimmedEdgeIds || []).filter((id) => !drop.has(id)));
          return true;
        }
        case 'edge_intensity_set':
          if (typeof op.value !== 'number') return false;
          if (store.edgeIntensity === op.value) return false;
          setEdgeIntensity(op.value);
          return true;
        case 'node_moved':
          // Merge, don't replace: a burst of moves in one tick must not lose all
          // but the last node's position.
          if (op.node_id && op.position) {
            setRemotePositions((prev) => ({ ...(prev || {}), [op.node_id]: op.position }));
            return true;
          }
          return false;
        case 'layout_applied':
          if (op.positions) {
            // An MCP agent's arrange carries an animation hint (contract §9–§10):
            // route it to the tweening channel so the whole batch moves as one
            // coherent transition. A human bulk drag arrives without the hint and
            // still applies instantly.
            if (op.animation && op.animation.animate) {
              // Queue, don't replace: two layout_applied ops delivered in one
              // tick (a split arrange) must both survive React's batching —
              // replacing would drop all but the last (mirrors node_moved).
              setAnimatedLayout((prev) => [
                ...(prev || []),
                { positions: op.positions, animation: op.animation, seq: op.seq },
              ]);
            } else {
              setRemotePositions((prev) => ({ ...(prev || {}), ...op.positions }));
            }
            return Object.keys(op.positions).length > 0;
          }
          return false;
        case 'annotation_created':
        case 'annotation_updated': {
          const ann = op.annotation;
          if (!ann || !ann.id) return false;
          // No version check here on purpose (smallfix-applyremoteop-canvas-
          // no-version-guard, round 5): a stale/reordered broadcast for this
          // annotation is already filtered out before it ever reaches this
          // function. Ops arrive here from three places — onRemoteOps
          // (sessionSyncClient.js's `_handleEvent` now suppresses delivery
          // for a stale annotation_created/annotation_updated the same
          // `isAnnotationOpStale` check keeps out of its own sync baseline,
          // so a genuine remote broadcast that gets here is never stale
          // relative to what this canvas already shows); resyncFromServer's
          // replay of this client's own not-yet-confirmed local ops (never
          // "stale" — they are this client's own pending edits); and
          // handleImageIngest's direct optimistic apply of a brand-new
          // annotation this client just created (nothing to be stale
          // relative to). Adding a second, separately-maintained version
          // check here would risk it drifting from the one upstream rather
          // than adding real protection — see sessionSyncClient.js's
          // `isAnnotationOpStale` docstring.
          //
          // This function is the one shared place both of an image ingest's
          // two deliveries end up — this browser's own direct optimistic
          // apply (handleImageIngest) and its confirming SSE echo (via
          // onRemoteOps below) — so whichever of the two got here first for
          // this id renders it, and the other is a no-op (see
          // createSelfEchoDedup for why "whichever is second" cannot be
          // assumed to always be the echo). The return value tells the
          // direct-apply caller whether *this* call was the one that won,
          // so it knows whether to also fold the op into the sync baseline
          // (see handleImageIngest / SessionSyncClient.foldLocalOp) — the
          // loser must not, since the winner (or the winner's own baseline
          // fold, for the echo case) already did.
          if (!selfIngestedImageAnnotationIdsRef.current.claim(ann.id)) return false;
          return applyAnnotationUpsertToCanvas(ann);
        }
        case 'annotation_deleted':
          if (op.annotation_id) {
            // A group deleted server-side carries its members' absolute
            // positions; the canvas un-parents them without converting.
            if (op.member_positions) {
              setRemotePositions((prev) => ({ ...(prev || {}), ...op.member_positions }));
            }
            setRemoteAnnotationOps((prev) => [
              ...(prev || []),
              { action: 'delete', id: op.annotation_id },
            ]);
            return true;
          }
          return false;
        case 'group_membership_changed':
          if (!op.group_id) return false;
          setRemoteAnnotationOps((prev) => [
            ...(prev || []),
            {
              action: 'membership',
              groupId: op.group_id,
              members: op.member_node_ids || [],
              ...(Object.hasOwn(op, 'updated_by') ? { updated_by: op.updated_by } : {}),
            },
          ]);
          return true;
        default:
          return false; // session_renamed handled by its own event
      }
    },
    [
      addNodesToVisualization,
      removeNode,
      removeEdge,
      updateEdgeData,
      setHiddenNodeIds,
      setHiddenEdgeIds,
      setDimmedNodeIds,
      setDimmedEdgeIds,
      setEdgeIntensity,
      setRemotePositions,
      setAnimatedLayout,
      setRemoteAnnotationOps,
      syncRef,
      applyAnnotationUpsertToCanvas,
      releaseAfterDraw,
    ]
  );

  // Reconnect / catch-up path (missed ops after a disconnect, or a delayed op
  // finally landing): reload the whole session from the server — the
  // authoritative source for node/edge visibility — and reset the sync
  // baseline. The reload itself is a wholesale replace, but it would silently
  // discard whatever this client edited while offline (queued ops the server
  // never received) if nothing put them back: capture them before the reload
  // and replay each through applyRemoteOp afterwards, which — like any remote
  // op — touches only the entities it names rather than clobbering the fresh
  // server state (task fbd32fc9). Replaying does not touch the sync client's
  // own queue, so the same ops still flush to the server exactly once normal
  // delivery would; a concurrent edit to the same entity resolves the same
  // way any two racing ops already do (last write wins), which is the
  // existing idempotent-op contract, not something new this adds.
  // Returns the number of local ops recovered this way, so the caller can
  // report the recovery back to the user.
  const resyncFromServer = useCallback(
    async (targetId) => {
      // A flaky connection can drop and reconnect more than once before a
      // slow reload below settles; without this guard a second resync would
      // replay the same still-pending ops a second time and the caller would
      // show a duplicate recovery toast (review round 2). The in-flight
      // resync already reloads current server truth, so skipping a
      // concurrent one loses nothing a later op/resync wouldn't also catch —
      // including onDropped's own resync call, whose "converge back to
      // server truth" goal an already-in-flight resync accomplishes anyway.
      //
      // Only a resync for the *same* sync client is skipped. One for the
      // current client's session supersedes an in-flight one started for a
      // client that has since been replaced (a session switch, including away
      // and back to the same id): taking the token below makes the old call
      // stop at its next checkpoint. A resync naming a session the current
      // client is not on never supersedes, or it would cancel the current
      // session's resync and then bail at its own switched-away check,
      // leaving nothing to reload.
      //
      // Every switched-away check below compares the client instance, not the
      // session id: switching away and back builds a new client for the same
      // id, and this call's payload and captured ops belong to the old one.
      // That is also why a call naming a session the current client is not on
      // stops here: from then on `client` is the only identity it checks.
      const client = syncRef.current;
      if (!client || client.sessionId !== targetId) return 0;
      const inFlight = resyncInFlightRef.current;
      if (inFlight !== null && inFlight.client === client) return 0;
      resyncInFlightRef.current = { client };
      // A token, not just the marker: if the guard timer below fires (its
      // request never settles), or a resync for a newer client supersedes
      // this one, this call's eventual finally must not clear a marker it no
      // longer owns (review round 3). Every checkpoint below that could run
      // after an arbitrarily long await (the reload, and each recovered
      // nodes_added's node fetch inside the replay loop) re-checks this same
      // token, not just the session id — so if the timer ever does fire
      // *while this call is still legitimately running* (merely slow, not
      // actually hung) and a newer resync starts, this call notices at its
      // very next checkpoint and stops, instead of continuing to apply now-
      // superseded results on top of what the newer resync already
      // established (review round 7).
      const myToken = ++resyncGuardTokenRef.current;
      // Spans the *whole* call, not just the initial reload request (reverted
      // from round 5's narrower scoping — review round 7): api.js's fetch has
      // no timeout of its own, and that is equally true of the replay loop's
      // own per-op api.getNodeDetails calls (applyRemoteOp, below) as of the
      // initial api.getSession reload — a hang in either must not wedge
      // reconnect recovery forever. The per-checkpoint token re-checks above
      // are what keep this safe against the failure mode round 5 originally
      // found in a whole-call timer (a false self-heal firing mid-legitimate-
      // run letting a redundant resync start): they stop this call from
      // acting on stale state instead of preventing the timer from firing.
      const guardTimer = setTimeout(() => {
        if (resyncGuardTokenRef.current === myToken) resyncInFlightRef.current = null;
      }, RESYNC_GUARD_TIMEOUT_MS);
      try {
        // Selection claims are excluded from every capture below:
        // `_readvertiseSelection()` re-queues one on every reconnect whenever
        // the user merely has something selected, regardless of whether
        // anything was actually edited offline, and applyRemoteOp has no
        // case for it (a no-op) — counting it would misreport a reconnect
        // with zero real edits as a recovery (review round 1).
        const capturePendingOps = () =>
          (syncRef.current === client ? client.getPendingOps() : []).filter(
            (op) => op?.op !== 'selection_claimed' && op?.op !== 'selection_released'
          );
        // Read whatever is already queued *before* the network round-trip
        // below, not only after: SessionSyncClient arms its own flush
        // (_flushSoon) right after the onResync handler it called this from
        // returns, so an `await` ahead of this first read would race that
        // flush — it can splice the very ops we want to capture out of the
        // queue first (review round 1; SessionSyncClient's own in-flight
        // tracking, added in round 5, means a second read below no longer
        // loses ops that race is finished spliced into, but reading once
        // before starting the request is still the only way to see an op
        // that flushes and gets fully confirmed *during* that request).
        const pendingOpsBefore = capturePendingOps();
        // An edit or another remote operation can arrive while either await
        // is pending. Recheck synchronously after the queue drains.
        let drainedChain;
        do {
          await client.waitForLocalEdits();
          drainedChain = remoteOpsChainRef.current;
          await drainedChain;
        } while (client.hasLocalEdits() || drainedChain !== remoteOpsChainRef.current);
        if (syncRef.current !== client || resyncGuardTokenRef.current !== myToken) return 0;
        // Stream ops keep arriving while the GET is in flight, and each one
        // is applied to the canvas and advances the client's appliedSeq (so
        // does this client's own echo, which is not re-applied). A
        // payload whose seq is below that predates them, and the wholesale
        // reload below would wipe them for good (the stream never resends
        // them), so fetch again instead. Bounded: under a steady op stream
        // the last payload is applied anyway rather than never converging.
        let payload;
        for (let attempt = 1; ; attempt += 1) {
          try {
            payload = await api.getSession(targetId, { resolve: true });
          } catch {
            return 0;
          }
          adoptSessionPayload(targetId, payload);
          do {
            await client.waitForLocalEdits();
            drainedChain = remoteOpsChainRef.current;
            await drainedChain;
          } while (client.hasLocalEdits() || drainedChain !== remoteOpsChainRef.current);
          // Also bail if the guard timeout already fired and a newer resync
          // now owns it (review round 4): the token check above only stops
          // *this* stale call from clearing a flag it no longer owns — without
          // this check here too, a call that finally resolves after its own
          // timeout would still go on to apply its now-outdated payload/replay
          // over whatever the newer resync already established, silently
          // reintroducing the very data loss this PR fixes.
          if (resyncGuardTokenRef.current !== myToken) return 0;
          if (syncRef.current !== client) return 0; // switched away
          const behindStream = typeof payload?.seq === 'number' && payload.seq < client.appliedSeq;
          if (!behindStream || attempt >= RESYNC_MAX_FETCHES) break;
        }
        // Capture again, right before the destructive reload below: an op
        // enqueued *during* the getSession request above is not reflected in
        // `payload` either, and without this second read it would be
        // silently wiped by the reload with nothing to bring it back (review
        // round 6). An op present only in the first read (delivered and
        // confirmed by the server while we waited) is also retained.
        const pendingOpsAfter = capturePendingOps();
        const seenBefore = new Set(pendingOpsBefore);
        const unionedOps = pendingOpsBefore.concat(
          pendingOpsAfter.filter((op) => !seenBefore.has(op))
        );
        // Drop anything the server terminally rejected while we were waiting
        // above (review round 10) — kept in `pendingOpsBefore` by the union's
        // own "err on the side of including" rule (it cannot tell "confirmed
        // delivered" apart from "rejected" just from a second op-queue read),
        // but onDropped already recorded it. Consumed here, not left for a
        // later call: what this resync doesn't act on now, nothing else will.
        const pendingOps = unionedOps.filter((op) => !recentlyDroppedOpsRef.current.has(op));
        recentlyDroppedOpsRef.current.clear();
        // Marks live only in this browser, so the server payload cannot bring
        // them back; a resync stays in the same session, where they still hold
        // (an assistant turn marks nodes as its view write is being joined).
        const { nodeMarks: keptMarks } = useGraphStore.getState();
        applyServerSessionRef.current?.(payload);
        useGraphStore.setState({ nodeMarks: keptMarks });
        const resolvedIds = (payload?.resolved?.nodes || []).map((n) => n.id);
        client.setBaseline(serverStateToMirror(payload?.state, resolvedIds), {
          seq: payload?.seq,
        });
        // A full reload re-hydrates every annotation from server truth, so any
        // image-ingest race this browser was still waiting to resolve (see
        // createSelfEchoDedup) is moot — drop it rather than let it linger and
        // wrongly veto an unrelated later update for the same id.
        //
        // Accepted narrow edge case: a resync landing in the brief window
        // between markPending(id) and either delivery reaching claim() (an
        // upload genuinely in flight when the stream drops) clears that
        // reservation too, so both deliveries would then render unguarded —
        // the second one, if the annotation was already edited in between,
        // would revert that edit.
        selfIngestedImageAnnotationIdsRef.current.clear();
        // An own add or replace the reload already holds gets no broadcast
        // now: run its follow-ups (saved-view groups, focus) here.
        client.takeResyncedSentNodes(pendingOps).onDrawn();
        // Fold every recovered op into the sync baseline *before* replaying
        // any of them onto the canvas. Two consequences of skipping this
        // (review round 3): the next auto-save's diff would see the baseline
        // as if these ops never happened and re-send every one of them again
        // (our own echo for them never arrives to fold it in later, since the
        // client skips its own echoes by design); and nodes_added's
        // position-seed lookup (baselinePosition, below) would not see a
        // node_moved for the same id that is later in this same batch, so
        // the recovered node would settle at an auto-layout spot instead of
        // where it was actually left. Folding the whole batch first — rather
        // than interleaved with replay — means that lookup already sees it.
        //
        // foldOpIntoBaseline, not foldLocalOp (review round 7): these ops
        // flush under this client's own id, so their eventual echo is always
        // filtered by the "echo of our own op" check before it could reach
        // foldLocalOp's dedup marker — setting that marker here would leak
        // it forever and could wrongly swallow a different collaborator's
        // later genuine edit to the same annotation. See foldLocalOp's own
        // docstring for the full reasoning; foldLocalOp itself stays correct
        // for its original caller (handleImageIngest), whose op is broadcast
        // under a shared, non-personal client id specifically so its own
        // echo is *not* filtered there.
        // TODO(node-shape-phase4c-2): Rebase acknowledged appearance writes
        // against current revisions inside the canvas queue during resync.
        const replayOps = pendingOps.filter(
          (op) => op?.op !== 'node_shape_set' && op?.op !== 'type_shape_set'
        );
        for (const op of replayOps) client.foldOpIntoBaseline(op);
        // Sequential, not Promise.all: ops must replay in their original order
        // (e.g. nodes_added before a node_moved for the same id), not race.
        // Re-checked every iteration, not just once before the loop (review
        // round 5): applyRemoteOp awaits a network call for nodes_added, and
        // the canvas store it writes to is not scoped by session — if the
        // user switches to a different session while that await is pending,
        // this session's recovered op would otherwise land on the newly
        // loaded session's canvas instead. The token is re-checked too
        // (review round 7): if the guard timer fired mid-replay because this
        // call was merely slow, not hung, and a newer resync has since taken
        // over, stop here rather than keep applying this call's now-stale
        // ops on top of what the newer one already established — that newer
        // resync's own return value is the one the caller should act on.
        // A pending membership op is not drawn here: its broadcast draws it.
        let appliedCount = 0;
        for (const op of replayOps) {
          if (resyncGuardTokenRef.current !== myToken) return 0;
          if (syncRef.current !== client) break;
          if (MEMBERSHIP_OPS.has(op?.op)) continue;
          if (await applyRemoteOp(op)) appliedCount += 1;
        }
        // Not pendingOps.length unconditionally (review round 7): a session
        // switch mid-replay (the break above) can stop this short of the
        // full batch, and reporting the full count either as "recovered" (a
        // misleading toast in the session the user has since left) or a
        // basis for double-counting would both be wrong.
        return appliedCount;
      } finally {
        clearTimeout(guardTimer);
        if (resyncGuardTokenRef.current === myToken) resyncInFlightRef.current = null;
      }
    },
    [syncRef, applyRemoteOp, adoptSessionPayload]
  );

  // Re-read, in the session's composed view, the canvas entities a staged
  // change touched (docs/SESSION_OVERLAY_CONTRACT.md §15). Only the keys of the
  // op are used: its content reaches anyone holding the session id, while a
  // composed read asks the authorization hook. A node the composed view no
  // longer holds is taken off the canvas when `removeMissing` is set (after a
  // merge or discard: a discarded create, a merged delete); after a staging
  // op that is left to the session ops that remove it, as in direct mode.
  // Deliberately not a full reload: canvas additions not yet flushed to the
  // session would be lost with it.
  const refreshStagedEntities = useCallback(
    async (op, { removeMissing = false } = {}) => {
      const sessionAtStart = syncRef.current?.sessionId;
      const keys = [
        ...(op.entries || []).map((e) => [e?.kind, e?.entity_id]),
        ...(op.removals || []).map((r) => (Array.isArray(r) ? r : [r?.kind, r?.entity_id])),
      ];
      const store = useGraphStore.getState();
      const onCanvas = new Set(store.nodes.map((n) => n.id));
      const nodeIds = new Set();
      const namedEdges = new Set();
      for (const [kind, id] of keys) {
        if (kind === 'node' && onCanvas.has(id)) nodeIds.add(id);
        if (kind === 'edge') {
          namedEdges.add(id);
          const edge = store.edges.find((e) => e.id === id);
          if (edge && onCanvas.has(edge.source)) nodeIds.add(edge.source);
        }
      }
      const missing = [];
      const fetched = await Promise.all(
        [...nodeIds].map((id) =>
          api.getNodeDetails(id).catch((error) => {
            if (error?.status === 404) missing.push(id);
            return null;
          })
        )
      );
      if (syncRef.current?.sessionId !== sessionAtStart) return; // switched away while fetching
      if (removeMissing) {
        // A discarded staged create is gone from the graph. The server's
        // discard or merge op takes it out of the session itself, so it only
        // leaves this canvas: a viewer that sent the removal would be
        // recorded for a change it did not make.
        missing.forEach((id) => removeNode(id));
      }
      const current = useGraphStore.getState();
      const present = new Set(current.nodes.map((n) => n.id));
      const nodeUpdates = new Map();
      const listed = new Map();
      fetched.forEach((r) => {
        if (!r?.node) return;
        nodeUpdates.set(r.node.id, r.node);
        (r.edges || []).forEach((e) => listed.set(e.id, e));
      });
      if (!nodeUpdates.size) return;
      const nodes = current.nodes.map((n) =>
        nodeUpdates.has(n.id) ? { ...n, ...nodeUpdates.get(n.id) } : n
      );
      // An edge the op names that its re-read endpoint no longer lists is gone
      // from the session's view (a staged delete). Other edges stay: a node
      // read leaves out archived edges the canvas may still be showing.
      const edges = current.edges
        .filter(
          (e) =>
            listed.has(e.id) ||
            !namedEdges.has(e.id) ||
            !(nodeUpdates.has(e.source) || nodeUpdates.has(e.target))
        )
        .map((e) => (listed.has(e.id) ? { ...e, ...listed.get(e.id) } : e));
      const known = new Set(edges.map((e) => e.id));
      listed.forEach((e, id) => {
        if (!known.has(id) && present.has(e.source) && present.has(e.target)) edges.push(e);
      });
      setNodes(nodes);
      setEdges(edges);
    },
    [syncRef, setNodes, setEdges, removeNode]
  );

  // Callbacks waiting for the next canvas snapshot (positions/groups arrive
  // from GraphCanvas via the saveViewSignal round-trip).
  const snapshotCallbacksRef = useRef([]);
  // Set when the user explicitly asked for the Save View dialog from the
  // toolbar, so the snapshot round-trip knows to open it.
  const viewDialogRequestedRef = useRef(false);

  const federationDepthLevels = (stats?.federation?.selectable_depth_levels || [1]).filter(
    (v) => Number.isInteger(v) && v >= 1
  );
  const maxFederationDepth = Math.max(
    1,
    ...federationDepthLevels,
    stats?.federation?.max_selectable_depth || 1
  );

  useEffect(() => {
    if (federationDepth > maxFederationDepth) {
      setFederationDepth(maxFederationDepth);
    }
  }, [federationDepth, maxFederationDepth, setFederationDepth]);

  // The frames panel takes Escape itself (ends drawing, then closes), so it
  // holds off the double-Escape clear like a dialog.
  const [framesPanelOpen, setFramesPanelOpen] = useState(false);
  // Desktop-only and out of the way while presenting; hidden, it must neither
  // take Escape nor leave the draw overlay over the canvas.
  const framesPanelShown = framesPanelOpen && !isMobile && !fullscreenCanvasActive;

  // Track whether any dialog is currently open (used by the double-Escape handler).
  // useLayoutEffect runs synchronously after commit so the ref is up to date before
  // the next paint — closing the window where a rapid double-Escape right after a
  // dialog opens could slip past the guard and clear the canvas.
  useLayoutEffect(() => {
    if (appearanceDialog) lastEscapeRef.current = 0;
    dialogOpenRef.current = !!(
      createNodeType ||
      appearanceDialog ||
      editingNode ||
      detailNode ||
      editingEdge ||
      deleteDialog ||
      saveViewDialog ||
      saveViewDialog ||
      templateDialog ||
      showSubscriptionDialog ||
      showAgentDialog ||
      showAgentRunsDialog ||
      showAgentProposalsDialog ||
      skillDialogType ||
      showAKCDialog ||
      drawerOpen ||
      settingsOpen ||
      connectDialogOpen ||
      renameDialog ||
      deleteSessionDialog ||
      newSessionDialogOpen ||
      stagedReviewOpen ||
      switchToStagedConfirm ||
      clearConfirm ||
      framesPanelShown ||
      (akcShortName && akcConfig && !akcIntroShown)
    );
  }, [
    createNodeType,
    appearanceDialog,
    editingNode,
    detailNode,
    editingEdge,
    deleteDialog,
    saveViewDialog,
    templateDialog,
    showSubscriptionDialog,
    showAgentDialog,
    showAgentRunsDialog,
    showAgentProposalsDialog,
    skillDialogType,
    showAKCDialog,
    drawerOpen,
    settingsOpen,
    connectDialogOpen,
    renameDialog,
    deleteSessionDialog,
    newSessionDialogOpen,
    stagedReviewOpen,
    switchToStagedConfirm,
    clearConfirm,
    framesPanelShown,
    akcShortName,
    akcConfig,
    akcIntroShown,
  ]);

  // Decide how a clear-board request is handled (see decideClearAction):
  //   • locked   → keyboard esc-esc does nothing; the button asks for an
  //                emphatic confirmation warning everything will be removed.
  //   • unlocked → always confirm before clearing (esc-esc and the button).
  // A user clear empties the session too, as one explicit replace; its nodes
  // leave on the replace's broadcast.
  const clearBoard = useCallback(() => {
    clearVisualization({ keepNodes: true });
    publishMembership('nodes_replaced', []);
  }, [clearVisualization, publishMembership]);

  const requestClear = useCallback(
    (source) => {
      const action = decideClearAction({ locked: canvasLocked, source });
      if (action === 'confirm') {
        setClearConfirm({ locked: false });
      } else if (action === 'confirm-locked') {
        setClearConfirm({ locked: true });
      }
      // 'noop' — locked board, esc-esc does nothing.
    },
    [canvasLocked]
  );

  // The capture-phase keydown listener is registered once and reads the latest
  // decision logic through a ref, so the double-Escape timer isn't reset by
  // re-registration whenever the guard inputs change.
  const requestClearRef = useRef(requestClear);
  useLayoutEffect(() => {
    requestClearRef.current = requestClear;
  }, [requestClear]);

  // Double-Escape to clear the canvas (works even from input fields)
  useEffect(() => {
    const handleKeyDown = (e) => {
      if (e.key !== 'Escape') return;
      if (e.repeat) return;
      if (dialogOpenRef.current) return;
      // An open header surface owns Escape even when focus is elsewhere.
      if (document.querySelector('[data-header-surface-open]')) {
        lastEscapeRef.current = 0;
        return;
      }
      // The command box's list or draft takes that Escape (data-owns-escape).
      if (e.target instanceof Element && e.target.closest('[data-owns-escape]')) {
        lastEscapeRef.current = 0;
        return;
      }
      // Escape leaves presentation mode; a quick second press must not then
      // read as the double-Escape clear.
      if (presentationActiveRef.current) {
        lastEscapeRef.current = 0;
        return;
      }
      const now = Date.now();
      if (now - lastEscapeRef.current < 400) {
        requestClearRef.current('keyboard');
        lastEscapeRef.current = 0;
      } else {
        lastEscapeRef.current = now;
      }
    };
    // Capture phase so it fires even when focus is inside an input/textarea
    document.addEventListener('keydown', handleKeyDown, true);
    return () => document.removeEventListener('keydown', handleKeyDown, true);
  }, []);

  // ── Session bootstrap (once) ────────────────────────────────────────────
  // Reflect the initial session id in the URL and, when it came from a
  // ?session= share link, load its content from the server. A freshly
  // generated id is stored on the server once the start settles (D15).
  useEffect(() => {
    reflectSessionUrl(sessionId);
    const urlSession = _urlParams.get('session');
    if (!sessionStore.isValidSessionId(urlSession)) {
      startingSessionRef.current = sessionId;
      markModeUnknown(sessionId);
    }
    const scope = captureCanvasScope();
    let expired = false;
    let timer;
    let settleBootstrapWait;
    if (sessionStore.isValidSessionId(urlSession)) {
      markModeUnknown(urlSession);
      // Listed only once the load finds content: a link to a session that was
      // never filled (or no longer exists) is not one to return to.
      sessionStore.touchSession(urlSession, { empty: true });
      // This id came in via a ?session= deep link, so a 404 means the linked
      // session is gone/expired (not a brand-new local one) — surface it rather
      // than silently opening an empty canvas (contract §5.3).
      const load = loadSessionFromServer(urlSession, {
        eagerConnect: true,
        isStale: () => expired || scope.canvasReplaced(),
        onMissing: () => showNotification('info', t('sessions.link_not_found')),
        // Settled direct after the wait: connect its stream anyway, as the
        // load would have, so its ready handler reads the mode again should
        // someone else materialise it and switch it to staged meanwhile.
        onStaleMissing: () => {
          if (sessionIdRef.current !== urlSession) return;
          // A client an edit already connected keeps its baseline.
          if (syncRef.current?.sessionId === urlSession) {
            ensureSyncConnected(urlSession);
            return;
          }
          // Seq 0, as the in-time 404 does: any later seq is someone else's
          // write this empty load never saw, and is loaded on ready.
          ensureSyncConnected(urlSession)?.setBaseline({}, { seq: 0 });
        },
      });
      // Bound the wait even if fetch never settles. Invalidate the load itself
      // too, so a late reply cannot undo later canvas changes.
      load
        .then((hasContent) => {
          if (!hasContent) return;
          sessionStore.touchSession(urlSession);
          setSessionsVersion((v) => v + 1);
        })
        .catch(() => {});
      urlSessionBootstrapRef.current = Promise.race([
        load,
        new Promise((resolve) => {
          settleBootstrapWait = resolve;
          timer = setTimeout(() => {
            expired = true;
            resolve();
          }, SYNC_REQUEST_TIMEOUT_MS);
        }),
      ])
        .catch(() => {}) // The loader logs errors.
        .finally(() => clearTimeout(timer));
    }
    setSessionsVersion((v) => v + 1);
    return () => {
      expired = true;
      clearTimeout(timer);
      settleBootstrapWait?.();
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Refresh recent-session names from the server whenever the drawer opens
  // (localStorage names are only a cached hint — design 3.6).
  useEffect(() => {
    if (!drawerOpen) return;
    let cancelled = false;
    api
      .listServerSessions()
      .then(({ sessions: serverSessions }) => {
        if (cancelled) return;
        let changed = false;
        for (const s of serverSessions || []) {
          // A null server name means the session hasn't materialised with a
          // name yet (or was never renamed) — never overwrite a locally kept
          // name with it (R7). The backend now materialises on rename
          // (get-or-create), so this is defense in depth for any session
          // renamed before that fix, or one that simply has no name.
          if (s.name != null && sessionStore.hasSession(s.id)) {
            sessionStore.renameSession(s.id, s.name);
            changed = true;
          }
        }
        if (changed) setSessionsVersion((v) => v + 1);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [drawerOpen]);

  // Authorization can vary by session. Ignore responses from sessions left behind.
  useEffect(() => {
    let cancelled = false;
    api
      .getUiCapabilities(sessionId)
      .then((capabilities) => {
        if (!cancelled && sessionIdRef.current === sessionId) setAccessCapabilities(capabilities);
      })
      .catch(() => {
        if (!cancelled && sessionIdRef.current === sessionId) setAccessCapabilities();
      });
    return () => {
      cancelled = true;
    };
  }, [sessionId, setAccessCapabilities]);

  // Load schema, presentation, stats and UI capabilities on startup (runs once)
  useEffect(() => {
    const loadConfig = async () => {
      try {
        const [schemaData, presentationData, statsData, capabilitiesData] = await Promise.all([
          api.getSchema(),
          api.getPresentation(),
          api.getGraphStats(),
          api.getUiCapabilities().catch(() => ({ llm_available: false })),
        ]);
        // Apply backend default language if no user override
        if (presentationData?.default_language) {
          const urlLang = new URLSearchParams(window.location.search).get('lang');
          const storedLang = localStorage.getItem('app_language');
          if (!urlLang && !storedLang) {
            setLanguage(presentationData.default_language);
          }
        }
        setConfig(schemaData, presentationData, t, language);
        applyTheme(presentationData?.theme);
        applyBranding(presentationData?.branding);
        setStats(statsData);
        setLlmAvailable(capabilitiesData.llm_available ?? false);
        setModelProfilesCapability(capabilitiesData.model_profiles);
        setStagedAvailable(capabilitiesData.staged_sessions === true);
        api.setStagingAvailable(capabilitiesData.staged_sessions === true);
        setDefaultWriteMode(
          capabilitiesData.session_write_mode_default === 'staged' ? 'staged' : 'direct'
        );
        settleStartingSessionRef.current?.(capabilitiesData);
      } catch (error) {
        console.error('Error loading configuration:', error);
        api.getGraphStats().then(setStats).catch(console.error);
        setLlmAvailable(false);
        settleStartingSessionRef.current?.(null);
      }
    };
    loadConfig();
  }, [setConfig, setStats, setLlmAvailable, setModelProfilesCapability, t, setLanguage, language]);

  useEffect(() => {
    if (!akcShortName) return;
    api
      .getCollectConfig(akcShortName)
      .then((data) => setAkcConfig(data))
      .catch((err) => console.error('[App] Failed to load AKC config:', err));
  }, [akcShortName]);

  // Trigger guide from URL param ?guide=<id> — fires once when presentation first becomes available
  useEffect(() => {
    if (!presentation?.guides?.length || urlGuideStartedRef.current) return;
    const urlGuideId = new URLSearchParams(window.location.search).get('guide');
    if (!urlGuideId) return;
    const guide = presentation.guides.find((g) => g.id === urlGuideId);
    if (guide) {
      urlGuideStartedRef.current = true;
      // Loaded together with the presentation, so already known here.
      startGuide(guide, { assistantAvailable: llmAvailable });
    }
  }, [presentation, startGuide, llmAvailable]);

  const notificationTimeoutRef = useRef(null);
  useEffect(() => () => clearTimeout(notificationTimeoutRef.current), []);

  const showNotification = useCallback((type, message) => {
    clearTimeout(notificationTimeoutRef.current);
    setNotification({ type, message });
    notificationTimeoutRef.current = setTimeout(() => setNotification(null), 3000);
  }, []);

  // "Bring everyone here": the canvas camera request, the summoned-viewer
  // notice with its Return point, and the summon action itself.
  const {
    viewportRequest,
    summonNotice,
    receiveSummon,
    returnFromSummon,
    dismissSummonNotice,
    summonEveryone,
    requestViewport,
  } = useViewportSummon({
    sessionId,
    latestViewport,
    canvasRef: canvasContainerRef,
    showNotification,
    t,
  });

  // Session frames: drawn and ordered in the frames panel, saved with the
  // session, stepped through in presentation mode.
  const sendFrameOps = useCallback(
    (ops) => {
      const current = syncRef.current;
      const client = current?.sessionId === sessionId ? current : ensureSyncConnected(sessionId);
      client?.sendOps(ops);
    },
    [syncRef, ensureSyncConnected, sessionId]
  );
  const { frames, adoptFrames, applyRemoteFrameOp, addFrame, renameFrame, moveFrame, deleteFrame } =
    useSessionFrames({ sessionId, send: sendFrameOps });
  const framePresentation = usePresentationFrames({
    active: fullscreenCanvasActive,
    frames,
    sessionId,
    requestViewport,
    showNotification,
    t,
  });
  // While drawing: the camera the overlay draws against. The user cannot move
  // the canvas under it, but Show and summons can, so it follows every move.
  const [frameDrawing, setFrameDrawing] = useState(null);
  const toggleFrameDrawing = useCallback(
    (on) => setFrameDrawing(on ? { viewport: latestViewport.current } : null),
    []
  );
  const closeFramesPanel = useCallback(() => {
    setFrameDrawing(null);
    setFramesPanelOpen(false);
  }, []);

  // ?node=<id> opens that card: a shared card link (with ?session=, or alone
  // in a fresh session) or an arrival from a teleport, where ?from_graph names
  // where the visitor came from. The teleport parameter names live in
  // backend/federation/teleport.py, so a route this app hands out is one it
  // can also consume.
  useEffect(() => {
    if (!stats || urlFocusNodeLoadedRef.current) return;
    const params = new URLSearchParams(window.location.search);
    const focusId = params.get('node');
    if (!focusId) return;
    urlFocusNodeLoadedRef.current = true;
    clearUrlFocusNode();
    const searchContext = params.get('q');
    const fromGraph = params.get('from_graph');
    const startingSession = sessionIdRef.current;
    const isCurrent = () => sessionIdRef.current === startingSession;
    openUrlFocusNode({
      nodeId: focusId,
      sessionBootstrap: urlSessionBootstrapRef.current,
      isCurrent,
      getNodeDetails: api.getNodeDetails,
      onNotFound: () => showNotification('info', t('node_link.not_found')),
      showNode: async (node) => {
        const state = useGraphStore.getState();
        setDetailNode({ id: node.id, data: node });
        await showNodeOnCanvas(
          node,
          { ...state, setFocusNodeId: (id) => state.setFocusNodeId(id, { select: true }) },
          isCurrent,
          { focus: true }
        );
      },
    })
      .then((node) => {
        if (!node) return;
        // Carry the sender's search text into the search box so the visitor
        // lands on the node without losing what they were looking for.
        if (searchContext) {
          setGuideSearchInput({ text: searchContext, animated: false });
        }
        if (fromGraph) {
          showNotification('info', t('federation.teleport_returned_from', { graph: fromGraph }));
        }
      })
      .catch((err) => console.error('[App] Failed to open the linked card:', err));
  }, [stats, setDetailNode, setGuideSearchInput, showNotification, t]);

  useEffect(() => {
    const syncOfflineState = () => setIsOffline(window.navigator?.onLine === false);
    window.addEventListener('online', syncOfflineState);
    window.addEventListener('offline', syncOfflineState);
    syncOfflineState();
    return () => {
      window.removeEventListener('online', syncOfflineState);
      window.removeEventListener('offline', syncOfflineState);
    };
  }, []);

  // Callback: Selection changed in GraphCanvas
  const handleSelectionChange = useCallback(
    (selectedNodes) => {
      setAppearanceDialog((current) =>
        current && !selectedNodes.some((node) => node.id === current.node.id) ? null : current
      );
      templateSelectionRef.current = selectedNodes;
      // Store full node data for the selected nodes
      const selectedWithData = selectedNodes
        .filter((n) => n.type !== 'group')
        .map((n) => {
          // n.data contains the full node info from the backend
          return n.data || n;
        });
      setSelectedGraphNodes(selectedWithData);
      // Advertise the local selection as selection claims so collaborators see
      // colored markers on the elements this user is working with (design 3.5).
      // Extended to every annotation kind, not just graph nodes. Purely
      // cosmetic (task-annotation-exclusive-edit-leases): selecting an
      // annotation never blocks another client's dragging or editing of it —
      // only an actual edit-lease acquisition (handleBeginEditing below) does.
      const claimIds = selectedNodes
        .filter((n) => n.type === 'custom' || CANVAS_ANNOTATION_TYPES.has(n.type))
        .map((n) => n.id);
      syncRef.current?.setLocalSelection(claimIds);
    },
    [setSelectedGraphNodes]
  );

  // GraphCanvas's edit-lease acquire/release pair (task-annotation-exclusive-
  // edit-leases): every real edit-start entry point in the canvas package
  // (text field open, geometry gesture, property editor, bulk mutation)
  // calls these via AnnotationContext before mutating. Thin wrappers over
  // the sync client so GraphCanvas never has to know about SessionSyncClient
  // directly — mirrors how handleSelectionChange above wraps
  // setLocalSelection. Optimistic-fail-open when no session is connected
  // yet (nothing server-side could hold a competing lease before the
  // session exists), matching SessionSyncClient.beginEditing's own
  // reasoning.
  const handleBeginEditing = useCallback(async (elementIds) => {
    if (!syncRef.current) return { granted: elementIds || [], denied: {} };
    return syncRef.current.beginEditing(elementIds);
  }, []);
  const handleEndEditing = useCallback((elementIds) => {
    syncRef.current?.endEditing(elementIds);
  }, []);

  // Callback: Double-click on node
  const handleNodeDoubleClick = useCallback(
    async (nodeId, nodeData) => {
      // Show node details
      setAppearanceDialog(null);
      setDetailNode({ id: nodeId, data: nodeData });
    },
    [setDetailNode]
  );

  // Callback: leave for the graph that owns this node. The status-to-outcome
  // mapping lives in utils/teleport.js so the canvas context menu and the
  // search result list answer the four defined behaviours identically.
  const handleTeleportToSourceGraph = useCallback(
    (nodeId, _nodeData, { searchQuery = '' } = {}) =>
      teleportToSourceGraph({
        nodeId,
        sessionId,
        searchQuery,
        t,
        showNotification,
      }),
    [sessionId, showNotification, t]
  );

  // Callback: open the node detail dialog directly on its change-history tab
  const handleViewNodeHistory = useCallback(
    (nodeId, nodeData) => {
      setAppearanceDialog(null);
      setDetailNode({ id: nodeId, data: nodeData || {}, view: 'history' });
    },
    [setDetailNode]
  );

  // Callback: Expand node to show related nodes. Past the configured number
  // of new neighbours the chooser asks which to add; it resolves the pending
  // promise with the answer (null on cancel) and serialChooser closes it;
  // concurrent expands queue.
  const [expandChoice, setExpandChoice] = useState(null);
  const chooseNeighbours = useMemo(() => serialChooser(setExpandChoice), []);
  const expandThreshold = presentation?.expand_neighbour_threshold;
  const handleExpand = useCallback(
    (nodeId) =>
      expandNode({
        nodeId,
        getRelatedNodes: api.getRelatedNodes,
        addNodesToVisualization,
        showNotification,
        threshold: expandThreshold,
        chooseNeighbours,
      }),
    [addNodesToVisualization, showNotification, expandThreshold, chooseNeighbours]
  );
  const closeExpandChoice = useCallback((choice) => expandChoice?.resolve(choice), [expandChoice]);

  // Callback: Edit node
  const handleEdit = useCallback(
    async (nodeId, nodeData) => {
      if (nodeData.type === 'Agent') {
        await openAgentEditor({
          agent: nodeData,
          getNodeDetails: api.getNodeDetails,
          openEditor: (data) => {
            setEditingAgentData(data);
            setShowAgentDialog(true);
          },
          showNotification,
        });
      } else if (nodeData.type === 'EventSubscription') {
        setEditingSubscriptionData(nodeData);
        setShowSubscriptionDialog(true);
      } else if (nodeData.type === 'ActiveKnowledgeCollection') {
        setEditingAKCData({ node: nodeData });
        setShowAKCDialog(true);
      } else if (schema?.node_types?.[nodeData.type]?.ui_form === 'skill') {
        setEditingSkillData(nodeData);
        setSkillDialogType(nodeData.type);
      } else {
        setEditingNode({ id: nodeId, data: nodeData });
      }
    },
    [schema, setEditingNode, setEditingSkillData, setSkillDialogType, showNotification]
  );

  // Callback: Hide node
  const handleHide = useCallback(
    (nodeId) => {
      toggleNodeVisibility(nodeId);
      showNotification('info', 'Node hidden');
    },
    [toggleNodeVisibility, showNotification]
  );

  // Callback: Hide multiple nodes
  const handleHideMultiple = useCallback(
    (nodeIds) => {
      nodeIds.forEach((id) => toggleNodeVisibility(id));
      showNotification('info', `${nodeIds.length} nodes hidden`);
    },
    [toggleNodeVisibility, showNotification]
  );

  // Callback: Hide edge
  const handleHideEdge = useCallback(
    (edgeId) => {
      toggleEdgeVisibility(edgeId);
      showNotification('info', 'Edge hidden');
    },
    [toggleEdgeVisibility, showNotification]
  );

  // Dim/restore actions (task-session-focus-dimming-controls): session-local
  // focus, never a graph edit. Bulk primitives — a single node/edge context
  // menu action passes a one-element array, a multi-selection or an
  // incident-edges action passes the whole set.
  const handleDimNodes = useCallback(
    (nodeIds) => {
      dimNodes(nodeIds);
      showNotification('info', t('history.desc.nodes_dimmed', { count: nodeIds.length }));
    },
    [dimNodes, showNotification, t]
  );

  const handleRestoreNodes = useCallback(
    (nodeIds) => {
      restoreNodes(nodeIds);
      showNotification('info', t('history.desc.nodes_undimmed', { count: nodeIds.length }));
    },
    [restoreNodes, showNotification, t]
  );

  const handleDimEdges = useCallback(
    (edgeIds) => {
      dimEdges(edgeIds);
      showNotification('info', t('history.desc.edges_dimmed', { count: edgeIds.length }));
    },
    [dimEdges, showNotification, t]
  );

  const handleRestoreEdges = useCallback(
    (edgeIds) => {
      restoreEdges(edgeIds);
      showNotification('info', t('history.desc.edges_undimmed', { count: edgeIds.length }));
    },
    [restoreEdges, showNotification, t]
  );

  // Callback: Delete edge (from backend and visualization)
  const handleDeleteEdge = useCallback(
    (edgeId) =>
      deleteEdgeEverywhere({
        edgeId,
        deleteEdge: api.deleteEdge,
        removeEdge,
        syncRef,
        showNotification,
      }),
    [removeEdge, showNotification, syncRef]
  );

  // Callback: Edit edge - opens EditEdgeDialog
  const handleEditEdge = useCallback(
    (edgeId, edgeData) => {
      const edge = edges.find((e) => e.id === edgeId);
      if (edge) {
        setEditingEdge({ ...edge, ...edgeData });
      }
    },
    [edges, setEditingEdge]
  );

  // Callback: Save edge updates from EditEdgeDialog
  const handleEdgeUpdate = useCallback(
    async (updates) => {
      if (!editingEdge) return;
      await applyEdgeUpdate({
        editingEdge,
        updates,
        updateEdge: api.updateEdge,
        updateEdgeData,
        syncRef,
        setEditingEdge,
        showNotification,
      });
    },
    [editingEdge, setEditingEdge, updateEdgeData, showNotification, syncRef]
  );

  // Callback: Change an edge's relationship type from the context menu.
  // Persists to the backend and updates the single edge in place so groups and
  // node positions are preserved.
  const handleSetEdgeType = useCallback(
    (edgeId, type) =>
      setEdgeType({
        edgeId,
        type,
        updateEdge: api.updateEdge,
        updateEdgeData,
        syncRef,
        showNotification,
      }),
    [updateEdgeData, showNotification, syncRef]
  );

  // Callback: Connect nodes (from drag-connect in canvas)
  const handleConnect = useCallback(
    (params) =>
      connectNodes({
        source: params.source,
        target: params.target,
        addEdge: api.addEdge,
        addNodesToVisualization,
        syncRef,
        showNotification,
      }),
    [addNodesToVisualization, showNotification, syncRef]
  );

  // Callback: Show only selected nodes (hide all others)
  const handleShowOnly = useCallback(
    (nodeIds) => {
      const keepSet = new Set(nodeIds);
      const idsToHide = nodes.filter((n) => !keepSet.has(n.id)).map((n) => n.id);
      setHiddenNodeIds(idsToHide);
      showNotification('info', t('notifications.showing_nodes', { count: nodeIds.length }));
    },
    [nodes, setHiddenNodeIds, showNotification]
  );

  // Callback: Delete node - shows dialog
  const handleDelete = useCallback(
    (nodeId) => {
      const node = nodes.find((n) => n.id === nodeId);
      setDeleteDialog({
        nodeId,
        nodeName: node?.name || node?.data?.label || nodeId,
        isMultiple: false,
      });
    },
    [nodes, setDeleteDialog]
  );

  // Callback: Delete multiple nodes - shows dialog
  const handleDeleteMultiple = useCallback(
    (nodeIds) => {
      const nodeNames = nodeIds.map((id) => {
        const node = nodes.find((n) => n.id === id);
        return node?.name || node?.data?.label || id;
      });
      setDeleteDialog({
        nodeIds,
        nodeNames,
        isMultiple: true,
      });
    },
    [nodes, setDeleteDialog]
  );

  // Confirm delete
  const handleConfirmDelete = useCallback(async () => {
    if (!deleteDialog) return;
    await confirmNodeDelete({
      deleteDialog,
      deleteNodes: api.deleteNodes,
      setDeleteDialog,
      showNotification,
    });
  }, [deleteDialog, setDeleteDialog, showNotification]);

  // Toolbar: trigger group creation in GraphCanvas
  const handleToolbarCreateGroup = useCallback(() => {
    setCreateGroupSignal((prev) => prev + 1);
  }, []);

  // Persist the current canvas to the server for the active session.
  // viewData carries node positions and groups collected by GraphCanvas;
  // node references come from the store. Session content lives server-side
  // and is propagated as incremental ops (design step 6). Its stream connect
  // stores the session server-side (get-or-create), so a fresh/shared id needs
  // no eager POST.
  // Whether the active session already exists server-side (a sync client is
  // connected for it). Once true, an empty canvas is real content, not an
  // unmaterialised session to protect (D14 — see design §8.1 R4). Shared by
  // persistSessionSnapshot and scheduleAutoSave, which both gate on emptiness.
  const isSessionMaterialized = useCallback(
    () => syncRef.current?.sessionId === sessionId && syncRef.current.connected,
    [sessionId]
  );

  const persistSessionSnapshot = useCallback(
    (viewData) => {
      const state = useGraphStore.getState();
      const targetId = sessionId;
      // Suppress only while the session has never materialised server-side: an
      // empty, never-edited session must not register (D13).
      //
      // "Empty" has to mean the whole canvas, not just the graph. Annotations
      // and group boxes live only in ReactFlow's own node state — never in the
      // graph store — so asking `state.nodes.length` alone declared a session
      // holding nothing but annotations to be empty and dropped every save.
      // A canvas used purely for annotating (a blank session, notes and
      // shapes on it, no graph nodes at all) therefore persisted nothing, and
      // the annotations vanished the moment the session was switched away and
      // back. `viewData` is the snapshot being written and already carries
      // both lists, so the question can simply be asked correctly here.
      if (
        !shouldPersistSnapshot({
          isMaterialized: isSessionMaterialized(),
          graphNodeCount: state.nodes.length,
          annotationCount: viewData?.annotations?.length ?? 0,
          groupCount: viewData?.groups?.length ?? 0,
        })
      ) {
        return;
      }
      const positions = {};
      const parentIds = {};
      (viewData?.nodes || []).forEach((n) => {
        if (n.position) positions[n.id] = n.position;
        if (n.parentId) parentIds[n.id] = n.parentId;
      });
      // Annotations carry group boxes plus the free-floating overlays (notes,
      // labels, arrows) the canvas collects in viewData.annotations. All kinds
      // share one server-side annotation list (design 3.1).
      const annotationDocument = legacyMetadataToAnnotationDocument({
        groups: viewData?.groups || [],
        parentIds,
        annotations: viewData?.annotations || [],
      });
      const nextState = {
        node_refs: state.nodes.map((n) => n.id),
        positions,
        shape_overrides: state.shapeOverrides,
        type_shapes: state.typeShapes,
        hidden_node_ids: state.hiddenNodeIds || [],
        hidden_edge_ids: state.hiddenEdgeIds || [],
        dimmed_node_ids: state.dimmedNodeIds || [],
        dimmed_edge_ids: state.dimmedEdgeIds || [],
        edge_intensity: typeof state.edgeIntensity === 'number' ? state.edgeIntensity : 1.0,
        annotation_schema_version: annotationDocument.schema_version,
        annotations: annotationDocument.annotations,
      };
      // Emit the change as incremental ops (design step 6, replacing step 4's
      // full-state PUT). The session is normally connected already (D15); a
      // client whose connect has not happened yet connects here.
      const sync = ensureSyncConnected(targetId);
      sync?.syncState(nextState);
      sessionStore.touchSession(targetId, {
        empty: !nextState.node_refs.length && !nextState.annotations.length,
      });
      setSessionsVersion((v) => v + 1);
    },
    [sessionId, ensureSyncConnected, isSessionMaterialized]
  );

  // Human clipboard-paste / file-upload image creation (GraphCanvas's
  // onImageIngest). The server validates, optimizes and embeds the image (the
  // same pipeline the MCP create_image_annotation tool uses) and returns the
  // finished annotation, which applyIngestedImageOptimistically applies to
  // the canvas — through the same call site every other remote/self-authored
  // annotation change goes through (applyRemoteOp) — rather than waiting on
  // this browser's own SSE subscription to deliver it back. It also folds
  // the op into the sync client's baseline directly (foldLocalOp), so a
  // snapshot save triggered before the echo arrives (e.g. the user
  // repositions the annotation right away) diffs against a baseline that
  // already has it, instead of re-emitting a redundant create. The SSE
  // subscription still exists and still receives this op (attributed to a
  // dedicated server client id rather than this browser's own, precisely so
  // sessionSyncClient.js does not drop it as an echo of a self-authored op —
  // see backend/service/rest_api.py's ingest_session_image): whichever of
  // {this direct call, that echo} reaches applyRemoteOp first is the one that
  // actually renders it (createSelfEchoDedup.claim, consulted inside
  // applyRemoteOp's annotation_created/updated case) — the other is a no-op,
  // since the two are not guaranteed to arrive in a fixed order. `whenReady()`
  // waits for the same "session exists server-side" fact the op queue's own
  // flush already guards on (D13/D14: a session is never created until its
  // first real write), since this request bypasses that queue.
  //
  // The annotation id is generated *here*, client-side, and reserved in the
  // dedup (markPending) before the request is even sent — passed through as
  // `annotationId` so the server uses it rather than minting its own. This
  // must happen before either of the two deliveries can possibly reach
  // applyRemoteOp's claim() check, or that first delivery would find nothing
  // reserved and treat itself as an ordinary, never-raced annotation.
  const handleImageIngest = useCallback(
    async (dataUrl, position) => {
      const targetId = sessionId;
      const sync = ensureSyncConnected(targetId);
      const dedup = selfIngestedImageAnnotationIdsRef.current;
      const annotationId = crypto.randomUUID();
      dedup.markPending(annotationId);
      let delivered = false;
      try {
        await sync?.whenReady();
        if (syncRef.current?.sessionId !== targetId) return; // switched sessions mid-flight
        const result = await api.ingestSessionImage(targetId, {
          x: position.x,
          y: position.y,
          imageData: dataUrl,
          annotationId,
        });
        // Re-check after this second await too: the ingest POST is a real
        // network round trip (server-side fetch/optimize included), long
        // enough for the user to have switched to a different session while
        // it was in flight. The annotation is real and correctly created for
        // `targetId` server-side either way — only applying it to whatever
        // session happens to be active *now* (a different one) would be
        // wrong, since applyRemoteOp/foldLocalOp act on the current graph
        // store and the current sync client, not on `targetId` specifically.
        if (syncRef.current?.sessionId !== targetId) return; // switched sessions mid-flight
        const carriedAnnotation = await applyIngestedImageOptimistically({
          annotation: result?.annotation,
          applyRemoteOp,
          foldLocalOp: (op) => syncRef.current?.foldLocalOp(op),
        });
        // A 200 whose body carries no usable annotation is a failure, not a
        // delivery. Marking it delivered here is how "I picked a file and
        // nothing happened — no image, no error" used to arise: the canvas
        // never changed and nothing said why. Throw into the same catch every
        // other failure already uses, so it reports identically.
        if (!carriedAnnotation) {
          throw new Error(t('canvas.image_ingest_failed'));
        }
        delivered = true;
        sessionStore.touchSession(targetId);
        setSessionsVersion((v) => v + 1);
      } catch (error) {
        console.error('Error ingesting image:', error);
        showNotification('error', error.message || t('canvas.image_ingest_failed'));
      } finally {
        // This attempt never resolved into a rendered-here annotation: either
        // no server-side write ever happened at all (the request failed, or
        // this bailed out before ever sending it — the first guard above), or
        // one did but this browser gave up tracking it (switched sessions
        // after the POST resolved — the second guard above; a switch caught
        // by the first guard, before the POST, can never have a completed
        // write behind it). Either way, forgetting the mark is correct: there
        // is nothing left for *this* browser's own echo handling to resolve
        // against, so nothing should stay reserved
        // waiting for it.
        if (!delivered) dedup.forget(annotationId);
      }
    },
    [sessionId, ensureSyncConnected, syncRef, showNotification, t, applyRemoteOp]
  );

  // Ask GraphCanvas for a snapshot (positions + groups); the callback runs
  // after the snapshot has been persisted for the current session.
  const requestSessionSnapshot = useCallback((onDone) => {
    snapshotCallbacksRef.current.push(onDone);
    setSaveViewSignal((prev) => prev + 1);
    return () => {
      snapshotCallbacksRef.current = snapshotCallbacksRef.current.filter((cb) => cb !== onDone);
    };
  }, []);

  const captureNodesRef = useRef(null);
  // The canvas's card placer, read by every add path (utils/cardPlacement).
  const cardPlacerRef = useRef(null);
  useEffect(() => {
    setCardPlacerRef(cardPlacerRef);
    return () => setCardPlacerRef(null);
  }, []);
  const getCaptureState = useCallback(
    () => ({
      baseline: readyBaseline(syncForSession(syncRef.current, sessionIdRef.current)),
      members: useGraphStore.getState().nodes.map((node) => node.id),
      nodes: captureNodesRef.current?.() || [],
    }),
    [syncRef]
  );
  // The drawer preview needs only positions, so it never waits on a baseline.
  const getPreviewNodes = useCallback(() => captureNodesRef.current?.() || [], []);

  const [captureFlushQueue] = useState(createCaptureFlushQueue);
  const flushBeforeCapture = useCallback(
    (onReady) => {
      const targetId = sessionIdRef.current;
      const epoch = useGraphStore.getState().sessionEpoch;
      return captureFlushQueue({
        getSync: () => syncRef.current,
        sessionId: targetId,
        isCurrent: () =>
          sessionIdRef.current === targetId && useGraphStore.getState().sessionEpoch === epoch,
        requestSnapshot: requestSessionSnapshot,
        onReady,
      });
    },
    [captureFlushQueue, requestSessionSnapshot, syncRef]
  );

  // Callback from GraphCanvas when the saveViewSignal round-trip completes.
  // Always persists the session snapshot; additionally opens the Save View
  // dialog when that was what triggered the signal (toolbar button).
  const handleSaveView = useCallback(
    (viewData) => {
      setSaveViewSignal(0); // Reset signal so it doesn't re-trigger
      persistSessionSnapshot(viewData);
      const callbacks = snapshotCallbacksRef.current.splice(0);
      callbacks.forEach((cb) => cb?.());
      if (viewDialogRequestedRef.current) {
        const name = viewDialogRequestedRef.current;
        viewDialogRequestedRef.current = false;
        setSaveViewDialog({ name: typeof name === 'string' ? name : '' });
      }
    },
    [persistSessionSnapshot]
  );

  // Auto-save the current session (debounced) so it can be restored from the
  // session drawer later. Scheduled both from store-level changes (effect
  // below) and from canvas-internal changes that never reach the store, like
  // node drags and group creation.
  const autoSaveTimerRef = useRef(null);
  const scheduleAutoSave = useCallback(() => {
    // Mirrors persistSessionSnapshot's own emptiness guard (D14): without this
    // check, an empty canvas never even reaches persistSessionSnapshot, since
    // this guard runs first on every store-level change (last node removed,
    // double-Escape clear, an MCP clear_visualization).
    if (useGraphStore.getState().nodes.length === 0 && !isSessionMaterialized()) return;
    if (autoSaveTimerRef.current) clearTimeout(autoSaveTimerRef.current);
    autoSaveTimerRef.current = setTimeout(() => {
      autoSaveTimerRef.current = null;
      requestSessionSnapshot(null);
    }, 1500);
  }, [requestSessionSnapshot, isSessionMaterialized]);

  // Cards the built-in assistant put in the session with its view tools reach
  // the canvas like a collaborator's, where the server or the assistant placed
  // them. The browser that asked settles them as every add path does: clear
  // of the other cards, then revealed and pulsed; the save sends the moves.
  useEffect(() => {
    const settle = async (event) => {
      const adds = event.detail;
      const client = syncRef.current;
      if (!client || !adds?.node_ids?.length) return;
      const generation = sessionGenerationRef.current;
      const current = () =>
        generation === sessionGenerationRef.current && syncRef.current === client;
      try {
        await client.waitForRevision(adds.revision || 0);
        await remoteOpsChainRef.current;
      } catch {
        return;
      }
      if (!current()) return;
      releaseAfterDraw(() => {
        if (!current()) return;
        const { nodes, edges, selectedGraphNodes, pulseNode } = useGraphStore.getState();
        const { positions, reveal } = settleAssistantCards({
          addedIds: adds.node_ids,
          positionedIds: adds.positioned_node_ids,
          viewNodes: nodes,
          edges,
          selectedIds: selectedGraphNodes.map((n) => n.id),
          at: client.captureBaseline().positions,
        });
        if (Object.keys(positions).length) {
          // Queued after the assistant's own arrange, so it supersedes it.
          setAnimatedLayout((prev) => [
            ...(prev || []),
            { positions, animation: { animate: true, duration_ms: 400, easing: 'ease-in-out' } },
          ]);
          scheduleAutoSave();
        }
        reveal?.(pulseNode);
      });
    };
    window.addEventListener('chat-session-view-changed', settle);
    return () => window.removeEventListener('chat-session-view-changed', settle);
  }, [syncRef, releaseAfterDraw, setAnimatedLayout, scheduleAutoSave]);

  // This browser's own membership changes go to the session as explicit ops;
  // the first add materialises it, as a first save would. Removing from a
  // session that does not exist yet has nothing to change; the store applies
  // what is not sent at once. A sent change is rendered when the server
  // broadcasts the op, and after an add the layout save follows at
  // once rather than after the debounce: until their positions arrive,
  // another browser places them itself and its own save would overwrite
  // them, a drag made here meanwhile included.
  useEffect(() => {
    setMembershipPublisher((op, nodeIds, payload) => {
      const removes = op === 'nodes_removed' || (op === 'nodes_replaced' && !nodeIds.length);
      const nothingToSend = !nodeIds?.length && op !== 'nodes_replaced';
      const client =
        nothingToSend || (removes && !isSessionMaterialized())
          ? null
          : ensureSyncConnected(sessionId);
      if (!client) return false;
      client.sendMembership(op, nodeIds, {
        ...payload,
        onDrawn: () => {
          payload.onDrawn?.();
          // Next tick, once the canvas has the nodes; the debounced autosave
          // would reset this timer on that very render.
          setTimeout(() => requestSessionSnapshot(null), 0);
        },
      });
      return true;
    });
    return () => setMembershipPublisher(null);
  }, [
    sessionId,
    ensureSyncConnected,
    isSessionMaterialized,
    setMembershipPublisher,
    requestSessionSnapshot,
  ]);

  // Realtime publish timing for annotation changes — the "accepted operation
  // timing" from task-annotation-shared-session-realtime's slice_scope, split
  // out from the generic 1500ms autosave debounce above (which stays as-is
  // for graph-node positions and the local session-restore bookkeeping the
  // effect below triggers on every store-level change). The actual
  // immediate-vs-debounced decision lives in annotationChangeScheduler.js
  // (framework-agnostic, unit-tested against fake timers); this is just its
  // React wiring. `publishRef` carries the latest emptiness guard and
  // `requestSessionSnapshot` so the scheduler (created once and kept for the
  // component's lifetime) always calls through to the current session, not a
  // stale one captured at creation time.
  const publishRef = useRef(() => {});
  publishRef.current = () => {
    // No emptiness guard here, deliberately. This runs only for annotation
    // changes, and an annotation change IS a real write — it is precisely the
    // case D14's guard must not suppress. Mirroring scheduleAutoSave's
    // graph-node count instead meant that on a canvas with no graph nodes,
    // every annotation change was discarded before a snapshot was even
    // requested. `persistSessionSnapshot` still applies the corrected
    // whole-canvas guard at the end of the round trip, so a genuinely empty,
    // never-materialised session still does not register (D13).
    requestSessionSnapshot(null);
  };
  const annotationSchedulerRef = useRef(null);
  if (!annotationSchedulerRef.current) {
    annotationSchedulerRef.current = createAnnotationChangeScheduler({
      publish: () => publishRef.current(),
    });
  }
  const publishAnnotationChange = useCallback((kind) => {
    annotationSchedulerRef.current.schedule(kind);
  }, []);

  // GraphCanvas's onAnnotationChange callback (see AnnotationContext's
  // notifyChange doc comment for the kind vocabulary).
  const handleAnnotationChange = useCallback(
    (kind) => publishAnnotationChange(kind),
    [publishAnnotationChange]
  );

  useEffect(() => {
    return () => annotationSchedulerRef.current?.clearPending();
  }, []);

  // Serialize shortcuts and drawer undo, including the canvas snapshot round
  // trip: the pen's just-completed stroke may still be waiting to publish.
  const historyQueueRef = useRef(null);
  if (!historyQueueRef.current) historyQueueRef.current = createHistoryReplayQueue();
  const replaySessionAction = useCallback(
    (redo = false, activityId = undefined) =>
      historyQueueRef.current(async () => {
        const targetId = sessionId;
        try {
          annotationSchedulerRef.current.clearPending();
          if (autoSaveTimerRef.current) clearTimeout(autoSaveTimerRef.current);
          autoSaveTimerRef.current = null;
          return await replayCanvasHistory({
            sessionId: targetId,
            snapshot: () => new Promise((resolve) => requestSessionSnapshot(resolve)),
            getSync: () => syncRef.current,
            replay: redo ? api.redoSessionAction : api.undoSessionAction,
            clientId: api.getClientId(),
            activityId,
          });
        } catch (err) {
          showNotification(
            'error',
            t(redo ? 'history.session_redo_failed' : 'history.session_undo_failed')
          );
          throw err;
        }
      }),
    [sessionId, requestSessionSnapshot, syncRef, showNotification, t]
  );
  const handleSessionUndo = useCallback(() => replaySessionAction(), [replaySessionAction]);
  const handleSessionRedo = useCallback(() => replaySessionAction(true), [replaySessionAction]);
  // The chat's undo link: one named activity entry, e.g. the assistant's.
  const handleUndoActivity = useCallback(
    (activityId) => replaySessionAction(false, activityId),
    [replaySessionAction]
  );
  // Keyboard callbacks are fire-and-forget; the shared path reports failures.
  const shortcutUndo = useCallback(() => {
    handleSessionUndo().catch(() => {});
  }, [handleSessionUndo]);
  const shortcutRedo = useCallback(() => {
    handleSessionRedo().catch(() => {});
  }, [handleSessionRedo]);

  // Position-change callback GraphCanvas's onNodePositionChange fires for
  // both graph-node and annotation drags/moves alike. Graph node moves keep
  // the existing 1500ms scheduleAutoSave debounce (unaffected by this task);
  // annotation geometry publishes immediately at this release-time call.
  const handleNodePositionChange = useCallback(
    (nodeId, _position, nodeType) => {
      syncRef.current?.noteUserMoved([nodeId]);
      if (nodeType && CANVAS_ANNOTATION_TYPES.has(nodeType)) {
        publishAnnotationChange('geometry');
        return;
      }
      scheduleAutoSave();
    },
    [publishAnnotationChange, scheduleAutoSave]
  );

  useEffect(() => {
    scheduleAutoSave();
    return () => {
      if (autoSaveTimerRef.current) clearTimeout(autoSaveTimerRef.current);
      autoSaveTimerRef.current = null;
    };
  }, [
    nodes,
    edges,
    hiddenNodeIds,
    hiddenEdgeIds,
    dimmedNodeIds,
    dimmedEdgeIds,
    edgeIntensity,
    scheduleAutoSave,
  ]);

  // Callback: Create group (called when group is created inside GraphCanvas).
  // A group box is itself an annotation kind (ANNOTATION_TYPES includes
  // 'group'), so its creation publishes immediately like any other
  // create/delete/style/geometry annotation change, not the generic 1500ms
  // autosave debounce.
  const handleCreateGroup = useCallback(() => {
    showNotification('success', 'Group created');
    publishAnnotationChange('create');
  }, [showNotification, publishAnnotationChange]);

  // Confirm save view
  const handleConfirmSaveView = useCallback(
    async (name) => {
      if (!saveViewDialog) return;

      setIsSavingView(true);
      try {
        annotationSchedulerRef.current.clearPending();
        if (autoSaveTimerRef.current) clearTimeout(autoSaveTimerRef.current);
        autoSaveTimerRef.current = null;
        const result = await captureCanvasSession({
          sessionId,
          name,
          snapshot: () => new Promise((resolve) => requestSessionSnapshot(resolve)),
          getSync: () => ensureSyncConnected(sessionId),
          capture: () => flushBeforeCapture(() => buildCaptureContents(getCaptureState())),
          isCurrent: () => sessionIdRef.current === sessionId,
          read: api.getSession,
          save: api.saveSessionView,
        });
        if (!result.success) throw Object.assign(new Error(), { code: result.error });
        // Listed under recent sessions so it can be found when no link is returned.
        sessionStore.touchSession(result.session_id, { name });
        setSessionsVersion((v) => v + 1);
        clearTimeout(notificationTimeoutRef.current);
        setNotification({
          type: 'success',
          message: t('save_view.saved'),
          url: result.session_url,
        });
      } catch (error) {
        const codes = [
          'invalid_request',
          'access_denied',
          'session_not_found',
          'revision_conflict',
          'session_busy',
          'staged_changes',
          'invalid_presentation',
          'session_too_large',
          'too_many_sessions',
          'storage_error',
        ];
        showNotification(
          'error',
          t(`save_view.${codes.includes(error.code) ? error.code : 'failed'}`)
        );
      } finally {
        setIsSavingView(false);
        setSaveViewDialog(null);
      }
    },
    [
      saveViewDialog,
      sessionId,
      requestSessionSnapshot,
      ensureSyncConnected,
      flushBeforeCapture,
      getCaptureState,
      showNotification,
      t,
    ]
  );

  // Callback: Create subscription
  const handleCreateSubscription = useCallback(() => {
    dropPositionRef.current = null;
    setShowSubscriptionDialog(true);
  }, []);

  // Callback: Create agent
  const handleCreateAgent = useCallback(() => {
    dropPositionRef.current = null;
    setEditingAgentData(null);
    setShowAgentDialog(true);
  }, []);

  // Callback: View durable AgentRun history (optionally scoped to one agent)
  const handleViewAgentRuns = useCallback((agentId = null) => {
    setAgentRunsAgentId(agentId);
    setShowAgentDialog(false);
    setEditingAgentData(null);
    setShowAgentRunsDialog(true);
  }, []);

  // Callback: View agent proposals (optionally scoped to one agent)
  const handleViewAgentProposals = useCallback((agentId = null) => {
    setAgentProposalsAgentId(agentId);
    setShowAgentDialog(false);
    setEditingAgentData(null);
    setShowAgentProposalsDialog(true);
  }, []);

  // Save subscription node
  const handleSaveSubscription = useCallback(
    async (data) => {
      try {
        if (data.id && data.updates) {
          await persistNodeUpdates({
            entries: [{ id: data.id, updates: data.updates }],
            updateNode: api.updateNode,
            updateVisualization,
            onApplied: () => setEditingSubscriptionData(null),
          });
          showNotification(
            'success',
            t('notifications.subscription_updated', { name: data.updates.name })
          );
        } else {
          await createAtDropPosition((position) =>
            persistNewNodes({
              nodes: [data],
              addNodes: api.addNodes,
              addNodesToVisualization,
              toCanvas: (result) => createdNodesToCanvas([data], result, position),
            })
          );
          showNotification('success', t('notifications.subscription_created', { name: data.name }));
        }
      } catch (error) {
        console.error('Error saving subscription:', error);
        showNotification(
          'error',
          data?.updates
            ? t('notifications.subscription_update_error')
            : t('notifications.subscription_error')
        );
      }
    },
    [addNodesToVisualization, updateVisualization, showNotification, t, createAtDropPosition]
  );

  // Save agent nodes (create or update)
  const handleSaveAgent = useCallback(
    async (data) => {
      if (data.agentId) {
        // UPDATE
        await persistNodeUpdates({
          entries: agentUpdateEntries(data),
          updateNode: api.updateNode,
          updateVisualization,
        });

        showNotification('success', 'Agent updated');
      } else {
        // CREATE
        const { nodes: agentNodes, edges: agentEdges } = data;
        await createAtDropPosition((position) =>
          persistNewNodes({
            nodes: agentNodes,
            edges: agentEdges,
            addNodes: api.addNodes,
            addNodesToVisualization,
            toCanvas: (result) => agentCreateToCanvas(agentNodes, agentEdges, result, position),
          })
        );

        const agentNode = agentNodes.find((n) => n.type === 'Agent');
        showNotification('success', `Agent "${agentNode?.name || 'Agent'}" created`);
      }
    },
    [addNodesToVisualization, updateVisualization, showNotification, createAtDropPosition]
  );

  // Callback: Create node from toolbar
  const handleCreateNodeForType = useCallback(
    (nodeType, initialName = '') => {
      dropPositionRef.current = null;
      setCreateNodeName(initialName);
      if (schema?.node_types?.[nodeType]?.ui_form === 'skill') {
        setEditingSkillData(null);
        setSkillDialogType(nodeType);
      } else {
        setCreateNodeType(nodeType);
      }
    },
    [schema]
  );

  // Touch has no drag-to-canvas step to choose a position, so a node
  // created via a toolbar tap is centered in the viewport directly
  // (reusing the existing focus/center-camera primitive) instead of
  // landing wherever the layout defaults new nodes to. Desktop's
  // click-to-create and drag-to-canvas paths are unchanged.
  //
  // Deferred like FloatingSearch's identical newly-added-node case
  // (FloatingSearch.jsx): the canvas's own node state only picks up
  // addNodesToVisualization's update on a later render, so focusing
  // synchronously would target a node the canvas doesn't know about yet.
  const focusCreatedNode = useCallback(
    (createdNode) => {
      if (isCoarsePointer) {
        setTimeout(() => setFocusNodeId(createdNode.id), 100);
      }
    },
    [isCoarsePointer, setFocusNodeId]
  );

  // Create a node from CreateNodeDialog. API errors propagate so the dialog
  // can show them.
  const handleNodeCreated = useCallback(
    (node) =>
      createAtDropPosition((position) =>
        createDialogNode({
          node,
          addNodes: api.addNodes,
          addNodesToVisualization,
          showNotification,
          onDrawn: focusCreatedNode,
          position,
        })
      ),
    [addNodesToVisualization, showNotification, focusCreatedNode, createAtDropPosition]
  );

  // Callback: Save a skill node (create or update)
  const handleSaveSkill = useCallback(
    async (skillData) => {
      try {
        if ('id' in skillData) {
          const { id, updates } = skillData;
          await persistNodeUpdates({
            entries: [{ id, updates }],
            updateNode: api.updateNode,
            updateVisualization,
          });
          showNotification('success', 'Skill updated');
        } else {
          await createAtDropPosition((position) =>
            persistNewNodes({
              nodes: [skillData],
              addNodes: api.addNodes,
              addNodesToVisualization,
              toCanvas: (result) => createdNodesToCanvas([skillData], result, position),
            })
          );
          showNotification('success', `${skillData.type} "${skillData.name}" created`);
        }
      } catch (error) {
        console.error('Error saving skill:', error);
        showNotification('error', 'Could not save skill');
      }
    },
    [updateVisualization, addNodesToVisualization, showNotification, createAtDropPosition]
  );

  const handleCreateAKC = useCallback(() => {
    dropPositionRef.current = null;
    setEditingAKCData(null);
    setShowAKCDialog(true);
  }, []);

  const handleSaveAKC = useCallback(
    async (nodeData) => {
      try {
        if (nodeData.id) {
          const { id, ...updates } = nodeData;
          await persistNodeUpdates({
            entries: [{ id, updates }],
            updateNode: api.updateNode,
            updateVisualization,
          });
          showNotification('success', 'Knowledge collection updated');
        } else {
          await createAtDropPosition((position) =>
            persistNewNodes({
              nodes: [nodeData],
              addNodes: api.addNodes,
              addNodesToVisualization,
              toCanvas: (result) => createdNodesToCanvas([nodeData], result, position),
            })
          );
          showNotification('success', `Collection "${nodeData.name}" created`);
        }
      } catch (error) {
        console.error('Error saving AKC:', error);
        showNotification('error', 'Could not save knowledge collection');
      }
    },
    [addNodesToVisualization, updateVisualization, showNotification, createAtDropPosition]
  );

  const openAppearance = useCallback(
    (id) => {
      const state = useGraphStore.getState();
      const node = state.nodes.find((item) => item.id === id);
      if (!node) return;
      const keys = [`node:${id}`, `type:${node.nodeType || node.type}`];
      closeDetailNode();
      setAppearancePreview(null);
      setAppearanceError(null);
      // The dialog's original appearance is fixed at open, so its revisions are
      // too: Apply refuses once the store moves past them (NODE_SHAPES.md §
      // Editor flow), and only this dialog's own settled write advances them.
      setAppearanceDialog({
        instance: crypto.randomUUID(),
        node,
        revisions: Object.fromEntries(keys.map((key) => [key, state.shapeRevisions[key] || 0])),
      });
    },
    [closeDetailNode]
  );

  // Library writes for the appearance editor: each commits on its own and the
  // session's library cache is refreshed to the committed revision.
  const shapeLibrary = useMemo(() => {
    const committed = (entry) => {
      refreshSavedShapes(entry.revision);
      return entry;
    };
    return {
      usage: (key) => api.getSavedShapeUsage(key),
      create: (...args) => api.createSavedShape(...args).then(committed),
      update: (...args) => api.updateSavedShape(...args).then(committed),
      remove: (...args) => api.deleteSavedShape(...args).then(committed),
      refresh: () => refreshSavedShapes(null),
    };
  }, [refreshSavedShapes]);

  const applyAppearance = useCallback(
    (scope, selection) => {
      const client = syncRef.current;
      if (
        appearancePendingRef.current ||
        client
          ?.getPendingOps()
          .some((op) => op.op === 'node_shape_set' || op.op === 'type_shape_set')
      ) {
        setAppearanceError({ dialog: appearanceDialog, code: 'pending' });
        return;
      }
      const { node, revisions } = appearanceDialog;
      const state = useGraphStore.getState();
      if (
        !state.nodes.some((item) => item.id === node.id) ||
        Object.entries(revisions).some(
          ([key, revision]) => (state.shapeRevisions[key] || 0) !== revision
        )
      ) {
        setAppearanceError({ dialog: appearanceDialog, code: 'changed' });
        return;
      }
      if (!client || client.sessionId !== sessionId || sessionIdRef.current !== sessionId) {
        setAppearanceError({ dialog: appearanceDialog, code: 'pending' });
        return;
      }
      const op = appearanceOperation(scope, node, selection, revisions, crypto.randomUUID());
      appearancePendingRef.current = {
        id: op.operation_id,
        dialog: appearanceDialog,
        edited: false,
      };
      setAppearanceError(null);
      applyRemoteOp(op);
      client.sendOps([op]);
    },
    [appearanceDialog, syncRef, sessionId, applyRemoteOp]
  );

  // Callback: Context menu action triggered from schema-defined callback items
  const handleContextMenuAction = useCallback(
    (actionName) => {
      // Dispatch named callback actions from schema context_menu entries.
      // Add cases here as new callback-type actions are implemented.
      switch (actionName) {
        default:
          console.warn(
            `[handleContextMenuAction] Unhandled action: "${actionName}". Wire it up in App.jsx.`
          );
          showNotification('info', `Action: ${actionName}`);
      }
    },
    [addNodesToVisualization, showNotification]
  );

  // Toolbar save view: signal GraphCanvas to collect positions and trigger dialog
  const handleToolbarSaveView = useCallback(() => {
    viewDialogRequestedRef.current = true;
    setSaveViewSignal((prev) => prev + 1);
  }, []);

  // ── Session navigation ──────────────────────────────────────────────────

  // Shared-session lifecycle (STRUCTURE_REVIEW B1 slice 1): load a server-backed
  // session's canvas + seed the sync baseline. Extracted into useSharedSession
  // so the transition logic is testable in isolation.
  // Bound reset used on every session switch: drops assistant history, experts,
  // node overlays and selection carried over from the previous session and bumps
  // the assistant epoch so an in-flight reply can't land in the new session.
  const resetSessionScopedUi = useCallback(
    (targetSessionId) => resetSessionScopedState(t, language, targetSessionId),
    [resetSessionScopedState, t, language]
  );

  const { applyServerSession, loadSessionFromServer } = useSharedSession({
    clearVisualization,
    addNodesToVisualization,
    setHiddenNodeIds,
    setHiddenEdgeIds,
    setDimmedNodeIds,
    setDimmedEdgeIds,
    setEdgeIntensity,
    setPendingGroups,
    setPendingAnnotations,
    ensureSyncConnected,
    syncRef,
    resetSessionScopedState: resetSessionScopedUi,
    onSessionPayload: adoptSessionPayload,
    adoptFrames,
  });
  // Expose the latest applyServerSession to resyncFromServer (defined earlier).
  applyServerSessionRef.current = applyServerSession;

  // Leave a session that was deleted (by this user or another) for a new one
  // (design D11). A staged session is replaced by a staged one, created on the
  // server before anything is done in it, so a user who was staging keeps
  // staging (docs/SESSION_OVERLAY_CONTRACT.md §13, I2). Until the replacement
  // exists the deleted id stays active, and the server refuses anything still
  // naming it, rather than letting a write land in the graph meanwhile.
  const leaveDeletedSession = useCallback(
    async (deletedId, wasStaged) => {
      if (!wasStaged) {
        if (stagedAvailableRef.current && defaultWriteModeRef.current === 'staged') {
          // The installation's default governs the new session: created on
          // the server (the hook asked), with nothing written from the deleted
          // id meanwhile. Refused or unreachable: today's browser session.
          markModeUnknown(deletedId);
          clearVisualization();
          resetSessionScopedUi();
          try {
            const created = await api.createSession(null);
            if (!created?.id) throw new Error('no session created');
            await loadSessionFromServer(created.id, { eagerConnect: true });
            setSessionId(created.id);
            reflectSessionUrl(created.id);
            sessionStore.touchSession(created.id, { empty: true });
            forgetStagedSession(deletedId);
            return true;
          } catch (error) {
            console.error('Error creating the new session:', error);
          }
        }
        forgetStagedSession(deletedId);
        dropIntoFreshSession({
          freshId: api.generateVisualizationSessionId(),
          clearVisualization,
          resetSessionScopedState: resetSessionScopedUi,
          setSessionId,
          reflectSessionUrl,
          connectSession: connectSessionStream,
        });
        return true;
      }
      clearVisualization();
      resetSessionScopedUi();
      try {
        const created = await api.createSession(null, { writeMode: 'staged' });
        if (created?.write_mode !== 'staged' || !created?.id) {
          throw new Error('replacement session is not staged');
        }
        adoptWriteMode(created.id, 'staged');
        await loadSessionFromServer(created.id, { eagerConnect: true });
        setSessionId(created.id);
        reflectSessionUrl(created.id);
        sessionStore.touchSession(created.id, { empty: true });
        forgetStagedSession(deletedId);
        return true;
      } catch (error) {
        console.error('Error creating the staged replacement session:', error);
        forgetStagedSession(deletedId);
        dropIntoFreshSession({
          freshId: api.generateVisualizationSessionId(),
          clearVisualization,
          resetSessionScopedState: resetSessionScopedUi,
          setSessionId,
          reflectSessionUrl,
          connectSession: connectSessionStream,
        });
        showNotification('error', t('staged.replacement_failed'));
        return false;
      }
    },
    [
      forgetStagedSession,
      adoptWriteMode,
      markModeUnknown,
      clearVisualization,
      resetSessionScopedUi,
      loadSessionFromServer,
      setSessionId,
      connectSessionStream,
      showNotification,
      t,
    ]
  );

  // A session id the server refuses as retired (a deleted staged session's,
  // §5.3) answers its load like one it never held, so it opens as a
  // browser-only direct session that can never save: its stream and its
  // rename are refused. On the first such refusal, leave it as a deleted
  // staged session is left, with a notice. Not while this tab is deleting it:
  // that path leaves it.
  const retiredLeftRef = useRef(new Set());
  // Left again only after a stream has opened since: where something else
  // answers every stream with 404 (a proxy that does not route them), each
  // replacement would be refused too, and leaving must not repeat for ever.
  const retiredLeaveArmedRef = useRef(true);
  const leaveRetiredSession = useCallback(
    (id, cause) => {
      if (!id || sessionIdRef.current !== id) return;
      if (retiredLeftRef.current.has(id) || locallyDeletingRef.current.has(id)) return;
      if (!retiredLeaveArmedRef.current) {
        // Not left, but its writes are refused rather than sent unbound, and
        // the user is told, or edits would silently go nowhere.
        adoptWriteMode(id, 'staged');
        console.error(`Session ${cause} refused again; not leaving a second time:`, id);
        showNotification('error', t('sessions.writes_refused_unreachable'));
        return;
      }
      retiredLeaveArmedRef.current = false;
      retiredLeftRef.current.add(id);
      // Refuse writes naming it until the replacement exists.
      adoptWriteMode(id, 'staged');
      sessionStore.removeSession(id);
      setSessionsVersion((v) => v + 1);
      showNotification('info', t('sessions.link_retired'));
      leaveDeletedSession(id, true).then((left) => {
        // No replacement on the server, so no stream to re-arm it: a later
        // refusal leaves again.
        if (!left) retiredLeaveArmedRef.current = true;
        setSessionsVersion((v) => v + 1);
      });
    },
    [adoptWriteMode, leaveDeletedSession, showNotification, t]
  );

  // How the app starts without a ?session= link, once the capabilities are
  // known (or failed): where the installation stages by default, in a session
  // created on the server, so that default (and the hook) decide its mode;
  // otherwise, or if that is refused or unreachable, in the browser-made id
  // it opened with, which materialises direct on first save, as before. Until
  // then the starting id holds graph writes, so nothing is written from a
  // session about to be left, and nothing shows a staged one as direct.
  const settleStartingSession = useCallback(
    async (capabilities) => {
      const startId = startingSessionRef.current;
      if (!startId) return;
      startingSessionRef.current = null;
      // A start that stays in its browser-made id is stored on the server
      // now (D15), unless the user has already moved on from it.
      const settleDirect = () => {
        adoptSessionPayload(startId, null);
        if (sessionIdRef.current === startId) connectSessionStream(startId);
      };
      const stagesByDefault =
        capabilities?.staged_sessions === true &&
        capabilities?.session_write_mode_default === 'staged';
      // A link that fills the canvas (?view=, ?node=) loads into the session
      // it was opened in, rather than racing the create; an ?akc= kiosk
      // keeps writing its responses as before.
      const linkedStart = ['view', 'node', 'akc'].some((key) => _urlParams.get(key));
      if (!stagesByDefault || linkedStart) {
        settleDirect();
        return;
      }
      let created;
      try {
        created = await api.createSession(null);
      } catch (error) {
        console.error('Error creating the starting session:', error);
        settleDirect();
        return;
      }
      // Only a start the user has not moved on from is replaced: a switch, or
      // a canvas already in use, keeps the session the user is working in.
      const untouched =
        sessionIdRef.current === startId && useGraphStore.getState().nodes.length === 0;
      if (!created?.id || !untouched) {
        // Unused: nothing was written in it.
        if (created?.id) {
          api
            .deleteServerSession(created.id, api.getClientId())
            .catch((error) => console.error('Error deleting the unused starting session:', error));
        }
        settleDirect();
        return;
      }
      adoptSessionPayload(created.id, created);
      // New and empty, like the untouched canvas: entered at once, with no
      // load to wait on that a switch by the user could overtake. Its stream
      // connects now, so the first staged change shows as it happens.
      setSessionId(created.id);
      reflectSessionUrl(created.id);
      sessionStore.touchSession(created.id, { empty: true });
      setSessionsVersion((v) => v + 1);
      ensureSyncConnected(created.id)?.setBaseline(
        {},
        { seq: typeof created.seq === 'number' ? created.seq : 0 }
      );
      settleDirect();
    },
    [adoptSessionPayload, ensureSyncConnected, connectSessionStream, setSessionId]
  );
  settleStartingSessionRef.current = (capabilities) =>
    settleStartingSession(capabilities).finally(() => setSettlingStartId(null));

  // Keep the sync client's handlers pointed at the latest closures. A remote op
  // or resync triggers a debounced authoritative apply; a remote delete of the
  // active session drops the user into a fresh one with a notice (design D11);
  // a remote rename refreshes the recents name.
  useEffect(() => {
    syncHandlersRef.current = {
      // The stream's first snapshot: the server holds this session now. A
      // session this tab never read from the server (browser-only until now)
      // may have been switched to staged by someone else meanwhile, and that
      // op is not replayed to a first connect: read its mode.
      onReady: () => {
        retiredLeaveArmedRef.current = true;
        const readyId = syncRef.current?.sessionId;
        api.setSessionOnServer(readyId);
        if (!readyId || !stagedAvailableRef.current) return;
        // Staged changes made before the stream existed are not replayed.
        refreshStagedDiff();
        api.getSession(readyId).then(
          (payload) => {
            if (sessionIdRef.current === readyId) adoptSessionPayload(readyId, payload);
          },
          () => {}
        );
      },
      // Report recovery status back to the user (task fbd32fc9): a resync
      // that had to replay locally-queued ops means real, user-visible
      // content survived a dropped connection — worth a confirmation rather
      // than a silent reconciliation.
      onResync: async (resyncSessionId = sessionId) => {
        // Staged-change ops missed while disconnected are not replayed to the
        // canvas; the diff is read again instead.
        refreshStagedDiff();
        const recovered = await resyncFromServer(resyncSessionId);
        if (recovered > 0) {
          showNotification('info', t('sessions.reconnect_recovered', { count: recovered }));
        }
      },
      onRemoteOps: (ops, meta = {}) => {
        if (meta.sessionId && meta.sessionId !== sessionId) return;
        (ops || []).forEach((op) => {
          const generation = sessionGenerationRef.current;
          // Hold from receipt through the canvas commit, including queued work.
          const client = syncRef.current;
          const release = client?.holdLayoutSave() || null;
          remoteOpsChainRef.current = remoteOpsChainRef.current
            .then(async () => {
              // An edit can start after the wait resolves but before this
              // continuation runs: re-check after every await, then apply
              // synchronously with the last check.
              while (client?.hasLocalEdits()) await client.waitForLocalEdits();
              if (generation !== sessionGenerationRef.current) {
                release?.();
                return;
              }
              const baselineResult = meta.applyBaseline?.();
              if (meta.ownAppearance && appearancePendingRef.current?.id === op.operation_id) {
                const pending = appearancePendingRef.current;
                appearancePendingRef.current = null;
                // A dialog kept open for further edits now builds on this write.
                for (const key of Object.keys(pending.dialog.revisions)) {
                  if (op.revisions?.[key] != null)
                    pending.dialog.revisions[key] = op.revisions[key];
                }
                setAppearanceDialog((current) =>
                  current === pending.dialog && !pending.edited ? null : current
                );
                setAppearanceError((error) => (error?.dialog === pending.dialog ? null : error));
              }
              if (baselineResult === false && !meta.currentAppearance) {
                // Its attribution may still have been queued for the canvas.
                if (release) releaseAfterDraw(release);
                return;
              }
              let deferredRelease = false;
              try {
                if (isFrameOp(op)) {
                  applyRemoteFrameOp(op);
                } else if (!handleStagedSessionOp(op)) {
                  deferredRelease = op.op === 'nodes_added' || op.op === 'nodes_replaced';
                  await applyRemoteOp(
                    meta.ownAppearance ? meta.currentAppearance : op,
                    release,
                    generation
                  );
                } else if (op.op === 'graph_change_staged') {
                  refreshStagedEntities(op);
                } else if (
                  op.op === 'graph_changes_merged' ||
                  op.op === 'graph_changes_discarded'
                ) {
                  refreshStagedEntities(op, { removeMissing: true });
                }
              } finally {
                if (!deferredRelease && release) releaseAfterDraw(release);
              }
            })
            .catch(() => release?.());
        });
      },
      // This client's own annotation write just got acked with a fresh
      // server version/field_versions (dec-annotation-field-patches-and-
      // conflicts) — sessionSyncClient.js already folded it into its own
      // sync baseline; thread it onto the *live canvas node* too, so the
      // next local edit's autosave snapshot (which rebuilds from canvas node
      // data, not from the sync baseline) carries the true version forward
      // instead of the stale one from before this write. Without this, this
      // client's own next edit to the same annotation would send a stale
      // base_version and could spuriously conflict against nothing but its
      // own prior write. Goes through applyAnnotationUpsertToCanvas directly
      // rather than applyRemoteOp/its claim() gate — see that helper's own
      // comment for why this ack must not touch the image-ingest dedup.
      onLocalAnnotationsApplied: (ops) => {
        (ops || []).forEach((op) => applyAnnotationUpsertToCanvas(op?.annotation));
      },
      onAnnotationAttribution: (attribution) =>
        setRemoteAnnotationOps((prev) => [
          ...(prev || []),
          { ...attribution, action: 'attribution' },
        ]),
      onPresence: (r) => setRoster(r),
      onSelections: (s) => setRemoteSelections(s),
      onLeases: (l) => setRemoteLeases(l),
      onSessionRenamed: (name) => {
        sessionStore.renameSession(sessionId, name);
        setSessionsVersion((v) => v + 1);
      },
      onSessionDeleted: (deletedBy, deletedWriteMode) => {
        // Either side knowing the session was staged is enough: the notice
        // can come without its mode (a drained stream), and staged is final.
        // A mode not yet known counts as staged: leaving it for a direct
        // session could be the silent switch §13 rules out.
        const wasStaged =
          deletedWriteMode === 'staged' ||
          sessionWriteMode === 'staged' ||
          (!deletedWriteMode && sessionWriteMode === 'unknown');
        if (wasStaged) {
          // Handled by the local delete path only in the tab that deleted it:
          // the client id is shared by every tab of this browser.
          if (locallyDeletingRef.current.has(sessionId)) {
            deletedStagedRef.current.add(sessionId);
            return;
          }
          // Refuse writes naming the deleted id until the replacement exists,
          // even if this client had not learnt it was staged.
          adoptWriteMode(sessionId, 'staged');
          sessionStore.removeSession(sessionId);
          setSessionsVersion((v) => v + 1);
          showNotification('info', t('staged.session_deleted_remote'));
          leaveDeletedSession(sessionId, true).then(() => setSessionsVersion((v) => v + 1));
          return;
        }
        // Per tab, not per client id (shared by every tab of this browser).
        if (locallyDeletingRef.current.has(sessionId)) return;
        if (stagedAvailableRef.current && defaultWriteModeRef.current === 'staged') {
          // The new session is created as the installation's default says.
          sessionStore.removeSession(sessionId);
          setSessionsVersion((v) => v + 1);
          showNotification('info', t('sessions.session_deleted_remote'));
          leaveDeletedSession(sessionId, false).then(() => setSessionsVersion((v) => v + 1));
          return;
        }
        forgetStagedSession(sessionId);
        const dropped = receiveRemoteSessionDeleted({
          deletedBy: null,
          clientId: api.getClientId(),
          sessionId,
          generateSessionId: api.generateVisualizationSessionId,
          removeSession: sessionStore.removeSession,
          clearVisualization,
          resetSessionScopedState: resetSessionScopedUi,
          setSessionId,
          reflectSessionUrl,
          connectSession: connectSessionStream,
        });
        if (!dropped) return; // our own delete — already handled locally
        setSessionsVersion((v) => v + 1);
        showNotification('info', t('sessions.session_deleted_remote'));
      },
      onViewportSummoned: receiveSummon,
      onStreamRefused: () => leaveRetiredSession(syncRef.current?.sessionId, 'stream'),
      onCommand: (command) => {
        if (command?.type === 'tool_result' && command.result) {
          applyToolResultCommand(command.result, command.command_id);
        } else if (command?.type === 'node_pulse') {
          applyPulseCommand(command, command.command_id);
        }
      },
      // A 400/413 drop is terminal (malformed op, or a hard limit like the
      // annotation cap or an oversized layout_applied) — the op's effect
      // stays in the local canvas but will never persist or reach
      // collaborators. Surface it and resync so the canvas converges back to
      // whatever the server actually holds instead of silently drifting (R9).
      // Record the dropped op(s) first (review round 10): a resync already
      // in flight when this fires must know to exclude them from what it
      // folds/replays, or it would resurrect content the server just
      // permanently rejected.
      //
      // A 409 drop is the same "never retry this stale content" terminal
      // handling, but two distinct causes now share the status code:
      // LeaseConflict (task-annotation-exclusive-edit-leases) means another
      // client holds a live edit lease on the annotation this op targeted;
      // AnnotationFieldConflict (dec-annotation-field-patches-and-conflicts)
      // means no lease was held at all, but this op's base_version was stale
      // for a field someone else genuinely changed since. The two read very
      // differently to a user, so the response body (parsed by
      // sessionSyncClient.js only for a terminal drop) tells them apart —
      // `error: 'field_conflict'` is the REST /ops 409's structured detail
      // for the second cause; anything else (including LeaseConflict's plain
      // string detail) falls back to the pre-existing lease notice, the same
      // "someone else is editing this annotation" text the direct-acquire
      // denial already uses (GraphCanvas.jsx's annotationRemoteLocked).
      onDropped: (batch, status, body) => {
        (batch || []).forEach((op) => {
          recentlyDroppedOpsRef.current.add(op);
          if (op.operation_id && op.operation_id === appearancePendingRef.current?.id) {
            const pending = appearancePendingRef.current;
            appearancePendingRef.current = null;
            setAppearanceError((error) =>
              error && error.dialog !== pending.dialog
                ? error
                : {
                    dialog: pending.dialog,
                    code: body?.detail?.error === 'shape_revision_conflict' ? 'changed' : 'failed',
                  }
            );
          }
        });
        if (status === 409) {
          const detail = body && typeof body.detail === 'object' ? body.detail : null;
          if (detail && detail.error === 'field_conflict') {
            showNotification('info', t('context_menu.annotation_field_conflict'));
          } else if (detail?.error === 'shape_revision_conflict') {
            showNotification('error', t('sessions.change_not_saved'));
          } else {
            showNotification('info', t('context_menu.annotation_remote_locked'));
          }
        } else {
          showNotification('error', t('sessions.change_not_saved'));
        }
        resyncFromServer(sessionId);
      },
      // A change made while a broadcast held autosave is saved now.
      onHeldSaveReleased: () => requestSessionSnapshot(null),
    };
  }, [
    sessionId,
    sessionWriteMode,
    leaveDeletedSession,
    leaveRetiredSession,
    adoptWriteMode,
    forgetStagedSession,
    handleStagedSessionOp,
    refreshStagedEntities,
    refreshStagedDiff,
    resyncFromServer,
    requestSessionSnapshot,
    applyRemoteOp,
    applyRemoteFrameOp,
    applyAnnotationUpsertToCanvas,
    clearVisualization,
    resetSessionScopedUi,
    showNotification,
    t,
    applyToolResultCommand,
    applyPulseCommand,
    receiveSummon,
    syncHandlersRef,
    setRoster,
    setRemoteSelections,
    setRemoteLeases,
    connectSessionStream,
  ]);

  // Switch working session: persist the current one first (ops via the snapshot
  // round-trip), then swap the session ID (reconnects the SSE stream, reflects
  // the URL) and load the target's canvas from the server.
  const switchToSession = useCallback(
    (targetId, { register = true, eagerConnect = false, onMissing } = {}) => {
      // A retry of the current session (onRetryMode) is no switch away from it.
      if (targetId !== sessionIdRef.current) setUserSwitchedSession(true);
      requestSessionSnapshot(async () => {
        try {
          const hasContent = await loadSessionFromServer(targetId, { eagerConnect, onMissing });
          setSessionId(targetId);
          reflectSessionUrl(targetId);
          if (register) sessionStore.touchSession(targetId, { empty: !hasContent });
          setSessionsVersion((v) => v + 1);
        } catch {
          showNotification('error', t('sessions.connect_error'));
        }
      });
    },
    [requestSessionSnapshot, loadSessionFromServer, showNotification, t]
  );

  const handleNewSession = useCallback(() => {
    if (stagedAvailable) {
      setNewSessionDialogOpen(true);
      return;
    }
    switchToSession(api.generateVisualizationSessionId(), { register: false, eagerConnect: true });
    showNotification('info', t('sessions.new_session_started'));
  }, [stagedAvailable, switchToSession, showNotification, t]);

  const handleSelectSession = useCallback(
    (targetId) => {
      if (targetId !== sessionId) {
        noteSessionOpened(targetId);
        switchToSession(targetId);
      }
    },
    [sessionId, switchToSession, noteSessionOpened]
  );

  const handleCopySession = useCallback(
    async (targetId) => {
      try {
        if (targetId === sessionId) {
          await new Promise((resolve) => requestSessionSnapshot(resolve));
          await syncRef.current?.flushPending();
        }
        const source = sessionStore.getSession(targetId);
        const created = await api.copySession(
          targetId,
          // The server caps session names at 200 code points; slicing UTF-16
          // units could leave a lone surrogate the session store cannot save.
          Array.from(t('sessions.copy_name', { name: source?.name || targetId }))
            .slice(0, 200)
            .join('')
        );
        sessionStore.touchSession(created.id);
        sessionStore.renameSession(created.id, created.name);
        switchToSession(created.id);
      } catch (error) {
        showNotification(
          'error',
          t(error?.status === 413 ? 'sessions.copy_size_error' : 'sessions.copy_error')
        );
      }
    },
    [sessionId, syncRef, requestSessionSnapshot, switchToSession, showNotification, t]
  );

  // `notify: false` lets a caller confirm the copy itself (the header button).
  // `nodeId` makes it a link to that card in the session.
  const handleCopySessionLink = useCallback(
    async (targetId, { notify = true, nodeId = null } = {}) => {
      let link;
      try {
        ({ session_url: link } = await api.getSession(targetId));
      } catch {
        showNotification('error', t('sessions.link_unavailable'));
        return false;
      }
      // The server only knows its public URL when one is configured; otherwise
      // the address this app was opened at is the best shareable link.
      link ||= sessionShareUrl(targetId);
      if (nodeId) link = nodeShareUrl(link, nodeId);
      try {
        await navigator.clipboard.writeText(link);
      } catch {
        const el = document.createElement('textarea');
        el.value = link;
        document.body.appendChild(el);
        el.select();
        try {
          document.execCommand('copy');
        } finally {
          document.body.removeChild(el);
        }
      }
      if (notify) {
        showNotification('success', t(nodeId ? 'node_link.copied' : 'sessions.link_copied'));
      }
      return true;
    },
    [showNotification, t]
  );

  const handleCopyNodeLink = useCallback(
    (nodeId) => handleCopySessionLink(sessionId, { nodeId }),
    [handleCopySessionLink, sessionId]
  );

  // Mint a pulse-trigger token for the live session and copy the external
  // trigger URL to the clipboard. Re-minting rotates the token, so this both
  // creates and (re)issues the credential; any URL handed out earlier stops
  // working. Only offered for the session this browser is live on.
  const handleCopyTriggerUrl = useCallback(async () => {
    let link;
    try {
      ({ url: link } = await api.mintPulseTriggerUrl(sessionId));
    } catch {
      showNotification('error', t('sessions.trigger_url_failed'));
      return;
    }
    try {
      await navigator.clipboard.writeText(link);
    } catch {
      const el = document.createElement('textarea');
      el.value = link;
      document.body.appendChild(el);
      el.select();
      try {
        document.execCommand('copy');
      } finally {
        document.body.removeChild(el);
      }
    }
    showNotification('success', t('sessions.trigger_url_copied'));
  }, [sessionId, showNotification, t]);

  const handleConnectSession = useCallback(
    (targetId) => {
      if (!sessionStore.isValidSessionId(targetId)) {
        showNotification('error', t('sessions.invalid_session_id'));
        return;
      }
      setConnectDialogOpen(false);
      if (targetId !== sessionId) {
        noteSessionOpened(targetId);
        // Explicit connect-by-id is a join, not a locally generated id: connect
        // eagerly even if the session hasn't been saved server-side yet (R1).
        switchToSession(targetId, { eagerConnect: true });
      }
    },
    [sessionId, switchToSession, showNotification, t, noteSessionOpened]
  );

  // ── Reference tiles (docs/ANNOTATION_CONTRACT.md "Reference tiles") ──────
  // What the canvas can decide for itself (no target; a url target whose
  // scheme it refuses to link) it already has. This answers the one thing
  // only the host knows, and answers `undefined` — "no opinion" — for
  // everything it does not actually know, because greying out a live tile is
  // as wrong as leaving a dead one looking live.
  const isReferenceTargetAvailable = useCallback((targetKind, target) => {
    // A session id that cannot be a session id is unreachable with certainty.
    // A well-formed one that is not in this browser's local session list is
    // NOT: that list is what this browser has visited, not what exists on the
    // server, so a colleague's shared session would be marked broken on the
    // strength of never having been opened here.
    if (targetKind === 'session') {
      return sessionStore.isValidSessionId(target) ? undefined : false;
    }
    // `url` is the canvas's own scheme check, and a `resource` target needs a
    // graph lookup this cannot do synchronously during render — it is resolved
    // when the reference is actually opened (handleReferenceOpen below).
    return undefined;
  }, []);

  const handleReferenceOpen = useCallback(
    async ({ targetKind, target }) => {
      if (targetKind === 'session') {
        if (!sessionStore.isValidSessionId(target)) {
          showNotification('error', t('sessions.invalid_session_id'));
          return;
        }
        if (target === sessionId) {
          showNotification('info', t('context_menu.reference_already_here'));
          return;
        }
        // Eager connect for the same reason handleConnectSession above does
        // it: this is a join by id, not a session this browser created.
        //
        // `onMissing` for the same reason the ?session= deep-link path passes
        // it (contract §5.3): a 404 does not throw — the hook clears the
        // canvas and seeds a new session under that id — so without this,
        // following a tile to a session that has since been deleted would move
        // the user off their board onto a blank canvas with no explanation.
        // A reference tile is the same kind of deep link.
        noteSessionOpened(target);
        switchToSession(target, {
          eagerConnect: true,
          onMissing: () => showNotification('info', t('sessions.link_not_found')),
        });
        return;
      }
      if (targetKind === 'url') {
        // Re-checked here even though the canvas refuses to render an unsafe
        // target as openable and the server refuses to store one. This is the
        // call that actually hands a string to the browser, and a guard at the
        // point of use costs one function call; the alternative is trusting
        // every layer upstream of it to have stayed correct.
        //
        // Validate the original value so edge controls cannot be trimmed away;
        // open the gate's trimmed form so accepted padding resolves correctly.
        const safeTarget = trimReferenceTarget(target);
        if (!isSafeReferenceUrl(target)) {
          showNotification('error', t('context_menu.reference_unsafe_target'));
          return;
        }
        // `noopener,noreferrer`: the opened page must not get a handle on this
        // window (reverse tabnabbing) and should not be told where it came
        // from.
        window.open(safeTarget, '_blank', 'noopener,noreferrer');
        return;
      }
      if (targetKind === 'resource') {
        // Bring the node into the view and focus it. The existence check is
        // here rather than in the resolver above because it needs the server:
        // a resource reference therefore reports a missing target when it is
        // followed, not before.
        try {
          const details = await api.getNodeDetails(target);
          if (!details?.node) {
            showNotification('error', t('context_menu.reference_broken_target'));
            return;
          }
          publishMembership('nodes_added', [details.node.id], {
            nodes: [details.node],
            onDrawn: () => setFocusNodeId(target),
          });
        } catch {
          showNotification('error', t('context_menu.reference_broken_target'));
        }
      }
    },
    [
      sessionId,
      switchToSession,
      showNotification,
      t,
      publishMembership,
      setFocusNodeId,
      noteSessionOpened,
    ]
  );

  const handleRenameSession = useCallback(
    (name) => {
      if (!renameDialog) return;
      const { id } = renameDialog;
      sessionStore.renameSession(id, name);
      api.renameServerSession(id, name).catch((error) => {
        // A rename creates a session the server does not hold: its own 404
        // means the id is retired (a proxy's 404 is not that, as for the
        // stream).
        if (error?.status === 404 && error.data?.detail === 'session not found') {
          leaveRetiredSession(id, 'rename');
        }
      });
      setSessionsVersion((v) => v + 1);
      setRenameDialog(null);
    },
    [renameDialog, leaveRetiredSession]
  );

  // Open the delete confirmation, first checking the roster so the dialog can
  // warn when other users are connected (design 3.6). The roster is populated
  // only once clients subscribe via the realtime stream (step 7), so in step 4
  // it is typically empty and the warning stays dormant.
  const handleRequestDeleteSession = useCallback(
    async (targetId) => {
      let connectedOthers = 0;
      let staged = false;
      try {
        const payload = await api.getSession(targetId);
        const roster = payload?.roster || [];
        connectedOthers = roster.filter((m) => m.client_id !== api.getClientId()).length;
        staged = payload?.write_mode === 'staged';
        adoptSessionPayload(targetId, payload);
      } catch {
        // Session may not exist server-side yet — nothing to warn about.
      }
      // Deleting a staged session drops its unmerged changes with it (§13),
      // and the dialog must say so whenever the delete will: the confirm
      // discards exactly when this flag is set. No count: the diff counts
      // only what this reader may see, and the whole layer goes.
      if (targetId === sessionId && sessionWriteMode === 'staged') staged = true;
      setDeleteSessionDialog({ id: targetId, connectedOthers, staged });
    },
    [adoptSessionPayload, sessionId, sessionWriteMode]
  );

  const handleConfirmDeleteSession = useCallback(async () => {
    if (!deleteSessionDialog) return;
    const { id, staged: wasStaged } = deleteSessionDialog;
    setDeleteSessionDialog(null);
    // The deleted session's own mode: the user may switch sessions while the
    // delete is in flight.
    const modeAtConfirm = sessionIdRef.current === id ? sessionWriteModeRef.current : null;
    const modeOfDeleted = () =>
      sessionIdRef.current === id ? sessionWriteModeRef.current : modeAtConfirm;
    locallyDeletingRef.current.add(id);
    deletesInFlightRef.current.add(id);
    // What an earlier delete of this id learnt does not decide this one: a
    // direct id can be opened, and deleted, again.
    deletedStagedRef.current.delete(id);
    try {
      let browserOnly = false;
      try {
        // The user confirmed a dialog that said a staged session's changes
        // go with it.
        const answer = await api.deleteServerSession(id, api.getClientId(), {
          discardStaged: wasStaged,
        });
        // Switched to staged after the dialog opened, with the notice not here yet.
        if (answer?.write_mode === 'staged') deletedStagedRef.current.add(id);
      } catch (error) {
        browserOnly = error?.status === 404;
        let gone = browserOnly || deletedStagedRef.current.has(id);
        if (!gone && (typeof error?.status !== 'number' || error.status >= 500)) {
          // No answer, or a server error that may have come after the delete
          // landed: ask whether the session is still there rather than report
          // a failure that did not happen.
          gone = await api.getSession(id).then(
            () => false,
            (e) => e?.status === 404
          );
        }
        if (!gone) {
          // A session that was not deleted keeps its work: never act as if it
          // were gone.
          locallyDeletingRef.current.delete(id);
          showNotification('error', refusalText(t, error, 'staged.delete_failed'));
          return;
        }
        // 404: the session only ever existed locally.
      }
      sessionStore.removeSession(id);
      // The server's notice may say staged where this tab thought direct (it
      // was switched meanwhile): then the replacement is staged too. So does a
      // mode not known yet - unless the server never held the session, which
      // makes it browser-only and direct (§5.1). The current mode, not the one
      // this callback closed over: it may have changed during the delete.
      const modeNow = modeOfDeleted();
      const leftStaged =
        wasStaged ||
        deletedStagedRef.current.has(id) ||
        modeNow === 'staged' ||
        (modeNow === 'unknown' && !browserOnly);
      if (sessionIdRef.current === id) {
        // Deleting the active session: drop its content and switch into a fresh
        // one (design 3.6); a staged one into a staged one (§13). Other
        // connected clients are notified via the server's session_deleted
        // broadcast.
        showNotification(
          'info',
          t(leftStaged ? 'staged.session_deleted' : 'sessions.session_deleted')
        );
        await leaveDeletedSession(id, leftStaged);
      } else if (leftStaged) {
        forgetStagedSession(id);
      }
      setSessionsVersion((v) => v + 1);
    } finally {
      deletesInFlightRef.current.delete(id);
    }
  }, [
    deleteSessionDialog,
    sessionId,
    leaveDeletedSession,
    forgetStagedSession,
    showNotification,
    t,
  ]);

  // Start a new session. Where the backend can stage, the user chooses how it
  // writes; a staged session is created on the server first (§5.1).
  const startNewSession = useCallback(
    async (mode) => {
      setNewSessionDialogOpen(false);
      if (mode !== 'staged') {
        switchToSession(api.generateVisualizationSessionId(), {
          register: false,
          eagerConnect: true,
        });
        showNotification('info', t('sessions.new_session_started'));
        return;
      }
      try {
        const created = await api.createSession(null, { writeMode: 'staged' });
        if (created?.write_mode !== 'staged' || !created?.id) {
          throw new Error(t('staged.create_failed'));
        }
        api.setSessionOnServer(created.id);
        adoptWriteMode(created.id, 'staged');
        switchToSession(created.id, { eagerConnect: true });
        showNotification('info', t('staged.new_session_started'));
        return created.id;
      } catch (error) {
        showNotification('error', refusalText(t, error, 'staged.create_failed'));
      }
    },
    [switchToSession, adoptWriteMode, showNotification, t]
  );

  // Ask the assistant for fixes to content warnings. Where the backend can
  // stage they are made in a staged session, a new one if this one is direct;
  // the request then waits until the app is in it.
  const [fixRequest, setFixRequest] = useState(null);
  const handleSuggestFixes = useCallback(
    async (request) => {
      setSettingsOpen(false);
      const target =
        stagedAvailable && sessionWriteMode === 'direct'
          ? await startNewSession('staged')
          : sessionId;
      if (target) setFixRequest({ sessionId: target, request });
    },
    [stagedAvailable, sessionWriteMode, startNewSession, sessionId]
  );
  useEffect(() => {
    if (!fixRequest || fixRequest.sessionId !== sessionId) return;
    setFixRequest(null);
    useGraphStore.getState().requestAssistant({ ...fixRequest.request, suggestFixes: true });
  }, [fixRequest, sessionId]);

  // Switch the active session from direct to staged (§5.2): irreversible, so
  // only after the user confirmed it. A session that so far exists only in
  // this browser is created on the server first, as direct, then switched.
  const confirmSwitchToStaged = useCallback(async () => {
    setSwitchToStagedConfirm(false);
    const targetId = sessionId;
    const clientId = api.getClientId();
    try {
      let payload;
      try {
        payload = await api.setSessionWriteMode(targetId, 'staged', clientId);
      } catch (error) {
        if (error.status !== 404) throw error;
        await api.renameServerSession(targetId, currentSessionName || null);
        payload = await api.setSessionWriteMode(targetId, 'staged', clientId);
      }
      if (payload?.write_mode !== 'staged') throw new Error(t('staged.switch_failed'));
      adoptWriteMode(targetId, 'staged');
      // Only while it is still the session the user is in: the stream must
      // never be bound to one the user has left (its notices act on the
      // active session).
      if (sessionIdRef.current === targetId) ensureSyncConnected(targetId);
      showNotification('info', t('staged.switched'));
    } catch (error) {
      if (typeof error?.status !== 'number' || error.status >= 500) {
        // The switch may have landed with its answer lost: read what the
        // server holds, so a staged session never goes on looking direct.
        const now = await api.getSession(targetId).catch(() => null);
        if (now) adoptSessionPayload(targetId, now);
        if (now?.write_mode === 'staged') {
          if (sessionIdRef.current === targetId) ensureSyncConnected(targetId);
          showNotification('info', t('staged.switched'));
          return;
        }
        if (!now) {
          // Neither answered: the session may be staged now. Hold its graph
          // writes until its mode is read again (the bar offers Retry).
          markModeUnknown(targetId);
        }
      }
      showNotification('error', refusalText(t, error, 'staged.switch_failed'));
    }
  }, [
    sessionId,
    currentSessionName,
    adoptWriteMode,
    adoptSessionPayload,
    markModeUnknown,
    ensureSyncConnected,
    showNotification,
    t,
  ]);

  // After a merge or discard from the review: re-read what it touched (its op
  // does the same when it arrives; this covers a stream that is down), and put
  // nodes merged as new on the canvas.
  const handleStagedLayerChanged = useCallback(
    async (result) => {
      refreshStagedDiff();
      await refreshStagedEntities(
        { removals: result?.removed_entries || [] },
        { removeMissing: true }
      );
      const created = (result?.merged || [])
        .map((item) => item?.new_entity_id)
        .filter((id) => typeof id === 'string' && id);
      if (!created.length) return;
      const sessionAtStart = sessionId;
      const found = await Promise.all(
        created.map((id) => api.getNodeDetails(id).catch(() => null))
      );
      if (syncRef.current?.sessionId !== sessionAtStart) return;
      const nodes = found.map((r) => r?.node).filter(Boolean);
      if (nodes.length) {
        publishMembership(
          'nodes_added',
          nodes.map((n) => n.id),
          { nodes, edges: found.flatMap((r) => r?.edges || []) }
        );
      }
    },
    [refreshStagedDiff, refreshStagedEntities, sessionId, syncRef, publishMembership]
  );

  const closeStagedReview = useCallback(() => setStagedReviewOpen(false), []);

  // The diff's states; when the diff cannot be read, those the composed reads
  // put on each entity (`staged_state`), so a staged entity stays marked.
  const canvasStagedStates = useMemo(() => {
    if (!stagedDiffError) return stagedStates;
    const fromReads = (list) =>
      Object.fromEntries(
        (list || [])
          .filter((e) => e?.staged_state && e.staged_state !== 'none')
          .map((e) => [e.id, e.staged_state])
      );
    return {
      nodes: { ...fromReads(nodes), ...stagedStates.nodes },
      edges: { ...fromReads(edges), ...stagedStates.edges },
    };
  }, [nodes, edges, stagedStates, stagedDiffError]);

  const stagedStateLabels = useMemo(
    () => ({
      created: t('staged.marker.created'),
      updated: t('staged.marker.updated'),
      orphaned: t('staged.marker.orphaned'),
      deleted: t('staged.marker.deleted'),
    }),
    [t]
  );

  const marksLegendLabels = useMemo(
    () => ({
      title: t('canvas.marks_legend_title'),
      moveLabel: t('canvas.marks_legend_move'),
      collapseLabel: t('canvas.marks_legend_collapse'),
      expandLabel: t('canvas.marks_legend_expand'),
    }),
    [t]
  );

  const chatPanelOpen = useGraphStore((state) => state.chatPanelOpen);
  const [safeArea, setSafeArea] = useState(() => readSafeAreaInsets(null));
  useLayoutEffect(() => {
    const read = () => {
      const next = readSafeAreaInsets(appRef.current);
      setSafeArea((prev) =>
        Object.keys(next).every((side) => next[side] === prev[side]) ? prev : next
      );
    };
    read();
    window.addEventListener('resize', read);
    return () => window.removeEventListener('resize', read);
  }, []);
  const marksLegendInsets = useMemo(
    () =>
      marksLegendInsetsFor({
        fullscreen: fullscreenCanvasActive,
        isMobile,
        chatPanelOpen,
        drawerOpen,
        safeArea,
      }),
    [fullscreenCanvasActive, isMobile, chatPanelOpen, drawerOpen, safeArea]
  );

  const stagedGraphEntity = useCallback((kind, id) => {
    const store = useGraphStore.getState();
    return (kind === 'node' ? store.nodes : store.edges).find((e) => e.id === id) || null;
  }, []);
  const stagedTypeLabel = useCallback(
    (type) => getTypeLabel(schema, type, language),
    [schema, language]
  );

  // Export full graph from backend API
  const handleExportGraph = useCallback(async () => {
    try {
      const data = await api.exportGraph();

      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${exportFileStem(presentation?.branding)}-${new Date().toISOString().slice(0, 10)}.json`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);

      showNotification('success', t('menu.export_success'));
    } catch (error) {
      console.error('Error exporting graph:', error);
      showNotification('error', t('menu.export_error'));
    }
  }, [presentation, showNotification, t]);

  // Handle drop from toolbar onto canvas: open the type's create dialog, and
  // remember the drop point so the created node is drawn there.
  const handleDropCreateNode = useCallback(
    (nodeType, position) => {
      if (nodeType === 'Agent') {
        handleCreateAgent();
      } else if (nodeType === 'EventSubscription') {
        handleCreateSubscription();
      } else if (nodeType === 'ActiveKnowledgeCollection') {
        handleCreateAKC();
      } else if (schema?.node_types?.[nodeType]?.ui_form === 'skill') {
        setCreateNodeName('');
        setEditingSkillData(null);
        setSkillDialogType(nodeType);
      } else {
        setCreateNodeName('');
        setCreateNodeType(nodeType);
      }
      dropPositionRef.current = position || null;
    },
    [handleCreateAgent, handleCreateSubscription, handleCreateAKC, schema]
  );

  // Handle node update from edit dialog
  const handleNodeUpdate = useCallback(
    async (nodeId, updates) => {
      try {
        await persistNodeUpdates({
          entries: [{ id: nodeId, updates }],
          updateNode: api.updateNode,
          updateVisualization,
          onApplied: closeEditingNode,
        });
        showNotification('success', 'Node updated');
      } catch (error) {
        console.error('Error updating node:', error);
        showNotification('error', 'Could not update node');
      }
    },
    [updateVisualization, closeEditingNode, showNotification]
  );

  // Modal dialog open/close (and edit-target) state, bundled for AppDialogs
  // (STRUCTURE_REVIEW B1 slice 3). The double-Escape guard and SessionDrawer's
  // suspendEscape derive from this bundle, so it stays assembled in App;
  // AppDialogs owns only the rendering of the stack. The dialogs that address
  // graph content (editingEdge, deleteDialog) live in the store next to
  // editingNode/detailNode so a session switch resets them all at once.
  const dialogs = {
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
    onViewAgentRuns: handleViewAgentRuns,
    showAgentProposalsDialog,
    setShowAgentProposalsDialog,
    agentProposalsAgentId,
    onViewAgentProposals: handleViewAgentProposals,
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
  };

  const handleRequestRenameSession = useCallback(
    (id) => {
      const entry = sessionStore.getSession(id);
      setRenameDialog({ id, name: entry?.name || '' });
    },
    [setRenameDialog]
  );
  const handleOpenSettings = useCallback(() => setSettingsOpen(true), []);
  const interactiveGuideActive = useGraphStore((state) => state.guide.isActive);
  const continuePanel = useContinueSessionPanel({
    // Not while the session drawer is open: it lists the same sessions.
    enabled: _openedWithoutLink && !interactiveGuideActive && !drawerOpen && !userSwitchedSession,
    sessions,
    currentSessionId: sessionId,
    canvasEmpty: nodes.length === 0 && !canvasHasAnnotations,
  });
  const { dismiss: dismissContinuePanel } = continuePanel;
  const firstRunGuide = useFirstRunGuide({
    // Off until the presentation has loaded, so an installation that turns it
    // off never flashes it.
    enabled: !!presentation && presentation.first_run_guide !== false && !interactiveGuideActive,
    canvasEmpty: nodes.length === 0,
    returning: continuePanel.returning,
  });
  const { reopen: reopenFirstRunGuide } = firstRunGuide;
  const handleOpenFirstRunGuide = useCallback(() => {
    setDrawerOpen(false);
    reopenFirstRunGuide();
  }, [reopenFirstRunGuide]);
  const handleOpenConnectSession = useCallback(() => setConnectDialogOpen(true), []);
  const handleToggleLock = useCallback(
    () => setCanvasLocked(!canvasLocked),
    [canvasLocked, setCanvasLocked]
  );

  // Activates an annotation tool as the toolbox's keyboard activation does.
  const [annotationToolRequest, setAnnotationToolRequest] = useState(null);
  const handleSelectAnnotationTool = useCallback((kind, options) => {
    setAnnotationToolRequest((prev) => ({ kind, options, seq: (prev?.seq ?? 0) + 1 }));
  }, []);

  const openTemplateDialog = useCallback(
    (selection = templateSelectionRef.current) => {
      const selected = selection.map((node) => ({
        id: node.id,
        annotation: CANVAS_ANNOTATION_TYPES.has(node.type),
      }));
      setTemplateDialog({ sessionId, selected, id: ++templateDialogIdRef.current });
    },
    [sessionId]
  );

  // The command box's registry. Only this interactive view provides it; kiosk
  // views render outside App and so register nothing.
  const [commandRegistry] = useState(createCommandRegistry);
  useEffect(
    () =>
      commandRegistry.register({
        id: 'template:insert',
        isAvailable: () => false,
        execute: async (_context, template) => {
          const targetId = sessionId;
          const sync = ensureSyncConnected(targetId);
          await sync?.whenReady();
          if (sessionIdRef.current !== targetId || syncRef.current !== sync)
            throw new Error('Session is no longer available');
          await flushBeforeCapture();
          await new Promise((resolve) => requestSessionSnapshot(resolve));
          await sync?.flushPending();
          if (sessionIdRef.current !== targetId || syncRef.current !== sync)
            throw new Error('Session is no longer available');
          await api.insertTemplate(targetId, { template_id: template.template_id });
          if (sessionIdRef.current === targetId && syncRef.current === sync)
            await resyncFromServer(targetId);
        },
      }),
    [
      commandRegistry,
      sessionId,
      ensureSyncConnected,
      flushBeforeCapture,
      requestSessionSnapshot,
      syncRef,
      resyncFromServer,
    ]
  );
  const appCommands = useMemo(
    () =>
      buildAppCommands(
        {
          schema,
          language,
          sessionId,
          sessionListed: sessions.some((entry) => entry.id === sessionId),
          canvasLocked,
          commandBoxOnlyAvailable: preferencesSignedIn && llmAvailable,
        },
        {
          onCreateNode: handleCreateNodeForType,
          onCreateAgent: handleCreateAgent,
          onCreateSubscription: handleCreateSubscription,
          onSaveView: handleToolbarSaveView,
          onSaveTemplate: openTemplateDialog,
          onCreateGroup: handleToolbarCreateGroup,
          onCreateActiveKnowledgeCollection: handleCreateAKC,
          onOpenSettings: handleOpenSettings,
          onToggleCommandBoxOnly: handleToggleCommandBoxOnly,
          onNewSession: handleNewSession,
          onConnectSession: handleOpenConnectSession,
          onRenameSession: handleRequestRenameSession,
          onCopySession: handleCopySession,
          onCopySessionLink: handleCopySessionLink,
          onCopyTriggerUrl: handleCopyTriggerUrl,
          onDeleteSession: handleRequestDeleteSession,
          onToggleLock: handleToggleLock,
          onEnterFullscreen: enterFullscreenCanvas,
          onSelectAnnotationTool: handleSelectAnnotationTool,
        }
      ),
    [
      schema,
      language,
      sessionId,
      sessions,
      canvasLocked,
      preferencesSignedIn,
      llmAvailable,
      handleCreateNodeForType,
      handleCreateAgent,
      handleCreateSubscription,
      handleToolbarSaveView,
      openTemplateDialog,
      handleToolbarCreateGroup,
      handleCreateAKC,
      handleOpenSettings,
      handleToggleCommandBoxOnly,
      handleNewSession,
      handleOpenConnectSession,
      handleRequestRenameSession,
      handleCopySession,
      handleCopySessionLink,
      handleCopyTriggerUrl,
      handleRequestDeleteSession,
      handleToggleLock,
      enterFullscreenCanvas,
      handleSelectAnnotationTool,
    ]
  );
  useEffect(() => {
    const cleanups = appCommands.map((command) => commandRegistry.register(command));
    return () => cleanups.forEach((cleanup) => cleanup());
  }, [commandRegistry, appCommands]);

  // The session drawer is non-modal (in either shell), so any dialog can be
  // stacked on top of it; while one is open, Escape belongs to that dialog.
  const suspendEscape = !!(
    settingsOpen ||
    connectDialogOpen ||
    renameDialog ||
    deleteSessionDialog ||
    newSessionDialogOpen ||
    stagedReviewOpen ||
    switchToStagedConfirm ||
    clearConfirm ||
    createNodeType ||
    editingNode ||
    detailNode ||
    editingEdge ||
    deleteDialog ||
    saveViewDialog ||
    showSubscriptionDialog ||
    showAgentDialog ||
    showAgentRunsDialog ||
    showAgentProposalsDialog ||
    skillDialogType ||
    showAKCDialog
  );

  const shellProps = {
    flushBeforeCapture,
    getCaptureState,
    getPreviewNodes,
    onUndoActivity: handleUndoActivity,
    graphName: stats?.federation?.local_graph_name,
    branding: presentation?.branding,
    writeModeProps:
      sessionId !== settlingStartId
        ? {
            writeMode: sessionWriteMode,
            stagedAvailable,
            pendingCount: stagedPendingCount,
            diffUnavailable: !!stagedDiffError,
            onReview: () => setStagedReviewOpen(true),
            onSwitchToStaged: () => setSwitchToStagedConfirm(true),
            onRetryMode: () => switchToSession(sessionId, { register: false, eagerConnect: true }),
          }
        : null,
    sessionId,
    sessionName: currentSessionName,
    onSaveView: handleToolbarSaveView,
    onTeleportToSourceGraph: handleTeleportToSourceGraph,
    sessions,
    currentSessionId: sessionId,
    onNewSession: handleNewSession,
    onConnectSession: handleOpenConnectSession,
    onSelectSession: handleSelectSession,
    onRenameSession: handleRequestRenameSession,
    onDeleteSession: handleRequestDeleteSession,
    onCopySessionLink: handleCopySessionLink,
    onCopySession: handleCopySession,
    onCopyTriggerUrl: handleCopyTriggerUrl,
    onOpenSettings: handleOpenSettings,
    onOpenFirstRunGuide:
      presentation && presentation.first_run_guide !== false ? handleOpenFirstRunGuide : undefined,
    showPoweredByLink: !!presentation && presentation.powered_by_link !== false,
    canvasLocked,
    onToggleLock: handleToggleLock,
    suspendEscape,
    onCreateNodeForType: handleCreateNodeForType,
    onCreateAgent: handleCreateAgent,
    onCreateSubscription: handleCreateSubscription,
    onCreateGroup: handleToolbarCreateGroup,
    onCreateActiveKnowledgeCollection: handleCreateAKC,
    llmAvailable,
    akcShortName,
    onEnterFullscreen: enterFullscreenCanvas,
    hideClassicSurfaces,
  };
  const presentationTitle =
    currentSessionName?.trim() || stats?.federation?.local_graph_name?.trim() || '';

  const appContent = (
    <div
      ref={appRef}
      className={`app${drawerOpen ? ' session-drawer-open' : ''}${isMobile ? ' is-mobile' : ''}${isCoarsePointer ? ' is-touch' : ''}${fullscreenCanvasActive ? ' fullscreen-canvas-mode' : ''}`}
    >
      <div className="app-canvas" id="guide-target-canvas" ref={canvasContainerRef}>
        <GraphCanvas
          nodes={nodes}
          edges={edges}
          highlightedNodeIds={highlightedNodeIds}
          hiddenNodeIds={hiddenNodeIds}
          hiddenEdgeIds={hiddenEdgeIds}
          dimmedNodeIds={dimmedNodeIds}
          dimmedEdgeIds={dimmedEdgeIds}
          edgeIntensity={edgeIntensity}
          nodeMarks={nodeMarks}
          marksLegendStorageKey={sessionId}
          marksLegendLabels={marksLegendLabels}
          marksLegendInsets={marksLegendInsets}
          fitViewInsets={marksLegendInsets}
          pulsedNodeIds={pulsedNodeIds}
          clearGroupsFlag={clearGroupsFlag}
          onExpand={handleExpand}
          onEdit={handleEdit}
          readOnly={fullscreenCanvasActive}
          presentationBounds={framePresentation.frame?.area ?? null}
          onAppearance={openAppearance}
          onDelete={handleDelete}
          onHide={handleHide}
          onDeleteMultiple={handleDeleteMultiple}
          onHideMultiple={handleHideMultiple}
          onHideEdge={handleHideEdge}
          onDeleteEdge={handleDeleteEdge}
          onDimNodes={handleDimNodes}
          onRestoreNodes={handleRestoreNodes}
          onDimEdges={handleDimEdges}
          onRestoreEdges={handleRestoreEdges}
          onEditEdge={handleEditEdge}
          onSetEdgeType={handleSetEdgeType}
          onConnect={handleConnect}
          onCreateGroup={handleCreateGroup}
          onNodePositionChange={handleNodePositionChange}
          onSaveView={handleSaveView}
          captureNodesRef={captureNodesRef}
          cardPlacerRef={cardPlacerRef}
          chromeInsets={marksLegendInsets}
          onDropCreateNode={handleDropCreateNode}
          onImageIngest={handleImageIngest}
          onReferenceOpen={handleReferenceOpen}
          isReferenceTargetAvailable={isReferenceTargetAvailable}
          onShowOnly={handleShowOnly}
          onSelectionChange={handleSelectionChange}
          onNodeDoubleClick={fullscreenCanvasActive ? undefined : handleNodeDoubleClick}
          onViewNodeHistory={handleViewNodeHistory}
          onCopyNodeLink={handleCopyNodeLink}
          focusNodeId={focusNodeId}
          focusSelect={focusSelect}
          onFocusComplete={clearFocusNode}
          createGroupSignal={createGroupSignal}
          annotationToolRequest={annotationToolRequest}
          saveViewSignal={saveViewSignal}
          closeMenusSignal={closeMenusSignal}
          groupsToRestore={pendingGroups}
          onGroupsRestored={() => setPendingGroups(null)}
          annotationsToRestore={pendingAnnotations}
          onAnnotationsRestored={() => setPendingAnnotations(null)}
          onAnnotationChange={handleAnnotationChange}
          onCanvasAnnotationsChange={setCanvasHasAnnotations}
          onUndo={shortcutUndo}
          onRedo={shortcutRedo}
          remotePositions={remotePositions}
          onRemotePositionsApplied={() => setRemotePositions(null)}
          animatedLayout={animatedLayout}
          onAnimatedLayoutApplied={(drained) =>
            setAnimatedLayout((prev) => {
              // Clear only the batches the canvas actually drained: a new op
              // enqueued between the drain and this reset must not be lost.
              if (!prev || !drained || drained.length === 0) return prev || null;
              const done = new Set(drained);
              const rest = prev.filter((b) => !done.has(b));
              return rest.length ? rest : null;
            })
          }
          animatedLayoutResetKey={sessionId}
          canvasBaselineEpoch={canvasBaselineEpoch}
          agentArrangingLabel={t('sessions.agent_arranging')}
          remoteAnnotationOps={remoteAnnotationOps}
          onRemoteAnnotationsApplied={() => setRemoteAnnotationOps(null)}
          remoteSelections={remoteSelections}
          remoteLeases={remoteLeases}
          onBeginEditing={handleBeginEditing}
          onEndEditing={handleEndEditing}
          federationDepth={federationDepth}
          onFederationDepthChange={setFederationDepth}
          maxFederationDepth={maxFederationDepth}
          federationDepthLevels={federationDepthLevels}
          federationDepthLabel={t('federation.depth_label')}
          federationDepthTooltip={t('federation.depth_tooltip')}
          lazyLoadShowingLabel={t('canvas.lazy_showing')}
          lazyLoadMoreLabel={t('canvas.lazy_load_more')}
          lazyLoadHiddenConnectionsLabel={t('canvas.lazy_hidden_connections')}
          offscreenCardsLabel={t('canvas.offscreen_cards')}
          offscreenFitLabel={t('canvas.offscreen_fit')}
          offscreenDismissLabel={t('canvas.offscreen_dismiss')}
          showMinimap={showMinimap}
          compactMode={isMobile ? 'on' : 'off'}
          compactZoomInLabel={t('canvas.zoom_in')}
          compactZoomOutLabel={t('canvas.zoom_out')}
          compactFitViewLabel={t('canvas.fit_view')}
          focusViewLabel={t('canvas.focus_view')}
          exitFocusViewLabel={t('canvas.exit_focus_view')}
          compactControlsLabel={t('canvas.controls_group')}
          nodePreviewEnabled={nodePreviewEnabled}
          schema={schema}
          savedShapes={savedShapes}
          shapeOverrides={
            appearanceDialog &&
            appearancePreview?.dialog === appearanceDialog &&
            appearancePreview.selection
              ? { ...shapeOverrides, [appearanceDialog.node.id]: appearancePreview.selection }
              : shapeOverrides
          }
          typeShapes={typeShapes}
          onContextMenuAction={handleContextMenuAction}
          onSaveSelectionAsTemplate={openTemplateDialog}
          stagedStates={sessionWriteMode === 'staged' ? canvasStagedStates : null}
          stagedStateLabels={stagedStateLabels}
          contextMenuLabels={{
            saveAsTemplate: t('template.save'),
            edit: t('context_menu.edit'),
            appearance: t('node_appearance.title'),
            hide: t('context_menu.hide'),
            expand: t('context_menu.expand'),
            delete: t('context_menu.delete'),
            nodesSelected: t('context_menu.nodes_selected'),
            showOnly: t('context_menu.show_only'),
            selectSameType: t('context_menu.select_same_type'),
            selectRelated: t('context_menu.select_related'),
            viewHistory: t('context_menu.view_history'),
            copyNodeLink: t('context_menu.copy_node_link'),
            related: t('context_menu.related'),
            copyLink: t('context_menu.copy_link'),
            history: t('context_menu.history'),
            select: t('context_menu.select'),
            dim: t('context_menu.dim'),
            deleteFromGraph: t('context_menu.delete_from_graph'),
            organize: t('context_menu.organize'),
            autoTidy: t('context_menu.auto_tidy'),
            organizeCluster: t('context_menu.organize_cluster'),
            organizeHorizontal: t('context_menu.organize_horizontal'),
            organizeVertical: t('context_menu.organize_vertical'),
            organizeTree: t('context_menu.organize_tree'),
            organizeDateHorizontal: t('context_menu.organize_date_horizontal'),
            organizeDateVertical: t('context_menu.organize_date_vertical'),
            organizeDateUnavailable: t('context_menu.organize_date_unavailable'),
            organizeHint: t('context_menu.organize_hint'),
            align: t('context_menu.align'),
            alignLeft: t('context_menu.align_left'),
            alignCenterHorizontal: t('context_menu.align_center_horizontal'),
            alignRight: t('context_menu.align_right'),
            alignTop: t('context_menu.align_top'),
            alignCenterVertical: t('context_menu.align_center_vertical'),
            alignBottom: t('context_menu.align_bottom'),
            distribute: t('context_menu.distribute'),
            distributeHorizontal: t('context_menu.distribute_horizontal'),
            distributeVertical: t('context_menu.distribute_vertical'),
            annotationAttachedSkipped: t('context_menu.annotation_attached_skipped'),
            hideAll: t('context_menu.hide_all'),
            deleteAll: t('context_menu.delete_all'),
            dimNode: t('context_menu.dim_node'),
            restoreNode: t('context_menu.restore_node'),
            dimSelected: t('context_menu.dim_selected'),
            restoreSelected: t('context_menu.restore_selected'),
            dimIncidentEdges: t('context_menu.dim_incident_edges'),
            restoreIncidentEdges: t('context_menu.restore_incident_edges'),
            dimEdge: t('context_menu.dim_edge'),
            restoreEdge: t('context_menu.restore_edge'),
            changeType: t('context_menu.change_type'),
            generalConnection: t('context_menu.general_connection'),
            addNote: t('context_menu.add_note'),
            addLabel: t('context_menu.add_label'),
            addArrow: t('context_menu.add_arrow'),
            annotationColor: t('context_menu.annotation_color'),
            annotationFill: t('context_menu.annotation_fill'),
            annotationBorder: t('context_menu.annotation_border'),
            annotationTransparent: t('context_menu.annotation_transparent'),
            deleteAnnotation: t('context_menu.delete'),
            unlockAnnotation: t('context_menu.annotation_unlock'),
            duplicateAnnotation: t('context_menu.annotation_duplicate'),
            notePlaceholder: t('context_menu.note_placeholder'),
            labelPlaceholder: t('context_menu.label_placeholder'),
            annotationTextSize: t('context_menu.annotation_text_size'),
            annotationTextAlign: t('context_menu.annotation_align'),
            annotationAlignTop: t('context_menu.annotation_align_top'),
            annotationAlignMiddle: t('context_menu.annotation_align_middle'),
            annotationAlignBottom: t('context_menu.annotation_align_bottom'),
            annotationAlignLeft: t('context_menu.annotation_align_left'),
            annotationAlignCenter: t('context_menu.annotation_align_center'),
            annotationAlignRight: t('context_menu.annotation_align_right'),
            annotationFontFamily: t('context_menu.annotation_font'),
            annotationFontDefault: t('context_menu.annotation_font_default'),
            annotationFontFamilySerif: t('context_menu.annotation_font_serif'),
            annotationFontFamilyMonospace: t('context_menu.annotation_font_monospace'),
            annotationFontFamilyCursive: t('context_menu.annotation_font_cursive'),
            arrowStartHead: t('context_menu.arrow_start_head'),
            arrowEndHead: t('context_menu.arrow_end_head'),
            annotationShape: t('context_menu.annotation_shape'),
            annotationIcon: t('context_menu.annotation_icon'),
            annotationRotation: t('context_menu.annotation_rotation'),
            annotationRotateLeft: t('context_menu.annotation_rotate_left'),
            annotationRotateRight: t('context_menu.annotation_rotate_right'),
            annotationRotateReset: t('context_menu.annotation_rotate_reset'),
            undoNotification: t('context_menu.undo_notification'),
            redoNotification: t('context_menu.redo_notification'),
            imageIngestFailed: t('canvas.image_ingest_failed'),
            annotationRemoteLocked: t('context_menu.annotation_remote_locked'),
            annotationLockedSkipped: t('context_menu.annotation_locked_skipped'),
            annotationBroken: t('context_menu.annotation_broken'),
            freehandColor: t('context_menu.freehand_color'),
            freehandWidth: t('context_menu.freehand_width'),
            freehandSmoothing: t('context_menu.freehand_smoothing'),
            freehandOpacity: t('context_menu.freehand_opacity'),
            freehandDrawingHint: t('canvas.freehand_drawing_hint'),
            freehandConcurrentInputBlocked: t('canvas.freehand_concurrent_input_blocked'),
            annotationLayer: t('context_menu.annotation_layer'),
            annotationLayerFront: t('context_menu.annotation_layer_front'),
            annotationLayerBack: t('context_menu.annotation_layer_back'),
            groupLayer: t('context_menu.group_layer'),
            groupLayerFront: t('context_menu.group_layer_front'),
            groupLayerBack: t('context_menu.group_layer_back'),
            groupTextColor: t('context_menu.group_text_color'),
            groupTextColorAuto: t('context_menu.group_text_color_auto'),
            annotationOpacity: t('context_menu.annotation_opacity'),
            editAnnotation: t('context_menu.edit_annotation'),
            ariaKindNote: t('context_menu.aria_kind_note'),
            ariaKindLabel: t('context_menu.aria_kind_label'),
            ariaKindText: t('context_menu.aria_kind_text'),
            ariaKindShape: t('context_menu.aria_kind_shape'),
            ariaKindIcon: t('context_menu.aria_kind_icon'),
            ariaKindVoteDot: t('context_menu.aria_kind_vote_dot'),
            ariaKindHeatmap: t('context_menu.aria_kind_heatmap'),
            heatmapIntensity: t('context_menu.heatmap_intensity'),
            ariaKindImage: t('context_menu.aria_kind_image'),
            ariaKindArrow: t('context_menu.aria_kind_arrow'),
            ariaKindFreehand: t('context_menu.aria_kind_freehand'),
            ariaKindGroup: t('context_menu.aria_kind_group'),
            ariaKindReference: t('context_menu.aria_kind_reference'),
            ariaKindReferenceSession: t('context_menu.aria_kind_reference_session'),
            ariaKindReferenceUrl: t('context_menu.aria_kind_reference_url'),
            ariaKindReferenceResource: t('context_menu.aria_kind_reference_resource'),
            ariaKindReferenceBroken: t('context_menu.aria_kind_reference_broken'),
            referenceUntitled: t('context_menu.reference_untitled'),
            referenceOpen: t('context_menu.reference_open'),
            referenceRename: t('context_menu.reference_rename'),
            referenceLabel: t('context_menu.reference_label'),
            referenceTarget: t('context_menu.reference_target'),
            referenceTargetSession: t('context_menu.reference_target_session'),
            referenceTargetUrl: t('context_menu.reference_target_url'),
            referenceTargetResource: t('context_menu.reference_target_resource'),
            referenceTargetUnknown: t('context_menu.reference_target_unknown'),
            referenceBrokenTarget: t('context_menu.reference_broken_target'),
            referenceUnsafeTarget: t('context_menu.reference_unsafe_target'),
            referencePasteCreated: t('context_menu.reference_paste_created'),
            annotationWidth: t('context_menu.annotation_width'),
            annotationHeight: t('context_menu.annotation_height'),
            annotationSize: t('context_menu.annotation_size'),
            annotationMoreActions: t('context_menu.annotation_more_actions'),
            annotationApplySize: t('context_menu.annotation_apply_size'),
            annotationAttachTo: t('context_menu.annotation_attach_to'),
            annotationDetach: t('context_menu.annotation_detach'),
            annotationAttachToHint: t('context_menu.annotation_attach_to_hint'),
            annotationAttachToCancel: t('context_menu.annotation_attach_to_cancel'),
            annotationMultiSelectMode: t('context_menu.annotation_multi_select_mode'),
            annotationOverlapPickerTitle: t('context_menu.annotation_overlap_picker_title'),
            openInSourceGraph: t('context_menu.open_in_source_graph'),
            openInSourceGraphTooltip: t('federation.teleport_action_tooltip'),
          }}
          onTeleportToSourceGraph={handleTeleportToSourceGraph}
          annotationToolboxLabels={{
            toggleExpand: t('annotation_toolbox.toggle_expand'),
            toggleCollapse: t('annotation_toolbox.toggle_collapse'),
            note: t('annotation_toolbox.note'),
            text: t('annotation_toolbox.text'),
            label: t('annotation_toolbox.label'),
            shapeRectangle: t('annotation_toolbox.shape_rectangle'),
            shapeCircle: t('annotation_toolbox.shape_circle'),
            shapeTriangle: t('annotation_toolbox.shape_triangle'),
            shapeRhombus: t('annotation_toolbox.shape_rhombus'),
            shapeHexagon: t('annotation_toolbox.shape_hexagon'),
            shapeProcessArrow: t('annotation_toolbox.shape_process_arrow'),
            shapePickerOpen: t('annotation_toolbox.shape_picker_open'),
            shapePicker: t('annotation_toolbox.shape_picker'),
            icon: t('annotation_toolbox.icon'),
            iconPickerOpen: t('annotation_toolbox.icon_picker_open'),
            iconPicker: t('annotation_toolbox.icon_picker'),
            voteDot: t('annotation_toolbox.vote_dot'),
            heatmap: t('annotation_toolbox.heatmap'),
            image: t('annotation_toolbox.image'),
            freehand: t('annotation_toolbox.freehand'),
            noteHint: t('annotation_toolbox.note_hint'),
            textHint: t('annotation_toolbox.text_hint'),
            labelHint: t('annotation_toolbox.label_hint'),
            shapeRectangleHint: t('annotation_toolbox.shape_rectangle_hint'),
            shapeCircleHint: t('annotation_toolbox.shape_circle_hint'),
            shapeTriangleHint: t('annotation_toolbox.shape_triangle_hint'),
            shapeRhombusHint: t('annotation_toolbox.shape_rhombus_hint'),
            shapeHexagonHint: t('annotation_toolbox.shape_hexagon_hint'),
            shapeProcessArrowHint: t('annotation_toolbox.shape_process_arrow_hint'),
            iconHint: t('annotation_toolbox.icon_hint'),
            voteDotHint: t('annotation_toolbox.vote_dot_hint'),
            heatmapHint: t('annotation_toolbox.heatmap_hint'),
            imageHint: t('annotation_toolbox.image_hint'),
            freehandHint: t('annotation_toolbox.freehand_hint'),
            select: t('annotation_toolbox.select'),
            eraser: t('annotation_toolbox.eraser'),
            freehandPickerOpen: t('annotation_toolbox.freehand_picker_open'),
            freehandPicker: t('annotation_toolbox.freehand_picker'),
            voteDotPickerOpen: t('annotation_toolbox.vote_dot_picker_open'),
            voteDotPicker: t('annotation_toolbox.vote_dot_picker'),
            selectHint: t('annotation_toolbox.select_hint'),
            eraserHint: t('annotation_toolbox.eraser_hint'),
          }}
          annotationToolboxPortalContainer={
            isMobile
              ? mobileAnnotationContainer
              : width <= 1100 && !hideClassicSurfaces
                ? desktopAnnotationContainer
                : null
          }
          annotationToolboxDesktopPortal={!isMobile && width <= 1100 && !hideClassicSurfaces}
          annotationToolboxPortalOnly={isMobile}
          annotationToolboxBar
          annotationEditSheetPortalContainer={isMobile ? mobileAnnotationEditContainer : null}
          onRequestAnnotationEditSheet={isMobile ? (detailSheetController?.open ?? null) : null}
          onCloseAnnotationEditSheet={isMobile ? (detailSheetController?.close ?? null) : null}
          nodeColorResolver={getNodeColor}
          sessionKey={sessionId}
          onViewportChange={(vp) => {
            latestViewport.current = vp;
            setFrameDrawing((drawing) => (drawing ? { viewport: vp } : drawing));
          }}
          viewportRequest={viewportRequest}
        />
        {framesPanelShown && frameDrawing && (
          <FrameDrawOverlay
            frames={frames}
            viewport={frameDrawing.viewport}
            label={t('frames.draw_hint')}
            onDraw={(area) => {
              addFrame(area, t('frames.default_name', { number: frames.length + 1 }));
              setFrameDrawing(null);
            }}
          />
        )}
        {fullscreenCanvasActive && presentationTitle && (
          <h1 className="presentation-title">{presentationTitle}</h1>
        )}
      </div>

      {isMobile ? (
        <MobileShell
          {...shellProps}
          onClear={() => requestClear('button')}
          onOpenActivity={() => setActivityOpen(true)}
          onAnnotationSheetContainerChange={setMobileAnnotationContainer}
          onAnnotationEditSheetContainerChange={setMobileAnnotationEditContainer}
          onDetailSheetControllerReady={setDetailSheetController}
        />
      ) : (
        <DesktopShell
          annotationContainerRef={setDesktopAnnotationContainer}
          showMarkupTab={width <= 1100 && !fullscreenCanvasActive}
          {...shellProps}
          roster={roster}
          currentClientId={api.getClientId()}
          onClear={() => requestClear('button')}
          onSummonEveryone={summonEveryone}
          onOpenFrames={() => setFramesPanelOpen((open) => !open)}
          drawerOpen={drawerOpen}
          onToggleDrawer={() => setDrawerOpen((prev) => !prev)}
          onCloseDrawer={() => setDrawerOpen(false)}
          onOpenActivity={() => {
            setDrawerOpen(false);
            setActivityOpen(true);
          }}
        />
      )}
      {fullscreenCanvasActive && (
        <FullscreenExitButton onExit={exitFullscreenCanvas} label={t('presentation.exit')}>
          {framePresentation.count > 0 && (
            <PresentationFrameControls presentation={framePresentation} />
          )}
        </FullscreenExitButton>
      )}
      {framesPanelShown && (
        <FramesPanel
          frames={frames}
          drawing={Boolean(frameDrawing)}
          onToggleDrawing={toggleFrameDrawing}
          onRename={renameFrame}
          onMove={moveFrame}
          onDelete={deleteFrame}
          onShow={(frame) => requestViewport({ bounds: frame.area })}
          onClose={closeFramesPanel}
        />
      )}
      <ActivityDrawer
        open={activityOpen}
        onClose={() => setActivityOpen(false)}
        sessionId={sessionId}
        currentClientId={api.getClientId()}
        roster={roster}
        onUndo={handleSessionUndo}
      />
      {expandChoice && (
        <ExpandChooserDialog
          key={expandChoice.id}
          anchorName={nodes.find((n) => n.id === expandChoice.anchorId)?.name || ''}
          total={expandChoice.total}
          limit={expandChoice.limit}
          byType={expandChoice.byType}
          onChoose={closeExpandChoice}
          onCancel={() => closeExpandChoice(null)}
        />
      )}
      {clearConfirm && (
        <ConfirmDialog
          title={clearConfirm.locked ? t('clear_confirm.locked_title') : t('clear_confirm.title')}
          message={
            clearConfirm.locked ? t('clear_confirm.locked_message') : t('clear_confirm.message')
          }
          confirmText={t('clear_confirm.confirm')}
          cancelText={t('clear_confirm.keep')}
          confirmStyle="danger"
          icon={clearConfirm.locked ? 'lock' : 'clear'}
          onConfirm={() => {
            clearBoard();
            setClearConfirm(null);
          }}
          onCancel={() => setClearConfirm(null)}
        />
      )}
      {maxFederationDepth > 1 && (
        <div className="app-a11y-depth-live" aria-live="polite" aria-atomic="true">
          {t('federation.depth_indicator', { current: federationDepth, max: maxFederationDepth })}
        </div>
      )}
      {templateDialog && (
        <SaveTemplateDialog
          key={templateDialog.id}
          {...templateDialog}
          schema={schema}
          prepare={async () => {
            const epoch = useGraphStore.getState().sessionEpoch;
            const annotationPending = annotationSchedulerRef.current.clearPending();
            const canvasPending = autoSaveTimerRef.current != null;
            if (canvasPending) clearTimeout(autoSaveTimerRef.current);
            autoSaveTimerRef.current = null;
            return prepareTemplateCapture({
              annotationPending,
              canvasPending,
              isCurrent: () =>
                sessionIdRef.current === templateDialog.sessionId &&
                useGraphStore.getState().sessionEpoch === epoch,
              scheduleAnnotation: () => annotationSchedulerRef.current.schedule('text'),
              scheduleCanvas: scheduleAutoSave,
              prepare: async () => {
                await flushBeforeCapture(() => buildCaptureContents(getCaptureState()));
                await new Promise((resolve) => requestSessionSnapshot(resolve));
                if (
                  sessionIdRef.current !== templateDialog.sessionId ||
                  useGraphStore.getState().sessionEpoch !== epoch
                )
                  throw new Error();
                const sync = syncForSession(syncRef.current, templateDialog.sessionId);
                if (!sync) return null;
                if (
                  sync.sessionId !== templateDialog.sessionId ||
                  sessionIdRef.current !== templateDialog.sessionId
                )
                  throw new Error();
                await sync.flushPending();
                const source = await api.getSession(templateDialog.sessionId, { resolve: true });
                if (sessionIdRef.current !== templateDialog.sessionId || syncRef.current !== sync)
                  throw new Error();
                return source;
              },
            });
          }}
          onClose={() => setTemplateDialog(null)}
          onSaved={(counts) => {
            setTemplateDialog((current) => (current === templateDialog ? null : current));
            showNotification('success', t('template.saved', counts));
          }}
        />
      )}

      {notification && (
        <div
          className={`app-notification app-notification-${notification.type}`}
          role={notification.type === 'error' ? 'alert' : 'status'}
          aria-live={notification.type === 'error' ? 'assertive' : 'polite'}
        >
          <span>
            {notification.message}{' '}
            {notification.url && <a href={notification.url}>{t('save_view.open_link')}</a>}
          </span>
          <button
            onClick={() => setNotification(null)}
            aria-label={t('common.close')}
            title={t('common.close')}
          >
            ×
          </button>
        </div>
      )}
      {newSessionDialogOpen && (
        <NewSessionDialog
          onChoose={startNewSession}
          onCancel={() => setNewSessionDialogOpen(false)}
        />
      )}
      {switchToStagedConfirm && (
        <ConfirmDialog
          title={t('staged.switch_title')}
          message={t('staged.switch_message')}
          confirmText={t('staged.switch_confirm')}
          cancelText={t('common.cancel')}
          onConfirm={confirmSwitchToStaged}
          onCancel={() => setSwitchToStagedConfirm(false)}
        />
      )}
      {stagedReviewOpen && sessionWriteMode === 'staged' && (
        <StagedReviewDialog
          sessionId={sessionId}
          items={stagedItems}
          diffError={stagedDiffError}
          onRefresh={refreshStagedDiff}
          onMerged={handleStagedLayerChanged}
          onDiscarded={handleStagedLayerChanged}
          onClose={closeStagedReview}
          graphEntity={stagedGraphEntity}
          typeLabel={stagedTypeLabel}
        />
      )}
      {stagedOpenNotice.visible && !stagedReviewOpen && (
        <StagedPendingNotice
          count={stagedPendingCount}
          onReview={() => {
            dismissStagedOpenNotice();
            setStagedReviewOpen(true);
          }}
          onDismiss={dismissStagedOpenNotice}
        />
      )}
      <SummonNotice
        notice={summonNotice}
        onReturn={returnFromSummon}
        onDismiss={dismissSummonNotice}
      />
      {isOffline && (
        <div className="app-offline-banner" role="status">
          {t('offline.read_only')}
        </div>
      )}

      {appearanceDialog && (
        <NodeAppearanceDialog
          key={appearanceDialog.instance}
          node={appearanceDialog.node}
          schema={schema}
          color={getNodeColor(appearanceDialog.node.nodeType || appearanceDialog.node.type)}
          shapeOverrides={shapeOverrides}
          typeShapes={typeShapes}
          nodes={nodes}
          savedShapes={savedShapes}
          savedShapesRevision={savedShapesRevision}
          library={shapeLibrary}
          error={appearanceError?.dialog === appearanceDialog ? appearanceError.code : null}
          onDraftChange={() => {
            const pending = appearancePendingRef.current;
            if (pending?.dialog === appearanceDialog) pending.edited = true;
          }}
          onPreview={(selection) =>
            setAppearancePreview((current) => {
              if (
                current?.dialog === appearanceDialog &&
                JSON.stringify(current.selection) === JSON.stringify(selection)
              )
                return current;
              return { dialog: appearanceDialog, selection };
            })
          }
          onApply={applyAppearance}
          onClose={() => setAppearanceDialog(null)}
        />
      )}
      <AppDialogs
        dialogs={dialogs}
        t={t}
        nodes={nodes}
        stats={stats}
        editingNode={editingNode}
        closeEditingNode={closeEditingNode}
        detailNode={detailNode}
        closeDetailNode={closeDetailNode}
        onCopyNodeLink={handleCopyNodeLink}
        akcShortName={akcShortName}
        akcConfig={akcConfig}
        akcIntroShown={akcIntroShown}
        onAkcIntroShown={() => setAkcIntroShown(true)}
        onNodeCreated={handleNodeCreated}
        onNodeUpdate={handleNodeUpdate}
        onEdit={handleEdit}
        onEdgeUpdate={handleEdgeUpdate}
        onDeleteEdge={handleDeleteEdge}
        onConfirmDelete={handleConfirmDelete}
        onConfirmSaveView={handleConfirmSaveView}
        onExportGraph={handleExportGraph}
        llmAvailable={llmAvailable}
        onSuggestFixes={llmAvailable ? handleSuggestFixes : undefined}
        onConnectSession={handleConnectSession}
        onRenameSession={handleRenameSession}
        onConfirmDeleteSession={handleConfirmDeleteSession}
        onSaveSubscription={handleSaveSubscription}
        onSaveSkill={handleSaveSkill}
        onSaveAgent={handleSaveAgent}
        onSaveAKC={handleSaveAKC}
      />

      {canWrite !== null &&
        llmAvailable !== null &&
        !fullscreenCanvasActive &&
        !drawerOpen &&
        !interactiveGuideActive &&
        !continuePanel.visible &&
        !firstRunGuide.visible && (
          <EmptyCanvas
            canvasEmpty={nodes.length === 0 && !canvasHasAnnotations}
            canWrite={canWrite}
            llmAvailable={llmAvailable}
            commandBoxOnly={hideClassicSurfaces}
            onCreateNode={handleCreateNodeForType}
            onTeleport={handleTeleportToSourceGraph}
            onSessions={() => setDrawerOpen(true)}
            onSelectSession={handleSelectSession}
            onInsertTemplate={(template) =>
              commandRegistry.get('template:insert').execute({}, template)
            }
          />
        )}
      <GuideOverlay />
      {continuePanel.visible && !firstRunGuide.visible && (
        <ContinueSessionPanel
          sessions={continuePanel.sessions}
          onOpenSession={handleSelectSession}
          onStartNew={dismissContinuePanel}
        />
      )}
      {firstRunGuide.visible && (
        <FirstRunGuide
          onDismiss={firstRunGuide.dismiss}
          onEngage={firstRunGuide.engage}
          assistantAvailable={llmAvailable}
          focusOnOpen={firstRunGuide.reopened}
        />
      )}
      <AppInstallPrompt />
    </div>
  );

  return (
    <CommandRegistryContext.Provider value={commandRegistry}>
      {appContent}
    </CommandRegistryContext.Provider>
  );
}

function AppRoot() {
  if (_collectShortName) {
    return <CollectKioskView shortName={_collectShortName} />;
  }
  return <App />;
}

export default AppRoot;
