import { useEffect, useRef, useState } from 'react';
import { isAbortError } from '../api';
import { codingApi } from './codingApi';

const POLL_MS = 750;

// Follows a judgment until it is done: { judgment, error }. A new id starts over.
// fetch loads one judgment (students read theirs through the student routes).
export function useJudgment(judgmentId, fetch = codingApi.judgment) {
  const [judgment, setJudgment] = useState(null);
  const [error, setError] = useState(null);
  const timer = useRef(null);

  useEffect(() => {
    setJudgment(null);
    setError(null);
    if (!judgmentId) return undefined;
    const controller = new AbortController();
    const poll = async () => {
      try {
        const j = await fetch(judgmentId, controller.signal);
        setJudgment(j);
        if (j.status === 'queued' || j.status === 'running') timer.current = setTimeout(poll, POLL_MS);
      } catch (err) {
        if (!isAbortError(err)) setError(err.message);
      }
    };
    poll();
    return () => {
      controller.abort();
      clearTimeout(timer.current);
    };
  }, [judgmentId]); // eslint-disable-line react-hooks/exhaustive-deps

  return { judgment, error, pending: Boolean(judgmentId) && (!judgment || ['queued', 'running'].includes(judgment.status)) };
}

// Polls fn() every `ms` while `active` is true
export function usePolling(fn, active, ms = 2000) {
  const saved = useRef(fn);
  saved.current = fn;
  useEffect(() => {
    if (!active) return undefined;
    const id = setInterval(() => saved.current(), ms);
    return () => clearInterval(id);
  }, [active, ms]);
}
