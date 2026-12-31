import React, { useEffect, useState } from 'react';
import { CircleCheck, CircleX, Plus, ShieldCheck, Star, Trash2 } from 'lucide-react';
import { Alert, EmptyState, LoadingRow, ProgressBar, formatDateTime } from '../components/ui';
import SourceEditor from './SourceEditor';
import { VerdictChip } from './JudgmentView';
import { codingApi } from './codingApi';
import { EXPECTED, problemAfter } from './problemShared';
import { usePolling } from './useJudgment';
import { languageName, preferredLanguage, rememberLanguage, useLanguages } from './useLanguages';

function SolutionForm({ problem, solution, languages, onSaved, onCancel }) {
  const usable = (languages || []).filter((l) => (problem.kind === 'sql' ? l.family === 'sql'
    : problem.kind === 'web' ? l.family === 'web'
      : problem.kind === 'function' ? l.functions : l.family !== 'sql' && l.family !== 'web'));
  const [form, setForm] = useState(() => solution
    ? { name: solution.name, language: solution.language, source: solution.source, expected: solution.expected, is_main: solution.is_main }
    : { name: '', language: preferredLanguage(usable) || 'python', source: '', expected: 'AC', is_main: false });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const lang = usable.find((l) => l.id === form.language);

  // A new solution starts from the problem's starter code
  useEffect(() => {
    if (solution || form.source) return undefined;
    const c = new AbortController();
    codingApi.starter(problem.id, form.language, c.signal).then((r) => setForm((f) => (f.source ? f : { ...f, source: r.source })))
      .catch(() => {});
    return () => c.abort();
  }, [form.language]); // eslint-disable-line react-hooks/exhaustive-deps

  const save = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const call = solution ? codingApi.updateSolution(problem.id, solution.id, form) : codingApi.addSolution(problem.id, form);
      onSaved(await problemAfter(call, problem.id, codingApi));
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="inset stack" onSubmit={save}>
      {error && <Alert tone="danger">{error}</Alert>}
      <div className="form-row-3">
        <div className="form-group">
          <label className="form-label" htmlFor="sf-name">Name</label>
          <input id="sf-name" className="form-input" value={form.name} maxLength={80} placeholder="Reference"
                 onChange={(e) => setForm({ ...form, name: e.target.value })} />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="sf-lang">Language</label>
          <select id="sf-lang" className="form-select" value={form.language}
                  onChange={(e) => { rememberLanguage(e.target.value); setForm({ ...form, language: e.target.value, source: solution ? form.source : '' }); }}>
            {usable.map((l) => <option key={l.id} value={l.id} disabled={!l.available}>{l.name}</option>)}
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="sf-exp">It must get</label>
          <select id="sf-exp" className="form-select" value={form.expected}
                  onChange={(e) => setForm({ ...form, expected: e.target.value, is_main: e.target.value === 'AC' && form.is_main })}>
            {EXPECTED.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
          </select>
        </div>
      </div>
      <SourceEditor value={form.source} lang={lang} resetKey={`${solution?.id || 'new'}-${form.language}-${form.source === '' ? 0 : 1}`}
                    onChange={(source) => setForm((f) => ({ ...f, source }))} minHeight={260} maxHeight={520} />
      {form.expected === 'AC' && (
        <label className="check-row">
          <input type="checkbox" checked={form.is_main} onChange={(e) => setForm({ ...form, is_main: e.target.checked })} />
          <span><strong>Main solution</strong> <span className="muted">— generates the answers and sets the pace for the time limit</span></span>
        </label>
      )}
      <p className="form-hint">Add slow or wrong solutions too: validation checks that each one gets its verdict, so weak tests are caught before students see the problem.</p>
      <div className="submit-row">
        <button type="button" className="btn btn-secondary" onClick={onCancel}>Cancel</button>
        <button type="submit" className="btn btn-primary" disabled={busy || !form.source.trim()}>{busy ? 'Saving…' : 'Save solution'}</button>
      </div>
    </form>
  );
}

export function ProblemSolutions({ problem, onChanged }) {
  const { languages } = useLanguages();
  const [editing, setEditing] = useState(null); // 'new' or a solution id
  const [error, setError] = useState(null);

  const remove = async (s) => {
    setError(null);
    try {
      onChanged(await problemAfter(codingApi.deleteSolution(problem.id, s.id), problem.id, codingApi));
    } catch (err) {
      setError(err.message);
    }
  };

  if (!languages) return <LoadingRow>Loading languages…</LoadingRow>;
  const expectedLabel = (id) => EXPECTED.find((x) => x.id === id)?.label || id;

  return (
    <div className="stack">
      {error && <Alert tone="danger">{error}</Alert>}
      <div className="flex-between">
        <p className="muted">Reference solutions are never shown to students.</p>
        <button type="button" className="btn btn-secondary btn-sm" onClick={() => setEditing('new')} disabled={editing === 'new'}>
          <Plus size={14} aria-hidden="true" /> Add solution
        </button>
      </div>
      {editing === 'new' && (
        <SolutionForm problem={problem} languages={languages} onCancel={() => setEditing(null)}
                      onSaved={(p) => { onChanged(p); setEditing(null); }} />
      )}
      {problem.solutions.length === 0 && editing !== 'new' ? (
        <EmptyState icon={ShieldCheck} title="No solutions yet">
          Add a correct reference solution. It is needed to generate answers and to validate the problem.
        </EmptyState>
      ) : (
        <ul className="solution-list">
          {problem.solutions.map((s) => (
            <li key={s.id} className="solution-row">
              {editing === s.id ? (
                <SolutionForm problem={problem} solution={s} languages={languages} onCancel={() => setEditing(null)}
                              onSaved={(p) => { onChanged(p); setEditing(null); }} />
              ) : (
                <div className="flex-between">
                  <div>
                    <strong>{s.name}</strong>
                    {s.is_main && <span className="badge badge-primary"><Star size={12} aria-hidden="true" /> Main</span>}
                    <div className="muted">{languageName(languages, s.language)} · must get {expectedLabel(s.expected)}</div>
                  </div>
                  <div className="page-actions">
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEditing(s.id)}>Edit</button>
                    <button type="button" className="btn btn-ghost btn-sm btn-icon" aria-label={`Delete ${s.name}`} onClick={() => remove(s)}>
                      <Trash2 size={14} aria-hidden="true" />
                    </button>
                  </div>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function ProblemValidate({ problem, onChanged }) {
  const [job, setJob] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const running = job && ['queued', 'running'].includes(job.status);
  const report = problem.validation;
  const current = report && report.version === problem.version;

  useEffect(() => {
    codingApi.problemJobs(problem.id).then((s) => setJob(s.validate)).catch(() => {});
  }, [problem.id]);

  usePolling(async () => {
    try {
      const s = await codingApi.problemJobs(problem.id);
      setJob(s.validate);
      if (s.validate && !['queued', 'running'].includes(s.validate.status)) {
        if (s.validate.status === 'failed') setError(s.validate.error || 'Validation failed to run.');
        onChanged(await codingApi.problem(problem.id));
      }
    } catch (err) {
      setError(err.message);
    }
  }, running, 1000);

  const start = async () => {
    setError(null);
    try {
      await codingApi.validate(problem.id);
      setJob({ status: 'queued' });
    } catch (err) {
      setError(err.message);
    }
  };

  const setReady = async (ready) => {
    setBusy(true);
    setError(null);
    try {
      onChanged(await problemAfter(codingApi.setReady(problem.id, ready), problem.id, codingApi));
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="stack">
      <div className="flex-between">
        <p className="muted">
          Validation runs every solution on every test, checks each input with the validator, and marks the problem
          ready when everything passes.
        </p>
        <button type="button" className="btn btn-primary btn-sm" onClick={start} disabled={running}>
          <ShieldCheck size={14} aria-hidden="true" /> {running ? 'Validating…' : 'Validate'}
        </button>
      </div>
      {running && (
        <div>
          <ProgressBar value={job.progress ? (job.progress.done / Math.max(1, job.progress.total)) * 100 : 5} label="Validating" />
          <p className="muted form-hint">{job.status === 'queued' ? 'Waiting for a judge worker…'
            : job.progress ? `Solution ${job.progress.done + 1} of ${job.progress.total}` : 'Checking the tests…'}</p>
        </div>
      )}
      {error && <Alert tone="danger">{error}</Alert>}
      {problem.status === 'ready' ? (
        <Alert tone="success" action={<button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => setReady(false)}>Move back to draft</button>}>
          Ready: it can be used in assessments.
        </Alert>
      ) : current && report.passed ? (
        <Alert tone="success" action={<button type="button" className="btn btn-primary btn-sm" disabled={busy} onClick={() => setReady(true)}>Mark ready</button>}>
          Every check passed on version {problem.version}.
        </Alert>
      ) : null}
      {report && (
        <section className="stack">
          <h3 className="section-title">
            {current ? 'Last validation' : `Last validation (version ${report.version}; the problem changed since)`}
            {report.finished_at && <span className="muted"> · {formatDateTime(report.finished_at)}</span>}
          </h3>
          {(report.warnings || []).map((w) => <Alert key={w} tone="warning">{w}</Alert>)}
          <ul className="check-list">
            {(report.checks || []).map((c, i) => (
              <li key={i} className={c.ok ? 'ok' : 'bad'}>
                {c.ok ? <CircleCheck size={16} aria-hidden="true" /> : <CircleX size={16} aria-hidden="true" />}
                <div>
                  <div>{c.name}</div>
                  {c.detail && <pre className="check-detail">{c.detail}</pre>}
                </div>
              </li>
            ))}
          </ul>
          {(report.solutions || []).length > 0 && (
            <div className="table-container">
              <table className="data-table compact-table">
                <thead><tr><th>Solution</th><th>Expected</th><th>Got</th><th>Slowest test</th></tr></thead>
                <tbody>
                  {report.solutions.map((s) => (
                    <tr key={s.id}>
                      <td>{s.name} <span className="muted">({s.language})</span></td>
                      <td>{s.expected}</td>
                      <td>{s.verdict ? <VerdictChip verdict={s.verdict} small /> : '—'} {s.ok ? '' : <span className="badge badge-danger">Mismatch</span>}</td>
                      <td className="muted">{s.slowest_ms != null ? `${s.slowest_ms} ms of ${s.limit_ms} ms` : ''}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
