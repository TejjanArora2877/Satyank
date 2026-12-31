import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Code2, Download, FileUp, Plus, Trash2, TriangleAlert } from 'lucide-react';
import { isAbortError } from '../api';
import ConfirmModal from '../components/ConfirmModal';
import { Alert, EmptyState, LoadingRow, PageHeader, SearchInput } from '../components/ui';
import { codingApi } from './codingApi';
import { KIND_LABELS, testCount } from './problemShared';
import Tabs from './Tabs';
import { ProblemSettings, ProblemStatement } from './ProblemSettings';
import ProblemTests from './ProblemTests';
import { ProblemSolutions, ProblemValidate } from './ProblemSolutions';
import ProblemTry from './ProblemTry';

function ReadyBadge({ problem }) {
  return problem.status === 'ready'
    ? <span className="badge badge-success">Ready</span>
    : <span className="badge badge-neutral">Draft</span>;
}

function NewProblem({ onCreated, onCancel }) {
  const [title, setTitle] = useState('');
  const [kind, setKind] = useState('stdio');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const create = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body = { title: title.trim(), kind };
      if (kind === 'function') {
        body.signature = { function: 'solve', params: [{ name: 'nums', type: 'int[]' }], returns: 'int' };
      }
      onCreated(await codingApi.createProblem(body));
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  };

  return (
    <section className="card detail-card">
      <div className="detail-head">
        <div>
          <h2 className="detail-title">New coding problem</h2>
          <p className="detail-sub">You can change everything except the kind later.</p>
        </div>
      </div>
      <form className="detail-body narrow-form" onSubmit={create}>
        {error && <Alert tone="danger">{error}</Alert>}
        <div className="form-group">
          <label className="form-label" htmlFor="np-title">Title</label>
          <input id="np-title" className="form-input" value={title} maxLength={200} required autoFocus
                 onChange={(e) => setTitle(e.target.value)} placeholder="Sum of two numbers" />
        </div>
        <fieldset className="form-group">
          <legend className="form-label">Kind</legend>
          {Object.entries(KIND_LABELS).map(([id, label]) => (
            <label key={id} className="check-row">
              <input type="radio" name="np-kind" value={id} checked={kind === id} onChange={() => setKind(id)} />
              <span>
                <strong>{label}</strong>
                <span className="muted"> {{
                  stdio: 'reads standard input and prints the answer (any language).',
                  function: 'students write one function; Satyank calls it with each test.',
                  sql: 'students write a query against a database you set up.',
                  web: 'students build a page in HTML, CSS and JavaScript, or in React, with a live preview; tests click and check it in a browser.',
                }[id]}</span>
              </span>
            </label>
          ))}
        </fieldset>
        <div className="submit-row">
          <button type="button" className="btn btn-secondary" onClick={onCancel}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy || !title.trim()}>
            {busy ? 'Creating…' : 'Create problem'}
          </button>
        </div>
      </form>
    </section>
  );
}

function ProblemDetail({ id, onChanged, onDeleted }) {
  const [problem, setProblem] = useState(null);
  const [error, setError] = useState(null);
  const [tab, setTab] = useState('statement');
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async (signal) => {
    try {
      setProblem(await codingApi.problem(id, signal));
      setError(null);
    } catch (err) {
      if (!isAbortError(err)) setError(err.message);
    }
  }, [id]);

  useEffect(() => {
    const c = new AbortController();
    setProblem(null);
    load(c.signal);
    return () => c.abort();
  }, [load]);

  const update = useCallback((p) => {
    setProblem(p);
    onChanged?.(p);
  }, [onChanged]);

  const remove = async () => {
    setBusy(true);
    try {
      await codingApi.deleteProblem(id);
      onDeleted(id);
    } catch (err) {
      setError(err.message);
      setConfirmDelete(false);
    } finally {
      setBusy(false);
    }
  };

  if (error && !problem) return <section className="card"><Alert tone="danger">{error}</Alert></section>;
  if (!problem) return <section className="card"><LoadingRow>Loading the problem…</LoadingRow></section>;

  const tests = testCount(problem);
  const tabs = [
    { id: 'statement', label: 'Statement' },
    { id: 'settings', label: 'Settings' },
    { id: 'tests', label: 'Tests', badge: tests },
    { id: 'solutions', label: 'Solutions', badge: problem.solutions.length },
    { id: 'validate', label: 'Validate' },
    { id: 'try', label: 'Try it' },
  ];

  return (
    <section className="card detail-card problem-detail">
      <div className="detail-head">
        <div style={{ minWidth: 0 }}>
          <h2 className="detail-title">{problem.title}</h2>
          <p className="detail-sub">
            {KIND_LABELS[problem.kind]} · version {problem.version} · <ReadyBadge problem={problem} />
            {problem.used_in.length > 0 && <> · used in {problem.used_in.map((u) => u.title).join(', ')}</>}
          </p>
        </div>
        <div className="page-actions">
          <a className="btn btn-secondary btn-sm" href={codingApi.exportUrl(id)} download>
            <Download size={14} aria-hidden="true" /> Export
          </a>
          <button type="button" className="btn btn-ghost btn-sm btn-icon" title="Delete the problem"
                  aria-label="Delete the problem" onClick={() => setConfirmDelete(true)}>
            <Trash2 size={15} aria-hidden="true" />
          </button>
        </div>
      </div>
      <Tabs tabs={tabs} value={tab} onChange={setTab} label="Problem" />
      <div className="detail-body" role="tabpanel" aria-labelledby={`tab-${tab}`}>
        {error && <Alert tone="danger">{error}</Alert>}
        {problem.status !== 'ready' && tab !== 'validate' && problem.validation?.passed === false && (
          <Alert tone="warning">The last validation failed. Open Validate to see why.</Alert>
        )}
        {tab === 'statement' && <ProblemStatement problem={problem} onSaved={update} />}
        {tab === 'settings' && <ProblemSettings problem={problem} onSaved={update} />}
        {tab === 'tests' && <ProblemTests problem={problem} onChanged={update} />}
        {tab === 'solutions' && <ProblemSolutions problem={problem} onChanged={update} />}
        {tab === 'validate' && <ProblemValidate problem={problem} onChanged={update} reload={load} />}
        {tab === 'try' && <ProblemTry problem={problem} />}
      </div>
      {confirmDelete && (
        <ConfirmModal title={`Delete “${problem.title}”?`} confirmLabel="Delete problem" icon={TriangleAlert} busy={busy}
                      onConfirm={remove} onCancel={() => setConfirmDelete(false)}>
          Its tests, solutions and everyone's runs are deleted too. A problem used in an assessment can't be deleted.
        </ConfirmModal>
      )}
    </section>
  );
}

// The problem bank: problems with their tests and reference solutions
export default function ProblemsPage() {
  const [problems, setProblems] = useState(null);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [selected, setSelected] = useState(null);
  const [creating, setCreating] = useState(false);
  const [query, setQuery] = useState('');
  const importRef = useRef(null);

  const refresh = useCallback(async () => {
    try {
      setProblems(await codingApi.problems());
      setError(null);
    } catch (err) {
      setError(err.message);
    }
  }, []);
  useEffect(() => { refresh(); }, [refresh]);

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (problems || []).filter((p) => !q || p.title.toLowerCase().includes(q)
      || (p.tags || []).some((t) => t.toLowerCase().includes(q)));
  }, [problems, query]);

  const onChanged = useCallback((p) => {
    setProblems((list) => (list || []).map((x) => (x.id === p.id ? { ...x, ...p, test_count: testCount(p),
      solution_count: p.solutions.length } : x)));
  }, []);

  const importPackage = async (file) => {
    setNotice(null);
    setError(null);
    try {
      const p = await codingApi.importProblem(file);
      await refresh();
      setSelected(p.id);
      setCreating(false);
      setNotice(`Imported “${p.title}”. Validate it on this computer before using it: time limits depend on the hardware.`);
    } catch (err) {
      setError(err.message);
    } finally {
      if (importRef.current) importRef.current.value = '';
    }
  };

  return (
    <div>
      <PageHeader
        title="Coding problems"
        subtitle="Write a problem once, check it with reference solutions, then use it in any assessment."
        actions={(
          <>
            <input ref={importRef} type="file" accept=".zip" hidden onChange={(e) => e.target.files?.[0] && importPackage(e.target.files[0])} />
            <button type="button" className="btn btn-secondary" onClick={() => importRef.current?.click()}>
              <FileUp size={16} aria-hidden="true" /> Import problem
            </button>
            <button type="button" className="btn btn-primary" onClick={() => { setCreating(true); setSelected(null); }}>
              <Plus size={16} aria-hidden="true" /> New problem
            </button>
          </>
        )}
      />
      {error && <Alert tone="danger">{error}</Alert>}
      {notice && <Alert tone="success">{notice}</Alert>}
      <div className="split">
        <aside className="card list-card" aria-label="Problems">
          <div className="list-card-head">
            <h2 className="card-title">Problem bank</h2>
            <p className="card-description">{problems ? `${problems.length} in total` : ' '}</p>
            {(problems?.length || 0) > 3 && (
              <div className="list-tools">
                <SearchInput value={query} onChange={setQuery} placeholder="Search problems" />
              </div>
            )}
          </div>
          <div className="list-scroll">
            {!problems ? <LoadingRow>Loading problems…</LoadingRow>
              : problems.length === 0 ? (
                <EmptyState icon={Code2} title="No problems yet">
                  Create one, or import a problem package exported from Satyank.
                </EmptyState>
              ) : visible.length === 0 ? <p className="muted list-empty">No problem matches “{query}”.</p>
                : visible.map((p) => (
                  <div key={p.id} className={`record-row${selected === p.id ? ' selected' : ''}`}>
                    <button type="button" className="record-open" aria-current={selected === p.id ? 'true' : undefined}
                            onClick={() => { setSelected(p.id); setCreating(false); }}>
                      <span className="record-status idle"><Code2 size={17} aria-hidden="true" /></span>
                      <span className="record-text">
                        <span className="record-name">{p.title}</span>
                        <span className="record-meta">
                          {KIND_LABELS[p.kind]} · {p.test_count} {p.test_count === 1 ? 'test' : 'tests'}
                          {p.difficulty ? ` · ${p.difficulty}` : ''}
                        </span>
                      </span>
                      <ReadyBadge problem={p} />
                    </button>
                  </div>
                ))}
          </div>
        </aside>
        {creating ? (
          <NewProblem onCancel={() => setCreating(false)} onCreated={async (p) => {
            await refresh();
            setCreating(false);
            setSelected(p.id);
          }} />
        ) : selected ? (
          <ProblemDetail key={selected} id={selected} onChanged={onChanged} onDeleted={(id) => {
            setSelected(null);
            setProblems((list) => list.filter((x) => x.id !== id));
          }} />
        ) : (
          <section className="card">
            <EmptyState icon={Code2} title="Choose a problem">
              Each problem has a statement, tests worth points, and reference solutions. Validate it to mark it ready
              for assessments.
            </EmptyState>
          </section>
        )}
      </div>
    </div>
  );
}
