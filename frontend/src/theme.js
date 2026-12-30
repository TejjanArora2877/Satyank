import { useCallback, useEffect, useState } from 'react';

// The theme follows the system (Windows, or the browser) unless the user picks one.
// index.html applies the stored choice before the first paint, so there is no light flash;
// this keeps it applied and follows system changes while "system" is chosen.

const KEY = 'satyank-theme';
const SYSTEM_DARK = '(prefers-color-scheme: dark)';
export const THEME_ORDER = ['system', 'dark', 'light'];

function readChoice() {
  try {
    const v = localStorage.getItem(KEY);
    return v === 'light' || v === 'dark' ? v : 'system';
  } catch {
    return 'system';
  }
}

function apply(choice) {
  const dark = choice === 'system' ? window.matchMedia(SYSTEM_DARK).matches : choice === 'dark';
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
}

export function useTheme() {
  const [choice, setChoice] = useState(readChoice);

  useEffect(() => {
    apply(choice);
    try {
      if (choice === 'system') localStorage.removeItem(KEY);
      else localStorage.setItem(KEY, choice);
    } catch {
      // Storage unavailable: the choice lasts until the window closes
    }
    if (choice !== 'system') return undefined;
    const query = window.matchMedia(SYSTEM_DARK);
    const onChange = () => apply('system');
    query.addEventListener('change', onChange);
    return () => query.removeEventListener('change', onChange);
  }, [choice]);

  const cycle = useCallback(
    () => setChoice((c) => THEME_ORDER[(THEME_ORDER.indexOf(c) + 1) % THEME_ORDER.length]),
    []
  );
  return [choice, cycle];
}
