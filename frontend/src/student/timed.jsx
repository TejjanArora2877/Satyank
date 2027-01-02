// Timed tests on the student's side: the server's clock, the countdown, the activity log
// and the full-screen reminder. The server decides when time is up; the page only shows it.
import React, { useEffect, useRef, useState } from 'react';
import { Maximize2, Timer } from 'lucide-react';
import { attemptApi } from './studentApi';

const FLUSH_MS = 10000;

// Seconds left by the server's clock; the page's own clock may be minutes off
export function useRemaining(attempt) {
  const [offset, setOffset] = useState(0);
  const [, tick] = useState(0);
  useEffect(() => {
    if (attempt?.server_now) setOffset(new Date(attempt.server_now).getTime() - Date.now());
  }, [attempt?.server_now]);
  const live = Boolean(attempt?.active);
  useEffect(() => {
    if (!live) return undefined;
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [live]);
  if (!attempt) return null;
  if (!attempt.active) return 0;
  return Math.max(0, (new Date(attempt.ends_at).getTime() - (Date.now() + offset)) / 1000);
}

export function clock(seconds) {
  const s = Math.max(0, Math.ceil(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const pad = (n) => String(n).padStart(2, '0');
  return h ? `${h}:${pad(m)}:${pad(s % 60)}` : `${pad(m)}:${pad(s % 60)}`;
}

/** The countdown; calls onTimeUp once when it reaches zero. */
export function Countdown({ attempt, onTimeUp, compact = false }) {
  const left = useRemaining(attempt);
  const fired = useRef(false);
  const [notice, setNotice] = useState('');
  const warned = useRef({});
  useEffect(() => {
    if (left == null || !attempt?.active) return;
    if (left <= 0 && !fired.current) {
      fired.current = true;
      onTimeUp?.();
    }
    if (left > 0) fired.current = false;
    for (const mins of [5, 1]) {
      if (left <= mins * 60 && left > mins * 60 - 5 && !warned.current[mins]) {
        warned.current[mins] = true;
        setNotice(`${mins} minute${mins === 1 ? '' : 's'} left. Your code is saved and submitted for you when the time is up.`);
      }
    }
  }, [left, attempt?.active, onTimeUp]);
  if (left == null) return null;
  const tone = !attempt.active || left <= 0 ? 'over' : left <= 60 ? 'danger' : left <= 300 ? 'warning' : '';
  return (
    <div className={`countdown ${tone}${compact ? ' compact' : ''}`}>
      <Timer size={compact ? 14 : 16} aria-hidden="true" />
      <span className={`countdown-time${attempt.active && left > 0 ? ' mono' : ''}`} role="timer" aria-label="Time left">
        {attempt.active ? (left > 0 ? clock(left) : 'Time is up') : 'Finished'}
      </span>
      <span className="visually-hidden" aria-live="assertive">{notice}</span>
    </div>
  );
}

// One queue per assignment, kept across the assignment and problem pages
const queues = new Map();

function queueFor(aid) {
  if (!queues.has(aid)) queues.set(aid, []);
  return queues.get(aid);
}

export function logActivity(aid, kind, extra = {}) {
  if (!aid) return;
  const q = queueFor(aid);
  if (q.length < 500) q.push({ kind, t: Date.now(), ...extra });
}

async function flush(aid) {
  const q = queueFor(aid);
  if (!q.length) return;
  const batch = q.splice(0, 100);
  try {
    await attemptApi.events(aid, batch);
  } catch {
    q.unshift(...batch);           // try again next time
  }
}

/** Listens for the tab and window being left and full screen being left, while the attempt is active. */
export function useActivityLog(aid, enabled) {
  useEffect(() => {
    if (!enabled) return undefined;
    let hiddenAt = null;
    let blurredAt = null;
    const onVisibility = () => {
      if (document.hidden) {
        hiddenAt = Date.now();
        logActivity(aid, 'tab_hidden');
      } else if (hiddenAt) {
        logActivity(aid, 'tab_visible', { seconds: Math.round((Date.now() - hiddenAt) / 1000) });
        hiddenAt = null;
      }
    };
    const onBlur = () => {
      if (document.hidden) return;                    // counted as leaving the tab
      blurredAt = Date.now();
      logActivity(aid, 'window_blur');
    };
    const onFocus = () => {
      if (!blurredAt) return;
      logActivity(aid, 'window_focus', { seconds: Math.round((Date.now() - blurredAt) / 1000) });
      blurredAt = null;
    };
    const onFullscreen = () => logActivity(aid, document.fullscreenElement ? 'fullscreen_enter' : 'fullscreen_exit');
    const onOffline = () => logActivity(aid, 'offline');
    const onOnline = () => { logActivity(aid, 'online'); flush(aid); };
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('blur', onBlur);
    window.addEventListener('focus', onFocus);
    document.addEventListener('fullscreenchange', onFullscreen);
    window.addEventListener('offline', onOffline);
    window.addEventListener('online', onOnline);
    const t = setInterval(() => flush(aid), FLUSH_MS);
    return () => {
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('blur', onBlur);
      window.removeEventListener('focus', onFocus);
      document.removeEventListener('fullscreenchange', onFullscreen);
      window.removeEventListener('offline', onOffline);
      window.removeEventListener('online', onOnline);
      clearInterval(t);
      flush(aid);
    };
  }, [aid, enabled]);
}

export function enterFullscreen() {
  if (!document.fullscreenEnabled || document.fullscreenElement) return Promise.resolve();
  return document.documentElement.requestFullscreen().catch(() => {});
}

function useIsFullscreen() {
  const [full, setFull] = useState(() => Boolean(document.fullscreenElement));
  useEffect(() => {
    const on = () => setFull(Boolean(document.fullscreenElement));
    document.addEventListener('fullscreenchange', on);
    return () => document.removeEventListener('fullscreenchange', on);
  }, []);
  return full;
}

/** Covers the page while a test that asks for full screen isn't in full screen. */
export function FullscreenGate({ enabled }) {
  const full = useIsFullscreen();
  if (!enabled || full || !document.fullscreenEnabled) return null;
  return (
    <div className="fullscreen-gate" role="dialog" aria-modal="true" aria-labelledby="fs-title">
      <div className="fullscreen-gate-card">
        <Maximize2 size={22} aria-hidden="true" />
        <h2 id="fs-title">Go back to full screen</h2>
        <p>Your teacher asks you to take this test in full screen. Leaving it is noted in the activity log; your time keeps running.</p>
        <button type="button" className="btn btn-primary" onClick={enterFullscreen}>Return to full screen</button>
      </div>
    </div>
  );
}

/** What is logged, in words students can understand before they start. */
export function rulesOf(a) {
  const rules = [`You have ${a.duration_minutes} minutes from when you press Start${a.closes_at ? ', and must finish by the close' : ''}. The clock keeps running if you leave or close the page.`,
    'When the time is up, the latest code in each problem is submitted for you.'];
  if (a.block_paste) rules.push('You can’t paste text copied from outside the editor.');
  if (a.require_fullscreen) rules.push('The test runs in full screen.');
  if (a.log_activity) rules.push('Your teacher sees when you leave the tab or window, paste, or leave full screen. Nothing is recorded from your camera or screen.');
  return rules;
}
