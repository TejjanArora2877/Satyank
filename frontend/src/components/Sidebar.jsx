import React from 'react';
import { BookCopy, ChartColumn, ClipboardList, Inbox, Menu, PenLine, ChevronRight, LogOut } from 'lucide-react';
import BrandLogo from './BrandLogo';

// Grouped in the order a teacher works: set up once, then grade and review.
export const NAV_GROUPS = [
  {
    label: 'Set up',
    items: [
      { id: 'materials', label: 'Reference materials', icon: BookCopy },
      { id: 'assessments', label: 'Assessments & rubrics', icon: ClipboardList },
    ],
  },
  {
    label: 'Grading',
    items: [
      { id: 'submissions', label: 'Student submissions', icon: Inbox },
      { id: 'grade', label: 'Grade answers', icon: PenLine },
      { id: 'results', label: 'Results & review', icon: ChartColumn },
    ],
  },
];

export const SECTION_LABELS = Object.fromEntries(
  NAV_GROUPS.flatMap((g) => g.items.map((i) => [i.id, i.label]))
);

function healthOf(healthStatus) {
  if (!healthStatus) return { dot: '', text: 'Connecting…' };
  if (healthStatus.status !== 'healthy') return { dot: 'offline', text: 'Grading engine unavailable' };
  if (!healthStatus.ollama_ready) return { dot: 'partial', text: 'Grading ready, written feedback unavailable' };
  return { dot: 'online', text: 'Grading engine ready' };
}

export function BrandMark() {
  return (
    <svg className="brand-mark" viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" rx="9" fill="var(--accent)" />
      <path d="M9 16.5l4.5 4.5L23 11.5" fill="none" stroke="#fff" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export default function Sidebar({ activeSection, onSelectSection, healthStatus, open, onClose, user, onLogout }) {
  const health = healthOf(healthStatus);

  return (
    <>
      <div className={`sidebar-scrim${open ? ' open' : ''}`} onClick={onClose} aria-hidden="true" />
      <aside className={`sidebar${open ? ' open' : ''}`} id="app-sidebar" aria-label="Main">
        <div className="sidebar-brand">
          <BrandLogo compact />
          <div>
            <div className="brand-name">Satyank</div>
            <div className="brand-sub">Explainable grading</div>
          </div>
        </div>

        <nav aria-label="Sections">
          {NAV_GROUPS.map((group) => (
            <div className="nav-group" key={group.label}>
              <div className="nav-group-label">{group.label}</div>
              {group.items.map(({ id, label, icon: Icon }) => (
                <button
                  key={id}
                  type="button"
                  className={`nav-item${activeSection === id ? ' active' : ''}`}
                  aria-current={activeSection === id ? 'page' : undefined}
                  onClick={() => {
                    onSelectSection(id);
                    onClose();
                  }}
                >
                  <Icon size={18} aria-hidden="true" />
                  {label}
                </button>
              ))}
            </div>
          ))}
        </nav>

        <div className="sidebar-footer">
          {user && (
            <div className="profile-card">
              <div className="profile-avatar" aria-hidden="true">{(user.full_name || user.email || 'U').trim().charAt(0).toUpperCase()}</div>
              <div className="profile-meta"><strong>{user.full_name}</strong><span className="profile-role">{user.role}</span></div>
              <button type="button" className="profile-logout" onClick={onLogout} title="Logout" aria-label="Logout"><LogOut size={16} aria-hidden="true" /></button>
            </div>
          )}
          <div className="system-status" role="status">
            <span className={`status-dot ${health.dot}`} aria-hidden="true" />
            <span>{health.text}</span>
          </div>
        </div>
      </aside>
    </>
  );
}

export function TopBar({ activeSection, sidebarOpen, onToggleSidebar }) {
  return (
    <div className="topbar">
      <button
        type="button"
        className="btn btn-ghost btn-sm btn-icon menu-toggle"
        onClick={onToggleSidebar}
        aria-expanded={sidebarOpen}
        aria-controls="app-sidebar"
        aria-label={sidebarOpen ? 'Close menu' : 'Open menu'}
      >
        <Menu size={18} aria-hidden="true" />
      </button>
      <ol className="breadcrumb" aria-label="Breadcrumb">
        <li>Satyank</li>
        <li>
          <ChevronRight size={14} aria-hidden="true" />
          <span>{SECTION_LABELS[activeSection]}</span>
        </li>
      </ol>
    </div>
  );
}
