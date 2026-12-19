import { useEffect } from 'react';

/**
 * Closes a dialog on Escape wherever focus is, as CreateNodeDialog does: a
 * dialog opened from the command box leaves focus in the box. Bubble phase, so
 * an inner handler that stops Escape (the box's open list) keeps it. An
 * Escape that cancels IME composition belongs to the IME, not the dialog.
 */
export function useEscapeToClose(onClose) {
  useEffect(() => {
    const handleKeyDown = (e) => {
      if (e.key === 'Escape' && !e.isComposing && e.keyCode !== 229) onClose();
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [onClose]);
}
