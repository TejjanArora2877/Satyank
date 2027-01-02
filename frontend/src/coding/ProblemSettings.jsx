import React, { useMemo, useState } from 'react';
import { Plus, Save, Trash2 } from 'lucide-react';
import { Alert, SegmentedControl, Switch } from '../components/ui';
import CodeEditor from './CodeEditor';
import Statement from './Statement';
import { codingApi } from './codingApi';
import { CHECKERS, TYPES } from './problemShared';
import { useLanguages } from './useLanguages';

function useSave(problem, onSaved) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [saved, setSaved] = useState(false);
  const save = async (fields) => {
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      onSaved(await codingApi.updateProblem(problem.id, fields));
      setSaved(true);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, saved, save };
}

function SaveRow({ busy, dirty, saved, onSave, note }) {
  return (
    <div className="submit-row">
      {note && <span className="muted form-hint">{note}</span>}
      {saved && !dirty && <span className="muted">Saved.</span>}
      <button type="button" className="btn btn-primary" onClick={onSave} disabled={busy || !dirty}>
        <Save size={15} aria-hidden="true" /> {busy ? 'Saving…' : 'Save changes'}
      </button>
    </div>
  );
}

const STATEMENT_HELP = 'Markdown: **bold**, `code`, lists, tables, and maths between $…$ or $$…$$. '
  + 'Students see the sample tests under the statement.';

export function ProblemStatement({ problem, onSaved }) {
  const [title, setTitle] = useState(problem.title);
  const [difficulty, setDifficulty] = useState(problem.difficulty || '');
  const [tags, setTags] = useState((problem.tags || []).join(', '));
  const [text, setText] = useState(problem.statement || '');
  const [view, setView] = useState('write');
  const { busy, error, saved, save } = useSave(problem, onSaved);

  const tagList = tags.split(',').map((t) => t.trim()).filter(Boolean);
  const dirty = title !== problem.title || difficulty !== (problem.difficulty || '') || text !== (problem.statement || '')
    || tagList.join(',') !== (problem.tags || []).join(',');

  return (
    <div className="stack">
      {error && <Alert tone="danger">{error}</Alert>}
      <div className="form-row-3">
        <div className="form-group">
          <label className="form-label" htmlFor="ps-title">Title</label>
          <input id="ps-title" className="form-input" value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="ps-diff">Difficulty</label>
          <select id="ps-diff" className="form-select" value={difficulty} onChange={(e) => setDifficulty(e.target.value)}>
            <option value="">Not set</option>
            <option value="easy">Easy</option>
            <option value="medium">Medium</option>
            <option value="hard">Hard</option>
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="ps-tags">Tags</label>
          <input id="ps-tags" className="form-input" value={tags} onChange={(e) => setTags(e.target.value)} placeholder="arrays, sorting" />
        </div>
      </div>
      <div className="form-group">
        <div className="flex-between">
          <span className="form-label" id="ps-statement-label">Statement</span>
          <SegmentedControl label="Statement view" value={view} onChange={setView}
                            options={[{ value: 'write', label: 'Write' }, { value: 'preview', label: 'Preview' }]} />
        </div>
        {view === 'write' ? (
          <textarea className="form-textarea mono statement-input" aria-labelledby="ps-statement-label" rows={16} value={text}
                    onChange={(e) => setText(e.target.value)}
                    placeholder={'Read two integers a and b and print their sum.\n\n## Input\nOne line with a and b.\n\n## Output\nOne number.\n\n## Constraints\n$-10^9 \\le a, b \\le 10^9$'} />
        ) : (
          <div className="inset statement-preview"><Statement text={text} /></div>
        )}
        <p className="form-hint">{STATEMENT_HELP}</p>
      </div>
      <SaveRow busy={busy} dirty={dirty} saved={saved}
               onSave={() => save({ title: title.trim(), difficulty, tags: tagList, statement: text })} />
    </div>
  );
}

function SignatureEditor({ value, onChange }) {
  const sig = value || { function: 'solve', params: [], returns: 'int' };
  const set = (patch) => onChange({ ...sig, ...patch });
  const setParam = (i, patch) => set({ params: sig.params.map((p, j) => (j === i ? { ...p, ...patch } : p)) });
  const isVoid = sig.returns === 'void';
  return (
    <fieldset className="form-group signature">
      <legend className="form-label">Function signature</legend>
      <div className="form-row-3">
        <div className="form-group">
          <label className="form-label" htmlFor="sig-name">Function name</label>
          <input id="sig-name" className="form-input mono" value={sig.function} onChange={(e) => set({ function: e.target.value })} />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="sig-returns">Returns</label>
          <select id="sig-returns" className="form-select" value={sig.returns}
                  onChange={(e) => set({ returns: e.target.value, output: e.target.value === 'void' ? sig.params[0]?.name : undefined })}>
            {TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
            <option value="void">nothing (changes a parameter)</option>
          </select>
        </div>
        {isVoid && (
          <div className="form-group">
            <label className="form-label" htmlFor="sig-output">Parameter it changes</label>
            <select id="sig-output" className="form-select" value={sig.output || ''} onChange={(e) => set({ output: e.target.value })}>
              {sig.params.map((p) => <option key={p.name} value={p.name}>{p.name}</option>)}
            </select>
          </div>
        )}
      </div>
      <table className="data-table compact-table">
        <thead><tr><th>Parameter</th><th>Type</th><th><span className="visually-hidden">Remove</span></th></tr></thead>
        <tbody>
          {sig.params.map((p, i) => (
            <tr key={i}>
              <td><input className="form-input mono" aria-label={`Parameter ${i + 1} name`} value={p.name}
                         onChange={(e) => setParam(i, { name: e.target.value })} /></td>
              <td>
                <select className="form-select" aria-label={`Parameter ${i + 1} type`} value={p.type}
                        onChange={(e) => setParam(i, { type: e.target.value })}>
                  {TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
                </select>
              </td>
              <td>
                <button type="button" className="btn btn-ghost btn-sm btn-icon" aria-label={`Remove ${p.name || 'parameter'}`}
                        onClick={() => set({ params: sig.params.filter((_, j) => j !== i) })}>
                  <Trash2 size={14} aria-hidden="true" />
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <button type="button" className="btn btn-secondary btn-sm" disabled={sig.params.length >= 12}
              onClick={() => set({ params: [...sig.params, { name: `arg${sig.params.length + 1}`, type: 'int' }] })}>
        <Plus size={14} aria-hidden="true" /> Add parameter
      </button>
      <p className="form-hint">
        Each test's input has one JSON value per parameter, one per line, for example <code>[2,7,11,15]</code> then <code>9</code>.
        Trees are level order with null for gaps: <code>[1,null,2]</code>.
      </p>
    </fieldset>
  );
}

function ProgramField({ id, label, hint, value, onChange, languages, allowSql = false }) {
  const langs = (languages || []).filter((l) => l.family !== 'web' && (allowSql || l.family !== 'sql'));
  const current = langs.find((l) => l.id === value.language);
  return (
    <div className="form-group">
      <div className="flex-between">
        <label className="form-label" htmlFor={id}>{label}</label>
        <select id={id} className="form-select form-select-sm" value={value.language}
                onChange={(e) => onChange({ ...value, language: e.target.value })}>
          {langs.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
        </select>
      </div>
      <CodeEditor value={value.source || ''} language={current?.editor} resetKey={id}
                  onChange={(source) => onChange({ ...value, source })} minHeight={180} maxHeight={420} />
      {hint && <p className="form-hint">{hint}</p>}
    </div>
  );
}

function sameJson(a, b) {
  return JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
}

export function ProblemSettings({ problem, onSaved }) {
  const { languages } = useLanguages();
  const [limits, setLimits] = useState({
    time_limit_ms: problem.time_limit_ms, memory_mb: problem.memory_mb, output_limit_mb: problem.output_limit_mb,
  });
  const [files, setFiles] = useState({ input_file: problem.input_file || '', output_file: problem.output_file || '' });
  const [checker, setChecker] = useState(problem.checker);
  const [validator, setValidator] = useState(problem.validator);
  const [langs, setLangs] = useState(problem.languages || []);
  const [signature, setSignature] = useState(problem.signature);
  const { busy, error, saved, save } = useSave(problem, onSaved);

  const web = problem.kind === 'web';
  const usable = useMemo(() => (languages || []).filter((l) => (problem.kind === 'sql' ? l.family === 'sql'
    : problem.kind === 'web' ? l.family === 'web'
      : problem.kind === 'function' ? l.functions : l.family !== 'sql' && l.family !== 'web')), [languages, problem.kind]);
  const checkers = CHECKERS.filter((c) => c.kinds.includes(problem.kind));

  const fields = {
    ...limits,
    ...(problem.kind === 'stdio' ? { input_file: files.input_file.trim() || null, output_file: files.output_file.trim() || null } : {}),
    ...(web ? {} : { checker, validator }), languages: langs,
    ...(problem.kind === 'function' ? { signature } : {}),
  };
  const dirty = Object.entries(fields).some(([k, v]) => !sameJson(v, k.endsWith('_file') ? problem[k] || null : problem[k]));

  const setOption = (key, v) => setChecker({ ...checker, options: { ...(checker.options || {}), [key]: v } });
  const numberOption = (key, label, placeholder) => (
    <div className="form-group">
      <label className="form-label" htmlFor={`co-${key}`}>{label}</label>
      <input id={`co-${key}`} className="form-input" type="number" step="any" min="0" placeholder={placeholder}
             value={checker.options?.[key] ?? ''} onChange={(e) => setOption(key, e.target.value === '' ? undefined : Number(e.target.value))} />
    </div>
  );

  return (
    <div className="stack">
      {error && <Alert tone="danger">{error}</Alert>}
      <Alert tone="info">{web ? 'Changing limits makes a new version: the problem goes back to draft until it is validated again.'
        : 'Changing limits, the checker, the validator or the signature makes a new version: the problem goes back to draft until it is validated again.'}</Alert>

      <fieldset className="form-group">
        <legend className="form-label">Limits</legend>
        <div className="form-row-3">
          <div className="form-group">
            <label className="form-label" htmlFor="pl-time">{web ? 'Time for each test (ms)' : 'Time limit (ms, for C and C++)'}</label>
            <input id="pl-time" className="form-input" type="number" min="100" max="20000" value={limits.time_limit_ms}
                   onChange={(e) => setLimits({ ...limits, time_limit_ms: Number(e.target.value) })} />
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="pl-mem">{web ? 'Page memory (MB)' : 'Memory (MB)'}</label>
            <input id="pl-mem" className="form-input" type="number" min="16" max="2048" value={limits.memory_mb}
                   onChange={(e) => setLimits({ ...limits, memory_mb: Number(e.target.value) })} />
          </div>
          {!web && (
            <div className="form-group">
              <label className="form-label" htmlFor="pl-out">Output (MB)</label>
              <input id="pl-out" className="form-input" type="number" min="1" max="256" step="any" value={limits.output_limit_mb}
                     onChange={(e) => setLimits({ ...limits, output_limit_mb: Number(e.target.value) })} />
            </div>
          )}
        </div>
        <p className="form-hint">{web ? 'A test that takes longer, such as a page stuck in a loop, gets Time limit exceeded. Each test has the time for all of its steps.'
          : "Other languages get more time: Java 2×, JavaScript and TypeScript 3×, Python 5×, plus each language's measured start-up time."}</p>
      </fieldset>

      {problem.kind === 'stdio' && (
        <fieldset className="form-group">
          <legend className="form-label">Files instead of standard input and output (optional)</legend>
          <div className="grid-2">
            <div className="form-group">
              <label className="form-label" htmlFor="pf-in">Input file name</label>
              <input id="pf-in" className="form-input mono" value={files.input_file} placeholder="input.txt"
                     onChange={(e) => setFiles({ ...files, input_file: e.target.value })} />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="pf-out">Output file name</label>
              <input id="pf-out" className="form-input mono" value={files.output_file} placeholder="output.txt"
                     onChange={(e) => setFiles({ ...files, output_file: e.target.value })} />
            </div>
          </div>
        </fieldset>
      )}

      {problem.kind === 'function' && <SignatureEditor value={signature} onChange={setSignature} />}

      {!web && (
      <fieldset className="form-group">
        <legend className="form-label">How answers are checked</legend>
        <select className="form-select" aria-label="Checker" value={checker.kind}
                onChange={(e) => setChecker(e.target.value === 'custom'
                  ? { kind: 'custom', language: 'cpp', source: checker.source || '', options: {} }
                  : { kind: e.target.value, options: {} })}>
          {checkers.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}
        </select>
        {checker.kind === 'float' && (
          <div className="grid-2">
            {numberOption('abs_tol', 'Absolute tolerance', '1e-6')}
            {numberOption('rel_tol', 'Relative tolerance', '1e-6')}
          </div>
        )}
        {checker.kind === 'json_struct' && (
          <>
            <div className="grid-2">
              {numberOption('float_abs', 'Absolute tolerance for decimals', '1e-6')}
              {numberOption('float_rel', 'Relative tolerance for decimals', '1e-6')}
            </div>
            <Switch id="co-unordered" checked={Boolean(checker.options?.unordered)} onChange={(v) => setOption('unordered', v)}
                    title="Any order" description="A returned list is accepted in any order." />
          </>
        )}
        {checker.kind === 'sql_resultset' && (
          <>
            <Switch id="co-ordered" checked={Boolean(checker.options?.ordered)} onChange={(v) => setOption('ordered', v)}
                    title="Row order matters" description="Turn on when the query must use ORDER BY." />
            <Switch id="co-names" checked={Boolean(checker.options?.check_names)} onChange={(v) => setOption('check_names', v)}
                    title="Column names must match" />
          </>
        )}
        {checker.kind === 'custom' && (
          <ProgramField id="pc-checker" label="Checker program" languages={languages} value={checker}
                        onChange={(v) => setChecker({ ...v, kind: 'custom', options: {} })}
                        hint="It is run as: checker input output answer. Exit 0 accepts, 1 or 2 is a wrong answer, 7 gives partial credit (start the message with the share, 0 to 1), anything else is a judge error. The message goes to standard error. testlib.h works for C++." />
        )}
      </fieldset>
      )}

      {problem.kind !== 'sql' && !web && (
        <fieldset className="form-group">
          <legend className="form-label">Input validator (optional)</legend>
          <Switch id="pv-on" checked={Boolean(validator)} title="Check every test input"
                  description="A program that reads an input and exits 0 if it follows the constraints. Validation then checks every test with it."
                  onChange={(on) => setValidator(on ? { language: 'python', source: 'import sys\n\ndata = sys.stdin.read().split()\nassert len(data) == 2\nfor x in data:\n    assert -10**9 <= int(x) <= 10**9\n' } : null)} />
          {validator && <ProgramField id="pv-src" label="Validator program" languages={languages} value={validator} onChange={setValidator} />}
        </fieldset>
      )}

      {problem.kind !== 'sql' && (
        <fieldset className="form-group">
          <legend className="form-label">Languages students may use</legend>
          <p className="form-hint">Leave all unticked to allow every language.</p>
          <div className="check-grid">
            {usable.map((l) => (
              <label key={l.id} className="check-row">
                <input type="checkbox" checked={langs.includes(l.id)}
                       onChange={(e) => setLangs(e.target.checked ? [...langs, l.id] : langs.filter((x) => x !== l.id))} />
                <span>{l.name}{l.available ? '' : <span className="muted">{l.installable ? ' (not installed)' : ' (not offered here)'}</span>}</span>
              </label>
            ))}
          </div>
        </fieldset>
      )}

      <SaveRow busy={busy} dirty={dirty} saved={saved} onSave={() => save(fields)} />
    </div>
  );
}
