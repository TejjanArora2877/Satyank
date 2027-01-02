import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ChevronLeft, Play, Send } from 'lucide-react';
import { isAbortError } from '../api';
import ConfirmModal from '../components/ConfirmModal';
import { Alert, LoadingRow, SegmentedControl, Switch, formatDateTime } from '../components/ui';
import SourceEditor from '../coding/SourceEditor';
import JudgmentView, { VerdictChip } from '../coding/JudgmentView';
import Statement from '../coding/Statement';
import WebTestSteps from '../web/WebTestSteps';
import { useJudgment } from '../coding/useJudgment';
import { preferredLanguage, rememberLanguage } from '../coding/useLanguages';
import { studentApi } from './studentApi';
import { deadlineText, fmtPoints } from './studentShared';
import { Countdown, FullscreenGate, logActivity, useActivityLog } from './timed';

const AUTOSAVE_MS = 15000;

function formatLimit(ms) {
  return ms >= 1000 ? `${ms / 1000} s` : `${ms} ms`;
}

function Samples({ samples, kind }) {
  if (!samples.length) return null;
  return (
    <div className="stack">
      {samples.map((s, i) => (
        <div key={s.name} className="sample">
          <h3 className="section-title">{kind === 'web' ? `Sample test ${i + 1}` : `Sample ${i + 1}`}</h3>
          {kind === 'web' ? <WebTestSteps text={s.input?.text} /> : <div className="sample-io">
            <div className="io-block"><div className="io-label">Input</div><pre className="io-pre">{s.input?.text}</pre></div>
            <div className="io-block"><div className="io-label">Output</div><pre className="io-pre">{s.answer?.text}</pre></div>
          </div>}
        </div>
      ))}
    </div>
  );
}

export default function Workspace() {
  const { aid, pid } = useParams();
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [language, setLanguage] = useState(null);
  const [sources, setSources] = useState({});
  const [saved, setSaved] = useState(null);          // when the draft was last saved
  const [custom, setCustom] = useState(false);
  const [stdin, setStdin] = useState('');
  const [judgmentId, setJudgmentId] = useState(null);
  const [history, setHistory] = useState([]);
  const [sendError, setSendError] = useState(null);
  const [view, setView] = useState('problem');      // narrow windows: one pane at a time
  const [opening, setOpening] = useState(null);     // an earlier submission to load into the editor
  const [loads, setLoads] = useState(0);            // bumped when one is opened: the editor reloads
  const [attempt, setAttempt] = useState(null);     // timed tests: this student's attempt
  const [timeUp, setTimeUp] = useState(false);
  const closed = useRef(false);                     // nothing more is accepted: stop saving
  const dirty = useRef({});
  const sourcesRef = useRef(sources);
  sourcesRef.current = sources;
  const { judgment, error: judgeError, pending } = useJudgment(judgmentId, studentApi.judgment);

  // The problem, with any drafts
  useEffect(() => {
    const c = new AbortController();
    studentApi.problem(aid, pid, c.signal).then((d) => {
      setData(d);
      setAttempt(d.attempt);
      const fromDrafts = Object.fromEntries(d.drafts.map((x) => [x.language, x.source]));
      setSources(fromDrafts);
      const usable = d.languages.filter((l) => l.available);
      const last = d.drafts.find((x) => usable.some((l) => l.id === x.language))?.language;
      setLanguage(last || preferredLanguage(d.languages));
      if (d.drafts.length) setSaved(d.drafts[0].updated_at);
    }).catch((err) => { if (!isAbortError(err)) setError(err.message); });
    return () => c.abort();
  }, [aid, pid]);

  // Starter code for a language without a draft
  useEffect(() => {
    if (!language || sources[language] != null) return undefined;
    const c = new AbortController();
    studentApi.starter(aid, pid, language, c.signal)
      .then((r) => setSources((s) => ({ ...s, [language]: s[language] ?? r.source })))
      .catch((err) => { if (!isAbortError(err)) setError(err.message); });
    return () => c.abort();
  }, [aid, pid, language, sources]);

  const loadHistory = useCallback(() => studentApi.history(aid, pid).then(setHistory).catch(() => {}), [aid, pid]);
  useEffect(() => { loadHistory(); }, [loadHistory]);
  useEffect(() => { if (judgment && !pending) loadHistory(); }, [pending]); // eslint-disable-line react-hooks/exhaustive-deps

  // Autosave: every 15 s, and when leaving the page
  const saveDrafts = useCallback(async () => {
    if (closed.current) return;
    const langs = Object.keys(dirty.current).filter((l) => dirty.current[l]);
    for (const lang of langs) {
      dirty.current[lang] = false;
      try {
        const r = await studentApi.saveDraft(aid, pid, { language: lang, source: sourcesRef.current[lang] ?? '' });
        setSaved(r.saved_at);
      } catch {
        dirty.current[lang] = true;
      }
    }
  }, [aid, pid]);
  useEffect(() => {
    const t = setInterval(saveDrafts, AUTOSAVE_MS);
    return () => { clearInterval(t); saveDrafts(); };
  }, [saveDrafts]);

  // Timed tests: pick up extra time, or a teacher ending the attempt
  const timed = data?.assignment.mode === 'timed';
  useEffect(() => {
    if (!timed) return undefined;
    const c = new AbortController();
    const t = setInterval(() => studentApi.assignment(aid, c.signal).then((x) => setAttempt(x.attempt)).catch(() => {}), 30000);
    return () => { c.abort(); clearInterval(t); };
  }, [timed, aid]);
  useEffect(() => {
    if (!attempt) return;
    if (attempt.active && attempt.remaining_seconds > 0) { setTimeUp(false); closed.current = false; }
    if (!attempt.active) closed.current = true;
  }, [attempt]);
  const onTimeUp = useCallback(async () => {
    await saveDrafts();                 // inside the grace period, so it is what gets submitted
    closed.current = true;
    setTimeUp(true);
  }, [saveDrafts]);
  const logging = Boolean(timed && attempt?.active && data?.assignment.log_activity);
  useActivityLog(aid, logging);
  const onActivity = useCallback((kind, extra) => logActivity(aid, kind, { ...extra, problem_id: pid }), [aid, pid]);

  const edit = (text) => {
    setSources((s) => ({ ...s, [language]: text }));
    dirty.current[language] = true;
  };

  const send = async (submit) => {
    if (pending || !language || !data) return;
    if (submit && !(timed ? attempt?.active && !timeUp : data.assignment.accepts_work)) return;
    setSendError(null);
    try {
      const body = { language, source: sources[language] || '' };
      if (!submit && custom) body.stdin = stdin;
      const res = submit ? await studentApi.submit(aid, pid, body) : await studentApi.run(aid, pid, body);
      dirty.current[language] = false;                      // the server saved it as the draft
      setSaved(new Date().toISOString());
      setJudgmentId(res.judgment_id);
      setView('code');
      if (submit) setData((d) => ({ ...d, submissions_used: d.submissions_used + 1 }));
    } catch (err) {
      setSendError(err.message);
    }
  };

  const openSubmission = async (h) => {
    try {
      const s = await studentApi.source(h.id);
      setLanguage(s.language);
      setSources((x) => ({ ...x, [s.language]: s.source }));
      setLoads((n) => n + 1);
      dirty.current[s.language] = true;
      setOpening(null);
    } catch (err) {
      setSendError(err.message);
      setOpening(null);
    }
  };

  if (error) return <Alert tone="danger">{error}</Alert>;
  if (!data) return <LoadingRow>Loading the problem…</LoadingRow>;
  const { assignment: a, problem: p } = data;
  const working = timed ? Boolean(attempt?.active) && !timeUp : a.accepts_work;
  const lang = data.languages.find((l) => l.id === language);
  const max = a.max_submissions;
  const left = max ? max - data.submissions_used : null;
  const canSubmit = working && p.ready && (left == null || left > 0) && lang?.available;
  const submitNote = timed && !working ? (attempt?.finish_reason === 'teacher' ? 'Your teacher ended your test.' : 'Your time is up.')
    : !working ? 'This assignment is closed.' : !p.ready ? 'Your teacher is changing this problem.'
    : left === 0 ? 'No submissions left.' : null;

  return (
    <div className="solve">
      <div className="solve-top">
        <Link to={`/a/${aid}`} className="back-link"><ChevronLeft size={15} aria-hidden="true" /> {a.title}</Link>
        <div className="flex-between solve-title-row">
          <h1 className="solve-title">{p.key}. {p.title}</h1>
          {timed && <Countdown attempt={attempt} onTimeUp={onTimeUp} />}
        </div>
        <p className="muted solve-meta">
          {fmtPoints(p.points)} points · {p.kind === 'web' ? `each test may take ${formatLimit(p.time_limit_ms)}`
            : `time limit ${formatLimit(lang?.time_limit_ms ?? p.time_limit_ms)}${lang ? ` in ${lang.name}` : ''} · memory ${p.memory_mb} MB`}
          {p.input_file && ` · reads ${p.input_file}`}{p.output_file && ` · writes ${p.output_file}`}{timed ? '' : ` · ${deadlineText(a)}`}
        </p>
        <div className="solve-switch">
          <SegmentedControl label="Show" value={view} onChange={setView}
                            options={[{ value: 'problem', label: 'Problem' }, { value: 'code', label: 'Code' }]} />
        </div>
      </div>
      {timed && !working && (
        <Alert tone="info">{attempt?.finish_reason === 'teacher' ? 'Your teacher ended your test.' : 'Your time is up.'} The latest code in each problem has been submitted for you; you can look at it but not change it.</Alert>
      )}
      <FullscreenGate enabled={timed && a.require_fullscreen && working} />
      <div className={`solve-split show-${view}`}>
        <section className="card solve-statement" aria-label="Problem">
          <Statement text={p.statement} />
          <Samples samples={data.samples} kind={p.kind} />
        </section>
        <section className="card solve-code stack" aria-label="Your code">
          <div className="workspace-bar">
            <label className="visually-hidden" htmlFor="ws-lang">Language</label>
            <select id="ws-lang" className="form-select form-select-sm" value={language || ''}
                    onChange={(e) => { setLanguage(e.target.value); rememberLanguage(e.target.value); }}>
              {data.languages.map((l) => <option key={l.id} value={l.id} disabled={!l.available}>{l.name}{l.available ? '' : ' (not available)'}</option>)}
            </select>
            <span className="muted workspace-hint">{saved ? `Saved ${formatDateTime(saved)}` : 'Saved as you type'}{a.block_paste ? ' · paste only from this editor' : ''}</span>
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => send(false)} disabled={pending || !lang?.available || a.status !== 'published' || (timed && !working)}
                    title="Run on the samples (Ctrl+Enter)">
              <Play size={14} aria-hidden="true" /> Run
            </button>
            <button type="button" className="btn btn-primary btn-sm" onClick={() => send(true)} disabled={pending || !canSubmit}
                    title={submitNote || 'Judge on every test; counts for your grade (Ctrl+Shift+Enter)'}>
              <Send size={14} aria-hidden="true" /> Submit
            </button>
          </div>
          <p className="muted solve-count">
            {submitNote || (max ? `${data.submissions_used} of ${max} submissions used` : `${data.submissions_used} submitted`)}
            {' · '}Run checks the samples; Submit checks every test.
          </p>
          {sources[language] == null ? <LoadingRow>Loading the starter code…</LoadingRow> : (
            <SourceEditor value={sources[language]} lang={lang} resetKey={`${language}:${loads}`} onChange={edit}
                        onRun={() => send(false)} onSubmit={() => send(true)} minHeight={300} maxHeight={620}
                        readOnly={timed && !working} blockPaste={Boolean(a.block_paste)} onActivity={logging ? onActivity : undefined} />
          )}
          {p.kind !== 'sql' && p.kind !== 'web' && (
            <Switch id="ws-custom" checked={custom} onChange={setCustom} title="Run with my own input"
                    description="Run uses the samples unless this is on." />
          )}
          {custom && <textarea className="form-textarea mono" rows={4} aria-label="Your input" value={stdin} onChange={(e) => setStdin(e.target.value)} />}
          {sendError && <Alert tone="danger">{sendError}</Alert>}
          <JudgmentView judgment={judgment} error={judgeError} pending={pending} />
          {history.length > 0 && (
            <div>
              <h3 className="section-title">Your runs and submissions</h3>
              <div className="table-container">
                <table className="data-table compact-table">
                  <thead><tr><th>When</th><th>Kind</th><th>Language</th><th>Result</th><th><span className="visually-hidden">Code</span></th></tr></thead>
                  <tbody>
                    {history.slice(0, 15).map((h) => (
                      <tr key={h.id} className={h.judgment_id === judgmentId ? 'selected' : ''}>
                        <td>
                          <button type="button" className="link-button" onClick={() => setJudgmentId(h.judgment_id)}>{formatDateTime(h.created_at)}</button>
                          {h.days_late > 0 && <div className="cell-sub">Late</div>}
                        </td>
                        <td>{h.kind === 'submit' ? 'Submit' : 'Run'}</td>
                        <td>{h.language}</td>
                        <td>
                          {h.status === 'done' ? <VerdictChip verdict={h.verdict} small /> : <span className="muted">{h.status}</span>}
                          {h.score != null && <span className="muted"> {fmtPoints(h.score)}/{h.max_score}</span>}
                        </td>
                        <td><button type="button" className="btn btn-ghost btn-sm" onClick={() => setOpening(h)}>Open code</button></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </section>
      </div>
      {opening && (
        <ConfirmModal title="Open this code?" confirmLabel="Open" busyLabel="Opening…" icon={Play}
                      onCancel={() => setOpening(null)} onConfirm={() => openSubmission(opening)}>
          It replaces what is in the editor for {opening.language}.
        </ConfirmModal>
      )}
    </div>
  );
}
