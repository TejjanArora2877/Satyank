import React, { useEffect } from 'react';
import { createPortal } from 'react-dom';
import { Printer, X } from 'lucide-react';

// One-time codes for students to set their passwords, laid out to print and cut into slips.
// The codes are shown only here: they are not stored in readable form.
export default function SignInSheet({ classTitle, codes, onClose }) {
  const site = `${window.location.origin}/`;
  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    document.body.classList.add('printing-sheet');
    return () => {
      window.removeEventListener('keydown', onKey);
      document.body.classList.remove('printing-sheet');
    };
  }, [onClose]);

  // A child of <body>, so printing can hide the whole app and keep only the sheet
  return createPortal(
    <div className="sheet-backdrop" role="dialog" aria-modal="true" aria-labelledby="sheet-title">
      <div className="sheet">
        <div className="sheet-bar">
          <div>
            <h2 id="sheet-title" className="detail-title">Sign-in sheet: {classTitle}</h2>
            <p className="detail-sub">
              {codes.length} {codes.length === 1 ? 'code' : 'codes'}. Each works once, for 14 days. Print or copy them now:
              they can't be shown again (you can always make new ones).
            </p>
          </div>
          <div className="page-actions">
            <button type="button" className="btn btn-primary btn-sm" onClick={() => window.print()}>
              <Printer size={14} aria-hidden="true" /> Print
            </button>
            <button type="button" className="btn btn-ghost btn-sm btn-icon" aria-label="Close" onClick={onClose}>
              <X size={16} aria-hidden="true" />
            </button>
          </div>
        </div>
        <div className="slips">
          {codes.map((c) => (
            <div key={c.user.id} className="slip">
              <div className="slip-name">{c.user.display_name}{c.roll_no ? <span className="muted"> · {c.roll_no}</span> : null}</div>
              <dl>
                <dt>Open</dt><dd className="mono">{site}</dd>
                <dt>Username</dt><dd className="mono">{c.user.username}</dd>
                <dt>Code</dt><dd className="mono slip-code">{c.code}</dd>
              </dl>
              <p className="slip-help">Choose “Use a code from your teacher”, then set your own password.</p>
            </div>
          ))}
        </div>
      </div>
    </div>,
    document.body,
  );
}
