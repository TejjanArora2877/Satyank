import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { ChevronLeft, FileText, Flag, PenLine, Play, Timer } from 'lucide-react';
import { isAbortError } from '../api';
import { Alert, FileDropzone, LoadingRow, PageHeader, SegmentedControl, formatDateTime } from '../components/ui';
import { VerdictChip } from '../coding/JudgmentView';
import ConfirmModal from '../components/ConfirmModal';
import { attemptApi, studentApi } from './studentApi';
import { deadlineText, fmtPoints, plural, stateOf } from './studentShared';
import { Countdown, FullscreenGate, enterFullscreen, rulesOf, useActivityLog } from './timed';

const FINISHED_TEXT = {
  submitted: 'You finished the test.',
  time_up: 'Your time ran out.',
  teacher: 'Your teacher ended your test.',
  closed: 'The test closed.',
};

// Before, during and after a timed test
function TimedPanel({ a, onChanged }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [confirm, setConfirm] = useState(false);
  const att = a.attempt;

  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      if (a.require_fullscreen) await enterFullscreen();
      await attemptApi.start(a.id);
      await onChanged();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  const finish = async () => {
    setBusy(true);
    setError(null);
    try {
      await attemptApi.finish(a.id);
      if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
      setConfirm(false);
      await onChanged();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  if (!att) {
    return (
      <section className="card stack timed-start">
        <h2 className="card-title"><Timer size={17} aria-hidden="true" /> Timed test · {a.duration_minutes} minutes · {plural(a.problem_count || 0, 'problem', 'problems')}</h2>
        {error && <Alert tone="danger">{error}</Alert>}
        <ul className="rules-list">{rulesOf(a).map((r) => <li key={r}>{r}</li>)}</ul>
        {a.can_start ? (
          <div className="submit-row">
            <span className="muted">The problems appear when you start.</span>
            <button type="button" className="btn btn-primary" disabled={busy} onClick={start}>
              <Play size={15} aria-hidden="true" /> {busy ? 'Starting…' : 'Start the test'}
            </button>
          </div>
        ) : <p className="muted">{a.window === 'upcoming' ? `You can start from ${formatDateTime(a.opens_at)}.` : 'This test can’t be started any more.'}</p>}
      </section>
    );
  }
  if (!att.active) {
    return <Alert tone="info">{FINISHED_TEXT[att.finish_reason] || 'Your test is over.'} The latest code in each problem was submitted for you.</Alert>;
  }
  return (
    <section className="card timed-bar">
      <Countdown attempt={att} onTimeUp={() => setTimeout(onChanged, 35000)} />
      <span className="muted">Your code saves as you type and is submitted for you when the time is up.</span>
      {error && <Alert tone="danger">{error}</Alert>}
      <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => setConfirm(true)}>
        <Flag size={14} aria-hidden="true" /> Finish the test
      </button>
      {confirm && (
        <ConfirmModal title="Finish the test now?" confirmLabel="Finish" busyLabel="Finishing…" icon={Flag} busy={busy}
                      onCancel={() => setConfirm(false)} onConfirm={finish}>
          The latest saved code in each problem is submitted, and you can’t change anything after this.
        </ConfirmModal>
      )}
    </section>
  );
}

function Problems({ a }) {
  const navigate = useNavigate();
  return (
    <section className="card">
      <h2 className="card-title">Problems</h2>
      <div className="table-container">
        <table className="data-table">
          <thead><tr><th>#</th><th>Problem</th><th className="num">Points</th><th>Your work</th></tr></thead>
          <tbody>
            {a.problems.map((p) => (
              <tr key={p.problem_id} className="clickable-row" onClick={() => navigate(`/a/${a.id}/p/${p.problem_id}`)}>
                <td className="mono">{p.key}</td>
                <td><Link to={`/a/${a.id}/p/${p.problem_id}`} onClick={(e) => e.stopPropagation()}>{p.title}</Link></td>
                <td className="num">{p.score != null ? <><strong>{fmtPoints(p.score)}</strong> / {fmtPoints(p.points)}</> : fmtPoints(p.points)}</td>
                <td>
                  {p.pending ? <span className="muted">Being judged…</span>
                    : p.submissions === 0 ? <span className="muted">Not submitted</span>
                      : <>{p.verdict ? <VerdictChip verdict={p.verdict} small /> : null} <span className="muted">{plural(p.submissions, 'submission', 'submissions')}{a.max_submissions ? ` of ${a.max_submissions}` : ''}</span></>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function WrittenResult({ a, submission }) {
  const [r, setR] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    const c = new AbortController();
    studentApi.writtenResult(a.id, submission.id, c.signal).then(setR).catch((err) => { if (!isAbortError(err)) setError(err.message); });
    return () => c.abort();
  }, [a.id, submission.id]);
  if (error) return <Alert tone="danger">{error}</Alert>;
  if (!r) return <LoadingRow>Loading your feedback…</LoadingRow>;
  if (!r.released) return <p className="muted">Graded. Your marks and feedback appear when your teacher releases the grades.</p>;
  const rows = r.questions?.length ? r.questions : null;
  return (
    <div className="stack written-result">
      <p>
        <strong>{fmtPoints(r.total_score)} / {fmtPoints(r.max_score)}</strong>
        {r.days_late > 0 && <span className="muted"> · {plural(r.days_late, 'day', 'days')} late, −{fmtPoints(r.penalty_pct)}%</span>}
      </p>
      {r.overall_feedback && <p className="pre-wrap">{r.overall_feedback}</p>}
      {rows ? rows.map((q) => (
        <div key={q.order} className="inset">
          <div className="flex-between"><strong>Question {q.order}</strong><span>{fmtPoints(q.awarded)} / {fmtPoints(q.max)}</span></div>
          <p className="muted pre-wrap">{q.text}</p>
          {q.feedback && <p className="pre-wrap">{q.feedback}</p>}
          {q.criteria.length > 1 && (
            <ul className="plain-list">{q.criteria.map((c) => <li key={c.name}><strong>{c.name}</strong> {fmtPoints(c.awarded)}/{fmtPoints(c.max)}{c.feedback ? ` · ${c.feedback}` : ''}</li>)}</ul>
          )}
        </div>
      )) : (
        <ul className="plain-list">{(r.criteria || []).map((c) => <li key={c.name}><strong>{c.name}</strong> {fmtPoints(c.awarded)}/{fmtPoints(c.max)}{c.feedback ? ` · ${c.feedback}` : ''}</li>)}</ul>
      )}
    </div>
  );
}

function Written({ a, onChanged }) {
  const [how, setHow] = useState('file');
  const [file, setFile] = useState(null);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [open, setOpen] = useState(null);
  const inputRef = useRef(null);
  const used = a.submissions.filter((s) => s.status !== 'failed').length;
  const left = a.max_submissions ? a.max_submissions - used : null;
  const grading = a.submissions.some((s) => s.status === 'grading');

  const handIn = async () => {
    setBusy(true);
    setError(null);
    try {
      await studentApi.handIn(a.id, how === 'file' ? { file } : { text });
      setFile(null);
      setText('');
      if (inputRef.current) inputRef.current.value = '';
      onChanged();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      {a.questions?.length > 0 && (
        <section className="card">
          <h2 className="card-title">Questions</h2>
          <ol className="question-list">
            {a.questions.map((q) => (
              <li key={q.question_order}><span className="pre-wrap">{q.question_text}</span> <span className="muted">({plural(q.max_marks, 'mark', 'marks')})</span></li>
            ))}
          </ol>
        </section>
      )}
      {a.accepts_work && (left == null || left > 0) && (
        <section className="card stack">
          <div className="flex-between">
            <h2 className="card-title">Hand in your answer</h2>
            <SegmentedControl label="How" value={how} onChange={setHow}
                              options={[{ value: 'file', label: 'Upload a file', icon: FileText }, { value: 'text', label: 'Type it', icon: PenLine }]} />
          </div>
          {error && <Alert tone="danger">{error}</Alert>}
          {how === 'file' ? (
            <FileDropzone accept=".pdf,.docx,.txt" file={file} onFile={setFile} disabled={busy} inputRef={inputRef}
                          hint="Your answers for every question, in one file." />
          ) : (
            <textarea className="form-textarea" rows={10} value={text} maxLength={200000} aria-label="Your answer"
                      placeholder="Answer each question, numbered as above." onChange={(e) => setText(e.target.value)} />
          )}
          <div className="submit-row">
            <span className="muted">{left != null ? `${plural(left, 'hand-in', 'hand-ins')} left` : ''}</span>
            <button type="button" className="btn btn-primary" onClick={handIn}
                    disabled={busy || grading || (how === 'file' ? !file : !text.trim())}>
              {busy ? 'Handing in…' : grading ? 'Wait for the grading' : 'Hand in'}
            </button>
          </div>
        </section>
      )}
      {a.submissions.length > 0 && (
        <section className="card">
          <h2 className="card-title">What you handed in</h2>
          <ul className="plain-list handin-list">
            {a.submissions.map((s) => (
              <li key={s.id}>
                <div className="flex-between">
                  <span>
                    <strong>{s.filename}</strong> <span className="muted">· {formatDateTime(s.submitted_at)}</span>
                    {s.days_late > 0 && <span className="muted"> · {plural(s.days_late, 'day', 'days')} late</span>}
                    {a.chosen_submission_id === s.id && a.submissions.length > 1 && <span className="badge badge-primary">Counts</span>}
                  </span>
                  <span>
                    {s.status === 'grading' && <span className="muted">Being graded…</span>}
                    {s.status === 'failed' && <span className="text-danger">{s.message || 'Couldn’t be graded'}</span>}
                    {s.status === 'graded' && (
                      <button type="button" className="btn btn-ghost btn-sm" aria-expanded={open === s.id} onClick={() => setOpen(open === s.id ? null : s.id)}>
                        {s.total_score != null ? `${fmtPoints(s.total_score)} / ${fmtPoints(s.max_score)} · ` : ''}{open === s.id ? 'Hide feedback' : 'Feedback'}
                      </button>
                    )}
                  </span>
                </div>
                {open === s.id && <WrittenResult a={a} submission={s} />}
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}

// The activity log and full-screen reminder while the attempt runs
function TimedWatch({ a }) {
  const active = Boolean(a.attempt?.active);
  useActivityLog(a.id, active && a.log_activity);
  return <FullscreenGate enabled={active && a.require_fullscreen} />;
}

export default function AssignmentPage() {
  const { aid } = useParams();
  const [a, setA] = useState(null);
  const [error, setError] = useState(null);
  const load = useCallback((signal) => studentApi.assignment(aid, signal).then(setA)
    .catch((err) => { if (!isAbortError(err)) setError(err.message); }), [aid]);
  useEffect(() => {
    const c = new AbortController();
    load(c.signal);
    return () => c.abort();
  }, [load]);
  const waiting = a && (a.submissions?.some((s) => s.status === 'grading') || a.problems?.some((p) => p.pending));
  useEffect(() => {
    if (!waiting) return undefined;
    const t = setInterval(() => load(), 4000);
    return () => clearInterval(t);
  }, [waiting, load]);

  if (error) return <Alert tone="danger">{error}</Alert>;
  if (!a) return <LoadingRow>Loading the assignment…</LoadingRow>;
  const state = stateOf(a);
  const timed = a.mode === 'timed';
  return (
    <div>
      <Link to="/assignments" className="back-link"><ChevronLeft size={15} aria-hidden="true" /> Assignments</Link>
      <PageHeader title={a.title} subtitle={`${a.class_name} · ${deadlineText(a)}`}
                  actions={<span className={`badge ${state.tone}`}>{state.label}</span>} />
      {a.score != null && (
        <Alert tone="success">Your grade: <strong>{fmtPoints(a.score)} / {fmtPoints(a.total_points)}</strong></Alert>
      )}
      {a.window === 'upcoming' && <Alert tone="info">This assignment opens {formatDateTime(a.opens_at)}.</Alert>}
      {!timed && !a.accepts_work && a.window !== 'upcoming' && <Alert tone="info">This assignment is closed: you can look at your work, but not hand in more.</Alert>}
      {a.instructions && <section className="card"><p className="pre-wrap">{a.instructions}</p></section>}
      {timed && <TimedPanel a={a} onChanged={() => load()} />}
      {timed && <TimedWatch a={a} />}
      {a.kind === 'coding' ? (a.problems.length > 0 && <Problems a={a} />) : (a.window !== 'upcoming' && <Written a={a} onChanged={() => load()} />)}
    </div>
  );
}
