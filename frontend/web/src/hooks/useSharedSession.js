import { useCallback } from 'react';
import useGraphStore from '../store/graphStore';
import * as api from '../services/api';
import {
  annotationsToGroups,
  groupsToAnnotations,
  annotationsToOverlays,
  overlaysToAnnotations,
} from '../utils/sessionAnnotations';

// Convert a server session state into the exact baseline shape the local
// snapshot round-trip produces, so the sync client's diff sees no change for
// content it just applied (echo-safety). node_refs come from the *resolved*
// node ids actually on the canvas — refs that no longer resolve in the graph
// must not look like local removals on the next snapshot.
export function serverStateToMirror(state, resolvedNodeIds) {
  const s = state || {};
  const { groups, parentIds } = annotationsToGroups(s.annotations);
  const overlays = annotationsToOverlays(s.annotations);
  const intensity = Number(s.edge_intensity);
  return {
    node_refs: resolvedNodeIds || s.node_refs || [],
    positions: s.positions || {},
    shape_overrides: s.shape_overrides || {},
    type_shapes: s.type_shapes || {},
    shape_revisions: s.shape_revisions || {},
    hidden_node_ids: s.hidden_node_ids || [],
    hidden_edge_ids: s.hidden_edge_ids || [],
    dimmed_node_ids: s.dimmed_node_ids || [],
    dimmed_edge_ids: s.dimmed_edge_ids || [],
    edge_intensity: Number.isFinite(intensity) ? Math.max(0, Math.min(1, intensity)) : 1.0,
    annotations: [...groupsToAnnotations(groups, parentIds), ...overlaysToAnnotations(overlays)],
  };
}

// Normalize a resolved node/edge list before it reaches a mutating call:
// nullish → [], a proper array → as-is, and a *truthy non-array* (a malformed
// server payload) → throw. serverStateToMirror already fails on malformed
// annotations before applyServerSession runs, but it never inspects
// resolved.edges/nodes; without this guard a bad edge list would only blow up
// inside addNodesToVisualization — after clearVisualization() — leaving the
// canvas half-cleared while the switch is reported as failed. Throwing here
// keeps the failure atomic (canvas untouched), mirroring the annotations path.
function assertArrayField(value, field) {
  if (value == null) return [];
  if (!Array.isArray(value)) {
    throw new Error(`Malformed session payload: resolved.${field} is not an array`);
  }
  return value;
}

// Shared-session lifecycle: load a server-backed session's canvas content and
// seed the realtime sync baseline. Extracted from App.jsx (STRUCTURE_REVIEW B1
// slice 1) as a behaviour-preserving hook. Dependencies (store actions, the
// sync-client accessors) are injected so the logic stays testable in isolation.
export function useSharedSession({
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
  // Reset session-scoped UI state (assistant history, experts, node overlays,
  // selection) once a *different* session's content is loaded. Injected so the
  // hook stays UI-agnostic; optional so callers that don't need it can omit it.
  // Deliberately NOT invoked from applyServerSession — that path is reused by
  // same-session resync, which must keep the current session's assistant state.
  resetSessionScopedState,
  // Told the session payload the server answered, before its content is
  // applied, so the session's write mode (and with it the staged-session
  // header, docs/SESSION_OVERLAY_CONTRACT.md §16.1) is known before anything
  // is done in it; told null when the server holds no such session (it then
  // exists only in this browser, so it is direct, §5.1). Optional.
  onSessionPayload,
  // Told a loaded session's id and its saved frames. Optional.
  adoptFrames,
}) {
  // Load a session's canvas content from the server (resolved node refs +
  // layout + group annotations) onto the store.
  const applyServerSession = useCallback(
    (payload) => {
      const state = payload?.state || {};
      const resolved = payload?.resolved || {};
      // Validate the resolved shape before the first mutating call so a malformed
      // payload fails atomically (see assertArrayField).
      const loadedNodes = assertArrayField(resolved.nodes, 'nodes');
      const resolvedEdges = assertArrayField(resolved.edges, 'edges');
      clearVisualization();
      useGraphStore.setState({
        shapeOverrides: state.shape_overrides || {},
        typeShapes: state.type_shapes || {},
        shapeRevisions: state.shape_revisions || {},
      });
      if (loadedNodes.length) {
        const positioned = loadedNodes.map((n) =>
          state.positions?.[n.id] ? { ...n, _savedPosition: state.positions[n.id] } : n
        );
        addNodesToVisualization(positioned, resolvedEdges);
      }
      if (state.hidden_node_ids?.length) setHiddenNodeIds(state.hidden_node_ids);
      if (state.hidden_edge_ids?.length) setHiddenEdgeIds(state.hidden_edge_ids);
      if (state.dimmed_node_ids?.length) setDimmedNodeIds(state.dimmed_node_ids);
      if (state.dimmed_edge_ids?.length) setDimmedEdgeIds(state.dimmed_edge_ids);
      // A session stored without an intensity keeps full strength, the look it
      // was saved with; the cleared canvas's default is for new sessions.
      setEdgeIntensity(typeof state.edge_intensity === 'number' ? state.edge_intensity : 1.0);
      const { groups, parentIds } = annotationsToGroups(state.annotations);
      if (groups.length) setPendingGroups({ groups, parentIds });
      const overlays = annotationsToOverlays(state.annotations);
      if (overlays.length) setPendingAnnotations(overlays);
      if (payload?.id) adoptFrames?.(payload.id, state.frames);
    },
    [
      clearVisualization,
      addNodesToVisualization,
      setHiddenNodeIds,
      setHiddenEdgeIds,
      setDimmedNodeIds,
      setDimmedEdgeIds,
      setEdgeIntensity,
      setPendingGroups,
      setPendingAnnotations,
      adoptFrames,
    ]
  );

  const loadSessionFromServer = useCallback(
    async (
      targetId,
      { eagerConnect = false, onMissing = null, onStaleMissing = null, isStale = () => false } = {}
    ) => {
      try {
        const payload = await api.getSession(targetId, { resolve: true });
        // Adopt the mode even from a stale reply: it is a fact about targetId,
        // and adoption never downgrades a session known staged.
        onSessionPayload?.(targetId, payload);
        // Resolves to whether the session holds content (cards or annotations),
        // which decides if it is listed among the recent sessions.
        const hasContent = Boolean(
          payload?.state?.node_refs?.length ||
          payload?.resolved?.nodes?.length ||
          payload?.state?.annotations?.length
        );
        if (isStale()) return hasContent;
        // Compute the sync baseline before touching the canvas: it runs the same
        // annotation-transform logic applyServerSession does internally, and
        // applyServerSession itself validates the resolved shape before its first
        // mutating call, so if malformed server data would throw, it throws here —
        // before clearVisualization() — leaving the current canvas untouched and
        // this as a clean "switch failed" rather than a half-applied one.
        const resolvedIds = (payload?.resolved?.nodes || []).map((n) => n.id);
        const baselineMirror = serverStateToMirror(payload?.state, resolvedIds);
        applyServerSession(payload);
        // The target session's canvas is now loaded — drop any UI state carried
        // over from the previous session before wiring up its realtime stream.
        resetSessionScopedState?.(targetId);
        // Connect the realtime stream for this existing session and seed the sync
        // baseline from its state so later edits diff against what the server holds.
        // Best-effort from here on: the canvas above already loaded correctly, so a
        // sync-connect failure must not be reported as a failed switch.
        try {
          ensureSyncConnected(targetId)?.setBaseline(baselineMirror, { seq: payload?.seq });
        } catch (syncError) {
          console.error('Error connecting sync client:', syncError);
        }
        return hasContent;
      } catch (error) {
        if (error?.status === 404) onSessionPayload?.(targetId, null);
        if (isStale()) {
          // Settled direct all the same; the caller decides what that needs.
          if (error?.status === 404) onStaleMissing?.(targetId);
          return false;
        }
        // Session does not exist server-side yet — new / not-yet-saved share URL.
        if (error?.status === 404) {
          clearVisualization();
          // Switching into a brand-new / empty session is still a session switch:
          // reset the carried-over UI state just as the loaded-content path does.
          resetSessionScopedState?.(targetId);
          if (eagerConnect) {
            // Seq 0: the stream creates the session, so any later seq is
            // another client's write this empty load never saw.
            ensureSyncConnected(targetId)?.setBaseline({}, { seq: 0 });
          } else if (syncRef.current && syncRef.current.sessionId === targetId) {
            syncRef.current.setBaseline({});
          }
          // A 404 is ambiguous: a brand-new session materialises on first save,
          // but a *deep link* to a session that was deleted or never existed
          // should not silently present an empty canvas as if it were valid
          // (contract §5.3). The caller opts in to that notice via onMissing;
          // the empty-session fallback above still runs so nothing breaks.
          onMissing?.(targetId);
          return false;
        } else {
          console.error('Error loading session:', error);
          throw error;
        }
      }
    },
    [
      applyServerSession,
      clearVisualization,
      ensureSyncConnected,
      syncRef,
      resetSessionScopedState,
      onSessionPayload,
    ]
  );

  return { applyServerSession, loadSessionFromServer };
}
