import { useEffect, useRef } from 'react';
import { Eraser, Lock, Trash3, QuestionCircle } from 'react-bootstrap-icons';
import './ConfirmDialog.css';

const ICONS = { clear: Eraser, lock: Lock, delete: Trash3, question: QuestionCircle };

/**
 * ConfirmDialog - Modal for confirming actions. The message should say what
 * disappears and what stays; the confirm button repeats the verb of the title.
 */
function ConfirmDialog({
  title = 'Confirm',
  message,
  confirmText = 'Confirm',
  cancelText = 'Cancel',
  confirmStyle = 'primary', // 'primary', 'danger'
  icon = null, // a key of ICONS; omitted for no icon
  onConfirm,
  onCancel,
}) {
  const dialogRef = useRef(null);

  // Focus dialog on mount
  useEffect(() => {
    dialogRef.current?.focus();
  }, []);

  // Handle keyboard events
  const handleKeyDown = (e) => {
    if (e.key === 'Escape') {
      onCancel();
    } else if (e.key === 'Enter') {
      onConfirm();
    }
  };

  const Icon = ICONS[icon];

  return (
    <div className="confirm-dialog-overlay" onClick={onCancel}>
      <div
        ref={dialogRef}
        className="confirm-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="confirm-dialog-title"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={handleKeyDown}
        tabIndex={-1}
      >
        <div className="confirm-dialog-body">
          {Icon && (
            <span className="confirm-dialog-icon" aria-hidden="true">
              <Icon size={20} />
            </span>
          )}
          <div className="confirm-dialog-text">
            <h3 id="confirm-dialog-title">{title}</h3>
            <p className="confirm-dialog-message">{message}</p>
          </div>
        </div>

        <div className="confirm-dialog-actions">
          <button className={`confirm-dialog-button ${confirmStyle}`} onClick={onConfirm}>
            {confirmText}
          </button>
          <button className="confirm-dialog-button cancel" onClick={onCancel}>
            {cancelText}
          </button>
        </div>
      </div>
    </div>
  );
}

export default ConfirmDialog;
