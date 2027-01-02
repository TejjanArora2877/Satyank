import { API_BASE, apiFetch, handleResponse, postJson } from '../api';

const c = (id) => `/classes/${encodeURIComponent(id)}`;
const get = async (path, signal) => handleResponse(await apiFetch(`${API_BASE}${path}`, { signal }));

export const classesApi = {
  list: (archived, signal) => get(`/classes${archived ? '?archived=true' : ''}`, signal),
  get: (id, signal) => get(c(id), signal),
  create: (body) => postJson('/classes', body),
  update: (id, body) => postJson(c(id), body, 'PATCH'),
  async remove(id) {
    const res = await apiFetch(`${API_BASE}${c(id)}`, { method: 'DELETE' });
    if (!res.ok) await handleResponse(res);
  },
  addStudent: (id, body) => postJson(`${c(id)}/students`, body),
  async roster(id, file, dryRun) {
    const form = new FormData();
    form.append('file', file);
    form.append('dry_run', dryRun ? 'true' : 'false');
    return handleResponse(await apiFetch(`${API_BASE}${c(id)}/roster`, { method: 'POST', body: form }));
  },
  schoolRoster: (id, body) => postJson(`${c(id)}/roster/school`, body),
  addTeacher: (id, username) => postJson(`${c(id)}/teachers`, { username }),
  updateMember: (id, uid, rollNo) => postJson(`${c(id)}/members/${encodeURIComponent(uid)}`, { roll_no: rollNo }, 'PATCH'),
  removeMember: (id, uid) => postJson(`${c(id)}/members/${encodeURIComponent(uid)}`, undefined, 'DELETE'),
  waiting: (signal) => get('/classes/requests', signal),
  requests: (id, signal) => get(`${c(id)}/requests`, signal),
  decide: (id, rid, approve) => postJson(`${c(id)}/requests/${encodeURIComponent(rid)}/${approve ? 'approve' : 'decline'}`, {}),
  codes: (id, userIds) => postJson(`${c(id)}/codes`, { user_ids: userIds }),
};
