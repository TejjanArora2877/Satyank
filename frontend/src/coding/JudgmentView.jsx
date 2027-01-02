import React, { useEffect, useMemo, useState } from 'react';
import { ChevronDown, ChevronRight, Clock, Cpu } from 'lucide-react';
import { diffLines } from 'diff';
import { isAbortError } from '../api';
import { Alert, LoadingRow, ProgressBar } from '../components/ui';
import { codingApi, verdictOf } from './codingApi';

export function VerdictChip({ verdict, small }) {
  if (!verdict) return <span className={`verdict verdict-neutral${small ? ' verdict-sm' : ''}`} title="Submitted">{small ? '—' : 'Submitted'}</span>;
  const v = verdictOf(verdict);
  return (
    <span className={`verdict verdict-${v.tone}${small ? ' verdict-sm' : ''}`} title={v.label}>
      {small ? verdict : v.label}
    </span>
  );
}

function formatMs(ms) {
  if (ms == null) return '';
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)} s` : `${ms} ms`;
}

function formatKb(kb) {
  if (!kb) return '';
  return kb >= 1024 ? `${(kb / 1024).toFixed(1)} MB` : `${kb} KB`;
}

function OutputBlock({ label, text }) {
  if (text == null || text === '') return null;
  return (
    <div className="io-block">
      <div className="io-label">{label}</div>
      <pre className="io-pre">{text}</pre>
    </div>
  );
}

// Expected answer vs the program's output, line by line. Teachers' tests are loaded by id;
// a student's result already carries the texts it may show (samples).
function AnswerDiff({ problemId, test }) {
  const [expected, setExpected] = useState(test.answer_text || null);
  const [input, setInput] = useState(test.input_text || null);
  useEffect(() => {
    if (!problemId || !test.test_id) return undefined;
    const controller = new AbortController();
    Promise.all([
      codingApi.readTest(problemId, test.test_id, 'input', controller.signal).catch(() => null),
      codingApi.readTest(problemId, test.test_id, 'answer', controller.signal).catch(() => null),
    ]).then(([inp, ans]) => {
      setInput(inp);
      setExpected(ans);
    }).catch((err) => { if (!isAbortError(err)) setExpected(null); });
    return () => controller.abort();
  }, [problemId, test.test_id]);

  const parts = useMemo(() => {
    if (!expected || test.stdout == null) return null;
    return diffLines(expected.text, test.stdout);
  }, [expected, test.stdout]);

  return (
    <>
      {input && <OutputBlock label={`Input${input.truncated ? ' (first 64 KB)' : ''}`} text={input.text} />}
      {parts && test.verdict === 'WA' ? (
        <div className="io-block">
          <div className="io-label">Expected answer vs output <span className="diff-key"><span className="diff-del">expected</span> <span className="diff-add">output</span></span></div>
          <pre className="io-pre diff">
            {parts.map((part, i) => (
              <span key={i} className={part.added ? 'diff-add' : part.removed ? 'diff-del' : ''}>{part.value}</span>
            ))}
          </pre>
        </div>
      ) : expected && <OutputBlock label="Expected answer" text={expected.text} />}
    </>
  );
}

function TestRow({ test, index, problemId, defaultOpen }) {
  const [open, setOpen] = useState(defaultOpen);
  const preloaded = test.input_text || test.answer_text;
  const hasDetail = test.message || test.stdout || test.stderr || preloaded || (problemId && test.test_id);
  return (
    <li className={`test-row${open ? ' open' : ''}`}>
      <button type="button" className="test-head" onClick={() => setOpen((o) => !o)} disabled={!hasDetail}
              aria-expanded={open}>
        {hasDetail ? (open ? <ChevronDown size={15} aria-hidden="true" /> : <ChevronRight size={15} aria-hidden="true" />)
          : <span style={{ width: 15 }} />}
        <span className="test-name">
          {test.name?.startsWith('Hidden test') ? test.name : `${test.is_sample ? 'Sample' : 'Test'} ${test.name || index + 1}`}
          {test.group_name && test.group_name !== 'main' && test.group_name !== 'samples' && (
            <span className="muted"> · {test.group_name}</span>
          )}
        </span>
        <VerdictChip verdict={test.verdict} />
        <span className="test-stat"><Clock size={13} aria-hidden="true" /> {formatMs(test.cpu_ms)}</span>
        <span className="test-stat"><Cpu size={13} aria-hidden="true" /> {formatKb(test.memory_kb)}</span>
      </button>
      {open && (
        <div className="test-body">
          {test.message && <p className="test-message">{test.message}</p>}
          {test.revealed && <p className="muted">Your teacher shows the first failing hidden test in full.</p>}
          {((problemId && test.test_id) || preloaded) && <AnswerDiff problemId={problemId} test={test} />}
          <OutputBlock label="Output" text={test.stdout} />
          <OutputBlock label="Error output" text={test.stderr} />
        </div>
      )}
    </li>
  );
}

/**
 * A judgment: the verdict, score, compile output and each test.
 * problemId (teachers) adds each test's input and expected answer, with a diff.
 */
export default function JudgmentView({ judgment, error, pending, problemId, compact }) {
  if (error) return <Alert tone="danger">{error}</Alert>;
  if (!judgment) return pending ? <LoadingRow>Sending to the judge…</LoadingRow> : null;
  const running = judgment.status === 'queued' || judgment.status === 'running';
  if (running) {
    const prog = judgment.progress;
    return (
      <div className="judging">
        <LoadingRow>
          {judgment.status === 'queued'
            ? (judgment.queue_position ? `Waiting for the judge (${judgment.queue_position} ahead)…` : 'Waiting for the judge…')
            : prog ? `Judging: test ${Math.min(prog.done + 1, prog.total)} of ${prog.total}…` : 'Compiling and judging…'}
        </LoadingRow>
        {prog && prog.total > 0 && <ProgressBar value={(prog.done / prog.total) * 100} label="Tests judged" />}
      </div>
    );
  }
  const tests = judgment.tests || [];
  const passed = tests.filter((t) => t.verdict === 'AC').length;
  const graded = tests.filter((t) => t.verdict !== 'OK').length;
  const firstFail = tests.findIndex((t) => !['AC', 'OK', 'SK'].includes(t.verdict));
  const hiddenListed = tests.some((t) => !t.is_sample && t.name?.startsWith('Hidden test'));
  return (
    <div className="judgment">
      <div className="judgment-head">
        <VerdictChip verdict={judgment.verdict} />
        {judgment.score != null && judgment.max_score > 0 && judgment.verdict !== 'IE' && judgment.verdict !== 'OK' && (
          <span className="judgment-score">{Number(judgment.score ?? 0).toFixed(judgment.score % 1 ? 1 : 0)} / {judgment.max_score}</span>
        )}
        {graded > 0 && !judgment.hidden && <span className="muted">{passed} of {graded} tests passed</span>}
        {judgment.hidden?.shown && (
          <span className="muted">
            {hiddenListed ? `${passed} of ${graded} tests passed` : `Samples ${passed} of ${graded} · hidden tests ${judgment.hidden.passed} of ${judgment.hidden.total} passed`}
          </span>
        )}
        {judgment.provenance?.limits?.time_ms && !compact && (
          <span className="muted judgment-limit">Time limit {formatMs(judgment.provenance.limits.time_ms)}</span>
        )}
      </div>
      {judgment.hidden && !judgment.hidden.shown && judgment.verdict !== 'IE' && (
        <Alert tone="info">Submitted. Your teacher shows the sample tests only, so the hidden tests' results stay private.</Alert>
      )}
      {judgment.score_hidden && judgment.verdict !== 'IE' && (
        <p className="muted">Points appear when your teacher releases the grades.</p>
      )}
      {judgment.message && <Alert tone={judgment.verdict === 'IE' ? 'warning' : 'info'}>{judgment.message}</Alert>}
      {judgment.compile_output && (
        <div className="io-block">
          <div className="io-label">{judgment.verdict === 'CE' ? 'Compiler output' : 'Compiler warnings'}</div>
          <pre className="io-pre">{judgment.compile_output}</pre>
        </div>
      )}
      {tests.length > 0 && (
        <ul className="test-list">
          {tests.map((t, i) => (
            <TestRow key={i} test={t} index={i} problemId={problemId}
                     defaultOpen={tests.length === 1 || i === firstFail} />
          ))}
        </ul>
      )}
    </div>
  );
}
