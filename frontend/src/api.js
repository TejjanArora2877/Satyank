// Same-origin '/api' by default: the Vite dev server (and `vite preview`) proxies it to the
// backend, so no CORS is involved. Set VITE_API_BASE to reach a backend elsewhere,
// e.g. VITE_API_BASE=http://127.0.0.1:8000/api
const API_BASE = (import.meta.env.VITE_API_BASE || '/api').replace(/\/+$/, '');

// Add credentials and the CSRF double-submit header to every mutating request.
const nativeFetch = window.fetch.bind(window);
let csrfToken = '';

function withAuth(options) {
  const method = (options.method || 'GET').toUpperCase();
  const headers = new Headers(options.headers || {});
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
    const csrf = csrfToken || document.cookie.match(/(?:^|; )csrf_token=([^;]*)/)?.[1];
    if (csrf) headers.set('X-CSRF-Token', decodeURIComponent(csrf));
  }
  return { ...options, headers, credentials: options.credentials || 'include' };
}

// The access token lives ACCESS_TOKEN_MINUTES (15); the refresh token much longer. One
// refresh at a time: requests that get a 401 together all wait for the same one.
let refreshing = null;
function refreshSession() {
  if (!refreshing) {
    refreshing = nativeFetch(`${API_BASE}/auth/refresh`, { method: 'POST', credentials: 'include' })
      .then(async (res) => {
        if (!res.ok) return false;
        const data = await res.json().catch(() => ({}));
        if (data.csrf_token) csrfToken = data.csrf_token;
        return true;
      })
      .catch(() => false)
      .finally(() => { refreshing = null; });
  }
  return refreshing;
}

// Their 401 means wrong credentials or no session, not an expired access token. /auth/me is
// not here: after a reload it is the first call, and a refresh keeps the user signed in.
const NO_REFRESH = ['/auth/login', '/auth/register', '/auth/refresh', '/auth/logout'];
function isAuthUrl(url) {
  const path = (typeof url === 'string' ? url : url?.url || '').split('?')[0];
  return NO_REFRESH.some((p) => path.endsWith(p));
}

// On a 401 (access token expired) refresh the session once and repeat the request. If the
// refresh fails too, the original 401 is returned and the caller sees "Authentication required".
window.fetch = async (url, options = {}) => {
  const res = await nativeFetch(url, withAuth(options));
  if (res.status !== 401 || isAuthUrl(url) || options.signal?.aborted) return res;
  if (!(await refreshSession())) return res;
  return nativeFetch(url, withAuth(options));
};

// True for a request cancelled through an AbortController (component unmounted, filter changed, ...)
export function isAbortError(err) {
  return err?.name === 'AbortError';
}

async function handleResponse(response) {
  if (!response.ok) {
    let errorDetail = `HTTP Error ${response.status}: ${response.statusText}`;
    try {
      const data = await response.json();
      if (data.detail) {
        errorDetail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail);
      } else if (data.error) {
        errorDetail = data.error;
      }
    } catch {
      // Use fallback errorDetail
    }
    const error = new Error(errorDetail);
    error.status = response.status;
    throw error;
  }
  return response.json();
}

export const api = {
  // System Health
  async getHealth(signal) {
    const res = await fetch(`${API_BASE}/health`, { signal });
    return handleResponse(res);
  },

  // Section 1: Reference Materials
  async getDocuments(signal) {
    const res = await fetch(`${API_BASE}/documents`, { signal });
    return handleResponse(res);
  },

  async uploadDocument(file, title, docType) {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('title', title);
    formData.append('doc_type', docType);

    const res = await fetch(`${API_BASE}/documents/upload`, {
      method: 'POST',
      body: formData,
    });
    return handleResponse(res);
  },

  async getDocumentStatus(docId) {
    const res = await fetch(`${API_BASE}/documents/${docId}/status`);
    return handleResponse(res);
  },

  async deleteDocument(docId) {
    const res = await fetch(`${API_BASE}/documents/${docId}`, {
      method: 'DELETE',
    });
    return handleResponse(res);
  },

  // Section 2: Assessments and Rubrics
  async getAssessments(signal) {
    const res = await fetch(`${API_BASE}/assessments`, { signal });
    return handleResponse(res);
  },

  async getAssessment(id) {
    const res = await fetch(`${API_BASE}/assessments/${id}`);
    return handleResponse(res);
  },

  async createAssessment(assessmentData) {
    const res = await fetch(`${API_BASE}/assessments`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(assessmentData),
    });
    return handleResponse(res);
  },

  async updateAssessment(id, assessmentData) {
    const res = await fetch(`${API_BASE}/assessments/${id}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(assessmentData),
    });
    return handleResponse(res);
  },

  async deleteAssessment(id) {
    const res = await fetch(`${API_BASE}/assessments/${id}`, {
      method: 'DELETE',
    });
    return handleResponse(res);
  },

  async parseAssessmentDocument(file) {
    const formData = new FormData();
    formData.append('file', file);
    const res = await fetch(`${API_BASE}/assessments/parse-document`, {
      method: 'POST',
      body: formData,
    });
    return handleResponse(res);
  },

  // Section 3: Grade Student Answers
  async gradePastedText(assessmentId, studentText, feedbackMode = 'hybrid') {
    const payload = {
      assessment_id: assessmentId,
      student_text: studentText,
    };
    if (feedbackMode) {
      payload.feedback_mode = feedbackMode;
    }
    const res = await fetch(`${API_BASE}/grading/grade-text`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    return handleResponse(res);
  },

  async gradeUploadedFile(assessmentId, file, feedbackMode = 'hybrid') {
    const formData = new FormData();
    formData.append('assessment_id', assessmentId);
    formData.append('file', file);
    if (feedbackMode) {
      formData.append('feedback_mode', feedbackMode);
    }

    const res = await fetch(`${API_BASE}/grading/grade-file`, {
      method: 'POST',
      body: formData,
    });
    return handleResponse(res);
  },

  async gradeBatchZip(assessmentId, zipFile, feedbackMode = 'hybrid') {
    const formData = new FormData();
    formData.append('assessment_id', assessmentId);
    formData.append('file', zipFile);
    if (feedbackMode) {
      formData.append('feedback_mode', feedbackMode);
    }

    const res = await fetch(`${API_BASE}/grading/batch-zip`, {
      method: 'POST',
      body: formData,
    });
    return handleResponse(res);
  },

  async getBatchStatus(batchId, signal) {
    const res = await fetch(`${API_BASE}/grading/batch/${batchId}`, { signal });
    return handleResponse(res);
  },

  async listBatches(limit = 20, signal) {
    const res = await fetch(`${API_BASE}/grading/batches?limit=${limit}`, { signal });
    return handleResponse(res);
  },

  getBatchCsvUrl(batchId) {
    return `${API_BASE}/grading/batch/${batchId}/csv`;
  },

  async fetchGradingRecords(assessmentId = '', signal) {
    const url = assessmentId
      ? `${API_BASE}/grading/records?assessment_id=${encodeURIComponent(assessmentId)}`
      : `${API_BASE}/grading/records`;
    const res = await fetch(url, { signal });
    return handleResponse(res);
  },

  // One page of the grading history (scores and metadata only), newest first
  async fetchGradingRecordSummaries({ assessmentId = '', limit = 25, offset = 0 } = {}, signal) {
    const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (assessmentId) params.set('assessment_id', assessmentId);
    const res = await fetch(`${API_BASE}/grading/records/summary?${params}`, { signal });
    return handleResponse(res);
  },

  // One full record: criterion breakdown, citations, provenance and student text
  async getGradingRecord(recordId, signal) {
    const res = await fetch(`${API_BASE}/grading/records/${encodeURIComponent(recordId)}`, { signal });
    return handleResponse(res);
  },

  async deleteGradingRecord(recordId) {
    const res = await fetch(`${API_BASE}/grading/records/${recordId}`, {
      method: 'DELETE',
    });
    return handleResponse(res);
  },

  async deleteGradingRecords(assessmentId = '') {
    const url = assessmentId
      ? `${API_BASE}/grading/records?assessment_id=${encodeURIComponent(assessmentId)}`
      : `${API_BASE}/grading/records`;
    const res = await fetch(url, {
      method: 'DELETE',
    });
    return handleResponse(res);
  },

  async deleteSelectedGradingRecords(recordIds) {
    const res = await fetch(`${API_BASE}/grading/records/delete-batch`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ record_ids: recordIds }),
    });
    return handleResponse(res);
  },

  async getSubmissions(assessmentId = '') {
    const url = assessmentId ? `${API_BASE}/grading/submissions?assessment_id=${encodeURIComponent(assessmentId)}` : `${API_BASE}/grading/submissions`;
    const res = await fetch(url, { credentials: 'include' });
    return handleResponse(res);
  },

  async publishGradingRecord(recordId) {
    const res = await fetch(`${API_BASE}/grading/records/${encodeURIComponent(recordId)}/publish`, {
      method: 'POST', credentials: 'include',
    });
    return handleResponse(res);
  },

  async unpublishGradingRecord(recordId) {
    const res = await fetch(`${API_BASE}/grading/records/${encodeURIComponent(recordId)}/unpublish`, {
      method: 'POST', credentials: 'include',
    });
    return handleResponse(res);
  },

  // Grades a student's stored submission on the server: no download or re-upload
  async gradeSubmission(submissionId, feedbackMode = 'hybrid') {
    const res = await fetch(`${API_BASE}/grading/submissions/${encodeURIComponent(submissionId)}/grade`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ feedback_mode: feedbackMode }),
    });
    return handleResponse(res);
  },

  // Background grading of chosen submissions, or of every one not graded yet
  async batchGradeSubmissions(assessmentId, { submissionIds = null, allEligible = false, feedbackMode = 'hybrid' } = {}) {
    const res = await fetch(`${API_BASE}/grading/submissions/batch-grade`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        assessment_id: assessmentId,
        submission_ids: allEligible ? null : submissionIds,
        all_eligible: allEligible,
        feedback_mode: feedbackMode,
      }),
    });
    return handleResponse(res);
  },

  async retryBatchFailed(batchId) {
    const res = await fetch(`${API_BASE}/grading/batch/${encodeURIComponent(batchId)}/retry-failed`, { method: 'POST' });
    return handleResponse(res);
  },

  // changes: [{ question_id, criterion_index, awarded_marks }]
  async updateRecordMarks(recordId, changes, reason = '') {
    const res = await fetch(`${API_BASE}/grading/records/${encodeURIComponent(recordId)}/marks`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ changes, reason: reason || null }),
    });
    return handleResponse(res);
  },

  // Authentication
  async me() {
    const res = await fetch(`${API_BASE}/auth/me`, { credentials: 'include' });
    return handleResponse(res);
  },
  async register(payload) {
    const res = await fetch(`${API_BASE}/auth/register`, {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    });
    return handleResponse(res);
  },
  async login(payload) {
    const res = await fetch(`${API_BASE}/auth/login`, {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    });
    const data = await handleResponse(res);
    if (data.csrf_token) csrfToken = data.csrf_token;
    return data;
  },
  async logout() {
    const csrf = csrfToken || document.cookie.match(/(?:^|; )csrf_token=([^;]*)/)?.[1];
    const headers = {};
    if (csrf) headers['X-CSRF-Token'] = decodeURIComponent(csrf);
    const res = await fetch(`${API_BASE}/auth/logout`, {
      method: 'POST', credentials: 'include',
      headers,
    });
    const data = await handleResponse(res);
    csrfToken = '';
    return data;
  },
  async refresh() {
    const res = await fetch(`${API_BASE}/auth/refresh`, {
      method: 'POST', credentials: 'include',
    });
    const data = await handleResponse(res);
    if (data.csrf_token) csrfToken = data.csrf_token;
    return data;
  },

  async submitAnswerText(assessmentId, studentText) {
    const res = await fetch(`${API_BASE}/grading/submissions/text`, {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ assessment_id: assessmentId, student_text: studentText }),
    });
    return handleResponse(res);
  },
  async submitAnswerFile(assessmentId, file) {
    const formData = new FormData();
    formData.append('assessment_id', assessmentId);
    formData.append('file', file);
    const res = await fetch(`${API_BASE}/grading/submissions/file`, {
      method: 'POST', credentials: 'include', body: formData,
    });
    return handleResponse(res);
  },
};
