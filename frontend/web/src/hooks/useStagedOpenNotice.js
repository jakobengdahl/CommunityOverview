import { useCallback, useState } from 'react';

/**
 * Whether to say "This session has N staged changes waiting to be merged"
 * (docs/SESSION_OVERLAY_CONTRACT.md §10.1). Only for a session the user
 * opened - the linked one the app started in, or one named to `noteOpened`
 * (recents, connect-by-id) - and only from its first diff read: changes staged
 * later, while the user is in it, show on the staged chip instead.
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
  const [opened, setOpened] = useState(linkedSessionId);
  const [noticeSession, setNoticeSession] = useState(null);

  // Settled during render, React's pattern for state that follows props.
  if (opened === sessionId && diffRead) {
    setOpened(null);
    if (writeMode === 'staged' && pendingCount > 0) setNoticeSession(sessionId);
  }

  const noteOpened = useCallback((id) => setOpened(id), []);
  const dismiss = useCallback(() => setNoticeSession(null), []);

  return { visible: noticeSession === sessionId && pendingCount > 0, noteOpened, dismiss };
}
