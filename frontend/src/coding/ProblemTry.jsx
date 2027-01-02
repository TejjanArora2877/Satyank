import React, { useEffect, useMemo, useState } from 'react';
import { Play, Send } from 'lucide-react';
import { Alert, LoadingRow, Switch, formatDateTime } from '../components/ui';
import SourceEditor from './SourceEditor';
import JudgmentView, { VerdictChip } from './JudgmentView';
import Statement from './Statement';
import { codingApi } from './codingApi';
import { useJudgment } from './useJudgment';
import { preferredLanguage, rememberLanguage, useLanguages } from './useLanguages';

// Solve the problem as a student would: Run uses the samples (or your input), Submit uses every test
export default function ProblemTry({ problem }) {
  const { languages } = useLanguages();
  const allowed = useMemo(() => {
    const usable = (languages || []).filter((l) => (problem.kind === 'sql' ? l.family === 'sql'
      : problem.kind === 'function' ? l.functions : l.family !== 'sql'));
    return problem.languages?.length ? usable.filter((l) => problem.languages.includes(l.id)) : usable;
  }, [languages, problem.kind, problem.languages]);
  const [language, setLanguage] = useState(null);
  const [sources, setSources] = useState({});
  const [custom, setCustom] = useState(false);
  const [stdin, setStdin] = useState('');
  const [judgmentId, setJudgmentId] = useState(null);
  const [history, setHistory] = useState([]);
  const [error, setError] = useState(null);
  const [showStatement, setShowStatement] = useState(false);
  const { judgment, error: judgeError, pending } = useJudgment(judgmentId);

  useEffect(() => {
    if (!language && allowed.length) setLanguage(preferredLanguage(allowed));
  }, [allowed, language]);

  useEffect(() => {
    if (!language || sources[language] != null) return undefined;
    const c = new AbortController();
    codingApi.starter(problem.id, language, c.signal).then((r) => setSources((s) => ({ ...s, [language]: s[language] ?? r.source })))
      .catch((err) => { if (err.name !== 'AbortError') setError(err.message); });
    return () => c.abort();
  }, [language, problem.id, sources]);

  const loadHistory = () => codingApi.mySubmissions(problem.id).then(setHistory).catch(() => {});
  useEffect(() => { loadHistory(); }, [problem.id]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (judgment && !pending) loadHistory(); }, [pending]); // eslint-disable-line react-hooks/exhaustive-deps

  const send = async (submit) => {
    if (pending || !language) return;
    setError(null);
    try {
      const body = { language, source: sources[language] || '' };
      if (!submit && custom) body.stdin = stdin;
      const res = submit ? await codingApi.submit(problem.id, body) : await codingApi.run(problem.id, body);
      setJudgmentId(res.judgment_id);
    } catch (err) {
      setError(err.message);
    }
  };

  if (!languages) return <LoadingRow>Loading languages…</LoadingRow>;
  if (!allowed.length) return <Alert tone="warning">No language can solve this problem: check its settings.</Alert>;
  const lang = allowed.find((l) => l.id === language);

  return (
    <div className="stack try-it">
      <div className="flex-between">
        <p className="muted">Your runs here don't count anywhere. Use them to check the problem works as students will see it.</p>
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => setShowStatement((v) => !v)}>
          {showStatement ? 'Hide the statement' : 'Show the statement'}
        </button>
      </div>
      {showStatement && <div className="inset"><Statement text={problem.statement} /></div>}
      <div className="workspace-bar">
        <label className="visually-hidden" htmlFor="try-lang">Language</label>
        <select id="try-lang" className="form-select form-select-sm" value={language || ''} onChange={(e) => { setLanguage(e.target.value); rememberLanguage(e.target.value); }}>
          {allowed.map((l) => <option key={l.id} value={l.id} disabled={!l.available}>{l.name}{l.available ? '' : (l.installable ? ' (not installed)' : ' (not offered here)')}</option>)}
        </select>
        <span className="muted workspace-hint">Ctrl+Enter runs · Ctrl+Shift+Enter submits</span>
        <button type="button" className="btn btn-secondary btn-sm" onClick={() => send(false)} disabled={pending || !lang?.available}>
          <Play size={14} aria-hidden="true" /> Run
        </button>
        <button type="button" className="btn btn-primary btn-sm" onClick={() => send(true)} disabled={pending || !lang?.available}>
          <Send size={14} aria-hidden="true" /> Submit
        </button>
      </div>
      {sources[language] == null ? <LoadingRow>Loading the starter code…</LoadingRow> : (
        <SourceEditor value={sources[language]} lang={lang} resetKey={language}
                    onChange={(text) => setSources((s) => ({ ...s, [language]: text }))}
                    onRun={() => send(false)} onSubmit={() => send(true)} minHeight={280} maxHeight={560} />
      )}
      {problem.kind !== 'sql' && problem.kind !== 'web' && (
        <Switch id="try-custom" checked={custom} onChange={setCustom} title="Run with my own input"
                description="Run uses the sample tests unless this is on." />
      )}
      {custom && (
        <textarea className="form-textarea mono" rows={4} aria-label="Custom input" value={stdin} onChange={(e) => setStdin(e.target.value)} />
      )}
      {error && <Alert tone="danger">{error}</Alert>}
      <JudgmentView judgment={judgment} error={judgeError} pending={pending} problemId={problem.id} />
      {history.length > 0 && (
        <section>
          <h3 className="section-title">Your recent runs</h3>
          <div className="table-container">
            <table className="data-table compact-table">
              <thead><tr><th>When</th><th>Kind</th><th>Language</th><th>Result</th></tr></thead>
              <tbody>
                {history.slice(0, 10).map((h) => (
                  <tr key={h.id} className={h.judgment_id === judgmentId ? 'selected' : ''}>
                    <td><button type="button" className="link-button" onClick={() => setJudgmentId(h.judgment_id)}>{formatDateTime(h.created_at)}</button></td>
                    <td>{h.kind === 'submit' ? 'Submit' : 'Run'}</td>
                    <td>{h.language}</td>
                    <td>
                      {h.verdict ? <VerdictChip verdict={h.verdict} small /> : <span className="muted">{h.status}</span>}
                      {h.kind === 'submit' && h.score != null && <span className="muted"> {Number(h.score.toFixed(2))}/{h.max_score}</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}
