import React, { useId, useState } from 'react';
import {
  CircleAlert,
  CircleCheck,
  CircleX,
  FileText,
  Info,
  Loader2,
  Search,
  TriangleAlert,
  Upload,
} from 'lucide-react';

// ─── Formatting ───────────────────────────────────────────────────────────────

// Marks as people write them: 4.5, 3, 12.25 (never 4.00)
export function formatMark(n) {
  if (n == null || Number.isNaN(n)) return '–';
  return String(Number(Number(n).toFixed(2)));
}

export function formatFileSize(bytes) {
  if (!bytes) return '0 B';
  const k = 1024;
  const sizes = ['B', 'KB', 'MB', 'GB'];
  const i = Math.min(sizes.length - 1, Math.floor(Math.log(bytes) / Math.log(k)));
  return `${(bytes / Math.pow(k, i)).toFixed(i === 0 ? 0 : 1)} ${sizes[i]}`;
}

export function formatDateTime(iso) {
  if (!iso) return '–';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

// pass ≥ 80 %, warn 50–79 %, fail below 50 %
export function scoreBand(pct) {
  if (pct == null || Number.isNaN(pct)) return 'idle';
  if (pct >= 80) return 'pass';
  if (pct >= 50) return 'warn';
  return 'fail';
}

export function percentOf(awarded, max) {
  return max > 0 ? (awarded / max) * 100 : 0;
}

// ─── Layout ───────────────────────────────────────────────────────────────────

export function PageHeader({ title, subtitle, onBack, backLabel = 'Back', actions }) {
  return (
    <header className="page-header">
      <div className="page-header-main">
        {onBack && (
          <button type="button" className="btn btn-secondary btn-icon" onClick={onBack} aria-label={backLabel}>
            <ArrowLeftIcon />
          </button>
        )}
        <div style={{ minWidth: 0 }}>
          <h1 className="page-title">{title}</h1>
          {subtitle && <p className="page-subtitle">{subtitle}</p>}
        </div>
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </header>
  );
}

function ArrowLeftIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="m12 19-7-7 7-7" />
      <path d="M19 12H5" />
    </svg>
  );
}

export function CardHeader({ title, description, actions, as: Tag = 'h2' }) {
  return (
    <div className="card-header">
      <div style={{ minWidth: 0 }}>
        <Tag className="card-title">{title}</Tag>
        {description && <p className="card-description">{description}</p>}
      </div>
      {actions && <div className="row">{actions}</div>}
    </div>
  );
}

// ─── Feedback ─────────────────────────────────────────────────────────────────

const ALERT_ICONS = { danger: CircleAlert, warning: TriangleAlert, success: CircleCheck, info: Info };

export function Alert({ tone = 'info', title, children, action }) {
  const Icon = ALERT_ICONS[tone];
  return (
    <div className={`alert alert-${tone}`} role={tone === 'danger' ? 'alert' : 'status'}>
      <Icon size={18} aria-hidden="true" />
      <div className="alert-body">
        {title && <strong style={{ display: 'block' }}>{title}</strong>}
        {children}
      </div>
      {action}
    </div>
  );
}

export function EmptyState({ icon: Icon, title, children, action }) {
  return (
    <div className="empty-state">
      {Icon && (
        <div className="empty-state-icon">
          <Icon size={22} aria-hidden="true" />
        </div>
      )}
      <h3 className="empty-state-title">{title}</h3>
      {children && <p className="empty-state-text">{children}</p>}
      {action}
    </div>
  );
}

export function LoadingRow({ children }) {
  return (
    <div className="loading-row" role="status">
      <Loader2 size={18} className="spin" aria-hidden="true" />
      {children}
    </div>
  );
}

export function StageText({ children }) {
  if (!children) return null;
  return (
    <span className="stage-text" role="status">
      <Loader2 size={15} className="spin" aria-hidden="true" />
      {children}
    </span>
  );
}

// ─── Status ───────────────────────────────────────────────────────────────────

const STATUS = {
  ready: { tone: 'success', label: 'Ready', Icon: CircleCheck },
  completed: { tone: 'success', label: 'Graded', Icon: CircleCheck },
  verified: { tone: 'success', label: 'Verified', Icon: CircleCheck },
  processing: { tone: 'processing', label: 'Processing', Icon: Loader2, spin: true },
  queued: { tone: 'queued', label: 'Queued', Icon: Loader2 },
  review: { tone: 'warning', label: 'Needs review', Icon: TriangleAlert },
  skipped: { tone: 'warning', label: 'Skipped', Icon: CircleAlert },
  failed: { tone: 'danger', label: 'Failed', Icon: CircleX },
};

export function StatusBadge({ status, children }) {
  const s = STATUS[status] || { tone: 'neutral', label: status };
  const Icon = s.Icon;
  return (
    <span className={`badge badge-${s.tone}`}>
      {Icon && <Icon size={13} className={s.spin ? 'spin' : undefined} aria-hidden="true" />}
      {children || s.label}
    </span>
  );
}

export function ScoreText({ awarded, max, showPercent = false }) {
  const pct = percentOf(awarded, max);
  return (
    <span className={`score-${scoreBand(pct)}`} style={{ fontWeight: 650 }}>
      {formatMark(awarded)}/{formatMark(max)}
      {showPercent && <span className="muted" style={{ fontWeight: 500 }}> ({pct.toFixed(0)}%)</span>}
    </span>
  );
}

export function ProgressBar({ value, tone, label }) {
  const v = Math.max(0, Math.min(100, value || 0));
  return (
    <div
      className={`progress ${tone || ''}`}
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(v)}
      aria-label={label}
    >
      <span style={{ transform: `scaleX(${v / 100})` }} />
    </div>
  );
}

export function StatTile({ label, value, tone }) {
  return (
    <div className={`stat ${tone || ''}`}>
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
    </div>
  );
}

// ─── Inputs ───────────────────────────────────────────────────────────────────

export function SearchInput({ value, onChange, placeholder = 'Search', label }) {
  return (
    <div className="search-input">
      <Search size={16} aria-hidden="true" />
      <input
        type="search"
        className="form-input"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        aria-label={label || placeholder}
      />
    </div>
  );
}

export function SegmentedControl({ options, value, onChange, disabled, label }) {
  return (
    <div className="segmented" role="radiogroup" aria-label={label}>
      {options.map((opt) => {
        const Icon = opt.icon;
        return (
          <button
            key={opt.value}
            type="button"
            role="radio"
            aria-checked={value === opt.value}
            onClick={() => onChange(opt.value)}
            disabled={disabled}
          >
            {Icon && <Icon size={16} aria-hidden="true" />}
            {opt.label}
          </button>
        );
      })}
    </div>
  );
}

export function Switch({ id, checked, onChange, disabled, title, description }) {
  return (
    <label className="switch-row" htmlFor={id}>
      <span className="switch">
        <input
          id={id}
          type="checkbox"
          role="switch"
          checked={checked}
          onChange={(e) => onChange(e.target.checked)}
          disabled={disabled}
        />
        <span className="switch-track" aria-hidden="true" />
      </span>
      <span className="switch-text">
        <strong>{title}</strong>
        {description && <span>{description}</span>}
      </span>
    </label>
  );
}

/**
 * Click-or-drop file picker. Calls onFile(file) with the chosen file; `file` shows the
 * current choice under the zone. `inputRef` lets a parent clear the native input.
 */
export function FileDropzone({
  id,
  accept,
  file,
  onFile,
  disabled,
  title = 'Drop a file here or browse',
  hint,
  icon: Icon = Upload,
  inputRef,
}) {
  const [dragging, setDragging] = useState(false);
  const [rejected, setRejected] = useState(null); // name of a dropped file of the wrong type
  const autoId = useId();
  const inputId = id || autoId;
  // ".pdf,.docx,.txt" reads as "PDF, DOCX or TXT"
  const typeNames = (accept || '').split(',').map((ext) => ext.trim().replace(/^\./, '').toUpperCase()).filter(Boolean);
  const typeList = typeNames.length > 1
    ? `${typeNames.slice(0, -1).join(', ')} or ${typeNames[typeNames.length - 1]}`
    : typeNames[0] || '';

  const accepts = (f) => {
    if (!accept) return true;
    const name = f.name.toLowerCase();
    return accept.split(',').some((ext) => name.endsWith(ext.trim().toLowerCase()));
  };

  return (
    <div>
      <div
        className={`dropzone${dragging ? ' dragging' : ''}${disabled ? ' disabled' : ''}`}
        onDragOver={(e) => {
          if (disabled) return;
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          if (disabled) return;
          const dropped = e.dataTransfer.files?.[0];
          if (!dropped) return;
          if (accepts(dropped)) {
            setRejected(null);
            onFile(dropped);
          } else {
            setRejected(dropped.name);
          }
        }}
      >
        <input
          id={inputId}
          ref={inputRef}
          type="file"
          accept={accept}
          disabled={disabled}
          onChange={(e) => {
            const chosen = e.target.files?.[0];
            if (chosen) {
              setRejected(null);
              onFile(chosen);
            }
          }}
        />
        <span className="dropzone-icon" aria-hidden="true">
          <Icon size={20} />
        </span>
        <span className="dropzone-title">{title}</span>
        {hint && <span className="dropzone-hint">{hint}</span>}
      </div>
      {rejected && (
        <p className="form-error" role="alert">
          {rejected} can't be used here. Only {typeList} files are accepted.
        </p>
      )}
      {file && (
        <div className="file-chip">
          <FileText size={16} aria-hidden="true" />
          <span className="file-chip-name">{file.name}</span>
          <span className="file-chip-size">{formatFileSize(file.size)}</span>
        </div>
      )}
    </div>
  );
}
