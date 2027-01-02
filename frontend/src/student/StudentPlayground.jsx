import React, { useEffect, useRef, useState } from 'react';
import { Alert, LoadingRow, PageHeader } from '../components/ui';
import { isAbortError } from '../api';
import PlaygroundPage from '../coding/PlaygroundPage';
import { studentApi } from './studentApi';

const SAVE_AFTER_MS = 1500;

// The playground with the student's own routes. Their code is kept on the server: the app
// keeps nothing between starts.
export default function StudentPlayground() {
  const [draft, setDraft] = useState(null);
  const [error, setError] = useState(null);
  const [saveError, setSaveError] = useState(null);
  const pending = useRef(null);
  const timer = useRef(null);

  const flush = useRef(() => {
    clearTimeout(timer.current);
    const body = pending.current;
    pending.current = null;
    if (body) studentApi.savePlayground(body).then(() => setSaveError(null)).catch((err) => setSaveError(err.message));
  });

  useEffect(() => {
    const c = new AbortController();
    const save = flush.current;
    studentApi.playground(c.signal).then(setDraft).catch((err) => { if (!isAbortError(err)) setError(err.message); });
    window.addEventListener('pagehide', save);
    return () => { c.abort(); window.removeEventListener('pagehide', save); save(); };
  }, []);

  const onDraft = useRef((next) => {
    pending.current = next;
    clearTimeout(timer.current);
    timer.current = setTimeout(flush.current, SAVE_AFTER_MS);
  });

  if (error) return <div><PageHeader title="Playground" /><Alert tone="info">{error}</Alert></div>;
  if (!draft) return <LoadingRow>Loading…</LoadingRow>;
  return (
    <>
      {saveError && <Alert tone="warning">Your code isn’t being saved: {saveError}</Alert>}
      <PlaygroundPage title="Playground" subtitle="Run any program with your own input. Nothing here is graded, and your code is kept for next time."
                      initialDraft={draft} onDraft={onDraft.current} runCode={studentApi.playgroundRun}
                      fetchJudgment={studentApi.judgment} fetchLanguages={studentApi.languages} />
    </>
  );
}
