import React from 'react';
import { Link, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { ClipboardList } from 'lucide-react';
import { useAuth } from '../auth/AuthContext';
import AccountPage from '../account/AccountPage';
import { BrandMark } from '../components/Sidebar';
import WindowControls, { useDesktopWindow } from '../components/WindowControls';
import { EmptyState, PageHeader } from '../components/ui';

// What a student sees: their assignments (classes, coding and written work come with the
// teaching milestones) and their account.
function StudentHome() {
  const { user } = useAuth();
  return (
    <div>
      <PageHeader title={`Hello, ${user.display_name}`} subtitle="Your assignments and grades." />
      <section className="card">
        <EmptyState icon={ClipboardList} title="No assignments yet">
          When a teacher adds you to a class, its assignments and tests appear here.
        </EmptyState>
      </section>
    </div>
  );
}

export default function StudentShell() {
  const desktopWindow = useDesktopWindow();
  const { pathname } = useLocation();
  return (
    <div className="student-shell">
      <div className="topbar">
        <div className="student-brand">
          <BrandMark />
          <span className="brand-name">Satyank</span>
        </div>
        <nav className="student-nav" aria-label="Sections">
          <Link to="/" className={`btn btn-ghost btn-sm${pathname === '/' ? ' active' : ''}`}
            aria-current={pathname === '/' ? 'page' : undefined}>Assignments</Link>
          <Link to="/account" className={`btn btn-ghost btn-sm${pathname === '/account' ? ' active' : ''}`}
            aria-current={pathname === '/account' ? 'page' : undefined}>Your account</Link>
        </nav>
        {desktopWindow && <WindowControls maximized={desktopWindow.maximized} />}
      </div>
      <div className="main-scroll">
        <main className="main-content">
          <Routes>
            <Route path="/" element={<StudentHome />} />
            <Route path="/account" element={<AccountPage />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </main>
      </div>
    </div>
  );
}
