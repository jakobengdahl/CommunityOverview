/**
 * Open the card named by a `?node=` URL parameter once the `?session=` load
 * (if any) has settled, so the card lands in the linked session's content.
 * A card the reader may not see reads as one that does not exist: any failed
 * or empty lookup calls `onNotFound` alike. Nothing happens in a session the
 * user has left meanwhile.
 *
 * @param {Object} params
 * @param {string} params.nodeId  Card id from the URL.
 * @param {Promise<unknown>|null} params.sessionBootstrap  The `?session=` load, if any.
 * @param {Function} params.isCurrent  False once the user has left the session.
 * @param {Function} params.getNodeDetails  API call: fetch one node.
 * @param {Function} params.showNode  Puts the fetched node on the canvas.
 * @param {Function} params.onNotFound  Tells the user the card is not there.
 * @returns {Promise<Object|null>} The node shown, if any.
 */
export async function openUrlFocusNode({
  nodeId,
  sessionBootstrap,
  isCurrent,
  getNodeDetails,
  showNode,
  onNotFound,
}) {
  await Promise.resolve(sessionBootstrap).catch(() => {});
  if (!isCurrent()) return null;
  let node = null;
  try {
    const result = await getNodeDetails(nodeId);
    if (result?.success) node = result.node || null;
  } catch {
    // A 404 and a 403 are the same answer to the reader.
  }
  if (!isCurrent()) return null;
  if (!node) {
    onNotFound();
    return null;
  }
  await showNode(node);
  return node;
}
