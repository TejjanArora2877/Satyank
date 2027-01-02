import { useEffect, useState } from 'react';
import { codingApi } from './codingApi';

let cached = null;

// The judge's languages (loaded once per page load)
export function useLanguages(fetch = codingApi.languages) {
  const [langs, setLangs] = useState(cached?.value || null);
  const [error, setError] = useState(null);
  useEffect(() => {
    if (cached?.value) return;
    if (!cached) cached = { promise: fetch() };
    cached.promise.then((value) => {
      cached.value = value;
      setLangs(value);
    }).catch((err) => {
      cached = null;
      setError(err.message);
    });
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return { languages: langs, error };
}

export function languageName(languages, id) {
  return languages?.find((l) => l.id === id)?.name || id;
}

const LAST_KEY = 'satyank.codeLanguage';

// The language to start in: the last one used, else Python, else the first that runs here
export function preferredLanguage(options) {
  const runnable = options.filter((l) => l.available);
  let last = null;
  try { last = localStorage.getItem(LAST_KEY); } catch { /* storage off */ }
  return (runnable.find((l) => l.id === last) || runnable.find((l) => l.id === 'python') || runnable[0] || options[0])?.id;
}

export function rememberLanguage(id) {
  try { localStorage.setItem(LAST_KEY, id); } catch { /* storage off */ }
}
