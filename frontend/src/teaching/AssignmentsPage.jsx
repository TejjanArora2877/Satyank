import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { ClipboardList, Code2, Download, FileText, Plus, Send, Timer, Trash2, TriangleAlert, Undo2, X } from 'lucide-react';
import { api, isAbortError } from '../api';
import ConfirmModal from '../components/ConfirmModal';
import { Alert, EmptyState, LoadingRow, PageHeader, SegmentedControl, formatDateTime } from '../components/ui';
import Tabs from '../coding/Tabs';
import SimilarityTab from '../coding/SimilarityTab';
import JudgmentView, { VerdictChip } from '../coding/JudgmentView';
import { codingApi } from '../coding/codingApi';
import { useJudgment } from '../coding/useJudgment';
import { useLanguages } from '../coding/useLanguages';
import { classesApi } from './classesApi';
import { EVENT_LABELS, FEEDBACK_OPTIONS, RELEASE_OPTIONS, assignmentsApi, fromLocalInput, toLocalInput } from './assignmentsApi';

const STATUS_BADGE = {
  draft: { label: 'Draft', tone: 'badge-neutral' },
  published: { label: 'Published', tone: 'badge-success' },
  archived: { label: 'Archived', tone: 'badge-neutral' },
};

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const fmtPoints = (n) => (n == null ? '' : Number(n.toFixed(2)).toString());

function dueText(a) {
  if (a.mode === 'timed') {
    const length = a.duration_minutes ? `Timed test, ${a.duration_minutes} min` : 'Timed test';
    return a.closes_at ? `${length} · finish by ${formatDateTime(a.closes_at)}` : length;
  }
  if (a.due_at) return `Due ${formatDateTime(a.due_at)}`;
  if (a.closes_at) return `Closes ${formatDateTime(a.closes_at)}`;
  return 'No due date';
}

// The assessments a new assignment can use: code assessments or written ones
function useAssessments(kind) {
  const [items, setItems] = useState(null);
  useEffect(() => {
    const c = new AbortController();
    setItems(null);
    const load = kind === 'coding'
      ? codingApi.assessments(c.signal).then((list) => list.map((x) => ({ id: x.id, title: x.title, detail: plural(x.problems?.length ?? 0, 'problem', 'problems') })))
      : api.getAssessments(c.signal).then((r) => (r.assessments || r).map((x) => ({ id: x.id, title: x.title, detail: `${fmtPoints(x.total_marks)} marks` })));
    load.then(setItems).catch((err) => { if (!isAbortError(err)) setItems([]); });
    return () => c.abort();
  }, [kind]);
  return items;
}

function NewAssignment({ classes, onCreated, onCancel }) {
  const [classId, setClassId] = useState(classes[0]?.id || '');
  const [kind, setKind] = useState('coding');
  const [title, setTitle] = useState('');
  const [assessmentId, setAssessmentId] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const assessments = useAssessments(kind);
  useEffect(() => { setAssessmentId(''); }, [kind]);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body = { class_id: classId, kind, title: title.trim() };
      body[kind === 'coding' ? 'code_assessment_id' : 'written_assessment_id'] = assessmentId || null;
      onCreated(await assignmentsApi.create(body));
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  };

  if (!classes.length) {
    return (
      <section className="card">
        <EmptyState icon={ClipboardList} title="Make a class first">Assignments are set for a class: create one under Classes and add its students.</EmptyState>
      </section>
    );
  }
  return (
    <section className="card detail-card">
      <div className="detail-head"><div><h2 className="detail-title">New assignment</h2>
        <p className="detail-sub">It starts as a draft: students see it once you publish it.</p></div></div>
      <form className="detail-body narrow-form" onSubmit={submit}>
        {error && <Alert tone="danger">{error}</Alert>}
        <div className="form-group">
          <label className="form-label" htmlFor="na-class">Class</label>
          <select id="na-class" className="form-select" value={classId} onChange={(e) => setClassId(e.target.value)}>
            {classes.map((c) => <option key={c.id} value={c.id}>{c.name}{c.section ? ` (${c.section})` : ''}</option>)}
          </select>
        </div>
        <div className="form-group">
          <span className="form-label" id="na-kind">Work</span>
          <SegmentedControl label="Kind of work" value={kind} onChange={setKind} options={[
            { value: 'coding', label: 'Coding', icon: Code2 }, { value: 'written', label: 'Written', icon: FileText }]} />
          <p className="form-hint">
            {kind === 'coding' ? 'Students solve the problems of a code assessment in Satyank’s editor.'
              : 'Students hand in a file or type their answer; Satyank grades it with the written assessment’s rubric.'}
          </p>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="na-title">Title</label>
          <input id="na-title" className="form-input" value={title} maxLength={200} required placeholder="Week 3: arrays"
                 onChange={(e) => setTitle(e.target.value)} />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="na-assessment">{kind === 'coding' ? 'Code assessment' : 'Written assessment'}</label>
          {!assessments ? <LoadingRow>Loading…</LoadingRow> : (
            <select id="na-assessment" className="form-select" value={assessmentId} onChange={(e) => setAssessmentId(e.target.value)}>
              <option value="">Choose later</option>
              {assessments.map((x) => <option key={x.id} value={x.id}>{x.title} · {x.detail}</option>)}
            </select>
          )}
        </div>
        <div className="submit-row">
          <button type="button" className="btn btn-secondary" onClick={onCancel}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy || !title.trim() || !classId}>{busy ? 'Creating…' : 'Create assignment'}</button>
        </div>
      </form>
    </section>
  );
}

function settingsOf(a) {
  return {
    title: a.title, instructions: a.instructions || '',
    assessment: (a.kind === 'coding' ? a.code_assessment_id : a.written_assessment_id) || '',
    opens_at: toLocalInput(a.opens_at), due_at: toLocalInput(a.due_at), closes_at: toLocalInput(a.closes_at),
    late_penalty_pct: a.late_penalty_pct, late_penalty_cap_pct: a.late_penalty_cap_pct,
    max_submissions: a.max_submissions, score_rule: a.score_rule, feedback_policy: a.feedback_policy,
    release_policy: a.release_policy, languages: a.languages || [],
    mode: a.mode || 'homework', duration_minutes: a.duration_minutes || '',
    block_paste: Boolean(a.block_paste), require_fullscreen: Boolean(a.require_fullscreen), log_activity: a.log_activity !== false,
  };
}

function Settings({ a, onSaved }) {
  const [form, setForm] = useState(() => settingsOf(a));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [saved, setSaved] = useState(false);
  const assessments = useAssessments(a.kind);
  const { languages } = useLanguages();
  const set = (k) => (v) => { setForm((f) => ({ ...f, [k]: v })); setSaved(false); };
  const editable = a.can_manage;
  const timed = form.mode === 'timed';
  const late = !timed && Boolean(form.closes_at && form.due_at && form.closes_at > form.due_at);

  const save = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body = {
        title: form.title.trim(), instructions: form.instructions,
        opens_at: fromLocalInput(form.opens_at), due_at: timed ? null : fromLocalInput(form.due_at), closes_at: fromLocalInput(form.closes_at),
        late_penalty_pct: Number(form.late_penalty_pct) || 0, late_penalty_cap_pct: Number(form.late_penalty_cap_pct) || 0,
        max_submissions: parseInt(form.max_submissions, 10) || 0, score_rule: form.score_rule,
        feedback_policy: form.feedback_policy, release_policy: form.release_policy,
      };
      body[a.kind === 'coding' ? 'code_assessment_id' : 'written_assessment_id'] = form.assessment || null;
      if (a.kind === 'coding') {
        Object.assign(body, {
          languages: form.languages, mode: form.mode, block_paste: form.block_paste,
          require_fullscreen: form.require_fullscreen, log_activity: form.log_activity,
        });
        body.duration_minutes = form.duration_minutes === '' ? null : parseInt(form.duration_minutes, 10);
      }
      onSaved(await assignmentsApi.update(a.id, body));
      setSaved(true);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const feedbackHint = FEEDBACK_OPTIONS.find((o) => o.value === form.feedback_policy)?.hint;
  const codeLanguages = (languages || []).filter((l) => l.family !== 'sql');
  return (
    <form className="stack assignment-settings" onSubmit={save}>
      {error && <Alert tone="danger">{error}</Alert>}
      {!editable && <Alert tone="info">Only the teacher who set this assignment or the class’s owner can change it.</Alert>}
      <fieldset className="plain-fieldset" disabled={!editable}>
        <div className="form-group">
          <label className="form-label" htmlFor="as-title">Title</label>
          <input id="as-title" className="form-input" value={form.title} maxLength={200} onChange={(e) => set('title')(e.target.value)} />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="as-assessment">{a.kind === 'coding' ? 'Code assessment' : 'Written assessment'}</label>
          {!assessments ? <LoadingRow>Loading…</LoadingRow> : (
            <select id="as-assessment" className="form-select" value={form.assessment} onChange={(e) => set('assessment')(e.target.value)}>
              <option value="">None yet</option>
              {assessments.map((x) => <option key={x.id} value={x.id}>{x.title} · {x.detail}</option>)}
            </select>
          )}
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="as-instructions">Instructions for students (optional)</label>
          <textarea id="as-instructions" className="form-textarea" rows={3} value={form.instructions} maxLength={20000}
                    onChange={(e) => set('instructions')(e.target.value)} />
        </div>

        {a.kind === 'coding' && (
          <>
            <h3 className="section-title">How students take it</h3>
            <div className="form-group">
              <SegmentedControl label="How students take it" value={form.mode} onChange={set('mode')} options={[
                { value: 'homework', label: 'Homework' }, { value: 'timed', label: 'Timed test', icon: Timer }]} />
              <p className="form-hint">
                {timed ? 'Each student starts when ready and gets the same time; when it runs out, their latest code is submitted for them.'
                  : 'Students work at their own pace until the due date.'}
              </p>
            </div>
            {timed && (
              <div className="form-grid-3">
                <div className="form-group">
                  <label className="form-label" htmlFor="as-duration">Time allowed (minutes)</label>
                  <input id="as-duration" type="number" min="1" max="600" className="form-input" value={form.duration_minutes}
                         onChange={(e) => set('duration_minutes')(e.target.value)} />
                </div>
              </div>
            )}
            <div className="stack-sm">
              <label className="check-row">
                <input type="checkbox" checked={form.block_paste} onChange={(e) => set('block_paste')(e.target.checked)} />
                Block pasting from outside the editor
              </label>
              {timed && (
                <label className="check-row">
                  <input type="checkbox" checked={form.require_fullscreen} onChange={(e) => set('require_fullscreen')(e.target.checked)} />
                  Ask students to stay in full screen
                </label>
              )}
              <label className="check-row">
                <input type="checkbox" checked={form.log_activity} onChange={(e) => set('log_activity')(e.target.checked)} />
                Keep an activity log (leaving the tab, pastes, leaving full screen)
              </label>
              <p className="form-hint">The log is for you to look at; Satyank never takes marks off for it. Students are told what is logged.</p>
            </div>
          </>
        )}

        <h3 className="section-title">Dates</h3>
        <div className="form-grid-3">
          <div className="form-group">
            <label className="form-label" htmlFor="as-opens">{timed ? 'Can start from' : 'Opens'}</label>
            <input id="as-opens" type="datetime-local" className="form-input" value={form.opens_at} onChange={(e) => set('opens_at')(e.target.value)} />
          </div>
          {!timed && (
            <div className="form-group">
              <label className="form-label" htmlFor="as-due">Due</label>
              <input id="as-due" type="datetime-local" className="form-input" value={form.due_at} onChange={(e) => set('due_at')(e.target.value)} />
            </div>
          )}
          <div className="form-group">
            <label className="form-label" htmlFor="as-closes">{timed ? 'Must finish by' : 'Late work until'}</label>
            <input id="as-closes" type="datetime-local" className="form-input" value={form.closes_at} onChange={(e) => set('closes_at')(e.target.value)} />
          </div>
        </div>
        <p className="form-hint">
          {timed ? (form.closes_at ? 'A student who starts late gets less time: everyone finishes by this time.' : 'Without a finish time, students can start until you archive the test.')
            : !form.due_at && !form.closes_at ? 'Without dates, students can hand in work until you archive the assignment.'
            : late ? 'Work after the due date is accepted with the penalty below.' : 'Nothing is accepted after the due date.'}
        </p>
        {late && (
          <div className="form-grid-3">
            <div className="form-group">
              <label className="form-label" htmlFor="as-penalty">Penalty per day late (%)</label>
              <input id="as-penalty" type="number" min="0" max="100" step="1" className="form-input" value={form.late_penalty_pct}
                     onChange={(e) => set('late_penalty_pct')(e.target.value)} />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="as-cap">Most taken off (%)</label>
              <input id="as-cap" type="number" min="0" max="100" step="1" className="form-input" value={form.late_penalty_cap_pct}
                     onChange={(e) => set('late_penalty_cap_pct')(e.target.value)} />
            </div>
          </div>
        )}

        <h3 className="section-title">Grading</h3>
        <div className="form-grid-3">
          <div className="form-group">
            <label className="form-label" htmlFor="as-max">Submissions allowed{a.kind === 'coding' ? ' per problem' : ''}</label>
            <input id="as-max" type="number" min="0" max="1000" className="form-input" value={form.max_submissions}
                   onChange={(e) => set('max_submissions')(e.target.value)} />
            <p className="form-hint">0 means no limit. Judge errors don’t count.</p>
          </div>
          <div className="form-group">
            <span className="form-label">Score that counts</span>
            <SegmentedControl label="Score that counts" value={form.score_rule} onChange={set('score_rule')}
                              options={[{ value: 'best', label: 'Best' }, { value: 'last', label: 'Last' }]} />
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="as-release">Students see grades</label>
            <select id="as-release" className="form-select" value={form.release_policy} onChange={(e) => set('release_policy')(e.target.value)}>
              {RELEASE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
          </div>
        </div>
        {a.kind === 'coding' && (
          <>
            <div className="form-group">
              <label className="form-label" htmlFor="as-feedback">After Submit, students see</label>
              <select id="as-feedback" className="form-select" value={form.feedback_policy} onChange={(e) => set('feedback_policy')(e.target.value)}>
                {FEEDBACK_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
              <p className={`form-hint${form.feedback_policy === 'first_failing' ? ' text-warning' : ''}`}>{feedbackHint} Sample tests are always shown in full.</p>
            </div>
            <div className="form-group">
              <span className="form-label">Languages</span>
              <div className="check-grid">
                {codeLanguages.map((l) => (
                  <label key={l.id} className="check-row">
                    <input type="checkbox" checked={form.languages.includes(l.id)}
                           onChange={(e) => set('languages')(e.target.checked ? [...form.languages, l.id] : form.languages.filter((x) => x !== l.id))} />
                    {l.name}
                  </label>
                ))}
              </div>
              <p className="form-hint">{form.languages.length ? 'Only these, where a problem allows them.' : 'None ticked: every language each problem allows.'}</p>
            </div>
          </>
        )}
      </fieldset>
      {editable && (
        <div className="submit-row">
          {saved && <span className="muted">Saved.</span>}
          <button type="submit" className="btn btn-primary" disabled={busy || !form.title.trim()}>{busy ? 'Saving…' : 'Save settings'}</button>
        </div>
      )}
    </form>
  );
}

function SubmissionResult({ judgmentId, problemId }) {
  const { judgment, error, pending } = useJudgment(judgmentId);
  return <JudgmentView judgment={judgment} error={error} pending={pending} problemId={problemId} compact />;
}

// One student's work on one column: what they handed in, and adjustments
function CellPanel({ a, student, column, onAdjusted, onClose }) {
  const [work, setWork] = useState(null);
  const [error, setError] = useState(null);
  const [open, setOpen] = useState(null);
  const [delta, setDelta] = useState('');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const cell = student.cells[column.problem_id];

  useEffect(() => {
    const c = new AbortController();
    assignmentsApi.studentWork(a.id, student.user_id, c.signal).then((w) => {
      const items = w.items.filter((i) => (a.kind === 'coding' ? i.problem_id === column.problem_id : true));
      setWork(items);
      const chosen = cell?.chosen?.submission_id;
      setOpen(items.find((i) => i.id === chosen)?.id || items[0]?.id || null);
    }).catch((err) => { if (!isAbortError(err)) setError(err.message); });
    return () => c.abort();
  }, [a.id, a.kind, student.user_id, column.problem_id]); // eslint-disable-line react-hooks/exhaustive-deps

  const adjust = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onAdjusted(await assignmentsApi.adjust(a.id, { user_id: student.user_id, problem_id: column.problem_id, delta: Number(delta), reason }));
      setDelta('');
      setReason('');
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const opened = work?.find((i) => i.id === open);
  return (
    <section className="inset cell-panel" aria-label={`${student.name}'s work`}>
      <div className="flex-between">
        <h3 className="section-title">{student.name}{column.key ? ` · ${column.key}: ${column.title}` : ''}</h3>
        <button type="button" className="btn btn-ghost btn-sm btn-icon" aria-label="Close" onClick={onClose}><X size={15} aria-hidden="true" /></button>
      </div>
      {error && <Alert tone="danger">{error}</Alert>}
      {!work ? <LoadingRow>Loading…</LoadingRow> : work.length === 0 ? <p className="muted">Nothing handed in.</p> : (
        <div className="table-container">
          <table className="data-table compact-table">
            <thead><tr><th>Handed in</th><th>{a.kind === 'coding' ? 'Language' : 'File'}</th><th>Result</th></tr></thead>
            <tbody>
              {work.map((i) => (
                <tr key={i.id} className={i.id === open ? 'selected' : ''}>
                  <td>
                    <button type="button" className="link-button" onClick={() => setOpen(i.id)}>{formatDateTime(i.created_at || i.submitted_at)}</button>
                    {i.days_late > 0 && <div className="cell-sub">{plural(i.days_late, 'day', 'days')} late, −{fmtPoints(i.penalty_pct)}%</div>}
                    {cell?.chosen?.submission_id === i.id && <div className="cell-sub">Counts for the grade</div>}
                  </td>
                  <td>{a.kind === 'coding' ? i.language : i.filename}</td>
                  <td>
                    {a.kind === 'coding'
                      ? (i.verdict ? <><VerdictChip verdict={i.verdict} small /> <span className="muted">{i.score != null && i.max_score ? `${fmtPoints((i.score / i.max_score) * column.points)}/${fmtPoints(column.points)}` : ''}</span></> : <span className="muted">{i.status}</span>)
                      : (i.status === 'graded' ? `${fmtPoints(i.total_score)}/${fmtPoints(i.max_score)}` : <span className="muted">{i.status === 'grading' ? 'Grading…' : i.message || 'Failed'}</span>)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {opened && a.kind === 'coding' && opened.judgment_id && <SubmissionResult judgmentId={opened.judgment_id} problemId={column.problem_id} />}
      {opened && a.kind === 'written' && opened.record_id && (
        <p className="muted">Open Results &amp; review to read the full grading of this hand-in.</p>
      )}
      {cell?.adjustments?.length > 0 && (
        <ul className="plain-list">
          {cell.adjustments.map((x) => <li key={x.id}><strong>{x.delta > 0 ? '+' : ''}{fmtPoints(x.delta)}</strong> {x.reason} <span className="muted">· {formatDateTime(x.created_at)}</span></li>)}
        </ul>
      )}
      {a.can_manage && (
        <form className="inline-form" onSubmit={adjust}>
          <input className="form-input adjust-points" type="number" step="0.5" aria-label="Points to add (negative to take away)" placeholder="±points"
                 value={delta} onChange={(e) => setDelta(e.target.value)} />
          <input className="form-input" aria-label="Reason" placeholder="Reason (kept with the grade)" maxLength={500}
                 value={reason} onChange={(e) => setReason(e.target.value)} />
          <button type="submit" className="btn btn-secondary btn-sm" disabled={busy || !Number(delta) || !reason.trim()}>Adjust</button>
        </form>
      )}
    </section>
  );
}

function Gradebook({ a }) {
  const [book, setBook] = useState(null);
  const [error, setError] = useState(null);
  const [open, setOpen] = useState(null); // { userId, problemId }

  const load = useCallback((signal) => assignmentsApi.gradebook(a.id, signal).then(setBook)
    .catch((err) => { if (!isAbortError(err)) setError(err.message); }), [a.id]);
  useEffect(() => {
    const c = new AbortController();
    load(c.signal);
    return () => c.abort();
  }, [load]);
  // Keep pending work moving
  const pending = book?.students.some((s) => Object.values(s.cells).some((c) => c.pending));
  useEffect(() => {
    if (!pending) return undefined;
    const t = setInterval(() => load(), 4000);
    return () => clearInterval(t);
  }, [pending, load]);

  if (error) return <Alert tone="danger">{error}</Alert>;
  if (!book) return <LoadingRow>Loading the gradebook…</LoadingRow>;
  const cols = book.assignment.columns;
  if (!cols.length) return <p className="muted">Choose an assessment in the settings first.</p>;
  const submitted = book.students.filter((s) => s.submitted).length;
  const openStudent = open && book.students.find((s) => s.user_id === open.userId);
  const openColumn = open && cols.find((c) => c.problem_id === open.problemId);

  return (
    <div className="stack">
      <div className="flex-between">
        <p className="muted">{submitted} of {plural(book.students.length, 'student has', 'students have')} handed in work · out of {fmtPoints(book.total_points)} points</p>
        <a className="btn btn-secondary btn-sm" href={assignmentsApi.csvUrl(a.id)} download><Download size={14} aria-hidden="true" /> Export CSV</a>
      </div>
      {book.students.length === 0 ? <p className="muted">The class has no students yet.</p> : (
        <div className="table-container">
          <table className="data-table compact-table gradebook">
            <thead>
              <tr>
                <th>Roll</th><th>Student</th>
                {cols.map((c) => <th key={c.problem_id} className="num" title={c.title}>{c.key || 'Score'} <span className="muted">/{fmtPoints(c.points)}</span></th>)}
                {cols.length > 1 && <th className="num">Total</th>}
              </tr>
            </thead>
            <tbody>
              {book.students.map((s) => (
                <tr key={s.user_id}>
                  <td className="mono">{s.roll_no}</td>
                  <td>{s.name}{s.left && <div className="cell-sub">No longer in the class</div>}</td>
                  {cols.map((c) => {
                    const cell = s.cells[c.problem_id];
                    const isOpen = open?.userId === s.user_id && open?.problemId === c.problem_id;
                    return (
                      <td key={c.problem_id} className="num">
                        <button type="button" className={`grade-cell${isOpen ? ' selected' : ''}`} disabled={!cell}
                                onClick={() => setOpen(isOpen ? null : { userId: s.user_id, problemId: c.problem_id })}
                                aria-label={`${s.name}, ${c.key || 'score'}: ${cell?.points != null ? fmtPoints(cell.points) : 'nothing yet'}`}>
                          {!cell ? <span className="muted">—</span> : cell.pending && cell.points == null ? <span className="muted">…</span> : fmtPoints(cell.points ?? 0)}
                          {cell?.chosen?.days_late > 0 && <span className="late-mark" title={`${plural(cell.chosen.days_late, 'day', 'days')} late`}>late</span>}
                          {cell?.adjustments?.length > 0 && <span className="late-mark" title="Adjusted">±</span>}
                        </button>
                      </td>
                    );
                  })}
                  {cols.length > 1 && <td className="num"><strong>{s.submitted ? fmtPoints(s.total) : ''}</strong></td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {openStudent && openColumn && (
        <CellPanel key={`${open.userId}-${open.problemId}`} a={book.assignment} student={openStudent} column={openColumn}
                   onAdjusted={setBook} onClose={() => setOpen(null)} />
      )}
    </div>
  );
}

const STATE_TEXT = { not_started: 'Not started', active: 'Working', finished: 'Finished' };
const FINISH_TEXT = { submitted: 'handed in', time_up: 'time ran out', teacher: 'ended by a teacher', closed: 'test closed' };
const FLAG_TEXT = {
  tab_hidden: 'left the tab', window_blur: 'left the window', fullscreen_exit: 'left full screen',
  paste: 'pasted', paste_blocked: 'paste blocked', drop_blocked: 'drop blocked', large_insert: 'large insertion',
};

function mmss(seconds) {
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const pad = (n) => String(n).padStart(2, '0');
  return h ? `${h}:${pad(m)}:${pad(s % 60)}` : `${m}:${pad(s % 60)}`;
}

function eventDetail(e) {
  const d = e.detail || {};
  const parts = [];
  if (d.chars) parts.push(`${d.chars} characters`);
  if (d.seconds) parts.push(`for ${mmss(d.seconds)}`);
  if (d.minutes) parts.push(`${d.minutes} min`);
  if (d.reason) parts.push(FINISH_TEXT[d.reason] || d.reason);
  if (d.problems) parts.push(`${d.problems} ${d.problems === 1 ? 'problem' : 'problems'}`);
  return parts.join(', ');
}

function Timeline({ a, student, onClose }) {
  const [events, setEvents] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    const c = new AbortController();
    const load = () => assignmentsApi.events(a.id, student.user_id, c.signal).then(setEvents)
      .catch((err) => { if (!isAbortError(err)) setError(err.message); });
    load();
    const t = student.state === 'active' ? setInterval(load, 10000) : null;
    return () => { c.abort(); if (t) clearInterval(t); };
  }, [a.id, student.user_id, student.state]);
  return (
    <section className="inset cell-panel" aria-label={`${student.name}'s activity`}>
      <div className="flex-between">
        <h3 className="section-title">{student.name}: activity</h3>
        <button type="button" className="btn btn-ghost btn-sm btn-icon" aria-label="Close" onClick={onClose}><X size={15} aria-hidden="true" /></button>
      </div>
      {error && <Alert tone="danger">{error}</Alert>}
      {!events ? <LoadingRow>Loading…</LoadingRow> : events.length === 0 ? <p className="muted">Nothing yet.</p> : (
        <ol className="timeline">
          {events.map((e, i) => (
            <li key={i} className={`timeline-item${FLAG_TEXT[e.kind] ? ' flagged' : ''}`}>
              <span className="timeline-time mono">{new Date(e.at).toLocaleTimeString()}</span>
              <span>{EVENT_LABELS[e.kind] || e.kind}{eventDetail(e) ? <span className="muted"> · {eventDetail(e)}</span> : null}</span>
            </li>
          ))}
        </ol>
      )}
      <p className="form-hint">Leaving the tab can be innocent (a notification, a second screen). Ask the student before you act on it.</p>
    </section>
  );
}

function LiveMonitor({ a }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(null);
  const [open, setOpen] = useState(null);
  const [confirmEnd, setConfirmEnd] = useState(null);
  const [offset, setOffset] = useState(0); // server clock − this computer's
  const [, tick] = useState(0);

  const load = useCallback((signal) => assignmentsApi.attempts(a.id, signal).then((d) => {
    setData(d);
    setOffset(new Date(d.server_now).getTime() - Date.now());
    setError(null);
  }).catch((err) => { if (!isAbortError(err)) setError(err.message); }), [a.id]);
  useEffect(() => {
    const c = new AbortController();
    load(c.signal);
    const t = setInterval(() => load(c.signal), 5000);
    const s = setInterval(() => tick((n) => n + 1), 1000);
    return () => { c.abort(); clearInterval(t); clearInterval(s); };
  }, [load]);

  const act = async (userId, fn) => {
    setBusy(userId);
    try {
      const d = await fn();
      if (d?.students) setData(d);
      else await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(null);
    }
  };

  if (!data) return error ? <Alert tone="danger">{error}</Alert> : <LoadingRow>Loading…</LoadingRow>;
  const now = Date.now() + offset;
  const counts = data.students.reduce((m, s) => ({ ...m, [s.state]: (m[s.state] || 0) + 1 }), {});
  const openStudent = open && data.students.find((s) => s.user_id === open);
  return (
    <div className="stack">
      {error && <Alert tone="danger">{error}</Alert>}
      <p className="muted" aria-live="polite">
        {counts.active || 0} working · {counts.finished || 0} finished · {counts.not_started || 0} not started
        {data.assignment.duration_minutes ? ` · ${data.assignment.duration_minutes} minutes each` : ''}
      </p>
      {data.students.length === 0 ? <p className="muted">The class has no students yet.</p> : (
        <div className="table-container">
          <table className="data-table compact-table live-table">
            <thead>
              <tr><th>Roll</th><th>Student</th><th>State</th><th className="num">Handed in</th><th><span className="visually-hidden">Actions</span></th></tr>
            </thead>
            <tbody>
              {data.students.map((s) => {
                const att = s.attempt;
                const left = att && s.state === 'active' ? (new Date(att.ends_at).getTime() - now) / 1000 : null;
                const flags = Object.entries(s.flags || {});
                return (
                  <tr key={s.user_id} className={open === s.user_id ? 'selected' : undefined}>
                    <td className="mono">{s.roll_no}</td>
                    <td>
                      {s.name}
                      {flags.length > 0 && (
                        <div className="flag-list">{flags.map(([k, n]) => <span key={k} className="flag-chip">{FLAG_TEXT[k] || k} ×{n}</span>)}</div>
                      )}
                    </td>
                    <td>
                      <span className={`badge ${s.state === 'active' ? 'badge-primary' : s.state === 'finished' ? 'badge-success' : 'badge-neutral'}`}>{STATE_TEXT[s.state]}</span>
                      {s.state === 'finished' && att?.finish_reason && <div className="cell-sub">{FINISH_TEXT[att.finish_reason] || att.finish_reason}</div>}
                      {left != null && (
                        <div className={`cell-sub mono${left < 300 ? ' text-warning' : ''}`}>{left > 0 ? `${mmss(left)} left` : 'finishing'}</div>
                      )}
                      {att?.extra_minutes ? <div className="cell-sub">+{att.extra_minutes} min extra</div> : null}
                    </td>
                    <td className="num">{s.handed_in}/{data.assignment.parts}</td>
                    <td className="row-actions"><div className="live-actions">
                      {att && <button type="button" className="btn btn-ghost btn-sm" onClick={() => setOpen(open === s.user_id ? null : s.user_id)}>Activity</button>}
                      {att && a.can_manage && (
                        <button type="button" className="btn btn-ghost btn-sm" disabled={busy === s.user_id} title="Give 10 more minutes"
                                onClick={() => act(s.user_id, () => assignmentsApi.extraTime(a.id, s.user_id, 10))}>+10 min</button>
                      )}
                      {s.state === 'active' && a.can_manage && (
                        <button type="button" className="btn btn-ghost btn-sm" disabled={busy === s.user_id} onClick={() => setConfirmEnd(s)}>End</button>
                      )}
                    </div></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {openStudent && <Timeline key={openStudent.user_id} a={a} student={openStudent} onClose={() => setOpen(null)} />}
      {confirmEnd && (
        <ConfirmModal title={`End ${confirmEnd.name}’s test?`} confirmLabel="End the test" icon={TriangleAlert} busy={busy === confirmEnd.user_id}
                      onCancel={() => setConfirmEnd(null)}
                      onConfirm={() => act(confirmEnd.user_id, () => assignmentsApi.endAttempt(a.id, confirmEnd.user_id)).then(() => setConfirmEnd(null))}>
          Their latest code is submitted for them and they can’t change it any more. You can give extra time afterwards to let them carry on.
        </ConfirmModal>
      )}
    </div>
  );
}

function AssignmentDetail({ id, onChanged, onDeleted }) {
  const [a, setA] = useState(null);
  const [tab, setTab] = useState('settings');
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const similarityScope = useMemo(() => ({ assignment_id: id }), [id]);

  useEffect(() => {
    const c = new AbortController();
    assignmentsApi.get(id, c.signal).then((x) => {
      setA(x);
      if (x.status !== 'draft') setTab(x.mode === 'timed' && x.window === 'open' ? 'live' : 'grades');
    })
      .catch((err) => { if (!isAbortError(err)) setError(err.message); });
    return () => c.abort();
  }, [id]);

  const show = (x) => { setA(x); onChanged(x); };
  const act = async (fn) => {
    setBusy(true);
    setError(null);
    try {
      const res = await fn();
      if (res) show(res);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  if (error && !a) return <section className="card"><Alert tone="danger">{error}</Alert></section>;
  if (!a) return <section className="card"><LoadingRow>Loading the assignment…</LoadingRow></section>;
  const badge = STATUS_BADGE[a.status];
  const windowText = a.status !== 'published' ? '' : a.window === 'upcoming' ? ' · not open yet' : a.window === 'closed' ? ' · closed' : ' · open';
  return (
    <section className="card detail-card">
      <div className="detail-head">
        <div style={{ minWidth: 0 }}>
          <h2 className="detail-title">{a.title} <span className={`badge ${badge.tone}`}>{badge.label}</span></h2>
          <p className="detail-sub">
            {a.class_name} · {a.kind === 'coding' ? 'Coding' : 'Written'}{a.assessment_title ? `: ${a.assessment_title}` : ''} · {dueText(a)}{windowText}
          </p>
        </div>
        {a.can_manage && (
          <div className="page-actions">
            {a.status === 'draft' && (
              <button type="button" className="btn btn-primary btn-sm" disabled={busy} onClick={() => act(() => assignmentsApi.setStatus(id, 'published'))}>
                <Send size={14} aria-hidden="true" /> Publish
              </button>
            )}
            {a.status === 'published' && a.release_policy === 'manual' && (
              <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => act(() => assignmentsApi.release(id, !a.released_at))}>
                {a.released_at ? 'Hold back grades' : 'Release grades'}
              </button>
            )}
            {a.status === 'published' && (
              <button type="button" className="btn btn-ghost btn-sm" disabled={busy} title="Close it and keep the grades"
                      onClick={() => act(() => assignmentsApi.setStatus(id, 'archived'))}>Archive</button>
            )}
            {a.status === 'archived' && (
              <button type="button" className="btn btn-ghost btn-sm" disabled={busy} onClick={() => act(() => assignmentsApi.setStatus(id, 'published'))}>
                <Undo2 size={14} aria-hidden="true" /> Reopen
              </button>
            )}
            <button type="button" className="btn btn-ghost btn-sm btn-icon" aria-label="Delete the assignment" title="Delete the assignment" onClick={() => setConfirm(true)}>
              <Trash2 size={15} aria-hidden="true" />
            </button>
          </div>
        )}
      </div>
      <div className="detail-body stack">
        {error && <Alert tone="danger">{error}</Alert>}
        {a.status === 'published' && a.release_policy === 'manual' && !a.released_at && (
          <Alert tone="info">Students don’t see their points until you release the grades.</Alert>
        )}
        <Tabs label="Assignment" value={tab} onChange={setTab}
              tabs={[{ id: 'settings', label: 'Settings' },
                ...(a.mode === 'timed' && a.status !== 'draft' ? [{ id: 'live', label: 'Live' }] : []),
                { id: 'grades', label: 'Grades', badge: a.submitted || null },
                ...(a.kind === 'coding' && a.status !== 'draft' ? [{ id: 'similarity', label: 'Similarity' }] : [])]} />
        {tab === 'settings' ? <Settings key={a.id} a={a} onSaved={show} />
          : tab === 'live' ? <LiveMonitor a={a} />
            : tab === 'similarity' ? <SimilarityTab scope={similarityScope} problems={a.columns || []} />
              : <Gradebook a={a} />}
      </div>
      {confirm && (
        <ConfirmModal title={`Delete “${a.title}”?`} confirmLabel="Delete assignment" icon={TriangleAlert} busy={busy}
                      confirmText={a.submitted ? a.title : ''}
                      onCancel={() => setConfirm(false)}
                      onConfirm={() => act(async () => { await assignmentsApi.remove(id); onDeleted(id); return null; })}>
          {a.submitted
            ? `${plural(a.submitted, 'student has', 'students have')} handed in work. Their code and results for this assignment are deleted too. Grading records of written work stay in Results & review.`
            : 'Nobody has handed in work yet.'}
        </ConfirmModal>
      )}
    </section>
  );
}

export default function AssignmentsPage() {
  const [list, setList] = useState(null);
  const [classes, setClasses] = useState(null);
  const [classFilter, setClassFilter] = useState('');
  const [selected, setSelected] = useState(null);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState(null);

  const refresh = useCallback(async () => {
    try {
      setList(await assignmentsApi.list(classFilter || null));
    } catch (err) {
      setError(err.message);
    }
  }, [classFilter]);
  useEffect(() => { refresh(); }, [refresh]);
  useEffect(() => {
    classesApi.list(false).then(setClasses).catch((err) => setError(err.message));
  }, []);

  const onChanged = useCallback((x) => setList((l) => (l || []).map((y) => (y.id === x.id ? { ...y, ...x } : y))), []);
  const shown = useMemo(() => list || [], [list]);

  return (
    <div>
      <PageHeader title="Assignments" subtitle="Coding and written work for your classes, with deadlines and grades."
                  actions={<button type="button" className="btn btn-primary" disabled={!classes} onClick={() => { setCreating(true); setSelected(null); }}>
                    <Plus size={16} aria-hidden="true" /> New assignment</button>} />
      {error && <Alert tone="danger">{error}</Alert>}
      <div className="split">
        <aside className="card list-card" aria-label="Assignments">
          <div className="list-card-head">
            <label className="visually-hidden" htmlFor="as-filter">Class</label>
            <select id="as-filter" className="form-select form-select-sm" value={classFilter} onChange={(e) => setClassFilter(e.target.value)}>
              <option value="">Every class</option>
              {(classes || []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </div>
          <div className="list-scroll">
            {!list ? <LoadingRow>Loading…</LoadingRow> : shown.length === 0 ? (
              <EmptyState icon={ClipboardList} title="No assignments yet">Set one for a class: coding problems or written work.</EmptyState>
            ) : shown.map((x) => (
              <div key={x.id} className={`record-row${selected === x.id ? ' selected' : ''}`}>
                <button type="button" className="record-open" aria-current={selected === x.id ? 'true' : undefined}
                        onClick={() => { setSelected(x.id); setCreating(false); }}>
                  <span className="record-status idle">{x.kind === 'coding' ? <Code2 size={17} aria-hidden="true" /> : <FileText size={17} aria-hidden="true" />}</span>
                  <span className="record-text">
                    <span className="record-name">{x.title}</span>
                    <span className="record-meta">{x.class_name} · {STATUS_BADGE[x.status].label} · {dueText(x)}</span>
                  </span>
                </button>
              </div>
            ))}
          </div>
        </aside>
        {creating ? (
          <NewAssignment classes={classes || []} onCancel={() => setCreating(false)}
                         onCreated={async (x) => { await refresh(); setCreating(false); setSelected(x.id); }} />
        ) : selected ? (
          <AssignmentDetail key={selected} id={selected} onChanged={onChanged}
                            onDeleted={(id) => { setSelected(null); setList((l) => l.filter((y) => y.id !== id)); }} />
        ) : (
          <section className="card">
            <EmptyState icon={ClipboardList} title="Choose an assignment">
              Publish an assignment and its class’s students find it when they sign in. You choose when it opens and is due,
              how late work is marked, what students see after Submit and when they see their grades.
            </EmptyState>
          </section>
        )}
      </div>
    </div>
  );
}
