// Students' own routes (see backend/app/routers/student.py)
import { API_BASE, apiFetch, handleResponse, postJson } from '../api';

const a = (id) => `/student/assignments/${encodeURIComponent(id)}`;
const p = (id, pid) => `${a(id)}/problems/${encodeURIComponent(pid)}`;
const get = async (path, signal) => handleResponse(await apiFetch(`${API_BASE}${path}`, { signal }));

export const studentApi = {
  classes: (signal) => get('/student/classes', signal),
  assignments: (signal) => get('/student/assignments', signal),
  grades: (signal) => get('/student/grades', signal),
  openClasses: (signal) => get('/student/open-classes', signal),
  askToJoin: (id) => postJson(`/student/open-classes/${encodeURIComponent(id)}/request`, {}),
  withdraw: (id) => postJson(`/student/open-classes/${encodeURIComponent(id)}/request`, undefined, 'DELETE'),
  languages: () => get('/student/languages'),
  playground: (signal) => get('/student/playground', signal),
  savePlayground: (body) => postJson('/student/playground', body, 'PUT'),
  playgroundRun: (body) => postJson('/student/playground/run', body),
  assignment: (id, signal) => get(a(id), signal),
  problem: (id, pid, signal) => get(p(id, pid), signal),
  starter: (id, pid, language, signal) => get(`${p(id, pid)}/starter?language=${encodeURIComponent(language)}`, signal),
  saveDraft: (id, pid, body) => postJson(`${p(id, pid)}/draft`, body, 'PUT'),
  run: (id, pid, body) => postJson(`${p(id, pid)}/run`, body),
  submit: (id, pid, body) => postJson(`${p(id, pid)}/submit`, body),
  history: (id, pid, signal) => get(`${p(id, pid)}/submissions`, signal),
  source: (sid, signal) => get(`/student/submissions/${encodeURIComponent(sid)}/source`, signal),
  judgment: (jid, signal) => get(`/student/judgments/${encodeURIComponent(jid)}`, signal),
  async handIn(id, { file, text }) {
    const form = new FormData();
    if (file) form.append('file', file);
    else form.append('text', text);
    return handleResponse(await apiFetch(`${API_BASE}${a(id)}/written`, { method: 'POST', body: form }));
  },
  writtenResult: (id, wid, signal) => get(`${a(id)}/written/${encodeURIComponent(wid)}`, signal),
};

export const attemptApi = {
  start: (id) => postJson(`${a(id)}/attempt`, {}),
  finish: (id) => postJson(`${a(id)}/attempt/finish`, {}),
  events: (id, events) => postJson(`${a(id)}/attempt/events`, { events, now: Date.now() }),
};
