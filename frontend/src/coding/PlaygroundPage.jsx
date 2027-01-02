import React, { useEffect, useRef, useState } from 'react';
import { Play } from 'lucide-react';
import { Alert, LoadingRow, PageHeader } from '../components/ui';
import CodeEditor from './CodeEditor';
import JudgmentView from './JudgmentView';
import { codingApi } from './codingApi';
import { useJudgment } from './useJudgment';
import { useLanguages } from './useLanguages';

const DRAFT_KEY = 'satyank.playground';

function loadDraft() {
  try {
    return JSON.parse(localStorage.getItem(DRAFT_KEY)) || {};
  } catch {
    return {};
  }
}

const keepHere = (draft) => localStorage.setItem(DRAFT_KEY, JSON.stringify(draft));

// Try any code with your own input, in the same sandbox and limits students get. Teachers'
// by default; students pass their own routes and keep the draft on the server.
export default function PlaygroundPage({
  title = 'Code playground',
  subtitle = "Run any program with your own input, in the same sandbox and limits as students' code (5 s, 256 MB).",
  initialDraft, onDraft = keepHere, runCode = codingApi.playgroundRun, fetchJudgment, fetchLanguages,
}) {
  const { languages, error: langError } = useLanguages(fetchLanguages);
  const [draft] = useState(() => initialDraft || loadDraft());
  const changed = useRef(false);
  const [language, setLanguage] = useState(draft.language || 'python');
  const [sources, setSources] = useState(draft.sources || {});
  const [stdin, setStdin] = useState(draft.stdin || '');
  const [resetKey, setResetKey] = useState(0);
  const [judgmentId, setJudgmentId] = useState(null);
  const [error, setError] = useState(null);
  const { judgment, error: judgeError, pending } = useJudgment(judgmentId, fetchJudgment);
  const consoleRef = useRef(null);

  // SQL needs a problem's tables and web pages a browser: neither runs here
  const runnable = (languages || []).filter((l) => l.family !== 'sql' && l.family !== 'web');
  const current = runnable.find((l) => l.id === language);
  const source = sources[language] ?? current?.template ?? '';

  useEffect(() => {
    // Not on the first render: nothing has changed yet
    if (changed.current) onDraft({ language, sources, stdin });
    changed.current = true;
  }, [language, sources, stdin, onDraft]);

  // A language's template appears once the list has loaded
  useEffect(() => { setResetKey((k) => k + 1); }, [languages]);

  const run = async () => {
    if (pending) return;
    setError(null);
    try {
      const res = await runCode({ language, source, stdin });
      setJudgmentId(res.judgment_id);
      // When the console sits under the editor (narrow windows), bring it into view
      consoleRef.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    } catch (err) {
      setError(err.message);
    }
  };

  if (langError) return <Alert tone="danger">{langError}</Alert>;
  if (!languages) return <LoadingRow>Loading languages…</LoadingRow>;

  return (
    <div>
      <PageHeader
        title={title}
        subtitle={subtitle}
      />
      <div className="workspace">
        <section className="card workspace-editor">
          <div className="workspace-bar">
            <label className="visually-hidden" htmlFor="pg-lang">Language</label>
            <select id="pg-lang" className="form-select form-select-sm" value={language}
                    onChange={(e) => { setLanguage(e.target.value); setResetKey((k) => k + 1); }}>
              {runnable.map((l) => (
                <option key={l.id} value={l.id} disabled={!l.available}>
                  {l.name}{l.available ? '' : (l.installable ? ' (not installed)' : ' (not offered here)')}
                </option>
              ))}
            </select>
            <span className="muted workspace-hint">Ctrl+Enter runs</span>
            <button type="button" className="btn btn-primary btn-sm" onClick={run} disabled={pending || !current?.available}>
              <Play size={14} aria-hidden="true" />
              {pending ? 'Running…' : 'Run'}
            </button>
          </div>
          {current && !current.available && <Alert tone="warning">{current.unavailable_reason}</Alert>}
          <CodeEditor value={source} resetKey={`${language}-${resetKey}`} language={current?.editor}
                      onChange={(text) => setSources((s) => ({ ...s, [language]: text }))} onRun={run} minHeight={260} maxHeight={640} />
        </section>
        <section className="card workspace-console" ref={consoleRef}>
          <label className="form-label" htmlFor="pg-stdin">Input</label>
          <textarea id="pg-stdin" className="form-textarea mono" rows={5} value={stdin}
                    onChange={(e) => setStdin(e.target.value)} placeholder="What the program reads from standard input" />
          <div className="console-result">
            {error && <Alert tone="danger">{error}</Alert>}
            {!judgmentId && !error && <p className="muted">Run the program to see its output here.</p>}
            <JudgmentView judgment={judgment} error={judgeError} pending={pending} compact />
          </div>
        </section>
      </div>
    </div>
  );
}
