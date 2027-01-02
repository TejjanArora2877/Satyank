import React, { useRef, useState } from 'react';
import { ChevronDown, ChevronRight, Download, FileUp, Plus, Sparkles, Trash2 } from 'lucide-react';
import { Alert, LoadingRow, ProgressBar, Switch, formatFileSize } from '../components/ui';
import { codingApi } from './codingApi';
import { problemAfter } from './problemShared';
import { usePolling } from './useJudgment';
import WebTestSteps from '../web/WebTestSteps';

const INPUT_HINT = {
  stdio: 'What the program reads from standard input.',
  function: 'One JSON value per parameter, one per line.',
  sql: 'An SQLite script that creates the tables and fills them.',
  web: 'Steps that act on the page like a person (do: click, fill, press, select, check, hover, wait) and checks (expect: exists, missing, visible, hidden, count, text, value, attribute, style, class, no_errors, console). Or a "script" of test("…", async () => { … }) using expect, $, $$, click, type, text, style and waitFor.',
};
const WEB_EXAMPLE = `{
  "steps": [
    { "expect": "text", "selector": "h1", "equals": "Hello" },
    { "do": "click", "selector": "button" },
    { "expect": "text", "selector": "button", "contains": "1" },
    { "expect": "style", "selector": "h1", "property": "color", "equals": "rebeccapurple" }
  ]
}
`;
const ANSWER_HINT = {
  stdio: 'The expected output. Leave it empty to generate it from the main solution.',
  function: 'The expected return value as JSON. Leave it empty to generate it.',
  sql: 'Leave it empty and generate it from the main solution\'s query.',
};

function GroupsEditor({ problem, onChanged }) {
  const [groups, setGroups] = useState(() => problem.groups.map(({ tests, ...g }) => ({ ...g, count: tests.length })));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const set = (i, patch) => setGroups((gs) => gs.map((g, j) => (j === i ? { ...g, ...patch } : g)));
  const total = groups.reduce((n, g) => n + (Number(g.points) || 0), 0);
  const dirty = JSON.stringify(groups.map(({ count, ...g }) => g))
    !== JSON.stringify(problem.groups.map(({ tests, ...g }) => g));

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const p = await codingApi.saveGroups(problem.id, groups.map(({ count, ...g }) => ({ ...g, points: Number(g.points) || 0 })));
      onChanged(p);
      setGroups(p.groups.map(({ tests, ...g }) => ({ ...g, count: tests.length })));
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="stack">
      {error && <Alert tone="danger">{error}</Alert>}
      <div className="table-container">
        <table className="data-table compact-table">
          <thead>
            <tr><th>Group</th><th>Points</th><th>Scoring</th><th>Sample</th><th>Tests</th><th><span className="visually-hidden">Remove</span></th></tr>
          </thead>
          <tbody>
            {groups.map((g, i) => (
              <tr key={g.id || `new-${i}`}>
                <td><input className="form-input" aria-label="Group name" value={g.name} maxLength={40}
                           onChange={(e) => set(i, { name: e.target.value })} /></td>
                <td><input className="form-input num-input" type="number" min="0" step="any" aria-label={`${g.name} points`}
                           value={g.points} onChange={(e) => set(i, { points: e.target.value })} /></td>
                <td>
                  <select className="form-select" aria-label={`${g.name} scoring`} value={g.scoring}
                          onChange={(e) => set(i, { scoring: e.target.value })}>
                    <option value="proportional">Per test passed</option>
                    <option value="all_or_nothing">All or nothing</option>
                  </select>
                </td>
                <td><input type="checkbox" aria-label={`${g.name} is shown to students`} checked={g.is_sample}
                           onChange={(e) => set(i, { is_sample: e.target.checked })} /></td>
                <td className="muted">{g.count ?? 0}</td>
                <td>
                  <button type="button" className="btn btn-ghost btn-sm btn-icon" aria-label={`Remove ${g.name}`}
                          disabled={g.count > 0} title={g.count > 0 ? 'Move or delete its tests first' : 'Remove the group'}
                          onClick={() => setGroups((gs) => gs.filter((_, j) => j !== i))}>
                    <Trash2 size={14} aria-hidden="true" />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="flex-between">
        <button type="button" className="btn btn-secondary btn-sm"
                onClick={() => setGroups([...groups, { name: `group${groups.length + 1}`, points: 0, scoring: 'proportional', is_sample: false, count: 0 }])}>
          <Plus size={14} aria-hidden="true" /> Add group
        </button>
        <span className="muted">Total {Number(total.toFixed(2))} points (scaled to each assessment's points)</span>
        <button type="button" className="btn btn-primary btn-sm" onClick={save} disabled={busy || !dirty}>
          {busy ? 'Saving…' : 'Save groups'}
        </button>
      </div>
      <p className="form-hint">Sample groups are shown to students and used by Run. They usually carry 0 points. In an all-or-nothing group, judging stops at the first failed test.</p>
    </div>
  );
}

function TestPreview({ problem, test }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  React.useEffect(() => {
    const c = new AbortController();
    Promise.all([
      codingApi.readTest(problem.id, test.id, 'input', c.signal),
      test.has_answer ? codingApi.readTest(problem.id, test.id, 'answer', c.signal) : Promise.resolve(null),
    ]).then(([input, answer]) => setData({ input, answer })).catch((err) => {
      if (err.name !== 'AbortError') setError(err.message);
    });
    return () => c.abort();
  }, [problem.id, test.id, test.has_answer]);
  if (error) return <Alert tone="danger">{error}</Alert>;
  if (!data) return <LoadingRow>Loading…</LoadingRow>;
  const block = (label, d, which) => (
    <div className="io-block">
      <div className="io-label">
        {label}
        <a className="btn btn-ghost btn-sm" href={codingApi.testDownloadUrl(problem.id, test.id, which)} download>
          <Download size={13} aria-hidden="true" /> Download
        </a>
      </div>
      <pre className="io-pre">{d.text}{d.truncated ? '\n…' : ''}</pre>
    </div>
  );
  if (problem.kind === 'web') {
    return (
      <div className="grid-2">
        <div className="io-block"><div className="io-label">What it does</div><WebTestSteps text={data.input.text} /></div>
        {block('Test (JSON)', data.input, 'input')}
      </div>
    );
  }
  return (
    <div className="grid-2">
      {block('Input', data.input, 'input')}
      {data.answer ? block('Answer', data.answer, 'answer') : <p className="muted">No answer yet: generate it from the main solution.</p>}
    </div>
  );
}

function AddTest({ problem, onChanged, onDone }) {
  const [group, setGroup] = useState(problem.groups.find((g) => !g.is_sample)?.id || problem.groups[0]?.id);
  const [name, setName] = useState('');
  const web = problem.kind === 'web';
  const [input, setInput] = useState(web ? WEB_EXAMPLE : '');
  const [answer, setAnswer] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const add = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onChanged(await problemAfter(codingApi.addTest(problem.id, { input, answer: answer === '' ? null : answer, group, name: name || null }), problem.id, codingApi));
      onDone();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="inset stack" onSubmit={add}>
      {error && <Alert tone="danger">{error}</Alert>}
      <div className="grid-2">
        <div className="form-group">
          <label className="form-label" htmlFor="at-group">Group</label>
          <select id="at-group" className="form-select" value={group} onChange={(e) => setGroup(e.target.value)}>
            {problem.groups.map((g) => <option key={g.id} value={g.id}>{g.name}{g.is_sample ? ' (sample)' : ''}</option>)}
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="at-name">Name (optional)</label>
          <input id="at-name" className="form-input" value={name} maxLength={40} onChange={(e) => setName(e.target.value)} placeholder="Numbered if left empty" />
        </div>
      </div>
      {web ? (
        <div className="form-group">
          <label className="form-label" htmlFor="at-in">Test (JSON)</label>
          <textarea id="at-in" className="form-textarea mono" rows={12} value={input} onChange={(e) => setInput(e.target.value)} spellCheck={false} />
          <p className="form-hint">{INPUT_HINT.web} Each test starts on a fresh page.</p>
        </div>
      ) : (
      <div className="grid-2">
        <div className="form-group">
          <label className="form-label" htmlFor="at-in">Input</label>
          <textarea id="at-in" className="form-textarea mono" rows={6} value={input} onChange={(e) => setInput(e.target.value)} />
          <p className="form-hint">{INPUT_HINT[problem.kind]}</p>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="at-ans">Expected answer</label>
          <textarea id="at-ans" className="form-textarea mono" rows={6} value={answer} onChange={(e) => setAnswer(e.target.value)} />
          <p className="form-hint">{ANSWER_HINT[problem.kind]}</p>
        </div>
      </div>
      )}
      <div className="submit-row">
        <button type="button" className="btn btn-secondary" onClick={onDone}>Cancel</button>
        <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? 'Adding…' : 'Add test'}</button>
      </div>
    </form>
  );
}

function GenerateAnswers({ problem, onChanged }) {
  const [job, setJob] = useState(null);
  const [error, setError] = useState(null);
  const running = job && ['queued', 'running'].includes(job.status);
  const missing = problem.groups.reduce((n, g) => n + g.tests.filter((t) => !t.has_answer).length, 0);
  const main = problem.solutions.find((s) => s.is_main);

  React.useEffect(() => {
    codingApi.problemJobs(problem.id).then((state) => setJob(state.generate)).catch(() => {});
  }, [problem.id]);

  usePolling(async () => {
    try {
      const state = await codingApi.problemJobs(problem.id);
      setJob(state.generate);
      if (state.generate && !['queued', 'running'].includes(state.generate.status)) {
        if (state.generate.status === 'failed') setError(state.generate.error || 'Generating the answers failed.');
        onChanged(await codingApi.problem(problem.id));
      }
    } catch (err) {
      setError(err.message);
    }
  }, running, 1000);

  const start = async () => {
    setError(null);
    try {
      await codingApi.generateAnswers(problem.id);
      setJob({ status: 'queued' });
    } catch (err) {
      setError(err.message);
    }
  };

  return (
    <div className="inset generate">
      <div className="flex-between">
        <div>
          <strong>Generate answers</strong>
          <p className="muted form-hint">
            {main ? `Runs the main solution, “${main.name}”, twice on every test and keeps the output when both runs agree.`
              : 'Add a main reference solution first (Solutions tab).'}
            {missing > 0 && ` ${missing} ${missing === 1 ? 'test has' : 'tests have'} no answer.`}
          </p>
        </div>
        <button type="button" className="btn btn-secondary btn-sm" onClick={start} disabled={!main || running}>
          <Sparkles size={14} aria-hidden="true" /> {running ? 'Generating…' : 'Generate answers'}
        </button>
      </div>
      {running && job.progress && <ProgressBar value={(job.progress.done / job.progress.total) * 100} label="Generating answers" />}
      {error && <Alert tone="danger">{error}</Alert>}
    </div>
  );
}

export default function ProblemTests({ problem, onChanged }) {
  const [adding, setAdding] = useState(false);
  const [open, setOpen] = useState(null);
  const [checked, setChecked] = useState([]);
  const [replace, setReplace] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const zipRef = useRef(null);

  const upload = async (file) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const before = problem.groups.reduce((n, g) => n + g.tests.length, 0);
      const p = await problemAfter(codingApi.uploadTests(problem.id, file, replace), problem.id, codingApi);
      onChanged(p);
      const after = p.groups.reduce((n, g) => n + g.tests.length, 0);
      setNotice(replace ? `Replaced the tests: ${after} now.` : `Added ${after - before} tests.`);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
      if (zipRef.current) zipRef.current.value = '';
    }
  };

  const remove = async () => {
    setBusy(true);
    setError(null);
    try {
      onChanged(await problemAfter(codingApi.deleteTests(problem.id, checked), problem.id, codingApi));
      setChecked([]);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const toggle = (id) => setChecked((c) => (c.includes(id) ? c.filter((x) => x !== id) : [...c, id]));

  return (
    <div className="stack">
      <section>
        <h3 className="section-title">Groups and points</h3>
        <GroupsEditor key={problem.version} problem={problem} onChanged={onChanged} />
      </section>

      <section className="stack">
        <div className="flex-between">
          <h3 className="section-title">Tests</h3>
          <div className="page-actions">
            {checked.length > 0 && (
              <button type="button" className="btn btn-danger btn-sm" onClick={remove} disabled={busy}>
                <Trash2 size={14} aria-hidden="true" /> Delete {checked.length}
              </button>
            )}
            <input ref={zipRef} type="file" accept=".zip" hidden onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => zipRef.current?.click()} disabled={busy}>
              <FileUp size={14} aria-hidden="true" /> {busy ? 'Uploading…' : 'Upload ZIP'}
            </button>
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => setAdding(true)} disabled={adding}>
              <Plus size={14} aria-hidden="true" /> Add test
            </button>
          </div>
        </div>
        <Switch id="pt-replace" checked={replace} onChange={setReplace} title="Replace the tests when uploading"
                description="A ZIP can hold 1.in + 1.out (or .ans), HackerRank's input/ and output/ folders, or Polygon's tests/01 + 01.a. Folders become groups." />
        {error && <Alert tone="danger">{error}</Alert>}
        {notice && <Alert tone="success">{notice}</Alert>}
        {adding && <AddTest problem={problem} onChanged={onChanged} onDone={() => setAdding(false)} />}
        {problem.kind !== 'web' && <GenerateAnswers problem={problem} onChanged={onChanged} />}
        {problem.groups.map((g) => (
          <div key={g.id} className="test-group">
            <div className="test-group-head">
              <strong>{g.name}</strong>
              <span className="muted">{g.is_sample ? 'shown to students' : 'hidden'} · {g.points} points · {g.tests.length} tests</span>
            </div>
            {g.tests.length === 0 ? <p className="muted test-empty">No tests in this group.</p> : (
              <ul className="test-list">
                {g.tests.map((t) => (
                  <li key={t.id} className="test-row">
                    <div className="test-head">
                      <input type="checkbox" aria-label={`Select test ${t.name}`} checked={checked.includes(t.id)} onChange={() => toggle(t.id)} />
                      <button type="button" className="test-toggle" aria-expanded={open === t.id} onClick={() => setOpen(open === t.id ? null : t.id)}>
                        {open === t.id ? <ChevronDown size={15} aria-hidden="true" /> : <ChevronRight size={15} aria-hidden="true" />}
                        <span className="test-name">{t.name}</span>
                      </button>
                      <span className="test-stat muted">{formatFileSize(t.input_size)} in</span>
                      {problem.kind !== 'web' && (
                        <span className="test-stat">{t.has_answer ? <span className="muted">{formatFileSize(t.answer_size)} answer</span>
                          : <span className="badge badge-warning">No answer</span>}</span>
                      )}
                    </div>
                    {open === t.id && <div className="test-body"><TestPreview problem={problem} test={t} /></div>}
                  </li>
                ))}
              </ul>
            )}
          </div>
        ))}
      </section>
    </div>
  );
}
