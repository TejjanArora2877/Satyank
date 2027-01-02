import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { BookCopy, ChartColumn, ClipboardList, Code2, FileCode2, PenLine, SquareTerminal, GraduationCap, ChevronRight, School, PanelLeftClose, PanelLeftOpen, Monitor, Moon, Sun, Users, CircleUser, CalendarCheck, Wifi } from 'lucide-react';
import WindowControls, { useDesktopWindow } from './WindowControls';
import { THEME_ORDER, useTheme } from '../theme';
import { useAuth } from '../auth/AuthContext';
import { classesApi } from '../teaching/classesApi';

// Grouped in the order a teacher works: set up once, then grade and review.
export const NAV_GROUPS = [
  {
    label: 'Set up',
    items: [
      { id: 'materials', label: 'Reference materials', icon: BookCopy },
      { id: 'assessments', label: 'Assessments & rubrics', icon: ClipboardList },
      { id: 'problems', label: 'Coding problems', icon: Code2 },
      { id: 'playground', label: 'Code playground', icon: SquareTerminal },
    ],
  },
  {
    label: 'Grading',
    items: [
      { id: 'grade', label: 'Grade answers', icon: PenLine },
      { id: 'results', label: 'Results & review', icon: ChartColumn },
      { id: 'code', label: 'Grade code', icon: FileCode2 },
    ],
  },
  {
    label: 'Teaching',
    items: [
      { id: 'classes', label: 'Classes', icon: GraduationCap },
      { id: 'assignments', label: 'Assignments', icon: CalendarCheck },
      // The teacher whose computer it is, in Individual mode
      { id: 'classroom', label: 'Host a classroom', icon: Wifi, hostOnly: true },
    ],
  },
  {
    label: 'Connections',
    items: [
      { id: 'school', label: 'Connect your school', icon: School },
    ],
  },
  {
    label: 'Admin',
    adminOnly: true,
    items: [
      { id: 'people', label: 'People', icon: Users },
    ],
  },
];

export const SECTION_LABELS = {
  ...Object.fromEntries(NAV_GROUPS.flatMap((g) => g.items.map((i) => [i.id, i.label]))),
  account: 'Your account',
};

function healthOf(healthStatus) {
  if (!healthStatus) return { dot: '', text: 'Connecting…' };
  if (healthStatus.status !== 'healthy') return { dot: 'offline', text: 'Grading engine unavailable' };
  if (!healthStatus.ollama_ready) return { dot: 'partial', text: 'Grading ready, written feedback unavailable' };
  return { dot: 'online', text: 'Grading engine ready' };
}

export function BrandMark() {
  return (
    <svg className="brand-mark" viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" rx="9" fill="var(--accent-fill)" />
      <path d="M9 16.5l4.5 4.5L23 11.5" fill="none" stroke="#fff" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

// Places the highlight under the active nav item, and keeps it there when items resize
// (rail toggle, short windows). It only animates once it has been placed, so it never
// slides in from the top on first render.
function useNavIndicator(navRef, activeSection) {
  const [box, setBox] = useState(null);
  const [ready, setReady] = useState(false);

  useLayoutEffect(() => {
    const nav = navRef.current;
    if (!nav) return undefined;
    const place = () => {
      const item = nav.querySelector('.nav-item.active');
      setBox(item ? { top: item.offsetTop, height: item.offsetHeight } : null);
    };
    place();
    const observer = new ResizeObserver(place);
    observer.observe(nav);
    return () => observer.disconnect();
  }, [navRef, activeSection]);

  useLayoutEffect(() => {
    if (box && !ready) {
      const frame = requestAnimationFrame(() => setReady(true));
      return () => cancelAnimationFrame(frame);
    }
    return undefined;
  }, [box, ready]);

  return { box, ready };
}

// How many students wait to join a class: asked again every minute, and after a decision
function useWaitingRequests() {
  const [waiting, setWaiting] = useState(0);
  useEffect(() => {
    const c = new AbortController();
    const load = () => { if (!document.hidden) classesApi.waiting(c.signal).then((r) => setWaiting(r.waiting)).catch(() => {}); };
    load();
    const timer = setInterval(load, 60000);
    window.addEventListener('satyank:join-requests', load);
    return () => { c.abort(); clearInterval(timer); window.removeEventListener('satyank:join-requests', load); };
  }, []);
  return waiting;
}

export default function Sidebar({ activeSection, onSelectSection, healthStatus, collapsed, user }) {
  const { mode } = useAuth();
  const hosts = mode === 'individual' && user?.manages_all;
  const groups = NAV_GROUPS.filter((g) => !g.adminOnly || (mode !== 'individual' && user?.role === 'admin'))
    .map((g) => ({ ...g, items: g.items.filter((i) => !i.hostOnly || hosts) }));
  const health = healthOf(healthStatus);
  const waiting = useWaitingRequests();
  const navRef = useRef(null);
  const indicator = useNavIndicator(navRef, activeSection);

  return (
    <aside className="sidebar" id="app-sidebar" aria-label="Main">
      <div className="sidebar-brand">
        <BrandMark />
        <div className="brand-text">
          <div className="brand-name">Satyank</div>
          <div className="brand-sub">Explainable grading</div>
        </div>
      </div>

      <nav aria-label="Sections" ref={navRef} className={indicator.box ? 'has-indicator' : undefined}>
        {indicator.box && (
          <span
            className={`nav-indicator${indicator.ready ? ' ready' : ''}`}
            style={{ transform: `translateY(${indicator.box.top}px)`, height: indicator.box.height }}
            aria-hidden="true"
          />
        )}
        {groups.map((group) => (
          <div className="nav-group" key={group.label}>
            <div className="nav-group-label">{group.label}</div>
            {group.items.map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                type="button"
                className={`nav-item${activeSection === id ? ' active' : ''}`}
                aria-current={activeSection === id ? 'page' : undefined}
                title={collapsed ? label : undefined}
                onClick={() => onSelectSection(id)}
              >
                <Icon size={18} aria-hidden="true" />
                <span className="nav-label">{label}</span>
                {id === 'classes' && waiting > 0 && (
                  <span className="nav-count" title={`${waiting} waiting to join`}>{waiting}<span className="visually-hidden"> waiting to join</span></span>
                )}
              </button>
            ))}
          </div>
        ))}
      </nav>

      <div className="sidebar-footer">
        {user && (
          <button
            type="button"
            className={`nav-item account-item${activeSection === 'account' ? ' active' : ''}`}
            aria-current={activeSection === 'account' ? 'page' : undefined}
            title={collapsed ? `${user.display_name}: your account` : undefined}
            onClick={() => onSelectSection('account')}
          >
            <CircleUser size={18} aria-hidden="true" />
            <span className="nav-label account-label">
              <span className="account-name">{user.display_name}</span>
              <span className="account-role">{user.role === 'admin' ? 'Admin' : 'Teacher'}</span>
            </span>
          </button>
        )}
        <div className="system-status" role="status" title={collapsed ? health.text : undefined}>
          <span className={`status-dot ${health.dot}`} aria-hidden="true" />
          <span className="status-text">{health.text}</span>
        </div>
      </div>
    </aside>
  );
}

export function TopBar({ activeSection, sidebarCollapsed, onToggleSidebar }) {
  const ToggleIcon = sidebarCollapsed ? PanelLeftOpen : PanelLeftClose;
  const toggleLabel = sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar';
  const desktopWindow = useDesktopWindow();
  return (
    <div className="topbar">
      <button
        type="button"
        className="btn btn-ghost btn-sm btn-icon"
        onClick={onToggleSidebar}
        aria-expanded={!sidebarCollapsed}
        aria-controls="app-sidebar"
        aria-label={toggleLabel}
        title={toggleLabel}
      >
        <ToggleIcon size={18} aria-hidden="true" />
      </button>
      <ol className="breadcrumb" aria-label="Breadcrumb">
        <li>Satyank</li>
        <li>
          <ChevronRight size={14} aria-hidden="true" />
          <span>{SECTION_LABELS[activeSection]}</span>
        </li>
      </ol>
      <div className="topbar-actions">
        <ThemeButton />
      </div>
      {desktopWindow && <WindowControls maximized={desktopWindow.maximized} />}
    </div>
  );
}

const THEMES = {
  system: { icon: Monitor, label: 'Theme follows your system' },
  dark: { icon: Moon, label: 'Dark theme' },
  light: { icon: Sun, label: 'Light theme' },
};

function ThemeButton() {
  const [choice, cycle] = useTheme();
  const next = THEMES[THEME_ORDER[(THEME_ORDER.indexOf(choice) + 1) % THEME_ORDER.length]];
  const { icon: Icon, label } = THEMES[choice];
  const text = `${label}. Switch to ${next.label.charAt(0).toLowerCase()}${next.label.slice(1)}`;
  return (
    <button type="button" className="btn btn-ghost btn-sm btn-icon" onClick={cycle} aria-label={text} title={text}>
      <Icon size={17} aria-hidden="true" />
    </button>
  );
}
