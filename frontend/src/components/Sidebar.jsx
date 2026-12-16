import React from 'react';
import { BookCopy, ChartColumn, ClipboardList, Menu, PenLine, ChevronRight, School } from 'lucide-react';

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
      { id: 'grade', label: 'Grade answers', icon: PenLine },
      { id: 'results', label: 'Results & review', icon: ChartColumn },
    ],
  },
  {
    label: 'Connections',
    items: [
      { id: 'school', label: 'Connect your school', icon: School },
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

export default function Sidebar({ activeSection, onSelectSection, healthStatus, open, onClose }) {
  const health = healthOf(healthStatus);

  return (
    <>
      <div className={`sidebar-scrim${open ? ' open' : ''}`} onClick={onClose} aria-hidden="true" />
      <aside className={`sidebar${open ? ' open' : ''}`} id="app-sidebar" aria-label="Main">
        <div className="sidebar-brand">
          <BrandMark />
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
