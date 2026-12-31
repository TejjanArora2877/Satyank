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
