import React, { useEffect, useRef, useState } from 'react';
import { Trash2 } from 'lucide-react';

/**
 * Confirmation dialog for destructive actions. With `confirmText`, the confirm button
 * stays disabled until the user types that exact text. `icon` and `busyLabel` change the
 * picture and the busy wording for actions that are not a delete (discarding edits).
 */
export default function ConfirmModal({
  title,
  children,
  confirmText = '',
  confirmLabel = 'Delete',
  busy = false,
  onConfirm,
  onCancel,
  icon: Icon = Trash2,
  busyLabel = 'Deleting…',
}) {
  const [typed, setTyped] = useState('');
  const inputRef = useRef(null);
  const cancelRef = useRef(null);
  const canConfirm = !busy && (!confirmText || typed.trim() === confirmText);

  useEffect(() => {
    (inputRef.current || cancelRef.current)?.focus();
  }, []);

  useEffect(() => {
    const onKeyDown = (e) => {
      if (e.key === 'Escape' && !busy) onCancel();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [busy, onCancel]);

  const handleSubmit = (e) => {
    e.preventDefault();
    if (canConfirm) onConfirm();
  };

  return (
    <div className="confirm-modal-backdrop" onClick={() => !busy && onCancel()}>
      <form
        className="confirm-modal-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="confirm-modal-title"
        onClick={(e) => e.stopPropagation()}
        onSubmit={handleSubmit}
      >
        <div className="confirm-modal-icon" aria-hidden="true">
          <Icon size={20} />
        </div>
        <h3 id="confirm-modal-title" className="confirm-modal-title">{title}</h3>
        <div className="confirm-modal-body">{children}</div>

        {confirmText && (
          <div className="form-group">
            <label className="form-label" htmlFor="confirm-modal-input">
              Type <strong>{confirmText}</strong> to confirm
            </label>
            <input
              id="confirm-modal-input"
              ref={inputRef}
              type="text"
              className="form-input"
              autoComplete="off"
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
              disabled={busy}
            />
          </div>
        )}

        <div className="confirm-modal-actions">
          <button ref={cancelRef} type="button" className="btn btn-secondary" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
          <button type="submit" className="btn btn-danger-solid" disabled={!canConfirm}>
            {busy ? busyLabel : confirmLabel}
          </button>
        </div>
      </form>
    </div>
  );
}
