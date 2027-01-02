import React, { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowRight, CalendarCheck, CircleCheck, Code2, GraduationCap, SquareTerminal, Timer } from 'lucide-react';
import { isAbortError } from '../api';
import { useAuth } from '../auth/AuthContext';
import { Alert, EmptyState, LoadingRow, PageHeader, StatTile } from '../components/ui';
import { studentApi } from './studentApi';
import { AssignmentRow } from './StudentHome';
import { deadlineOf, deadlineText, fmtPoints, isToDo, plural } from './studentShared';

const SHOWN = 5;
const WEEK_MS = 7 * 24 * 3600 * 1000;

// What to do first: a running test, else the nearest deadline, else what opens next
function nextUp(list) {
  const running = list.find((a) => a.attempt?.active);
  if (running) return { a: running, action: 'Go back to the test', note: 'Your test is running.' };
  const byDeadline = (x, y) => (deadlineOf(x) ?? Infinity) - (deadlineOf(y) ?? Infinity);
  const todo = list.filter(isToDo).sort(byDeadline)[0];
  if (todo) return { a: todo, action: todo.mode === 'timed' ? 'See the test' : todo.handed_in ? 'Continue' : 'Start' };
  const upcoming = list.filter((a) => a.status === 'published' && a.window === 'upcoming')
    .sort((x, y) => new Date(x.opens_at || 0) - new Date(y.opens_at || 0))[0];
  return upcoming ? { a: upcoming, action: 'See details', note: 'Not open yet.' } : null;
}

function NextUp({ next }) {
  if (!next) {
    return (
      <section className="card next-up">
        <span className="next-icon done"><CircleCheck size={22} aria-hidden="true" /></span>
        <div className="next-text">
          <h2 className="next-title">You’re all caught up</h2>
          <p className="muted">New work from your teachers appears here.</p>
        </div>
      </section>
    );
  }
  const { a, action, note } = next;
  const Icon = a.mode === 'timed' ? Timer : a.kind === 'coding' ? Code2 : CalendarCheck;
  return (
    <section className="card next-up">
      <span className="next-icon"><Icon size={22} aria-hidden="true" /></span>
      <div className="next-text">
        <p className="next-label">Next up</p>
        <h2 className="next-title">{a.title}</h2>
        <p className="muted">{note ? `${note} ` : ''}{a.class_name} · {deadlineText(a)}</p>
      </div>
      <Link to={`/a/${a.id}`} className="btn btn-primary">{action}</Link>
    </section>
  );
}

function CardTop({ title, to, link }) {
  return (
    <div className="flex-between card-top">
      <h2 className="card-title">{title}</h2>
      {to && <Link to={to} className="card-link">{link} <ArrowRight size={14} aria-hidden="true" /></Link>}
    </div>
  );
}

const about = (c) => [c.section, c.teachers].filter(Boolean).join(' · ');

function Classes({ classes, open, onChanged }) {
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);
  const act = async (id, fn) => {
    setBusy(id);
    setError(null);
    try {
      await fn(id);
      await onChanged();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(null);
    }
  };
  return (
    <section className="card">
      <h2 className="card-title">Your classes</h2>
      {error && <Alert tone="danger">{error}</Alert>}
      {classes.length === 0 && <p className="muted">You’re not in a class yet.{open.length ? ' Ask to join one below.' : ' Your teacher can add you to one.'}</p>}
      <ul className="plain-list class-list">
        {classes.map((c) => (
          <li key={c.id}>
            <span className="class-name">{c.name}</span>
            <span className="muted small">{about(c)}</span>
          </li>
        ))}
      </ul>
      {open.length > 0 && (
        <>
          <h3 className="section-title class-more">Classes you can join</h3>
          <ul className="plain-list class-list">
            {open.map((c) => (
              <li key={c.id} className="class-open">
                <span className="class-text">
                  <span className="class-name">{c.name}</span>
                  <span className="muted small">
                    {c.request === 'pending' ? 'Waiting for the teacher' : c.request === 'declined' ? 'Your request was declined' : about(c)}
                  </span>
                </span>
                {c.request === 'pending' ? (
                  <button type="button" className="btn btn-ghost btn-sm" disabled={busy === c.id} onClick={() => act(c.id, studentApi.withdraw)}
                          aria-label={`Cancel the request to join ${c.name}`}>Cancel</button>
                ) : (
                  <button type="button" className="btn btn-secondary btn-sm" disabled={busy === c.id} onClick={() => act(c.id, studentApi.askToJoin)}
                          aria-label={`Ask to join ${c.name}`}>{c.request === 'declined' ? 'Ask again' : 'Ask to join'}</button>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function Playground({ testRunning }) {
  const [draft, setDraft] = useState(null);
  useEffect(() => {
    if (testRunning) return undefined;
    const c = new AbortController();
    studentApi.playground(c.signal).then(setDraft).catch(() => {});
    return () => c.abort();
  }, [testRunning]);
  const code = draft?.language ? (draft.sources[draft.language] || '').trim() : '';
  return (
    <section className="card">
      <h2 className="card-title"><SquareTerminal size={17} aria-hidden="true" /> Playground</h2>
      {testRunning ? <p className="muted">Closed while you take a timed test.</p> : (
        <>
          <p className="muted">{code ? 'Carry on with your last code.' : 'Try out any code with your own input. It isn’t graded.'}</p>
          {code && <pre className="code-peek" aria-hidden="true">{code.split('\n').slice(0, 5).join('\n')}</pre>}
          <Link to="/playground" className="btn btn-secondary">Open the playground</Link>
        </>
      )}
    </section>
  );
}

// A student's first page: what to do next, how they're doing, their classes
export default function StudentDashboard() {
  const { user } = useAuth();
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  const load = useCallback(async (signal) => {
    try {
      const [list, classes, open] = await Promise.all([
        studentApi.assignments(signal), studentApi.classes(signal), studentApi.openClasses(signal)]);
      setData({ list, classes, open });
      setError(null);
    } catch (err) {
      if (!isAbortError(err)) setError(err.message);
    }
  }, []);
  useEffect(() => {
    const c = new AbortController();
    load(c.signal);
    // Coming back to the window: a request may have been approved, or work set
    const onFocus = () => load(c.signal);
    window.addEventListener('focus', onFocus);
    return () => { c.abort(); window.removeEventListener('focus', onFocus); };
  }, [load]);

  const header = <PageHeader title={`Hello, ${user.display_name}`} subtitle="Your work, grades and classes." />;
  if (!data) {
    return <div>{header}{error ? <Alert tone="danger">{error}</Alert> : <section className="card"><LoadingRow>Loading…</LoadingRow></section>}</div>;
  }
  const { list, classes, open } = data;
  const todo = list.filter(isToDo);
  const grades = list.filter((a) => a.grades_released && a.handed_in && a.score != null && a.total_points > 0);
  const thisWeek = todo.filter((a) => {
    const t = deadlineOf(a);
    return t != null && t > Date.now() && t - Date.now() < WEEK_MS;
  });
  const average = grades.length ? Math.round(grades.reduce((sum, g) => sum + g.score / g.total_points, 0) / grades.length * 100) : null;

  return (
    <div>
      {header}
      {error && <Alert tone="danger">{error}</Alert>}
      <div className="dash">
        <div className="dash-main">
          {classes.length > 0 ? <NextUp next={nextUp(list)} /> : (
            <section className="card">
              <EmptyState icon={GraduationCap} title="Join your first class">
                {open.some((c) => c.request === 'pending') ? 'Your request is waiting for the teacher. Assignments appear here once they approve it.'
                  : open.length ? 'Choose your class from the list and ask to join. Your teacher approves the request.'
                    : 'When a teacher adds you to a class, its assignments and tests appear here.'}
              </EmptyState>
            </section>
          )}
          {classes.length > 0 && (
            <div className="stat-grid dash-stats">
              <StatTile label="To do" value={todo.length} />
              <StatTile label="Due in the next 7 days" value={thisWeek.length} />
              <StatTile label="Average grade" value={average == null ? '–' : `${average}%`} />
            </div>
          )}
          {todo.length > 0 && (
            <section className="card">
              <CardTop title="To do" to="/assignments" link={todo.length > SHOWN ? `All ${todo.length}` : 'All assignments'} />
              <ul className="plain-list assignment-list">{todo.slice(0, SHOWN).map((a) => <AssignmentRow key={a.id} a={a} />)}</ul>
            </section>
          )}
          {grades.length > 0 && (
            <section className="card">
              <CardTop title="Recent grades" to="/grades" link={grades.length > SHOWN ? `All ${grades.length}` : 'All grades'} />
              <ul className="plain-list">
                {grades.slice(-SHOWN).reverse().map((g) => (
                  <li key={g.id}>
                    <Link to={`/a/${g.id}`} className="assignment-row grade-row">
                      <span className="record-text"><span className="record-name">{g.title}</span><span className="record-meta">{g.class_name}</span></span>
                      <span><strong>{fmtPoints(g.score)}</strong> / {fmtPoints(g.total_points)}</span>
                    </Link>
                  </li>
                ))}
              </ul>
            </section>
          )}
          {classes.length > 0 && !list.length && <p className="muted">{plural(classes.length, 'class', 'classes')}, no assignments yet.</p>}
        </div>
        <div className="dash-side">
          <Classes classes={classes} open={open} onChanged={() => load()} />
          <Playground testRunning={list.some((a) => a.attempt?.active)} />
        </div>
      </div>
    </div>
  );
}
