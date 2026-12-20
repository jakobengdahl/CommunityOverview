import { useEffect, useState } from 'react';
import * as api from '../services/api';

// The server's cap on one request (STAGED_COUNTS_MAX_SESSIONS in rest_api.py).
export const STAGED_COUNTS_MAX_SESSIONS = 20;
// Each id asked costs one token of the per-source lookup bucket that opening a
// session (GET /api/sessions/{id}, the stream handshake) draws on too. The
// server refuses a batch that would leave too few tokens for opening one;
// asking about each id at most once per interval keeps that refusal rare.
export const STAGED_COUNTS_MIN_INTERVAL_MS = 30_000;

const EMPTY = {};

// Per-id answers, shared by every caller (session menu, continue card): id →
// { at, promise of its count }. Callers ask about different recents, so each
// read asks only for the ids without a fresh answer.
let known = new Map();

/** Forget earlier reads (tests). */
export function resetStagedCountsCache() {
  known = new Map();
}

function readCounts(ids) {
  const now = Date.now();
  const missing = ids.filter((id) => {
    const entry = known.get(id);
    return !entry || now - entry.at >= STAGED_COUNTS_MIN_INTERVAL_MS;
  });
  if (missing.length) {
    const read = api.getStagedCounts(missing).then(
      (result) => {
        const next = result?.counts;
        return next && typeof next === 'object' ? next : EMPTY;
      },
      () => EMPTY
    );
    for (const id of missing) {
      known.set(id, { at: now, promise: read.then((next) => next[id]) });
    }
  }
  return Promise.all(ids.map((id) => known.get(id).promise)).then((values) => {
    const counts = {};
    ids.forEach((id, n) => {
      if (values[n] > 0) counts[id] = values[n];
    });
    return counts;
  });
}

/**
 * Pending staged-change counts for sessions this browser already knows (its
 * recents), read while `enabled` (docs/SESSION_OVERLAY_CONTRACT.md §10.1).
 * Only the first STAGED_COUNTS_MAX_SESSIONS ids are asked about; the server
 * never lists other sessions. Read again each time `enabled` turns on, asking
 * about each id at most once per STAGED_COUNTS_MIN_INTERVAL_MS (sooner reuses
 * that id's last answer, from any caller). A failed read shows no badges.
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
