// Assignments for teachers (see backend/app/routers/assignments.py)
import { API_BASE, apiFetch, handleResponse, postJson } from '../api';

const a = (id) => `/assignments/${encodeURIComponent(id)}`;
const get = async (path, signal) => handleResponse(await apiFetch(`${API_BASE}${path}`, { signal }));

export const assignmentsApi = {
  list: (classId, signal) => get(`/assignments${classId ? `?class_id=${encodeURIComponent(classId)}` : ''}`, signal),
  get: (id, signal) => get(a(id), signal),
  create: (body) => postJson('/assignments', body),
  update: (id, body) => postJson(a(id), body, 'PATCH'),
  async remove(id) {
    const res = await apiFetch(`${API_BASE}${a(id)}`, { method: 'DELETE' });
    if (!res.ok) await handleResponse(res);
  },
  setStatus: (id, status) => postJson(`${a(id)}/status`, { status }),
  release: (id, released) => postJson(`${a(id)}/release`, { released }),
  gradebook: (id, signal) => get(`${a(id)}/gradebook`, signal),
  csvUrl: (id) => `${API_BASE}${a(id)}/gradebook.csv`,
  adjust: (id, body) => postJson(`${a(id)}/adjustments`, body),
  studentWork: (id, uid, signal) => get(`${a(id)}/students/${encodeURIComponent(uid)}`, signal),
  attempts: (id, signal) => get(`${a(id)}/attempts`, signal),
  events: (id, uid, signal) => get(`${a(id)}/attempts/${encodeURIComponent(uid)}/events`, signal),
  extraTime: (id, uid, minutes) => postJson(`${a(id)}/attempts/${encodeURIComponent(uid)}/extra-time`, { minutes }),
  endAttempt: (id, uid) => postJson(`${a(id)}/attempts/${encodeURIComponent(uid)}/end`, {}),
};

// What each activity event means, for the live monitor's timeline
export const EVENT_LABELS = {
  started: 'Started the test',
  finished: 'Finished',
  extra_time: 'Given extra time',
  ended_by_teacher: 'Ended by a teacher',
  auto_submitted: 'Submitted automatically',
  tab_hidden: 'Left the tab',
  tab_visible: 'Came back to the tab',
  window_blur: 'Switched to another window',
  window_focus: 'Came back to the window',
  fullscreen_exit: 'Left full screen',
  fullscreen_enter: 'Went full screen',
  paste_blocked: 'Paste blocked',
  large_insert: 'Large insertion',
  drop_blocked: 'Drop blocked',
  paste: 'Pasted',
  copy: 'Copied',
  offline: 'Lost the connection',
  online: 'Connection back',
  reopened: 'Attempt opened again',
};

// <input type="datetime-local"> works in local time without a zone; the API in UTC ISO
export function toLocalInput(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function fromLocalInput(value) {
  return value ? new Date(value).toISOString() : null;
}

export const FEEDBACK_OPTIONS = [
  { value: 'samples', label: 'Sample tests only', hint: 'Hidden tests stay private, even whether they passed.' },
  { value: 'counts', label: 'How many hidden tests passed', hint: 'The verdict and a count, nothing about each test.' },
  { value: 'verdicts', label: 'Each hidden test’s verdict', hint: 'Verdict, time and memory per test; no inputs or outputs.' },
  { value: 'first_failing', label: 'First failing test in full', hint: 'Shows one hidden test’s input and answer: students can collect your tests this way.' },
];

export const RELEASE_OPTIONS = [
  { value: 'immediate', label: 'As soon as each is graded' },
  { value: 'after_close', label: 'When the assignment closes' },
  { value: 'manual', label: 'When I release them' },
];
