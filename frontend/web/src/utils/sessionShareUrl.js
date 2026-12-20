/**
 * Link to a session at the address this app was opened at, for when the
 * server has no public base URL configured and so returns no `session_url`.
 * Keeps the app's base path so a sub-path deployment still resolves.
 */
export function sessionShareUrl(id, location = window.location) {
  const url = new URL(location.pathname, location.origin);
  url.searchParams.set('session', id);
  return url.toString();
}

/** A session link that also opens one card: the `?node=` an app load reads. */
export function nodeShareUrl(sessionLink, nodeId) {
  const url = new URL(sessionLink);
  url.searchParams.set('node', nodeId);
  return url.toString();
}
