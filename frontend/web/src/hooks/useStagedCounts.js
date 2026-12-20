import { useEffect, useState } from 'react';
import * as api from '../services/api';

// The server's cap on one request (STAGED_COUNTS_MAX_SESSIONS in rest_api.py).
export const STAGED_COUNTS_MAX_SESSIONS = 20;

const EMPTY = {};

/**
 * Pending staged-change counts for sessions this browser already knows (its
 * recents), read while `enabled` (docs/SESSION_OVERLAY_CONTRACT.md §10.1).
 * Only the first STAGED_COUNTS_MAX_SESSIONS ids are asked about; the server
 * never lists other sessions. Read again each time `enabled` turns on, so an
 * opened menu shows what waits now. A failed read shows no badges.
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
    api.getStagedCounts(key.split(',')).then(
      (result) => {
        if (cancelled) return;
        const next = result?.counts;
        setCounts(next && typeof next === 'object' ? next : EMPTY);
      },
      () => {
        if (!cancelled) setCounts(EMPTY);
      }
    );
    return () => {
      cancelled = true;
    };
  }, [enabled, key]);

  return key ? counts : EMPTY;
}
