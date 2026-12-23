/**
 * Session frames: a named, ordered model-space area of the canvas, saved with
 * the session (`state.frames`) and stepped through in presentation mode.
 * Not an annotation: the retired "frame" annotation was only a drawn border.
 *
 * Ops are last-write-wins per frame id on the server:
 *   frame_upserted { frame: {id, name, order, area: {x, y, width, height}} }
 *   frame_deleted  { frame_id }
 */

export const FRAME_OPS = new Set(['frame_upserted', 'frame_deleted']);

// A drag smaller than this on screen is a click, not a frame.
export const MIN_FRAME_SCREEN_PX = 24;

export function isFrameOp(op) {
  return FRAME_OPS.has(op?.op);
}

function isFiniteNumber(value) {
  return typeof value === 'number' && Number.isFinite(value);
}

function isValidFrame(frame) {
  const area = frame?.area;
  return (
    typeof frame?.id === 'string' &&
    frame.id !== '' &&
    typeof frame.name === 'string' &&
    isFiniteNumber(frame.order) &&
    ['x', 'y', 'width', 'height'].every((k) => isFiniteNumber(area?.[k])) &&
    area.width > 0 &&
    area.height > 0
  );
}

/** The valid frames in presentation order (order, then id for ties). */
export function sortFrames(frames) {
  return (Array.isArray(frames) ? frames : [])
    .filter(isValidFrame)
    .sort((a, b) => a.order - b.order || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
}

export function applyFrameOp(frames, op) {
  if (op?.op === 'frame_upserted' && isValidFrame(op.frame)) {
    return sortFrames([...frames.filter((f) => f.id !== op.frame.id), op.frame]);
  }
  if (op?.op === 'frame_deleted' && typeof op.frame_id === 'string') {
    return frames.filter((f) => f.id !== op.frame_id);
  }
  return frames;
}

export function newFrame(frames, area, name, id = crypto.randomUUID()) {
  const last = frames.reduce((max, f) => Math.max(max, f.order), -1);
  return { id, name, order: last + 1, area };
}

/**
 * Upserts that move a frame one step (`delta` -1 or 1) by swapping its order
 * with its neighbour's; empty at either end.
 */
export function reorderFrameOps(frames, frameId, delta) {
  const index = frames.findIndex((f) => f.id === frameId);
  const other = frames[index + delta];
  if (index < 0 || !other) return [];
  const frame = frames[index];
  // Equal orders (two clients adding at once) would swap to the same place.
  const [a, b] =
    frame.order === other.order
      ? delta > 0
        ? [other.order + 1, other.order]
        : [other.order - 1, other.order]
      : [other.order, frame.order];
  return [
    { op: 'frame_upserted', frame: { ...frame, order: a } },
    { op: 'frame_upserted', frame: { ...other, order: b } },
  ];
}

/**
 * The model-space area under a screen rectangle (pane-relative pixels) for a
 * ReactFlow camera `{x, y, zoom}`; null when either is unusable.
 */
export function screenRectToModel(rect, viewport) {
  if (!rect || !viewport || !(viewport.zoom > 0)) return null;
  const { x, y, zoom } = viewport;
  return {
    x: (rect.x - x) / zoom,
    y: (rect.y - y) / zoom,
    width: rect.width / zoom,
    height: rect.height / zoom,
  };
}

/** The pane-relative screen rectangle of a model-space area. */
export function modelAreaToScreen(area, viewport) {
  const { x, y, zoom } = viewport;
  return {
    x: area.x * zoom + x,
    y: area.y * zoom + y,
    width: area.width * zoom,
    height: area.height * zoom,
  };
}
