import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ClipboardList, Code2, FileText, GraduationCap } from 'lucide-react';
import { isAbortError } from '../api';
import { useAuth } from '../auth/AuthContext';
import { Alert, EmptyState, LoadingRow, PageHeader } from '../components/ui';
import { studentApi } from './studentApi';
import { deadlineText, fmtPoints, plural, stateOf } from './studentShared';

function AssignmentRow({ a }) {
  const state = stateOf(a);
  const progress = a.kind === 'coding' && a.parts
    ? `${a.handed_in} of ${plural(a.parts, 'problem', 'problems')} handed in`
    : a.handed_in ? 'Handed in' : 'Not handed in';
  return (
    <li>
      <Link to={`/a/${a.id}`} className="record-open assignment-row">
        <span className="record-status idle">{a.kind === 'coding' ? <Code2 size={17} aria-hidden="true" /> : <FileText size={17} aria-hidden="true" />}</span>
        <span className="record-text">
          <span className="record-name">{a.title} <span className={`badge ${state.tone}`}>{state.label}</span></span>
          <span className="record-meta">{a.class_name} · {deadlineText(a)}</span>
        </span>
        <span className="assignment-progress">
          {a.window !== 'upcoming' && <span className="muted">{a.pending ? 'Being graded…' : progress}</span>}
          {a.score != null && <strong>{fmtPoints(a.score)} / {fmtPoints(a.total_points)}</strong>}
        </span>
      </Link>
    </li>
  );
}

function Group({ title, items }) {
  if (!items.length) return null;
  return (
    <section className="card">
      <h2 className="card-title">{title}</h2>
      <ul className="plain-list assignment-list">{items.map((a) => <AssignmentRow key={a.id} a={a} />)}</ul>
    </section>
  );
}

export default function StudentHome() {
  const { user } = useAuth();
  const [list, setList] = useState(null);
  const [classes, setClasses] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    const c = new AbortController();
    Promise.all([studentApi.assignments(c.signal), studentApi.classes(c.signal)])
      .then(([a, cl]) => { setList(a); setClasses(cl); })
      .catch((err) => { if (!isAbortError(err)) setError(err.message); });
    return () => c.abort();
  }, []);

  const open = (list || []).filter((a) => a.status === 'published' && a.window === 'open');
  const upcoming = (list || []).filter((a) => a.status === 'published' && a.window === 'upcoming');
  const closed = (list || []).filter((a) => a.status === 'archived' || a.window === 'closed').reverse();
  const subtitle = classes?.length ? classes.map((c) => c.name).join(' · ') : 'Your assignments and grades.';

  return (
    <div>
      <PageHeader title={`Hello, ${user.display_name}`} subtitle={subtitle} />
      {error && <Alert tone="danger">{error}</Alert>}
      {!list ? <section className="card"><LoadingRow>Loading your assignments…</LoadingRow></section> : (
        classes.length === 0 ? (
          <section className="card">
            <EmptyState icon={GraduationCap} title="You’re not in a class yet">
              When a teacher adds you to a class, its assignments and tests appear here.
            </EmptyState>
          </section>
        ) : list.length === 0 ? (
          <section className="card">
            <EmptyState icon={ClipboardList} title="No assignments yet">Your teachers haven’t set any work. Check back later.</EmptyState>
          </section>
        ) : (
          <>
            <Group title="To do" items={open} />
            <Group title="Coming up" items={upcoming} />
            <Group title="Closed" items={closed} />
          </>
        )
      )}
    </div>
  );
}

export function GradesPage() {
  const [grades, setGrades] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    const c = new AbortController();
    studentApi.grades(c.signal).then(setGrades).catch((err) => { if (!isAbortError(err)) setError(err.message); });
    return () => c.abort();
  }, []);
  return (
    <div>
      <PageHeader title="Grades" subtitle="Grades your teachers have released." />
      {error && <Alert tone="danger">{error}</Alert>}
      <section className="card">
        {!grades ? <LoadingRow>Loading…</LoadingRow> : grades.length === 0 ? (
          <EmptyState icon={ClipboardList} title="No grades yet">They appear here once your teachers release them.</EmptyState>
        ) : (
          <div className="table-container">
            <table className="data-table">
              <thead><tr><th>Assignment</th><th>Class</th><th className="num">Score</th></tr></thead>
              <tbody>
                {grades.map((g) => (
                  <tr key={g.id}>
                    <td><Link to={`/a/${g.id}`}>{g.title}</Link></td>
                    <td>{g.class_name}</td>
                    <td className="num"><strong>{fmtPoints(g.score)}</strong> / {fmtPoints(g.total_points)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
