import { useEffect } from 'react';

/**
 * Closes a dialog on Escape wherever focus is, as CreateNodeDialog does: a
 * dialog opened from the command box leaves focus in the box. Bubble phase, so
 * an inner handler that stops Escape (the box's open list) keeps it.
 */
export function useEscapeToClose(onClose) {
  useEffect(() => {
    const handleKeyDown = (e) => {
      if (e.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [onClose]);
}
