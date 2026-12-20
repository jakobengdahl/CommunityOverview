import { useCallback, useState } from 'react';

const NONE = { id: null, direct: false };

/**
 * Whether to say "This session has N staged changes waiting to be merged"
 * (docs/SESSION_OVERLAY_CONTRACT.md §10.1). Only for a session the user
 * opened - the linked one the app started in, or one named to `noteOpened`
 * (recents, connect-by-id, a reference tile) - and only from its first diff
 * read: changes staged later, while the user is in it, show on the staged chip
 * instead. A session opened direct settles at once, so staging it later never
 * counts as opening it. The notice ends with the visit or once nothing is
 * pending (reviewed, merged), so it never returns for later changes.
 * @param {{sessionId: string, linkedSessionId: string|null, writeMode: string,
 *   pendingCount: number, diffRead: boolean}} args
 */
export function useStagedOpenNotice({
  sessionId,
  linkedSessionId,
  writeMode,
  pendingCount,
  diffRead,
}) {
  // `direct`: whether a direct mode is the session's own. A switch adopts the
  // target's mode before it becomes active; the linked session reads direct
  // until the bootstrap marks it unknown, so only a mode after that counts.
  const [opened, setOpened] = useState({ id: linkedSessionId, direct: false });
  const [noticeSession, setNoticeSession] = useState(null);

  // Settled during render, React's pattern for state that follows props.
  let current = opened;
  if (current.id === sessionId && !current.direct && writeMode === 'unknown') {
    current = { id: sessionId, direct: true };
    setOpened(current);
  }
  let notice = noticeSession;
  if (current.id === sessionId && (diffRead || (current.direct && writeMode === 'direct'))) {
    setOpened(NONE);
    if (diffRead && writeMode === 'staged' && pendingCount > 0) {
      notice = sessionId;
      setNoticeSession(notice);
    }
  }
  if (notice !== null && (notice !== sessionId || (diffRead && pendingCount === 0))) {
    notice = null;
    setNoticeSession(null);
  }

  const noteOpened = useCallback((id) => setOpened({ id, direct: true }), []);
  const dismiss = useCallback(() => setNoticeSession(null), []);

  return { visible: notice === sessionId && pendingCount > 0, noteOpened, dismiss };
}
