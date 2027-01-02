import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { FileCode2, Plus, RotateCcw, Send, Trash2, TriangleAlert, Upload } from 'lucide-react';
import { api, isAbortError } from '../api';
import { useAuth } from '../auth/AuthContext';
import ConfirmModal from '../components/ConfirmModal';
import { Alert, EmptyState, LoadingRow, PageHeader, SearchInput, formatDateTime } from '../components/ui';
import JudgmentView, { VerdictChip } from './JudgmentView';
import { codingApi } from './codingApi';
import Tabs from './Tabs';
import SimilarityTab from './SimilarityTab';
import { useJudgment, usePolling } from './useJudgment';

const fmt = (n) => (n == null ? '—' : Number(Number(n).toFixed(2)).toString());

// ─── Setup ───────────────────────────────────────────────────────────────────

function AssessmentSetup({ assessment, onSaved, onCancel }) {
  const [title, setTitle] = useState(assessment?.title || '');
  const [description, setDescription] = useState(assessment?.description || '');
  const [rule, setRule] = useState(assessment?.score_rule || 'best');
  const [items, setItems] = useState(() => (assessment?.problems || []).map((p) => ({ problem_id: p.problem_id, key: p.key, points: p.points, title: p.title })));
  const [bank, setBank] = useState(null);
  const [pick, setPick] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    codingApi.problems().then(setBank).catch((err) => setError(err.message));
  }, []);
  const ready = (bank || []).filter((p) => p.status === 'ready' && !items.some((i) => i.problem_id === p.id));

  const add = () => {
    const p = bank.find((x) => x.id === pick);
    if (!p) return;
    setItems([...items, { problem_id: p.id, key: String.fromCharCode(65 + items.length), points: 10, title: p.title }]);
    setPick('');
  };
  const set = (i, patch) => setItems(items.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  const move = (i, d) => {
    const next = [...items];
    [next[i], next[i + d]] = [next[i + d], next[i]];
    setItems(next);
  };

  const save = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const body = { title: title.trim(), description, score_rule: rule,
      problems: items.map(({ problem_id, key, points }) => ({ problem_id, key: key.trim() || null, points: Number(points) || 0 })) };
    try {
      onSaved(assessment ? await codingApi.updateAssessment(assessment.id, body) : await codingApi.createAssessment(body));
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="stack" onSubmit={save}>
      {error && <Alert tone="danger">{error}</Alert>}
      <div className="grid-2">
        <div className="form-group">
          <label className="form-label" htmlFor="as-title">Title</label>
          <input id="as-title" className="form-input" value={title} maxLength={200} required onChange={(e) => setTitle(e.target.value)} placeholder="Lab 3: arrays" />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="as-rule">When a student hands in more than once</label>
          <select id="as-rule" className="form-select" value={rule} onChange={(e) => setRule(e.target.value)}>
            <option value="best">Keep the best score</option>
            <option value="last">Keep the last one</option>
          </select>
        </div>
      </div>
      <div className="form-group">
        <label className="form-label" htmlFor="as-desc">Notes (optional)</label>
        <textarea id="as-desc" className="form-textarea" rows={2} value={description} onChange={(e) => setDescription(e.target.value)} />
      </div>
      <fieldset className="form-group">
        <legend className="form-label">Problems</legend>
        {items.length > 0 && (
          <div className="table-container">
            <table className="data-table compact-table">
              <thead><tr><th>Key</th><th>Problem</th><th>Points</th><th><span className="visually-hidden">Actions</span></th></tr></thead>
              <tbody>
                {items.map((it, i) => (
                  <tr key={it.problem_id}>
                    <td><input className="form-input key-input mono" aria-label={`Key for ${it.title}`} value={it.key} maxLength={8}
                               onChange={(e) => set(i, { key: e.target.value.replace(/[^A-Za-z0-9]/g, '') })} /></td>
                    <td>{it.title}</td>
                    <td><input className="form-input num-input" type="number" min="0" step="any" aria-label={`Points for ${it.title}`}
                               value={it.points} onChange={(e) => set(i, { points: e.target.value })} /></td>
                    <td className="row-actions">
                      <button type="button" className="btn btn-ghost btn-sm" disabled={i === 0} onClick={() => move(i, -1)} aria-label={`Move ${it.title} up`}>↑</button>
                      <button type="button" className="btn btn-ghost btn-sm" disabled={i === items.length - 1} onClick={() => move(i, 1)} aria-label={`Move ${it.title} down`}>↓</button>
                      <button type="button" className="btn btn-ghost btn-sm btn-icon" aria-label={`Remove ${it.title}`} onClick={() => setItems(items.filter((_, j) => j !== i))}>
                        <Trash2 size={14} aria-hidden="true" />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {!bank ? <LoadingRow>Loading the problem bank…</LoadingRow> : (
          <div className="inline-form">
            <select className="form-select" aria-label="Problem to add" value={pick} onChange={(e) => setPick(e.target.value)}>
              <option value="">{ready.length ? 'Choose a ready problem…' : 'No other ready problem: validate one under Coding problems'}</option>
              {ready.map((p) => <option key={p.id} value={p.id}>{p.title}</option>)}
            </select>
            <button type="button" className="btn btn-secondary" onClick={add} disabled={!pick}><Plus size={15} aria-hidden="true" /> Add</button>
          </div>
        )}
        <p className="form-hint">Students' files are matched by key: <code>roll42_A.py</code> or <code>roll42/A.py</code> is problem A for student roll42. With one problem, any file counts.</p>
      </fieldset>
      <div className="submit-row">
        {onCancel && <button type="button" className="btn btn-secondary" onClick={onCancel}>Cancel</button>}
        <button type="submit" className="btn btn-primary" disabled={busy || !title.trim()}>{busy ? 'Saving…' : assessment ? 'Save changes' : 'Create assessment'}</button>
      </div>
    </form>
  );
}

// ─── Grading ─────────────────────────────────────────────────────────────────

function AssignForm({ item, assessment, onAssigned }) {
  const [student, setStudent] = useState(item.student_name || '');
  const [problem, setProblem] = useState(item.problem_id || assessment.problems[0]?.problem_id || '');
  const [error, setError] = useState(null);
  const submit = async (e) => {
    e.preventDefault();
    setError(null);
    try {
      await codingApi.assignItem(item.id, { student, problem_id: problem });
      onAssigned();
    } catch (err) {
      setError(err.message);
    }
  };
  return (
    <form className="inline-form" onSubmit={submit}>
      <input className="form-input" aria-label={`Student for ${item.filename}`} value={student} placeholder="Student's name" onChange={(e) => setStudent(e.target.value)} />
      <select className="form-select" aria-label={`Problem for ${item.filename}`} value={problem} onChange={(e) => setProblem(e.target.value)}>
        {assessment.problems.map((p) => <option key={p.problem_id} value={p.problem_id}>{p.key}: {p.title}</option>)}
      </select>
      <button type="submit" className="btn btn-secondary btn-sm" disabled={!student.trim()}>Grade it</button>
      {error && <span className="form-error">{error}</span>}
    </form>
  );
}

function BatchCard({ batch, assessment, managesAll, onChange }) {
  const [sending, setSending] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const send = async () => {
    setSending(true);
    setError(null);
    try {
      setResult(await codingApi.sendGrades(batch.id));
      onChange();
    } catch (err) {
      setError(err.message);
    } finally {
      setSending(false);
    }
  };
  const label = batch.source === 'upload' ? 'Uploaded' : `From ${batch.source === 'classroom' ? 'Google Classroom' : 'Microsoft Teams'}`
    + (batch.external_assignment?.title ? `: ${batch.external_assignment.title}` : '');
  const c = batch.counts || {};
  return (
    <div className="batch inset">
      <div className="flex-between">
        <div>
          <strong>{label}</strong>
          <div className="muted">{formatDateTime(batch.created_at)} · {batch.items.length} files
            {c.judging ? ` · ${c.judging} being judged` : ''}{c.unmatched ? ` · ${c.unmatched} to assign` : ''}{c.failed ? ` · ${c.failed} refused` : ''}</div>
        </div>
        {batch.source !== 'upload' && managesAll && (
          <button type="button" className="btn btn-secondary btn-sm" onClick={send} disabled={sending || !batch.finished}>
            <Send size={14} aria-hidden="true" /> {sending ? 'Sending…' : batch.grades_sent_at ? 'Send grades again' : 'Send grades'}
          </button>
        )}
      </div>
      {error && <Alert tone="danger">{error}</Alert>}
      {result && (
        <Alert tone={result.not_sent.length ? 'warning' : 'success'}>
          Sent {result.sent} {result.sent === 1 ? 'grade' : 'grades'}.
          {result.not_sent.length > 0 && ` Not sent: ${result.not_sent.slice(0, 5).map((x) => `${x.student} (${x.reason})`).join('; ')}`}
        </Alert>
      )}
      {batch.not_imported?.length > 0 && (
        <Alert tone="warning">Not imported: {batch.not_imported.slice(0, 5).map((x) => `${x.student} (${x.reason})`).join('; ')}</Alert>
      )}
      <ul className="batch-items">
        {batch.items.map((i) => (
          <li key={i.id} className="batch-item">
            <span className="mono batch-file" title={i.filename}>{i.filename}</span>
            <span className="batch-who">{i.student_name || <span className="muted">no student</span>}</span>
            <span className="batch-status">
              {i.status === 'judged' && i.verdict ? <VerdictChip verdict={i.verdict} small />
                : i.status === 'judging' ? <span className="badge badge-processing">Judging</span>
                  : i.status === 'failed' ? <span className="badge badge-danger" title={i.message}>Refused</span>
                    : i.status === 'unmatched' ? <span className="badge badge-warning">Assign</span> : null}
            </span>
            {i.status === 'unmatched' && <div className="batch-assign"><span className="muted">{i.message}</span><AssignForm item={i} assessment={assessment} onAssigned={onChange} /></div>}
            {i.status === 'failed' && i.message && <div className="batch-assign muted">{i.message}</div>}
          </li>
        ))}
      </ul>
    </div>
  );
}

function SchoolImport({ assessment, onImported }) {
  const [connections, setConnections] = useState(null);
  const [provider, setProvider] = useState('');
  const [classes, setClasses] = useState(null);
  const [classId, setClassId] = useState('');
  const [assignments, setAssignments] = useState(null);
  const [assignmentId, setAssignmentId] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    api.getConnections().then((r) => {
      const connected = (r.connectors || []).filter((c) => c.connected);
      setConnections(connected);
      setProvider(connected[0]?.provider || '');
    }).catch(() => setConnections([]));
  }, []);
  useEffect(() => {
    if (!provider) return undefined;
    const c = new AbortController();
    setClasses(null);
    setClassId('');
    api.getSchoolClasses(provider, c.signal).then((r) => setClasses(r.classes || [])).catch((err) => { if (!isAbortError(err)) setError(err.message); });
    return () => c.abort();
  }, [provider]);
  useEffect(() => {
    setAssignments(null);
    setAssignmentId('');
    if (!provider || !classId) return undefined;
    const c = new AbortController();
    api.getSchoolAssignments(provider, classId, c.signal).then((r) => setAssignments(r.assignments || [])).catch((err) => { if (!isAbortError(err)) setError(err.message); });
    return () => c.abort();
  }, [provider, classId]);

  if (!connections) return null;
  if (!connections.length) return <p className="muted form-hint">Connect Google Classroom or Microsoft Teams under Connect your school to import code handed in there.</p>;

  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      const cls = classes.find((x) => x.id === classId);
      onImported(await codingApi.importFromSchool(assessment.id, provider, { class_id: classId, class_name: cls?.name || null, assignment_id: assignmentId }));
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="stack">
      <h3 className="section-title">Import from your school</h3>
      {error && <Alert tone="danger">{error}</Alert>}
      <div className="form-row-3">
        <select className="form-select" aria-label="Platform" value={provider} onChange={(e) => setProvider(e.target.value)}>
          {connections.map((c) => <option key={c.provider} value={c.provider}>{c.name || c.provider}</option>)}
        </select>
        <select className="form-select" aria-label="Class" value={classId} disabled={!classes} onChange={(e) => setClassId(e.target.value)}>
          <option value="">{classes ? 'Choose a class…' : 'Loading classes…'}</option>
          {(classes || []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
        <select className="form-select" aria-label="Assignment" value={assignmentId} disabled={!assignments} onChange={(e) => setAssignmentId(e.target.value)}>
          <option value="">{classId ? (assignments ? 'Choose an assignment…' : 'Loading…') : 'Choose a class first'}</option>
          {(assignments || []).map((a) => <option key={a.id} value={a.id}>{a.title}</option>)}
        </select>
      </div>
      <div className="submit-row">
        <button type="button" className="btn btn-secondary" onClick={start} disabled={busy || !assignmentId}>{busy ? 'Importing…' : 'Import and grade'}</button>
      </div>
    </div>
  );
}

function GradeTab({ assessment, managesAll, onGraded }) {
  const [batches, setBatches] = useState(null);
  const [files, setFiles] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [dragging, setDragging] = useState(false);
  const inputRef = useRef(null);

  const load = useCallback(async () => {
    try {
      setBatches(await codingApi.batches(assessment.id));
    } catch (err) {
      setError(err.message);
    }
  }, [assessment.id]);
  useEffect(() => { load(); }, [load]);
  usePolling(load, (batches || []).some((b) => !b.finished), 1500);

  const upload = async () => {
    setBusy(true);
    setError(null);
    try {
      await codingApi.gradeUploads(assessment.id, files);
      onGraded?.();
      setFiles([]);
      if (inputRef.current) inputRef.current.value = '';
      await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  if (!assessment.problems.length) return <Alert tone="info">Add problems under Setup first.</Alert>;

  return (
    <div className="stack">
      {error && <Alert tone="danger">{error}</Alert>}
      <div className={`dropzone${dragging ? ' dragging' : ''}`}
           onDragOver={(e) => { e.preventDefault(); setDragging(true); }} onDragLeave={() => setDragging(false)}
           onDrop={(e) => { e.preventDefault(); setDragging(false); setFiles([...files, ...e.dataTransfer.files].slice(0, 50)); }}>
        <input ref={inputRef} id="cg-files" type="file" multiple onChange={(e) => setFiles([...files, ...e.target.files].slice(0, 50))} />
        <label htmlFor="cg-files" className="dropzone-label">
          <span className="dropzone-icon"><Upload size={20} aria-hidden="true" /></span>
          <span className="dropzone-title">Drop code files or ZIPs here, or browse</span>
          <span className="dropzone-hint">Up to 50 files. A ZIP can hold a folder per student.</span>
        </label>
      </div>
      {files.length > 0 && (
        <div className="flex-between">
          <span className="muted">{files.length} {files.length === 1 ? 'file' : 'files'}: {files.slice(0, 4).map((f) => f.name).join(', ')}{files.length > 4 ? ' …' : ''}</span>
          <div className="page-actions">
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => { setFiles([]); if (inputRef.current) inputRef.current.value = ''; }}>Clear</button>
            <button type="button" className="btn btn-primary btn-sm" onClick={upload} disabled={busy}>{busy ? 'Uploading…' : 'Grade files'}</button>
          </div>
        </div>
      )}
      {managesAll && <SchoolImport assessment={assessment} onImported={() => { load(); onGraded?.(); }} />}
      <h3 className="section-title">Handed in</h3>
      {!batches ? <LoadingRow>Loading…</LoadingRow> : batches.length === 0 ? <p className="muted">Nothing graded yet.</p>
        : batches.map((b) => <BatchCard key={b.id} batch={b} assessment={assessment} managesAll={managesAll} onChange={load} />)}
    </div>
  );
}

// ─── Results ─────────────────────────────────────────────────────────────────

function CellDetail({ assessment, student, problem, cell, onAdjusted, onClose }) {
  const chosen = cell?.chosen;
  const [submission, setSubmission] = useState(null);
  const { judgment, error, pending } = useJudgment(chosen?.judgment_id);
  const [delta, setDelta] = useState('');
  const [reason, setReason] = useState('');
  const [adjError, setAdjError] = useState(null);

  useEffect(() => {
    setSubmission(null);
    if (chosen) codingApi.submission(chosen.submission_id).then(setSubmission).catch(() => {});
  }, [chosen]);

  const adjust = async (e) => {
    e.preventDefault();
    setAdjError(null);
    try {
      onAdjusted(await codingApi.adjust(assessment.id, { student_key: student.student_key, problem_id: problem.problem_id, delta: Number(delta), reason }));
      setDelta('');
      setReason('');
    } catch (err) {
      setAdjError(err.message);
    }
  };

  return (
    <section className="inset stack cell-detail" aria-label={`${student.student_name}, problem ${problem.key}`}>
      <div className="flex-between">
        <strong>{student.student_name} · {problem.key}: {problem.title}</strong>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>Close</button>
      </div>
      <div className="muted">
        {cell ? `${cell.submissions} ${cell.submissions === 1 ? 'file' : 'files'} handed in` : 'Nothing handed in'}
        {chosen && ` · counted: ${chosen.filename || 'submission'} (${chosen.language})`}
        {chosen?.stale && ' · judged on an older version of the problem: rejudge it'}
      </div>
      {submission?.source != null && (
        <details className="disclosure">
          <summary>Source</summary>
          <pre className="io-pre source-pre">{submission.source}</pre>
        </details>
      )}
      {chosen && <JudgmentView judgment={judgment} error={error} pending={pending} problemId={problem.problem_id} />}
      {(cell?.adjustments || []).length > 0 && (
        <ul className="note-list">
          {cell.adjustments.map((a) => <li key={a.id}>{a.delta > 0 ? '+' : ''}{fmt(a.delta)} points: {a.reason} <span className="muted">({formatDateTime(a.created_at)})</span></li>)}
        </ul>
      )}
      {cell && (
        <form className="inline-form" onSubmit={adjust}>
          <input className="form-input num-input" type="number" step="any" aria-label="Points to add or take away" placeholder="±points" value={delta} onChange={(e) => setDelta(e.target.value)} />
          <input className="form-input" aria-label="Reason" placeholder="Reason (kept with the grade)" value={reason} onChange={(e) => setReason(e.target.value)} />
          <button type="submit" className="btn btn-secondary btn-sm" disabled={!delta || Number(delta) === 0 || !reason.trim()}>Adjust</button>
          {adjError && <span className="form-error">{adjError}</span>}
        </form>
      )}
    </section>
  );
}

function ResultsTab({ assessment }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [open, setOpen] = useState(null); // [student_key, problem_id]
  const [query, setQuery] = useState('');

  const load = useCallback(async () => {
    try {
      setData(await codingApi.results(assessment.id));
    } catch (err) {
      setError(err.message);
    }
  }, [assessment.id]);
  useEffect(() => { load(); }, [load]);
  const pending = (data?.students || []).some((s) => Object.values(s.cells).some((c) => c.pending));
  usePolling(load, pending, 2000);

  const rejudge = async () => {
    setError(null);
    try {
      const r = await codingApi.rejudgeAssessment(assessment.id);
      setNotice(`Rejudging ${r.queued ?? ''} submissions. Scores update as they finish; a judge error never replaces a score.`);
      load();
    } catch (err) {
      setError(err.message);
    }
  };

  const students = useMemo(() => (data?.students || []).filter((s) => !query.trim()
    || (s.student_name || '').toLowerCase().includes(query.trim().toLowerCase())), [data, query]);

  if (!data) return error ? <Alert tone="danger">{error}</Alert> : <LoadingRow>Loading results…</LoadingRow>;
  const a = data.assessment;
  const stale = data.students.some((s) => Object.values(s.cells).some((c) => c.chosen?.stale));
  const openStudent = open && data.students.find((s) => s.student_key === open[0]);
  const openProblem = open && a.problems.find((p) => p.problem_id === open[1]);

  return (
    <div className="stack">
      {error && <Alert tone="danger">{error}</Alert>}
      {notice && <Alert tone="info">{notice}</Alert>}
      {stale && <Alert tone="warning">Some code was judged on an older version of a problem. Rejudge to use the current tests.</Alert>}
      <div className="flex-between">
        {data.students.length > 8 ? <SearchInput value={query} onChange={setQuery} placeholder="Search students" /> : <span className="muted">{data.students.length} students</span>}
        <div className="page-actions">
          <button type="button" className="btn btn-secondary btn-sm" onClick={rejudge} disabled={!data.students.length}>
            <RotateCcw size={14} aria-hidden="true" /> Rejudge all
          </button>
          <a className="btn btn-secondary btn-sm" href={codingApi.resultsCsvUrl(assessment.id)} download>Download CSV</a>
        </div>
      </div>
      {data.students.length === 0 ? <p className="muted">No code graded yet: hand some in under Grade.</p> : (
        <div className="table-container results-matrix">
          <table className="data-table compact-table">
            <thead>
              <tr>
                <th>Student</th>
                {a.problems.map((p) => <th key={p.problem_id} title={p.title}>{p.key} <span className="muted">/{fmt(p.points)}</span></th>)}
                <th>Total <span className="muted">/{fmt(a.total_points)}</span></th>
              </tr>
            </thead>
            <tbody>
              {students.map((s) => (
                <tr key={s.student_key}>
                  <td>{s.student_name}</td>
                  {a.problems.map((p) => {
                    const c = s.cells[p.problem_id];
                    const isOpen = open && open[0] === s.student_key && open[1] === p.problem_id;
                    return (
                      <td key={p.problem_id}>
                        <button type="button" className={`cell-button${isOpen ? ' selected' : ''}`} aria-expanded={isOpen}
                                aria-label={`${s.student_name}, problem ${p.key}`} onClick={() => setOpen(isOpen ? null : [s.student_key, p.problem_id])}>
                          {!c ? <span className="muted">—</span> : c.pending ? <span className="badge badge-processing">Judging</span>
                            : (
                              <>
                                {fmt(c.points)}
                                {c.chosen && <VerdictChip verdict={c.chosen.verdict} small />}
                                {c.adjustments.length > 0 && <span className="adj-mark" title="Adjusted">±</span>}
                                {c.judge_errors && !c.chosen ? <span className="badge badge-neutral" title="Judge error: rejudge">!</span> : null}
                              </>
                            )}
                        </button>
                      </td>
                    );
                  })}
                  <td><strong>{fmt(s.total)}</strong></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {openStudent && openProblem && (
        <CellDetail key={open.join(':')} assessment={a} student={openStudent} problem={openProblem}
                    cell={openStudent.cells[openProblem.problem_id]} onAdjusted={setData} onClose={() => setOpen(null)} />
      )}
    </div>
  );
}

// ─── Page ────────────────────────────────────────────────────────────────────

function AssessmentDetail({ id, managesAll, onChanged, onDeleted }) {
  const [assessment, setAssessment] = useState(null);
  const [tab, setTab] = useState('grade');
  const [error, setError] = useState(null);
  const [confirm, setConfirm] = useState(false);
  const similarityScope = useMemo(() => ({ assessment_id: id }), [id]);

  useEffect(() => {
    const c = new AbortController();
    codingApi.assessment(id, c.signal).then((a) => {
      setAssessment(a);
      if (!a.problems.length) setTab('setup');
    }).catch((err) => { if (!isAbortError(err)) setError(err.message); });
    return () => c.abort();
  }, [id]);

  const remove = async () => {
    try {
      await codingApi.deleteAssessment(id);
      onDeleted(id);
    } catch (err) {
      setError(err.message);
      setConfirm(false);
    }
  };

  if (error && !assessment) return <section className="card"><Alert tone="danger">{error}</Alert></section>;
  if (!assessment) return <section className="card"><LoadingRow>Loading…</LoadingRow></section>;

  return (
    <section className="card detail-card">
      <div className="detail-head">
        <div style={{ minWidth: 0 }}>
          <h2 className="detail-title">{assessment.title}</h2>
          <p className="detail-sub">{assessment.problems.length} {assessment.problems.length === 1 ? 'problem' : 'problems'} · {fmt(assessment.total_points)} points · {assessment.score_rule === 'last' ? 'last' : 'best'} hand-in counts</p>
        </div>
        <button type="button" className="btn btn-ghost btn-sm btn-icon" aria-label="Delete the assessment" title="Delete the assessment" onClick={() => setConfirm(true)}>
          <Trash2 size={15} aria-hidden="true" />
        </button>
      </div>
      <Tabs label="Assessment" value={tab} onChange={setTab}
            tabs={[{ id: 'setup', label: 'Setup' }, { id: 'grade', label: 'Grade' }, { id: 'results', label: 'Results' },
              { id: 'similarity', label: 'Similarity' }]} />
      <div className="detail-body" role="tabpanel" aria-labelledby={`tab-${tab}`}>
        {error && <Alert tone="danger">{error}</Alert>}
        {tab === 'setup' && <AssessmentSetup assessment={assessment} onSaved={(a) => { setAssessment(a); onChanged(a); }} />}
        {tab === 'grade' && <GradeTab assessment={assessment} managesAll={managesAll} onGraded={() => onChanged(assessment)} />}
        {tab === 'results' && <ResultsTab assessment={assessment} />}
        {tab === 'similarity' && <SimilarityTab scope={similarityScope} problems={assessment.problems} />}
      </div>
      {confirm && (
        <ConfirmModal title={`Delete “${assessment.title}”?`} confirmLabel="Delete assessment" icon={TriangleAlert}
                      onConfirm={remove} onCancel={() => setConfirm(false)}>
          Its graded code, results and adjustments are deleted too. The problems stay in the bank.
        </ConfirmModal>
      )}
    </section>
  );
}

export default function CodeGradingPage() {
  const { user } = useAuth();
  const managesAll = Boolean(user?.manages_all);
  const [list, setList] = useState(null);
  const [error, setError] = useState(null);
  const [selected, setSelected] = useState(null);
  const [creating, setCreating] = useState(false);

  const refresh = useCallback(async () => {
    try {
      setList(await codingApi.assessments());
    } catch (err) {
      setError(err.message);
    }
  }, []);
  useEffect(() => { refresh(); }, [refresh]);

  return (
    <div>
      <PageHeader
        title="Grade code"
        subtitle="Grade programs handed in as files, ZIPs or from your school platform, against a problem's hidden tests."
        actions={<button type="button" className="btn btn-primary" onClick={() => { setCreating(true); setSelected(null); }}><Plus size={16} aria-hidden="true" /> New assessment</button>}
      />
      {error && <Alert tone="danger">{error}</Alert>}
      <div className="split">
        <aside className="card list-card" aria-label="Code assessments">
          <div className="list-card-head">
            <h2 className="card-title">Code assessments</h2>
            <p className="card-description">{list ? `${list.length} in total` : ' '}</p>
          </div>
          <div className="list-scroll">
            {!list ? <LoadingRow>Loading…</LoadingRow> : list.length === 0 ? (
              <EmptyState icon={FileCode2} title="No code assessments yet">Create one from problems in your bank.</EmptyState>
            ) : list.map((a) => (
              <div key={a.id} className={`record-row${selected === a.id ? ' selected' : ''}`}>
                <button type="button" className="record-open" aria-current={selected === a.id ? 'true' : undefined}
                        onClick={() => { setSelected(a.id); setCreating(false); }}>
                  <span className="record-status idle"><FileCode2 size={17} aria-hidden="true" /></span>
                  <span className="record-text">
                    <span className="record-name">{a.title}</span>
                    <span className="record-meta">{a.problems.length} {a.problems.length === 1 ? 'problem' : 'problems'} · {a.students} {a.students === 1 ? 'student' : 'students'}</span>
                  </span>
                  <span className="record-score muted">{fmt(a.total_points)}</span>
                </button>
              </div>
            ))}
          </div>
        </aside>
        {creating ? (
          <section className="card detail-card">
            <div className="detail-head"><div><h2 className="detail-title">New code assessment</h2><p className="detail-sub">Pick ready problems and give each a key and points.</p></div></div>
            <div className="detail-body">
              <AssessmentSetup onCancel={() => setCreating(false)} onSaved={async (a) => { await refresh(); setCreating(false); setSelected(a.id); }} />
            </div>
          </section>
        ) : selected ? (
          <AssessmentDetail key={selected} id={selected} managesAll={managesAll} onChanged={refresh}
                            onDeleted={(id) => { setSelected(null); setList((l) => l.filter((x) => x.id !== id)); }} />
        ) : (
          <section className="card">
            <EmptyState icon={FileCode2} title="Choose a code assessment">
              Upload students' programs and Satyank runs them against every test in the sandbox, with the same limits for everyone.
            </EmptyState>
          </section>
        )}
      </div>
    </div>
  );
}
