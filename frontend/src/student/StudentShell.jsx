import React, { Suspense, lazy } from 'react';
import { Link, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import AccountPage from '../account/AccountPage';
import { BrandMark } from '../components/Sidebar';
import WindowControls, { useDesktopWindow } from '../components/WindowControls';
import { LoadingRow } from '../components/ui';
import AssignmentsPage, { GradesPage } from './StudentHome';
import StudentDashboard from './StudentDashboard';

// The assignment and coding pages bring the editor, Markdown and maths: loaded when opened
const AssignmentPage = lazy(() => import('./AssignmentPage'));
const Workspace = lazy(() => import('./Workspace'));
const StudentPlayground = lazy(() => import('./StudentPlayground'));

const NAV = [
  { to: '/', label: 'Home', match: (p) => p === '/' },
  { to: '/assignments', label: 'Assignments', match: (p) => p === '/assignments' || p.startsWith('/a/') },
  { to: '/grades', label: 'Grades', match: (p) => p === '/grades' },
  { to: '/playground', label: 'Playground', match: (p) => p === '/playground' },
  { to: '/account', label: 'Your account', match: (p) => p === '/account' },
];

// What a student sees: their dashboard, assignments, grades, playground and account
export default function StudentShell() {
  const desktopWindow = useDesktopWindow();
  const { pathname } = useLocation();
  const solving = /^\/a\/[^/]+\/p\//.test(pathname);
  return (
    <div className="student-shell">
      <div className="topbar">
        <div className="student-brand">
          <BrandMark />
          <span className="brand-name">Satyank</span>
        </div>
        <nav className="student-nav" aria-label="Sections">
          {NAV.map((n) => {
            const active = n.match(pathname);
            return (
              <Link key={n.to} to={n.to} className={`btn btn-ghost btn-sm${active ? ' active' : ''}`}
                    aria-current={active ? 'page' : undefined}>{n.label}</Link>
            );
          })}
        </nav>
        {desktopWindow && <WindowControls maximized={desktopWindow.maximized} />}
      </div>
      <div className="main-scroll">
        <main className={`main-content${solving ? ' main-wide' : ''}`}>
          <Suspense fallback={<LoadingRow>Loading…</LoadingRow>}>
            <Routes>
              <Route path="/" element={<StudentDashboard />} />
              <Route path="/assignments" element={<AssignmentsPage />} />
              <Route path="/playground" element={<StudentPlayground />} />
              <Route path="/a/:aid" element={<AssignmentPage />} />
              <Route path="/a/:aid/p/:pid" element={<Workspace />} />
              <Route path="/grades" element={<GradesPage />} />
              <Route path="/account" element={<AccountPage />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </Suspense>
        </main>
      </div>
    </div>
  );
}
