import { useEffect, useState } from 'react';
import * as api from '../services/api';

// The server's cap on one request (STAGED_COUNTS_MAX_SESSIONS in rest_api.py).
export const STAGED_COUNTS_MAX_SESSIONS = 20;
// Each id asked costs one token of the per-source lookup bucket that opening a
// session (GET /api/sessions/{id}, the stream handshake) draws on too: at most
// one read per interval keeps badges from ever starving a session open.
export const STAGED_COUNTS_MIN_INTERVAL_MS = 30_000;

const EMPTY = {};

// The last read, shared by every caller (session menu, continue card).
let lastRead = null;

/** Forget the last read (tests). */
export function resetStagedCountsCache() {
  lastRead = null;
}

function readCounts(ids) {
  const now = Date.now();
  if (lastRead && now - lastRead.at < STAGED_COUNTS_MIN_INTERVAL_MS) return lastRead.promise;
  const promise = api.getStagedCounts(ids).then(
    (result) => {
      const next = result?.counts;
      return next && typeof next === 'object' ? next : EMPTY;
    },
    () => EMPTY
  );
  lastRead = { at: now, promise };
  return promise;
}

/**
 * Pending staged-change counts for sessions this browser already knows (its
 * recents), read while `enabled` (docs/SESSION_OVERLAY_CONTRACT.md §10.1).
 * Only the first STAGED_COUNTS_MAX_SESSIONS ids are asked about; the server
 * never lists other sessions. Read again each time `enabled` turns on, at most
 * once per STAGED_COUNTS_MIN_INTERVAL_MS (sooner reuses the last answer). A
 * failed read shows no badges.
 * @param {string[]} sessionIds - newest first
 * @param {boolean} enabled
 * @returns {Object<string, number>} id → count, for sessions holding changes
 */
export function useStagedCounts(sessionIds, enabled) {
  const [counts, setCounts] = useState(EMPTY);
  const key = sessionIds.slice(0, STAGED_COUNTS_MAX_SESSIONS).join(',');

  useEffect(() => {
    if (!enabled || !key) return undefined;
    let cancelled = false;
    readCounts(key.split(',')).then((next) => {
      if (!cancelled) setCounts(next);
    });
    return () => {
      cancelled = true;
    };
  }, [enabled, key]);

  return key ? counts : EMPTY;
}
