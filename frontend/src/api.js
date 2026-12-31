// Same-origin '/api' by default: the Vite dev server (and `vite preview`) proxies it to the
// backend, so no CORS is involved. Set VITE_API_BASE to reach a backend elsewhere,
// e.g. VITE_API_BASE=http://127.0.0.1:8000/api
const API_BASE = (import.meta.env.VITE_API_BASE || '/api').replace(/\/+$/, '');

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
        if (typeof data.detail === 'string') {
          errorDetail = data.detail;
        } else if (Array.isArray(data.detail) && data.detail[0]?.msg) {
          // FastAPI validation error (422): a list of problems; show the first
          errorDetail = data.detail[0].msg;
        } else {
          errorDetail = JSON.stringify(data.detail);
        }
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

  // Generate a question's missing model answer and/or rubric from the selected textbooks
  async generateQuestion(body) {
    const res = await fetch(`${API_BASE}/assessments/generate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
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

  // Connect your school (Google Classroom, Microsoft Teams)
  async getConnections(signal) {
    const res = await fetch(`${API_BASE}/connections`, { signal });
    return handleResponse(res);
  },

  async getConnection(provider, signal) {
    const res = await fetch(`${API_BASE}/connections/${provider}`, { signal });
    return handleResponse(res);
  },

  async startSignIn(provider) {
    const res = await fetch(`${API_BASE}/connections/${provider}/start`, { method: 'POST' });
    return handleResponse(res);
  },

  async disconnect(provider) {
    const res = await fetch(`${API_BASE}/connections/${provider}`, { method: 'DELETE' });
    return handleResponse(res);
  },

  async setSchoolApp(provider, app) {
    const res = await fetch(`${API_BASE}/connections/${provider}/school-app`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(app),
    });
    return handleResponse(res);
  },

  async clearSchoolApp(provider) {
    const res = await fetch(`${API_BASE}/connections/${provider}/school-app`, { method: 'DELETE' });
    return handleResponse(res);
  },

  async getSchoolClasses(provider, signal) {
    const res = await fetch(`${API_BASE}/connections/${provider}/classes`, { signal });
    return handleResponse(res);
  },

  async getSchoolAssignments(provider, classId, signal) {
    const res = await fetch(
      `${API_BASE}/connections/${provider}/classes/${encodeURIComponent(classId)}/assignments`,
      { signal }
    );
    return handleResponse(res);
  },

  async importSchoolSubmissions(provider, payload) {
    const res = await fetch(`${API_BASE}/connections/${provider}/import`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    return handleResponse(res);
  },

  async sendGradesToSchool(batchId, includeNeedsReview = false) {
    const res = await fetch(`${API_BASE}/connections/batches/${encodeURIComponent(batchId)}/send-grades`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ include_needs_review: includeNeedsReview }),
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
};
