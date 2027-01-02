// The Code module's API (see backend/app/routers/coding.py and coding_assessments.py)
import { API_BASE, apiFetch, handleResponse, postJson } from '../api';

const get = (path, signal) => apiFetch(`${API_BASE}${path}`, { signal }).then(handleResponse);
const send = (path, method, body) => postJson(path, body, method);
const upload = (path, form) => apiFetch(`${API_BASE}${path}`, { method: 'POST', body: form }).then(handleResponse);
const p = (id) => `/coding/problems/${encodeURIComponent(id)}`;
const a = (id) => `/coding/assessments/${encodeURIComponent(id)}`;

export const codingApi = {
  languages: (signal) => get('/coding/languages', signal),
  status: (signal) => get('/coding/status', signal),

  // Running code
  playgroundRun: (body) => send('/coding/runs', 'POST', body),
  judgment: (id, signal) => get(`/coding/judgments/${encodeURIComponent(id)}`, signal),
  submission: (id, signal) => get(`/coding/submissions/${encodeURIComponent(id)}`, signal),
  rejudgeSubmission: (id) => send(`/coding/submissions/${encodeURIComponent(id)}/rejudge`, 'POST'),

  // Problems
  problems: (signal) => get('/coding/problems', signal),
  problem: (id, signal) => get(p(id), signal),
  createProblem: (body) => send('/coding/problems', 'POST', body),
  updateProblem: (id, body) => send(p(id), 'PATCH', body),
  deleteProblem: (id) => apiFetch(`${API_BASE}${p(id)}`, { method: 'DELETE' }).then((res) => {
    if (!res.ok) return handleResponse(res);
    return null;
  }),
  setReady: (id, ready) => send(`${p(id)}/ready`, 'POST', { ready }),
  starter: (id, language, signal) => get(`${p(id)}/starter?language=${encodeURIComponent(language)}`, signal),
  saveGroups: (id, groups) => send(`${p(id)}/groups`, 'PUT', { groups }),
  addTest: (id, body) => send(`${p(id)}/tests`, 'POST', body),
  updateTest: (id, testId, body) => send(`${p(id)}/tests/${testId}`, 'PATCH', body),
  deleteTests: (id, ids) => send(`${p(id)}/tests/delete`, 'POST', { ids }),
  uploadTests: (id, file, replace) => {
    const form = new FormData();
    form.append('file', file);
    form.append('replace', replace ? 'true' : 'false');
    return upload(`${p(id)}/tests/upload`, form);
  },
  readTest: (id, testId, which, signal) => get(`${p(id)}/tests/${testId}/${which}`, signal),
  testDownloadUrl: (id, testId, which) => `${API_BASE}${p(id)}/tests/${testId}/${which}?download=true`,
  addSolution: (id, body) => send(`${p(id)}/solutions`, 'POST', body),
  updateSolution: (id, sid, body) => send(`${p(id)}/solutions/${sid}`, 'PUT', body),
  deleteSolution: (id, sid) => send(`${p(id)}/solutions/${sid}`, 'DELETE'),
  validate: (id) => send(`${p(id)}/validate`, 'POST'),
  generateAnswers: (id) => send(`${p(id)}/generate-answers`, 'POST'),
  problemJobs: (id, signal) => get(`${p(id)}/jobs`, signal),
  run: (id, body) => send(`${p(id)}/run`, 'POST', body),
  submit: (id, body) => send(`${p(id)}/submit`, 'POST', body),
  mySubmissions: (id, signal) => get(`${p(id)}/submissions`, signal),
  exportUrl: (id) => `${API_BASE}${p(id)}/export`,
  importProblem: (file) => {
    const form = new FormData();
    form.append('file', file);
    return upload('/coding/problems/import', form);
  },

  // Code assessments
  assessments: (signal) => get('/coding/assessments', signal),
  assessment: (id, signal) => get(a(id), signal),
  createAssessment: (body) => send('/coding/assessments', 'POST', body),
  updateAssessment: (id, body) => send(a(id), 'PATCH', body),
  deleteAssessment: (id) => apiFetch(`${API_BASE}${a(id)}`, { method: 'DELETE' }).then((res) => {
    if (!res.ok) return handleResponse(res);
    return null;
  }),
  gradeUploads: (id, files) => {
    const form = new FormData();
    for (const f of files) form.append('files', f);
    return upload(`${a(id)}/grade`, form);
  },
  importFromSchool: (id, provider, body) => send(`${a(id)}/import/${provider}`, 'POST', body),
  batches: (id, signal) => get(`${a(id)}/batches`, signal),
  assignItem: (itemId, body) => send(`/coding/batch-items/${itemId}/assign`, 'POST', body),
  sendGrades: (batchId) => send(`/coding/batches/${batchId}/send-grades`, 'POST'),
  results: (id, signal) => get(`${a(id)}/results`, signal),
  resultsCsvUrl: (id) => `${API_BASE}${a(id)}/results.csv`,
  adjust: (id, body) => send(`${a(id)}/adjustments`, 'POST', body),
  rejudgeAssessment: (id, problemId) => send(`${a(id)}/rejudge`, 'POST', { problem_id: problemId || null }),

  // Similarity: query is { problem_id, assignment_id } or { problem_id, assessment_id }
  similarity: (query, signal) => get(`/coding/similarity?${new URLSearchParams(query)}`, signal),
  checkSimilarity: (query) => send('/coding/similarity', 'POST', query),
  similarityPair: (reportId, pairId, signal) => get(`/coding/similarity/${encodeURIComponent(reportId)}/pairs/${encodeURIComponent(pairId)}`, signal),
  reviewSimilarity: (reportId, pairId, body) => send(`/coding/similarity/${encodeURIComponent(reportId)}/pairs/${encodeURIComponent(pairId)}/review`, 'POST', body),
};

export const VERDICTS = {
  AC: { label: 'Accepted', tone: 'pass' },
  WA: { label: 'Wrong answer', tone: 'fail' },
  TLE: { label: 'Time limit exceeded', tone: 'warn' },
  MLE: { label: 'Memory limit exceeded', tone: 'warn' },
  OLE: { label: 'Output limit exceeded', tone: 'warn' },
  RE: { label: 'Runtime error', tone: 'fail' },
  CE: { label: 'Compilation error', tone: 'fail' },
  IE: { label: 'Judge error', tone: 'neutral' },
  SK: { label: 'Skipped', tone: 'neutral' },
  OK: { label: 'Ran', tone: 'info' },
};

export function verdictOf(code) {
  return VERDICTS[code] || { label: code || 'Waiting', tone: 'neutral' };
}
