import { useCallback, useSyncExternalStore } from 'react';

/**
 * The node under the pointer, kept outside React state: a hover change then
 * re-renders only the edges that meet the node entered or left, not every
 * edge on the canvas.
 */
export function createHoveredNodeStore() {
  let hovered = null;
  const listeners = new Set();
  return {
    get: () => hovered,
    set: (id) => {
      if (id === hovered) return;
      hovered = id;
      listeners.forEach((listener) => listener());
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}

// For an edge drawn without a canvas store (one added by onConnect).
const NO_HOVER = createHoveredNodeStore();

/** Whether the node hovered in `store` is `source` or `target`. */
export function useEndHovered(store = NO_HOVER, source, target) {
  const read = useCallback(() => {
    const hovered = store.get();
    return hovered !== null && (hovered === source || hovered === target);
  }, [store, source, target]);
  return useSyncExternalStore(store.subscribe, read, read);
}
