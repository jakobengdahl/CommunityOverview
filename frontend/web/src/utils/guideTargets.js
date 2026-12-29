// Where a guide step points, and which steps a visitor without an assistant
// sees. Shared by the first-run guide and configured presentation.guides.

export const GUIDE_BOX_WIDTH = 380;
const MARGIN = 16;
const MIN_HEIGHT = 180;

const CENTRE = {
  style: { top: '50%', left: '50%', transform: 'translate(-50%, -50%)' },
  arrow: 'none',
};

const CHAT_ACTIONS = new Set(['fill_chat_input', 'minimize_chat', 'maximize_chat', 'toggle_chat']);

/** A step pointing at, or driving, the assistant panel means nothing without one. */
export function stepNeedsAssistant(step) {
  const action = step?.action || step?.type;
  return step?.target === 'chat' || CHAT_ACTIONS.has(action);
}

export function stepsForAssistant(steps, assistantAvailable) {
  const list = steps || [];
  return assistantAvailable ? list : list.filter((step) => !stepNeedsAssistant(step));
}

/**
 * The canvas node a `node:<id>` or `type:<NodeType>` target names, or null for
 * a fixed area. `type:*` is the first node of any type. Only nodes on the
 * canvas count; one that is not there leaves the step in the centre.
 */
export function guideTargetNodeId(target, nodes) {
  if (typeof target !== 'string') return null;
  if (target.startsWith('node:')) {
    const id = target.slice('node:'.length);
    return id && nodes.some((n) => n.id === id) ? id : null;
  }
  if (target.startsWith('type:')) {
    const type = target.slice('type:'.length);
    if (!type) return null;
    const node = nodes.find((n) => type === '*' || n.type === type);
    return node ? node.id : null;
  }
  return null;
}

export function isNodeTarget(target) {
  return typeof target === 'string' && (target.startsWith('node:') || target.startsWith('type:'));
}

function nodeElement(id) {
  const escaped = window.CSS?.escape ? window.CSS.escape(id) : id;
  return document.querySelector(`.react-flow__node[data-id="${escaped}"]`);
}

/** The element a step points at, or null for the centre. */
export function guideTargetElement(target, nodes) {
  if (!target || target === 'center') return null;
  if (isNodeTarget(target)) {
    const id = guideTargetNodeId(target, nodes);
    return id ? nodeElement(id) : null;
  }
  return document.getElementById('guide-target-' + target);
}

export function rectInViewport(rect) {
  return (
    rect.width > 0 &&
    rect.right > 0 &&
    rect.bottom > 0 &&
    rect.left < window.innerWidth &&
    rect.top < window.innerHeight
  );
}

/** Box position beside the target: left, right, below, above, else centred. */
export function guideBoxPlacement(targetEl) {
  if (!targetEl) return CENTRE;
  const rect = targetEl.getBoundingClientRect();
  if (!rectInViewport(rect)) return CENTRE;
  const winW = window.innerWidth;
  const winH = window.innerHeight;

  const clampTop = (top) => Math.max(MARGIN, Math.min(top, winH - MIN_HEIGHT - MARGIN));
  const clampLeft = (left) => Math.max(MARGIN, Math.min(left, winW - GUIDE_BOX_WIDTH - MARGIN));

  if (rect.left > GUIDE_BOX_WIDTH + MARGIN) {
    return {
      style: { top: clampTop(rect.top), left: rect.left - GUIDE_BOX_WIDTH - MARGIN },
      arrow: 'right',
    };
  }
  if (winW - rect.right > GUIDE_BOX_WIDTH + MARGIN) {
    return { style: { top: clampTop(rect.top), left: rect.right + MARGIN }, arrow: 'left' };
  }
  const left = clampLeft(rect.left + rect.width / 2 - GUIDE_BOX_WIDTH / 2);
  if (winH - rect.bottom > MIN_HEIGHT + MARGIN) {
    return { style: { top: rect.bottom + MARGIN, left }, arrow: 'top' };
  }
  if (rect.top > MIN_HEIGHT + MARGIN) {
    return {
      style: { top: rect.top - MARGIN - 10, left, transform: 'translateY(-100%)' },
      arrow: 'bottom',
    };
  }
  return CENTRE;
}
